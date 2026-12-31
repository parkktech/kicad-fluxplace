"""`fluxplace marks BOARD --out O`: alignment marks (fiducials) for the machine that places the parts (docs/commands/marks.md).

A side with soldered chips needs three of them, far apart and not on one line: from these the machine takes place, angle and stretch of the
board. A mark is a round bare pad in a larger opening of the solder mask, with nothing else in the opening. They are easy to forget: no net asks
for them and no rule of KiCad misses them.

    [marks]
    auto = true              # false: the pipeline sets none by itself
    copper_mm = 1.0          # the pad
    mask_mm = 2.0            # the opening round it, free of copper, print and parts
    edge_mm = 5.0            # from the board edge to the middle of a mark: the rails of the machine cover the rest
    local = ["U1"]           # two more marks at opposite corners of these parts (fine pitch, ball grids)
"""
import itertools
import json
import math
import os
import re

from . import escapeplan as EP

NAME = re.compile(r"fiducial", re.I)
NEED = 3
FLAT = 0.2                    # the lowest height of the triangle, as a share of the shorter side of the board: less is as good as a line
LOCAL_FAR = 10.0              # a mark further off than this from the corner of its part says nothing about the part


def _cfg(cons):
    c = dict({"auto": True, "copper_mm": 1.0, "mask_mm": 2.0, "edge_mm": 5.0, "local": []}, **((cons or {}).get("marks") or {}))
    odd = sorted(set(c) - {"auto", "copper_mm", "mask_mm", "edge_mm", "local"})
    if odd:
        raise SystemExit(f"marks: [marks] does not know {', '.join(odd)}")
    if c["mask_mm"] < c["copper_mm"] + 0.2:
        raise SystemExit("marks: [marks] mask_mm has to leave a ring of bare board round copper_mm")
    return c


def is_mark(ref, name):
    return bool(NAME.search(name or "")) or bool(re.fullmatch(r"FID\d+", ref or ""))


def height(pts):
    """The lowest height of the widest triangle of these points: 0 for two of them, or for a line."""
    best = 0.0
    for a, b, c in itertools.combinations(pts, 3):
        area = abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]))
        best = max(best, area / max(math.dist(a, b), math.dist(b, c), math.dist(a, c), 1e-9))
    return best


def missing(B):
    """[(side, marks there, why)] for the sides of a loaded board (routediag) with soldered chips and no three good marks."""
    out = []
    P = B["parts"]
    xy = [p["pos"] for p in P.values()]
    for side in ("F.Cu", "B.Cu"):
        on = {r: p for r, p in P.items() if p["side"] == side}
        if not any(p["n_pads"] > 1 and not EP.is_mech(r) and any(not q["tht"] and not q.get("np") for q in p["pads"]) for r, p in on.items()):
            continue
        at = [p["pos"] for r, p in on.items() if is_mark(r, p["fp"])]
        short = min(max(p[i] for p in xy) - min(p[i] for p in xy) for i in (0, 1))
        if len(at) < NEED:
            out.append((side, len(at), f"{len(at)} of {NEED}"))
        elif height(at) < FLAT * short:
            out.append((side, len(at), "they stand nearly on one line"))
    return out


