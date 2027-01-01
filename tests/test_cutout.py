"""`fluxplace cut-out` / `put-back`: a piece of a large board, edited alone, goes back unchanged but for the edit."""
import re
import pytest
from fluxplace import boardtext as BT, cutout as C
import pcbgen as G


def seg(x0, y0, x1, y1, net, uid, layer="F.Cu"):
    return f'(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.2) (layer "{layer}") (net "{net}") (uuid "{uid}"))\n'


def via(x, y, net, uid):
    return f'(via (at {x} {y}) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "{uid}"))\n'


def big(tmp_path):
    body = "".join(G.two(f"R{i}", 5 + 10 * i, 20, f"A{i}", f"B{i}") for i in range(9))
    body += seg(5, 20, 5, 25, "A0", "u1") + seg(44, 30, 60, 30, "A5", "u2") + via(50, 40, "A4", "u3") + seg(70, 60, 80, 60, "A7", "u4", "B.Cu")
    body += '(zone (net "GND") (layer "In1.Cu") (polygon (pts (xy 0 0) (xy 100 0) (xy 100 80) (xy 0 80))) (filled_polygon (layer "In1.Cu") (pts (xy 1 1) (xy 99 1) (xy 99 79))))\n'
    return G.board(tmp_path, body, name="big.kicad_pcb")


def test_the_piece_holds_what_touches_the_rectangle(tmp_path):
    b, o = big(tmp_path), str(tmp_path / "s.kicad_pcb")
    n = C.cut(b, o, (40, 15, 55, 45))
    t = open(o).read()
    assert set(re.findall(r'"Reference" "([^"]*)"', t)) == {"R4", "R5"}
    assert [k in t for k in ("u1", "u2", "u3", "u4")] == [False, True, True, False]
    assert n["zone"] == 1 and "filled_polygon" not in t and "Edge.Cuts" in t
    assert t.count("(") == t.count(")") and (tmp_path / "s.kicad_pro").exists()


def test_only_the_edit_goes_back(tmp_path):
    b, s, o = big(tmp_path), str(tmp_path / "s.kicad_pcb"), str(tmp_path / "o.kicad_pcb")
    C.cut(b, s, (40, 15, 55, 45))
    t = BT.remove_blocks(open(s).read(), [k for k in BT.blocks(open(s).read()) if k[0] == "v"])
    open(s, "w").write(BT.append_blocks(t, [seg(45, 35, 50, 35, "A4", "n1").strip()]))
    assert C.back(b, s, o) == {"removed": 1, "added": 1, "moved": []}
    old, new = BT.blocks(open(b).read()), BT.blocks(open(o).read())
    assert {k[0] for k in set(old) - set(new)} == {"v"} and [k[1:3] for k in set(new) - set(old)] == [((45, 35), (50, 35))]
    assert open(o).read().count("(footprint") == 9 and "filled_polygon" in open(o).read()


def test_a_moved_part_goes_back(tmp_path):
    b, s, o = big(tmp_path), str(tmp_path / "s.kicad_pcb"), str(tmp_path / "o.kicad_pcb")
    C.cut(b, s, (40, 15, 60, 45))
    t = open(s).read()
    open(s, "w").write(t.replace("(at 45 20 0.0)", "(at 46 24 0.0)", 1))
    assert C.back(b, s, o)["moved"] == ["R4"] and "(at 46 24 0.0)" in open(o).read()


@pytest.mark.parametrize("what", ["outside", "changed", "part"])
def test_what_the_piece_could_not_check_is_refused(tmp_path, what):
    b, s, o = big(tmp_path), str(tmp_path / "s.kicad_pcb"), str(tmp_path / "o.kicad_pcb")
    C.cut(b, s, (40, 15, 55, 45))
    if what == "outside":
        t = open(s).read()
        open(s, "w").write(BT.append_blocks(t, [seg(50, 35, 56, 35, "A4", "n1").strip()]))
    else:
        t = open(b).read()
        open(b, "w").write(t.replace(via(50, 40, "A4", "u3"), "") if what == "changed" else t.replace("(at 45 20 0.0)", "(at 45 21 0.0)", 1))
    with pytest.raises(ValueError, match={"outside": "leaves the rectangle", "changed": "has changed", "part": "R4 has moved"}[what]):
        C.back(b, s, o)


def test_the_command_writes_a_piece_with_fewer_parts(tmp_path):
    """The guard on parts and nets of written boards is for whole boards; put-back runs under it."""
    import cli
    b, o = big(tmp_path), str(tmp_path / "s.kicad_pcb")
    assert not cli.main(["cut-out", b, "--at", "47.5,30", "--size", "15,30", "--out", o])
    assert open(o).read().count("(footprint") == 2


