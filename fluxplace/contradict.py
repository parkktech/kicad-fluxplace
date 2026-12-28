"""Rules of the constraints that no placement can meet together, found BEFORE anything is placed.

A placer that is handed a contradiction runs its whole time and ends with a hard rule unmet, and the report then names the
part, not the two rules. Three kinds are proven here, each from the geometry of the rules alone (never from a search, so a
row is a certainty, not a guess):

  seat      a part with an explicit coordinate (`[lock.at]`, locked footprint) stands in a hard room that excludes it, or
            outside the hard room it must be in
  room      a part must stay inside a hard `keep = "in"` region, and the hard regions that exclude it leave no free place in it
            that takes its courtyard, on either side and in any quarter turn
  distance  parts that stay (`[lock.at]`, locked) are farther apart than the hard `[[intent.near]]` items between them allow, all
            links and the parts in between counted at full length; or a hard `near` and a hard `away` of one pair exclude each other

An unknown height is not a contradiction (the INTENT gate asks for it). `[intent] contradictions = "warn"` reports and goes on.
"""
import copy
import heapq
import itertools
import math

from . import geom as GM

EPS = 1e-6


def explicit(B, cons):
    """refs whose coordinate is the owner's word: the placer neither moves them nor may choose another place."""
    at = set((((cons or {}).get("lock") or {}).get("at") or {}))
    free = set(((cons or {}).get("floorplan") or {}).get("movable", []) or [])
    return {r for r, p in B["parts"].items() if (r in at or p.get("locked")) and r not in free}


def seated(B, cons):
    """(board model with every `[lock.at]` part at its row, refs that cannot be judged). The input is not changed. A row on the other
    side of the board than the part is now needs KiCad's flip (`lockat.apply`): such a part is judged once it has been flipped."""
    parts, unknown = dict(B["parts"]), set()
    for r, v in sorted((((cons or {}).get("lock") or {}).get("at") or {}).items()):
        if r not in parts:
            continue                               # lockat.apply names it
        p = parts[r]
        side = next((str(s).upper()[:1] for s in v[2:] if isinstance(s, str)), p["side"][0])
        angle = next((float(a) for a in v[2:] if not isinstance(a, str)), p["angle"])
        if side != p["side"][0]:
            unknown.add(r)
        elif max(abs(p["pos"][0] - v[0]), abs(p["pos"][1] - v[1]), abs((angle - p["angle"] + 180) % 360 - 180)) > 0.01:
            parts[r] = copy.deepcopy(p)
            GM.place(parts[r], float(v[0]), float(v[1]), angle % 360.0)
    return dict(B, parts=parts), unknown


def _hard_zones(B, cons, held):
    from . import intent as IT
    soft = {r["name"] for r in IT.items(B, cons)["region"] if not r["hard"]}
    under = {r["name"] for r in IT.items(B, cons)["region"] if r["under"]}
    Z = IT.Zones(B, cons, held=held)
    Z.z = [z for z in Z.z if z["kind"] in ("region", "keepin") and z["name"] not in soft]
    return Z, under


def _counts(Z, z, ref, side=None):
    """does hard zone `z` exclude `ref` for certain (on `side` when given)?"""
    part = Z.B["parts"][ref]
    was = part["side"]
    if side:
        part["side"] = side + was[1:]
    try:
        if z["max_h"] is not None and ref not in Z.top and part["side"][0] in z["sides"] and Z.h(ref) is None:
            return False                           # nobody knows the height: asked by the gate, not refused here
        return Z.applies(z, ref)
    finally:
        part["side"] = was


def _fits(w, h, room, blocks):
    """is there a place for a w x h box in `room` clear of `blocks`? Exact: a free box can be slid left and down until it touches
    the room or a block, so only those corners need to be tried."""
    x0, y0, x1, y1 = room
    xs = sorted({x0} | {b[2] for b in blocks if x0 < b[2] < x1})
    ys = sorted({y0} | {b[3] for b in blocks if y0 < b[3] < y1})
    for x in xs:
        if x + w > x1 + EPS:
            break
        for y in ys:
            if y + h > y1 + EPS:
                break
            if not any(x < b[2] - EPS and b[0] < x + w - EPS and y < b[3] - EPS and b[1] < y + h - EPS for b in blocks):
                return True
    return False


def _reach(part):
    """the farthest two pads of a part lie from each other: what it adds at most to a chain it stands in."""
    ps = [q for q in part["pads"] if not q.get("np")]
    return max((math.hypot(a["x"] - b["x"], a["y"] - b["y"]) for a, b in itertools.combinations(ps, 2)), default=0.0)


def _pad_gap(a, b):
    return min((math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for p in a["pads"] if not p.get("np")
                for q in b["pads"] if not q.get("np")), default=None)


