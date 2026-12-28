"""The two deal breakers, said plainly to a person and to an AI: the maker cannot build the board, or the board will not work.

  verdict(findings, cons)      {"build": [...], "work": [...], "settle": [...]}: every FAIL of a review in one of three groups
  lines(findings, cons)        the block a review ends with; `review --json` readers get the same through verdict()
  vias_in_pads(board)          the vias whose hole opens into a pad that is soldered: they have to be filled and capped
  check_via_in_pad(facts, cons)   the finding for them, by `[fab] filled_vias`
  maker_rules(names, layers)   what each maker publishes, side by side, with the strictest, the source and what is not published

"build" is a limit of the maker or of soldering; "work" is a wrong, missing, shorted or overloaded connection. The rest ("settle")
is a part, a document or a setting without an answer: the board may be good, nobody has shown it yet. A code no list names is "settle".
"""
import re

BUILD = re.compile(r"^(FAB_|GERBER_|VIA_|FP_PAD|FP_KEEPOUT|LANDPATTERN_PAD|LANDPATTERN_MISMATCH|FOOTPRINT_PACKAGE|PART_PACKAGE|SPEC_FOOTPRINT|"
                   r"KEEPOUT_COMPONENT|COURTYARD|PLACE_OUTSIDE|SLIVER|MASK_|SILK_|EDGE_|HOLE_|DRC_HOLE|DRC_CLEARANCE|DRC_EDGE)")
WORK = re.compile(r"^(OPEN|SHORT|UNROUTED|NET_|PAIR_|MATCH_|TIMING_|POWER_|RAIL|DCDROP|MAG_|PINMAP_|PIN_|PINGRP_|PART_PINCOUNT|PART_UNCONNECTED|"
                  r"PART_SUBSTITUTION_PINOUT|SPEC_NET|SPEC_DECLARED_UNWIRED|SPEC_WIRED|SPEC_COMPONENT|TVS_|HOLDUP_|SWLOOP|SUPPORT_PART|"
                  r"FANOUT_|KEEPOUT_TRAPPED|RETURN_|RF_|THERMAL|TEMP_|ERC_|CURRENT_|CREEPAGE|POUR_|DRC_SHORT|DRC_UNCONNECTED)")
SAID = {"build": "THE MAKER CANNOT BUILD IT", "work": "IT WILL NOT WORK AS DRAWN", "settle": "NOT SHOWN YET (a part, a paper or a setting has no answer)"}
NEAR = 0.05          # mm: a hole this close to a solder pad drinks its solder as one inside it does (mask registration)


def group(code):
    return "build" if BUILD.match(code) else "work" if WORK.match(code) else "settle"


def verdict(findings, cons=None):
    out = {"build": [], "work": [], "settle": []}
    for f in findings:
        if f["level"] == "FAIL" and f.get("baseline") != "inherited":
            out[group(f["code"])].append({"code": f["code"], "msg": f["msg"]})
    return out


def lines(findings, cons=None, most=4):
    v = verdict(findings, cons)
    fab = (cons or {}).get("fab") or {}
    names = fab.get("profile")
    names = [names] if isinstance(names, str) else list(names or [])
    out = ["DEAL BREAKERS"]
    for k in ("build", "work", "settle"):
        out.append(f"  {SAID[k]}: {len(v[k]) or 'nothing found'}")
        for f in v[k][:most]:
            out.append(f"      {f['code']}: {f['msg'][:200]}")
        if len(v[k]) > most:
            out.append(f"      and {len(v[k]) - most} more")
    if not names:
        out.append("  no maker is named ([fab] profile), so nothing was measured against a maker's limits")
    elif not v["build"]:
        out.append(f"  measured against the published limits of {' and '.join(names)}, the stricter of them for each rule")
    if filled(cons):
        out.append("  to be ordered with it: vias in pads filled with resin and capped (IPC-4761 type VII)")
    return out


def filled(cons):
    """Vias in solder pads are ordered filled and capped: `[fab] filled_vias = true`, or `[route] via_in_pad = true`, which is for such boards only."""
    return bool(((cons or {}).get("fab") or {}).get("filled_vias") or ((cons or {}).get("route") or {}).get("via_in_pad"))


