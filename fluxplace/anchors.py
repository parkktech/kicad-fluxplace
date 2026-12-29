"""Anchor orientation: connectors, modules and sockets decide most of a board's
wirelength, and nothing in a force-directed placer ever re-evaluates their
rotation. For every anchor (or declared rotating group) try each allowed
rotation with everything else where it is and score it.

Anchors: refs listed in `[placement] anchors`, plus auto-detected connectors
(J/P/CN/X refs with >= 6 pads) and modules (U refs with >= 40 pads). Mounting
holes, fiducials and test points are never anchors.

    [placement]
    anchors = ["J200"]                      # explicit (adds to auto-detection)
    [placement.anchor.J200]
    rotations = [0, 90, 180, 270]           # DELTAS from the current orientation (default all four;
                                            # an unconfigured part within 1.5 mm of the outline is an
                                            # edge connector and only keeps its orientation)
    [placement.group.cm5]                   # parts that rotate together
    refs = ["J10", "J11"]
    centre = [30, 25]                       # rotate about this point (default: centroid)
    rotations = [0, 180]

A rotation is a true rigid rotation of the footprint (pads move with it, see
geom.moved). Score = sum over the nets the anchor touches of class weight x MST
length with the anchor's pads moved and every other pad fixed; "span" = the
longest pair-class net (any net if there is none). An option is infeasible when
the courtyard leaves the board outline or lands on another anchor. Side flips
are not evaluated (the text writer cannot mirror a footprint).
ANCHOR_MISORIENTED when the current orientation scores more than
`[preroute] anchor_tolerance_pct` (15) above the best feasible option.
An orientation somebody set (`held_angle`) is an instruction: scored and shown, never reported and never turned.
"""
import math
import re
from collections import defaultdict

from . import geom as GM
from . import netclass as NC

_CONN = re.compile(r"^(J|P|CN|X)\d")
_MECH = re.compile(r"^(MH|MK|H|TP|FID)\d")
ROTATIONS = (0.0, 90.0, 180.0, 270.0)


def held_angle(B, cons=None):
    """Parts whose orientation is given, not chosen: locked in the board, `[placement] fixed`, or a `[lock.at]` row with an angle.
    A row without an angle holds the position only, so the rotation is still judged."""
    cons = cons or {}
    at = (cons.get("lock") or {}).get("at") or {}
    return ({r for r, p in B["parts"].items() if p.get("locked")} | set((cons.get("placement") or {}).get("fixed") or [])
            | {r for r, v in at.items() if any(not isinstance(a, str) for a in v[2:])})


def detect(B, cons=None):
    """[{name, refs, centre|None, rotations}] — groups first, then single anchors."""
    pl = (cons or {}).get("placement", {}) or {}
    parts = B["parts"]
    out, used = [], set()
    for name, g in sorted((pl.get("group") or {}).items()):
        refs = [r for r in g.get("refs", []) if r in parts]
        if refs:
            out.append({"name": name, "refs": refs, "centre": tuple(g["centre"]) if g.get("centre") else None,
                        "rotations": [float(x) for x in g.get("rotations", ROTATIONS)],
                        "explicit": "rotations" in g})
            used |= set(refs)
    per = pl.get("anchor") or {}
    names = set(pl.get("anchors", []))
    for ref, part in sorted(parts.items()):
        if ref in used or _MECH.match(ref) or part["n_pads"] < 2:
            continue
        auto = (_CONN.match(ref) and part["n_pads"] >= 6) or (ref.startswith("U") and part["n_pads"] >= 40)
        if ref in names or ref in per or auto:
            rots = (per.get(ref) or {}).get("rotations")
            if rots is None:
                # a part hugging the outline is an edge connector: its mating face is
                # set by the enclosure, so it only rotates when the config says so
                bx0, by0, bx1, by1 = B["bbox"]
                c = part["court"]
                edge = min(c[0] - bx0, c[1] - by0, bx1 - c[2], by1 - c[3]) < 1.5
                rots = [0.0] if edge and ref not in per else ROTATIONS
            explicit = (per.get(ref) or {}).get("rotations") is not None
            out.append({"name": ref, "refs": [ref], "centre": None,
                        "rotations": [float(x) for x in rots], "explicit": explicit})
    return out



