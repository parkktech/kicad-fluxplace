"""Datasheet-driven electrical checks on the SPEC netlist (no board needed, so they run in the parts-first stage, before placement).

Per-part facts live in the datasheet manifest (`<datasheets>/datasheets.json`), under the part's existing entry:
    {"TPS2051CDBVR": {"file": ..., "sha256": ..., "facts": {"vin_min": {"value": 4.5, "source": "TPS2051CDBVR.pdf#p5"}, ...}}}
Add one with `fluxplace parts-fact MPN vin_min=4.5 vin_max=5.5 supply_pins='["IN"]' --source TPS2051CDBVR.pdf#p5`.
Every fact carries the page it came from; a fact with no source is ignored (reported as such), never trusted.
A part with no hand fact for a key takes it from its component dossier (dossier.elec_facts: verified supply range, decoupling distance,
contact rating; source "file.pdf#pN (dossier)").

Fact keys
  vin_min, vin_max   V   recommended supply range of the pins in `supply_pins` (list of pin names or numbers); a number, or {pin: V} when pins differ
  no_supply          bool  true: the part has no supply pin (TVS array, passive divider); the datasheet page says what it is
  no_bulk            bool  true: the part asks for a pin bypass only, no bulk capacitor of its own (rail bulk is not assigned to it)
  supply_pins        []  which pins the range / `i_max_ma` apply to
  i_max_ma           mA  maximum supply current (a number for the first supply pin, or {pin: mA})
  i_out_max_a        A   rated output current of a regulator / switch (the source limit)
  decap_mm bulk_mm   mm  datasheet limit, pad of the bypass / bulk capacitor to the supply pin it serves (number, or {pin: mm} as i_max_ma;
                         powerbudget.supports: a datasheet figure replaces the derived and default limits; REQ, never printed as a default)
  contact_a          A   per-contact current rating of a connector or socket
  v_rated            V   voltage rating of a capacitor / device where the value text has none
  pin_io             {}  {pin name or number: {"pull": "up"|"down", "drive": "push_pull"|"open_drain"}}: an internal pull resistor on the pin,
                         or the stated output stage; read by lint.control_pins (a net an internal pull defines needs no resistor)
  pin_rules          []  [{"pin": "ILIM", "rule": "needs_resistor"|"must_float", "allow_net_of": "IN", "level": "WARN",
                           "note": "..."}]  a configuration pin that must not sit directly on a rail / ground

Constraint keys read (all optional; a check without its inputs reports "not evaluated", never a silent pass)
  [power."NET"]  nominal_v min_v max_v surge_v   rail voltage (SUPPLY_RANGE, CAP_VOLTAGE_MARGIN)
                 source = "U102"  source_a = 2.0  load_extra_ma = 120   (SOURCE_OVERLOAD; source_a overrides the part's i_out_max_a)
                 input_eff = 0.93   regulator efficiency, with the rail's current and nominal_v this is its input power (FUSE_SIZING)
  [fuse]         rating_a v_min also_v = [6.0] continuous_pct = 0.75 rerate = 1.0 (rerate: fraction of rating usable at [env] temp_max_c) extra_w
  [elec]         cap_margin = 1.25  source_warn_pct = 10
  [nets.NAME]    role = "signal"    declares a net a signal, not a power rail (power.unknown_rails skips it)

SUPPLY_RANGE from a dossier fact (model-read, page-verified) is a WARN until a parts-fact confirms it.
SUPPLY_RANGE_UNKNOWN (WARN): an IC (U*/Y*) with a pin on a declared [power] rail and no vin_min/vin_max fact; add one with parts-fact.
Codes: SUPPLY_RANGE SUPPLY_RANGE_UNKNOWN SOURCE_OVERLOAD CONTACT_CURRENT FUSE_SIZING PIN_STRAP CAP_VOLTAGE_MARGIN (FAIL/WARN), ELEC_NOT_EVALUATED (INFO).

Port and isolation knowledge (docs/KNOWLEDGE.md; both grade FAIL only on a cited datasheet fact):
  PORT_DC_TOLERANCE  every net on a `[ports] connectors` connector (foreign equipment plugs in there) is held at `dc_min_v`; each part on it,
                     behind a ferrite / inductor, or one resistor away must stand that voltage without conducting. FAIL: a TVS / ESD
                     array above its `vrwm_v` (or at / over `vbr_min_v`), a zener at / over `vz_v`, an IC pin over `abs_max_in_v`
                     (directly or at the computed divider voltage), a capacitor under its rating, a unidirectional clamp
                     (`bidirectional` false) on an AC net. WARN: the fact is missing (named), a unidirectional clamp on a port whose
                     `low_v` nobody stated, an IC behind a series resistor with no leg to ground whose clamp current is over
                     `clamp_derate` of the pin's `clamp_ma` (FAIL over `clamp_ma` itself; WARN too when that fact is missing). A clamp to ground
                     behind a series resistor may conduct when `vbr_min_v`, `vbr_max_v` and `clamp_w` are known: its heat is graded
                     against `clamp_w` the same way, and the other parts there see its hot upper voltage. INFO: one row per net
                     with every margin. Ground and declared [power] rails are skipped (SUPPLY_RANGE / CAP_VOLTAGE_MARGIN own them).
  ISOLATION_FIT      a bus transceiver (a `cm_range_v` fact, or CANH/CANL pin names) against `[env] ground_offset_v`: not `isolated`
                     and the offset over its receiver common-mode range = FAIL; `isolated` with `[env] same_ground = true` and the
                     offset x `[elec] iso_margin` (2) inside the range = INFO "isolation may be unnecessary".
  facts   vrwm_v vbr_min_v vbr_max_v vz_v (V), clamp_w (W, steady power rating of a clamp as printed), bidirectional isolated (bool), abs_max_in_v (V, number or {pin: V, "all": V}), clamp_ma (mA, absolute maximum current into a pin), cm_range_v (+-V of the receiver)
  [ports] connectors = ["J1", "J2*"]   refs (globs) of the connectors that leave the product; none listed = not evaluated (INFO)
          dc_min_v = 12                DC every port pin must stand; default from `[env] transient`: auto-12v -> 12, auto-24v -> 24, else not evaluated
          low_v = 0                    lowest voltage a port pin sees vs board ground (negative: it swings below ground); unset = unknown
          clamp_derate = 0.1           share of an absolute-maximum pin current (`clamp_ma`) a series-fed pin may carry at dc_min_v
          ac_nets = ["^LINE_"]         regexes of nets that carry AC (audio pairs by name are AC already: netclass.pair_kind)
          [ports.J2] dc_min_v low_v    per-connector override
  [env]   ground_offset_v = 2          worst ground difference to the far bus nodes, steady or transient (same battery and chassis in a
                                       vehicle: about 2 V; separate supplies, long runs, motor drives: tens of volts); unset = not evaluated
          same_ground = true           the product and every bus node share one supply and one ground reference
Nothing here names a board, a reference or an MPN.
"""
import json
import math
import os
import re

