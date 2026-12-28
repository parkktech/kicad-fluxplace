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
