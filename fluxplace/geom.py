"""Rigid-body geometry on the routediag board model: move/rotate a part (its pads
and courtyard move with it), rectangle tests, a small spatial hash."""
import functools
import math
from collections import defaultdict

from . import boardfile as BF


def rot(x, y, deg):
    return BF._rot(x, y, deg)


@functools.lru_cache(maxsize=65536)
def pad_extent(w, h, ang):
    r = math.radians(ang)
    return (abs(w * math.cos(r)) / 2 + abs(h * math.sin(r)) / 2,
            abs(w * math.sin(r)) / 2 + abs(h * math.cos(r)) / 2)


def pad_size(q):
    """(w, h) of a pad's bounding rectangle: a trapezoid's rect_delta widens the box by |delta| per axis."""
    w, h = q["w"], q["h"]
    if q.get("shape") == "trapezoid" and q.get("delta"):
        w, h = w + abs(q["delta"][1]), h + abs(q["delta"][0])
    return w, h


def moved(part, x, y, ang):
    """(pads, court) of `part` as if its origin were at (x, y) with footprint
    angle `ang`. Pads are copies; the original part is untouched."""
    px, py = part["pos"]
    d = ang - part["angle"]
    c, s = math.cos(math.radians(d)), math.sin(math.radians(d))         # rot() of every pad, the angle taken once
    pads = []
    for p in part["pads"]:
        dx, dy = p["x"] - px, p["y"] - py
        q = dict(p)
        q["x"], q["y"] = x + (dx * c + dy * s), y + (-dx * s + dy * c)
        q["angle"] = p.get("angle", 0.0) + d
        q["ex"], q["ey"] = pad_extent(*pad_size(q), q["angle"])
        pads.append(q)
    x0, y0, x1, y1 = part["court"]
    cs = [rot(cx - px, cy - py, d) for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    court = (x + min(c[0] for c in cs), y + min(c[1] for c in cs),
             x + max(c[0] for c in cs), y + max(c[1] for c in cs))
    return pads, court


def place(part, x, y, ang):
    """Commit a move on the board model in place (pads and courtyard follow)."""
    pads, court = moved(part, x, y, ang)
    for old, new in zip(part["pads"], pads):      # in place: B["pads"] shares these dicts
        old.update(new)
    d = ang - part["angle"]
    for h in part.get("holes", ()):               # unnumbered NPTH holes ride along
        rx, ry = rot(h["x"] - part["pos"][0], h["y"] - part["pos"][1], d)
        h["x"], h["y"] = x + rx, y + ry
    part["court"], part["pos"], part["angle"] = court, (x, y), ang


def holes_of(part, pads=None):
    """Every drilled hole of `part`: PTH / NPTH pads (drill > 0) and the unnumbered NPTH holes (`part["holes"]`). A hole
    goes through the whole board: it occupies BOTH sides. `pads` = a hypothetical pad list (GM.moved) -> the holes as
    they would be there (the unnumbered ones follow the rigid motion recovered from the first pad pair)."""
    mine = [q for q in (pads if pads is not None else part["pads"]) if q.get("drill", 0) > 0 and (q.get("tht") or q.get("np"))]
    extra = list(part.get("holes", ()))
    if not extra:
        return mine
    if pads is None or pads is part["pads"]:
        return mine + extra
    px, py = part["pos"]
    if part["pads"] and pads:
        p0, q0 = part["pads"][0], pads[0]
        d = q0.get("angle", 0.0) - p0.get("angle", 0.0)
        rx, ry = rot(p0["x"] - px, p0["y"] - py, d)
        nx, ny = q0["x"] - rx, q0["y"] - ry
    else:
        nx, ny, d = px, py, 0.0
    out = []
    for h in extra:
        rx, ry = rot(h["x"] - px, h["y"] - py, d)
        q = dict(h)
        q["x"], q["y"] = nx + rx, ny + ry
        out.append(q)
    return mine + out


def overlap(a, b, gap=0.0):
    return a[0] < b[2] + gap and b[0] < a[2] + gap and a[1] < b[3] + gap and b[1] < a[3] + gap


def rect_gap(a, b):
    """Euclidean gap between two rectangles (0 when they touch or overlap)."""
    return math.hypot(max(0.0, a[0] - b[2], b[0] - a[2]), max(0.0, a[1] - b[3], b[1] - a[3]))


def inside(r, outer, eps=1e-3):
    return (r[0] >= outer[0] - eps and r[1] >= outer[1] - eps
            and r[2] <= outer[2] + eps and r[3] <= outer[3] + eps)


def poly_has(pts, x, y):
    ins, j = False, len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            ins = not ins
        j = i
    return ins


MASK_MARGIN = 0.05      # mm: copper this close to a solder-mask opening is bridged by the opening's mask expansion


def poly_near(pts, x, y, r):
    """True when the disc (x, y, r) touches the polygon `pts`: centre inside it, or within r of an edge."""
    if poly_has(pts, x, y):
        return True
    for i in range(len(pts)):
        if _seg_pt((x, y), pts[i - 1], pts[i]) <= r:
            return True
    return False


class Hash:
    """Spatial hash of rectangles keyed by (ref, side)."""

    def __init__(self, cell=5.0):
        self.cell, self.g, self.r = cell, defaultdict(set), {}
        self.at = {}                                  # key -> the cells it is listed in

    def _cells(self, r):
        c = self.cell
        for i in range(int(math.floor(r[0] / c)), int(math.floor(r[2] / c)) + 1):
            for j in range(int(math.floor(r[1] / c)), int(math.floor(r[3] / c)) + 1):
                yield i, j

    def add(self, key, rect, side="F"):
        self.remove(key)
        self.r[key] = (rect, side)
        self.at[key] = cells = list(self._cells(rect))
        for c in cells:
            self.g[c].add(key)

    def remove(self, key):
        if key in self.r:
            for c in self.at.pop(key):
                self.g[c].discard(key)
            del self.r[key]

    def hits(self, rect, side="F", gap=0.0, ignore=()):
        g = (rect[0] - gap, rect[1] - gap, rect[2] + gap, rect[3] + gap)
        seen = set()
        for c in self._cells(g):
            got = [k for k in self.g.get(c, ()) if k not in seen and self.r[k][1] == side and overlap(self.r[k][0], rect, gap) and k not in ignore]
            if len(got) > 1:
                got.sort(key=str)                     # deterministic: no set-order dependence
            for k in got:
                seen.add(k)
                yield k


# ---- board outline (Edge.Cuts segments, arcs flattened; even-odd region) -----------------
def seg_hits_rect(a, b, r):
    """Does segment ab touch rectangle r (x0, y0, x1, y1)? Liang-Barsky."""
    x0, y0 = a
    dx, dy = b[0] - x0, b[1] - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - r[0]), (dx, r[2] - x0), (-dy, y0 - r[1]), (dy, r[3] - y0)):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            if t > t1:
                return False
            t0 = max(t0, t)
        else:
            if t < t0:
                return False
            t1 = min(t1, t)
    return t0 <= t1