FEW_PARTS = 20                      # a board with fewer free parts needs no main part to build around
_CONN_REF = re.compile(r"^(J|P|CN|X)\d", re.I)


def partial(cons):
    """What `[placement] partial` says is still missing from the board; "" for a complete board."""
    v = ((cons or {}).get("placement") or {}).get("partial")
    if not v and ((cons or {}).get("answers") or {}).get("main-parts") == "partial":
        v = True
    return "" if v in (None, False, "") else ("not described" if v is True else str(v))


def reserved(cons):
    """[(name, rect, side, what)]: `[placement.region.NAME]` with `reserved`: room kept for a circuit that is not on the board yet."""
    rows = ((cons or {}).get("placement") or {}).get("region") or {}
    return [(n, [float(v) for v in r["rect"]], str(r.get("side", "both")), str(r["reserved"]))
            for n, r in sorted(rows.items()) if isinstance(r, dict) and r.get("reserved") and r.get("rect")]


def first(B, cons=None):
    """The parts everything else is placed around, largest pad count first within a kind: every connector, every module / main chip
    `detect` finds, and what `[placement] anchors` / `[placement.group.*]` name.
    -> [{ref, kind: connector|main, pads, pos, angle, side, held, why}]; `held` = the floorplan leaves it where it is."""
    from . import fixedreason as FR, modules as MD
    pl = (cons or {}).get("placement") or {}
    held, reasons = MD.fixed_set(B, cons), FR.declared(cons)
    lock_at = ((cons or {}).get("lock") or {}).get("at") or {}
    movable = set(((cons or {}).get("floorplan") or {}).get("movable") or [])
    refs = {r for a in detect(B, cons) for r in a["refs"]}
    refs |= {r for r, p in B["parts"].items() if _CONN_REF.match(r) and p["n_pads"] >= 2}
    out = []
    for r in refs:
        p = B["parts"][r]
        d = reasons.get(r) or {}
        src = ("[floorplan] movable" if r in movable else "nothing holds it") if r not in held else \
            "[lock.at]" if r in lock_at else "[placement] fixed" if r in (pl.get("fixed") or []) else \
            "locked in the board" if p.get("locked") else "[placement] anchors" if r in (pl.get("anchors") or []) else "group with a centre"
        why = src + "".join(f", {d[k]}" for k in ("reason", "decision", "note") if d.get(k))
        out.append({"ref": r, "kind": "connector" if _CONN_REF.match(r) else "main", "pads": p["n_pads"],
                    "pos": [round(p["pos"][0], 2), round(p["pos"][1], 2)], "angle": round(p["angle"] % 360, 1), "side": p["side"][0],
                    "held": r in held, "why": why})
    return sorted(out, key=lambda x: (not x["held"], x["kind"], -x["pads"], x["ref"]))


def missing_first(B, cons=None, rows=None):
    """Why this board has nothing to build around ("" = it has, is declared partial, or is too small to need it)."""
    from . import modules as MD
    if partial(cons):
        return ""
    free = len(set(B["parts"]) - MD.fixed_set(B, cons))
    if free < FEW_PARTS:
        return ""
    rows = first(B, cons) if rows is None else rows
    named = set(((cons or {}).get("placement") or {}).get("anchors") or [])
    if not any(r["kind"] == "connector" or r["ref"] in named for r in rows):
        return f"no connector is on this board, {free} parts are free: it looks like a part of a larger board"
    if not any(r["held"] for r in rows):
        names = ", ".join(r["ref"] for r in rows[:6]) + (f" and {len(rows) - 6} more" if len(rows) > 6 else "")
        return f"no connector, module or main chip is held ({names}), {free} parts are free"
    return ""


