"""Mechanical envelopes in three dimensions: does the assembled board, with what is plugged into it, fit where it goes?

Two-dimensional courtyards cannot see a lever that swings into a lid, a cable that leaves through a rib or a heatsink under a shield.
Declared in the constraints; every name below except the keys of the stack is the project's own:

    [enclosure]
    inner_height_mm = 33.0           # floor to lid, inside
    board_bottom_mm = 6.0            # floor to the underside of the board
    board_thickness_mm = 1.6
    clearance_mm = 0.0               # air kept between any two bodies, and to lid and floor
    tolerance_mm = 0.0               # added to the faces of every body taken from a model file
    require = ["body"]               # envelopes every declared part must have or declare "none" (e.g. "mated", "backshell", "cable", "service")
    cover = "declared"               # "declared": only the parts listed below need envelopes; "connectors": every connector on the board
    require_source = false           # true: a number without a source counts as unknown
    unknown = "FAIL"                 # level of ENVELOPE_UNKNOWN; "WARN" while a design is young
    [[enclosure.zone]]               # a boss, rib, seal, battery: board x/y, z from the floor
    name = "boss"
    rect = [0, 0, 6, 6]
    z = [0, 33]
    [enclosure.part.J1]              # any part; named envelopes at the footprint's zero rotation
    body  = {extent = [-9, -8, 9, 8], z = [0, 18], source = "drawing p2"}
    mated = [{extent = [-9, -30, 9, 8], z = [0, 20]}, {extent = [-4, -60, 4, -30], z = [4, 14]}]      # several boxes: plug, then cable
    service = {extent = [-12, -60, 12, 10], z = [0, 31], clearance_mm = 2.0}
    latch = "none"                   # the part has none
    model = {file = "conn.step"}     # an envelope read from a model file (stepbox.py); offset / rotate / tolerance_mm optional
    passes = ["front wall"]          # zones and parts this part may go through on purpose

`extent` is x0, y0, x1, y1 mm from the footprint origin as KiCad draws it on its side; `z` is mm away from the board surface.
Heights of the other parts come from [placement.heights].  Inactive without a part, a zone or inner_height_mm.

ENVELOPE_COLLISION (FAIL): two bodies, or a body and the lid or floor, are closer than the clearance.
ENVELOPE_UNKNOWN: a dimension, a required envelope or a height is missing; "fits" cannot be said, so it is not said.
"""
from . import geom as GM

EPS = 1e-6
_SKIP = ("MH", "MK", "FID", "TP")
_OPTIONS = ("passes", "note")


def parts_of(cons):
    """{ref: {name: envelope}}; `connector` is the older name of the `part` table."""
    e = (cons or {}).get("enclosure") or {}
    return {**(e.get("connector") or {}), **(e.get("part") or {})}


def active(cons):
    e = (cons or {}).get("enclosure") or {}
    return bool(parts_of(cons) or e.get("zone") or "inner_height_mm" in e)


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _nums(v, n):
    return [float(x) for x in v] if isinstance(v, (list, tuple)) and len(v) == n and all(map(_num, v)) else None


