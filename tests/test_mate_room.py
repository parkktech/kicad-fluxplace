"""[intent.mate]: a plug needs the room of its mated housing, finger room at its latch and the way out (connectors.mate_rooms)."""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
from test_intent import cap, conn, load, rows
from fluxplace import intent as IT


def cons(heights=None, **mate):
    return {"placement": {"heights": heights or {}}, "intent": {"mate": mate}}


def bad(B, c):
    return [r for r in rows(B, c) if r["hard"] and r["met"] is False]


def board(tmp_path, dx, angle=0, **kw):
    x, y = (50 + dx, 40) if not angle else (50, 40 - dx)
    return load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical", angle=angle, **kw) + cap("C1", x, y, "A", name="Relay"))


GRIP = {"J1": {"grip_mm": {"+x": 4.0}, "grip_above_mm": 3.0}}


def test_tall_part_in_the_finger_room_fails_and_a_low_one_passes(tmp_path):
    B = board(tmp_path, 4)                                     # courtyards 1 mm apart: no overlap, yet no finger fits
    assert [r["name"] for r in bad(B, cons({"C1": 5.2}, **GRIP))] == ["hand room of J1 +x"]
    assert not bad(B, cons({"C1": 2.0}, **GRIP))
    assert bad(B, cons({}, **GRIP))                            # unknown height counts as tall
    assert not bad(board(tmp_path, 8), cons({"C1": 5.2}, **GRIP))


def test_room_turns_with_the_connector_and_binds_the_placer(tmp_path):
    B = board(tmp_path, 4, angle=90)                           # footprint +x points to board -y
    c = cons({"C1": 5.2}, **GRIP)
    assert bad(B, c)
    assert any(n == "hand room of J1 +x" for n, _ in IT.Zones(B, c).for_ref("C1"))


def test_side_entry_needs_the_way_out(tmp_path):
    kw = dict(court=(-1, -2, 5, 2))
    B = load(tmp_path, conn("J1", 50, 40, "Plug_Horizontal", **kw) + cap("C1", 60, 40, "A"))
    assert "plug room of J1" in [r["name"] for r in bad(B, cons(J1={"travel_mm": 10}))]
    assert not [r for r in bad(B, cons(J1={"travel_mm": 3})) if "J1" in r["name"] and "room" in r["name"]]


def test_two_plugs_may_not_need_the_same_room(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical") + conn("J2", 55, 40, "Hdr_Vertical"))
    wide = {"housing": [-3, -2, 3, 2]}
    assert any("/" in r["name"] for r in bad(B, cons(**{"J*": wide})))
    assert not bad(B, cons(**{"J*": {}}))


def test_connector_without_an_entry_fails_only_when_the_table_exists(tmp_path):
    B = board(tmp_path, 8)
    assert [r["name"] for r in bad(B, cons({"C1": 1.0}, J9={}))] == ["J1 plug room"]
    assert not bad(B, cons({"C1": 1.0}, J1={"none": "never unplugged"}))
    assert not bad(B, {"intent": {}})
