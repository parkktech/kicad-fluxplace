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