def first_lines(rows, cons=None, top=12):
    """Report lines: what was placed first and why, what is still loose, what is reserved."""
    held, loose = [r for r in rows if r["held"]], [r for r in rows if not r["held"]]
    L = [f"placed first: {len(held)} of {len(rows)} main part(s) held" + ("" if rows else " (no connector, module or main chip found)")]
    for r in held[:top]:
        L.append(f"  {r['ref']:8s} {r['kind']:9s} {r['pads']:4d} pads  ({r['pos'][0]:g}, {r['pos'][1]:g}) {r['angle']:g} deg {r['side']}  {r['why']}")
    if len(held) > top:
        L.append(f"  ... {len(held) - top} more held")
    if loose:
        L.append(f"  not held: {', '.join(r['ref'] for r in loose[:top])}" + (f" and {len(loose) - top} more" if len(loose) > top else ""))
    if partial(cons):
        rs = reserved(cons)
        L.append(f"partial board, still missing: {partial(cons)}; " + ("room kept for " + ", ".join(
            f"{w} ({n}, {abs((q[2] - q[0]) * (q[3] - q[1])):.0f} mm2, side {s})" for n, q, s, w in rs) if rs else
            "no room is reserved for it ([placement.region.NAME] rect, side, reserved)"))
    return L


def _centre(B, a):
    if a["centre"]:
        return a["centre"]
    if len(a["refs"]) == 1:
        return B["parts"][a["refs"][0]]["pos"]
    xs = [B["parts"][r]["pos"][0] for r in a["refs"]]
    ys = [B["parts"][r]["pos"][1] for r in a["refs"]]
    return (sum(xs) / len(xs), sum(ys) / len(ys))


def rotated(B, a, delta):
    """{ref: (x, y, angle, pads, court)} after rotating the anchor by `delta` degrees."""
    cx, cy = _centre(B, a)
    out = {}
    for r in a["refs"]:
        p = B["parts"][r]
        rx, ry = GM.rot(p["pos"][0] - cx, p["pos"][1] - cy, delta)
        x, y, ang = (cx + rx, cy + ry, p["angle"] + delta) if len(a["refs"]) > 1 else (
            p["pos"][0], p["pos"][1], p["angle"] + delta)
        pads, court = GM.moved(p, x, y, ang)
        out[r] = (x, y, ang, pads, court)
    return out