def _rect(part, box):
    """Board rectangle of a footprint-frame box at the part's position and rotation."""
    pts = [GM.rot(x, y, part["angle"]) for x in (box[0], box[2]) for y in (box[1], box[3])]
    xs, ys = [p[0] + part["pos"][0] for p in pts], [p[1] + part["pos"][1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _z(side, z, under, top):
    return (top + z[0], top + z[1]) if side == "F" else (under - z[1], under - z[0])


def _hit(a, b, gap):
    return GM.overlap(a["rect"], b["rect"], gap - EPS) and a["z"][0] < b["z"][1] + gap - EPS and b["z"][0] < a["z"][1] + gap - EPS


def _boxes(v, base, tol):
    """[(extent, z, clearance, source)] of one envelope, or a string: why it is not known."""
    out = []
    for b in v if isinstance(v, list) else [v]:
        if not isinstance(b, dict):
            return "needs extent and z, or a model file"
        if b.get("file"):
            from . import stepbox as SX
            got = SX.envelope(b, base, tol)
            if isinstance(got, str):
                return got
            out.append((*got, float(b.get("clearance_mm", 0.0)), b.get("source") or b["file"]))
            continue
        x, z = _nums(b.get("extent"), 4), _nums(b.get("z"), 2)
        if not x or not z:
            return "needs extent and z"
        out.append((x, z, float(b.get("clearance_mm", 0.0)), b.get("source")))
    return out


def solids(B, cons):
    """-> (stack | None, [solid], [(refs, why)]): everything with a known place in space, and everything unknown.
    solid = {ref, kind, rect, z, clr, passes}; stack = {lid, under, top}."""
    from . import placerules as PL
    e = cons.get("enclosure") or {}
    cited, unknown, out = bool(e.get("require_source")), [], []
    dims = {k: e.get(k) for k in ("inner_height_mm", "board_bottom_mm", "board_thickness_mm")}
    miss = [k for k, v in dims.items() if not _num(v)]
    if miss:
        unknown.append(([], f"[enclosure] {', '.join(miss)} not given"))
    if cited and not e.get("source"):
        unknown.append(([], "[enclosure] has no source"))
    if miss:
        return None, out, unknown
    under = float(dims["board_bottom_mm"])
    stack = {"lid": float(dims["inner_height_mm"]), "under": under, "top": under + float(dims["board_thickness_mm"])}
    solid = lambda ref, kind, rect, z, clr=0.0, passes=(): out.append({"ref": ref, "kind": kind, "rect": tuple(rect), "z": tuple(z), "clr": clr, "passes": set(passes)})
    for i, k in enumerate(e.get("zone") or []):
        name, r, z = k.get("name") or f"zone {i + 1}", _nums(k.get("rect"), 4), _nums(k.get("z"), 2)
        if not r or not z or (cited and not k.get("source")):
            unknown.append(([], f"zone {name}: needs rect" + (", z and source" if cited else " and z")))
            continue
        solid(None, f"zone {name}", r, z, float(k.get("clearance_mm", 0.0)))
    decl = parts_of(cons)
    for ref, c in sorted(decl.items()):
        p = B["parts"].get(ref)
        if p is None:
            unknown.append(([ref], f"{ref}: declared in [enclosure] but not on the board"))
            continue
        for kind in sorted(set(e.get("require", ["body"])) | {k for k in c if k not in _OPTIONS}):
            v = c.get(kind)
            if v == "none":
                continue
            got = "not given" if v is None else _boxes(v, e.get("_dir", "."), float(e.get("tolerance_mm", 0.0)))
            if not isinstance(got, str) and cited and not all(s for *_x, s in got):
                got = "has no source"
            if isinstance(got, str):
                unknown.append(([ref], f"{ref}: {kind} envelope {got}"))
                continue
            for x, z, clr, _s in got:
                solid(ref, kind, _rect(p, x), _z(p["side"][0], z, under, stack["top"]), clr, c.get("passes") or ())
    from .connectors import is_connector
    bare = sorted(r for r, p in B["parts"].items() if r not in decl and is_connector(r, p)) if e.get("cover") == "connectors" else []
    if bare:
        unknown.append((bare, f"no envelope declared for connector(s) {', '.join(bare[:8])}"))
    tall = []
    for ref, p in sorted(B["parts"].items()):
        if ref in decl or ref in bare or ref.startswith(_SKIP):
            continue
        h, _src = PL.height_info(B, cons, ref)
        if h is None:
            tall.append(ref)
        else:
            solid(ref, "part", p["court"], _z(p["side"][0], (0.0, float(h)), under, stack["top"]))
    if tall:
        unknown.append((tall, f"height unknown for {len(tall)} part(s) ({', '.join(tall[:8])}); give [placement.heights]"))
    return stack, out, unknown


def findings(B, cons):
    from .preroute import _f
    if not active(cons):
        return []
    e = cons["enclosure"]
    stack, sol, unknown = solids(B, cons)
    lvl, air = "WARN" if str(e.get("unknown", "FAIL")).upper() == "WARN" else "FAIL", float(e.get("clearance_mm", 0.0))
    out = [_f(lvl, "ENVELOPE_UNKNOWN", why, refs=refs) for refs, why in unknown]
    if stack is None:
        return out
    nm = lambda s: f"{s['ref']} {s['kind']}" if s["ref"] else s["kind"]
    hit = lambda msg, refs, **k: out.append(_f("FAIL", "ENVELOPE_COLLISION", msg, refs=refs, **k))
    for s in sol:
        if s["ref"] is None:
            continue
        gap = max(air, s["clr"])
        need = f" with {gap:g} mm clearance" if gap else ""
        if s["z"][1] + gap > stack["lid"] + EPS:
            hit(f"{nm(s)} reaches {s['z'][1]:.2f} mm, the lid is at {stack['lid']:.2f} mm{need}", [s["ref"]], value=round(s["z"][1], 3), limit=stack["lid"])
        if s["z"][0] - gap < -EPS:
            hit(f"{nm(s)} reaches {-s['z'][0]:.2f} mm below the enclosure floor{need}", [s["ref"]], value=round(s["z"][0], 3), limit=0.0)
    for i, a in enumerate(sol):
        for b in sol[i + 1:]:
            if a["ref"] == b["ref"] or (a["kind"] == b["kind"] == "part"):      # part against part is the courtyard check's
                continue
            if any(y["ref"] in x["passes"] or y["kind"].removeprefix("zone ") in x["passes"] for x, y in ((a, b), (b, a))):
                continue
            gap = max(air, a["clr"], b["clr"])
            if _hit(a, b, gap):
                hit(f"{nm(a)} meets {nm(b)}" + (f" ({gap:g} mm clearance)" if gap else ""), [r for r in (a["ref"], b["ref"]) if r])
    return out


def section(B, cons):
    """The map's `board.enclosure`: the stack, every envelope and the verdict; None when nothing is declared."""
    if not active(cons):
        return None
    stack, sol, _u = solids(B, cons)
    f = findings(B, cons)
    return {"stack": stack, "verdict": verdict(f), "findings": [{"code": x["code"], "msg": x["msg"]} for x in f],
            "envelopes": [{"ref": s["ref"], "kind": s["kind"], "rect": [round(v, 2) for v in s["rect"]], "z": [round(v, 2) for v in s["z"]]}
                          for s in sol if s["kind"] != "part"]}


def verdict(f):
    codes = {x["code"] for x in f}
    return "collision" if "ENVELOPE_COLLISION" in codes else "unknown" if "ENVELOPE_UNKNOWN" in codes else "fits"
