"""`fluxplace modules BOARD --constraints C [--spec S]`: group every IC / connector / module with its support parts into a RIGID
MODULE that the floorplan places as one block.

Grouping (in this order):
  1. every part that is not a small passive (C R L FB Y X D LED F with <= 2 pads) is the ANCHOR of its own module;
     `[placement.group.NAME] refs = [...]` merges those anchors into one module (J10 + J11 = the CM5 pair);
  2. a small passive owned by exactly one IC (clusters.ownership: a pad on a net that carries pins of only that IC, or a pad on
     a rail next to one IC pin) joins that IC's module;
  3. the rest (rail-only caps, series links, ESD/TVS) join the module whose pins they share most SIGNAL nets with (ground and
     rails do not count), else the nearest module by the current placement;
  4. a fixed part (`[placement] fixed`, `[lock.at]`, locked) is its own module and fixed; a module with a fixed anchor is fixed
     as a block; mounting hardware is a fixed single-part module.
Internal arrangement: `clusters.reseat` seats far supports at their pins (decoupling at the pin, crystal adjacent), legal by
legality.Legal, before the geometry is cut (`--no-arrange` keeps the source placement).

Per module (the `modules` section of the map): anchor, members with pose relative to the anchor, fixed flag, side, area (mm2 of
member courtyards), bounding box, PORTS per side (the external nets, the number of pins and which side of the block they face:
N/E/S/W in the block frame at rotation 0), and its own FAN-OUT solved in isolation (fanout_helper `modules` mode: only the
module's parts exist; escape stubs and vias are kept as geometry relative to the anchor). A module placed at (X, Y) with rotation
th in {0, 90, 180, 270} puts a member at (X, Y) + R(th) * rel, angle + th (KiCad rotation, y down).
"""
import json
import math
import os
import re
import subprocess
from fluxplace import procs as _procs
import tempfile
import time
from collections import Counter, defaultdict

from . import geom as GM

from . import blockdef as _BD
SMALL = re.compile(r"^(C|R|L|FB|Y|X|XO|D|LED|F)\d")
MECH = re.compile(r"^(MH|MK|FID|TP|H)\d")
SIDES = ("N", "E", "S", "W")


def _small(ref, part):
    return bool(SMALL.match(ref)) and part["n_pads"] <= 2


def _centre(part):
    c = part["court"]
    return ((c[0] + c[2]) / 2, (c[1] + c[3]) / 2)


def fixed_set(B, cons):
    """Parts the floorplan holds: [placement] fixed, [placement] anchors, [lock.at], locked parts, mounting hardware and the
    refs of a `[placement.group.X]` that has a `centre` (the CM5 pair), minus `[floorplan] movable = [refs]`. Detected anchors
    (every connector / module) are NOT held unless listed: the owner's list decides."""
    from . import preroute as PR
    cons = cons or {}
    pl = cons.get("placement") or {}
    fx = set(PR.explicit_fixed(B, cons)) | set(pl.get("anchors", []) or [])
    fx |= {r for r in B["parts"] if MECH.match(r)}
    for g in (pl.get("group") or {}).values():
        if isinstance(g, dict) and g.get("centre") and g.get("refs"):
            fx |= set(g["refs"])
    return {r for r in fx if r in B["parts"]} - set((cons.get("floorplan") or {}).get("movable", []))


ATTACH_MM = 15.0                    # a support farther than this from its module's anchor is its own module
UNIT_GAP_MM = 3.0                   # with functional blocks: the widest gap inside a rigid unit; what lies beyond it moves on its own, held by its block
REHOME_PASSES = 4                   # seat / re-home rounds in build (P5); settles in 3


