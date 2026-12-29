"""Supply vias that small parts can share, taken off the board before it is routed.

On a board crowded on both sides the places for vias run out before the room for tracks does, and a fan-out gives every supply pad a
locked via of its own.  A resistor or capacitor between a signal and a supply does not need that: joined by a short track on its own side
to the pad of a neighbour on the same supply, it uses the neighbour's via.  `[flow.autoroute] share_supply_vias = 2.0` allows such
tracks up to that length in mm (0 or absent: off).

Keeps a via of its own: every pad of a part with more than two pads, of a part between two supplies (its capacitor), of anything but a
resistor or capacitor, of a part whose signal goes to a connector (it takes the surge there) or carries more than `AMPS` or has a wide track, and every pad
whose via serves another pad.  One via takes at most `GUESTS` more pads.  The work is done on a copy; the board of the user stays.

`[flow.autoroute] free_supply_vias = true` goes on from there: what is left of the single vias beside their pads is no longer locked copper
but the router's own work, see `release`."""
import collections
import math
import re

from .autoroute import is_ground

GUESTS, AMPS = 2, 0.1
SMALL, PLUG = re.compile(r"^[RC]\d"), re.compile(r"^(J|P|CN|X|TB)\d")


def _cross(a, b, c, d):
    side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])              # noqa: E731
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def _off(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy))) if dx or dy else 0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def gap(a, b, c, d):
    """Distance of the segments a-b and c-d."""
    return 0 if _cross(a, b, c, d) else min(_off(a, c, d), _off(b, c, d), _off(c, a, b), _off(d, a, b))