CODES = ("SUPPLY_RANGE", "SOURCE_OVERLOAD", "CONTACT_CURRENT", "FUSE_SIZING", "PIN_STRAP", "CAP_VOLTAGE_MARGIN", "SUPPLY_RANGE_UNKNOWN", "ELEC_NOT_EVALUATED",
         "PORT_DC_TOLERANCE", "ISOLATION_FIT")
FACT_KEYS = ("no_supply", "no_bulk", "vin_min", "vin_max", "supply_pins", "i_max_ma", "i_out_max_a", "contact_a", "v_rated", "pin_rules", "pin_io", "decap_mm", "bulk_mm", "layout",
             "vrwm_v", "vbr_min_v", "vbr_max_v", "clamp_w", "vz_v", "bidirectional", "abs_max_in_v", "clamp_ma", "cm_range_v", "isolated")
_GND = re.compile(r"^(GND\w*|AGND|DGND|PGND|VSS\w*|EARTH|0V)$", re.I)
_POWER = re.compile(r"^(\+?\d+V\d*\w*|V(CC|DD|BAT|BATT|IN|BUS)\w*)$", re.I)
_VRATE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*V(?![\w])", re.I)


def _f(level, code, msg, refs=()):
    return {"level": level, "code": code, "msg": msg, "refs": sorted(set(refs))}


# ------------------------------------------------------------------ the fact store (inside datasheets.json)
def load_facts(ds_dir):
    """{mpn: {key: value}} - only facts that cite a source."""
    from . import partdocs as PD, dossier as DO
    out = {}
    for mpn, ent in (PD.load_manifest(ds_dir) if ds_dir else {}).items():
        if not isinstance(ent, dict):
            continue
        dos = DO.load(mpn, ent.get("sha256")) if ent.get("sha256") else None
        hand = ent.get("facts") or {}
        auto = DO.elec_facts(dos) if dos else {}
        supply = {"vin_min", "vin_max", "supply_pins"}                                # the supply range is one fact: all hand or all dossier
        if hand.keys() & supply:
            auto = {k: v for k, v in auto.items() if k not in supply}
        fx = {**auto, **hand}                                                         # a hand-entered fact wins over the dossier's
        if not fx:
            continue
        ok = {k: v["value"] for k, v in fx.items() if isinstance(v, dict) and v.get("source") and "value" in v}
        if ok:
            ok["_src"] = {k: v["source"] for k, v in fx.items() if isinstance(v, dict) and v.get("source") and "value" in v}
            out[mpn] = ok
    return out


def _coerce(s):
    try:
        return json.loads(s)
    except ValueError:
        return s


_NOT_DIGITS = ("page", "derived", "derivation")      # keys of a dict fact that are bookkeeping, not datasheet figures


def _numbers(key, v):
    """[(name, number)] a fact claims the cited page states: a scalar, or the numbers of a dict fact (nested too). A dict fact's
    `derived` (list of its keys, or true for all) marks values the page does not state (D71do): they are not digit-checked."""
    if isinstance(v, bool):
        return []
    if isinstance(v, (int, float)):
        return [(key, v)]
    if not isinstance(v, dict):
        return []
    d = v.get("derived")
    skip = set(_NOT_DIGITS) | (set(v) if d is True else {str(x) for x in d} if isinstance(d, (list, tuple)) else set())
    out = []
    for k2, v2 in v.items():
        if k2 not in skip:
            out += _numbers(f"{key}.{k2}", v2)
    return out


