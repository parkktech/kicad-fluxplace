"""IC support clusters: which 2-pin parts belong to which IC, and where they
should sit. Pure text (routediag.load).

Ownership of a 2-pin passive/crystal/ferrite (C R L FB Y X):
  * a pad on a net that carries pins of exactly ONE IC  -> that IC owns the part,
    and the pin it serves is that IC's nearest pad on the net;
  * a pad on a shared rail (ground, or a net with pins of several ICs) -> only
    when the other pad gives no owner: the rail's ICs are narrowed to the part's
    reference-designator block (C416 -> 4xx), then to the numerically nearest
    reference (U410), and any remaining tie is broken so caps spread evenly over
    the rail's ICs by supply-pin count. A rail capacitor is never given to an
    arbitrary far IC;
  * a resistor, inductor or ferrite between a supply and a signal net belongs to the signal net's ICs; the supply never names its IC;
  * a part whose two pads reach two DIFFERENT ICs is a chain link (series R,
    ferrite), not support.
The spec JSON adds nothing here beyond pin names; it carries no grouping.
"""
import math
import re
from collections import Counter, defaultdict

from . import geom as GM
from . import netclass as NC

SUPPORT = re.compile(r"^(C|R|L|FB|Y|X|XO)\d")
LANE_MM = {True: 1.0, False: 0.5}
DECIDED = ("block", "refdes", "group")      # owner fixed by the netlist's blocks / references / the rail's source-load groups (not a guess)


def block(ref):
    m = re.search(r"(\d+)$", ref)
    return int(m.group(1)) // 100 if m else 0


def number(ref):
    m = re.search(r"(\d+)$", ref)
    return int(m.group(1)) if m else 0


def _is_support(ref, part):
    return bool(SUPPORT.match(ref)) and part["n_pads"] == 2


def _catch_diode(ref, part, cls):
    """a two-pin diode from a switch node to ground: it carries the inductor current half of the time, the converter is laid out with it."""
    nets = [p["net"] for p in part["pads"]]
    return (bool(re.match(r"^D\d", ref)) and part["n_pads"] == 2 and any((cls.get(n) or {}).get("class") == "switch_node" for n in nets)
            and any(n and NC.is_ground(n) for n in nets))


def pad_gap(a, b):
    """Distance between the edges of two pads (their extents, rectangles); 0 when they touch or overlap. Octilinear (the copper an
    octilinear router needs, budget.pad_bound): the one metric of every placement bound, so a support limit and a net budget agree."""
    from .budget import pad_bound
    return pad_bound(a, b)


def support_dist(s, sp, pin, halo=0.0):
    """Distance of a support's pad `sp` to the pin it serves, as its limit is stated: a datasheet limit (`s["edge"]`) pad edge to
    pad edge, every other limit centre to centre less the fine-pitch halo (P5b S2)."""
    if s.get("edge"):
        return pad_gap(sp, pin)
    return max(0.0, math.hypot(sp["x"] - pin["x"], sp["y"] - pin["y"]) - halo)


def ownership(B, cls=None, cons=None, spec=None, min_pads=5):
    """({support_ref: {ic, net, pad (IC pad number), how}}, {link refs})."""
    cls = cls or NC.classify(B, cons, spec)
    parts, pads = B["parts"], NC.net_pads(B)
    ic_refs = {r for r, p in parts.items() if NC.is_ic(r, p, min_pads)}
    ics_on = {n: sorted({p["ref"] for p in ps if p["ref"] in ic_refs}) for n, ps in pads.items()}
    own, links, rail_caps = {}, set(), []

    def nearest_pad(ic, net, near):
        ps = [p for p in pads[net] if p["ref"] == ic]
        return min(ps, key=lambda p: math.hypot(p["x"] - near["x"], p["y"] - near["y"]))

    for ref in sorted(parts):
        part = parts[ref]
        if not (_is_support(ref, part) or _catch_diode(ref, part, cls)) or ref in ic_refs:
            continue
        sides = []
        for p in part["pads"]:
            n = p["net"]
            if not n or NC.is_ground(n):
                sides.append((p, None, "gnd"))
            elif len(ics_on.get(n, ())) == 1 and not (
                    ref.startswith("C") and any(
                        q["ref"] not in ic_refs and not SUPPORT.match(q["ref"]) for q in pads[n])):
                # (a capacitor on a net that also reaches a connector/module is
                # decoupling of a distribution rail, not of the one IC: block rule)
                sides.append((p, ics_on[n][0], "own"))
            elif len(ics_on.get(n, ())) >= 1 and ref.startswith("C"):
                sides.append((p, None, "rail"))
            elif len(ics_on.get(n, ())) > 1:
                sides.append((p, None, "rail"))
            else:
                sides.append((p, None, "none"))
        rf = [s for s in sides if (cls.get(s[0]["net"]) or {}).get("class") == "rf"]
        if rf and not any(s[1] for s in rf):
            continue        # in line with an RF net that reaches no IC (bias inductor, DC block, matching part at the antenna):
            #                 the part belongs to the RF line and its net budget, not to the IC on its DC side
        supply = [s for s in sides if s[2] != "gnd" and (cls.get(s[0]["net"]) or {}).get("class") == "rail"]
        signal = [s for s in sides if s[2] != "gnd" and s not in supply]
        if len(supply) == 1 and not ref.startswith("C") and not (signal and signal[0][1]):
            # a divider or pull-up hangs on the supply but works for the chips on its signal net; with no chip there it serves a transistor
            # or a connector, and between a supply and ground it is a load: the supply net alone never names its chip
            if signal and signal[0][2] == "rail":
                rail_caps.append((ref, signal[0][0]))
            continue
        owners = {s[1] for s in sides if s[1]}
        if len(owners) > 1:
            links.add(ref)
            continue
        if owners:
            ic = next(iter(owners))
            cand = [s for s in sides if s[1]]
            # serve the pad on the highest-weight class net
            p = max((s[0] for s in cand), key=lambda q: cls.get(q["net"], {}).get("weight", 0))
            tgt = nearest_pad(ic, p["net"], p)
            own[ref] = {"ic": ic, "net": p["net"], "pad": tgt["num"], "via": p["num"], "how": "net"}
            continue
        rails = [s[0] for s in sides if s[2] == "rail"]
        if len(rails) > 1 and not ref.startswith("C"):
            # a resistor or ferrite between two shared supplies (a divided reference is one too) works for the chip it stands beside,
            # on either net: the order of its pads says nothing
            rails.sort(key=lambda q: min(math.hypot(x["x"] - q["x"], x["y"] - q["y"]) for x in pads[q["net"]] if x["ref"] in ic_refs))
        if rails:
            rail_caps.append((ref, rails[0]))
    # shared-rail parts: block, then nearest reference, then spread by pin count. A part the project gave a pin itself is no guess:
    # it takes no part in the dealing and counts for its chip.
    load, dealt = defaultdict(int), {}
    named = {}
    _explicit(B, cons, named, set())
    for o in named.values():
        load[(o["net"], o["ic"])] += 1
    for ref, p in rail_caps:
        net = p["net"]
        if ref in named:
            continue
        cand = ics_on[net]
        same = [c for c in cand if block(c) == block(ref)] if block(ref) else []
        how = "block"
        stage = [] if same or not block(ref) or not ref.startswith("C") else [
            q for q in pads[net] if re.match(r"^Q\d", q["ref"]) and block(q["ref"]) == block(ref)]
        if stage:
            # no chip of its block is on the rail but a transistor of the block is: the capacitor closes that transistor's current loop,
            # and a chip elsewhere on the board that happens to share the rail has nothing to do with it
            tgt = min(stage, key=lambda q: (abs(number(q["ref"]) - number(ref)), q["ref"], str(q["num"])))
            tgt = nearest_pad(tgt["ref"], net, p)
            own[ref] = {"ic": tgt["ref"], "net": net, "pad": tgt["num"], "via": p["num"], "how": "block"}
            continue
        if not same:
            same, how = cand, "spread"      # flat numbering / no IC in the block: guess
        cand = same
        if len(cand) > 1 and how != "spread":
            d = {c: abs(number(c) - number(ref)) for c in cand}
            m = min(d.values())
            near = [c for c in cand if d[c] == m]
            how = "refdes"
            dealt[ref] = (net, tuple(cand))
            cand = near
        if len(cand) > 1:
            cand = sorted(cand, key=lambda c: (load[(net, c)] / max(1, sum(
                1 for q in pads[net] if q["ref"] == c)), c))
            how = "spread"
        ic = cand[0]
        load[(net, ic)] += 1
        tgt = nearest_pad(ic, net, p)
        own[ref] = {"ic": ic, "net": net, "pad": tgt["num"], "via": p["num"], "how": how}
    _one_each(B, spec, own, dealt, load, nearest_pad)
    _by_group(B, cons, spec, own)
    _interchange(B, cons, own)
    _explicit(B, cons, own, links)
    return own, links