def paths(a, b):
    """The ways from a to b that are looked at: straight, and with one bend at 45 degrees."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    m = min(abs(dx), abs(dy))
    sx, sy = math.copysign(m, dx), math.copysign(m, dy)
    yield [a, b]
    if m > 0.05 and abs(abs(dx) - abs(dy)) > 0.05:
        yield [a, (a[0] + sx, a[1] + sy), b]
        yield [a, (b[0] - sx, b[1] - sy), b]


class Ground:
    """All copper of the two outer sides as segments with half their width, in squares of one mm."""
    def __init__(self):
        self.at, self.items = collections.defaultdict(set), []

    def add(self, side, net, a, b, half, gap_):
        i, far = len(self.items), half + 1
        self.items.append((net, a, b, half, gap_))
        for x in range(math.floor(min(a[0], b[0]) - far), math.floor(max(a[0], b[0]) + far) + 1):
            for y in range(math.floor(min(a[1], b[1]) - far), math.floor(max(a[1], b[1]) + far) + 1):
                self.at[(side, x, y)].add(i)
        return i

    def drop(self, i):
        self.items[i] = None

    def free(self, side, net, a, b, half, own, slack=1e-4, but=None):
        """Is there room?  `but`: copper under this name is not looked at."""
        near = set()
        for x in range(math.floor(min(a[0], b[0])), math.floor(max(a[0], b[0])) + 1):
            for y in range(math.floor(min(a[1], b[1])), math.floor(max(a[1], b[1])) + 1):
                near |= self.at.get((side, x, y), set())
        return all(o[0] in (net, but) or gap(a, b, o[1], o[2]) >= o[3] + half + max(own, o[4]) - slack for o in (self.items[i] for i in near) if o)


def served(pads, tracks, supply):
    """What the locked supply vias stand for -> {piece: [(footprint, pad)]}, {piece: [via]}, {piece: [track]}.  `supply`: is a net one."""
    import pcbnew
    # all locked copper of a supply that touches is one piece
    piece = collections.defaultdict(lambda: ([], [], []))
    for t in tracks:
        if not supply(t.GetNetname()):
            continue
        if t.Type() == pcbnew.PCB_VIA_T:
            if t.IsLocked():
                piece[(t.GetNetname(), t.GetPosition().x, t.GetPosition().y)][0].append(t)
    up = {}

    def top(k):
        while up.get(k, k) != k:
            k = up[k]
        return k
    stubs = [t for t in tracks if t.Type() != pcbnew.PCB_VIA_T and supply(t.GetNetname())]
    spots = {k: v[0][0] for k, v in piece.items()}
    ends = collections.defaultdict(list)
    for t in stubs:
        a, c = ((t.GetNetname(), e.x, e.y) for e in (t.GetStart(), t.GetEnd()))
        up[top(a)] = top(c)
    of = collections.defaultdict(list)
    for f, p in pads:
        if supply(p.GetNetname()):
            of[p.GetNetname()].append((f, p))
    grid = collections.defaultdict(list)
    for k in set(spots) | {(t.GetNetname(), e.x, e.y) for t in stubs for e in (t.GetStart(), t.GetEnd())}:
        grid[(k[0], k[1] // 1000000, k[2] // 1000000)].append(k)
    layer_of = collections.defaultdict(set)
    for t in stubs:
        for e in (t.GetStart(), t.GetEnd()):
            layer_of[(t.GetNetname(), e.x, e.y)].add(t.GetLayer())
    serves = collections.defaultdict(list)
    for n, ps in of.items():
        for f, p in ps:
            box = p.GetBoundingBox()
            for x in range(box.GetLeft() // 1000000, box.GetRight() // 1000000 + 1):
                for y in range(box.GetTop() // 1000000, box.GetBottom() // 1000000 + 1):
                    for k in grid.get((n, x, y), ()):
                        if (k in spots or any(p.IsOnLayer(la) for la in layer_of[k])) and p.HitTest(pcbnew.VECTOR2I(k[1], k[2])):
                            up[top(k)] = top(("pad", id(p), 0))
    for n, ps in of.items():
        for f, p in ps:
            serves[top(("pad", id(p), 0))].append((f, p))
    vias, lines = collections.defaultdict(list), collections.defaultdict(list)
    for k, t in spots.items():
        vias[top(k)].append(t)
    for t in stubs:
        lines[top((t.GetNetname(), t.GetStart().x, t.GetStart().y))].append(t)
    return serves, vias, lines


def loose(b, cons):
    """[(via, [stub])] of the loaded board `b`: the locked supply vias that stand beside the one pad they serve.  Not among them: a via in
    its pad, a piece with several vias or pads (heat, or a current that needs them), a via larger or a stub wider than the class of the
    net asks for, and all copper of a net without an area or with a lock of its own."""
    import pcbnew
    from . import lockpolicy as LP, power as PW
    cons, ds = cons or {}, b.GetDesignSettings()
    nets = {str(n) for n in b.GetNetsByName().keys() if str(n)}
    hard = {n for n, lv in LP.levels(nets, cons, nets).items() if lv == LP.HARD}
    cu = b.GetCopperLayerCount()
    pour = {n for n in cons.get("power") or {} if (PW.rail(cons, n, layers=cu) or {}).get("pour")}
    supply = lambda n: bool(n) and n not in hard and (is_ground(n) or n in pour)                      # noqa: E731
    serves, vias, lines = served([(f, p) for f in b.GetFootprints() for p in f.Pads()], list(b.GetTracks()), supply)
    out = []
    for k, v in vias.items():
        ps, ts = serves.get(k, ()), lines.get(k, [])
        if len(v) != 1 or len(ps) != 1 or not all(t.IsLocked() for t in ts):
            continue
        p, c = ps[0][1], v[0].GetNet().GetNetClassSlow()
        if p.GetDrillSize().x or p.HitTest(v[0].GetPosition()) or v[0].GetWidth(pcbnew.F_Cu) > max(c.GetViaDiameter(), ds.m_ViasMinSize):
            continue
        if any(t.GetWidth() > max(c.GetTrackWidth(), ds.m_TrackMinWidth) for t in ts):
            continue
        out.append((v[0], ts))
    return out


def release(board, out, cons, log=None):
    """Write `board` to `out` without the vias of `loose` and their stubs: the router lays these pins itself, and can move their vias
    when another net needs the place.  -> {"free": n}"""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    found = loose(b, cons)
    for v, ts in found:
        for t in [v] + ts:
            b.Delete(t)
    pcbnew.SaveBoard(out, b)
    free = len(found)
    if log:
        log(f"autoroute: {free} locked supply vias beside their pad are free, the router lays these pins itself")
    return {"free": free}


def copper(b, sides, at=None):
    """The `Ground` of the loaded board `b` on the copper layers `sides`. -> (ground, {net: clearance}, the least one, half the widest via).
    `at`: gets the items of every track and via in it, by its uuid."""
    import pcbnew
    mm, ds, ground = pcbnew.ToMM, b.GetDesignSettings(), Ground()
    xy = lambda v: (mm(v.x), mm(v.y))                                                                # noqa: E731
    space = {str(n): mm(max(v.GetNetClassSlow().GetClearance(), ds.m_MinClearance)) for n, v in b.GetNetsByName().items()}
    least, at = mm(ds.m_MinClearance), collections.defaultdict(list) if at is None else at
    masks = {pcbnew.F_Cu: pcbnew.F_Mask, pcbnew.B_Cu: pcbnew.B_Mask}

    def shape(side, net, poly, own):
        for k in range(poly.OutlineCount()):
            o = poly.Outline(k)
            pts = [xy(o.CPoint(i)) for i in range(o.PointCount())]
            for p, q in zip(pts, pts[1:] + pts[:1]):
                ground.add(side, net, p, q, 0, own)

    def poly(item, layer):
        ps = pcbnew.SHAPE_POLY_SET()
        item.TransformShapeToPolygon(ps, layer, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
        return ps
    for p in (p for f in b.GetFootprints() for p in f.Pads()):
        for la in sides:
            if p.IsOnLayer(la):
                own = max(space.get(p.GetNetname(), least), mm(p.GetOwnClearance(la)))
                shape(la, p.GetNetname() or "\0", poly(p, la), own)
                # the opening of the mask can be wider than the pad: no copper of another net in it
                window = mm(p.GetSolderMaskExpansion(la)) + 0.01
                if window > own and la in masks:
                    shape(la, p.GetNetname() or "\0", poly(p, la), window)
        if max(p.GetDrillSize().x, p.GetDrillSize().y) and p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
            for la in sides:
                ground.add(la, "\0", xy(p.GetPosition()), xy(p.GetPosition()), mm(max(p.GetDrillSize().x, p.GetDrillSize().y)) / 2, mm(ds.m_HoleClearance))
    for d in list(b.GetDrawings()) + [d for f in b.GetFootprints() for d in f.GraphicalItems()]:
        for la in sides:
            for i in (la, masks.get(la, la)):
                if d.IsOnLayer(i):
                    shape(la, "\0", poly(d, i), least)
        if d.IsOnLayer(pcbnew.Edge_Cuts):
            for la in sides:
                shape(la, "\0", poly(d, pcbnew.Edge_Cuts), mm(ds.m_CopperEdgeClearance))
    for z in list(b.Zones()) + [z for f in b.GetFootprints() for z in f.Zones()]:
        for la in sides:
            if z.IsOnLayer(la) and (z.GetIsRuleArea() and z.GetDoNotAllowTracks() or not z.GetIsRuleArea() and z.GetParentFootprint()):
                shape(la, "\0", pcbnew.SHAPE_POLY_SET(z.Outline()), 0)
    ring = 0
    for t in b.GetTracks():
        via = t.Type() == pcbnew.PCB_VIA_T
        for la in sides:
            if via or t.GetLayer() == la:
                half = mm(t.GetWidth(la) if via else t.GetWidth()) / 2
                ring = max(ring, half if via else 0)
                at[t.m_Uuid.AsString()].append(ground.add(la, t.GetNetname(), xy(t.GetStart()), xy(t.GetEnd()), half, space.get(t.GetNetname(), least)))
    return ground, space, least, ring


def share(board, out, cons, reach, traces=(), log=None):
    """Write `board` to `out` without the supply vias that a neighbour's via can stand in for. -> {"shared": n, "gone": {(net, x, y)}}.
    `traces`: ways of an earlier result; the new tracks keep off them, so nothing that is laid is lost."""
    import pcbnew
    mm, b = pcbnew.ToMM, pcbnew.LoadBoard(board)
    xy = lambda v: (mm(v.x), mm(v.y))                                                                # noqa: E731
    ds, sides = b.GetDesignSettings(), (pcbnew.F_Cu, pcbnew.B_Cu)
    power = set((cons or {}).get("power") or {})
    supply = lambda n: bool(n) and (is_ground(n) or n in power or n.rsplit("/", 1)[-1] in power)      # noqa: E731
    usual = ds.m_NetSettings.GetDefaultNetclass().GetTrackWidth()
    wide = lambda n: b.FindNet(n).GetNetClassSlow().GetTrackWidth() > usual                           # noqa: E731
    amps = lambda n: float((((cons or {}).get("nets") or {}).get(n) or {}).get("current_a") or 0)     # noqa: E731
    pads = [(f, p) for f in b.GetFootprints() for p in f.Pads()]
    plugged = {p.GetNetname() for f, p in pads if PLUG.match(f.GetReference())}
    tracks = list(b.GetTracks())
    ground, space, least, ring = copper(b, sides)
    outer = {str(b.GetStandardLayerName(la)): la for la in sides}
    for n, w, pts in traces or ():
        for (la, x, y), (_, u, v) in zip(pts, pts[1:] or pts):
            for side in sides if w == 0 else [outer[la]] if la in outer else []:
                ground.add(side, n, (x, y), (u, v), w / 2 or ring, space.get(n, least))
    serves, vias, lines = served(pads, tracks, supply)

    def side_of(p):
        on = [la for la in sides if p.IsOnLayer(la)]
        return on[0] if len(on) == 1 and not p.GetDrillSize().x else None

    def modest(f, p):
        others = [q for q in f.Pads() if q.GetNumber() != p.GetNumber()]
        return (SMALL.match(f.GetReference()) and f.GetPadCount() == 2 and len(others) == 1 and side_of(p) is not None
                and (n := others[0].GetNetname()) and not supply(n) and n not in plugged and not wide(n) and amps(n) <= AMPS)
    near = collections.defaultdict(list)
    for k, ps in serves.items():
        if k in vias:
            for f, p in ps:
                x, y = xy(p.GetPosition())
                near[(p.GetNetname(), side_of(p), math.floor(x / reach), math.floor(y / reach))].append((k, p))
    guests, gone, laid = collections.Counter(), set(), 0
    takes = []
    for k, ps in serves.items():
        if len(ps) == 1 and len(vias.get(k, ())) == 1 and modest(*ps[0]) and all(t.IsLocked() for t in lines.get(k, ())):
            p, n = ps[0][1], ps[0][1].GetNetname()
            x, y = xy(p.GetPosition())
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    for m, q in near.get((n, side_of(p), math.floor(x / reach) + i, math.floor(y / reach) + j), ()):
                        d = math.dist((x, y), xy(q.GetPosition()))
                        if m != k and d <= reach:
                            takes.append((round(d, 4), ps[0][0].GetReference(), q.GetPosition().x, q.GetPosition().y, k, m, p, q))
    kept = set()
    for d, _, _, _, k, m, p, q in sorted(takes, key=lambda r: r[:4]):
        if k in gone or k in kept or m in gone or guests[m] >= GUESTS:
            continue
        side, n = side_of(p), p.GetNetname()
        width = max([t.GetWidth() for t in lines.get(k, ())] or [p.GetNet().GetNetClassSlow().GetTrackWidth()])
        way = next((w for w in paths(xy(p.GetPosition()), xy(q.GetPosition()))
                    if sum(math.dist(u, v) for u, v in zip(w, w[1:])) <= reach
                    and all(ground.free(side, n, u, v, mm(width) / 2, space.get(n, least)) for u, v in zip(w, w[1:]))), None)
        if not way:
            continue
        for u, v in zip(way, way[1:]):
            t = pcbnew.PCB_TRACK(b)
            t.SetStart(pcbnew.VECTOR2I(*(pcbnew.FromMM(c) for c in u))); t.SetEnd(pcbnew.VECTOR2I(*(pcbnew.FromMM(c) for c in v)))      # noqa: E702
            t.SetWidth(width); t.SetLayer(side); t.SetNet(p.GetNet()); t.SetLocked(True)              # noqa: E702
            b.Add(t)
            ground.add(side, n, u, v, mm(width) / 2, space.get(n, least))
            laid += 1
        # a pad with a guest keeps its own via
        gone.add(k); kept.add(m); guests[m] += 1                                                      # noqa: E702
    spot = set()
    for k in gone:
        t = vias[k][0]
        spot.add((t.GetNetname(), *xy(t.GetPosition())))
        for t in vias[k] + lines.get(k, []):
            b.Delete(t)
    pcbnew.SaveBoard(out, b)
    if log:
        log(f"autoroute: {len(gone)} of {sum(map(len, vias.values()))} locked supply vias taken off: their parts use a neighbour's over a track of {reach:g} mm at most")
    return {"shared": len(gone), "gone": spot}
