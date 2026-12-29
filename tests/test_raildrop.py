import math
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
pcbnew = pytest.importorskip("pcbnew")
from fluxplace import raildrop as RD, supplyplan as SP  # noqa: E402

pytestmark = pytest.mark.skipif(not SP.binary(src=os.path.join(os.path.dirname(RD.__file__), "native", "spdsolve.rs")), reason="no Rust compiler")
V = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))      # noqa: E731
SHEET = RD.RHO_20 / 0.035                                                 # ohm a square, 1 oz


def make(tracks, load=(30, 10), vias=(), layers=2):
    """Pad L1.1 at 10,10 and U2.1 at `load`, 1 x 1 mm, on net V+; tracks (x0, y0, x1, y1, w[, layer])."""
    b = pcbnew.CreateEmptyBoard()
    b.SetCopperLayerCount(layers)
    net = pcbnew.NETINFO_ITEM(b, "V+")
    b.Add(net)
    for ref, at in (("L1", (10, 10)), ("U2", load)):
        f = pcbnew.FOOTPRINT(b)
        f.SetReference(ref)
        p = pcbnew.PAD(f)
        p.SetAttribute(pcbnew.PAD_ATTRIB_SMD); p.SetShape(pcbnew.PAD_SHAPE_RECT); p.SetNumber("1")          # noqa: E702
        p.SetSize(V(1, 1)); p.SetLayerSet(p.SMDMask()); p.SetPosition(V(*at)); p.SetNet(net)                # noqa: E702
        f.Add(p)
        b.Add(f)
    for x0, y0, x1, y1, w, *la in tracks:
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(V(x0, y0)); t.SetEnd(V(x1, y1)); t.SetWidth(pcbnew.FromMM(w)); t.SetLayer(*la or [pcbnew.F_Cu]); t.SetNet(net)      # noqa: E702
        b.Add(t)
    for x, y in vias:
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(V(x, y)); v.SetWidth(pcbnew.FromMM(0.46)); v.SetDrill(pcbnew.FromMM(0.2)); v.SetNet(net)       # noqa: E702
        b.Add(v)
    return b


def run(b, amps=1.0):
    return RD.solve(b, "V+", {"L1"}, {"U2": amps}, {"F.Cu": 1.0, "B.Cu": 1.0})


def test_one_track_drops_what_its_length_and_width_say():
    r = run(make([(10, 10, 30, 10, 0.2)]))
    assert r["drop"]["U2"] == pytest.approx(1000 * SHEET * 19.2 / 0.2, rel=0.06)      # the ends lie in the pads
    assert max(t["amps"] for t in r["tracks"]) == pytest.approx(1.0, rel=0.01)


def test_two_tracks_side_by_side_share_the_current():
    one = run(make([(10, 10, 30, 10, 0.2)]))["drop"]["U2"]
    r = run(make([(10, 9.7, 30, 9.7, 0.2), (10, 10.3, 30, 10.3, 0.2)]))
    assert r["drop"]["U2"] == pytest.approx(one / 2, rel=0.08)
    assert [round(t["amps"], 2) for t in r["tracks"]] == [0.5, 0.5]


def test_a_via_carries_what_changes_the_layer_and_a_cut_load_is_named():
    r = run(make([(10, 10, 20, 10, 0.3), (20, 10, 30, 10, 0.3, pcbnew.B_Cu), (30, 10, 30, 14, 0.3, pcbnew.B_Cu), (30, 14, 30, 10, 0.3)], vias=[(20, 10), (30, 14)]))
    assert sorted(round(v["amps"], 2) for v in r["vias"]) == [1.0, 1.0] and not r["cut"]
    tracks, vias = RD.overloads(r, {}, 20.0)
    assert len(vias) == 2 and all(v["limit"] == pytest.approx(0.83, abs=0.02) for v in vias)
    assert run(make([(10, 10, 20, 10, 0.3)]))["cut"] == ["U2"]


def test_the_coil_is_the_source_not_the_pin_that_senses():
    assert RD._sources({"U100", "L100"}) == {"L100"} and RD._sources({"U10"}) == {"U10"} and RD._sources({"FB1", "U3"}) == {"FB1"}


CONS = {"power": {"V+": {"nominal_v": 3.3, "max_current_ma": 2000, "source": "L1", "pour": True}},
        "dcdrop": [{"net": "V+", "from": "L1", "to": ["U2"], "current_a": 2.0, "drop_mv_max": 50.0, "source": "test"}],
        "stackup": {"layers": [{"name": "F.Cu", "type": "copper", "thickness_mm": 0.035, "weight_oz": 1.0},
                               {"name": "core", "type": "dielectric", "thickness_mm": 1.5}, {"name": "B.Cu", "type": "copper", "thickness_mm": 0.035, "weight_oz": 1.0}]}}


def outline(b):
    for p, q in (((0, 0), (40, 0)), ((40, 0), (40, 20)), ((40, 20), (0, 20)), ((0, 20), (0, 0))):
        s = pcbnew.PCB_SHAPE(b)
        s.SetStart(V(*p)); s.SetEnd(V(*q)); s.SetLayer(pcbnew.Edge_Cuts)                                 # noqa: E702
        b.Add(s)
    return b