def _one_each(B, spec, own, dealt, load, nearest_pad):
    """No chip of a block gets a second bypass capacitor of a value on a shared rail while a chip of that block has none on the rail.
    The nearest reference number gives every capacitor numbered above the last chip to that last chip; where that leaves a chip
    bare, the equal capacitors are dealt in the order of the numbers, one chip after the other, with the least sum of number
    differences. A capacitor with the number of its chip (C32 at U32) is written for it and stays. A chip that meets the rail with
    tied-off inputs only needs none. A capacitor that changes its chip is a guess ("spread"): it is asked about, and a `support`
    entry decides it. dealt = {ref: (net, chips of the block on the net)}."""
    parts, names = B["parts"], NC.pin_names(spec)
    groups = defaultdict(list)
    for ref, (net, chips) in dealt.items():
        uf = cap_uf(parts[ref].get("value")) if ref.startswith("C") else None
        if uf is not None and uf <= BULK_UF:
            groups[(net, chips, uf)].append(ref)

    def draws(ic, net):
        got = [str(names.get(ic, {}).get(str(q["num"])) or "").strip("/") for q in parts[ic]["pads"] if q["net"] == net]
        return not all(n and all(_INPUT_NAME.match(x) for x in n.split("/")) for n in got)

    for (net, chips, _uf), refs in sorted(groups.items()):
        have = {own[r]["ic"] for r in refs}
        chips = sorted((c for c in chips if c in have or (not load[(net, c)] and draws(c, net))), key=number)
        if len(chips) == len(have) or len(refs) == len(have):
            continue                        # no bare chip, or no chip with a second one
        same = {own[r]["ic"] for r in refs if number(r) == number(own[r]["ic"])}
        refs = sorted((r for r in refs if number(r) != number(own[r]["ic"])), key=number)
        n, m = len(refs), len(chips) - len(same)
        held = {own[r]["ic"] for r in refs}
        low = [int(c not in same and (c in held or n >= m)) for c in chips]
        high = [n if n >= m else int(c not in same) for c in chips]
        best = {0: (0, ())}                 # capacitors dealt so far -> (sum of number differences, chip of each)
        for j, c in enumerate(chips):
            step = {}
            for i, (cost, seq) in best.items():
                for k in range(low[j], min(high[j], n - i) + 1):
                    t = (cost + sum(abs(number(c) - number(r)) for r in refs[i:i + k]), seq + (c,) * k)
                    if i + k not in step or t < step[i + k]:
                        step[i + k] = t
            best = step
        if n not in best:
            continue
        for r, c in zip(refs, best[n][1]):
            o = own[r]
            if o["ic"] != c:
                load[(net, o["ic"])] -= 1
                load[(net, c)] += 1
                via = next(q for q in parts[r]["pads"] if q["num"] == o["via"])
                own[r] = dict(o, ic=c, pad=nearest_pad(c, net, via)["num"], how="spread")


def _interchange(B, cons, own):
    """Identical parts are interchangeable: bulk capacitors (> powerbudget.BULK_UF) of a planned rail with the same net, value and
    footprint and a decided owner (block / refdes / group) are re-dealt among their owners' pins so the summed squared distance
    is least (each owner keeps its count of each value). Two equal parts that swapped places are two served pins; a part parked
    at a pin that owns no such part stays far. Deterministic: nearest pair first, then pairwise exchange until no gain.
    (Bypass parts need none of this: build's `near` rule already lets any pin of the rail take them.)"""
    from . import powerbudget as PB
    parts, pads = B["parts"], NC.net_pads(B)
    groups = defaultdict(list)
    for ref, o in own.items():
        if o["how"] in DECIDED and ref.startswith("C") and (cap_uf(parts[ref].get("value")) or 0) > PB.BULK_UF and PB._planned(cons, o["net"]):
            groups[(o["net"], str(parts[ref].get("value")), str(parts[ref].get("fp")))].append(ref)
    for (net, _v, _f), refs in sorted(groups.items()):
        refs.sort()
        slots = [own[r]["ic"] for r in refs]
        if len(set(slots)) < 2:
            continue
        via = {r: next(q for q in parts[r]["pads"] if q["num"] == own[r]["via"]) for r in refs}
        near = {}
        for r in refs:
            for ic in set(slots):
                near[(r, ic)] = min(((q["x"] - via[r]["x"]) ** 2 + (q["y"] - via[r]["y"]) ** 2, str(q["num"]), q) for q in pads[net] if q["ref"] == ic)
        cost = lambda r, ic: near[(r, ic)][0]
        free, got = list(range(len(slots))), {}
        for _c, r, i in sorted((cost(r, slots[i]), r, i) for r in refs for i in range(len(slots))):
            if r not in got and i in free:
                got[r] = i
                free.remove(i)
        better = True
        while better:
            better = False
            for a in refs:
                for b in refs:
                    if a < b and cost(a, slots[got[b]]) + cost(b, slots[got[a]]) < cost(a, slots[got[a]]) + cost(b, slots[got[b]]) - 1e-9:
                        got[a], got[b] = got[b], got[a]
                        better = True
        for r in refs:
            ic = slots[got[r]]
            if ic != own[r]["ic"]:
                own[r] = dict(own[r], ic=ic, pad=near[(r, ic)][2]["num"], swapped=own[r]["ic"])


COVER_DECADE = 10.0         # a pin's bypass is replaced only by a capacitor within this factor of its value (INF, first guess)


# pin names that are a supply for certain, and names that are a control or logic input for certain (tied off when they sit on a rail)
_SUPPLY_NAME = re.compile(r"^(?:[APD]?V(?:CC|DD|IN|BUS|BATT?|S)?(?:[A-D]|IO|\d{1,2})?|V\+)(?:_\d+)?$", re.I)
_INPUT_NAME = re.compile(r"^(?:[1-8]?[A-DGJKST][1-8]?|IN[1-8]?[+-]|IN[1-8][+-]?|IN[PN]|"
                         r"(?:[1-8]|N|~)?(?:EN|UVLO|OVLO|MR|SET|OE|PRE|CLR|CLK|LE|RST|RESET|SHDN|STBY|CE|CS|SEL|MODE|DIR|ADDR|A[0-3])[1-8]?(?:N|_N|\+|-)?)$", re.I)


