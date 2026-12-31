"""marks: three alignment marks on every side with soldered chips, set where nothing else is, and named where they are missing."""
import math
import os

import pcbgen as G
import pcbnew
import pytest

from fluxplace import marks as M, preroute as PR, routediag as RD


def chip(ref, x, y, side="F", **kw):
    s = G.fp(ref, x, y, [G.pad("1", -0.5, 0, "A"), G.pad("2", 0.5, 0, "B")], court=(-1, -0.5, 1, 0.5), side=side, **kw)
    return s.replace('(layers "F.Cu")', f'(layers "{side}.Cu")')


def board(*a, **kw):
    return G.four_layers(G.board(*a, **kw))                                 # KiCad loads no board of three layers


def go(tmp_path, body, cons=None, outline=(0, 0, 100, 80)):
    b, out = board(tmp_path, body, outline=outline), str(tmp_path / "o.kicad_pcb")
    return M.place(b, out, cons or {}), out


def found(out):
    return {f.GetReference(): f for f in pcbnew.LoadBoard(out).GetFootprints() if f.GetReference().startswith("FID")}


def test_a_side_with_chips_gets_three_marks_far_apart_and_the_empty_side_none(tmp_path):
    r, out = go(tmp_path, chip("R1", 50, 40) + chip("R2", 5, 5))
    assert len(r["added"]) == 3 and not r["missing"] and {s for _, s, *_ in r["added"]} == {"F.Cu"}
    at = [(x, y) for _, _, x, y, _ in r["added"]]
    assert M.height(at) > 40 and all(5 <= x <= 95 and 5 <= y <= 75 for x, y in at)
    assert min(math.dist(p, (5, 5)) for p in at) > 1.6                       # the corner that a part takes is left to it
    for f in found(out).values():
        p = list(f.Pads())[0]
        assert p.GetSize().x == pcbnew.FromMM(1.0) and p.GetSolderMaskExpansion(pcbnew.F_Cu) == pcbnew.FromMM(0.5)
        assert p.IsOnLayer(pcbnew.F_Mask) and not p.IsOnLayer(pcbnew.F_Paste) and not p.GetNetname()
        assert f.IsLocked() and f.GetAttributes() & pcbnew.FP_BOARD_ONLY and f.GetAttributes() & pcbnew.FP_EXCLUDE_FROM_BOM
        z = list(f.Zones())[0]
        assert z.GetIsRuleArea() and z.GetDoNotAllowTracks() and z.GetDoNotAllowVias() and z.GetDoNotAllowZoneFills()


def test_both_sides_with_chips_get_their_own(tmp_path):
    r, out = go(tmp_path, chip("R1", 50, 40) + chip("R2", 30, 40, side="B"))
    assert sorted(s for _, s, *_ in r["added"]) == ["B.Cu"] * 3 + ["F.Cu"] * 3 and not r["missing"]
    back = [f for f in found(out).values() if f.GetLayer() == pcbnew.B_Cu]
    assert len(back) == 3 and all(list(f.Pads())[0].IsOnLayer(pcbnew.B_Mask) for f in back)


def test_a_mark_stays_clear_of_tracks_and_print(tmp_path):
    body = chip("R1", 50, 40) + "".join(f'(segment (start 4 {y}) (end 96 {y}) (width 0.2) (layer "F.Cu") (net "A"))\n' for y in (5, 6, 7, 74, 75))
    r, _ = go(tmp_path, body)
    assert len(r["added"]) == 3 and all(8.1 <= y <= 72.9 for _, _, _, y, _ in r["added"])


def test_a_mark_keeps_out_of_the_boxes_of_the_constraints_on_its_side(tmp_path):
    box = {"rect": [0, 0, 100, 20], "name": "case rib"}
    r, _ = go(tmp_path, chip("R1", 50, 40), {"keepout": [dict(box, side="F")]})
    assert len(r["added"]) == 3 and all(y >= 21 for _, _, _, y, _ in r["added"])
    for other in ({"side": "B"}, {"side": "F", "max_height_mm": 2.0}):
        r, _ = go(tmp_path, chip("R1", 50, 40), {"keepout": [dict(box, **other)]})
        assert min(y for _, _, _, y, _ in r["added"]) < 7


