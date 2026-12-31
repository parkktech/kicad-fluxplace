"""Pre-route gate: is this placement worth routing? Pure text (routediag.load).

Each check yields findings {level, code, msg, refs, value, limit} with the number
and the threshold in the message. `[review] waive = ["CODE:REGEX"]` waives them
exactly like review findings (same matcher).

  NET_OVER_BUDGET      FAIL  MST length of a net > its class budget (netclass.py)
  NET_OVER_TARGET      WARN  a crystal net's total copper (MST) > the class target but inside the multi-drop allowance
  SUPPORT_PART_FAR     FAIL  confidently-owned support part beyond its limit (clusters.py)
  STAGE_PART_FAR       FAIL  gate part, driver, shunt or power diode away from its power transistor (powerstage.py); WARN over the target
  ANCHOR_MISORIENTED   FAIL  an anchor > 15 % worse than its best rotation (anchors.py)
  PIN_ESCAPE_BLOCKED   FAIL  fine-pitch pin with a foreign obstacle in its outward
                             lane within track + clearance
  PAIR_ESCAPE_BLOCKED  FAIL  a foreign pad stands in the escape apron of a controlled pair's two pins
                             (escreserve.pair_aprons: one or two via rows deep): the coupled pair cannot leave the part
  POUR_TIE_BLOCKED     WARN  an SMD pad of a plane net has no via site within reach (pads, holes, no-via areas, the edge): it can
                             only hang on the surface pour, which routing may seal (pourtie durable ties; W16 C112.2 / L300.2)
  KEEPOUT_TRAPPED      FAIL  pad inside a track-forbidding rule area
  CONGESTION           FAIL  coarse global route: demand > capacity (2 mm cells)
  COPPER_AT_EDGE       FAIL  a track or via already laid is nearer to the board edge than the project's rule
  PAD_AT_EDGE          WARN  a pad is nearer to the board edge than the project's rule (a pad on the edge itself belongs to an edge connector)
  VIA_PLACE_MISSING    WARN  pins of a placement without copper that no via fits beside: no router brings them to an inner layer (`via-room`)
  ALIGNMENT_MARKS_MISSING WARN a side with soldered chips has no three marks for the placing machine, or they stand on one line (`marks`)
  COPPER_IN_MASK_WINDOW FAIL a track or via already laid lies in a solder-mask window of another net (both follow the project's severities)
  RATSNEST_CROSSINGS   WARN  crossings between MST edges of different signal nets
  PLACE_ESCAPE_UNRESERVED FAIL  a power pin / a passive crowded by a controlled pair cannot own a via site + lane (escres.py)
  PLACEMENT_ILLEGAL    FAIL  same-side courtyard overlap, part outside the outline (edge connectors
                             may overhang by their mating side), part in a forbidden region, through-hole
                             pad in a no-through-hole region (legality.py)
  COLLISION            FAIL/WARN/INFO  one finding per footprint pair (or part x rule area, or pour piece): true-shape
                             copper overlap / clearance of different nets, keep-out (KiCad rule areas, constraint
                             keep-outs), hole in another courtyard, hole clearance, courtyard overlap, pour island;
                             each with a relevance tag (placement / routing / manufacturing / electrical / footprint).
                             Levels follow the project's DRC severities; copper overlap + keep-out always FAIL.
                             Seconds, no DRC (legality.collisions). Run by the gates only (collide=True).

    [preroute]
    cell_mm = 2.0            # congestion grid
    utilisation = 0.7        # usable fraction of a cell's track slots
    max_overflow = 0         # tolerated total overflow (track-cells)
    signal_layers = 4        # count, or a list of names ["F.Cu", "In2.Cu", ...]; or plane_layers = [...]
    anchor_tolerance_pct = 15
"""
import json
import math
import os
from collections import Counter, defaultdict

from . import anchors as AN
from . import clusters as CL
from . import geom as GM
from . import netclass as NC
from . import legality as LGL
from . import placechecks as PCK
from . import ratsnest as RN

FAIL, WARN, INFO = "FAIL", "WARN", "INFO"
CODES = ["NET_OVER_BUDGET", "NET_OVER_TARGET", "SUPPORT_PART_FAR", "STAGE_PART_FAR", "ANCHOR_MISORIENTED", "PIN_ESCAPE_BLOCKED", "PAIR_ESCAPE_BLOCKED", "POUR_TIE_BLOCKED",
         "KEEPOUT_TRAPPED", "CONGESTION", "RATSNEST_CROSSINGS", "ANCHOR_SPACING",
         "CONNECTOR_BLOCKED", "SUPPORT_MAP", "SUPPLY_NO_CAP", "BULK_NO_OWNER", "SUPPLY_NO_SOURCE", "SUPPLY_SOURCE_SMALL", "HEIGHT_REGION", "STALE_COPPER", "SIDE_POLICY",
         "PLACEMENT_ILLEGAL", "PLACE_ESCAPE_UNRESERVED", "COLLISION", "COPPER_AT_EDGE", "PAD_AT_EDGE", "VIA_PLACE_MISSING", "COPPER_IN_MASK_WINDOW",
         "AREA_NOT_LAID", "PAIR_ORDER_CROSSED", "ALIGNMENT_MARKS_MISSING"]


def _f(level, code, msg, refs=(), value=None, limit=None, cls=None):
    return {"level": level, "code": code, "msg": msg, "refs": sorted(set(refs)),
            "value": value, "limit": limit, "cls": cls}


HARD = ("rf", "switch_node", "bypass", "pair")      # budgets a move may not break


def explicit_fixed(B, cons):
    """Parts nobody may move: locked, [lock.at], [placement] fixed."""
    return ({r for r, p in B["parts"].items() if p.get("locked")}
            | set(((cons or {}).get("lock") or {}).get("at", {}))
            | set(((cons or {}).get("placement") or {}).get("fixed", [])))


# ------------------------------------------------------------------ checks
def fixed_parts(B, cons):
    """Parts the placer will not move: locked, [lock.at], [placement] fixed, mounting hardware, and
    the detected anchors (connectors, modules, rotating groups)."""
    import re
    mech = ("MH", "MK", "FID", "TP", "H")
    fx = set(explicit_fixed(B, cons))
    fx |= {r for r in B["parts"] if r.rstrip("0123456789") in mech and r[len(r.rstrip("0123456789")):].isdigit()}
    fx |= {r for a in AN.detect(B, cons) for r in a["refs"]}
    return fx


