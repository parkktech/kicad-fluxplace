"""sharevias: small parts between a signal and a supply use a neighbour's supply via, the others keep their own."""
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import sharevias as SV
from test_autoroute import make, needs_cli, needs_rust, rules, run, violations

pcbnew = pytest.importorskip("pcbnew")
X = ".kicad" + "_pcb"




def spots(board, net="GND"):
    return sorted((round(t.GetPosition().x / 1e6, 2), round(t.GetPosition().y / 1e6, 2)) for t in pcbnew.LoadBoard(board).GetTracks()
                  if t.Type() == pcbnew.PCB_VIA_T and t.GetNetname() == net)


def with_vias(board, net="GND"):
    """A locked via in every pad of `net`, as a fan-out with vias in pads leaves them."""
    b = pcbnew.LoadBoard(board)
    for p in b.GetPads():
        if p.GetNetname() == net:
            v = pcbnew.PCB_VIA(b)
            v.SetPosition(p.GetPosition()); v.SetWidth(pcbnew.FromMM(0.45)); v.SetDrill(pcbnew.FromMM(0.2)); v.SetNet(p.GetNet()); v.SetLocked(True)      # noqa: E702
            b.Add(v)
    pcbnew.SaveBoard(board, b)
    return board


def small(tmp_path, parts, size=(16, 12)):
    return with_vias(rules(make(tmp_path, parts, size)))


def test_two_small_parts_side_by_side_share_one_via_and_a_supply_capacitor_keeps_its_own(tmp_path):
    parts = PG.two("R1", 4, 3, "A", "GND") + PG.two("R2", 4, 4.4, "B", "GND")                      # side by side: one via is enough
    parts += PG.two("C3", 11, 3, "VCC", "GND") + PG.two("C4", 11, 4.4, "VCC", "GND")               # between two supplies: both keep theirs
    parts += PG.two("R5", 4, 9, "J_IN", "GND") + PG.two("R6", 4, 10.4, "J_IN", "GND") + PG.two("J1", 11, 9, "J_IN", "C")      # at a connector
    b, out = small(tmp_path, parts), str(tmp_path / ("few" + X))
    r = SV.share(b, out, {"power": {"VCC": {}}}, 2.0)
    assert len(spots(b)) == 6 and r["shared"] == 1 and len(spots(out)) == 5
    assert {y for _, y in spots(out)} >= {3, 9, 10.4} and sum(y == 4.4 for _, y in spots(out)) in (1, 2)
    new = [t for t in pcbnew.LoadBoard(out).GetTracks() if t.Type() != pcbnew.PCB_VIA_T]
    assert new and all(t.IsLocked() and t.GetNetname() == "GND" and t.GetLayerName() == "F.Cu" for t in new)
    assert SV.share(b, out, {"power": {"VCC": {}}}, 1.0)["shared"] == 0                            # nobody that near


def test_the_track_keeps_off_other_copper_and_off_the_ways_of_an_earlier_result(tmp_path):
    parts = PG.two("R1", 4, 3, "A", "GND") + PG.two("R2", 4, 4.4, "B", "GND")
    b, out = small(tmp_path, parts), str(tmp_path / ("few" + X))
    x = spots(b)[0][0]
    wall = [("C", 0.13, [("F.Cu", x - 3, 3.7), ("F.Cu", x + 3, 3.7)])]
    assert SV.share(b, out, {}, 2.0, wall)["shared"] == 0
    assert SV.share(b, out, {}, 2.0, [("C", 0.13, [("B.Cu", x - 3, 3.7), ("B.Cu", x + 3, 3.7)])])["shared"] == 1


