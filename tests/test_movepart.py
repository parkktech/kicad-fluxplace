"""move-part: one part by hand, refused where a rule would newly break."""
import os

import pcbgen as G
import pytest

from fluxplace import flip as FL, movepart as M, routediag as RD


def _r(ref, x, y, a, b, **kw):
    return G.fp(ref, x, y, [G.pad("1", -0.5, 0, a), G.pad("2", 0.5, 0, b)], court=(-1, -0.5, 1, 0.5), **kw)


BODY = _r("R1", 10, 10, "A", "B") + _r("R2", 14, 10, "B", "C") + _r("R3", 20, 10, "C", "A", locked=True)
TRACK = '(segment (start 5 20) (end 25 20) (width 0.2) (layer "F.Cu") (net "X"))\n'


def go(tmp_path, *wishes, cons=None):
    b, out = G.board(tmp_path, BODY + TRACK), str(tmp_path / "o.kicad_pcb")
    r, bad = M.move(b, [M._wish(w) for w in wishes], out, cons or {})
    return r, bad, out


def test_a_part_goes_where_it_is_sent(tmp_path):
    r, bad, out = go(tmp_path, "R1=10,14,90")
    p = RD.load(out)["parts"]["R1"]
    assert not bad and tuple(p["pos"]) == (10, 14) and p["angle"] == 90 and r["R1"]["mm"] == pytest.approx(4)


def test_a_place_that_is_taken_is_refused_and_nothing_written(tmp_path):
    _, bad, out = go(tmp_path, "R1=14,10.3")
    assert bad and not os.path.exists(out) and not list(tmp_path.glob("*.tmp.*"))


def test_two_parts_trade_places(tmp_path):
    _, bad, out = go(tmp_path, "R1=14,10", "R2=10,10")
    P = RD.load(out)["parts"]
    assert not bad and tuple(P["R1"]["pos"]) == (14, 10) and tuple(P["R2"]["pos"]) == (10, 10)


def test_a_pad_on_foreign_copper_is_refused(tmp_path):
    _, bad, out = go(tmp_path, "R1=10,20")
    assert any("copper of X" in x for x in bad) and not os.path.exists(out)


def test_the_gap_of_a_turned_pad_to_a_track_counts(tmp_path):
    """The edge of the track lies at 19.9, and R1 stood on end reaches 0.75 mm down."""
    clr = RD.load(G.board(tmp_path, BODY + TRACK))["clearance"]
    near, far = 19.9 - 0.75 - clr + 0.03, 19.9 - 0.75 - clr - 0.03
    assert go(tmp_path, f"R1=10,{near},90")[1] and not go(tmp_path, f"R1=10,{far},90")[1]


def test_a_distance_rule_holds(tmp_path):
    cons = {"intent": {"near": [{"refs": ["R1"], "to": "R2", "max_mm": 5}]}}
    _, bad, _ = go(tmp_path, "R1=10,40", cons=cons)
    assert any(x.startswith("near") for x in bad)


def test_a_locked_part_stays(tmp_path):
    with pytest.raises(SystemExit, match="locked"):
        go(tmp_path, "R3=20,14")


@pytest.mark.skipif(not FL.available(), reason="needs KiCad's pcbnew")
def test_a_part_goes_to_the_other_side_where_the_front_is_taken(tmp_path):
    """R2 holds the place on the front; on the back it is free, and the pads go along."""
    b, out = G.four_layers(G.board(tmp_path, BODY)), str(tmp_path / "o.kicad_pcb")
    assert M.move(b, [M._wish("R1=14,10,90")], out, {})[1]
    _, bad = M.move(b, [M._wish("R1=14,10,90,B")], out, {})
    p = RD.load(out)["parts"]["R1"]
    assert not bad and p["side"] == "B.Cu" and tuple(p["pos"]) == (14, 10) and p["angle"] == 90
    assert all(q["layers"] == {"B.Cu"} for q in p["pads"]) and not list(tmp_path.glob("*.tmp.*"))


def test_a_side_that_is_none_is_refused():
    with pytest.raises(SystemExit, match="SIDE"):
        M._wish("R1=14,10,90,X")


def test_the_input_of_a_route_follows_the_board_it_goes_on_from(tmp_path):
    """The router had moved a locked ground via and the clean-up put a part in its place. The input of the next route still had the via there,
    and the part was refused although nothing was wrong on the board the route goes on from."""
    via = '(via (at {}) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (locked yes) (net "X"))\n'
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    b = G.board(tmp_path / "a", BODY + TRACK + via.format("10.5 15") + via.format("30 30"))
    moved = _r("R1", 10, 15, "A", "B") + _r("R2", 14, 10, "B", "C") + _r("R3", 20, 10, "C", "A", locked=True)
    start, out = G.board(tmp_path / "b", moved + TRACK + via.format("12 17") + via.format("30 30")), str(tmp_path / "o.kicad_pcb")
    wishes = M.places_of(b, start)
    assert [w[0] for w in wishes] == ["R1"]
    assert any("copper of X" in x for x in M.move(b, wishes, out, {})[1])
    _, bad = M.move(b, wishes, out, {}, start=start)
    N = RD.load(out)
    assert not bad and tuple(N["parts"]["R1"]["pos"]) == (10, 15)
    assert [(v["x"], v["y"]) for v in N["vias"]] == [(30, 30)] and len(N["segs"]) == 1      # only what lay under the part is gone


def test_a_moved_part_on_foreign_copper_of_the_start_board_is_refused(tmp_path):
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    b = G.board(tmp_path / "a", BODY)
    start = G.board(tmp_path / "b", BODY.replace("10 10", "10 20", 1) + TRACK)
    out = str(tmp_path / "o.kicad_pcb")
    assert any("copper of X" in x for x in M.move(b, M.places_of(b, start), out, {}, start=start)[1]) and not os.path.exists(out)