def _taken(b, side, keep):
    """Everything on `side` that a mark has to stay clear of, grown by `keep` (nm)."""
    import pcbnew as K
    back = side == "B.Cu"
    cu, mask, silk, yard = (K.B_Cu, K.B_Mask, K.B_SilkS, K.B_CrtYd) if back else (K.F_Cu, K.F_Mask, K.F_SilkS, K.F_CrtYd)
    err, bad = K.FromMM(0.01), K.SHAPE_POLY_SET()
    for f in b.GetFootprints():
        c = K.SHAPE_POLY_SET(f.GetCourtyard(yard))
        if c.OutlineCount():
            c.Inflate(keep, K.CORNER_STRATEGY_ROUND_ALL_CORNERS, err)
            bad.BooleanAdd(c)
        for p in f.Pads():
            if p.IsOnLayer(cu) or p.IsOnLayer(mask):
                p.TransformShapeToPolygon(bad, cu, keep + max(0, p.GetSolderMaskExpansion(cu)), err, K.ERROR_OUTSIDE)
            if p.GetDrillSize().x:
                p.TransformHoleToPolygon(bad, keep, err, K.ERROR_OUTSIDE)
        for g in [*f.GraphicalItems(), *f.GetFields()]:
            if g.GetLayer() in (cu, mask, silk) and (g.GetLayer() != silk or not hasattr(g, "IsVisible") or g.IsVisible()):
                g.TransformShapeToPolygon(bad, g.GetLayer(), keep, err, K.ERROR_OUTSIDE)
    for g in b.GetDrawings():
        if g.GetLayer() in (cu, mask, silk):
            g.TransformShapeToPolygon(bad, g.GetLayer(), keep, err, K.ERROR_OUTSIDE)
    for t in b.GetTracks():
        if t.IsOnLayer(cu):
            t.TransformShapeToPolygon(bad, cu, keep, err, K.ERROR_OUTSIDE)
    for z in [*b.Zones(), *(z for f in b.GetFootprints() for z in f.Zones())]:
        if z.GetIsRuleArea() and z.IsOnLayer(cu) and (z.GetDoNotAllowPads() or z.GetDoNotAllowFootprints()):
            z.TransformSmoothedOutlineToPolygon(bad, keep, err, K.ERROR_OUTSIDE, None)
    bad.Simplify()
    return bad


def _regions(B, cons, side):
    """The courtyards of the parts on this side, and the boxes of the constraints where none may stand; one that only limits the height is no
    obstacle for a flat mark."""
    from . import legalise as LGL, legality as LY
    m = LY.Legal(B, cons or {}).M
    # the placement checks take a courtyard as its box, also the round one of a screw: a mark beside the circle was refused before the route
    yards = [p["court"] for r, p in B["parts"].items() if p.get("court") and side[0] in m.faces(r)]
    return yards + [r for r, sides, _allow, high, _name in LGL.keepout_rects(B, cons or {}) if side[0] in sides and high is None]


class _Room:
    def __init__(self, b, B, cons, side, c):
        import pcbnew as K
        self.K, self.half = K, c["mask_mm"] / 2
        self.bad = _taken(b, side, K.FromMM(self.half + 0.1))
        self.land = K.SHAPE_POLY_SET()
        b.GetBoardPolygonOutlines(self.land, True)
        self.land.Deflate(K.FromMM(c["edge_mm"]), K.CORNER_STRATEGY_ROUND_ALL_CORNERS, K.FromMM(0.01))
        bb = self.land.BBox()
        self.box = [K.ToMM(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())]
        self.regions = _regions(B, cons, side)

    def free(self, x, y):
        p = self.K.VECTOR2I(self.K.FromMM(x), self.K.FromMM(y))
        h = self.half + 0.05                              # with the line of its courtyard
        return self.land.Contains(p) and not self.bad.Contains(p) and not any(a - h < x < c + h and b - h < y < d + h for a, b, c, d in self.regions)

    def nearest(self, x, y, far, clear=()):
        """The free place nearest to (x, y) on a 0.5 mm raster, at least two openings from the points `clear`."""
        n = int(far / 0.5) + 1
        for ring in range(n + 1):
            best = None
            for i in range(-ring, ring + 1):
                for k in ((-ring, ring) if abs(i) != ring else range(-ring, ring + 1)):
                    q = (round(x + i * 0.5, 3), round(y + k * 0.5, 3))
                    d = math.dist(q, (x, y))
                    if d <= far and (best is None or (d, q) < best) and all(math.dist(q, o) >= 4 * self.half for o in clear) and self.free(*q):
                        best = (d, q)
            if best:                                    # a corner of this ring may be farther than a side of the next: close enough
                return best[1]
        return None


