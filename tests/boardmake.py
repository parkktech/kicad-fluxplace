"""Loadable synthetic boards from a spec: real KiCad library footprints, nets from the pin maps.  Used by the end-to-end tests."""
import json
import os

from fluxplace import blockdef as BD

PRO = {"board": {"design_settings": {"rules": {"min_track_width": 0.1, "min_clearance": 0.1, "min_via_diameter": 0.4,
                                               "min_through_hole_diameter": 0.2, "min_hole_to_hole": 0.25}}},
       "net_settings": {"classes": [{"name": "Default", "track_width": 0.15, "clearance": 0.15, "via_diameter": 0.5, "via_drill": 0.25}]}}
FPDIR = "/usr/share/kicad/footprints"


def make(path, spec, pos, size, layers=4, plane="GND"):
    """Write `spec` (expanded) as a board: pos = {ref: (x, y, angle[, side])}; `plane` is poured on In1 (and In2 of a 4-layer board). -> path"""
    import pcbnew
    mm, V = pcbnew.FromMM, lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))
    b = pcbnew.BOARD()
    b.SetCopperLayerCount(layers)
    nets = {}
    for n in sorted(BD.graph(spec)[0]):
        nets[n] = pcbnew.NETINFO_ITEM(b, n)
        b.Add(nets[n])
    of = {(r, p): n for n, v in BD.graph(spec)[0].items() for r, p in v}
    for c in spec["components"]:
        f = pcbnew.FootprintLoad(os.path.join(FPDIR, c["lib"] + ".pretty"), c["fp"])
        f.SetFPID(pcbnew.LIB_ID(c["lib"], c["fp"]))
        f.SetReference(c["ref"])
        f.SetValue(c.get("value", ""))
        f.Reference().SetLayer(pcbnew.F_Fab)                       # no silkscreen text to judge: this is a routing fixture
        b.Add(f)
        x, y, ang = pos[c["ref"]][:3]
        f.SetPosition(V(x, y))
        f.SetOrientationDegrees(ang)
        for p in f.Pads():
            n = of.get((c["ref"], p.GetNumber()))
            if n:
                p.SetNet(nets[n])
    pts = [(0, 0), (size[0], 0), size, (0, size[1])]
    for a, z in zip(pts, pts[1:] + pts[:1]):
        s = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_SEGMENT)
        s.SetStart(V(*a))
        s.SetEnd(V(*z))
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetWidth(mm(0.1))
        b.Add(s)
    for ly in ((pcbnew.In1_Cu, pcbnew.In2_Cu)[:max(0, layers - 2)] if plane in nets else ()):
        z = pcbnew.ZONE(b)
        z.SetLayer(ly)
        z.SetNet(nets[plane])
        ol = z.Outline()
        ol.NewOutline()
        for x, y in ((0.5, 0.5), (size[0] - .5, 0.5), (size[0] - .5, size[1] - .5), (0.5, size[1] - .5)):
            ol.Append(mm(x), mm(y))
        b.Add(z)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    pcbnew.SaveBoard(path, b)
    with open(os.path.splitext(path)[0] + ".kicad_pro", "w") as fh:
        json.dump(PRO, fh)
    return path


def track(path, *runs):
    """Add copper: (net, layer, width_mm, [(x, y), ...]).  Saved in place, planes refilled."""
    import pcbnew
    b = pcbnew.LoadBoard(path)
    V = lambda q: pcbnew.VECTOR2I(pcbnew.FromMM(q[0]), pcbnew.FromMM(q[1]))
    for net, layer, w, pts in runs:
        for a, z in zip(pts, pts[1:]):
            t = pcbnew.PCB_TRACK(b)
            t.SetStart(V(a))
            t.SetEnd(V(z))
            t.SetLayer(b.GetLayerID(layer))
            t.SetWidth(pcbnew.FromMM(w))
            t.SetNet(b.FindNet(net))
            b.Add(t)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    pcbnew.SaveBoard(path, b)
    return path


def pads(path, ref):
    """{pad number: (x, y)} as placed."""
    import pcbnew
    f = pcbnew.LoadBoard(path).FindFootprintByReference(ref)
    return {p.GetNumber(): (pcbnew.ToMM(p.GetPosition().x), pcbnew.ToMM(p.GetPosition().y)) for p in f.Pads()}