def vias_in_pads(board):
    import pcbnew
    mm, vias = pcbnew.ToMM, [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]
    bins = {}
    for t in vias:
        p = t.GetPosition()
        bins.setdefault((int(mm(p.x)), int(mm(p.y))), []).append(t)
    out = []
    for f in board.GetFootprints():
        for p in f.Pads():
            if p.GetAttribute() != pcbnew.PAD_ATTRIB_SMD:
                continue
            b = p.GetBoundingBox()
            box = [mm(v) for v in (b.GetLeft(), b.GetTop(), b.GetRight(), b.GetBottom())]
            for x in range(int(box[0]) - 1, int(box[2]) + 2):
                for y in range(int(box[1]) - 1, int(box[3]) + 2):
                    for t in bins.get((x, y), ()):
                        if f.GetPadCount() >= 5 and mm(min(p.GetSize().x, p.GetSize().y)) >= 2 * mm(t.GetWidth(pcbnew.F_Cu)):
                            continue                                   # a heat pad: open vias in it are the usual thing
                        if p.GetEffectiveShape(p.GetPrincipalLayer()).Collide(t.GetPosition(), int(t.GetDrillValue() / 2 + pcbnew.FromMM(NEAR))):
                            q = t.GetPosition()
                            out.append({"via": t, "pad": f"{f.GetReference()}.{p.GetNumber()}", "net": t.GetNetname(),
                                        "x": round(mm(q.x), 3), "y": round(mm(q.y), 3), "drill_mm": round(mm(t.GetDrillValue()), 3),
                                        "marked": t.GetFillingMode() == pcbnew.FILLING_MODE_FILLED and t.GetCappingMode() == pcbnew.CAPPING_MODE_CAPPED})
    return out


def mark_filled(board):
    """Set every via in a solder pad to filled and capped on the board -> how many."""
    import pcbnew
    got = vias_in_pads(board)
    for v in got:
        v["via"].SetFillingMode(pcbnew.FILLING_MODE_FILLED)
        v["via"].SetCappingMode(pcbnew.CAPPING_MODE_CAPPED)
    return len(got)


def check_via_in_pad(facts, cons):
    from . import review as R
    vip = facts.get("via_in_pad") or []
    if not vip:
        return []
    where = ", ".join(f"{v['pad']} ({v['net']})" for v in vip[:12]) + (f" and {len(vip) - 12} more" if len(vip) > 12 else "")
    refs = {v["net"] for v in vip}
    if not filled(cons):
        return [R._f(R.FAIL, "VIA_IN_PAD", f"{len(vip)} via hole(s) open into a solder pad and would drink its solder: {where}. Move them, "
                     f"or order filled and capped vias and say so with [fab] filled_vias = true", refs=refs)]
    big = [v for v in vip if v["drill_mm"] > 0.4]
    if big:
        return [R._f(R.FAIL, "VIA_IN_PAD_SIZE", f"{len(big)} via(s) in a pad have a hole over 0.4 mm, more than both makers fill safely: "
                     + ", ".join(f"{v['pad']} {v['drill_mm']:g} mm" for v in big[:12]), refs=refs)]
    bare = [v for v in vip if not v["marked"]]
    out = [R._f(R.INFO, "VIA_IN_PAD_ORDER", f"{len(vip)} via(s) stand in solder pads: ORDER them filled with resin and capped: {where}", refs=refs)]
    if bare:
        out.append(R._f(R.WARN, "VIA_IN_PAD_UNMARKED", f"{len(bare)} of them are not marked filled and capped on the board: "
                        + ", ".join(v["pad"] for v in bare[:12]), refs=refs))
    return out


ROWS = [("track_min", "track"), ("space_min", "space between copper"), ("drill_min", "via hole"), ("via_dia_min", "via pad"),
        ("via_annular_min", "ring of a via"), ("pth_annular_min", "ring of a plated part hole"), ("hole_to_hole_via", "via hole to via hole"),
        ("hole_to_hole_pth", "part hole to part hole"), ("hole_to_copper_inner", "hole to inner copper"), ("copper_to_edge", "copper to routed edge"),
        ("mask_dam", "solder mask bridge, green"), ("silk_width_min", "print line"), ("silk_height_min", "print height")]


def maker_rules(names, layers):
    from . import fabcaps as FC
    d = FC.data()["vendors"]
    rows = {n: next((lim for lo, hi, lim, _u in FC.tier_rows(*FC.split(n)) if lo <= layers <= hi), {}) for n in names}
    out = [f"WHAT THE MAKERS CAN DO - {layers} copper layers, mm; below the last column the board cannot be ordered from all of them",
           f"  {'rule':30s}" + "".join(f"{n:>20s}" for n in names) + f"{'needed for all':>18s}"]
    for k, said in ROWS:
        v = [rows[n].get(k) for n in names]
        if any(x is not None for x in v):
            out.append(f"  {said:30s}" + "".join(f"{'-' if x is None else format(x, 'g'):>20s}" for x in v)
                       + f"{format(max(x for x in v if x is not None), 'g'):>18s}")
    for ven in dict.fromkeys(FC.split(n)[0] for n in names):
        out.append(f"  {ven}:")
        for r in d[ven].get("rules") or []:
            out.append(f"    [{r['kind']}] {r['rule']}: {r['value']}  ({r['source']})")
        for k, f in d[ven]["features"].items():
            out.append(f"    [{k}] {str(f.get('price_step') or f.get('tolerance'))[:260]}  ({str(f['source'])[:90]})")
    return "\n".join(out)