def _legalise_arranged(B, cons, fixed, cl, of, base0, orig, flips, refused, isolated, detach, strict=False, back=None):
    """A part the seating put where it adds a pad short, courtyard overlap or other issue the input board did not have is not left
    there when the floorplan cannot move it out: a part that conflicts with another part of its OWN module, or with a held part
    (fixed or mechanical), is seated again (the nearest legal seat within its limit), else returned to its input pose. A conflict
    between two movable modules is the floorplan's: it moves the unit (the template units stand in isolation on purpose), unless
    `strict` (the source start keeps every other module at its input pose): then a seat that conflicts with ANY part is not kept.
    -> {ref: [what it was refused for]} of the parts returned to their input pose (their flip is undone in `flips`)."""
    from . import clusters as CL, legality as LGL, legalgate as LG
    L = LGL.Legal(B, cons, fixed)
    on_input = LG.known(base0)
    held = lambda r: r in fixed                          # fixed_set: mounting hardware included, unless freed by [floorplan] movable

    def known(r, k, d):                                  # a conflict inside one module travels with it: no pose of the module can cure it
        o = LG._other(r, k, d)
        return on_input(r, k, d) and not (o and of.get(o) == of.get(r) and not (held(o) and held(r)))

    moved = lambda r: r in orig and r not in fixed and LG.displaced(B["parts"][r], orig[r]) > LG.MOVE_EPS
    sup = {s["ref"]: (c, s) for c in cl for s in c["supports"] if s["sure"]}

    def mine(r, k, d):                                   # an issue the floorplan cannot move away
        o = LG._other(r, k, d)
        if o is None or held(o):
            return True
        if strict:
            return True
        if of.get(o) == of.get(r):                       # one rigid unit: a part that stands where it was and belongs to no IC only came along by distance, it is its own unit
            for x in (o, r):
                if not moved(x) and x not in sup and detach(x):
                    return False
            return True
        return False
    out = {}
    for _ in range(3):
        bad, victims = {}, set()
        for r in sorted(B["parts"]):
            for k, d in LG.part_new(L, r, known):
                if mine(r, k, d):
                    bad.setdefault(r, []).append(f"{k} {d}".strip())
                    o = LG._other(r, k, d)
                    inside = o is not None and of.get(o) == of.get(r)          # a clash inside one rigid unit: no pose of the unit is legal, whoever moved
                    victims |= {x for x in (r, o) if x and x in B["parts"] and (moved(x) or (inside and x in sup and x in orig and not held(x)))}
        victims = sorted(victims)
        if not victims:
            break
        for v in victims:
            if v not in out and not any(mine(v, k, d) for k, d in LG.part_new(L, v, known)):
                continue                                             # an earlier revert already cleared it: it stays where it is
            if v in sup and (v not in isolated or strict) and v not in out:      # a supporting part: the nearest legal seat first (a template part too, when strict)
                c, s = sup[v]
                x0, y0, x1, y1 = B["bbox"]
                CL.reseat(B, [{"ic": c["ic"], "supports": [s], **({"layout": c["layout"]} if c.get("layout") else {})}], everything=True,
                          bounds=(x0 + 0.2, y0 + 0.2, x1 - 0.2, y1 - 0.2), legal=L, strict=True, flips=flips, refused=refused, only={v}, back=back)
                if not any(mine(v, k, d) for k, d in LG.part_new(L, v, known)):
                    continue
            if v in flips and B["parts"][v]["side"] != orig[v][3]:
                flips.discard(v)
            LG.revert_part(B, L, v, orig[v])
            detach(v)                                    # back at its input pose it is no part of the rigid unit: it must not stretch the unit's box
            out.setdefault(v, []).extend(bad.get(v, ["conflict"]))
    return out