def test_the_cure_gives_a_thin_supply_an_area_and_a_single_via_company(tmp_path):
    board, out = str(tmp_path / "b.kicad_pcb"), str(tmp_path / "o.kicad_pcb")
    outline(make([(10, 10, 20, 10, 0.2), (20, 10, 28, 10, 0.2, pcbnew.B_Cu), (28, 10, 30, 10, 0.2)], vias=[(20, 10), (28, 10)])).Save(board)
    r = RD.cure(board, CONS, out, str(tmp_path), log=lambda m: None)
    was, now = r["before"]["V+"], r["after"]["V+"]
    assert was["tracks"] == 3 and was["vias"] == 2 and now["tracks"] == now["vias"] == 0 and now["drop"] < was["drop"] / 3
    b = pcbnew.LoadBoard(out)
    at = [t.GetPosition() for t in b.GetTracks() if t.GetClass() == "PCB_VIA"]
    assert len(at) > 4 and min(math.dist(p, q) for i, p in enumerate(at) for q in at[:i]) >= pcbnew.FromMM(0.2 + 0.25)
    row = {"level": "FAIL", "code": "POWER_WIDTH", "refs": ["V+"], "msg": ""}
    assert [f["code"] for f in RD.settle([row], out, CONS)] == ["POWER_SOLVED"]
    assert {f["code"] for f in RD.settle([row], board, CONS) if f["level"] == "FAIL"} == {"POWER_WIDTH", "POWER_VIAS"}


def test_a_via_with_no_room_beside_it_is_drilled_wider(tmp_path):
    b = make([(10, 10, 20, 10, 0.2), (20, 10, 30, 10, 0.2, pcbnew.B_Cu)], vias=[(20, 10)])
    v = {"at": (20.0, 10.0), "amps": 1.2}
    assert RD._thicker(b, "V+", v, pcbnew.FromMM(0.115))
    via = next(t for t in b.GetTracks() if t.GetClass() == "PCB_VIA")
    assert 0.2 < pcbnew.ToMM(via.GetDrillValue()) <= 0.4 and pcbnew.ToMM(via.GetWidth(pcbnew.F_Cu) - via.GetDrillValue()) == pytest.approx(0.26)


ROW = {"level": "FAIL", "code": "POWER_WIDTH", "refs": ["V+"], "msg": "V+ is 0.2 mm wide"}


def test_a_load_without_a_declared_current_keeps_the_failure(tmp_path):
    """The solved currents leave out what nobody declared: such a net was judged "within its current" and its FAIL became an INFO."""
    b = outline(make([(10, 10, 30, 10, 2.0)]))
    f = pcbnew.FOOTPRINT(b)
    f.SetReference("U3")
    p = pcbnew.PAD(f)
    p.SetAttribute(pcbnew.PAD_ATTRIB_SMD); p.SetShape(pcbnew.PAD_SHAPE_RECT); p.SetNumber("1")              # noqa: E702
    p.SetSize(V(1, 1)); p.SetLayerSet(p.SMDMask()); p.SetPosition(V(20, 10)); p.SetNet(b.FindNet("V+"))     # noqa: E702
    f.Add(p)
    b.Add(f)
    with_u3, without = str(tmp_path / "three.kicad_pcb"), str(tmp_path / "two.kicad_pcb")
    b.Save(with_u3)
    outline(make([(10, 10, 30, 10, 2.0)])).Save(without)
    cons = dict(CONS, dcdrop=[dict(CONS["dcdrop"][0], current_a=1.0)])
    assert [f["code"] for f in RD.settle([ROW], without, cons)] == ["POWER_SOLVED"]
    got = RD.settle([ROW], with_u3, cons)
    assert RD.solved(with_u3, cons)["V+"]["unknown"] == ["U3"]
    assert [(f["level"], f["code"]) for f in got] == [("FAIL", "POWER_WIDTH")] and "current of U3 is not declared" in got[0]["msg"], got


@pytest.mark.parametrize("fault", [ImportError("No module named 'PIL'"), subprocess.CalledProcessError(101, ["solver"])])
def test_a_supply_that_cannot_be_solved_keeps_its_rows_and_the_route_its_board(tmp_path, monkeypatch, fault):
    """Pillow and scipy are optional and a solver may fail: the review and the route ended with a traceback, the routed board without
    its check and its record."""
    from fluxplace import autoroute as AR, channel as CH

    def fails(*a, **k):
        raise fault
    board = str(tmp_path / "b.kicad_pcb")
    outline(make([(10, 10, 30, 10, 0.2)])).Save(board)
    monkeypatch.setattr(RD, "rails", fails)
    RD._SOLVED.clear()
    got = RD.settle([ROW], board, CONS)
    assert [(f["level"], f["code"]) for f in got] == [("FAIL", "POWER_WIDTH")] and f"not solved: {type(fault).__name__}" in got[0]["msg"]
    assert CH._solved_drop(pcbnew.LoadBoard(board), CONS, CONS["dcdrop"][0], ["U2"]) is None
    RD._SOLVED.clear()
    before = open(board, "rb").read()

    def half(b, cons, out, work, log=None):
        with open(out, "w") as f:
            f.write("half a board")
        raise fault
    monkeypatch.setattr(RD, "cure", half)
    assert type(fault).__name__ in AR._carry(board, CONS, str(tmp_path), None)["not_solved"] and open(board, "rb").read() == before
