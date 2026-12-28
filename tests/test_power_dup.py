"""Coincident duplicate copper is one conductor: the power-width grader, the widen repair, trace-finish T3 and the fanout."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import power as PW  # noqa: E402

# 0.8 A needs more than 0.15 mm (IPC-2221 outer, dT 10 C) and less than the 0.25 mm pads; half of it (two "parallel" twins) passes at 0.15
CONS = {"power": {"VBAT": {"max_current_ma": 800, "source": "L1", "width_mm": 0.22}},      # width_mm: the rail contract minimum
        "dcdrop": [{"net": "VBAT", "from": "L1", "to": ["U1"], "current_a": 0.8, "drop_mv_max": 500}]}
TWIN = (2, 6, 18, 6, "VBAT"), (2.0001, 6.0001, 18, 6, "VBAT")      # the same stub laid from the pad centre rounded two ways


def _mk(tmp_path, tracks, lock=False):
    pcbnew = pytest.importorskip("pcbnew")
    from test_routerules_syn import _board
    src = _board(str(tmp_path / "in.kicad_pcb"), pads=[("L1", 2, 6, "VBAT"), ("U1", 18, 6, "VBAT")], tracks=tracks)
    b = pcbnew.LoadBoard(src)
    for t in b.GetTracks():
        t.SetWidth(pcbnew.FromMM(0.15))
        t.SetLocked(lock)
    pcbnew.SaveBoard(src, b)
    return src


def _fail(board):
    from fluxplace import boardfile
    return [f for f in PW.check(boardfile.facts_from_file(board), CONS, None, board=board) if f["code"] == "POWER_WIDTH"]


def _widths(board):
    import pcbnew
    return sorted(pcbnew.ToMM(t.GetWidth()) for t in pcbnew.LoadBoard(board).GetTracks())


def test_overlaid_coincident_twins_keep_one():
    row = lambda x1, x2, y=0.0, w=0.15: {"layer": "F.Cu", "width": w, "x1": x1, "y1": y, "x2": x2, "y2": 0.0}      # noqa: E731
    twins = [row(0, 5), row(0.0001, 5, 0.0001), row(0, 5)]
    assert [PW._overlaid(r, twins) for r in twins] == [False, True, True]
    part = [row(1, 3), row(0, 5)]                        # a piece of the same width inside a longer track
    assert [PW._overlaid(r, part) for r in part] == [True, False]
    beside = [row(0, 5), {"layer": "F.Cu", "width": 0.15, "x1": 0, "y1": 0.1, "x2": 5, "y2": 0.1}]    # side by side: real extra copper
    assert [PW._overlaid(r, beside) for r in beside] == [False, False]


def test_duplicate_track_is_not_credited_as_parallel_copper(tmp_path):
    one, two = _fail(_mk(tmp_path, TWIN[:1])), _fail(_mk(tmp_path, TWIN))
    assert len(one) == 1 and "1 narrow run(s)" in one[0]["msg"]
    assert len(two) == 1 and "1 narrow run(s)" in two[0]["msg"] and "(0.80 A" in two[0]["msg"]      # was: cleared at 0.4 A each
    assert abs(two[0]["value"] - one[0]["value"]) < 0.01                                           # the run is counted once


def test_widen_lays_one_overlay_over_locked_twins(tmp_path):
    src, out = _mk(tmp_path, TWIN, lock=True), str(tmp_path / "out.kicad_pcb")
    PW.widen(src, CONS, out)
    assert _widths(out)[:2] == [0.15, 0.15] and len(_widths(out)) == 3 and _widths(out)[2] > 0.2
    assert _fail(out) == []


def test_trace_finish_widens_a_failing_power_run_under_the_guard(tmp_path):
    from fluxplace import finishfix as FX
    board = _mk(tmp_path, TWIN[:1], lock=True)          # what T2 leaves once the duplicate is removed
    g = FX._Guard(board, None, CONS, None, "kicad-cli")
    res = FX.power(g, log=lambda m: None)
    assert list(res["nets"]) == ["VBAT"] and res["nets"]["VBAT"][1] == 0 and not res["refused"] and g.changed
    assert _fail(board) == [] and not os.path.exists(board + ".fix-trial.kicad_pcb")
    assert FX.power(g, log=lambda m: None)["nets"] == {}                 # nothing fails any more: nothing is touched


def test_fanout_pin_with_a_claimed_escape_is_already_escaped(tmp_path):
    pcbnew = pytest.importorskip("pcbnew")
    from test_routerules_syn import _board
    from fluxplace import fanout_helper as FH
    src = _board(str(tmp_path / "in.kicad_pcb"), pads=[("L1", 2, 6, "VBAT"), ("U1", 18, 6, "VBAT")],
                 tracks=[(2, 6, 3, 6, "VBAT"), (3, 6, 3, 7, "VBAT"), (18, 6, 17, 6, "VBAT")], vias=[(3, 7, "VBAT")])
    b = pcbnew.LoadBoard(src)
    for t in b.GetTracks():
        t.SetLocked(True)
    fake = type("F", (), {"b": b, "P": {}})()
    pad = {fp.GetReference(): list(fp.Pads())[0] for fp in b.GetFootprints()}
    assert FH.Fan.already(fake, None, pad["L1"], "VBAT") is True      # locked stub (one bend) to a via of the net: escaped
    assert FH.Fan.already(fake, None, pad["U1"], "VBAT") is False     # a locked stub that reaches no via is no escape