def set_facts(ds_dir, mpn, kv, source, check_page=True, force=False):
    """Write facts (key -> value) for `mpn` with a `file.pdf#pN` citation. -> (written, warnings). Raises ValueError on a bad cite.
    A numeric value whose digits are not on the cited page is refused unless force (the page is the evidence)."""
    from . import partdocs as PD
    f, pages = PD.parse_source(source)
    if not f or not pages:
        raise ValueError("source must name a file and a page: file.pdf#p7")
    path = f if os.path.isabs(f) else os.path.join(ds_dir, f)
    if not os.path.isfile(path):
        raise ValueError(f"cited file not found: {path}")
    man = PD.load_manifest(ds_dir)
    if mpn not in man:
        raise ValueError(f"{mpn}: not in {PD.MANIFEST} (fetch/adopt its datasheet first)")
    warn = []
    text = PD.page_text(path, pages) if check_page else None
    for k, v in kv.items():
        if k not in FACT_KEYS:
            raise ValueError(f"unknown fact '{k}' (known: {', '.join(FACT_KEYS)})")
        if text is not None:
            for name, n in _numbers(k, v):
                if not re.search(r"(?<![\d.])" + re.escape(f"{n:g}") + r"(?![\d])", text):
                    msg = f"{mpn} {name}={n:g}: that number is not on {f} page(s) {pages}"
                    if not force:
                        raise ValueError(msg + " (use --force if the page states it another way; a value the page does not state is `derived`)")
                    warn.append(msg)
        man[mpn].setdefault("facts", {})[k] = {"value": v, "source": source}
    tmp = PD.manifest_path(ds_dir) + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(man, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, PD.manifest_path(ds_dir))
    return sorted(kv), warn


# ------------------------------------------------------------------ spec helpers
def _nets(spec):
    n = (spec or {}).get("nets") or {}
    if isinstance(n, dict):
        return {k: [tuple(p) for p in v] for k, v in n.items()}
    return {x[0] if not isinstance(x, dict) else x.get("name"): [tuple(p) for p in (x[1] if not isinstance(x, dict) else x.get("pins", []))] for x in n}


def _names(comp, pin):
    """The pin's names: as written, its pinmap pad, and every pinmap name that maps to the same pad."""
    pm = (comp or {}).get("pinmap") or {}
    pin = str(pin)
    pad = pm.get(pin, pin)
    pad = str(pad[0] if isinstance(pad, (list, tuple)) and pad else pad)
    return {pin, pad} | {k for k, v in pm.items() if str(v) == pad}


def _pin_net(comp, nets_by_ref, pinname):
    for n, pins in nets_by_ref.get(comp["ref"], {}).items():
        for p in pins:
            if str(pinname) in _names(comp, p):
                return n
    return None


def _index(spec):
    nets = _nets(spec)
    by_ref = {}
    for n, pins in nets.items():
        for r, p in pins:
            by_ref.setdefault(r, {}).setdefault(n, []).append(p)
    return nets, by_ref


def _mpn(c, mpn_map):
    return c.get("mpn") or (mpn_map or {}).get(c.get("ref"))


def _rail(cons, net):
    p = ((cons or {}).get("power") or {}).get(net)
    return p if isinstance(p, dict) else {}


def _vrange(p):
    lo = p.get("min_v", p.get("nominal_v"))
    hi = p.get("max_v", p.get("nominal_v"))
    return (float(lo) if lo is not None else None, float(hi) if hi is not None else None)


def _is_gnd(n):
    return bool(n and _GND.match(n.split("/")[-1]))


def _short(refs, n=10):
    refs = sorted(refs)
    return ", ".join(refs[:n]) + (f" (+{len(refs) - n})" if len(refs) > n else "")


# ------------------------------------------------------------------ the checks
def _lim(v, pin):
    """A limit given as one number for all supply pins, or {pin: number}."""
    if isinstance(v, dict):
        v = v.get(pin)
    return float(v) if v is not None else None


