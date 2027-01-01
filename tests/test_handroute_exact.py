"""What `suggest` says about the copper round a path is what KiCad's check says: every item in the way, round pad corners, areas filled
only where they matter; synthetic boards."""
import json
import math
import os
import shutil

import pytest

pcbnew = pytest.importorskip("pcbnew")
if not shutil.which("kicad-cli"):
    pytest.skip("kicad-cli missing", allow_module_level=True)

from fluxplace import handroute as H, hrgeom as G          # noqa: E402
from test_handroute import Brd, V, mm                      # noqa: E402
from test_handroute_ends import _pad                       # noqa: E402


def _wide(board, clearance):
    """A copy of the board under a new name with a wider clearance (pcbnew keeps the project file of a name it has seen)."""
    a, b = (os.path.splitext(board)[0] + e for e in ("", "_wide"))
    shutil.copy(a + ".kicad_pcb", b + ".kicad_pcb")
    d = json.load(open(a + ".kicad_pro"))
    d["net_settings"]["classes"][0]["clearance"] = clearance
    json.dump(d, open(b + ".kicad_pro", "w"))
    return b + ".kicad_pcb"


def _area(B, net, box, prio=0, layer=pcbnew.F_Cu):
    z = pcbnew.ZONE(B.b)
    z.SetLayer(layer)
    z.SetNet(B.net(net))
    z.SetAssignedPriority(prio)
    o = z.Outline()
    o.NewOutline()
    x0, y0, x1, y1 = box
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        o.Append(mm(x), mm(y))
    B.b.Add(z)
    return z


def test_the_relaxed_way_fits_once_everything_it_names_is_out(tmp_path):
    B = Brd()
    B.b.SetCopperLayerCount(4)
    B.edge(-2, -8, 24, 8)
    _pad(B, "A1", "A", 2, 0, 0.5, 0.5, pcbnew.F_Cu)
    _pad(B, "A2", "A", 18, 0, 0.5, 0.5, pcbnew.B_Cu)
    for i in range(37):                                     # the way changes layer, and only the inner layer is full
        B.track(f"X{i}", [(-1.5 + 0.7 * i, -7.5), (-1.5 + 0.7 * i, 7.5)], w=0.15, layer=pcbnew.In1_Cu)
    p = _wide(B.save(tmp_path), 0.8)
    R = H.suggest(p, "A", src_pt=(2, 0), dst_pt=(18, 0), width=0.3, via=(0.5, 0.3), pitch=0.1, margin=3.0, relax=True)
    assert R["found"] and R["needs_shove"], R
    M = H._model(p)
    assert M.net_rule("A")["clearance"] == pytest.approx(0.8)
    ids = {o.id for o in M.obs if any(o.id.startswith(b["id"]) for b in R["blockers"])}
    pr = H.probe_prims(M, "A", G.parse_path(R["path"], M.cu), 0.3, (0.5, 0.3), True, ids)
    assert pr["ok"], pr["violations"][:3]
    assert all(b["cells"] > 0 and b["net"] != "A" for b in R["blockers"])
    assert len(R["blockers"]) < 12                          # and not the whole comb


def test_locked_copper_is_not_named_as_something_to_take_out(tmp_path):
    B = Brd()
    B.edge(-2, -8, 24, 8)
    _pad(B, "A1", "A", 2, 0, 0.5, 0.5, pcbnew.F_Cu)
    _pad(B, "A2", "A", 18, 0, 0.5, 0.5, pcbnew.F_Cu)
    B.track("X", [(10, -7), (10, 7)])
    B.track("X", [(10, -7), (10, 7)], layer=pcbnew.B_Cu, locked=True)
    R = H.suggest(B.save(tmp_path), "A", src_pt=(2, 0), dst_pt=(18, 0), pitch=0.1, relax=True)
    assert R["found"] and [b["layer"] for b in R["blockers"]] == ["F.Cu"]


@pytest.mark.parametrize("turn", (0, 30))
def test_a_round_pad_corner_is_measured_where_it_is(tmp_path, turn):
    B = Brd()
    B.edge(-5, -5, 5, 5)
    w, h, ratio = 1.125, 1.75, 0.25
    q = B.pad("P1", "N", 0, 0, w, h).Pads()[0]
    q.SetShape(pcbnew.PAD_SHAPE_ROUNDRECT)
    q.SetRoundRectRadiusRatio(ratio)
    q.SetOrientationDegrees(turn)
    M = H._model(B.save(tmp_path))
    pad = next(o for o in M.obs if o.kind == "pad")
    r = ratio * min(w, h)
    t = math.radians(turn)
    for k in range(1, 18):                                  # a via of 0.45 mm at 0.13 mm from the corner, all round it
        a = math.radians(5 * k)
        x, y = w / 2 - r + (r + 0.355) * math.cos(a), h / 2 - r + (r + 0.355) * math.sin(a)
        at = (x * math.cos(t) + y * math.sin(t), y * math.cos(t) - x * math.sin(t))
        assert abs(G.ob_gap(at, at, 0.225, pad)[0] - 0.13) < 7e-4, 5 * k


def test_a_net_without_areas_needs_no_fill(tmp_path, monkeypatch):
    B = Brd()
    B.edge(0, 0, 40, 20)
    for ref, net, x, y in (("A1", "A", 3, 10), ("A2", "A", 17, 10), ("S1", "S", 3, 2), ("S2", "S", 17, 2), ("G1", "GND", 30, 10)):
        B.pad(ref, net, x, y)
    _area(B, "A", (1, 5, 8, 15), 1)
    _area(B, "GND", (0.5, 0.5, 39, 19), 0)
    p = B.save(tmp_path)
    fills = lambda M: {z["net"]: [(f["bb"], f["outline"]) for f in z["fills"]["F.Cu"]] for z in M.zones}
    full = fills(H._model(p))
    assert full["A"] and full["GND"]
    assert fills(H._model(p, net="A")) == full              # a net with areas: everything is filled, as before
    assert not any(fills(H._model(p, net="S")).values())
    asked, real = [], H._model
    monkeypatch.setattr(H, "_model", lambda *a, **k: asked.append(k.get("net")) or real(*a, **k))
    R = H.suggest(p, "S", src_pt=(3, 2), dst_pt=(17, 2), pitch=0.1)
    assert R["found"] and asked == ["S"]
    assert H.suggest(p, "S", src_pt=(3, 2), dst_pt=(17, 2), pitch=0.1, M=real(p))["path"] == R["path"]