def evaluate(B, cons=None, spec=None, cls=None):
    """One result per anchor: {name, refs, options: [{delta, cost, span, feasible, why}],
    current, best, worse_pct}."""
    cls = cls or NC.classify(B, cons, spec)
    pads = NC.net_pads(B)
    anchors = detect(B, cons)
    anchor_refs = {r for a in anchors for r in a["refs"]}
    given = held_angle(B, cons)
    pair_nets = {n for n, i in cls.items() if i["class"] == "pair"}
    x0, y0, x1, y1 = B["bbox"]
    out = []
    for a in anchors:
        mine = set(a["refs"])
        touched = sorted({p["net"] for r in a["refs"] for p in B["parts"][r]["pads"]
                          if p["net"] and cls.get(p["net"], {}).get("weight", 0) > 0 or
                          p["net"] and p["net"] in pair_nets})
        touched = [n for n in touched if n in cls]
        opts = []
        for d in sorted(set(a["rotations"])):
            mv = rotated(B, a, d)
            cost, span = 0.0, 0.0
            for n in touched:
                pts = [NC.pad_xy(p) for p in pads[n] if p["ref"] not in mine]
                pts += [NC.pad_xy(q) for r in mine for q in mv[r][3] if q["net"] == n]
                ln = NC.mst_length(pts)
                cost += cls[n]["weight"] * ln
                if n in pair_nets:
                    span = max(span, ln)
            why = []
            for r, (_, _, _, _, court) in mv.items():
                if not GM.inside(court, (x0, y0, x1, y1)):
                    why.append(f"{r} leaves the outline")
                for o in anchor_refs - mine:
                    op = B["parts"][o]
                    if op["side"] == B["parts"][r]["side"] and GM.overlap(court, op["court"], -0.05):
                        why.append(f"{r} lands on {o}")
            opts.append({"delta": d, "cost": cost, "span": span, "feasible": not why,
                         "why": "; ".join(why)})
        cur = next((o for o in opts if o["delta"] % 360 == 0), None)
        if cur is None:                       # current orientation not among the options: score it anyway
            cur = evaluate_one(B, a, 0.0, touched, pads, cls, pair_nets)
            opts.insert(0, cur)
        feas = [o for o in opts if o["feasible"]] or [cur]
        best = min(feas, key=lambda o: o["cost"])
        forced = bool(a.get("explicit")) and len(set(a["rotations"])) == 1
        if forced:                            # the one configured rotation is an instruction, not a candidate
            only = next((o for o in opts if o["delta"] == a["rotations"][0]), None)
            if only is not None and only["feasible"]:
                best = only
        worse = 100.0 * (cur["cost"] - best["cost"]) / best["cost"] if best["cost"] > 0 else 0.0
        out.append({"name": a["name"], "refs": a["refs"], "centre": _centre(B, a), "options": opts,
                    "forced": forced, "held": bool(mine & given),      # one held part holds its whole group
                    "current": cur, "best": best, "worse_pct": worse})
    return out


def evaluate_one(B, a, d, touched, pads, cls, pair_nets):
    mv = rotated(B, a, d)
    mine = set(a["refs"])
    cost = span = 0.0
    for n in touched:
        pts = [NC.pad_xy(p) for p in pads[n] if p["ref"] not in mine]
        pts += [NC.pad_xy(q) for r in mine for q in mv[r][3] if q["net"] == n]
        ln = NC.mst_length(pts)
        cost += cls[n]["weight"] * ln
        if n in pair_nets:
            span = max(span, ln)
    return {"delta": d, "cost": cost, "span": span, "feasible": True, "why": ""}


def findings(B, cons=None, spec=None, cls=None):
    from .preroute import _f, FAIL
    tol = float(((cons or {}).get("preroute") or {}).get("anchor_tolerance_pct", 15.0))
    out = []
    for r in evaluate(B, cons, spec, cls):
        if r["held"]:
            continue                      # not the placer's to turn
        if r["worse_pct"] > tol and r["best"]["delta"] % 360 != 0:
            b, c = r["best"], r["current"]
            out.append(_f(FAIL, "ANCHOR_MISORIENTED",
                          f"{r['name']} ({', '.join(r['refs'])}): current orientation scores "
                          f"{c['cost']:.0f}, rotating {b['delta']:g} deg scores {b['cost']:.0f} "
                          f"({r['worse_pct']:.0f}% worse, limit {tol:g}%)"
                          + (f"; worst pair span {c['span']:.0f} -> {b['span']:.0f} mm" if c["span"] else ""),
                          refs=r["refs"], value=round(r["worse_pct"], 1), limit=tol))
    return out