def outlines(text):
    return [[(float(x), float(y)) for x, y in re.findall(r"\(xy (\S+) ([^)]+)\)", z)] for z in re.findall(r"\(polygon \(pts.*?\)\)\)", text, re.S)]


def test_areas_are_cut_to_the_piece_and_come_back_whole(tmp_path):
    """Every check of a piece filled the areas of the whole board."""
    b, s, o = big(tmp_path), str(tmp_path / "s.kicad_pcb"), str(tmp_path / "o.kicad_pcb")
    C.cut(b, s, (40, 15, 55, 45))
    (z,) = outlines(open(s).read())
    assert (min(x for x, _ in z), min(y for _, y in z), max(x for x, _ in z), max(y for _, y in z)) == (37, 12, 58, 48)
    C.back(b, s, o)
    assert open(o).read() == open(b).read()


def zone(pts, uid, more=""):
    return f'(zone (net "GND") (layer "In1.Cu") (uuid "{uid}") {more} (polygon (pts ' + " ".join(f"(xy {x} {y})" for x, y in pts) + "))"


def test_an_area_in_two_arms_an_area_beside_the_piece_a_hole_and_a_keepout(tmp_path):
    import pcbnew
    u = [(10, 20), (90, 20), (90, 40), (10, 40), (10, 35), (80, 35), (80, 25), (10, 25)]      # the arms join right of the piece
    body = "".join(G.two(f"R{i}", 5 + 10 * i, 20, f"A{i}", "GND") for i in range(9)) + zone(u, "00000000-0000-4000-8000-000000000001") + ")\n"
    body += zone([(0, 0), (100, 0), (100, 80), (59, 80), (59, 10), (0, 10)], "00000000-0000-4000-8000-000000000002") + ")\n"     # its box meets, its copper does not
    body += zone([(0, 15), (90, 15), (90, 60), (0, 60)], "00000000-0000-4000-8000-000000000003").replace("In1", "In2") + " (polygon (pts (xy 45 25) (xy 50 25) (xy 50 30) (xy 45 30))))\n"
    body += zone([(0, 15), (90, 15), (90, 60), (0, 60)], "00000000-0000-4000-8000-000000000004", "(keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour not_allowed) (footprints allowed))") + ")\n"
    b, s = G.board(tmp_path, body, name="big.kicad_pcb"), str(tmp_path / "s.kicad_pcb")
    t = open(b).read()
    open(b, "w").write(t.replace('(4 "In1.Cu" signal)', '(4 "In1.Cu" signal) (6 "In2.Cu" signal)', 1))      # KiCad loads an even number of layers only
    assert C.cut(b, s, (40, 15, 55, 45))["zone"] == 3
    zs = list(pcbnew.LoadBoard(s).Zones())
    assert len({z.m_Uuid.AsString() for z in zs}) == len(zs) == 4
    size = lambda z: sorted(round(v / 1e6, 2) for v in (z.GetBoundingBox().GetWidth(), z.GetBoundingBox().GetHeight()))
    assert sorted(size(z) for z in zs if not z.GetIsRuleArea()) == [[5, 21], [5, 21], [21, 33]]
    assert [size(z) for z in zs if z.GetIsRuleArea()] == [[45, 90]]
    assert [round(z.Outline().Area() / 1e12) for z in zs if size(z) == [21, 33]] == [21 * 33 - 25]


def strip(tmp_path, body):
    """Two pads of GND on a narrow area on F.Cu, and the piece round them."""
    b = "".join(G.fp(r, x, 30, [G.pad("1", 0, 0, "GND", 1, 1)]) for r, x in (("J1", 44), ("J2", 52))) + G.two("R1", 48, 38, "Z", "GND2")
    area = zone([(42, 28), (54, 28), (54, 32), (42, 32)], "00000000-0000-4000-8000-000000000001", "(connect_pads yes (clearance 0.2)) (min_thickness 0.2)").replace("In1", "F")
    edge = '(gr_rect (start 0 0) (end 100 80) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))\n'      # without "fill no" nothing inside is board
    b = G.board(tmp_path, b + area + body, name="big.kicad_pcb", edge=edge)
    t = open(b).read()
    open(b, "w").write(t.replace('(4 "In1.Cu" signal)', '(4 "In1.Cu" signal) (6 "In2.Cu" signal)', 1))
    s = str(tmp_path / "s.kicad_pcb")
    C.cut(b, s, (40, 20, 56, 40))
    return b, s, str(tmp_path / "o.kicad_pcb")