def build(B, cons=None, spec=None, arrange=True, log=None, strict=False, unseat=()):
    """-> {"modules": [module dicts], "of": {ref: module name}} from the board model B (mutated only when `arrange`).
    `unseat`: support refs the seating leaves at their input pose (the source start, where a seat blocked a pin's escape)."""
    from . import clusters as CL, powerbudget as PB, legality as LGL, netclass as NC, routable as RB, legalgate as LG
    from . import blocks as BK
    cons = cons or {}
    parts = B["parts"]
    fixed = fixed_set(B, cons)
    cls = NC.classify(B, cons, spec)
    cl, links = CL.build(B, cons, spec)
    rehomed = CL.rehome(B, cl, cons, spec)      # P5: an IC's own bypass parked at another IC's pin belongs to its own IC's module
    flips, refused = set(), {}
    from . import backside as BS                  # [placement] sides = both / both-light-back: the back is a seat (guarded); else legacy
    bk = BS.guard(B, cons, spec, template={s["ref"] for c in cl if c.get("layout") for s in c["supports"]})
    if bk is not None:                            # fill the back first when the front is crowded: seats under the owner's pins, before any growth
        from . import density as DN
        u0 = DN.usage(B, cons, spec)["sides"]["F"]
        bk.prefer = u0["util"] >= DN.limits(cons)["warn"] or bool(u0["hot"])
        bk.dense = (cons.get("placement") or {}).get("back_fill") == "max" or bk.prefer       # the density-driven fill (clusters.seat dense mode, backfill.run)
    unit = []
    base0 = orig = None
    if arrange:
        base0, orig = LG.baseline(B, cons), LG.poses(B)          # the issues of the board as it comes in: what the seating adds is its own
        x0, y0, x1, y1 = B["bbox"]
        L = LGL.Legal(B, cons, fixed)
        isolated = set()
        for c in cl:                             # P5b S3: a regulator with a datasheet layout fact is laid out in isolation, as a unit; the
            tpl = {s["ref"] for s in c["supports"] if s["sure"] and s["rank"] < 9 and s["ref"] not in fixed and s["ref"] not in unseat}   # floorplan places it among the others
            if c.get("layout") and tpl and c["ic"] not in fixed:
                CL.reseat(B, [c], everything=True, only=tpl, bounds=(x0 + 0.2, y0 + 0.2, x1 - 0.2, y1 - 0.2), isolate=True, log=log)
                isolated |= tpl                  # a unit: the neighbours' legality is the floorplan's, a strict re-seat would trade the datasheet side for a free seat
        for r in isolated:
            L.refresh(r)
        _remeasure(B, cl)
        if bk is not None and getattr(bk, "dense", False):      # (b) every back-eligible support, not only the far ones, tries the back directly under its owner's pin
            sup_ok = {s["ref"] for c in cl if not c.get("layout") for s in c["supports"] if s["sure"] and s["ref"] not in fixed | isolated | set(unseat) and bk(s["ref"])}
            bk.only_back = True
            CL.reseat(B, cl, everything=True, bounds=(x0 + 0.2, y0 + 0.2, x1 - 0.2, y1 - 0.2), legal=L, strict=True, log=log,
                      flips=flips, refused={}, back=bk, only=sup_ok)
            bk.only_back = False
            _remeasure(B, cl)
        for _pass in range(REHOME_PASSES):       # a part taken home can bare the pin it was parked at: that pin's own part follows
            CL.reseat(B, cl, everything=False, bounds=(x0 + 0.2, y0 + 0.2, x1 - 0.2, y1 - 0.2), legal=L, strict=True, log=log,
                      flips=flips, refused=refused, back=bk, only=set(parts) - fixed - isolated - set(unseat))   # a fixed part is never seated: the model must not show it where the board will not have it
            _remeasure(B, cl)
            more = CL.rehome(B, cl, cons, spec)
            if not more:
                break
            for r, v in more.items():
                rehomed[r] = dict(v, **{"from": rehomed[r]["from"], "left": rehomed[r]["left"]}) if r in rehomed else v
        own = {s["ref"]: c["ic"] for c in cl for s in c["supports"] if s["sure"]}
    bared = _bared(B, rehomed, spec, *PB.facts_for(cons, spec))                   # P5 M2: a pin a re-home left without a bypass of its own is named, not silent
    owner = {s["ref"]: c["ic"] for c in cl for s in c["supports"] if s["sure"]}
    groups = {}
    pg = (cons.get("placement") or {}).get("group") or {}
    for name, g in sorted(pg.items()):
        if isinstance(g, dict) and g.get("refs"):
            for r in g["refs"]:
                if r in parts:
                    groups[r] = name
    anchors = [r for r in sorted(parts) if not _small(r, parts[r])]
    mods = {}
    of = {}
    # [placement] use_blocks: supports join only anchors of their own functional block (blocks.py); off = unchanged
    bl = BK.of_board(B, cons, spec if isinstance(spec, str) else None)["of"] if (cons.get("placement") or {}).get("use_blocks") else None
    same = (lambda a, b: True) if bl is None else (lambda a, b: bl.get(a) == bl.get(b))
    for r in anchors:
        key = groups.get(r) or r
        m = mods.setdefault(key, {"name": key, "anchor": None, "refs": [], "group": bool(groups.get(r))})
        m["refs"].append(r)
        of[r] = key
    for k, m in mods.items():
        m["anchor"] = sorted(m["refs"], key=lambda r: (-parts[r]["n_pads"], r))[0]
    pads = NC.net_pads(B)
    rail = {n for n, i in cls.items() if i["class"] == "rail"} | {n for n in pads if NC.is_ground(n)}
    # pass 2: owned supports
    left = []
    for r in sorted(parts):
        if r in of or MECH.match(r):
            continue
        ic = owner.get(r)
        if ic and ic in of and same(ic, r):
            of[r] = of[ic]
            mods[of[ic]]["refs"].append(r)
        else:
            left.append(r)
    # pass 3: connectivity, then nearest
    mod_c = {k: _centre(parts[m["anchor"]]) for k, m in mods.items()}
    for r in left:
        score = Counter()
        for q in parts[r]["pads"]:
            n = q["net"]
            if not n or n in rail:
                continue
            for o in pads.get(n, []):
                if o["ref"] in of and o["ref"] != r and same(o["ref"], r):
                    score[of[o["ref"]]] += 1
        if score:
            best = sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        else:
            cx, cy = _centre(parts[r])
            if bl is not None:                       # with blocks the block pulls it; welding it to the nearest anchor would carry a jack's neighbour round the board
                mods[r] = {"name": r, "anchor": r, "refs": [r], "group": False}
                of[r] = r
                continue
            cand = sorted(mod_c)
            best = min(cand, key=lambda k: math.hypot(mod_c[k][0] - cx, mod_c[k][1] - cy))
        of[r] = best
        mods[best]["refs"].append(r)
    # far members (a rail cap owned by an IC across the board) would make the block huge: they stand alone. A support
    # within its limit of the pin it serves is never far (P5): the budget row, not the distance to the anchor's centre, decides.
    seated = {s["ref"] for c in cl for s in c["supports"] if s["sure"] and s["dist"] <= s["limit"] and owner.get(s["ref"]) == c["ic"]}
    for key in sorted(mods):
        m = mods[key]
        ax, ay = _centre(parts[m["anchor"]])
        for r in list(m["refs"]):
            if r == m["anchor"] or (m["group"] and r in groups):
                continue
            cx, cy = _centre(parts[r])
            if (math.hypot(cx - ax, cy - ay) > ATTACH_MM and r not in seated) or (r in fixed and m["anchor"] not in fixed):
                m["refs"].remove(r)
                of.pop(r)
        if bl is not None and not m["group"] and m["anchor"] not in fixed:      # a rigid unit with a part across the board has no legal pose
            own_ = {s["ref"] for c in cl if c["ic"] == m["anchor"] for s in c["supports"]} & seated
            unit_ = [m["anchor"]] + [r for r in m["refs"] if r in own_]
            rest = [r for r in m["refs"] if r not in unit_]
            while True:
                near = [r for r in rest if any(GM.rect_gap(parts[r]["court"], parts[u]["court"]) <= UNIT_GAP_MM for u in unit_)]
                if not near:
                    break
                unit_ += near
                rest = [r for r in rest if r not in near]
            for r in rest:
                m["refs"].remove(r)
                of.pop(r)
    # mechanical hardware: fixed single-part modules
    for r in sorted(parts):
        if r not in of:
            mods[r] = {"name": r, "anchor": r, "refs": [r], "group": False}
            of[r] = r
    legalised = {}
    if arrange:
        def detach(o):
            m = mods[of[o]]
            if o == m["anchor"] or o in fixed or (m["group"] and o in groups):
                return False
            m["refs"].remove(o)
            mods[o] = {"name": o, "anchor": o, "refs": [o], "group": False}
            of[o] = o
            return True
        legalised = _legalise_arranged(B, cons, fixed, cl, of, base0, orig, flips, refused, isolated, detach, strict=strict, back=bk)
        L = LGL.Legal(B, cons, fixed)
        backfilled = None
        if bk is not None and getattr(bk, "dense", False):      # (c) free single parts and (d) whole modules, hottest cells first
            from . import backfill as BF
            backfilled = BF.run(B, cons, spec, mods, of, fixed, bk, L, flips, LG.known(base0), log=log)
            _remeasure(B, cl)
        own = {s["ref"]: c["ic"] for c in cl for s in c["supports"] if s["sure"]}
        unit = [{"ref": r, "ic": own.get(r), "issues": [f"{k} {d}".strip() for k, d in L.part_issues(r)]}
                for r in sorted(isolated) if L.part_issues(r)]     # P5 R1: a template unit's parts must be legal where the unit stands
    out = []
    for key in sorted(mods):
        m = mods[key]
        a = parts[m["anchor"]]
        ax, ay = a["pos"]
        mem = {}
        for r in sorted(m["refs"]):
            p = parts[r]
            mem[r] = {"dx": round(p["pos"][0] - ax, 4), "dy": round(p["pos"][1] - ay, 4), "ang": round(p["angle"], 4), "side": p["side"]}
        mod = {"name": key, "anchor": m["anchor"], "members": mem, "fixed": m["anchor"] in fixed,
               "pos": [round(ax, 4), round(ay, 4)], "angle": round(a["angle"], 4), "side": a["side"],
               "fixed_members": sorted(r for r in m["refs"] if r in fixed and r != m["anchor"])}
        if m.get("mirror"):
            mod["mirror"] = True                                  # mirrored to the back as a unit (backfill.py): the input's escape copper is its mirror image
        if bl is not None:
            mod["block"] = bl.get(m["anchor"])
        _geometry(B, mod)
        out.append(mod)
    ports(B, out, of, cls)
    names = NC.pin_names(spec)
    for c in cl:                                 # P5: a regulator module is a rigid template; its loop lengths travel with it
        if c.get("regulator") and c["ic"] in of:
            mod = next(m for m in out if m["name"] == of[c["ic"]])
            inside = {"ic": c["ic"], "supports": [s for s in c["supports"] if of.get(s["ref"]) == mod["name"]]}
            if c.get("layout"):
                inside["layout"] = c["layout"]
            mod.setdefault("template", {})[c["ic"]] = CL.loop_metrics(B, inside, names.get(c["ic"], {}))
            km = ((c.get("layout") or {}).get("fact") or {}).get("inductor_keepout_mm")
            if isinstance(km, (int, float)) and not isinstance(km, bool) and km > 0:
                ax, ay = mod["pos"]                  # the inductor's courtyard grown by the margin, every layer, relative to the anchor
                der = (c.get("layout") or {}).get("fact", {}).get("derived")   # P5 M4: a derived value is soft (D71do)
                der = set((c.get("layout") or {}).get("fact") or {}) if der is True else {str(k) for k in der} if isinstance(der, (list, tuple)) else set()
                key = "keepouts_soft" if "inductor_keepout_mm" in der else "keepouts"
                for s in inside["supports"]:
                    if s["rank"] == 0 and s["ref"].startswith("L"):
                        q = B["parts"][s["ref"]]["court"]
                        mod.setdefault(key, []).append([round(q[0] - km - ax, 4), round(q[1] - km - ay, 4),
                                                               round(q[2] + km - ax, 4), round(q[3] + km - ay, 4)])
    return {"modules": out, "of": of, "rehomed": rehomed, "bared": bared, "flipped": sorted(flips), "backfill": backfilled if arrange else None,
            "unseated": CL.unseated(cl, fixed, refused) + [{"ref": r, "dist": 0.0, "ic": "", "pad": "", "limit": 0.0, "why": "input pose kept: " + "; ".join(w[:2])}
                                                          for r, w in sorted(legalised.items()) if r not in refused], "unit_illegal": unit, "legalised": legalised}