def _three(room, have=()):
    """The marks to add on a side: of the places nearest to the corners of the board the three that span the most."""
    x0, y0, x1, y1 = room.box
    if x1 <= x0 or y1 <= y0:
        return []
    spots = []
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1)):
        q = room.nearest(x, y, max(x1 - x0, y1 - y0) / 2, [*spots, *have])
        if q:
            spots.append(q)
    best = max(itertools.combinations(spots, max(NEED - len(have), 1)), key=lambda s: round(height([*s, *have]), 3), default=())
    return list(best)


def _add(b, ref, side, at, c):
    import pcbnew as K
    cu, mask, yard = (K.B_Cu, K.B_Mask, K.B_CrtYd) if side == "B.Cu" else (K.F_Cu, K.F_Mask, K.F_CrtYd)
    mm, pos = K.FromMM, K.VECTOR2I(K.FromMM(at[0]), K.FromMM(at[1]))
    f = K.FOOTPRINT(b)
    f.SetFPID(K.LIB_ID("Fiducial", f"Fiducial_{c['copper_mm']:g}mm_Mask{c['mask_mm']:g}mm"))
    f.SetReference(ref)
    f.SetValue("alignment mark")
    f.Reference().SetVisible(False)
    f.Value().SetVisible(False)
    b.Add(f)
    f.SetPosition(pos)
    f.SetLayer(cu)
    f.SetAttributes(K.FP_SMD | K.FP_BOARD_ONLY | K.FP_EXCLUDE_FROM_BOM | K.FP_EXCLUDE_FROM_POS_FILES)
    p = K.PAD(f)
    p.SetAttribute(K.PAD_ATTRIB_SMD)
    p.SetShape(K.PAD_SHAPE_CIRCLE)
    p.SetSize(K.VECTOR2I(mm(c["copper_mm"]), mm(c["copper_mm"])))
    s = K.LSET()
    s.AddLayer(cu)
    s.AddLayer(mask)
    p.SetLayerSet(s)
    p.SetLocalSolderMaskMargin(mm((c["mask_mm"] - c["copper_mm"]) / 2))
    p.SetLocalClearance(mm((c["mask_mm"] - c["copper_mm"]) / 2))
    f.Add(p)
    p.SetPosition(pos)
    ring = K.PCB_SHAPE(f)
    ring.SetShape(K.SHAPE_T_CIRCLE)
    ring.SetLayer(yard)
    ring.SetWidth(mm(0.05))
    ring.SetCenter(pos)
    ring.SetEnd(K.VECTOR2I(pos.x + mm(c["mask_mm"] / 2), pos.y))
    f.Add(ring)
    z = K.ZONE(f)                                         # tracks, vias and poured copper stay out of the opening, whatever reads the board
    z.SetIsRuleArea(True)
    for no in (z.SetDoNotAllowTracks, z.SetDoNotAllowVias, z.SetDoNotAllowZoneFills):
        no(True)
    z.SetDoNotAllowPads(False)
    z.SetDoNotAllowFootprints(False)
    s = K.LSET()
    s.AddLayer(cu)
    z.SetLayerSet(s)
    r = c["mask_mm"] / 2 / math.cos(math.pi / 24)
    z.AddPolygon(K.VECTOR_VECTOR2I([K.VECTOR2I(pos.x + mm(r * math.cos(math.pi * k / 12)), pos.y + mm(r * math.sin(math.pi * k / 12))) for k in range(24)]))
    f.Add(z)
    f.SetLocked(True)