def net_over_budget(B, cls, cons=None):
    """FAIL when a net is over budget and moving parts could fix it. ANCHOR_SPACING (WARN) when the
    fixed parts alone already break the budget: the floor is the MST over the pads of fixed parts
    (a sub-tree of the net that no placement move can shorten), so a multi-pad net with only some
    pads fixed is judged on that sub-tree. A net whose length exceeds both its budget and 1.15 x
    its floor + 1 mm still FAILs for the excess the movable parts add."""
    out = []
    fixed = fixed_parts(B, cons)
    pads = NC.net_pads(B)
    for net, info in sorted(cls.items()):
        lim = NC.effective_budget(info)
        if lim is None:
            continue
        ln = NC.mst_length([NC.pad_xy(p) for p in pads[net]])
        base = info["budget"]
        if info.get("reason") in NC.TOTAL_COPPER and not info.get("override") and base < ln <= lim:
            # the multi-drop allowance (x1.5 per extra part) hid this: stray C counts every mm of the net, load-cap branch included
            out.append({**_f(WARN, "NET_OVER_TARGET",
                             f"{net} [{info['class']}, {info['reason']}]: {ln:.2f} mm of copper, target {base:g} mm "
                             f"(FAIL at the multi-drop allowance {lim:g} mm). Basis: ~0.1 pF/mm stray C against a ~1 pF load-cap tolerance; a design target, "
                             f"not a sourced hard limit: shorten it, or set [placement.budget].\"{net}\" = {{mm, reason}} from the "
                             f"part's datasheet (frequency tolerance, load capacitance)",
                             refs=sorted({p["ref"] for p in pads[net]}), value=round(ln, 2), limit=base, cls=info["class"]), "net": net})
        if ln <= lim:
            continue
        ends = sorted({p["ref"] for p in pads[net]})
        pr = f" (pair with {info['partner']})" if info["partner"] else ""
        why = f"; override: {info['override_reason']}" if info.get("override_reason") else ""
        fx = [p for p in pads[net] if p["ref"] in fixed]
        floor = NC.mst_length([NC.pad_xy(p) for p in fx]) if len(fx) >= 2 else 0.0
        if floor > lim:
            fr = sorted({p["ref"] for p in fx})
            out.append(_f(WARN, "ANCHOR_SPACING",
                          f"{net} [{info['class']}]{pr}: fixed {', '.join(fr[:4])} are {floor:.1f} mm apart "
                          f"(minimum achievable {floor:.1f} mm, budget {lim:g} mm, now {ln:.1f} mm); "
                          f"move an anchor or raise the budget{why}", refs=fr, value=round(floor, 2),
                          limit=lim, cls=info["class"]))
            if ln <= 1.15 * floor + 1.0:
                continue
            lim = floor                      # the rest of the excess is placement's
        # D71gc (owner realistic-limits rule): a crystal net's copper budget is a stray-C rule of thumb (~0.1 pF/mm), not a sourced
        # hard limit, so over it is a WARN unless the project set a per-net budget from the part's datasheet ([placement.budget])
        lvl = WARN if info.get("reason") in NC.TOTAL_COPPER and not info.get("override") else FAIL
        out.append({**_f(lvl, "NET_OVER_BUDGET",
                         f"{net} [{info['class']}]{pr}: {ln:.1f} mm, budget {lim:g} mm"
                         f"{' (rule-of-thumb budget, not a sourced hard limit: WARN)' if lvl == WARN else ''}"
                         f"{f' (the fixed parts alone need {floor:.1f})' if floor > 0 and lim == floor else ''} "
                         f"({' - '.join(ends[:4])}{'...' if len(ends) > 4 else ''}){why}",
                         refs=ends, value=round(ln, 2), limit=lim, cls=info["class"]), "net": net})
    return out


def budget_overrides(B, cls):
    """[(net, mm, reason, length mm, ok)] for every net with a [placement.budget."NET"] or
    [placement.net.NET] budget override, so the reasons are always printed."""
    pads = NC.net_pads(B)
    rows = []
    for net, info in sorted(cls.items()):
        if info.get("override") and net in pads:
            ln = NC.mst_length([NC.pad_xy(p) for p in pads[net]])
            lim = NC.effective_budget(info)
            rows.append((net, info["budget"], info.get("override_reason", ""), ln, lim is None or ln <= lim))
    return rows


def support_far(B, cons, spec):
    """FAIL over a sourced support limit (max), WARN over an unverified default limit, INFO over the target (powerbudget.support_row: role,
    limit and its source in the message)."""
    cl, _ = CL.build(B, cons, spec)
    # FAIL only at a sourced limit: a default the table itself calls unverified (bulk distance) is a WARN (realistic-limits rule)
    # a part with a hard [[intent.near]] rule is graded by that rule (as intent.support_rows does), and a missed rule fails here
    placed, missed = set(), []
    if ((cons or {}).get("intent") or {}).get("near"):
        from . import intent as IT
        hard = [n for n in IT.items(B, cons)["near"] if n["hard"]]
        placed = IT.near_refs({"near": hard})
        missed = [_f(FAIL, "SUPPORT_PART_FAR", f"hard near rule missed: {r['name']} is {r['value']:g} mm (limit {r['limit']:g} mm)",
                     refs=list(r.get("refs") or ()), value=r["value"], limit=r["limit"])
                  for r in IT.check(B, cons, spec, only_kinds={"near"}) if r["hard"] and r["met"] is False]
    lvl = lambda s: WARN if "unverified" in str(s.get("source", "")) and s.get("klass") != "REQ" else FAIL      # noqa: E731
    far = [_f(lvl(s), "SUPPORT_PART_FAR",
              f"{s['ref']} is {s['dist']:.1f} mm from {ic} pin {s['pad']} "
              f"({s['net']}, {s['cls']}, {s['role']}; limit {s['limit']:g} mm: {s['source']})",
              refs=[s["ref"], ic], value=round(s["dist"], 2), limit=s["limit"])
           for ic, s in sorted(CL.far_parts(cl), key=lambda x: -x[1]["dist"]) if s["ref"] not in placed]
    soft = [_f(INFO, "SUPPORT_PART_FAR",
               f"{s['ref']} is {s['dist']:.1f} mm from {c['ic']} pin {s['pad']} ({s['net']}, {s['role']}; over target {s['target']:g} mm, "
               f"within max {s['limit']:g} mm: {s['source']})", refs=[s["ref"], c["ic"]], value=round(s["dist"], 2), limit=s["target"])
            for c in cl for s in c["supports"] if s["sure"] and s["target"] < s["dist"] <= s["limit"]]
    return missed + far + soft


def stage_far(B, cls, cons=None):
    """FAIL: a gate part, driver, shunt or power diode beyond the limit of its power stage; WARN over the target. A pair with a hard
    [[intent.near]] rule is graded there."""
    from . import powerstage as PS
    placed = set()
    if ((cons or {}).get("intent") or {}).get("near"):
        from . import intent as IT
        placed = IT.near_refs({"near": [n for n in IT.items(B, cons)["near"] if n["hard"]]})
    return [_f(FAIL if r["dist"] > r["limit"] else WARN, "STAGE_PART_FAR",
               f"{r['ref']} is {r['dist']:.1f} mm from {r['to']} pin {r['pad']} ({r['net']}, {r['role']} of a power stage; "
               f"target {r['target']:g} mm, limit {r['limit']:g} mm)", refs=[r["ref"], r["to"]], value=round(r["dist"], 2), limit=r["limit"])
            for r in sorted(PS.rows(B, cls), key=lambda r: -r["dist"]) if r["dist"] > r["target"] and r["ref"] not in placed]


def keepout_trapped(B):
    by = defaultdict(list)
    for p in B["pads"]:
        part = B["parts"][p["ref"]]
        if p["tht"] and not p["layers"]:
            continue
        for z in B["zones"]:
            if (z["keepout"] and z["no_tracks"] and z["pts"] and p["layers"] <= z["layers"]
                    and GM.poly_has(z["pts"], p["x"], p["y"])
                    and p["ref"].upper() not in z["name"].upper()):   # the zone's own antenna
                if p["net"] and not z.get("no_pours") and LGL.poured_pad(B, p):
                    break                                              # connected through a pour the rule area allows
                by[(p["ref"], z["name"])].append(p["num"])
                break
    return [_f(FAIL, "KEEPOUT_TRAPPED",
               f"{ref} pad(s) {','.join(nums)} inside track-forbidding rule area "
               f"'{name}': no copper can reach them", refs=[ref])
            for (ref, name), nums in sorted(by.items())]