@needs_rust
@needs_cli
def test_a_board_with_shared_vias_comes_out_clean(tmp_path):
    parts = "".join(PG.two(f"R{i}", 4, 3 + 1.4 * i, f"S{i}", "GND") + PG.two(f"R{i + 9}", 11, 3 + 1.4 * i, "Q", f"S{i}") for i in range(4))
    b = small(tmp_path, parts)
    r, out, _ = run(b, tmp_path, {"flow": {"autoroute": {"enable": True, "threads": 1, "seconds": 900, "seed": 1, "share_supply_vias": 2.0}},
                                  "preroute": {"plane_layers": ["In1.Cu", "In6.Cu"], "signal_layers": ["F.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "B.Cu"]}})
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    assert len(spots(b)) == 4 and len([1 for t in pcbnew.LoadBoard(out).GetTracks() if t.Type() == pcbnew.PCB_VIA_T and t.IsLocked()]) == 2


def with_stub_vias(board, net="GND", dx=1.0, wide=()):
    """A locked via beside each pad of `net`, joined by a locked stub, as a plain fan-out leaves them; a pad at a height in `wide` gets a wider stub."""
    b = pcbnew.LoadBoard(board)
    for p in b.GetPads():
        if p.GetNetname() == net:
            at, own = p.GetPosition(), p.GetNet().GetNetClassSlow()
            end = pcbnew.VECTOR2I(at.x + pcbnew.FromMM(dx), at.y)
            v, t = pcbnew.PCB_VIA(b), pcbnew.PCB_TRACK(b)
            v.SetPosition(end); v.SetWidth(own.GetViaDiameter()); v.SetDrill(own.GetViaDrill())                    # noqa: E702
            t.SetStart(at); t.SetEnd(end); t.SetLayer(pcbnew.F_Cu)                                                 # noqa: E702
            t.SetWidth(own.GetTrackWidth() * (3 if round(at.y / 1e6, 2) in wide else 1))
            for i in (v, t):
                i.SetNet(p.GetNet()); i.SetLocked(True)                                                            # noqa: E702
                b.Add(i)
    pcbnew.SaveBoard(board, b)
    return board


def test_a_single_via_beside_its_pad_is_set_free_and_the_others_stay(tmp_path):
    parts = PG.two("R1", 4, 3, "A", "GND") + PG.two("R2", 4, 6, "B", "GND") + PG.two("R3", 4, 9, "C", "GND") + PG.two("R4", 11, 3, "A", "B")
    parts += PG.two("R5", 11, 6, "B", "C")
    b, out = with_stub_vias(rules(make(tmp_path, parts, (16, 12))), wide=(9.0,)), str(tmp_path / ("free" + X))
    assert SV.release(b, out, {"power": {"VCC": {}}})["free"] == 2 and [y for _, y in spots(out)] == [9]                # the wide stub is there for a reason
    assert sum(t.Type() != pcbnew.PCB_VIA_T for t in pcbnew.LoadBoard(out).GetTracks()) == 1 and len(spots(b)) == 3
    inside = with_vias(rules(make(tmp_path, parts, (16, 12))))
    assert SV.release(inside, out, {"power": {"VCC": {}}})["free"] == 0 and len(spots(out)) == 3                        # a via in its pad takes no room beside it


@needs_rust
@needs_cli
def test_freed_supply_pins_are_joined_again_by_the_route(tmp_path):
    parts = "".join(PG.two(f"R{i}", 4, 3 + 1.6 * i, f"S{i}", "GND") + PG.two(f"R{i + 9}", 11, 3 + 1.6 * i, "Q", f"S{i}") for i in range(4))
    b = with_stub_vias(rules(make(tmp_path, parts, (16, 12))))
    r, out, _ = run(b, tmp_path, {"flow": {"autoroute": {"enable": True, "threads": 1, "seconds": 900, "seed": 1, "free_supply_vias": True}},
                                  "preroute": {"plane_layers": ["In1.Cu", "In6.Cu"], "signal_layers": ["F.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "In5.Cu", "B.Cu"]}})
    assert r["status"] == "ran" and r["open"] == 0 and violations(out) == ({}, 0)
    assert not any(t.IsLocked() for t in pcbnew.LoadBoard(out).GetTracks()) and len(spots(b)) == 4