def place(board, out, cons=None):
    """Writes `out` with the marks that were missing -> {"added": [(ref, side, x, y, for)], "missing": [(side, n, why)], "local_missing": [ref]}."""
    import pcbnew as K
    from . import lockat as LA, routediag as RD
    if os.path.abspath(board) == os.path.abspath(out):
        raise SystemExit("marks never overwrites its input: give another --out")
    c = _cfg(cons)
    B = RD.load(board)
    b = K.LoadBoard(board)
    P, added, homeless = B["parts"], [], []
    used = {r for r in P}
    names = (f"FID{i}" for i in itertools.count(1) if f"FID{i}" not in used)
    rooms = {}
    room = lambda side: rooms[side] if side in rooms else rooms.setdefault(side, _Room(b, B, cons, side, c))           # noqa: E731
    at = {s: [p["pos"] for r, p in P.items() if p["side"] == s and is_mark(r, p["fp"])] for s in ("F.Cu", "B.Cu")}
    plan = []
    for side, n, _why in missing(B):
        for q in _three(room(side), at[side]):
            plan.append((side, q, "board"))
            at[side].append(q)
    for ref in c["local"]:
        if ref not in P:
            raise SystemExit(f"marks: [marks] local names {ref}, which is not on this board")
        side, (x0, y0, x1, y1), g = P[ref]["side"], P[ref]["court"], c["mask_mm"] / 2 + 0.1
        x0, y0, x1, y1 = x0 - g, y0 - g, x1 + g, y1 + g
        ways = []
        for a, z in (((x0, y0), (x1, y1)), ((x1, y0), (x0, y1))):
            p = room(side).nearest(*a, LOCAL_FAR, at[side])
            q = p and room(side).nearest(*z, LOCAL_FAR, [*at[side], p])
            if q:
                ways.append((math.dist(p, a) + math.dist(q, z), p, q))
        if not ways:
            homeless.append(ref)
            continue
        for q in min(ways)[1:]:
            plan.append((side, q, ref))
            at[side].append(q)
    for side, q, what in plan:
        ref = next(names)
        _add(b, ref, side, q, c)
        added.append((ref, side, *q, what))
    K.SaveBoard(out, b)
    LA.carry(board, out)
    return {"added": added, "missing": missing(RD.load(out)), "local_missing": homeless}


def before_fanout(board, cons, out):
    """The step of the flow between placement and fanout -> (board to go on with, line or None)."""
    from . import routediag as RD
    if not _cfg(cons)["auto"]:
        return board, None
    B = RD.load(board)
    gone = missing(B)
    if not gone and not _cfg(cons)["local"]:
        return board, None
    r = place(board, out, cons)
    line = f"alignment marks: {len(r['added'])} set" + "".join(f"; {s} still has {w}" for s, _, w in r["missing"])
    return (out if r["added"] else board), line


def cmd_marks(a):
    from . import plancli as PC, routediag as RD
    cons, _spec = PC._ctx(a)
    if a.check:
        r = {"added": [], "missing": missing(RD.load(a.board)), "local_missing": []}
    else:
        if not a.out:
            raise SystemExit("marks: give --out, or --check to look only")
        r = place(a.board, a.out, cons)
        with open(os.path.splitext(a.out)[0] + ".marks.json", "w") as fh:
            json.dump(r, fh, indent=1)
    for ref, side, x, y, what in r["added"]:
        print(f"  {ref} {side} ({x:g}, {y:g})" + ("" if what == "board" else f" for {what}"))
    ill = [f"{s}: {w}" for s, _, w in r["missing"]] + [f"{x}: no room for two marks at its corners" for x in r["local_missing"]]
    if ill:
        print(f"marks: FAIL (exit 1) - {len(r['added'])} set; " + "; ".join(ill))
        raise SystemExit(1)
    print("marks: OK (exit 0) - " + (f"{len(r['added'])} set, " if not a.check else "") + "every side with chips has its marks")


def add_parser(sub):
    p = sub.add_parser("marks", help="fiducials")
    p.add_argument("board")
    p.add_argument("--constraints", default=None)
    p.add_argument("--spec", default=None)
    p.add_argument("--check", action="store_true", help="only say what is missing")
    p.add_argument("--out", default=None)
    p.set_defaults(fn=cmd_marks)