def _lane(p, part, L, w):
    """Outward lane rectangle of pad p: from its outer edge, `L` long, `w` wide."""
    cx = sum(q["x"] for q in part["pads"]) / len(part["pads"])
    cy = sum(q["y"] for q in part["pads"]) / len(part["pads"])
    dx, dy = p["x"] - cx, p["y"] - cy
    horiz = (p["ex"] > p["ey"]) if abs(p["ex"] - p["ey"]) > 0.25 * max(p["ex"], p["ey"]) \
        else abs(dx) >= abs(dy)
    if horiz:
        if dx >= 0:
            return (p["x"] + p["ex"], p["y"] - w / 2, p["x"] + p["ex"] + L, p["y"] + w / 2)
        return (p["x"] - p["ex"] - L, p["y"] - w / 2, p["x"] - p["ex"], p["y"] + w / 2)
    if dy >= 0:
        return (p["x"] - w / 2, p["y"] + p["ey"], p["x"] + w / 2, p["y"] + p["ey"] + L)
    return (p["x"] - w / 2, p["y"] - p["ey"] - L, p["x"] + w / 2, p["y"] - p["ey"])


def _escaped(B, segs, p, part=None):
    """k11: the pad already has own-net copper starting on it (a track end or a via inside the pad on a pad layer): it escaped.
    `part`: a pin laid out as several pads (same number, same net) has escaped when any of its pads has."""
    for q in ([x for x in part["pads"] if x["num"] == p["num"] and x["net"] == p["net"]] if part else [p]):
        box = (q["x"] - q["ex"], q["y"] - q["ey"], q["x"] + q["ex"], q["y"] + q["ey"])
        for k in segs.hits(box, "x"):
            s = B["segs"][k]
            if s["net"] == q["net"] and s["layer"] in q["layers"] and any(
                    box[0] - 1e-3 <= e[0] <= box[2] + 1e-3 and box[1] - 1e-3 <= e[1] <= box[3] + 1e-3 for e in (s["a"], s["b"])):
                return True
        if any(v.get("net") == q["net"] and box[0] <= v["x"] <= box[2] and box[1] <= v["y"] <= box[3] for v in B.get("vias") or ()):
            return True
    return False


def pin_escape_blocked(B, only_nets=None, partners=None, skip_escaped=False):
    """A fine-pitch (<= 0.5 mm) IC pad whose outward lane (track wide, track +
    clearance long) contains another net's pad, another part's courtyard, a
    track-forbidding rule area or existing copper of another net.
    only_nets: grade only pads of these nets (routed boards: the open nets). partners: {net: partner net}; copper of
    a pad's partner is not a blocker (a pair's own legs). skip_escaped (k11): a pad whose own track already leaves it is not
    graded (a lock beside it cannot close an escape it no longer needs)."""
    partners = partners or {}
    L, w = B["track"] + B["clearance"], B["track"]
    pads = GM.Hash(2.0)
    for i, q in enumerate(B["pads"]):
        pads.add(i, (q["x"] - q["ex"], q["y"] - q["ey"], q["x"] + q["ex"], q["y"] + q["ey"]),
                 "x")
    segs = GM.Hash(2.0)
    for i, s in enumerate(B["segs"]):
        h = s["w"] / 2
        segs.add(i, (min(s["a"][0], s["b"][0]) - h, min(s["a"][1], s["b"][1]) - h,
                     max(s["a"][0], s["b"][0]) + h, max(s["a"][1], s["b"][1]) + h), "x")
    courts = GM.Hash(5.0)
    for r, part in B["parts"].items():
        courts.add(r, part["court"], "x")
    zones = [z for z in B["zones"] if z["keepout"] and z["no_tracks"] and z["pts"]]
    out = []
    for ref, part in sorted(B["parts"].items()):
        if not NC.is_ic(ref, part, 3) or part["n_pads"] < 5 or CL._pitch(part) > 0.5:
            continue
        hits = defaultdict(list)
        for p in part["pads"]:
            if not p["net"] or p["w"] * p["h"] > 1.5:
                continue
            if only_nets is not None and p["net"] not in only_nets:
                continue
            if skip_escaped and _escaped(B, segs, p, part):
                continue
            lane = _lane(p, part, L, w)
            why = None
            for k in pads.hits(lane, "x"):
                q = B["pads"][k]
                if q["ref"] == ref and q["num"] == p["num"]:
                    continue
                if q["net"] != p["net"] and q["net"] != partners.get(p["net"]) and q["layers"] & p["layers"]:
                    why = f"pad {q['ref']}.{q['num']}"
                    break
            if not why:
                for k in segs.hits(lane, "x"):
                    s = B["segs"][k]
                    if s["net"] not in (p["net"], partners.get(p["net"])) and s["layer"] in p["layers"] and _seg_in(lane, s):
                        why = f"copper of {s['net']}"
                        break
            if not why:
                for k in courts.hits(lane, "x"):
                    if k != ref and B["parts"][k]["side"] == part["side"]:
                        why = f"courtyard of {k}"
                        break
            if not why and zones and any(p["layers"] <= z["layers"] and GM.poly_has(
                    z["pts"], (lane[0] + lane[2]) / 2, (lane[1] + lane[3]) / 2) for z in zones):
                why = "keep-out"
            if why:
                hits[why].append(p["num"])
        if hits:
            n = sum(len(v) for v in hits.values())
            top = sorted(hits.items(), key=lambda kv: -len(kv[1]))[:3]
            f = _f(FAIL, "PIN_ESCAPE_BLOCKED",
                   f"{ref}: {n} fine-pitch pin(s) blocked within {L:.2f} mm "
                   f"(track {B['track']:g} + clearance {B['clearance']:g}): "
                   + "; ".join(f"{k} (pin {','.join(v[:4])})" for k, v in top),
                   refs=[ref], value=n, limit=0)
            f["pins"] = sorted(f"{ref}.{x}" for v in hits.values() for x in v)     # PHASE3I F6: "REF.pad" of the blocked pins
            f["by"] = {f"{ref}.{x}": why for why, v in hits.items() for x in v}    # and what stands before each
            out.append(f)
    return out


ROW_MM = 0.3       # pads whose middles lie this near to one line are a row