def check_supply_range(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    out = []
    unknown = []
    for c in spec.get("components", []):
        mpn = _mpn(c, mpn_map)
        fx = facts.get(mpn) or {}
        if fx.get("no_supply"):
            continue                    # a passive / protection part with no supply pin, stated by its datasheet: nothing to range-check
        if "vin_min" not in fx and "vin_max" not in fx:
            if c["ref"][:1] in ("U", "Y"):
                on_rail = [n for n in by_ref.get(c["ref"], {}) if not _is_gnd(n) and any(v is not None for v in _vrange(_rail(cons, n)))]
                if on_rail:
                    unknown.append(f"{c['ref']} {mpn or c.get('value', '')} ({', '.join(sorted(on_rail)[:3])})")
                else:
                    noeval.setdefault("SUPPLY_RANGE", {}).setdefault("no supply-range fact", []).append(f"{c['ref']} {mpn or c.get('value', '')}")
            continue
        for sp in fx.get("supply_pins") or []:
            net = _pin_net(c, by_ref, sp)
            if net is None:
                continue
            p = _rail(cons, net)
            lo, hi = _vrange(p)
            if lo is None and hi is None:
                noeval.setdefault("SUPPLY_RANGE", {}).setdefault("rail voltage not declared in [power.*]", []).append(f"{c['ref']}.{sp} on {net}")
                continue
            vmin, vmax = _lim(fx.get("vin_min"), sp), _lim(fx.get("vin_max"), sp)
            bad = []
            if lo is not None and vmin is not None and lo < vmin - 1e-9:
                bad.append(f"rail goes down to {lo:g} V, part needs >= {vmin:g} V")
            if hi is not None and vmax is not None and hi > vmax + 1e-9:
                bad.append(f"rail goes up to {hi:g} V, part allows <= {vmax:g} V")
            if bad:
                srcs = (facts.get(mpn) or {}).get("_src", {})
                src = srcs.get("vin_min") or srcs.get("vin_max") or ""
                out.append(_f("WARN" if "(dossier)" in src else "FAIL", "SUPPLY_RANGE", f"{c['ref']} ({mpn}) pin {sp} on {net} (rail {_fmt(lo)}..{_fmt(hi)} V, part {_fmt(vmin)}..{_fmt(vmax)} V"
                              + (f", {src}" if src else "") + "): " + "; ".join(bad), refs=[c["ref"]]))
    if unknown:
        out.append(_f("WARN", "SUPPLY_RANGE_UNKNOWN", f"{len(unknown)} IC(s) on a declared rail have no datasheet supply-range fact "
                      f"(parts-fact MPN vin_min= vin_max= supply_pins=): {_short(unknown)}", refs=[u.split(" ")[0] for u in unknown]))
    return out


def _fmt(v):
    return "?" if v is None else f"{v:g}"


def per_pin(fx, key):
    """{pin: value} of a per-pin fact: a number applies to the first supply pin, a dict is already per pin ({} when absent)."""
    v = fx.get(key)
    if v is None:
        return {}
    sps = fx.get("supply_pins") or []
    return dict(v) if isinstance(v, dict) else ({sps[0]: v} if sps else {})


def _loads(spec, facts, mpn_map, by_ref):
    """{net: [(ref, mA)]} from i_max_ma facts."""
    out = {}
    for c in spec.get("components", []):
        fx = facts.get(_mpn(c, mpn_map)) or {}
        for pin, ma in per_pin(fx, "i_max_ma").items():
            net = _pin_net(c, by_ref, pin)
            if net:
                out.setdefault(net, []).append((c["ref"], float(ma)))
    return out


def check_source_overload(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    out = []
    comps = {c["ref"]: c for c in spec.get("components", [])}
    loads = _loads(spec, facts, mpn_map, by_ref)
    warn_pct = float(((cons or {}).get("elec") or {}).get("source_warn_pct", 10))
    for net, p in sorted(((cons or {}).get("power") or {}).items()):
        if not isinstance(p, dict) or not (p.get("source") or p.get("source_a")):
            continue
        src = p.get("source")
        sa = p.get("source_a")
        if sa is None and src in comps:
            sa = (facts.get(_mpn(comps[src], mpn_map)) or {}).get("i_out_max_a")
        if sa is None:
            noeval.setdefault("SOURCE_OVERLOAD", {}).setdefault("source rating unknown", []).append(net)
            continue
        ls = loads.get(net, [])
        tot = sum(m for _r, m in ls) + float(p.get("load_extra_ma", 0) or 0)
        lim = float(sa) * 1000.0
        if tot > lim:
            lvl = "FAIL"
        elif tot > lim * (1 - warn_pct / 100.0):
            lvl = "WARN"
        else:
            continue
        top = ", ".join(f"{r} {m:g}" for r, m in sorted(ls, key=lambda x: -x[1])[:5])
        out.append(_f(lvl, "SOURCE_OVERLOAD", f"{net}: loads sum {tot:g} mA ({len(ls)} part(s) from facts"
                      + (f" + {float(p['load_extra_ma']):g} declared" if p.get("load_extra_ma") else "") + f": {top}) vs source "
                      f"{src or ''} {lim:g} mA ({'over' if lvl == 'FAIL' else 'within ' + format(warn_pct, 'g') + ' % of'} its limit)",
                      refs=[x for x in [src] if x] + [r for r, _m in ls[:6]]))
    return out


def current_a(p):
    from . import power as PW
    return PW.current_a(p)


def _branch_a(cons, net, ref):
    """Current of the rail branch that ends at part `ref`: the `[[dcdrop]]` rows of `net` whose `to` names it (REF or REF.PIN), summed.
    None when no row gives one."""
    tot = None
    for r in (cons or {}).get("dcdrop") or ():
        if r.get("net") == net and r.get("current_a") is not None and any(str(t).split(".")[0] == ref for t in r.get("to") or ()):
            tot = (tot or 0.0) + float(r["current_a"])
    return tot


def check_contact_current(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    out = []
    for c in spec.get("components", []):
        mpn = _mpn(c, mpn_map)
        ca = (facts.get(mpn) or {}).get("contact_a")
        if ca is None:
            continue
        for net, pins in by_ref.get(c["ref"], {}).items():
            p = _rail(cons, net)
            need = current_a(p) if p else None
            if not need:
                continue
            n = len(pins)
            cap = n * float(ca) * float(p.get("contact_derate", 1.0))
            cont = p.get("continuous_ma")                      # contacts carry the continuous current; bursts come from local bulk caps
            cont = float(cont) / 1000.0 if cont is not None else need
            what = "the rail's " + ("continuous_ma" if cont != need else "max_current/load")
            br = _branch_a(cons, net, c["ref"])                # the connector carries its own branch, not the rail total
            if br is not None and br < need:
                need, cont, what = br, min(cont, br), f"its [[dcdrop]] branch current (rail total {need:g} A)"
            if cap < cont - 1e-9:
                out.append(_f("FAIL", "CONTACT_CURRENT", f"{c['ref']} ({mpn}) carries {net}: {n} contact(s) x {float(ca):g} A = {cap:g} A "
                              f"< {cont:g} A {what}", refs=[c["ref"]]))
            elif cap < need - 1e-9 and not p.get("burst_cite"):
                out.append(_f("WARN", "CONTACT_CURRENT", f"{c['ref']} ({mpn}) carries {net}: {n} contact(s) = {cap:g} A >= continuous {cont:g} A "
                              f"but < burst {need:g} A (max_current); set burst_cite = \"<bulk-cap / datasheet cite>\" once the local bulk caps cover it", refs=[c["ref"]]))
    return out


def check_fuse(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    fu = (cons or {}).get("fuse")
    if not isinstance(fu, dict) or not fu.get("rating_a"):
        return []
    pw = 0.0
    parts = []
    for net, p in ((cons or {}).get("power") or {}).items():
        if isinstance(p, dict) and p.get("input_eff") and current_a(p) and p.get("nominal_v"):
            w = current_a(p) * float(p["nominal_v"]) / float(p["input_eff"])
            pw += w
            parts.append(f"{net} {current_a(p):g} A x {float(p['nominal_v']):g} V / {float(p['input_eff']):g} = {w:.1f} W")
    pw += float(fu.get("extra_w", 0) or 0)
    if not parts:
        noeval.setdefault("FUSE_SIZING", {}).setdefault("no rail has input_eff", []).append("[fuse]")
        return []
    env = (cons or {}).get("env") or {}
    rating = float(fu["rating_a"]) * float(fu.get("rerate", 1.0))
    cont = float(fu.get("continuous_pct", 0.75))
    out = []
    vs = [(float(fu["v_min"]), True)] if fu.get("v_min") else []
    vs += [(float(v), False) for v in fu.get("also_v", [])]
    if not vs:
        noeval.setdefault("FUSE_SIZING", {}).setdefault("no [fuse] v_min", []).append("[fuse]")
    for v, hard in vs:
        i = pw / v
        if i > rating:
            lvl = "FAIL" if hard else "WARN"
        elif i > rating * cont:
            lvl = "WARN"
        else:
            continue
        out.append(_f(lvl, "FUSE_SIZING", f"input {pw:.1f} W = {i:.2f} A at {v:g} V ({'stated minimum' if hard else 'sensitivity, no stated minimum'}) vs "
                      f"{float(fu['rating_a']):g} A fuse x rerate {float(fu.get('rerate', 1.0)):g} (at {env.get('temp_max_c', '?')} C) = {rating:g} A "
                      f"usable, {cont * 100:g} % continuous = {rating * cont:.2f} A [{'; '.join(parts)}]"))
    return out


def check_pin_strap(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    out = []
    for c in spec.get("components", []):
        fx = facts.get(_mpn(c, mpn_map)) or {}
        for r in fx.get("pin_rules") or []:
            pin = r.get("pin")
            net = _pin_net(c, by_ref, pin)
            if net is None:
                continue
            direct = _is_gnd(net) or bool(_rail(cons, net)) or bool(_POWER.match(net))
            lvl = r.get("level", "WARN")
            if r.get("rule") == "must_float":
                if len(nets.get(net, [])) > 1:
                    out.append(_f(lvl, "PIN_STRAP", f"{c['ref']}.{pin} on {net}: datasheet says leave it open. {r.get('note', '')}".strip(), refs=[c["ref"]]))
                continue
            if r.get("rule") == "needs_resistor" and direct:
                ok_net = None
                if r.get("allow_net_of"):
                    ok_net = _pin_net(c, by_ref, r["allow_net_of"])
                if ok_net and net == ok_net:
                    out.append(_f("INFO", "PIN_STRAP", f"{c['ref']}.{pin} tied to {net} (same net as {r['allow_net_of']}): documented special "
                                  f"mode. {r.get('note', '')}".strip(), refs=[c["ref"]]))
                else:
                    out.append(_f(lvl, "PIN_STRAP", f"{c['ref']}.{pin} sits directly on {net}; the datasheet wants a resistor here. "
                                  f"{r.get('note', '')}".strip(), refs=[c["ref"]]))
    return out


def _cap_rating(c, facts, mpn_map):
    fx = facts.get(_mpn(c, mpn_map)) or {}
    if fx.get("v_rated") is not None:
        return float(fx["v_rated"]), "fact"
    m = _VRATE.search(str(c.get("value", "")))
    return (float(m.group(1)), "value text") if m else (None, None)


def check_cap_margin(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    out = []
    margin = float(((cons or {}).get("elec") or {}).get("cap_margin", 1.25))
    for c in spec.get("components", []):
        if not re.match(r"^C\d", c["ref"]):
            continue
        rv, src = _cap_rating(c, facts, mpn_map)
        for net in by_ref.get(c["ref"], {}):
            if _is_gnd(net):
                continue
            p = _rail(cons, net)
            _lo, hi = _vrange(p)
            if hi is None:
                continue
            if rv is None:
                noeval.setdefault("CAP_VOLTAGE_MARGIN", {}).setdefault("capacitor has no voltage rating", []).append(c["ref"])
                continue
            surge = p.get("surge_v")
            if rv < hi or (surge and rv < float(surge)):
                out.append(_f("FAIL", "CAP_VOLTAGE_MARGIN", f"{c['ref']} {c.get('value', '')} rated {rv:g} V ({src}) on {net} "
                              f"{'max ' + format(hi, 'g') + ' V' if rv < hi else 'surge ' + format(float(surge), 'g') + ' V'}", refs=[c["ref"]]))
            elif rv < hi * margin:
                out.append(_f("WARN", "CAP_VOLTAGE_MARGIN", f"{c['ref']} {c.get('value', '')} rated {rv:g} V ({src}) on {net} max {hi:g} V: "
                              f"{rv / hi:.2f}x, want >= {margin:g}x", refs=[c["ref"]]))
    return out

# ------------------------------------------------------------------ ports: what foreign equipment may put on a pin
_PORT_DC = {"auto-12v": 12.0, "auto-24v": 24.0}     # INF: nominal system voltage of the declared `[env] transient` class
_BUS_PINS = re.compile(r"^CAN_?[HL]\d*$", re.I)


def _port_cfg(cons, ref):
    """(dc_min_v, low_v) of a port connector: [ports.REF] > [ports] > the [env] transient class (dc only)."""
    ports = (cons or {}).get("ports") or {}
    own = ports.get(ref) if isinstance(ports.get(ref), dict) else {}
    dc = own.get("dc_min_v", ports.get("dc_min_v", _PORT_DC.get(str(((cons or {}).get("env") or {}).get("transient", "")).lower())))
    low = own.get("low_v", ports.get("low_v"))
    return (float(dc) if dc is not None else None, float(low) if low is not None else None)


def _two_pin(c, by_ref, prefix):
    """The part's two nets when it is a two-pin part of that reference class, else None."""
    nets = by_ref.get(c["ref"], {})
    return list(nets) if re.match(prefix, c["ref"]) and sum(len(p) for p in nets.values()) == 2 and len(nets) == 2 else None


def check_port_dc(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    import fnmatch
    from .lint import _ohms
    from .netclass import pair_kind
    code = "PORT_DC_TOLERANCE"
    ports = (cons or {}).get("ports") or {}
    comps = {c["ref"]: c for c in spec.get("components", [])}
    conns = sorted(r for r in comps if any(fnmatch.fnmatchcase(r, g) for g in ports.get("connectors") or ()))
    if not conns:
        noeval.setdefault(code, {}).setdefault("no `[ports] connectors` (the connectors that leave the product)", []).append("constraints")
        return []
    ac_rx = [re.compile(x) for x in ports.get("ac_nets") or ()]
    derate = float(ports.get("clamp_derate", 0.1))          # INF: share of an absolute-maximum pin current a port may inject for good
    out, seen = [], set()

    def other(ref, net):
        return next(n for n in by_ref[ref] if n != net)

    def ohms(ref):
        return _ohms(str(comps[ref].get("value", "")))

    for j in conns:
        v, low = _port_cfg(cons, j)
        if v is None:
            noeval.setdefault(code, {}).setdefault("no `[ports] dc_min_v` and no `[env] transient` class to take it from", []).append(j)
            continue
        for net in sorted(by_ref.get(j, {})):
            if _is_gnd(net) or _rail(cons, net) or (net, v, low) in seen:
                continue
            seen.add((net, v, low))
            ac = pair_kind(net) == "audio" or any(r.search(net) for r in ac_rx)
            ok, refs = [], set()

            def bad(level, ref, text):
                out.append(_f(level, code, f"{ref} on {net} ({j}, {v:g} V DC): {text}", refs=[ref, j]))

            def shunt(m):
                """The clamp to ground that holds net m behind the port's series resistors: (ref, hot upper voltage, A, W, rating W), or None.
                Needs both ends of the breakdown voltage and the steady power rating as facts; 10 % each way covers temperature."""
                rs = [ohms(r) for r, _ in nets.get(m, ()) if r in comps and not comps[r].get("dnp") and _two_pin(comps[r], by_ref, r"^R\d")
                      and other(r, m) in level0]
                if not rs or not all(rs):
                    return None
                worst, held = max(v, -(low or 0.0)), []
                for r, _ in nets.get(m, ()):
                    fx = facts.get(_mpn(comps.get(r) or {"ref": r}, mpn_map)) or {}
                    if not re.match(r"^(D|TVS)\d", r) or r not in comps or comps[r].get("dnp") or not any(_is_gnd(x) for x in by_ref.get(r, ())):
                        continue
                    lo, hi, w = (fx.get(k) for k in ("vbr_min_v", "vbr_max_v", "clamp_w"))
                    if None in (lo, hi, w) or worst < float(lo):
                        continue
                    amp = (worst - 0.9 * float(lo)) * sum(1.0 / x for x in rs)                  # every resistor that feeds the net counts
                    held.append((r, 1.1 * float(hi), amp, amp * 1.1 * float(hi), float(w)))
                return min(held, key=lambda h: h[1]) if held else None

            def part(ref, pin, vn, proven, how, rs=None, held=None):
                """Grade one pin of one part at vn volts (proven: vn is arithmetic on stated values, not an upper bound)."""
                c = comps.get(ref) or {"ref": ref}
                fx = facts.get(_mpn(c, mpn_map)) or {}
                src = fx.get("_src") or {}
                at = f"{vn:.3g} V{how}"
                if re.match(r"^C\d", ref):
                    rv, rsrc = _cap_rating(c, facts, mpn_map)
                    if rv is None:
                        bad("WARN", ref, f"capacitor {c.get('value', '')} has no voltage rating (fact `v_rated` missing); it sees {at}")
                    elif rv < vn:
                        bad("FAIL", ref, f"capacitor {c.get('value', '')} rated {rv:g} V ({rsrc}) sees {at}")
                    else:
                        ok.append(f"{ref} {rv:g} V cap at {at}")
                elif re.match(r"^(D|TVS)\d", ref):
                    if not any(_is_gnd(x) or _rail(cons, x) for x in by_ref.get(ref, ())):
                        return                                            # a series diode: not a path to ground or a rail
                    wv, bv, zv = fx.get("vrwm_v"), fx.get("vbr_min_v"), fx.get("vz_v")
                    if wv is None and zv is None:
                        bad("WARN", ref, f"{c.get('value', '')} has no fact `vrwm_v` (TVS / ESD array) or `vz_v` (zener, clamp): cannot tell "
                                         f"whether it conducts at {at}")
                        return
                    if held and held[0] == ref:                             # conducts on purpose: its current and heat are known
                        text = f"clamps {how.strip()}: {held[2] * 1e3:.3g} mA, {held[3]:.2g} W of {held[4]:g} W ({src.get('clamp_w')})"
                        if held[3] > held[4] * derate:
                            bad("FAIL" if held[3] > held[4] else "WARN", ref, f"{c.get('value', '')} {text}" + ("" if held[3] > held[4] else
                                f"; keep it under {held[4] * derate:.3g} W ([ports] clamp_derate {derate:g}): raise the series resistor"))
                        else:
                            ok.append(f"{ref} {text}")
                    elif zv is not None and vn >= float(zv):
                        bad("FAIL", ref, f"{c.get('value', '')} conducts: zener voltage {float(zv):g} V ({src.get('vz_v')}) at {at}")
                    elif bv is not None and vn >= float(bv):
                        bad("FAIL", ref, f"{c.get('value', '')} conducts and heats: breakdown from {float(bv):g} V ({src.get('vbr_min_v')}), "
                                         f"working voltage {_fmt(wv)} V, at {at}")
                    elif wv is not None and vn > float(wv):
                        bad("FAIL", ref, f"{c.get('value', '')} is over its working voltage VRWM {float(wv):g} V ({src.get('vrwm_v')}) at {at}")
                    else:
                        lim = float(wv if wv is not None else zv)
                        ok.append(f"{ref} {'VRWM' if wv is not None else 'Vz'} {lim:g} V ({lim / vn:.1f}x)")
                    bi = fx.get("bidirectional")
                    if bi is False and (ac or (low is not None and low < 0)):
                        bad("FAIL", ref, f"{c.get('value', '')} is unidirectional ({src.get('bidirectional')}) on "
                                         f"{'an AC net' if ac else f'a port that reaches {low:g} V'}: it forward-conducts on every negative swing; "
                                         f"use a bidirectional part")
                    elif bi is False and low is None:
                        bad("WARN", ref, f"{c.get('value', '')} is unidirectional ({src.get('bidirectional')}): it conducts if the pin goes below "
                                         f"ground; state `[ports] low_v` (0 = never below ground)")
                    elif bi is None and (ac or low is None or low < 0):
                        bad("WARN", ref, f"{c.get('value', '')} has no fact `bidirectional`: a unidirectional clamp conducts below ground")
                elif re.match(r"^(U|IC|Q)\d", ref):
                    am = fx.get("abs_max_in_v")
                    if isinstance(am, dict):
                        am = next((x for k, x in am.items() if k in _names(c, pin)), am.get("all"))
                    if am is None:
                        bad("WARN", ref, f"pin {pin} sees {at}; {c.get('value', '')} has no fact `abs_max_in_v` (absolute maximum voltage on that pin)")
                    elif vn > float(am) and not proven and rs and fx.get("clamp_ma") is not None:
                        ima, lim = (vn - float(am)) / rs * 1e3, float(fx["clamp_ma"])       # the pin's clamp holds it near the limit
                        text = (f"pin {pin} clamps at its absolute maximum {float(am):g} V{how}: {ima:.3g} mA into the pin, absolute maximum "
                                f"{lim:g} mA ({src.get('clamp_ma')})")
                        if ima > lim * derate:
                            bad("FAIL" if ima > lim else "WARN", ref, text + ("" if ima > lim else
                                f"; a stress rating, not an operating point: keep it under {lim * derate:.3g} mA ([ports] clamp_derate {derate:g}), "
                                f"raise the series resistor or add a leg to ground"))
                        else:
                            ok.append(f"{ref}.{pin} clamp {ima:.3g} mA of {lim:g} mA{how}")
                    elif vn > float(am):
                        bad("FAIL" if proven else "WARN", ref, f"pin {pin} sees {at}, absolute maximum {float(am):g} V ({src.get('abs_max_in_v')})"
                            + ("" if proven else "; only a series resistor limits it (no leg to ground) and the part has no fact `clamp_ma` "
                                                 "(absolute maximum current into the pin)"))
                    else:
                        ok.append(f"{ref}.{pin} abs max {float(am):g} V at {at} ({float(am) / vn:.1f}x)")
                else:
                    return
                refs.add(ref)

            level0 = [net]
            for n0 in level0:                                             # the port net, and what sits behind a ferrite / inductor
                for ref, _pin in nets.get(n0, ()):
                    c = comps.get(ref)
                    if c and _two_pin(c, by_ref, r"^(L|FB)\d") and other(ref, n0) not in level0 and len(level0) < 4:
                        level0.append(other(ref, n0))
            done = set()
            for n0 in level0:
                for ref, pin in nets.get(n0, ()):
                    c = comps.get(ref)
                    if ref in conns or not c or c.get("dnp") or (ref, pin) in done:
                        continue
                    done.add((ref, pin))
                    if not _two_pin(c, by_ref, r"^R\d"):
                        part(ref, pin, v, True, "")
                        continue
                    m, rs = other(ref, n0), ohms(ref)
                    if _is_gnd(m) or _rail(cons, m):
                        if rs:
                            ok.append(f"{ref} {c.get('value', '')} to {m}: {v / rs * 1e3:.3g} mA")
                        continue
                    if m in level0 or any(r2 in conns for r2, _ in nets.get(m, ())):
                        continue
                    held = None
                    legs = [ohms(r2) for r2, _ in nets.get(m, ()) if r2 != ref and r2 in comps and not comps[r2].get("dnp")
                            and _two_pin(comps[r2], by_ref, r"^R\d") and _is_gnd(other(r2, m))]
                    if rs and legs and all(legs):
                        rb = 1.0 / sum(1.0 / x for x in legs)
                        vm, proven = v * rb / (rs + rb), True
                        how = f" on {m} (divider {c.get('value', '')} / {rb:.4g} ohm, {v / (rs + rb) * 1e3:.3g} mA)"
                    else:
                        vm, proven, how = v, False, f" on {m} (through {ref} {c.get('value', '')})"
                        held = shunt(m)
                        if held and held[1] < v:
                            vm, proven, how = held[1], True, f" on {m} (through {ref} {c.get('value', '')}, held by {held[0]})"
                    for r2, p2 in nets.get(m, ()):
                        c2 = comps.get(r2)
                        if c2 and r2 != ref and not c2.get("dnp") and (r2, p2) not in done and not _two_pin(c2, by_ref, r"^R\d"):
                            done.add((r2, p2))
                            part(r2, p2, vm, proven, how, None if proven else rs, held)
            if ok:
                out.append(_f("INFO", code, f"{net} ({j}) at {v:g} V DC: " + "; ".join(ok), refs=sorted(refs | {j})))
    return out


def check_isolation(spec, cons, facts, mpn_map, nets, by_ref, noeval):
    code = "ISOLATION_FIT"
    env = (cons or {}).get("env") or {}
    off = env.get("ground_offset_v")
    margin = float(((cons or {}).get("elec") or {}).get("iso_margin", 2.0))
    out = []
    for c in spec.get("components", []):
        fx = facts.get(_mpn(c, mpn_map)) or {}
        cm = fx.get("cm_range_v")
        if cm is None and not any(_BUS_PINS.match(str(k)) for k in (c.get("pinmap") or {})):
            continue
        ref, src = c["ref"], fx.get("_src") or {}
        if cm is None or fx.get("isolated") is None:
            miss = " and ".join(f"`{k}`" for k in ("cm_range_v", "isolated") if fx.get(k) is None)
            out.append(_f("WARN", code, f"{ref} {c.get('value', '')} is a bus transceiver with no fact {miss} (receiver common-mode range, "
                                        f"galvanic isolation): cannot tell whether it fits the ground offset to the other bus nodes", refs=[ref]))
            continue
        if off is None:
            noeval.setdefault(code, {}).setdefault("no `[env] ground_offset_v` (worst ground difference to the far bus nodes)", []).append(ref)
            continue
        off, cm = abs(float(off)), abs(float(cm))
        what = f"{ref} {c.get('value', '')}: ground offset {off:g} V ([env] ground_offset_v), receiver common-mode range +-{cm:g} V ({src.get('cm_range_v')})"
        if fx["isolated"]:
            if env.get("same_ground") is True and off * margin <= cm:
                out.append(_f("INFO", code, f"{what}; the part is isolated and [env] same_ground is set: isolation may be unnecessary (cost, parts, "
                                            f"isolated supply). A non-isolated transceiver with this range covers the offset {cm / off if off else float('inf'):.1f}x. "
                                            f"Isolate when grounds can differ by more than the common-mode range: separate supplies, long runs, "
                                            f"motor drives, HV systems, loss of ground (TI SLLA486A)", refs=[ref]))
        elif off > cm:
            out.append(_f("FAIL", code, f"{what}; the part is not isolated: needs isolation or a wider common-mode transceiver (TI SLLA486A)", refs=[ref]))
        else:
            out.append(_f("INFO", code, f"{what}; not isolated, margin {cm / off if off else float('inf'):.1f}x", refs=[ref]))
    return out


def check_spec(spec, cons, ds_dir=None, mpn_map=None, facts=None):
    """All checks on the spec netlist -> findings (level, code, msg, refs). Needs no board."""
    if not spec or not spec.get("components"):
        return []
    facts = facts if facts is not None else load_facts(ds_dir)
    nets, by_ref = _index(spec)
    noeval = {}
    out = []
    for fn in (check_supply_range, check_source_overload, check_contact_current, check_fuse, check_pin_strap, check_cap_margin, check_port_dc, check_isolation):
        out += fn(spec, cons or {}, facts, mpn_map or {}, nets, by_ref, noeval)
    for code, why in sorted(noeval.items()):
        for reason, items in sorted(why.items()):
            out.append(_f("INFO", "ELEC_NOT_EVALUATED", f"{code} not evaluated, {reason}: {_short(set(items))}",
                          refs=[i.split(".")[0].split(" ")[0] for i in items if re.match(r"^[A-Z]+\d", i)][:20]))
    return out