def fed_pads(pins, names):
    """The pads of one IC on one rail without its tied-off inputs: an input tied high shares the net but draws no supply current, so
    a bypass capacitor beside it serves nothing. Only pads whose name says "input" are left out, and only while a pad with a
    supply's name stays; an unknown name stays a possible supply pin."""
    name = lambda q: str(names.get(str(q["num"])) or "")          # noqa: E731
    if not any(_SUPPLY_NAME.match(name(q)) for q in pins):
        return pins
    tied = lambda n: bool(n.strip("/")) and all(_INPUT_NAME.match(x) for x in n.strip("/").split("/"))      # noqa: E731  EN/UVLO, /OE; not VIN/EN
    return [q for q in pins if not tied(name(q))]


def _is_bypass(part):
    return part["n_pads"] == 2 and cap_uf(part.get("value")) is not None and any(NC.is_ground(q["net"] or "") for q in part["pads"])


def _supply_pads(ic, pins, spec, facts, mpn_map):
    """(pads, kind): the IC's pads on a rail that its `supply_pins` fact names -> kind "supply". No fact, or none of
    these pads is named (an unlisted supply pin stays graded) -> every pad that is not a tied-off input by its name
    (fed_pads), kind "unlisted"."""
    from . import elec as EL
    comp = next((c for c in (spec or {}).get("components", []) or [] if isinstance(c, dict) and c.get("ref") == ic), None)
    sp = set(((facts or {}).get(EL._mpn(comp, mpn_map)) or {}).get("supply_pins") or []) if comp else set()
    keep = [q for q in pins if sp & set(EL._names(comp, q["num"]))] if sp else []
    if keep:
        return keep, "supply"
    return fed_pads(pins, NC.pin_names({"components": [comp]}).get(ic, {}) if comp else {}), "unlisted"


def pin_demand(B, cons=None, spec=None, own=None, facts=None, mpn_map=None):
    """Per-pin demand (EVAL-PLACER-STEP1 D4): [{ic, pad, net, parts, uf, dist_mm, limit_mm, cover, verdict}], one row per IC and
    planned rail whose own bypass is missing at the pin. Demand: the netlist gives the IC a bypass capacitor on the rail
    (a capacitor to ground of at most powerbudget.BULK_UF whose owner is decided: block / refdes / group). Supply: every
    capacitor to ground on the rail within powerbudget.BYPASS_MAX_MM of one of the IC's pads on the rail, whoever owns it.
      a capacitor within COVER_DECADE of the demanded value is there  -> no row (the pin is served; `near` did its job)
      only a larger capacitor is there (bulk parked at the pin)        -> verdict "over-target-pass" (named, not failed)
      no capacitor of at least value / COVER_DECADE is there           -> verdict "fail" (the pin is bare)
    dist_mm = distance of the nearest of the IC's own parts to the pad; cover = {ref, uf, dist_mm} of the nearest larger
    capacitor or None. Ownership and the `near` rule are not changed: this is a second reading of the same table.
    Plus the review's own rule, before routing (ercnet.decap_table, limit `[lint] decap_mm`): every IC and rail whose worst supply
    pin has no capacitor to ground within the limit and has no row above -> verdict "fail", parts = the IC's own capacitors on the
    rail (none: the netlist gives it no capacitor), dist_mm / nearest = the nearest capacitor of the rail, whoever owns it.
    pins = the supply pads the row was graded on (None: not known, every pad counted)."""
    from . import powerbudget as PB
    if own is None:
        own, _links = ownership(B, None, cons, spec)
    if facts is None:
        facts, mpn_map = PB.facts_for(cons, spec)
    parts, pads = B["parts"], NC.net_pads(B)

    def cap_of(ref):
        part = parts[ref]
        if not (ref.startswith("C") and part["n_pads"] == 2 and any(NC.is_ground(q["net"] or "") for q in part["pads"])):
            return None
        return cap_uf(part.get("value"))
    caps = defaultdict(list)                             # net -> [(ref, uF, pad on the net)]
    for ref in sorted(parts):
        uf = cap_of(ref)
        for q in parts[ref]["pads"] if uf else ():
            if q["net"] and not NC.is_ground(q["net"]):
                caps[q["net"]].append((ref, uf, q))
    want = defaultdict(list)                             # (ic, net) -> [decided bypass refs]
    for ref in sorted(own):
        o, uf = own[ref], cap_of(ref)
        if uf and uf <= PB.BULK_UF and o["how"] in DECIDED and PB._planned(cons, o["net"]):
            want[(o["ic"], o["net"])].append(ref)
    out = []
    for (ic, net), refs in sorted(want.items()):
        pins, kind = _supply_pads(ic, [q for q in pads[net] if q["ref"] == ic], spec, facts, mpn_map)
        d = lambda c: min(math.hypot(c["x"] - q["x"], c["y"] - q["y"]) for q in pins)      # noqa: E731
        uf = min(cap_of(r) for r in refs)
        near = sorted((round(d(c), 2), r, u) for r, u, c in caps[net] if d(c) <= PB.BYPASS_MAX_MM and u >= uf / COVER_DECADE)
        if any(u <= uf * COVER_DECADE for _d, _r, u in near):
            continue
        dist, ref = min((d(next(q for q in parts[r]["pads"] if q["net"] == net)), r) for r in refs)
        pad = min(pins, key=lambda q: math.hypot(q["x"] - parts[ref]["pos"][0], q["y"] - parts[ref]["pos"][1]))["num"]
        out.append({"ic": ic, "pad": pad, "net": net, "parts": refs, "uf": uf, "dist_mm": round(dist, 2), "limit_mm": PB.BYPASS_MAX_MM,
                    "cover": {"ref": near[0][1], "uf": near[0][2], "dist_mm": near[0][0]} if near else None, "pin_kind": kind,
                    "pins": [str(q["num"]) for q in pins] if kind == "supply" else None, "verdict": "over-target-pass" if near else "fail"})
    if (spec or {}).get("nets"):
        from . import ercnet as EN
        lim, have = EN.decap_limit(cons), {(r["ic"], r["net"]) for r in out}
        pos = {(q["ref"], str(q["num"])): (q["x"], q["y"]) for ps in pads.values() for q in ps}
        for r in EN.decap_table(spec, pos, elec=(facts, mpn_map)):
            if r["dist"] is None or r["dist"] <= lim or (r["ic"], r["net"]) in have:
                continue
            mine = sorted(ref for ref, o in own.items() if (o["ic"], o["net"]) == (r["ic"], r["net"]) and cap_of(ref))
            out.append({"ic": r["ic"], "pad": r["pin"], "net": r["net"], "parts": mine, "uf": min((cap_of(x) for x in mine), default=None),
                        "dist_mm": round(r["dist"], 2), "limit_mm": lim, "cover": None, "pin_kind": "supply", "pins": r["pins"],
                        "nearest": r["cap"], "verdict": "fail",
                        "detail": f"nearest capacitor {r['cap']}; {len(r['pins'])} supply pin(s) on the rail, " + (
                            f"{len(mine)} capacitor(s) of its own" if mine else "no capacitor of its own in the netlist")})
    return out