def _bared(B, rehomed, spec=None, facts=None, mpn_map=None):
    """Pins left bare by a re-home (P5 M2): the pin the part was taken from is a supply pin (the part's `supply_pins` fact; a tie-off
    such as EN on the rail wants no bypass; no fact = every pad counts) and has no two-pad capacitor to ground on its net within
    PB.BYPASS_MAX_MM (re-homed parts are not counted: they still sit where they were parked). -> [{ic, pad, net, was, nearest_mm}]."""
    from . import clusters as CL, powerbudget as PB, netclass as NC
    parts = B["parts"]
    out = []
    for ref, v in sorted(rehomed.items()):
        pin = next((q for q in parts[v["from"]]["pads"] if str(q["num"]) == str(v["left"])), None)
        if pin is None:
            continue
        sup, kind = CL._supply_pads(v["from"], [q for q in parts[v["from"]]["pads"] if q["net"] == pin["net"]], spec, facts, mpn_map)
        if kind == "supply" and not any(q is pin for q in sup):
            continue
        best = None
        for r, p in parts.items():
            if r in rehomed or not r.startswith("C") or len(p["pads"]) != 2 or not any(NC.is_ground(q["net"]) for q in p["pads"]):
                continue
            for q in p["pads"]:
                if q["net"] == pin["net"]:
                    d = math.hypot(q["x"] - pin["x"], q["y"] - pin["y"])
                    best = d if best is None else min(best, d)
        if best is None or best > PB.BYPASS_MAX_MM:
            out.append({"ic": v["from"], "pad": str(v["left"]), "net": pin["net"], "was": ref,
                        "nearest_mm": None if best is None else round(best, 2)})
    return out


