"""Via structures a project's fab builds, and the escape of a dense part through them, layer by layer.

No fab's numbers are in here: every structure is the project's, from its fab's document.

    [[fab.via]]
    name = "u12"
    kind = "micro"                     # micro | blind | buried | through
    layers = ["F.Cu", "In1.Cu"]        # from, to
    pad_mm = 0.25                      # capture and target land
    drill_mm = 0.10
    source = "fab sheet p2"            # a structure without a source is not used
    clearance_mm = 0.075               # copper to the land; default: the plan's clearance
    in_pad = true                      # may stand in a component pad (filled and capped); default false
    stack_on = ["u23"]                 # structures it may stand on, same centre; default none: the next via is staggered
    depth_mm = 0.07                    # drill depth; default: from [[stackup.layers]] thicknesses when all of them are given
    aspect_max = 0.8                   # depth / drill the fab accepts; not checked when not given

Declared structures become the only non-through vias the board may hold.  Findings:
VIA_STRUCT_INCOMPLETE  a structure lacks a number or its source, so it is not used (WARN; FAIL when the board already uses its layers)
VIA_ASPECT (FAIL)      the hole is deeper than the fab's aspect ratio allows
VIA_STRUCT_UNDECLARED (FAIL)  a blind, buried or micro via of the board is none of the declared structures, or smaller
VIA_STACKED (FAIL)     two vias on one centre that the fab does not stack
"""
import math

KINDS = ("micro", "blind", "buried", "through")
_NEED = ("name", "layers", "pad_mm", "drill_mm", "source")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def declared(cons):
    v = ((cons or {}).get("fab") or {}).get("via") or []
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def depth(s, cons, copper=None):
    """Drill depth in mm: `depth_mm`, else the dielectrics and inner copper between the two layers; None when a thickness is missing."""
    if _num(s.get("depth_mm")):
        return float(s["depth_mm"])
    rows = [r for r in ((cons or {}).get("stackup") or {}).get("layers") or [] if isinstance(r, dict)]
    at = {r.get("name"): i for i, r in enumerate(rows)}
    a, b = (at.get(x) for x in s["layers"])
    if a is None or b is None:
        return None
    between = rows[min(a, b) + 1:max(a, b)]
    return round(sum(float(r["thickness"]) for r in between), 4) if between and all(_num(r.get("thickness")) for r in between) else None


def structures(cons):
    """-> (usable structures, [(structure, what is missing)])."""
    ok, bad = [], []
    for s in declared(cons):
        miss = [k for k in _NEED if not s.get(k)]
        if s.get("kind") not in KINDS:
            miss.append("kind")
        if not miss and (len(s["layers"]) != 2 or not _num(s["pad_mm"]) or not _num(s["drill_mm"]) or s["drill_mm"] >= s["pad_mm"]):
            miss.append("layers [from, to] and drill_mm < pad_mm")
        (bad.append((s, miss)) if miss else ok.append(s))
    return ok, bad


def default_floor(cons, base=0.127):
    """Track/gap floor of the planners when `[plan] floor_mm` is not set: a project that declares microvias has chosen a finer process, whose own
    [fab] minimum is then the floor; every other project keeps `base`."""
    fab = (cons or {}).get("fab") or {}
    own = [fab[k] for k in ("min_track_mm", "min_clearance_mm") if _num(fab.get(k))]
    return min(base, max(map(float, own))) if own and any(s["kind"] == "micro" for s in structures(cons)[0]) else base