def edge_has(edge, x, y):
    """Even-odd point-in-outline over a list of segments."""
    ins = False
    for (ax, ay), (bx, by) in edge:
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            ins = not ins
    return ins


def in_outline(B, rect, margin=0.0):
    """True when `rect` lies inside the board outline with at least `margin` mm to every
    outline segment. Rounded corners and cut-outs count; falls back to the bounding box
    when the board has no Edge.Cuts segments."""
    edge = B.get("edge")
    if not edge:
        bx = B["bbox"]
        return inside(rect, (bx[0] + margin, bx[1] + margin, bx[2] - margin, bx[3] - margin))
    bx = B["bbox"]
    if not inside(rect, (bx[0] + margin - 1e-3, bx[1] + margin - 1e-3, bx[2] - margin + 1e-3, bx[3] - margin + 1e-3)):
        return False
    infl = (rect[0] - margin, rect[1] - margin, rect[2] + margin, rect[3] + margin)
    for a, b in edge:
        if seg_hits_rect(a, b, infl):
            return False
    return edge_has(edge, (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)


def flip(part):
    """Flip a surface-mount part to the other side IN PLACE on the model, the way KiCad's Flip
    (left/right, about the footprint origin) does: world x mirrored about the origin, pad layers
    F.Cu <-> B.Cu, courtyard mirrored, footprint angle -> 180 - angle. Verified against pcbnew
    (`fluxplace/flip.py verify`). Through-hole parts cannot be flipped (ValueError)."""
    if part["tht"]:
        raise ValueError("a through-hole part cannot be flipped")
    ox, oy = part["pos"]
    sw = {"F.Cu": "B.Cu", "B.Cu": "F.Cu"}
    for q in part["pads"]:
        q["x"] = 2 * ox - q["x"]
        q["angle"] = (180.0 - q.get("angle", 0.0)) % 360.0
        q["layers"] = {sw.get(l, l) for l in q["layers"]}
    for h in part.get("holes", ()):
        h["x"] = 2 * ox - h["x"]
    x0, y0, x1, y1 = part["court"]
    part["court"] = (2 * ox - x1, y0, 2 * ox - x0, y1)
    part["side"] = sw[part["side"]]
    part["court_layers"] = {"F" if s == "B" else "B" for s in part.get("court_layers", ())}
    part["angle"] = (180.0 - part["angle"]) % 360.0


# ---- true pad shapes (collision gate): a pad = convex core polygon + radius ---------------------------------------
def pad_shape(q):
    """(core points, radius) of a pad: circle = point + r, oval = segment + r, roundrect = shrunk rect + r,
    rect / trapezoid / custom = the rotated size rectangle (custom: conservative). Angles are absolute (file form)."""
    w, h, sh = q["w"], q["h"], q.get("shape", "rect")
    a = q.get("angle", 0.0)
    if sh == "circle":
        return [(q["x"], q["y"])], w / 2
    if sh == "trapezoid" and q.get("delta"):
        # KiCad trapezoid: rect_delta (dx, dy) moves the top/bottom edges by dx/2 and the left/right edges by dy/2,
        # in opposite directions (verified against pcbnew GetEffectivePolygon: size 2x1, delta 0.4 0.2 -> corners
        # (-1.1,0.7) (1.1,0.3) (0.9,-0.3) (-0.9,-0.7))
        DX, DY = q["delta"][0] / 2, q["delta"][1] / 2
        hx, hy = w / 2, h / 2
        pts = [(-hx - DY, hy + DX), (hx + DY, hy - DX), (hx - DY, -hy + DX), (-hx + DY, -hy - DX)]
        return [(q["x"] + px, q["y"] + py) for px, py in (rot(x, y, a) for x, y in pts)], 0.0
    if sh == "oval":
        r = min(w, h) / 2
        hx, hy = (w / 2 - r, 0.0) if w >= h else (0.0, h / 2 - r)
        pts = [(-hx, -hy), (hx, hy)]
    else:
        r = min(w, h) * float(q.get("rr", 0.25)) if sh == "roundrect" else 0.0
        hx, hy = w / 2 - r, h / 2 - r
        pts = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
    # KiCad rotates by -angle on screen (y down): the same convention BF._rot uses for footprint children
    return [(q["x"] + px, q["y"] + py) for px, py in (rot(x, y, a) for x, y in pts)], r


def _seg_pt(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _segs_cross(a, b, c, d):
    def o(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d1, d2, d3, d4 = o(c, d, a), o(c, d, b), o(a, b, c), o(a, b, d)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 * d2 != 0 and d3 * d4 != 0


def _edges(pts):
    if len(pts) == 1:
        return [(pts[0], pts[0])]
    if len(pts) == 2:
        return [(pts[0], pts[1])]
    return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]


def core_gap(A, B):
    """Distance between two point sets read as polygons (1 pt = point, 2 = segment, 3+ = closed polygon);
    0 when they touch, cross or one contains the other."""
    if len(B) >= 3 and any(poly_has(B, *p) for p in A[:1]) or len(A) >= 3 and any(poly_has(A, *p) for p in B[:1]):
        return 0.0
    ea, eb = _edges(A), _edges(B)
    best = float("inf")
    for a, b in ea:
        for c, d in eb:
            if _segs_cross(a, b, c, d):
                return 0.0
            best = min(best, _seg_pt(a, c, d), _seg_pt(b, c, d), _seg_pt(c, a, b), _seg_pt(d, a, b))
    return best


def shape_gap(s, t):
    """Copper gap between two pad shapes (pad_shape); <= 0 = the copper overlaps."""
    return core_gap(s[0], t[0]) - s[1] - t[1]