def rehome(B, cl, cons=None, spec=None, demand=None):
    """Per-pin demand applied to the cluster table (P5): for every pin_demand row the IC's own bypass part nearest to the pin
    leaves the cluster that holds it (the `near` rule parked it at another IC's pin, or it is far) and joins its own IC's
    cluster: served pad = the row's pad, how = "pin-demand", sure, limit from the one support table (at most the row's). A part
    already home is re-served inside its cluster when it sits at a tie-off pad while the supply pin is bare. Mutates `cl`.
    -> {ref: {from, to, pad, dist}}. A part already in its own IC's cluster is not listed (nothing to do)."""
    from . import powerbudget as PB
    parts = B["parts"]
    rows = pin_demand(B, cons, spec) if demand is None else demand
    where = {s["ref"]: c for c in cl for s in c["supports"]}
    by_ic = {c["ic"]: c for c in cl}
    out = {}
    for p in rows:
        if not p["parts"]:
            continue                                     # the netlist gives the IC no capacitor on the rail: nothing to deal
        pin = next(q for q in parts[p["ic"]]["pads"] if str(q["num"]) == str(p["pad"]) and q["net"] == p["net"])
        d = {}
        for r in p["parts"]:
            via = next(q for q in parts[r]["pads"] if q["net"] == p["net"])
            d[r] = math.hypot(via["x"] - pin["x"], via["y"] - pin["y"])
        near = sorted(d, key=lambda r: (d[r], r))
        ref = near[0]
        src = where.get(ref)
        if src is None:
            continue
        if src["ic"] == p["ic"]:
            # the part is home but the supply pin is bare: a part that serves this pin takes the pin's limit; else the nearest one parked
            # at a pad that is no supply pin (a tie-off) serves it. Never a part the owner dealt or a datasheet distance holds at its pad
            home = [x for r in near if where.get(r) is src for x in src["supports"] if x["ref"] == r and x["how"] != "explicit" and not x["edge"]]
            at = next((x for x in home if str(x["pad"]) == str(pin["num"])), None)
            if at is not None:
                at["limit"] = min(at["limit"], p["limit_mm"])
                at["target"] = min(at["target"], at["limit"])
                continue
            ref = next((x["ref"] for x in home if str(x["pad"]) not in (p.get("pins") or [str(x["pad"])])), None)
            if ref is None:
                continue
        s = next(x for x in src["supports"] if x["ref"] == ref)
        row = PB.support_row(B, cons, spec, ref, p["net"], None, ic=p["ic"], pad=pin["num"])
        row["max"] = min(row["max"], p["limit_mm"])
        row["target"] = min(row["target"], row["max"])
        dist = max(0.0, d[ref] - HALO_MM) if _pitch(parts[p["ic"]]) <= 0.5 else d[ref]
        src["supports"].remove(s)
        left = s["pad"]
        s.update(ic=p["ic"], pad=pin["num"], dist=dist, how="pin-demand", sure=True, limit=row["max"], target=row["target"], rank=9)
        dst = by_ic.get(p["ic"])
        if dst is None:
            dst = by_ic[p["ic"]] = {"ic": p["ic"], "supports": [], "regulator": False}
            cl.append(dst)
            cl.sort(key=lambda c: c["ic"])
        dst["supports"].append(s)
        dst["supports"].sort(key=lambda x: (x["rank"], -x["weight"], x["dist"], x["ref"]))
        where[ref] = dst
        out[ref] = {"from": src["ic"], "to": p["ic"], "pad": pin["num"], "dist": round(d[ref], 2), "left": left}
    return out


def unseated(cl, fixed=(), refused=None):
    """Confidently-owned support parts beyond their limit after a seating pass: [{ref, ic, pad, dist, limit, why}], why =
    "fixed" (the part may not move) or "no legal seat" (the seater found none; with `refused` {ref: check} from seat: "no legal seat: <check>"). Sorted by ref."""
    refused = refused or {}
    return sorted(({"ref": s["ref"], "ic": c["ic"], "pad": s["pad"], "dist": round(s["dist"], 2), "limit": s["limit"],
                    "why": "fixed" if s["ref"] in fixed else f"no legal seat: {refused[s['ref']]}" if s["ref"] in refused else "no legal seat"}
                   for c in cl for s in c["supports"] if s["sure"] and s["dist"] > s["limit"]),
                  key=lambda x: x["ref"])


def _pair_ground(ic, pairs, pad):
    """The ground pads the datasheet names for the input pin `pad` (layout fact cin_side: [input, ground] pad pairs), else the ground of
    every pair; [] when no pair is known. A strapped ground pin (mode, frequency select) is not the power ground."""
    mine = [p for p in pairs if p[0] == pad] or list(pairs)
    return [q for q in ic["pads"] if any(q["num"] == p[1] for p in mine)]


CIN_OFF_SIDE_MM = 100.0
CIN_TOL_MM = 1.0        # the input capacitor's courtyard stays within this much of the named pin pair's span along the package side


def _on_cin_side(ic, court, pairs, pad, pads=None):
    """Does `court` lie beyond the package courtyard on the side that carries the named pin pair(s) of input pin `pad`, with the
    capacitor's pads (their centres; its courtyard when `pads` is None) within CIN_TOL_MM of the pair along that side?"""
    ic_c = ic["court"]
    mine = [p for p in pairs if p[0] == pad] or list(pairs)
    for a, g in mine:
        pa = next((q for q in ic["pads"] if q["num"] == a), None)
        pg = next((q for q in ic["pads"] if q["num"] == g), None)
        if pa is None or pg is None:
            continue
        ox, oy = _outward(ic, pa)
        if ox:
            beyond = court[0] >= ic_c[2] - 1e-6 if ox > 0 else court[2] <= ic_c[0] + 1e-6
            lo, hi = min(pa["y"], pg["y"]) - CIN_TOL_MM, max(pa["y"], pg["y"]) + CIN_TOL_MM
            along = all(lo - 1e-6 <= q["y"] <= hi + 1e-6 for q in pads) if pads else court[1] >= lo - 1e-6 and court[3] <= hi + 1e-6
        else:
            beyond = court[1] >= ic_c[3] - 1e-6 if oy > 0 else court[3] <= ic_c[1] + 1e-6
            lo, hi = min(pa["x"], pg["x"]) - CIN_TOL_MM, max(pa["x"], pg["x"]) + CIN_TOL_MM
            along = all(lo - 1e-6 <= q["x"] <= hi + 1e-6 for q in pads) if pads else court[0] >= lo - 1e-6 and court[2] <= hi + 1e-6
        if beyond and along:
            return True
    return False


def _layout(B, ic, comp, facts, mpn_map, names):
    """The `layout` fact of the IC's part, with its input/ground pin pairs resolved to pad numbers (by pad number, spec pin name, then
    net name): {"fact", "pairs": [[in pad, ground pad]], "mpn", "src"}; None when the part has none."""
    from . import elec as EL
    mpn = EL._mpn(comp, mpn_map)
    f = (facts or {}).get(mpn) or {}
    lay = f.get("layout")
    if not isinstance(lay, dict):
        return None
    pads = B["parts"][ic]["pads"]

    def pad_of(name):
        for pick in (lambda q: q["num"] == str(name), lambda q: names.get(q["num"]) == name, lambda q: q["net"] == name):
            hit = [q["num"] for q in pads if pick(q)]
            if hit:
                return hit[0]
        return None
    pairs = []
    for pr in lay.get("cin_side") or []:
        if isinstance(pr, (list, tuple)) and len(pr) == 2:
            a, g = pad_of(pr[0]), pad_of(pr[1])
            if a is not None and g is not None:
                pairs.append([a, g])
    return {"fact": lay, "pairs": pairs, "mpn": mpn, "src": (f.get("_src") or {}).get("layout", "datasheet")}