def check(cons, vias=(), copper=()):
    """Findings on the declared structures and on the board's vias ({type, layers "A-B", dia_mm, drill_mm, x, y, net})."""
    from .preroute import _f
    ok, bad = structures(cons)
    if not declared(cons):
        return []
    spans = {frozenset(v["layers"].split("-")) for v in vias if v["type"] != "through"}
    out = [_f("FAIL" if frozenset(s.get("layers") or ()) in spans else "WARN", "VIA_STRUCT_INCOMPLETE",
              f"via structure {s.get('name') or '?'}: {', '.join(miss)} missing, not used") for s, miss in bad]
    for s in ok:
        d = depth(s, cons)
        if _num(s.get("aspect_max")) and d is None:
            out.append(_f("WARN", "VIA_STRUCT_INCOMPLETE", f"via structure {s['name']}: no depth_mm and no full [[stackup.layers]]; its aspect ratio is not checked"))
        elif _num(s.get("aspect_max")) and d / s["drill_mm"] > s["aspect_max"] + 1e-9:
            out.append(_f("FAIL", "VIA_ASPECT", f"via structure {s['name']}: {d:g} mm deep / {s['drill_mm']:g} mm drill = {d / s['drill_mm']:.2f}, the fab accepts "
                          f"{s['aspect_max']:g} ({s['source']})", value=round(d / s["drill_mm"], 3), limit=s["aspect_max"]))
    fits = lambda v, s: (v["type"] == s["kind"] and frozenset(v["layers"].split("-")) == frozenset(s["layers"])
                         and v["dia_mm"] >= s["pad_mm"] - 1e-4 and v["drill_mm"] >= s["drill_mm"] - 1e-4)
    of, odd = {}, []
    for i, v in enumerate(vias):
        if v["type"] == "through":
            continue
        s = next((s for s in ok if fits(v, s)), None)
        of[i] = s
        if s is None:
            odd.append(v)
    if odd:
        out.append(_f("FAIL", "VIA_STRUCT_UNDECLARED", f"{len(odd)} via(s) are none of the declared structures: " + "; ".join(
            f"{v['net']} ({v['x']:g},{v['y']:g}) {v['type']} {v['layers']} {v['dia_mm']:g}/{v['drill_mm']:g}" for v in odd[:8]), refs=sorted({v["net"] for v in odd})))
    at, stacked = {}, []
    for i, s in of.items():
        if s:
            at.setdefault((round(vias[i]["x"], 2), round(vias[i]["y"], 2)), []).append((vias[i], s))
    for xy, g in sorted(at.items()):
        for j, (v, s) in enumerate(g):
            for w, t in g[j + 1:]:
                if set(s["layers"]) & set(t["layers"]) and t["name"] not in (s.get("stack_on") or ()) and s["name"] not in (t.get("stack_on") or ()):
                    stacked.append(f"{v['net']} ({xy[0]:g},{xy[1]:g}) {s['name']} on {t['name']}")
    if stacked:
        out.append(_f("FAIL", "VIA_STACKED", f"{len(stacked)} via pair(s) share a centre but are not declared stackable: " + "; ".join(stacked[:8])))
    return out


def chains(ok, side):
    """{layer: [structures from the part's side down to it]}: the shortest way down; a step not in `stack_on` is staggered."""
    out, todo = {}, [(side, [])]
    while todo:
        ly, way = todo.pop(0)
        for s in ok:
            if s["kind"] == "through" or ly not in s["layers"]:
                continue
            to = s["layers"][1] if s["layers"][0] == ly else s["layers"][0]
            if to != side and to not in out:
                out[to] = way + [s]
                todo.append((to, way + [s]))
    return out


def tracks_between(pitch, land, track, clr):
    """Tracks that pass between two lands `pitch` apart; -1 = the lands themselves do not clear each other."""
    gap = pitch - land
    if gap < clr - 1e-9:
        return -1
    return max(0, int(math.floor((gap - clr) / (track + clr) + 1e-9)))


def _rings(pads, pitch):
    """{pad num: rows between it and the nearest edge of the pad field}."""
    rank = lambda vs: {v: i for i, v in enumerate(sorted(vs))}
    q = lambda v: round(v / pitch)
    x, y = rank({q(p["x"]) for p in pads}), rank({q(p["y"]) for p in pads})
    return {p["num"]: min(x[q(p["x"])], len(x) - 1 - x[q(p["x"])], y[q(p["y"])], len(y) - 1 - y[q(p["y"])]) for p in pads}