def test_marks_that_are_there_count_and_three_on_a_line_do_not(tmp_path):
    fid = lambda i, x, y: G.fp(f"FID{i}", x, y, [G.pad("", 0, 0)], name="Fiducial_1mm_Mask2mm")                       # noqa: E731
    good = board(tmp_path, chip("R1", 50, 40) + fid(1, 5, 5) + fid(2, 95, 5) + fid(3, 5, 75), "good.kicad_pcb")
    line = board(tmp_path, chip("R1", 50, 40) + fid(1, 5, 5) + fid(2, 50, 6) + fid(3, 95, 5), "line.kicad_pcb")
    assert M.missing(RD.load(good)) == [] and M.missing(RD.load(line))[0][2] == "they stand nearly on one line"
    r = M.place(line, str(tmp_path / "o.kicad_pcb"), {})
    assert len(r["added"]) == 1 and r["added"][0][0] == "FID4" and not r["missing"]


def test_a_named_part_gets_two_at_opposite_corners(tmp_path):
    r, _ = go(tmp_path, chip("R1", 50, 40) + chip("U1", 30, 30), {"marks": {"local": ["U1"]}})
    a, b = [(x, y) for *_, x, y, what in r["added"] if what == "U1"]
    assert (a[0] - 30) * (b[0] - 30) < 0 and (a[1] - 30) * (b[1] - 30) < 0 and math.dist(a, b) < 8


def test_a_board_without_room_says_so(tmp_path):
    r, _ = go(tmp_path, chip("R1", 4, 4), outline=(0, 0, 8, 8))
    assert not r["added"] and r["missing"] == [("F.Cu", 0, "0 of 3")]


def test_route_ready_names_a_board_without_marks_and_the_flow_sets_them(tmp_path):
    b = board(tmp_path, chip("R1", 50, 40))
    assert [x["code"] for x in PR.alignment_marks(RD.load(b))] == ["ALIGNMENT_MARKS_MISSING"]
    out, line = M.before_fanout(b, {}, str(tmp_path / "m.kicad_pcb"))
    assert os.path.exists(out) and "3 set" in line and PR.alignment_marks(RD.load(out)) == []
    assert M.before_fanout(b, {"marks": {"auto": False}}, "x") == (b, None)
    assert M.before_fanout(out, {}, "x") == (out, None)


def test_a_mark_passes_the_placement_checks_beside_a_round_courtyard(tmp_path):
    """A screw has a round courtyard, and the placement checks take the box around it: the mark in its corner stopped the route."""
    from fluxplace import legality as LY
    hole = G.fp("H1", 9, 9, [G.pad("", 0, 0)], court=False).rstrip()
    assert hole.endswith(")")
    hole = hole[:-1] + """(fp_circle (center 0 0) (end 3.45 0) (stroke (width 0.05) (type solid)) (fill none) (layer "F.CrtYd"))
        (fp_circle (center 0 0) (end 3.45 0) (stroke (width 0.05) (type solid)) (fill none) (layer "B.CrtYd")))\n"""
    r, out = go(tmp_path, hole + chip("R1", 50, 40) + chip("R2", 30, 40, side="B"))
    assert len(r["added"]) == 6 and LY.Legal(RD.load(out), {}).issues()["overlap"] == []


def test_a_wrong_setting_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="does not know size"):
        go(tmp_path, chip("R1", 50, 40), {"marks": {"size": 1}})


def test_the_command_line_writes_the_board(tmp_path):
    """The guard of the command line refused the board for the marks that were added to it."""
    import cli
    out = str(tmp_path / "marked.kicad_pcb")
    try:
        cli.main(["marks", board(tmp_path, chip("R1", 50, 40)), "--out", out])
    except SystemExit as e:
        assert not e.code
    assert os.path.exists(out) and not os.path.exists(str(tmp_path / "marked.rejected.kicad_pcb"))