def loop_metrics(B, c, names=None):
    """The three lengths a switching regulator's datasheet layout fixes, measured on the board model for cluster `c`
    (regulator = it has a switch-node part): {"cin_loop_mm": input-capacitor loop (input pin -> capacitor -> its ground pad ->
    the ground pad of the named pin pair, else the nearest ground pad; the shortest over the rank-1 parts), "sw_mm": IC switch pin to the farthest switch-node pad
    (the extent of the hot node), "boot_mm": bootstrap part to its pin, "fb_mm": the farthest rank-3 two-pad resistor to its
    pin}. A value is None when the cluster has no such part. Rigid moves of the whole module leave every value unchanged."""
    parts = B["parts"]
    ic = parts[c["ic"]]
    gnd = [q for q in ic["pads"] if NC.is_ground(q["net"] or "")]
    pairs = (c.get("layout") or {}).get("pairs") or []
    out = {"cin_loop_mm": None, "sw_mm": None, "boot_mm": None, "fb_mm": None}

    def dist(a, b):
        return math.hypot(a["x"] - b["x"], a["y"] - b["y"])
    for s in c["supports"]:
        part = parts[s["ref"]]
        via = next((q for q in part["pads"] if q["num"] == s["via"]), None)
        pin = next((q for q in ic["pads"] if q["num"] == s["pad"]), None)
        if via is None or pin is None:
            continue
        if s["rank"] == 1 and s["ref"].startswith("C") and gnd:
            g = next((q for q in part["pads"] if NC.is_ground(q["net"] or "")), None)
            if g is not None:
                v = dist(pin, via) + dist(via, g) + min(dist(g, q) for q in (_pair_ground(ic, pairs, s["pad"]) or gnd))
                out["cin_loop_mm"] = v if out["cin_loop_mm"] is None else min(out["cin_loop_mm"], v)
        elif s["rank"] == 0:
            v = max(dist(pin, q) for q in part["pads"] if q["net"] == s["net"])
            out["sw_mm"] = v if out["sw_mm"] is None else max(out["sw_mm"], v)
        elif s["rank"] == 2:
            v = dist(pin, via)
            out["boot_mm"] = v if out["boot_mm"] is None else max(out["boot_mm"], v)
        elif s["rank"] == 3 and s["ref"].startswith("R") and part["n_pads"] == 2:
            v = dist(pin, via)
            out["fb_mm"] = v if out["fb_mm"] is None else max(out["fb_mm"], v)
    return {k: (round(v, 3) if v is not None else None) for k, v in out.items()}


_BLOCKS = {}


def _block_of(B, cons, spec):
    """{ref: functional block} (blocks.of_board), kept per netlist: the grouping does not depend on the placement."""
    from . import blocks as BK
    key = (hash(tuple(sorted((q["ref"], str(q["num"]), q["net"] or "") for q in B["pads"]))),
           repr(sorted(((cons or {}).get("blocks") or {}).items())), repr(sorted((((cons or {}).get("schematic") or {}).get("blocks") or {}).items())),
           spec if isinstance(spec, str) else None)
    if key not in _BLOCKS:
        _BLOCKS.clear()
        try:
            _BLOCKS[key] = BK.of_board(B, cons, spec)["of"]
        except Exception:               # noqa: BLE001  (a block clash is ready's finding, not ours: no block rule then)
            _BLOCKS[key] = {}
    return _BLOCKS[key]


def _by_group(B, cons, spec, own):
    """A guessed (`spread`) support part of a planned rail that sits in the same functional block as exactly ONE source or load
    group of that rail (powerbudget.resolve_ends) serves that group: its nearest pad of the group on the net. how = "group".
    Two groups in the block, none, or a group that is itself a two-pad part: the guess stays and `ready` asks."""
    from . import powerbudget as PB
    guess = sorted(r for r, o in own.items() if o["how"] == "spread" and PB._planned(cons, o["net"]))
    if not guess:
        return
    parts, of, ends = B["parts"], _block_of(B, cons, spec), {}
    facts, mpn_map = PB.facts_for(cons, spec)
    for ref in guess:
        o = own[ref]
        net = o["net"]
        if net not in ends:
            src, loads = PB.resolve_ends(B, cons, net, spec, facts, mpn_map)
            g = defaultdict(set)
            for e in ([src] if src else []) + loads:
                for r, num in e["pads"]:
                    g[r].add(str(num))
            ends[net] = g
        same = [r for r in sorted(ends[net]) if of.get(r) is not None and of.get(r) == of.get(ref) and not _is_support(r, parts[r])]
        if len(same) != 1:
            continue
        via = next(q for q in parts[ref]["pads"] if q["num"] == o["via"])
        pin = min((q for q in parts[same[0]]["pads"] if q["net"] == net and str(q["num"]) in ends[net][same[0]]),
                  key=lambda q: math.hypot(q["x"] - via["x"], q["y"] - via["y"]))
        own[ref] = {"ic": same[0], "net": net, "pad": pin["num"], "via": o["via"], "how": "group"}


def _explicit(B, cons, own, links):
    """`[power."NET"] support = {REF = "IC.PAD"}`: the owner decided which pin the part serves; it wins over every guess."""
    parts = B["parts"]
    for net, pw in ((cons or {}).get("power") or {}).items():
        for ref, tgt in ((pw or {}).get("support") or {}).items() if isinstance(pw, dict) else ():
            ic, _, pad = str(tgt).partition(".")
            part = parts.get(ref)
            pin = next((q for q in parts.get(ic, {}).get("pads", ()) if str(q["num"]) == pad and q["net"] == net), None)
            via = next((q for q in part["pads"] if q["net"] == net), None) if part else None
            if pin and via:
                own[ref] = {"ic": ic, "net": net, "pad": pin["num"], "via": via["num"], "how": "explicit"}
                links.discard(ref)


_CAPV = re.compile(r"([\d.]+)\s*([pnuµm]?)F", re.I)
BULK_UF = 4.7


def cap_uf(value):
    m = _CAPV.search(value or "")
    if not m:
        return None
    return float(m.group(1)) * {"p": 1e-6, "n": 1e-3, "u": 1.0, "µ": 1.0, "m": 1e3, "": 1.0}[m.group(2).lower()]


BACK_PREFER_FRAC = 0.5     # a front seat farther than this share of the support's limit is compared with the back seat under the pin
BACK_GAIN_MM = 0.5         # the back seat must be this much nearer to be taken over a legal front seat
HALO_MM = 0.6           # legalise.ESC_MIN: the mandatory escape halo of a fine-pitch IC
_BOOT = re.compile(r"BOOT|BST|CBOOT", re.I)
_VIN = re.compile(r"^(VIN|VBAT|VSUP|PVIN|VI)\d*$|VIN|VBATT", re.I)


def reg_rank(s, parts, pinname, cls):
    """Regulator template priority: 0 switch node, 1 input-capacitor loop, 2 bootstrap,
    3 feedback/output/everything else (conflicts are resolved in this order)."""
    pn = pinname.get(s["pad"], "")
    # a bootstrap cap spans BOOT and SW: it is the bootstrap, not the switch-node part
    for n in s.get("nets", ()):
        if _BOOT.search(n or ""):
            return 2
    for q in parts[s["ic"]]["pads"]:
        if q["net"] in s.get("nets", ()) and _BOOT.search(pinname.get(q["num"], "")):
            return 2
    if s["cls"] == "switch_node":
        return 0
    if _BOOT.search(pn) or _BOOT.search(s["net"]):
        return 2
    if _VIN.search(pn) or _VIN.search(s["net"]):
        return 1
    return 3