def escape(B, cons, pr, plan, ob):
    """Serve the pins the surface and the through vias left without a way out.  A signal row leaves on the first layer below with a free
    channel: lands at the part's pitch let 1 + (tracks between them) rows out per layer, outer rows first; a plane pin needs a way
    down to its plane.  Changes plan.pins; -> {ref: {"layers": {layer: pins}, "left": n, "rows": {layer: rows}}}."""
    from . import escapeplan as EP, preroute as PR
    ok = structures(cons)[0]
    if not any(s["kind"] != "through" for s in ok):
        return {}
    sig, _pl = PR.layer_split(B, cons)
    res, by = {}, {}
    for key, rec in plan.pins.items():
        if rec.get("kind") in ("sealed", "no_site"):
            by.setdefault(key[0], []).append(rec)
    taken = []
    for ref, recs in sorted(by.items()):
        part = B["parts"][ref]
        side, pads = part["side"], {q["num"]: q for q in part["pads"] if not q.get("np")}
        way, pitch = chains(ok, side), EP.part_pitch(part)
        if not way or pitch > 100:
            continue
        ring = _rings(list(pads.values()), pitch)
        rows, first = {}, min((ring[r["pad"]] for r in recs if r["kind"] == "sealed"), default=0)
        for ly in (l for l in B["copper"] if l in way and l in sig):
            s = way[ly][-1]
            k = tracks_between(pitch, s["pad_mm"], pr["track_mm"], s.get("clearance_mm", pr["clearance_mm"]))
            rows[ly] = k + 1 if k >= 0 else 0
        info = {"layers": {}, "rows": rows, "left": 0}
        for rec in sorted(recs, key=lambda r: (ring[r["pad"]], r["pad"].zfill(4))):
            q = pads[rec["pad"]]
            if rec["kind"] == "no_site":
                ly = next((l for l in B["copper"] if l in way and l in plan.plane.get(rec["net"], {}).get("layers", ())), None)
                why = "no declared structure reaches its plane"
            else:
                n, ly, why = ring[rec["pad"]] - first, None, f"microvia layers full ({', '.join(f'{l} {r} row(s)' for l, r in rows.items()) or 'no signal layer reached'})"
                for l, r in rows.items():
                    if n < r:
                        ly = l
                        break
                    n -= r
            at = _site(ob, B, pr, q, side, way[ly][0], taken) if ly else None
            if ly and not at:
                why = f"no room for {way[ly][0]['name']} in or beside the pad"
            if not at:
                rec["blocker"] = why
                info["left"] += 1
                continue
            taken.append((at[0], at[1], way[ly][0], rec["net"]))
            rec.update(kind="via", via=[round(at[0], 3), round(at[1], 3)], stub=round(at[2], 2), struct=[s["name"] for s in way[ly]], escape_layer=ly, in_pad=at[2] == 0.0)
            rec.pop("blocker", None)
            info["layers"][ly] = info["layers"].get(ly, 0) + 1
        res[ref] = info
    return res


def _site(ob, B, pr, q, side, s, taken):
    """(x, y, stub) of a structure of pad q: in the pad when the fab fills it, else the nearest free place beside it; None = neither."""
    r, clr, land = s["pad_mm"] / 2, s.get("clearance_mm", pr["clearance_mm"]), frozenset(s["layers"])

    def free(x, y, own):
        for _k, rc, _n, _ref, _num in ob.hits((x - r - clr, y - r - clr, x + r + clr, y + r + clr), 0.0, land, q["net"], ignore=own):
            if math.hypot(max(rc[0] - x, 0.0, x - rc[2]), max(rc[1] - y, 0.0, y - rc[3])) < r + clr - 1e-9:
                return False
        if ob.keepout_hit(x, y, land, vias=True, net=q["net"], r=r):
            return False
        return all(math.hypot(x - a, y - b) >= r + t["pad_mm"] / 2 + clr - 1e-9 for a, b, t, n in taken if n != q["net"])
    own = ((q["ref"], q["num"]),)
    if s.get("in_pad") and free(q["x"], q["y"], own):
        return q["x"], q["y"], 0.0
    hw = pr["track_mm"] / 2 + pr["clearance_mm"]
    for k in range(1, int(pr["reach_mm"] / 0.05) + 1):
        for a in range(16):
            dx, dy = math.cos(a * math.pi / 8), math.sin(a * math.pi / 8)
            edge = min(q["ex"] / abs(dx) if abs(dx) > 1e-9 else 1e9, q["ey"] / abs(dy) if abs(dy) > 1e-9 else 1e9)
            if not s.get("in_pad") and k * 0.05 < r:                        # the hole may not cut the pad unless the fab fills it
                continue
            x, y = q["x"] + dx * (edge + k * 0.05), q["y"] + dy * (edge + k * 0.05)
            if not free(x, y, own):
                continue
            x0, y0 = q["x"] + dx * edge, q["y"] + dy * edge
            from .escapeplan import _seg_rect_gap
            box = (min(x0, x) - hw, min(y0, y) - hw, max(x0, x) + hw, max(y0, y) + hw)
            if all(_seg_rect_gap((x0, y0), (x, y), rc) >= hw - 1e-9 for _k, rc, _n, _r, _m in ob.hits(box, 0.0, frozenset({side}), q["net"], ignore=own)):
                return x, y, k * 0.05
    return None