def pair_order_crossed(B, cons=None):
    """Pairs that run from a row of pads of one part to a row of pads of another and stand in another order there, so that they cross:
    [{"parts": (a, b), "orders": (pairs as they stand at a, at b), "cross": {(pair, pair), ...}, "nets": every leg}].  Neighbours on
    one layer keep their order: only other pins, another side or turn of a part, or a change of layer uncrosses them.  Pads in more
    than one row (ball grids) and pairs with a part between are not judged."""
    from . import constraints as C, graph as G
    pads = defaultdict(lambda: defaultdict(list))                      # net -> part -> pads
    for p in B["pads"]:
        if p["net"]:
            pads[p["net"]][p["ref"]].append((p["x"], p["y"]))
    mid = lambda v: (sum(x for x, _ in v) / len(v), sum(y for _, y in v) / len(v))                # noqa: E731
    links = defaultdict(list)                                          # (part, part) -> [(name, legs, end, end)]
    for n, p in G.diff_pairs(pads, C.not_pairs(cons or {})).items():
        ends = sorted(r for r in pads[p] if len(pads[p][r]) == 1 and len(pads[n].get(r, ())) == 1)
        if len(ends) == 2 and len(pads[p]) == len(pads[n]) == 2:
            links[tuple(ends)].append((f"{p}/{n}", (p, n), *[pads[p][r] + pads[n][r] for r in ends]))
    side = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])          # noqa: E731
    out = []
    for parts, ls in sorted(links.items()):
        cross = set()
        for i, u in enumerate(ls):
            for v in ls[i + 1:]:
                rows = [any(max(abs(q[k] - w[0][k]) for q in w) <= ROW_MM for k in (0, 1)) for w in (u[2] + v[2], u[3] + v[3])]
                a, b, c, d = mid(u[2]), mid(u[3]), mid(v[2]), mid(v[3])
                if all(rows) and side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
                    cross.add((u[0], v[0]))
        if cross:
            orders = []
            for e in (2, 3):
                at = {x[0]: mid(x[e]) for x in ls}
                k = max((0, 1), key=lambda k: max(q[k] for q in at.values()) - min(q[k] for q in at.values()))
                orders.append(sorted(at, key=lambda n: at[n][k]))
            out.append({"parts": parts, "orders": tuple(orders), "cross": cross, "nets": sorted({n for x in ls for n in x[1]})})
    return out


def pair_order_text(x):
    """One finding of pair_order_crossed in words, with the order of the pairs at both ends."""
    return (f"pairs between {x['parts'][0]} and {x['parts'][1]} cross: at {x['parts'][0]} they stand {', '.join(x['orders'][0])}; at {x['parts'][1]} "
            f"{', '.join(x['orders'][1])} (each left to right or top to bottom); moving copper on one layer cannot uncross them")


def pair_escape_blocked(B, cls, cons=None):
    """A controlled pair whose two pins on a part have a foreign pad in their escape apron (escreserve.pair_aprons; parts on the
    pair's own nets are no blockers). One FAIL per part: pairs, the room each has against the room it needs, the part to move
    and by how much. Placement only: copper is the pairs stage's business."""
    from . import escreserve as ES, routerules as RR
    R = RR.rules(cons, None, B=B)
    clr, via = max(R["clearance"], B["clearance"]), R["via"]
    pads = GM.Hash(2.0)
    for i, q in enumerate(B["pads"]):
        pads.add(i, (q["x"] - q["ex"], q["y"] - q["ey"], q["x"] + q["ex"], q["y"] + q["ey"]), "x")
    by = defaultdict(list)
    for a in ES.pair_aprons(B, cls, clr, via):
        d, room, who = a["dir"], None, None
        for k in pads.hits(a["rect"], "x"):
            q = B["pads"][k]
            if q["ref"] == a["ref"] or q["ref"] in a["allow"] or q.get("np") or not (q["tht"] or q["layers"] & a["layers"]):
                continue
            box = (q["x"] - q["ex"], q["y"] - q["ey"], q["x"] + q["ex"], q["y"] + q["ey"])
            if not GM.overlap(a["rect"], box):
                continue
            near = (box[0] if d[0] > 0 else -box[2]) if d[0] else (box[1] if d[1] > 0 else -box[3])
            r = max(0.0, near - a["edge"])
            if room is None or r < room:
                room, who = r, q
        if who is not None and a["depth"] - room > 0.005:
            by[a["ref"]].append((a, room, who))
    out = []
    for ref, hits in sorted(by.items()):
        side = {(1, 0): "E", (-1, 0): "W", (0, 1): "S", (0, -1): "N"}
        need = defaultdict(float)
        for a, room, q in hits:
            need[(q["ref"], side[a["dir"]])] = max(need[(q["ref"], side[a["dir"]])], a["depth"] - room)
        f = _f(FAIL, "PAIR_ESCAPE_BLOCKED",
               f"{ref}: {len(hits)} controlled pair(s) cannot leave their pins: "
               + "; ".join(f"{'/'.join(a['nets'])} (pins {','.join(a['pins'])}) has {room:.2f} mm to pad {q['ref']}.{q['num']}, needs "
                           f"{a['depth']:.2f} ({a['rows']} via row(s))" for a, room, q in hits[:4])
               + " -> " + ", ".join(f"move {r} >= {v:.2f} mm {s_}" for (r, s_), v in sorted(need.items())),
               refs=[ref] + sorted({q["ref"] for _a, _r, q in hits}), value=len(hits), limit=0, cls="pair")
        f["pins"] = sorted(f"{ref}.{n}" for a, _r, _q in hits for n in a["pins"])
        f["pair_nets"] = sorted({n for a, _r, _q in hits for n in a["nets"]})
        f["moves"] = [{"ref": r, "dir": s_, "mm": round(v, 3)} for (r, s_), v in sorted(need.items())]
        out.append(f)
    return out


POUR_TIE_REACH = 1.4               # mm: = pourtie.REACH_MM, the farthest tie via from its pad


def pour_tie_blocked(B, cons=None):
    """An SMD pad of a net that owns a plane layer needs a via into that plane (pourtie's durable tie): the pour on its own routing
    layer is whatever routing leaves of it.  Placement only (no copper counted): a pad with no via site within POUR_TIE_REACH - the
    barrel off every pad (clearance to other nets), off drilled holes, outside no-via rule areas and inside the outline, and a
    straight stub to it that clears other-net pads - is reported, one WARN per part with the pads that crowd it."""
    from . import routerules as RR
    _sig, planes = layer_split(B, cons)
    nets = {z["net"] for z in B["zones"] if z["net"] and not z["keepout"] and set(z["layers"]) & set(planes)}
    if not nets:
        return []
    R = RR.rules(cons, None, B=B)
    clr, via, trk = max(R["clearance"], B["clearance"]), R["via"], R["track"]
    box = lambda q: (q["x"] - q["ex"], q["y"] - q["ey"], q["x"] + q["ex"], q["y"] + q["ey"])
    pads = GM.Hash(2.0)
    for i, q in enumerate(B["pads"]):
        pads.add(i, box(q), "x")
    novia = [z for z in B["zones"] if z["keepout"] and z["no_vias"] and z["pts"]]
    gap = lambda r, x, y: math.hypot(max(r[0] - x, 0.0, x - r[2]), max(r[1] - y, 0.0, y - r[3]))
    by = defaultdict(list)
    for p in B["pads"]:
        if p["net"] not in nets or p["tht"] or p.get("np") or min(p["ex"], p["ey"]) >= via:
            continue                                     # a pad two vias wide (thermal pad) takes its via in its own copper
        reach = POUR_TIE_REACH + min(p["ex"], p["ey"])
        near = [B["pads"][k] for k in pads.hits((p["x"] - reach - 1, p["y"] - reach - 1, p["x"] + reach + 1, p["y"] + reach + 1), "x")]
        r0 = max(0.8, min(p["ex"], p["ey"]) + via / 2 + clr)
        free, crowd = False, set()
        for r in (r0, r0 + 0.3, r0 + 0.6):
            for k in range(12):
                x, y = p["x"] + r * math.cos(k * math.pi / 6), p["y"] + r * math.sin(k * math.pi / 6)
                if not GM.in_outline(B, (x - via / 2 - clr, y - via / 2 - clr, x + via / 2 + clr, y + via / 2 + clr)) \
                        or any(GM.poly_has(z["pts"], x, y) for z in novia):
                    continue
                hit = [q for q in near if gap(box(q), x, y) < via / 2 + (clr if q["net"] != p["net"] or q["tht"] else 0.0)]
                n = max(1, int(r / 0.1))
                hit += [q for q in near if q["net"] != p["net"] and (q["tht"] or q["layers"] & p["layers"]) and any(
                    gap(box(q), p["x"] + (x - p["x"]) * j / n, p["y"] + (y - p["y"]) * j / n) < trk / 2 + clr for j in range(n + 1))]
                if not hit:
                    free = True
                    break
                crowd.update(q["ref"] for q in hit if q["ref"] != p["ref"])
            if free:
                break
        if not free:
            by[p["ref"]].append((p, sorted(crowd)))
    out = []
    for ref, hits in sorted(by.items()):
        crowd = sorted({c for _p, cs in hits for c in cs})
        out.append(_f(WARN, "POUR_TIE_BLOCKED",
                      f"{ref}: pad(s) {', '.join(sorted({q['num'] for q, _c in hits}))} of plane net {hits[0][0]['net']} have no via site "
                      f"within {POUR_TIE_REACH} mm (only the surface pour ties them; routing can seal it)"
                      + (f" -> make room beside {ref}: crowded by {', '.join(crowd[:6])}" if crowd else ""),
                      refs=[ref] + crowd, value=len(hits), limit=0, cls="pour"))
        out[-1]["pins"] = sorted(f"{ref}.{q['num']}" for q, _c in hits)
    return out


