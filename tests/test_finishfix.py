"""Trace-finish T3 repairs (finishfix): stale-copper heal, wedge-tip acid-trap grading, guard, return vias."""
import math, os, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import acidtrap as AT, placechecks as PCK, tracefinish as TF


def _B(segs, vias=(), pads=()):
    return {"segs": [{"net": "A", "layer": "F.Cu", "a": a, "b": b, "w": w, "mid": None} for a, b, w in segs],
            "vias": [{"net": "A", "x": x, "y": y, "d": 0.46} for x, y in vias],
            "pads": [{"net": "A", "x": x, "y": y, "ex": 0.25, "ey": 0.25, "layers": {"F.Cu"}} for x, y in pads], "zones": []}


def _healed(B):
    drop, moved, vdead = PCK.heal_stale(B)
    W = dict(B, segs=[dict(s, a=moved[i][0], b=moved[i][1]) if i in moved else s for i, s in enumerate(B["segs"]) if i not in drop])
    return drop, moved, PCK.stale_items(W)


def test_heal_deletes_a_dead_chain_and_keeps_the_live_track():
    B = _B([((0, 0), (10, 0), 0.15), ((5, 0), (5, 3), 0.15), ((5, 3), (7, 3), 0.15)], pads=[(0, 0), (10, 0)])
    assert PCK.stale_items(B)[0] == [1, 2]
    assert _healed(B) == ({1, 2}, {}, ([], []))


def test_heal_cuts_a_tail_back_to_the_via_its_track_grazes():
    # pad -> track that passes 0.2 mm beside a via (copper touches, the end does not land) and runs 2 mm on as a dead tail
    B = _B([((0, 0), (5, 0), 0.15), ((5, 0), (5, 4), 0.15), ((5.2, 2), (9, 2), 0.15)], vias=[(5.2, 2)], pads=[(0, 0), (9, 2)])
    assert PCK.stale_items(B)[0] == [0, 1]              # strip-stale would delete the live connection to the via
    drop, moved, left = _healed(B)
    assert drop == set() and moved == {1: ((5, 0), (5.2, 2))} and left == ([], [])


def test_heal_lands_an_off_centre_joint_on_the_other_track():
    # the branch ends 0.141 mm off the trunk's centre line: the copper overlaps by 9 um, the review calls the end stale
    B = _B([((0, 0), (10, 0), 0.15), ((5.1, 0.141), (5.1, 5), 0.15)], pads=[(0, 0), (10, 0), (5.1, 5)])
    assert PCK.stale_items(B)[0] == [1]
    drop, moved, left = _healed(B)
    assert drop == set() and moved == {1: ((5.1, 0.0), (5.1, 5))} and left == ([], [])


def _seg(x1, y1, x2, y2, w=None):
    s = {"net": "N", "layer": "F.Cu", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "kind": "track"}
    return dict(s, w=w) if w else s


def test_acid_trap_needs_both_tracks_past_the_wedge_tip():
    r = math.radians(30)
    far = lambda L, w=None: [_seg(10, 10, 20, 10, w), _seg(10, 10, 10 + L * math.cos(r), 10 + L * math.sin(r), w)]   # noqa: E731
    assert len(AT.acute_junctions(far(0.04))) == 1                   # no widths in the facts: every acute end pair, as before
    assert AT.acute_junctions(far(0.04, 0.6)) == []                  # a 0.04 mm jog of a 0.6 mm track lies inside the other track
    assert AT.acute_junctions(far(1.0, 0.6)) == []                   # wedge tip at 0.3 / tan(15 deg) = 1.12 mm: not reached
    assert len(AT.acute_junctions(far(1.2, 0.6))) == 1
    assert AT.acute_junctions([_seg(10, 10, 20, 10, 0.15), _seg(10, 10, 20, 10, 0.26)]) == []      # a track inside a wider twin


def test_guard_ignores_only_the_named_types():
    d0 = {"violations": [], "unconnected_items": []}
    d1 = {"violations": [{"type": "track_dangling", "items": [{"description": "Track [A] on F.Cu, length 1.0 mm"}]}], "unconnected_items": []}
    assert not TF._guard_ok(d0, d1) and TF._guard_ok(d0, d1, ignore=TF.DANGLING_TYPES)
    d2 = dict(d1, violations=d1["violations"] + [{"type": "clearance", "items": [{"description": "x"}]}])
    assert not TF._guard_ok(d0, d2, ignore=TF.DANGLING_TYPES)


def test_clean_keeps_duplicates_whose_removal_unmasks_a_dangling_twin(tmp_path):
    pytest.importorskip("pcbnew")
    from test_tracefinish import _t2_board, _items
    # a dead stub laid twice: KiCad calls neither copy dangling (each "connects" the other's end) until one is removed
    src = _t2_board(tmp_path, extra_tracks=[(10, 6, 10, 9, "A")] * 2, vias=[], zero=[], zone=False)
    res = TF.clean(src, str(tmp_path / "out.kicad_pcb"))
    assert res["removed"].get("duplicate") == 1 and "duplicate" not in res["refused"]
    assert _items(str(tmp_path / "out.kicad_pcb"))[0] <= 2


def test_return_via_is_placed_legally_and_the_finding_goes(tmp_path):
    pytest.importorskip("pcbnew")
    import pcbgen as G
    from test_returnpath import _via_board, CONS
    from fluxplace import finishfix as FX, returnpath as RP, routediag as RD, netclass as NC
    board = _via_board(tmp_path, ret_via=False)
    text = open(board).read()
    open(board, "w").write(text[:text.rstrip().rfind(")")] + G.fp("R1", 10, 40, [G.pad("1", 0, 0, "SIG")]) + G.fp("R2", 90, 40, [G.pad("1", 0, 0, "SIG")]) + ")\n")
    open(os.path.splitext(board)[0] + ".kicad_pro", "w").write("{}")

    def missing():
        B = RD.load(board, project=None)
        return RP.missing_return_vias(B, RP.Planes(board, B["copper"]), RP.controlled_nets({"net_pads": NC.net_pads(B)}, CONS), 2.0)
    assert len(missing()) == 1
    d0 = TF._drc(board)
    g = FX._Guard(board, d0, CONS, None, "kicad-cli")
    res = FX.return_vias(g, None, log=lambda m: None)
    assert res["missing"] == 1 and res["placed"] == 1 and res["no_site"] == [] and g.changed
    assert missing() == []
    assert TF._guard_ok(d0, TF._drc(board))
    v = [x for x in RD.load(board, project=None)["vias"] if x["net"] == "GND"]
    assert len(v) == 1 and 0.6 < math.hypot(v[0]["x"] - 50, v[0]["y"] - 40) <= 2.0