def test_a_track_whose_work_the_area_takes_over_is_no_cut(tmp_path, capsys):
    """The file's fill dates from when the track was there: it was counted as it stood, and the better board was refused."""
    import cli
    b, s, o = strip(tmp_path, ")\n" + seg(44, 30, 52, 30, "GND", "u1"))
    t = open(s).read()
    open(s, "w").write(BT.remove_blocks(t, [k for k in BT.blocks(t) if k[0] == "s"]))
    assert not cli.main(["put-back", b, s, "--out", o])
    assert "still is" in capsys.readouterr().out and "(segment" not in open(o).read()


@pytest.mark.parametrize("partial", [False, True])
def test_a_track_that_cuts_an_area_is_seen(tmp_path, capsys, partial):
    """The old fill runs on under the new track."""
    import cli
    b, s, o = strip(tmp_path, '(filled_polygon (layer "F.Cu") (pts (xy 42 28) (xy 54 28) (xy 54 32) (xy 42 32))))\n')
    t = open(s).read()
    open(s, "w").write(BT.append_blocks(t, [seg(47.5, 26, 47.5, 38, "Z", "n1").strip()]))
    if partial:
        assert not cli.main(["put-back", b, s, "--partial", "--out", o])
        assert "apart now: 1 " in capsys.readouterr().out
        return
    with pytest.raises(SystemExit):
        cli.main(["put-back", b, s, "--out", o])
    assert "1 more open connections" in capsys.readouterr().out and not (tmp_path / "o.kicad_pcb").exists()


def test_groups_that_come_apart():
    was = {"a": 1, "b": 1, "c": 2, "d": 2, "gone": 1}
    assert C.parted(was, {"a": 5, "b": 5, "c": 6, "d": 6, "new": 7}) == 0 == C.parted(was, {k: 1 for k in "abcd"})
    assert C.parted(was, {"a": 5, "b": 6, "c": 7, "d": 8}) == 2


def test_hand_commands_stay_inside_the_piece(tmp_path):
    """A wall ends just before the rectangle does: the way round it is free, and put-back would refuse it."""
    from fluxplace import handroute as H
    b = "".join(G.fp(r, x, 30, [G.pad("1", 0, 0, "SIG", 1, 1)]) for r, x in (("J1", 44), ("J2", 52))) + G.two("R1", 44, 36, "Q", "Q") + seg(48, 20.4, 48, 39.6, "Z", "u1")
    edge = '(gr_rect (start 0 0) (end 100 80) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))\n'
    b = G.four_layers(G.board(tmp_path, b, name="big.kicad_pcb", edge=edge))
    s, p1, p2, o, w = (str(tmp_path / f"{n}.kicad_pcb") for n in ("s", "p1", "p2", "o", "w"))
    C.cut(b, s, (40, 20, 56, 40))
    ask = dict(layers=["F.Cu"], width=0.2, margin=12.0, pitch=0.1)
    way = H.suggest(b, "SIG", (44, 30), (52, 30), **ask)
    assert way["found"]                                     # on the large board it is a good way
    assert not H.suggest(s, "SIG", (44, 30), (52, 30), **ask)["found"]
    r = H.lay(s, "SIG", way["path"], out=p1, width=0.2)
    assert not r["accepted"] and "outside_the_piece" in r["reason"] and not (tmp_path / "p1.kicad_pcb").exists()
    # the rectangle goes along with the edits and into a session, and the last edit goes back
    r = H.lay(s, "Q", "F.Cu: 43.5,36 44.5,36", out=p1, width=0.2)
    assert r["accepted"], r["reason"]
    assert not H.suggest(p1, "SIG", (44, 30), (52, 30), **ask)["found"]
    H.session_begin(p1, w)
    assert C.piece_box(w) == (40, 20, 56, 40)
    r = H.lay(p1, "SIG", "F.Cu: 44,30 46,32; via 46,32; B.Cu: 46,32 50,32; via 50,32; F.Cu: 50,32 52,30", out=p2, width=0.2)
    assert r["accepted"], r["reason"]
    assert C.back(b, p2, o)["added"] == 6 and C.piece_box(o) is None


def test_the_note_of_an_older_board_does_not_stay(tmp_path):
    b, s = big(tmp_path), str(tmp_path / "s.kicad_pcb")
    C.cut(b, s, (40, 15, 55, 45))
    C.carry(s, s)
    assert C.piece_box(s) == (40, 15, 55, 45)
    C.carry(b, s)
    assert C.piece_box(s) is None