def _seg_in(r, s):
    """Does a track segment (with its width) touch rectangle r?"""
    (ax, ay), (bx, by), h = s["a"], s["b"], s["w"] / 2
    n = max(1, int(math.hypot(bx - ax, by - ay) / 0.05))
    for i in range(n + 1):
        t = i / n
        x, y = ax + (bx - ax) * t, ay + (by - ay) * t
        if r[0] - h <= x <= r[2] + h and r[1] - h <= y <= r[3] + h:
            return True
    return False


# ------------------------------------------------------------------ ratsnest
def routed_edges(B, cls):
    """[(net, a, b)] the ratsnest of every non-rail net (ratsnest.py: the placer searches the same one)."""
    return RN.board_edges(B, cls)


def ratsnest_crossings(edges):
    return RN.crossings(edges)


def layer_split(B, cons=None):
    """(signal layers, plane layers) as counted by the congestion model and by the pairs lay.  Decided by, in order:
    `[preroute] signal_layers = ["F.Cu", ...]` / `plane_layers = [...]` (names); the stackup's planes (`[stackup] planes` or the profile's:
    a layer the designer made a plane, whatever copper it also carries); else the pour test: an INNER layer is a plane when one netted
    zone's polygon covers >= 90 % of the outline box (a partial pour, or one on an outer layer, is routable copper)."""
    pc = (cons or {}).get("preroute", {})
    cu = list(B["copper"])
    if isinstance(pc.get("signal_layers"), list):
        sig = [l for l in cu if l in pc["signal_layers"]]
        return sig, [l for l in cu if l not in sig]
    if isinstance(pc.get("plane_layers"), list):
        return [l for l in cu if l not in pc["plane_layers"]], [l for l in cu if l in pc["plane_layers"]]
    try:
        from . import zgeom as ZG
        planes = [l for l in (ZG.resolve_stack(cons)[1] or []) if l in cu[1:-1]]
    except Exception:                                    # noqa: BLE001 - no stackup in the constraints: the pour test decides
        planes = []
    if planes:
        return [l for l in cu if l not in planes], [l for l in cu if l in planes]
    x0, y0, x1, y1 = B["bbox"]
    board = max((x1 - x0) * (y1 - y0), 1e-6)
    plane = set()
    for z in B["zones"]:
        p = z["pts"]
        if z["net"] and not z["keepout"] and len(p) >= 3:
            a = abs(sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1] for i in range(len(p)))) / 2
            if a >= 0.9 * board:
                plane |= {l for l in z["layers"] if l in cu[1:-1]}
    return [l for l in cu if l not in plane], [l for l in cu if l in plane]


def is_routed(B):
    """A board whose routing is done or nearly: at most a quarter of its multi-pad nets still have an open connection.  The coarse-route
    congestion estimate predicts the routing; on a routed board it is information, not a verdict."""
    from . import routeconn as RC
    nets = {}
    for p in B["pads"]:
        if p["net"] and not p.get("np"):
            nets[p["net"]] = nets.get(p["net"], 0) + 1
    multi = [n for n, k in nets.items() if k >= 2]
    if not multi:
        return False
    opn = RC.text_open(B)
    return sum(1 for n in multi if opn.get(n)) <= len(multi) / 4


def signal_layer_count(B, cons=None):
    pc = (cons or {}).get("preroute", {})
    if isinstance(pc.get("signal_layers"), int):
        return int(pc["signal_layers"])
    return max(2, len(layer_split(B, cons)[0]))