def build(B, cons=None, spec=None, facts=None, mpn_map=None):
    """[{ic, supports: [{ref, net, pad, cls, weight, dist, limit, role, target, source, klass}]}], ordered:
    switch-node parts first, then by class weight, then by distance. `limit` is the max (FAIL), `target` warns:
    both come from powerbudget.support_row, the one support table."""
    from . import powerbudget as PB
    cls = NC.classify(B, cons, spec)
    own, links = ownership(B, cls, cons, spec)
    parts = B["parts"]
    if facts is None:
        facts, mpn_map = PB.facts_for(cons, spec)          # once per build (cached per manifest), never per part
    by, pads = defaultdict(list), NC.net_pads(B)
    names = NC.pin_names(spec)
    fed = lambda ic, net: fed_pads([q for q in pads[net] if q["ref"] == ic], names.get(ic, {}))       # noqa: E731
    for ref, o in own.items():
        part = parts[ref]
        sp = next(p for p in part["pads"] if p["num"] == o["via"])
        bypass = ref.startswith("C") and _is_bypass(part)
        if bypass and o["how"] != "explicit":
            live = fed(o["ic"], o["net"])
            if live and o["pad"] not in {q["num"] for q in live}:           # the nearest pad was a tied-off input
                o["pad"] = min(live, key=lambda q: math.hypot(q["x"] - sp["x"], q["y"] - sp["y"]))["num"]
        pin = next(p for p in parts[o["ic"]]["pads"] if p["num"] == o["pad"])
        info = cls.get(o["net"])
        row = PB.support_row(B, cons, spec, ref, o["net"], info, facts=facts, mpn_map=mpn_map)    # default limit (no served pin yet)
        lim = row["max"]
        planned_bulk = row["role"] == "bulk"
        sole = len({q["ref"] for q in pads[o["net"]] if NC.is_ic(q["ref"], parts[q["ref"]])}) == 1
        guess = o["how"] == "spread" and not (planned_bulk and sole)     # one IC on a planned rail: nothing to guess between
        sure, how, ic_, pad_, dist = not guess, o["how"], o["ic"], o["pad"], math.hypot(
            sp["x"] - pin["x"], sp["y"] - pin["y"])
        if o["how"] not in ("net", "explicit") and not (planned_bulk and o["how"] in DECIDED):
            # shared rail: a cap already within its limit of ANY IC pin on the rail serves that pin. Not a planned rail's bulk
            # part with a decided owner: storage belongs to the regulator or load it was sized for, wherever it sits (a bulk part
            # parked at another IC's pin is a far part, not a served pin; identical bulk parts are re-dealt in _interchange).
            best = min(((math.hypot(q["x"] - sp["x"], q["y"] - sp["y"]), q) for q in pads[o["net"]]
                        if NC.is_ic(q["ref"], parts[q["ref"]]) and (not bypass or q["num"] in {z["num"] for z in fed(q["ref"], o["net"])})),
                       key=lambda t: t[0], default=None)
            if best and best[0] <= lim:
                ic_, pad_, dist, sure, how = best[1]["ref"], best[1]["num"], best[0], True, "near"
            elif (cap_uf(part["value"]) or 0) > BULK_UF and (guess or not planned_bulk):
                sure, how = False, "bulk"          # bulk storage on an unplanned rail is not per-pin bypass
            elif planned_bulk:
                how = "bulk"                       # a planned rail's bulk part is graded against its owner's pin
        if how != "explicit" and dist > lim and re.match(r"^R\d", ref) and _on_a_logic_line(B, cls, pads, o["net"]):
            sure, how = False, "line"              # any place along the line will do: the length of the net is what counts
        row = PB.support_row(B, cons, spec, ref, o["net"], info, ic=ic_, pad=pad_, facts=facts, mpn_map=mpn_map)
        if row["role"] == "bulk" and how != "explicit" and PB.asks_no_bulk(spec, ic_, facts, mpn_map):
            sure, how = False, "bulk"              # the IC's datasheet asks for no bulk: rail storage near or far is not its part (not graded)
        by[ic_].append({
            "ref": ref, "net": o["net"], "pad": pad_, "via": o["via"], "how": how,
            "sure": sure,
            "cls": info["class"] if info else "signal", "weight": info["weight"] if info else 1.0,
            "dist": dist, "limit": row["max"], "target": row["target"], "role": row["role"], "unit": "mm",
            "source": row["source"], "klass": row["klass"], "edge": bool(row.get("edge")),
            "derived": row.get("derived", "")})
    out = []
    for ic in sorted(by):
        reg = any(s["cls"] == "switch_node" for s in by[ic])
        for s in by[ic]:
            s["ic"] = ic
            s["nets"] = [q["net"] for q in parts[s["ref"]]["pads"]]
            s["rank"] = reg_rank(s, parts, names.get(ic, {}), cls) if reg else 9
            sp = next(p for p in parts[s["ref"]]["pads"] if p["num"] == s["via"])
            pin = next(p for p in parts[ic]["pads"] if p["num"] == s["pad"])
            s["dist"] = support_dist(s, sp, pin, HALO_MM if _pitch(parts[ic]) <= 0.5 else 0.0)   # a halo is the edge of the keep-clear zone
        sup = sorted(by[ic], key=lambda s: (s["rank"], -s["weight"], s["dist"], s["ref"]))
        row = {"ic": ic, "supports": sup, "regulator": reg}
        if reg and facts:
            comp = next((x for x in (spec or {}).get("components", []) or [] if isinstance(x, dict) and x.get("ref") == ic), {"ref": ic})
            lay = _layout(B, ic, comp, facts, mpn_map, names.get(ic, {}))
            if lay:
                row["layout"] = lay
        out.append(row)
    return out, links


def graded_supports(cl, waive=(), near=()):
    """[{ref, ic, pad, dist, limit, kind, cls, how}]: the support parts the budget rows grade (the one rule, intent.support_rows and
    placegaps both read it): confidently owned, or guessed by `spread` (bulk storage is not a per-pin bypass: not graded); not
    waived and not placed by a `near` item (graded there). kind = decap | other (fluxmap._kind)."""
    from . import fluxmap as FM
    out = []
    for c in cl:
        for s in c["supports"]:
            if s["ref"] in waive or s["ref"] in near or (not s["sure"] and s["how"] != "spread"):
                continue
            out.append({"ref": s["ref"], "ic": c["ic"], "pad": s["pad"], "dist": s["dist"], "limit": s["limit"], "cls": s["cls"], "how": s["how"],
                        "kind": "decap" if FM._kind(s["ref"], s["cls"]) == "decap" else "other"})
    return out


HELD_UF = 0.01       # a capacitor to ground this large holds a level: the net is a reference and no line that switches


def _on_a_logic_line(B, cls, pads, net):
    """Is `net` a logic line that many chips share (a reset, an enable, a power-good)?  Its pull, series and readback resistors belong to the
    line and to no single chip.  A net held by a capacitor is a reference: its resistors stay with a chip."""
    if not (cls.get(net) or {}).get("reason", "").endswith(NC.FAN_OUT):
        return False
    caps = {q["ref"] for q in pads[net] if re.match(r"^C\d", q["ref"])}
    return not any((cap_uf(B["parts"][c]["value"]) or 0) >= HELD_UF and any(NC.is_ground(q["net"] or "") for q in B["parts"][c]["pads"]) for c in caps)


def far_supports(cl, waive=(), near=()):
    """The graded supports beyond their limit (plan section 4 detector): graded_supports with dist > limit."""
    return [f for f in graded_supports(cl, waive, near) if f["dist"] > f["limit"] + 1e-6]


def far_parts(cl):
    """Confidently-owned support parts beyond their limit (guessed ownership,
    `how == "spread"`, is never graded)."""
    return [(c["ic"], s) for c in cl for s in c["supports"] if s["sure"] and s["dist"] > s["limit"]]


