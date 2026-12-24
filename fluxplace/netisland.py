"""Copper islands of a local net (a chassis or analog ground) on the outer layers, laid on the ROUTED board.

`[power."NET"] island_mm = 0.8`: every pad, via and track of the net on F.Cu and B.Cu gets copper that far round it; what touches
becomes one island. It sits above the board-wide pours, so the pour gives way to it. After routing, because an island before routing
depends on nothing the router can see, and its pads must be joined by the net's own tracks anyway: the island makes them wide.
Guard: KiCad's DRC may not find one open, short or error more than before; a net that fails is laid island by island, and only the
islands that pass stay."""
import shutil

from . import lazy
pcbnew = lazy.module("pcbnew", globals())

from .freshproc import in_fresh_process

NAME = "net-island"
CLEARANCE, MIN_WIDTH, GAP, SPOKE = 0.2, 0.2, 0.25, 0.3         # mm


def wanted(cons):
    """{net: margin mm} of the nets that declare an island."""
    return {n: float(p["island_mm"]) for n, p in ((cons or {}).get("power") or {}).items() if isinstance(p, dict) and p.get("island_mm")}


def _shapes(b, net, lid, margin):
    """the islands of `net` on one layer: the union of its copper there, grown by `margin`."""
    ps = pcbnew.SHAPE_POLY_SET()
    nc = b.FindNet(net).GetNetCode()
    err = pcbnew.FromMM(0.01)
    for it in list(b.GetPads()) + list(b.GetTracks()):
        if it.GetNetCode() == nc and it.IsOnLayer(lid):
            it.TransformShapeToPolygon(ps, lid, pcbnew.FromMM(margin), err, pcbnew.ERROR_OUTSIDE)
    ps.Simplify()
    return ps


def lay(src, out, nets, skip=()):
    """write `out` = `src` + the islands of `nets` {net: margin}, all but the (net, layer, number) in `skip` -> the rows laid."""
    b = pcbnew.LoadBoard(src)
    top = max([z.GetAssignedPriority() for z in b.Zones()] or [0])
    skip, rows = {tuple(s) for s in skip}, []
    for k, (net, margin) in enumerate(sorted(nets.items()), 1):
        if b.FindNet(net) is None:
            continue
        for layer in ("F.Cu", "B.Cu"):
            lid = b.GetLayerID(layer)
            ps = _shapes(b, net, lid, margin)
            for i in range(ps.OutlineCount()):
                if (net, layer, i) in skip:
                    continue
                z = pcbnew.ZONE(b)
                z.SetLayer(lid)
                z.SetNet(b.FindNet(net))
                z.SetAssignedPriority(top + k)                 # one level per net: two nets' islands that meet give way in a fixed order
                z.SetZoneName(f"{NAME} {net} {layer} {i}")
                z.SetLocalClearance(pcbnew.FromMM(CLEARANCE))
                z.SetMinThickness(pcbnew.FromMM(MIN_WIDTH))
                z.SetThermalReliefGap(pcbnew.FromMM(GAP))
                z.SetThermalReliefSpokeWidth(pcbnew.FromMM(SPOKE))
                z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
                o, c = z.Outline(), ps.Outline(i)
                o.NewOutline()
                for p in range(c.PointCount()):
                    o.Append(c.CPoint(p).x, c.CPoint(p).y)
                b.Add(z)
                rows.append([net, layer, i])
    from . import planes as PL
    PL.refill(b)
    b.Save(out)
    return rows


def _worse(a, b):
    return any(b[k] > a[k] for k in ("unconnected", "errors", "shorts"))


def run(src, out, cons, measure=None):
    """-> {"laid": rows, "refused": rows}; `out` is written only when something stands."""
    if measure is None:
        from .progress import measure
    nets = wanted(cons)
    if not nets:
        return {"laid": [], "refused": []}
    put = lambda skip: in_fresh_process("fluxplace.netisland", "lay", src, out, nets, skip=skip)         # noqa: E731
    base, rows = measure(src), [tuple(r) for r in put([])]
    if not rows:
        return {"laid": [], "refused": []}
    if not _worse(base, measure(out)):
        return {"laid": rows, "refused": []}
    good = []
    for r in rows:                                             # one at a time on top of those that stand
        put([q for q in rows if q != r and q not in good])
        if not _worse(base, measure(out)):
            good.append(r)
    if good:
        put([q for q in rows if q not in good])
    else:
        shutil.copyfile(src, out)
    return {"laid": good, "refused": [r for r in rows if r not in good]}