def _remeasure(B, cl):
    """Distances of the cluster table after a seating pass (the table was measured before it), same rule as clusters.build."""
    from . import clusters as CL
    parts = B["parts"]
    for c in cl:
        halo = CL.HALO_MM if CL._pitch(parts[c["ic"]]) <= 0.5 else 0.0
        for s in c["supports"]:
            sp = next(q for q in parts[s["ref"]]["pads"] if q["num"] == s["via"])
            pin = next(q for q in parts[c["ic"]]["pads"] if q["num"] == s["pad"])
            s["dist"] = CL.support_dist(s, sp, pin, halo)


def pose(mod, X, Y, th):
    """{ref: (x, y, angle)} of the members with the anchor at (X, Y) and the block turned th degrees."""
    out = {}
    for r, m in mod["members"].items():
        rx, ry = GM.rot(m["dx"], m["dy"], th)
        out[r] = (X + rx, Y + ry, (m["ang"] + th + 180.0) % 360.0 - 180.0)
    return out


def _geometry(B, mod):
    parts = B["parts"]
    ax, ay = mod["pos"]
    rects, area = [], 0.0
    for r in mod["members"]:
        c = parts[r]["court"]
        rects.append(c)
        area += max(0.0, (c[2] - c[0]) * (c[3] - c[1]))
    mod["bbox"] = [round(min(c[0] for c in rects) - ax, 3), round(min(c[1] for c in rects) - ay, 3),
                   round(max(c[2] for c in rects) - ax, 3), round(max(c[3] for c in rects) - ay, 3)]
    mod["area"] = round(area, 2)
    mod["bbox_area"] = round((mod["bbox"][2] - mod["bbox"][0]) * (mod["bbox"][3] - mod["bbox"][1]), 2)