# ---------------------------------------------------------------- seating
def _lanes(B, ic, side_ref=None):
    """Escape-lane rectangles of every pad of `ic`: from the pad's outer edge
    outward (away from the part centre), as wide as the pad's narrow side."""
    part = B["parts"][ic]
    cx = sum(p["x"] for p in part["pads"]) / len(part["pads"])
    cy = sum(p["y"] for p in part["pads"]) / len(part["pads"])
    fine = _pitch(part) <= 0.5
    L = LANE_MM[fine]
    out = []
    for p in part["pads"]:
        dx, dy = p["x"] - cx, p["y"] - cy
        horiz = abs(dx) * p["ey"] >= abs(dy) * p["ex"] if (p["ex"] and p["ey"]) else abs(dx) >= abs(dy)
        if abs(p["ex"] - p["ey"]) > 0.25 * max(p["ex"], p["ey"]):
            horiz = p["ex"] > p["ey"]
        if horiz:
            s = 1 if dx >= 0 else -1
            out.append((p["x"] + s * p["ex"] if s > 0 else p["x"] - p["ex"] - L, p["y"] - p["ey"],
                        p["x"] + p["ex"] + L if s > 0 else p["x"] - p["ex"], p["y"] + p["ey"]))
        else:
            s = 1 if dy >= 0 else -1
            out.append((p["x"] - p["ex"], p["y"] + p["ey"] if s > 0 else p["y"] - p["ey"] - L,
                        p["x"] + p["ex"], p["y"] + p["ey"] + L if s > 0 else p["y"] - p["ey"]))
    return out


def _pitch(part):
    pts = [(p["x"], p["y"]) for p in part["pads"]]
    best = 999.0
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            d = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
            if 0.01 < d < best:
                best = d
    return best


def _outward(part, pin):
    cx = sum(p["x"] for p in part["pads"]) / len(part["pads"])
    cy = sum(p["y"] for p in part["pads"]) / len(part["pads"])
    dx, dy = pin["x"] - cx, pin["y"] - cy
    n = math.hypot(dx, dy) or 1.0
    if abs(dx) >= abs(dy):
        return (1 if dx >= 0 else -1, 0)
    return (0, 1 if dy >= 0 else -1)


BRIDGE_PULL = 0.5           # a part between two pins of one IC: mm at its other end against mm at the pin it serves


def seat(B, cl, bounds=None, step=0.25, reach=8.0, log=None, keepouts=True, isolate=False, legal=None,
         strict=False, left=None, flips=None, refused=None, back=None):
    """Re-seat the movable support parts of cluster `cl` around its (fixed) IC.
    Returns {ref: (x, y, angle)}. Rigid: each part keeps its footprint; only its
    origin and rotation change. Candidate positions are tried in order of
    served-pad-to-pin distance (plus a ground-return term for caps); with `isolate` only
    the IC counts as an obstacle, so the unit is laid out as a compact macro cell and
    placed among the other parts afterwards; the first
    one that stays out of every other courtyard, the IC's escape lanes, the
    board edge and track-forbidding rule areas wins. With `legal` (legality.Legal) a seat must
    also add no violation there (same-side courtyards of through-hole parts, the real outline with its
    rounded corners, named keep-outs and side regions, no-through-hole regions). With `strict` a seat
    farther than the part's limit from its pin is refused: the part stays and is appended to `left`
    as (ref, reason). With `flips` (a set) a surface-mount part with no legal seat on its side is tried on the other side (P5b S1,
    GM.flip on the model, in place: the part stays flipped when it seats there and its ref is added to `flips`; the caller must write
    the flip, flip.flip_file); without it a part never changes side. `refused` (a dict) gets {ref: the check that refused most
    candidates}: "side closed: <keep-out>", "own escape lane", "occupied by <refs>", "board edge".
    `back` (backside.guard: callable ref -> bool, given only when `[placement] sides` lets free parts go to the back): the other side is tried
    only for a part it clears, and ALSO for a part that has a front seat when that seat is farther than BACK_PREFER_FRAC of its limit: the back
    seat directly under the owner's pin is taken when it is BACK_GAIN_MM nearer (standard practice for decaps, shorter loop).
    Without `back` the behaviour is the legacy one above (no guard, only the no-seat fallback)."""
    parts = B["parts"]
    ic = cl["ic"]
    icp = parts[ic]
    occ = GM.Hash()
    halo = _pitch(icp) <= 0.5
    for r, p in parts.items():
        if not isolate or r == ic:          # isolate: lay the unit out on its own (macro cell)
            occ.add(r, p["court"], p["side"])
    lanes = _lanes(B, ic)
    zones = [z for z in B["zones"] if z["keepout"] and z["no_tracks"] and z["pts"]] if keepouts else []
    moves = {}
    for s in cl["supports"]:
        ref = s["ref"]
        part = parts[ref]
        if part.get("locked"):
            continue
        pin = next(p for p in icp["pads"] if p["num"] == s["pad"])
        ox, oy = _outward(icp, pin)
        gnd = [p for p in icp["pads"] if NC.is_ground(p["net"])]
        pairs = (cl.get("layout") or {}).get("pairs") or []
        cin = bool(pairs) and s.get("rank") == 1 and ref.startswith("C")
        swp = s.get("rank") == 0 and isinstance(((cl.get("layout") or {}).get("fact") or {}).get("sw_mm"), (int, float))   # sw_mm is the extent
        if cin:
            gnd = _pair_ground(icp, pairs, s["pad"]) or gnd
        other = [p for p in part["pads"] if p["num"] != s["via"]]
        is_gnd_cap = bool(other and NC.is_ground(other[0]["net"]) and gnd)
        # a two-pin part between two pins of this IC (bootstrap, feed-forward, crystal load ...): both ends count, and the way between them may be under the IC
        far = [p for p in icp["pads"] if len(part["pads"]) == 2 and other and other[0]["net"] and other[0]["net"] == p["net"] and not is_gnd_cap and p["num"] != s["pad"]]
        n_d = int((max(reach, s["limit"]) if strict else reach) / step)
        base = (pin["x"] + ox * pin["ex"], pin["y"] + oy * pin["ey"])
        grid = sorted(((math.hypot(ia * step, it * step), ia * step, it * step)
                       for ia in range(-n_d if far else 0, n_d + 1) for it in range(-n_d, n_d + 1)))
        def search():
            pick, best = None, math.inf
            no = Counter()                                       # which check refused how many candidates
            for approx, d, t in grid:
                if approx > best + 2.5:
                    break
                cx = base[0] + ox * d + (-oy) * t
                cy = base[1] + oy * d + ox * t
                for ang in (0.0, 90.0, 180.0, 270.0):
                    pads, court = GM.moved(part, cx, cy, ang)
                    sp = next(p for p in pads if p["num"] == s["via"])
                    cost = math.hypot(sp["x"] - pin["x"], sp["y"] - pin["y"])
                    if is_gnd_cap:
                        op = next(p for p in pads if p["num"] != s["via"])
                        cost += 0.3 * min(math.hypot(op["x"] - g["x"], op["y"] - g["y"]) for g in gnd)
                    if far:
                        op = next(p for p in pads if p["num"] != s["via"])
                        cost += BRIDGE_PULL * min(math.hypot(op["x"] - q["x"], op["y"] - q["y"]) for q in far)
                    if swp:
                        cost = max(math.hypot(q["x"] - pin["x"], q["y"] - pin["y"]) for q in pads if q["net"] == s["net"])   # the hot node's extent
                    if cin and not _on_cin_side(icp, court, pairs, s["pad"], pads):
                        cost += CIN_OFF_SIDE_MM               # the datasheet's side ranks before pin distance; no such seat = the old seat
                    if cost >= best:
                        continue
                    if bounds and not GM.inside(court, bounds):
                        no["board edge"] += 1
                        continue
                    if any(GM.overlap(court, ln) for ln in lanes):
                        no["own escape lane"] += 1
                        continue
                    hit = next(iter(occ.hits(court, part["side"], 0.0, ignore=(ref,))), None)
                    if hit is not None:
                        no["occupied by " + str(hit)] += 1
                        continue
                    if zones and _in_zone(zones, part, court):
                        no["side closed: keep-out zone"] += 1
                        continue
                    if strict and support_dist(s, sp, pin, HALO_MM if halo else 0.0) > s["limit"] + 1e-6:
                        continue
                    if legal is not None:
                        bad = legal.part_issues(ref, court, pads)
                        if bad:
                            k, dd = bad[0]
                            no["side closed: " + str(dd) if k == "forbidden" else "board edge" if k == "outside" else
                               "occupied by " + str(dd) if k == "overlap" and dd else f"{k} {dd}".strip()] += 1
                            continue
                    pick, best = (cx, cy, ang, court, cost), cost
            return pick, (no.most_common(1)[0][0] if no else "no candidate within the limit")
        dense = (back is not None and getattr(back, "dense", False) and flips is not None and not part["tht"] and part["side"] == "F.Cu" and not swp
                 and back(ref))
        pick = None
        if dense:                                              # density-driven fill: the back first, any seat within the limit (directly under the owner's pin when it is free)
            GM.flip(part)
            if legal is not None:
                legal.refresh(ref)
            pick, why_not = search()
            if pick:
                flips.symmetric_difference_update({ref})
            else:
                GM.flip(part)
                if legal is not None:
                    legal.refresh(ref)
                if getattr(back, "only_back", False):          # the back-only pass leaves a part with no back seat exactly where it is
                    continue
        if not pick:
            pick, why_not = search()
        want = (not dense) and (pick is None or (back is not None and getattr(back, "prefer", True) and not swp and part["side"] == "F.Cu" and pick[4] > BACK_PREFER_FRAC * s["limit"]))
        if want and flips is not None and not part["tht"] and (back is None or back(ref)):
            GM.flip(part)                                        # the other side, same origin; undone when no better seat is there either
            if legal is not None:
                legal.refresh(ref)
            pick2, why2 = search()
            if pick2 and (pick is None or pick2[4] + BACK_GAIN_MM < pick[4]):
                pick = pick2
                flips.symmetric_difference_update({ref})         # flipped back to its input side = no flip to write
            else:
                GM.flip(part)
                if legal is not None:
                    legal.refresh(ref)
                if pick is None:
                    why_not = f"{why_not}; other side: {why2}"
        if pick:
            cx, cy, ang, court, cost = pick
            moves[ref] = (round(cx, 4), round(cy, 4), ang)
            occ.add(ref, court, part["side"])
            if legal is not None:                               # the seat stands on the model now: the next part of this call sees its pads and courtyard
                GM.place(part, cx, cy, ang)
                legal.refresh(ref)
            if log:
                log(f"  {ref} -> ({cx:.2f}, {cy:.2f}) {ang:g} deg  "
                    f"{s['dist']:.1f} -> {cost:.1f} mm (pin {ic}.{s['pad']})")
        else:
            if refused is not None:
                refused[ref] = why_not
            why = (f"no legal seat within its {s['limit']:g} mm limit of {ic}.{s['pad']}" if strict
                   else f"no free seat within {reach:g} mm of {ic}.{s['pad']}")
            if left is not None:
                left.append((ref, why))
            if log:
                log(f"  {ref}: {why} - left in place")
    return moves