def find(B, cons):
    """[{kind, refs, rules, text}], empty when nothing is proven impossible."""
    from . import intent as IT
    if not IT.section(cons):
        return []
    B, unknown = seated(B, cons)
    parts, out = B["parts"], []
    it = IT.items(B, cons)
    stay = explicit(B, cons) - unknown
    Z, under = _hard_zones(B, cons, stay)
    for r in sorted(stay):
        c = parts[r]["court"]
        names = []
        for z in Z.z:
            if z["name"] not in names and GM.overlap(c, z["rect"]) and _counts(Z, z, r):
                names.append(z["name"])
                how = "outside its room" if z["kind"] == "keepin" else "in the room"
                out.append({"kind": "seat", "refs": [r], "rules": [z["name"]],
                            "text": f"{r} has a fixed coordinate ({parts[r]['pos'][0]:g}, {parts[r]['pos'][1]:g}) and stands {how} "
                                    f"{z['name']}" + ("" if z["kind"] == "keepin" else ", which excludes it")})
    outs = [z for z in Z.z if z["kind"] == "region" and z["name"] not in under]
    for reg in it["region"]:
        if reg["keep"] != "in" or not reg["hard"] or reg["under"]:
            continue
        room = IT.region_rect(B, reg)
        if room is None:
            continue
        for r in sorted(set(reg["refs"] or ()) - stay - unknown):
            c = parts[r]["court"]
            w, h = c[2] - c[0], c[3] - c[1]
            if any(not q.get("np") for q in parts[r]["pads"]) and not any(
                    _fits(a, b, room, [z["rect"] for z in outs if _counts(Z, z, r, side)])
                    for side in "FB" for a, b in ((w, h), (h, w))):
                cut = sorted({z["name"] for z in outs if GM.overlap(z["rect"], room) and (_counts(Z, z, r, "F") or _counts(Z, z, r, "B"))})
                out.append({"kind": "room", "refs": [r], "rules": [reg["name"]] + cut,
                            "text": f"{r} ({w:.2f} x {h:.2f} mm) must stay in {reg['name']}, where it has no free place"
                                    + (f": {', '.join(cut)} exclude(s) it" if cut else ": the room is smaller than the part")})
    out += _distances(parts, it, stay)
    return out


def _distances(parts, it, stay):
    out, step = [], {}

    solid = {r for r, p in parts.items() if any(not q.get("np") for q in p["pads"])}

    def link(a, b, length, name):
        if a not in solid or b not in solid:       # `near` measures a part without pads by its courtyard: no bound from pads
            return
        for x, y in ((a, b), (b, a)):
            if length < step.setdefault(x, {}).get(y, (1e18,))[0]:
                step[x][y] = (length, name)
    size = {}

    def reach(r):
        if r not in size:
            size[r] = _reach(parts[r])
        return size[r]
    pairs = {}
    for n in it["near"]:
        if not n["hard"]:
            continue
        ch = n.get("chain")
        for i, j in itertools.combinations(range(len(ch)), 2) if ch else ():
            link(ch[i], ch[j], n["max"] + sum(reach(r) for r in ch[i + 1:j]), n["name"])
        for r in () if ch else n["refs"]:
            if r != n["to"]:
                link(r, n["to"], n["max"], n["name"])
        for a, b in zip(ch, ch[1:]) if ch else [(r, n["to"]) for r in n["refs"] if r != n["to"]]:
            k = tuple(sorted((a, b)))
            pairs[k] = min(pairs.get(k, (1e18, "")), (n["max"], n["name"]))
    for a in sorted(stay & set(step)):
        best, heap = {a: 0.0}, [(0.0, a, (a,), ())]
        while heap:
            d, r, way, names = heapq.heappop(heap)
            if d > best.get(r, 1e18) + EPS:
                continue
            if r != a and r in stay:               # the next part that stays: judged here, never walked through
                gap = _pad_gap(parts[a], parts[r])
                if a < r and gap is not None and gap > d + 1e-3:
                    out.append({"kind": "distance", "refs": list(way), "rules": sorted(set(names)),
                                "text": f"{a} and {r} have fixed coordinates {gap:.2f} mm apart (pad to pad); the hard distances "
                                        f"{' - '.join(way)} reach {d:.2f} mm at most ({', '.join(dict.fromkeys(names))})"})
                continue
            for o, (length, name) in sorted(step.get(r, {}).items()):
                nd = d + length + (reach(r) if r != a else 0.0)
                if o not in way and nd < best.get(o, 1e18) - EPS:
                    best[o] = nd
                    heapq.heappush(heap, (nd, o, way + (o,), names + (name,)))
    for w in it["away"]:
        if not w["hard"]:
            continue
        for k in sorted({tuple(sorted((x, y))) for x in w["a"] for y in w["b"] if x != y} & set(pairs)):
            lim, name = pairs[k]
            if lim < w["min"] - EPS and not (set(k) <= stay):
                # `near` counts pad to pad, `away` courtyard to courtyard, and a courtyard holds its pads: the pads are never closer
                if all(_pads_inside(parts[r]) for r in k):
                    out.append({"kind": "distance", "refs": list(k), "rules": [name, w["name"]],
                                "text": f"{k[0]} and {k[1]} must be within {lim:g} mm ({name}) and at least {w['min']:g} mm apart ({w['name']})"})
    return out


def _pads_inside(part):
    c = part["court"]
    return all(c[0] - EPS <= q["x"] <= c[2] + EPS and c[1] - EPS <= q["y"] <= c[3] + EPS for q in part["pads"] if not q.get("np"))


def lines(found, top=12):
    L = [f"  CONTRADICTION {f['kind']}: {f['text']}" for f in found[:top]]
    return L + ([f"  and {len(found) - top} more"] if len(found) > top else [])


def refuse(B, cons, who, log=print):
    """Before a placer starts: SystemExit when rules exclude each other (or the lines only, `[intent] contradictions = "warn"`)."""
    from . import intent as IT
    if not IT.enabled(cons):
        return []
    mode = str(IT.section(cons).get("contradictions", "refuse")).lower()
    if mode not in ("refuse", "warn"):
        raise SystemExit(f"[intent] contradictions = {mode!r}: use \"refuse\" or \"warn\"")
    found = find(B, cons)
    if not found:
        return found
    text = "\n".join(lines(found))
    if mode == "refuse":
        raise SystemExit(f"{who}: REFUSED: {len(found)} rule(s) that no placement can meet; nothing was placed\n{text}\n"
                         "  change one of the named rules or seats")
    (log or print)(f"{who}: WARNING: {len(found)} rule(s) that no placement can meet\n{text}")
    return found
