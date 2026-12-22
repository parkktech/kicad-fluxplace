"""netisland.py: a local net gets wide copper round its own copper after routing, and only what DRC accepts."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbnew  # noqa: E402
from fluxplace import netisland as NI  # noqa: E402
from test_pourtie_durable import board  # noqa: E402

CONS = {"power": {"SIG": {"island_mm": 0.8}, "GND": {"max_current_ma": 100}}}


def zones(p):
    return [(z.GetNetname(), z.GetLayer(), z.GetAssignedPriority(), z.GetFilledArea()) for z in pcbnew.LoadBoard(p).Zones() if z.GetZoneName().startswith(NI.NAME)]


def test_pads_that_stand_together_share_one_island_above_the_pour(tmp_path):
    src, out = board(str(tmp_path / "a.kicad_pcb"), foreign=[(20, 10), (21.5, 10)]), str(tmp_path / "o.kicad_pcb")
    clean = lambda p: {"unconnected": 0, "errors": 0, "shorts": 0}                        # noqa: E731
    rec = NI.run(src, out, CONS, measure=clean)
    got = zones(out)
    assert len(rec["laid"]) == len(got) == 2 and not rec["refused"]                      # the pair at 20 / 21.5 and the pad at (35, 5)
    top = max(z.GetAssignedPriority() for z in pcbnew.LoadBoard(src).Zones())
    assert all(n == "SIG" and pr > top and area > 0 for n, _l, pr, area in got)


def test_only_the_islands_that_drc_accepts_stay(tmp_path):
    src, out = board(str(tmp_path / "a.kicad_pcb"), foreign=[(20, 10)]), str(tmp_path / "o.kicad_pcb")

    def measure(p):                                                                      # the island of the pad at (35, 5) opens something
        b = pcbnew.LoadBoard(p)
        bad = any(z.GetZoneName().startswith(NI.NAME) and z.Outline().Contains(pcbnew.VECTOR2I(pcbnew.FromMM(35), pcbnew.FromMM(5))) for z in b.Zones())
        return {"unconnected": int(bad), "errors": 0, "shorts": 0}
    rec = NI.run(src, out, CONS, measure=measure)
    assert len(rec["laid"]) == 1 and len(rec["refused"]) == 1 and len(zones(out)) == 1


def test_nothing_declared_nothing_written(tmp_path):
    out = str(tmp_path / "o.kicad_pcb")
    assert NI.run("no.kicad_pcb", out, {"power": {"GND": {"max_current_ma": 5}}}) == {"laid": [], "refused": []} and not os.path.exists(out)