def _in_zone(zones, part, court):
    pts = [((court[0] + court[2]) / 2, (court[1] + court[3]) / 2), (court[0], court[1]),
           (court[2], court[1]), (court[2], court[3]), (court[0], court[3])]
    return any(part["side"] in z["layers"] and any(GM.poly_has(z["pts"], x, y) for x, y in pts)
               for z in zones)


def _off_template(B, c, s):
    """A template part the layout fact rejects (P5 S3, P5b S3): an input capacitor off the named pin pair's side or with its loop over
    cin_loop_mm; a switch-node part over sw_mm; a two-pad feedback resistor over fb_mm. Only a confidently owned part."""
    lay = c.get("layout")
    if not lay or not s["sure"]:
        return False
    if s["rank"] in (0, 3) and (s["rank"] == 0 or (s["ref"].startswith("R") and B["parts"][s["ref"]]["n_pads"] == 2)):
        key = "sw_mm" if s["rank"] == 0 else "fb_mm"
        mx = lay["fact"].get(key)
        got = loop_metrics(B, {"ic": c["ic"], "supports": [s], "layout": lay})[key]
        return isinstance(mx, (int, float)) and not isinstance(mx, bool) and got is not None and got > mx
    if not lay["pairs"] or s["rank"] != 1 or not s["ref"].startswith("C"):
        return False
    icp = B["parts"][c["ic"]]
    if not _on_cin_side(icp, B["parts"][s["ref"]]["court"], lay["pairs"], s["pad"], B["parts"][s["ref"]]["pads"]):
        return True
    mx = lay["fact"].get("cin_loop_mm")
    got = loop_metrics(B, {"ic": c["ic"], "supports": [s], "layout": lay})["cin_loop_mm"]
    return isinstance(mx, (int, float)) and got is not None and got > mx


def reseat(B, cl, everything=False, guess=False, bounds=None, log=None, isolate=False, only=None,
           legal=None, strict=False, left=None, flips=None, refused=None, back=None):
    """Seat the far support parts of every cluster around their ICs (ICs never
    move). Mutates the board model B as it goes so later clusters see earlier
    moves. Parts already within their limit stay put unless `everything`;
    guessed ownership (`spread`) is skipped unless `guess`; the caller leaves the parts of `[placement] fixed`
    out with `only` (only a footprint's own lock is seen here). -> {ref: (x, y, angle)}"""
    allm = {}
    for c in cl:
        sup = [s for s in c["supports"]
               if (everything or s["dist"] > s["limit"] or _off_template(B, c, s)) and (guess or s["sure"])
               and (only is None or s["ref"] in only)]
        if not sup:
            continue
        if log:
            log(f"{c['ic']}: re-seating {len(sup)} part(s)")
        m = seat(B, dict({"ic": c["ic"], "supports": sup}, **({"layout": c["layout"]} if c.get("layout") else {})), bounds=bounds, log=log, isolate=isolate,
                 legal=legal, strict=strict, left=left, flips=flips, refused=refused, back=back)
        for ref, (x, y, a) in m.items():
            GM.place(B["parts"][ref], x, y, a)
            if legal is not None:
                legal.refresh(ref)
        allm.update(m)
    return allm


def format_text(cl, links=()):
    L = []
    for c in cl:
        L.append(f"{c['ic']}  ({len(c['supports'])} support part(s))")
        if c.get("regulator"):
            tag = {0: "switch node", 1: "input cap", 2: "bootstrap", 3: "feedback/output"}
            L.append("  regulator template: " + "; ".join(
                f"{tag[s['rank']]} {s['ref']} {s['dist']:.1f} mm" for s in c["supports"] if s["rank"] < 9))
        for s in c["supports"]:
            flag = "FAR " if s["dist"] > s["limit"] else "    "
            g = "" if s["sure"] else " (guessed owner)"
            L.append(f"  {flag}{s['ref']:6s} pin {s['pad']:>4s} {s['net']:20s} {s['cls']:11s} "
                     f"{s['dist']:6.1f} mm (limit {s['limit']:g}){g}")
    if links:
        L.append(f"chain links (series parts between two ICs, not support): {', '.join(sorted(links))}")
    return "\n".join(L)