def ports(B, mods, of, cls):
    """per module: {net: {"N": n, "E": n, "S": n, "W": n}} for the nets that leave the block (pins of members vs pins elsewhere)."""
    from . import netclass as NC
    parts = B["parts"]
    pads = NC.net_pads(B)
    for mod in mods:
        mem = set(mod["members"])
        ax, ay = mod["pos"]
        x0, y0, x1, y1 = mod["bbox"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        pt = {}
        for n, ps in pads.items():
            inside = [q for q in ps if q["ref"] in mem]
            if not inside or len(inside) == len(ps):
                continue
            c = cls.get(n, {})
            e = {"N": 0, "E": 0, "S": 0, "W": 0}
            for q in inside:
                rx, ry = q["x"] - ax, q["y"] - ay
                d = {"N": ry - y0, "S": y1 - ry, "W": rx - x0, "E": x1 - rx}
                e[min(sorted(d), key=lambda k: d[k])] += 1
            pt[n] = {"c": c.get("class", "signal"), "pins": len(inside), "sides": {k: v for k, v in e.items() if v}}
        mod["ports"] = pt
        tot = {k: sum(v["sides"].get(k, 0) for v in pt.values()) for k in SIDES}
        mod["ports_per_side"] = tot


def fanouts(board, cons, spec, mods, a):
    """Solve each module's fan-out in isolation; stores `fanout` on every module. -> seconds."""
    from . import fanout as FO, routediag as RD
    B = RD.load(board)
    pol = FO.policy(B, cons, spec)
    job = {"params": FO.params(a, pol["pr"], board), "parts": pol["parts"], "nets": pol["nets"], "away": pol["away"],
           "signal_layers": pol["signal_layers"], "check_only": True,
           "modules": {m["name"]: {"refs": sorted(m["members"]), "origin": m["pos"]} for m in mods
                       if any(pol["parts"].get(r, {}).get("mode") not in (None, "skip") for r in m["members"])}}
    wd = tempfile.mkdtemp(prefix="modfan-")
    jp = os.path.join(wd, "job.json")
    json.dump(job, open(jp, "w"))
    t0 = time.time()
    r = _procs.run(["/usr/bin/python3", FO.HELPER, jp, board, os.path.join(wd, "unused.kicad_pcb")], capture_output=True, text=True)
    line = [l for l in r.stdout.splitlines() if l.startswith(FO.MARK)]
    if not line:
        raise SystemExit("modules: fan-out helper failed:\n" + (r.stderr or r.stdout)[-1500:])
    res = json.loads(line[-1][len(FO.MARK):])
    for m in mods:
        f = res.get(m["name"])
        if f is None:
            m["fanout"] = {"req": 0, "ok": 0, "blocked": []}
            continue
        req = len(f["pins"]) + len(f["thermal"])
        ok = sum(1 for p in f["pins"] if p["ok"]) + len(f["thermal"])
        m["fanout"] = {"req": req, "ok": ok, "pins": f["pins"], "thermal": f["thermal"],
                       "blocked": [f"{p['ref']}.{p['pin']}" for p in f["pins"] if not p["ok"]]}
    return time.time() - t0


def run(board, cons, spec, arrange=True, fan=True, a=None, log=None):
    from . import routediag as RD
    B = RD.load(board)
    M = build(B, cons, spec, arrange=arrange, log=log)
    secs = 0.0
    if fan:
        secs = fanouts(board, cons, spec, M["modules"], a)
    M["fan_secs"] = secs
    M["board"] = B
    return M


def store(path, M):
    """write the `modules` section into the map file at `path` (created from the board when missing)."""
    from . import fluxmap as FM
    m = FM.load(path) if os.path.exists(path) else {"fluxmap": 1}
    m["modules"] = M["modules"]
    FM.save(m, path)


def cmd_modules(a):
    from . import constraints as C
    from . import fanout as FO
    spec = _BD.load_spec(a.spec) if a.spec else None
    cons = C.load(a.constraints)
    from . import questions as QS
    S, cons, spec = QS.guard(a, "modules", a.board, cons, spec)
    if not hasattr(a, "reach"):
        a.reach = 2.2
    t0 = time.time()
    M = run(a.board, cons, spec, arrange=not a.no_arrange, fan=not a.no_fanout, a=_fanargs(a))
    mods = M["modules"]
    path = a.map or os.path.splitext(a.board)[0] + ".fluxmap.json"
    store(path, M)
    try:
        from . import facts as FA
        from . import routediag as RD
        if not a.map:
            FA.record(a.board, sources=FA.resolve(a.board, RD.load(a.board), cons, spec))
    except Exception:                                 # the record is advisory
        pass
    S.mark(path)
    nm = len(mods)
    nfix = sum(1 for m in mods if m["fixed"])
    multi = sorted((m for m in mods if len(m["members"]) > 1), key=lambda m: -m["area"])
    tot = {k: sum(m["ports_per_side"][k] for m in mods) for k in SIDES}
    blocked = [(m["name"], m["fanout"]["blocked"]) for m in mods if m.get("fanout") and m["fanout"]["blocked"]]
    req = sum(m["fanout"]["req"] for m in mods if m.get("fanout"))
    ok = sum(m["fanout"]["ok"] for m in mods if m.get("fanout"))
    if M.get("bared"):
        print(f"modules: {len(M['bared'])} pin(s) bared by re-homing (no bypass of their own): "
              + ", ".join(f"{b['ic']}.{b['pad']} ({b['was']} left)" for b in M["bared"]))
    if M.get("rehomed"):
        print(f"modules: {len(M['rehomed'])} bypass part(s) re-homed to their own IC's pin (per-pin demand): "
              + ", ".join(f"{r} {v['from']} -> {v['to']}.{v['pad']}" for r, v in sorted(M["rehomed"].items())))
    if M.get("unit_illegal"):
        print(f"modules: {len(M['unit_illegal'])} template part(s) not legal where their unit stands (the floorplan must move the unit): "
              + ", ".join(f"{u['ref']} ({'; '.join(u['issues'])})" for u in M["unit_illegal"]))
    if M.get("unseated"):
        print(f"modules: {len(M['unseated'])} support part(s) still beyond their limit: "
              + ", ".join(f"{u['ref']} {u['dist']:g} / {u['limit']:g} mm of {u['ic']}.{u['pad']} ({u['why']})" for u in M["unseated"]))
    print(f"modules: {nm} modules ({nfix} fixed, {len(multi)} with support parts, {sum(len(m['members']) for m in mods)} parts), "
          f"fan-out in isolation {ok}/{req} pins, {len(blocked)} modules with blocked pins; ports N{tot['N']} E{tot['E']} S{tot['S']} W{tot['W']}; "
          f"{time.time() - t0:.1f} s; wrote section 'modules' into {path}")
    try:                                              # breakout templates (breakout.py): the escape demand placement must keep free
        from . import breakout as BO, routediag as RD1
        Bb = RD1.load(a.board)
        rb = BO.solve(Bb, cons, spec, others=False)
        print(f"modules: breakout templates for {len(rb['templates'])} dense parts, {len(rb['pins'])} pins, depth "
              f"{max([s_['depth'] for t in rb['templates'].values() for s_ in t['sides']] or [0]):.2f} mm max; {len(rb['failed'])} pins without a lane in isolation")
    except Exception as e:                            # noqa: BLE001 - advisory
        print(f"modules: breakout templates unavailable: {type(e).__name__}: {e}")
    top = len(multi) if a.full_output else min(len(multi), a.top or 12)
    print(f"largest {top} modules (area mm2 of courtyards, parts, ports N/E/S/W, fan-out ok/req):")
    for m in multi[:top]:
        ps = m["ports_per_side"]
        fo = m.get("fanout") or {}
        print(f"  {m['name']:8s} {m['area']:7.1f} mm2  {len(m['members']):3d} parts  ports {ps['N']}/{ps['E']}/{ps['S']}/{ps['W']}"
              f"  fan-out {fo.get('ok', 0)}/{fo.get('req', 0)}" + ("  fixed" if m["fixed"] else ""))
    for n, b in blocked[: (len(blocked) if a.full_output else 10)]:
        print(f"  blocked in isolation: {n}: {', '.join(b)}")
    return 0


def _fanargs(a):
    import argparse
    return argparse.Namespace(track=None, clearance=None, via=None, drill=None, via_pad_gap=0.2, reach=2.2, lane=1.0, max_dom=60,
                              nodes=200000, repairs=12, check_only=True)


def add_parser(sub):
    p = sub.add_parser("modules", help="group ICs/connectors with their support parts into rigid modules: area, ports per side, "
                                       "isolated fan-out; stored in the map's `modules` section")
    p.add_argument("board")
    p.add_argument("--constraints", default=None)
    p.add_argument("--spec", default=None)
    p.add_argument("--map", default=None, help="map file to update (default <board>.fluxmap.json)")
    p.add_argument("--no-arrange", action="store_true", help="keep the source placement (no clusters.reseat)")
    p.add_argument("--no-fanout", action="store_true", help="skip the per-module fan-out")
    p.add_argument("--full", dest="full_output", action="store_true")
    p.add_argument("-q", "--quiet", dest="quiet", action="store_true")
    p.add_argument("--top", type=int, default=None)
    from . import questions as QS
    QS.add_args(p)
    p.set_defaults(fn=cmd_modules)