def congestion(B, cls, cons=None):
    """Coarse global route: each non-rail net's MST as L-shapes (the less loaded
    orientation) on a cell grid; capacity per cell = signal layers * track slots,
    half per direction, derated by pads and rule areas and by `utilisation`."""
    pc = (cons or {}).get("preroute", {})
    cell = float(pc.get("cell_mm", 2.0))
    util = float(pc.get("utilisation", 0.7))
    nl = signal_layer_count(B, cons)
    x0, y0, x1, y1 = B["bbox"]
    nx, ny = int((x1 - x0) / cell) + 1, int((y1 - y0) / cell) + 1
    slots = cell / (B["track"] + B["clearance"])
    blocked = defaultdict(float)             # (i, j) -> blocked fraction summed over layers
    per_layer = nl
    outside = set()                          # refs with a pad beyond the outline's grid: clamped, reported

    def cell_of(x, y):
        i, j = int((x - x0) // cell), int((y - y0) // cell)
        return min(max(i, 0), nx - 1), min(max(j, 0), ny - 1), not (0 <= i < nx and 0 <= j < ny)

    for p in B["pads"]:
        if cell_of(p["x"], p["y"])[2]:
            outside.add(p["ref"])
            continue                         # a pad off the board blocks no routing cell
        area = max(0.0, 4 * p["ex"] * p["ey"])
        i, j = int((p["x"] - x0) / cell), int((p["y"] - y0) / cell)
        frac = area / (cell * cell)
        blocked[(i, j)] += frac * (per_layer if p["tht"] else 1.0)
    for z in B["zones"]:
        if z["keepout"] and z["no_tracks"] and z["pts"]:
            for i in range(nx):
                for j in range(ny):
                    if GM.poly_has(z["pts"], x0 + (i + .5) * cell, y0 + (j + .5) * cell):
                        blocked[(i, j)] += per_layer
    cap = {}
    for i in range(nx):
        for j in range(ny):
            c = max(0.0, (per_layer - min(per_layer, blocked[(i, j)])) * slots * util / 2.0)
            cap[(i, j)] = c
    H, V = defaultdict(float), defaultdict(float)

    def cells(a, b, hfirst):
        ai, aj, _ = cell_of(*a)
        bi, bj, _ = cell_of(*b)
        mid = (bi, aj) if hfirst else (ai, bj)
        hs, vs = [], []
        for (p, q) in (((ai, aj), mid), (mid, (bi, bj))):
            if p[1] == q[1]:
                hs += [(i, p[1]) for i in range(min(p[0], q[0]), max(p[0], q[0]) + 1)]
            else:
                vs += [(p[0], j) for j in range(min(p[1], q[1]), max(p[1], q[1]) + 1)]
        return hs, vs

    edges = routed_edges(B, cls)
    for net, a, b in sorted(edges, key=lambda e: (-round(math.hypot(e[1][0] - e[2][0], e[1][1] - e[2][1]), 6), e)):
        best = None
        for hf in (True, False):
            hs, vs = cells(a, b, hf)
            worst = max([H[c] / max(cap[c], .01) for c in hs] + [V[c] / max(cap[c], .01) for c in vs] + [0])
            if best is None or worst < best[0]:
                best = (worst, hs, vs)
        for c in best[1]:
            H[c] += 1
        for c in best[2]:
            V[c] += 1
    over = {}
    for c in cap:
        o = max(0.0, H[c] - cap[c]) + max(0.0, V[c] - cap[c])
        if o > 0:
            over[c] = o
    return {"cells": len(cap), "cell_mm": cell, "layers": nl,
            "layer_names": layer_split(B, cons)[0] if not isinstance(pc.get("signal_layers"), int) else [], "overflow_cells": len(over), "outside_refs": sorted(outside),
            "overflow": round(sum(over.values()), 1), "demand": len(edges),
            "worst": sorted(((round(o, 1), round(x0 + (i + .5) * cell, 1), round(y0 + (j + .5) * cell, 1))
                             for (i, j), o in over.items()), reverse=True)[:10]}


def congestion_findings(rep, cons=None):
    lim = float((cons or {}).get("preroute", {}).get("max_overflow", 0))
    if rep["overflow"] <= lim:
        return []
    w = rep["worst"][0] if rep["worst"] else None
    from . import autoroute as AR                 # the whole-board engine answers in seconds what this map estimates, and KiCad judges its copper
    return [_f(WARN if AR.config(cons).get("enable") is True else FAIL, "CONGESTION",
               f"coarse route over capacity: {rep['overflow_cells']} of {rep['cells']} cells "
               f"({rep['cell_mm']:g} mm cells, {rep['layers']} signal layers: {', '.join(rep.get('layer_names') or [])}), overflow {rep['overflow']:g} "
               f"track-cells > {lim:g}; worst {w[0]:g} at ({w[1]}, {w[2]})" if w else "over capacity",
               value=rep["overflow"], limit=lim)]


# ------------------------------------------------------------------ gate
def use_plan(cons):
    """`[route_ready] use_plan` (default FALSE: placement-only calibration of the plan is 10-41 %): the gate also runs plan-route
    (planroute.py).  Its findings are WARN unless `[route_ready] plan_gate = "fail"` (then the plan verdict predicate blocks).  Only the gate
    entry points ask for it (plan=True); optimisers that call run() per move do not."""
    v = ((cons or {}).get("route_ready") or {}).get("use_plan", False)
    return bool(v)


def plan_gate_fail(cons):
    return str(((cons or {}).get("route_ready") or {}).get("plan_gate", "warn")).lower() == "fail"


def waived_pin_findings(B, cons):
    """FANOUT_PIN_WAIVED (WARN): a pin the user accepted as un-escapable (`[fanout] waive`, or the REF.PIN that
    `[floorplan] waive_fail` names) stays a WARN here until its net has copper on the pin: a segment end or a via of the
    net inside the pad (grown by half the track width). Pieces of one pin count together."""
    from . import fanout as FO
    pats, _names = FO.waivers(cons)
    if not pats:
        return []
    keys = {}
    for q in B["pads"]:
        if q["net"] and FO.is_waived(q["ref"], q["num"], pats):
            keys.setdefault((q["ref"], str(q["num"])), []).append(q)
    out = []
    for (ref, num), ps in sorted(keys.items()):
        net = ps[0]["net"]
        if any(_on_pad(B, q, net) for q in ps):
            continue
        out.append(_f(WARN, "FANOUT_PIN_WAIVED",
                      f"{ref}.{num} {net}: WAIVED - left for the router (the net has no copper on this pin yet)", refs=[ref]))
    return out


def laid_copper(B):
    """Tracks and vias on the board that KiCad refuses whatever is routed next: no router moves what is laid (or locked)."""
    from . import escapeplan as EP
    out, sev, rule = [], B.get("severities"), B.get("edge_clearance", 0.0)
    items = [("via", v["net"], (v["x"], v["y"]), (v["x"], v["y"]), v["d"] / 2, None) for v in B["vias"]]
    items += [("track", s["net"], s["a"], s["b"], s["w"] / 2, s["layer"]) for s in B["segs"]]

    def say(code, kind, bad, what):
        if bad:
            level = LGL._LEVEL.get((sev or {}).get(kind, "error"), FAIL)
            where = ", ".join(f"{k} {n} at {a[0]:.3f} {a[1]:.3f}{x}" for k, n, a, x in bad[:5])
            out.append(_f(level, code, f"{len(bad)} laid item(s) {what}: {where}{' ...' if len(bad) > 5 else ''}", value=len(bad), limit=rule if kind == "copper_edge_clearance" else 0))
    near = []
    for k, n, a, b, r, _ in items if rule > 0 else ():
        gap = min((EP._seg_seg_gap(a, b, p, q) for p, q in B["edge"]), default=9e9) - r
        if gap < rule - 1e-4:
            near.append((k, n, a, f" ({gap:.3f} mm)"))
    say("COPPER_AT_EDGE", "copper_edge_clearance", near, f"nearer than {rule:g} mm to the board edge")
    far = []
    for q in B.get("pads", ()) if rule > 0 else ():
        if q.get("np") or not q["layers"]:
            continue
        core, r = GM.pad_shape(q)
        rim = list(zip(core, core[1:] + core[:1]))
        gap = min((EP._seg_seg_gap(a, b, p, e) for a, b in rim for p, e in B["edge"]), default=9e9) - r
        if 1e-4 < gap < rule - 1e-4:
            far.append(f"{q['ref']}.{q['num']} ({gap:.3f} mm)")
    if far and LGL._LEVEL.get((sev or {}).get("copper_edge_clearance", "error"), FAIL) in (FAIL, WARN):
        out.append(_f(WARN, "PAD_AT_EDGE", f"{len(far)} pad(s) nearer than {rule:g} mm to the board edge: {', '.join(far[:6])}{' ...' if len(far) > 6 else ''}; "
                      "move the part, no router can", value=len(far), limit=rule))
    bare = []
    for w in B.get("mask_open", []):
        grow, box = w.get("grow", 0.0), [f(p[i] for p in w["pts"]) for f in (min, max) for i in (0, 1)]
        inside = [(k, n, a, f" ({w['name']})") for k, n, a, b, r, l in items
                  if (l is None or l in w["layers"]) and min(a[0], b[0]) - r - grow < box[2] and max(a[0], b[0]) + r + grow > box[0]
                  and min(a[1], b[1]) - r - grow < box[3] and max(a[1], b[1]) + r + grow > box[1]
                  and any(GM.poly_near(w["pts"], a[0] + (b[0] - a[0]) * t / m, a[1] + (b[1] - a[1]) * t / m, r + grow - 1e-4)
                          for m in [max(1, int(math.dist(a, b) / 0.1))] for t in range(m + 1))]
        if w["owner"] or len({x[1] for x in inside}) > 1:         # one net alone in a window bridges nothing
            bare += [x for x in inside if x[1] != w["owner"]]
    say("COPPER_IN_MASK_WINDOW", "solder_mask_bridge", bare, "in a solder-mask window of another net")
    return out


def alignment_marks(B):
    """Asked before the route: afterwards there is often no bare round place left for them."""
    from . import marks as MK
    return [_f(WARN, "ALIGNMENT_MARKS_MISSING", f"{s}: {why}: the machine that places the parts finds the board by three round marks; run `marks` "
               "before the route", value=n, limit=MK.NEED) for s, n, why in MK.missing(B)]


def via_places(B, cons):
    """Counted before the first track: afterwards the same pins look like jams of the router, and hours go into them."""
    if B["vias"] or B["segs"] or len(B.get("copper") or ()) < 3:
        return []
    from . import viaroom as VR
    need, shut = VR.shut_pins(B, cons)
    if not shut:
        return []
    by = Counter(r for r, _ in shut)
    worst_ = ", ".join(f"{r} {n}" for r, n in sorted(by.items(), key=lambda x: (-x[1], x[0]))[:6])
    return [_f(WARN, "VIA_PLACE_MISSING", f"{len(shut)} of {need} pins have no place for a via beside them, most at {worst_}: run `via-room` before "
               "the fanout, no router can open them", value=len(shut), limit=0)]


def surface_pins(board):
    """-> (pins, routed). The SURFACE_ONLY pins a fan-out left for the router, as [{ref, pin, net}]. Read from `<board>.surface.json`
    (written by the route stage next to the routed board: routed=True) when present, else from the fan-out sidecar
    `<board>.fanout.json` (routed=False). Missing or unreadable -> ([], False)."""
    base = os.path.splitext(board or "")[0]
    p = base + ".surface.json"
    if os.path.exists(p):
        try:
            d = json.load(open(p))
            return [dict(x) for x in d.get("pins", [])], True
        except (OSError, ValueError):
            return [], True
    p = base + ".fanout.json"
    if os.path.exists(p):
        try:
            d = json.load(open(p))
            return [{"ref": s["ref"], "pin": str(s["pin"]), "net": s["net"]} for s in d.get("surface", [])], False
        except (OSError, ValueError, KeyError):
            return [], False
    return [], False


def surface_status(B, pins):
    """-> [{ref, pin, net, connected}]: a SURFACE_ONLY pin is connected when a pad piece of it carries copper of its net."""
    keyed = defaultdict(list)
    for q in B["pads"]:
        keyed[(q["ref"], str(q["num"]))].append(q)
    out = []
    for p in pins:
        pads = keyed.get((p["ref"], str(p["pin"])), [])
        out.append(dict(p, connected=any(_on_pad(B, q, p["net"]) for q in pads)))
    return out


def surface_findings(B, pins, routed):
    """Route-ready (routed=False): every SURFACE_ONLY pin is listed (WARN, not yet connected or already connected).
    After routing (routed=True): a SURFACE_ONLY pin with no copper on its pad is FANOUT_PIN_UNROUTED (FAIL); a connected one is INFO."""
    out = []
    for s in surface_status(B, pins):
        ref = f"{s['ref']}.{s['pin']}"
        if routed and not s["connected"]:
            out.append(_f(FAIL, "FANOUT_PIN_UNROUTED",
                          f"{ref} {s['net']}: SURFACE_ONLY pin left for the router, net still not connected to its pad", refs=[s["ref"]]))
        elif routed:
            out.append(_f(INFO, "FANOUT_PIN_SURFACE_ONLY", f"{ref} {s['net']}: SURFACE_ONLY, connected by the router", refs=[s["ref"]]))
        else:
            state = "connected by fan-out copper" if s["connected"] else "not connected yet (route pending)"
            out.append(_f(WARN, "FANOUT_PIN_SURFACE_ONLY", f"{ref} {s['net']}: SURFACE_ONLY, {state}", refs=[s["ref"]]))
    return out


def _on_pad(B, q, net):
    """Copper of `net` is on pad q: a track (its ends or its body, not only its ends) or a via whose copper shape touches the pad
    shape (geom.pad_shape: circle, oval, roundrect, trapezoid, rect at the absolute angle)."""
    from . import geom as GM
    pad = GM.pad_shape(q)
    for s in B["segs"]:
        if s["net"] == net and GM.shape_gap(([tuple(s["a"]), tuple(s["b"])], s["w"] / 2), pad) <= 1e-9:
            return True
    for v in B["vias"]:
        if v["net"] == net and GM.shape_gap(([(v["x"], v["y"])], v["d"] / 2), pad) <= 1e-9:
            return True
    return False


def run(B, cons=None, spec=None, waivers=(), anchors=True, plan=False, escape=True, collide=False, surface=None,
        board_path=None):
    """-> (findings, scorecard). Findings already have waivers applied.  plan=True adds the PLAN_* findings
    (escape planner + global router, copper of the board respected) and card["plan"].  collide=True adds the
    grouped COLLISION findings (legality.collisions; the gates set it, the optimisers' score does not need it)."""
    from . import review as R
    cons = cons or {}
    cls = NC.classify(B, cons, spec)
    f = []
    f += net_over_budget(B, cls, cons)
    f += support_far(B, cons, spec)
    f += stage_far(B, cls, cons)
    if anchors:
        f += AN.findings(B, cons, spec, cls)
    f += pin_escape_blocked(B, skip_escaped=True)        # a pad its own copper already leaves needs no escape lane (routed boards)
    f += pair_escape_blocked(B, cls, cons)
    f += [_f(WARN, "PAIR_ORDER_CROSSED", pair_order_text(x) + ": swap pairs where the part allows it, turn the part or plan a layer change",
             refs=x["parts"], value=len(x["cross"]), limit=0) for x in pair_order_crossed(B, cons)]
    f += pour_tie_blocked(B, cons)
    f += keepout_trapped(B)
    f += waived_pin_findings(B, cons)
    f += laid_copper(B)
    if surface is not None:                       # (pins, routed) from surface_pins(board): SURFACE_ONLY pins are listed / checked
        f += surface_findings(B, surface[0], surface[1])
    f += PCK.connector_blocked(B, cons)
    f += PCK.supply_caps(B, cons, spec)
    f += PCK.supply_sources(B, cons)
    f += PCK.height_regions(B, cons)
    f += PCK.stale_copper(B)
    f += PCK.side_policy(B, cons, spec)
    f += LGL.findings(B, cons)
    if collide:
        f += LGL.collisions(B, cons)
        f += via_places(B, cons)
        f += alignment_marks(B)
    plan_v = None
    if plan:
        from . import planroute as PL
        PRES = PL.run(B, cons, spec, ignore_routing=False, cls=cls)
        plan_v = PL.verdict(PRES)
        for x in PL.rank(PRES["findings"]):
            lvl = FAIL if (plan_gate_fail(cons) and PL.is_hard_failure(x, PRES["pr"])) else WARN
            f.append(_f(lvl, x["code"],
                        x["msg"] + (f" -> {x['suggestion']}" if x.get("suggestion") else ""),
                        refs=[x["part"]] if x.get("part") else x.get("parts", []), value=x.get("value", x.get("overflow")),
                        limit=x.get("limit", 0)))
    try:
        from . import escres as ER
        f += ER.findings(B, cons, spec, cls) if escape else []      # escape=False: the same score, seconds faster (wlrefine.py)
    except ImportError:                                  # a broken installation is no finding of this board
        raise
    except Exception as e:                               # noqa: BLE001 - a check that could not run is never a pass, and no waiver covers it
        f.append({**_f(FAIL, "PLACE_ESCAPE_UNRESERVED", f"escape reservation could not run: {type(e).__name__}: {e}"), "not_run": True})
    cg = congestion(B, cls, cons)
    f += congestion_findings(cg, cons)
    if cg.get("outside_refs"):
        f.append(_f(WARN, "PLACE_OUTSIDE_OUTLINE",
                    f"{len(cg['outside_refs'])} part(s) have pads outside the board outline's routing grid "
                    f"(congestion clamps them to the edge): {', '.join(cg['outside_refs'])}",
                    refs=cg["outside_refs"], value=len(cg["outside_refs"])))
    edges = routed_edges(B, cls)
    xc = ratsnest_crossings(edges)
    f.append(_f(WARN, "RATSNEST_CROSSINGS", f"{xc} crossing(s) between ratsnest edges of different nets",
                value=xc))
    waivers = list(waivers) + list((cons.get("review") or {}).get("waive", []))
    f = [x for x in f if not R._waived(x, waivers)]
    from . import fpcheck as FC                     # footprint geometry: never waived (FP_* / LANDPATTERN_*)
    if board_path:
        f += FC.check_board(board_path, cons)
    f += FC.refused_waivers(waivers)
    from . import autoroute as AR                   # a waiver does not make the engine take the board
    f += [_f(FAIL, "AREA_NOT_LAID", f"{n} has a filled area the routing engine would not lay again, so it refuses the board: {cure}") for n, cure in AR.area_findings(B, cons)]
    pads = NC.net_pads(B)
    weighted = sum(info["weight"] * NC.mst_length([NC.pad_xy(p) for p in pads[n]])
                   for n, info in cls.items())
    card = {"weighted_ratsnest_mm": round(weighted, 1), "congestion": cg, "crossings": xc,
            "counts": {c: sum(1 for x in f if x["code"] == c) for c in CODES},
            "fail": sum(1 for x in f if x["level"] == FAIL),
            "warn": sum(1 for x in f if x["level"] == WARN)}
    if plan_v is not None:
        card["plan"] = plan_v
        for k, c in plan_v["counts"].items():
            card["counts"][k] = c
    card["overrides"] = [{"net": n, "mm": mm, "reason": r, "length": round(ln, 1), "ok": ok}
                         for n, mm, r, ln, ok in budget_overrides(B, cls)]
    card["block_mm"] = round(PCK.block_mm(B, spec, cons), 1)
    card["score"] = score(f, card)
    return f, card


# ---- the ONE objective: every optimiser minimises this, the gate prints it --------------
W_HARD, W_SOFT, W_SUPPORT, W_STRUCT, W_CONG, W_XING, W_ANCHOR, W_BLOCK = 20.0, 3.0, 5.0, 500.0, 25.0, 0.05, 300.0, 0.5


def score(findings, card):
    """score = class-weighted ratsnest mm
             + 20  x mm over budget of rf/switch_node/bypass/pair nets      (HARD)
             +  3  x mm over budget of other nets                           (soft)
             +  5  x mm support parts sit beyond their limit
             + 500 x (PIN_ESCAPE_BLOCKED + PAIR_ESCAPE_BLOCKED + KEEPOUT_TRAPPED + CONNECTOR_BLOCKED + HEIGHT_REGION FAILs + each PLACEMENT_ILLEGAL violation)
             + 25  x congestion overflow (track-cells)
             + 0.05 x ratsnest crossings
             + 300 x ANCHOR_MISORIENTED
             + 0.5 x block bounding-box half-perimeters (mm), only when blocks are defined
    Lower is better. Waived findings do not count (the gate has already dropped them)."""
    t = card["weighted_ratsnest_mm"]
    for x in findings:
        c = x["code"]
        over = max(0.0, (x["value"] or 0) - (x["limit"] or 0))
        if c == "NET_OVER_BUDGET":
            t += (W_HARD if x.get("cls") in HARD else W_SOFT) * over
        elif c in ("SUPPORT_PART_FAR", "STAGE_PART_FAR"):
            t += W_SUPPORT * over
        elif c == "PLACEMENT_ILLEGAL":
            t += W_STRUCT * (x["value"] or 1)
        elif c in ("PIN_ESCAPE_BLOCKED", "PAIR_ESCAPE_BLOCKED", "KEEPOUT_TRAPPED", "CONNECTOR_BLOCKED") or (
                c == "HEIGHT_REGION" and x["level"] == FAIL):
            t += W_STRUCT
        elif c == "ANCHOR_MISORIENTED":
            t += W_ANCHOR
    t += W_CONG * card["congestion"]["overflow"] + W_XING * card["crossings"] + W_BLOCK * card.get("block_mm", 0.0)
    return round(t, 1)


def worst(findings, n=10, per_code=4):
    """The n worst FAILs by overshoot (value / limit), at most `per_code` per code."""
    def key(x):
        if x["value"] is not None and x["limit"]:
            return -(x["value"] / x["limit"])
        return -1e9 if x["code"] == "CONGESTION" else -(x["value"] or 0)
    seen, out = defaultdict(int), []
    for x in sorted([x for x in findings if x["level"] == FAIL], key=key):
        if seen[x["code"]] < per_code:
            seen[x["code"]] += 1
            out.append(x)
    return out[:n]


def format_text(findings, card, title=""):
    L = [f"ROUTE-READY {title}".rstrip(),
         f"  score (single objective, lower=better) : {card['score']:.0f}",
         f"  class-weighted ratsnest length : {card['weighted_ratsnest_mm']:.0f} mm",
         f"  ratsnest crossings             : {card['crossings']}",
         f"  congestion                     : overflow {card['congestion']['overflow']:g} in "
         f"{card['congestion']['overflow_cells']} cell(s) ({card['congestion']['layers']} signal layers: "
         f"{', '.join(card['congestion'].get('layer_names') or [])})"]
    for c in CODES:
        L.append(f"  {c:20s} {card['counts'][c]}")
    if card.get("plan"):
        p = card["plan"]
        L.append(f"  plan-route                     : PLAN_SCORE {p['score']:g} {p['result']}  "
                 + ", ".join(f"{k} {v}" for k, v in sorted(p["counts"].items())))
    if card.get("overrides"):
        L.append("  budget overrides in effect:")
        for o in card["overrides"]:
            L.append(f"    {o['net']:18s} {('none' if o['mm'] is None else format(o['mm'], 'g') + ' mm'):>8s}  now {o['length']:.1f} mm "
                     f"{'ok' if o['ok'] else 'OVER'}  - {o['reason'] or '(no reason given)'}")
    col = [x for x in findings if x["code"] == "COLLISION"]
    if col:
        L.append(f"  collisions (by footprint pair; {sum(x['level'] == FAIL for x in col)} FAIL):")
        for x in col[:10]:
            L.append(f"    {x['level']:4s} [{','.join(x.get('relevance', []))}] {x['msg'][:220]}")
        if len(col) > 10:
            L.append(f"    ... {len(col) - 10} more (--all / --json)")
    L.append("  worst 10:")
    for x in worst(findings):
        L.append(f"    {x['code']:19s} {x['msg']}")
    L.append(f"  RESULT: {'NOT READY' if card['fail'] else 'ready'} ({card['fail']} FAIL, {card['warn']} WARN)")
    return "\n".join(L)