def moves_for_best(B, results=None, cons=None, spec=None, tol=15.0, limit=20, skip=(), notes=None):
    """{ref: (x, y, angle)}: rotate misoriented anchors one at a time, the most
    improved first, re-scoring after each so two anchors that could each fix the
    same crossing are not both turned. Anchors whose refs are all in `skip`
    and anchors with a given orientation (`held_angle`) are never turned. Each anchor turns AT MOST ONCE (rotations are deltas from the
    orientation it had on entry; re-scoring a turned anchor would turn it again).
    An anchor whose `rotations` lists exactly one non-zero rotation is an explicit
    instruction: applied when feasible whatever `tol` says. `notes` (list) receives
    one line per feasible better rotation skipped for the threshold. MUTATES B."""
    out, done = {}, set()
    for _ in range(limit):
        res = results if results is not None else evaluate(B, cons, spec)
        results = None
        bad = [r for r in res if r["name"] not in done and not r["held"] and not set(r["refs"]) <= set(skip)
               and r["best"]["delta"] % 360 != 0 and r["best"]["feasible"]
               and (r["worse_pct"] > tol or r.get("forced"))]
        if not bad:
            if notes is not None:
                for r in res:
                    if (r["name"] not in done and not r["held"] and not set(r["refs"]) <= set(skip)
                            and r["best"]["delta"] % 360 != 0 and r["best"]["feasible"]):
                        notes.append(f"skipped {r['name']} rotation {r['best']['delta']:g}: gain "
                                     f"{r['worse_pct']:.1f}% is below anchor_tolerance_pct {tol:g}%")
            break
        r = max(bad, key=lambda r: r["current"]["cost"] - r["best"]["cost"])
        a = next(a for a in detect(B, cons) if a["name"] == r["name"])
        for ref, (x, y, ang, _p, _c) in rotated(B, a, r["best"]["delta"]).items():
            GM.place(B["parts"][ref], x, y, ang)
            out[ref] = (round(x, 4), round(y, 4), ang)
        done.add(r["name"])
    return out


def verify_written(W, B, moves, tol=0.01):
    """Problems (list of str) between the poses `moves` {ref: (x, y, angle)} evaluated on the model B
    and the same parts re-read from the written board model W: position, orientation, courtyard box,
    and that a part the analysis kept inside the outline is still inside it."""
    bad = []
    for ref in sorted(moves):
        w, b = W["parts"].get(ref), B["parts"][ref]
        if w is None:
            bad.append(f"{ref}: missing from the written board")
            continue
        dx, dy = w["pos"][0] - b["pos"][0], w["pos"][1] - b["pos"][1]
        da = (w["angle"] - b["angle"] + 180.0) % 360.0 - 180.0
        if math.hypot(dx, dy) > tol or abs(da) > tol:
            bad.append(f"{ref}: wrote ({w['pos'][0]:.3f}, {w['pos'][1]:.3f}, {w['angle']:g} deg), "
                       f"analysed ({b['pos'][0]:.3f}, {b['pos'][1]:.3f}, {b['angle']:g} deg)")
        elif max(abs(p - q) for p, q in zip(w["court"], b["court"])) > 0.05:
            bad.append(f"{ref}: written courtyard {tuple(round(v, 2) for v in w['court'])} differs from "
                       f"analysed {tuple(round(v, 2) for v in b['court'])}")
        if GM.inside(b["court"], B["bbox"]) and not GM.inside(w["court"], W["bbox"]):
            bad.append(f"{ref}: written courtyard leaves the board outline")
    return bad


def format_text(results, tol=15.0):
    L = []
    for r in results:
        flag = ("" if r["worse_pct"] <= tol or r["best"]["delta"] % 360 == 0 else
                "  orientation is given: not turned" if r["held"] else "  ANCHOR_MISORIENTED")
        L.append(f"{r['name']}  ({', '.join(r['refs'])}) about ({r['centre'][0]:.1f}, {r['centre'][1]:.1f})"
                 f"  current {r['current']['cost']:.0f}, best {r['best']['cost']:.0f} "
                 f"(rot {r['best']['delta']:g}), {r['worse_pct']:.0f}% worse{flag}")
        L.append("    rot   weighted length   worst pair span   feasible")
        for o in r["options"]:
            L.append(f"   {o['delta']:4g}   {o['cost']:14.0f}   "
                     f"{('%.1f mm' % o['span']) if o['span'] else '      -':>14s}   "
                     f"{'yes' if o['feasible'] else 'NO: ' + o['why']}"
                     f"{'   <- current' if o is r['current'] else ''}{'   <- best' if o is r['best'] else ''}")
    return "\n".join(L)
