"""[intent.mate]: a plug needs the room of its mated housing, finger room at its latch and the way out (connectors.mate_rooms)."""
import math, os, sys
import pytest
sys.path.insert(0, os.path.dirname(__file__))
from test_intent import cap, conn, load, rows
import pcbgen as g
from fluxplace import connectors as CN, intent as IT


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
    assert "way out of J1" in [r["name"] for r in bad(B, cons(J1={"travel_mm": 10}))]
    assert not [r for r in bad(B, cons(J1={"travel_mm": 3})) if "J1" in r["name"] and ("room" in r["name"] or "way" in r["name"])]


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


# ---- each case below was a deliberate fault that the first tests did not notice
def names(B, c):
    return [r["name"] for r in bad(B, c) if not r["name"].startswith("connector ")]


def test_side_entry_keeps_the_housing_and_the_way_out_free(tmp_path):
    hdr = conn("J1", 50, 40, "Plug_Horizontal", court=(-3, -2, 3, 2))
    c = {"housing": [-1, -5, 9, 5], "travel_mm": 6, "grip_mm": {"+y": 3}}
    con = cons(J1=c) | {}
    con["intent"]["connectors"] = {"J1": {"entry": "side", "opening": "+x"}}
    assert names(load(tmp_path, hdr + cap("C1", 55, 43, "A")), con) == ["plug room of J1"]                 # inside the housing
    assert names(load(tmp_path, hdr + cap("C1", 62, 40, "A")), con) == ["way out of J1"]
    assert names(load(tmp_path, hdr + cap("C1", 55, 46.5, "A")), con) == ["hand room of J1 +y"]            # beside the plug
    assert not names(load(tmp_path, hdr + cap("C1", 62, 46.5, "A")), con)                                  # beside the way out: no hand there
    con["intent"]["connectors"]["J1"]["opening"] = "-x"
    assert names(load(tmp_path, hdr + cap("C1", 45, 40, "A")), con) == ["way out of J1"]
    for key, x, y in (("+y", 54, 48), ("-y", 54, 32)):
        con["intent"]["connectors"]["J1"]["opening"] = key
        con["intent"]["mate"]["J1"] = dict(c, grip_mm={})
        assert names(load(tmp_path, hdr + cap("C1", x, y, "A")), con) == ["way out of J1"]


def _lib(x, y, angle, back):
    """board offset of a library point: KiCad mirrors y on the back, then rotates (measured against pcbnew, 8 poses)."""
    a, y = math.radians(angle), -y if back else y
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_a_lopsided_housing_is_mirrored_on_the_back(tmp_path, angle, back):
    m = {"housing": [-1, -1, 1, 8], "grip_mm": {"+y": 4}, "grip_above_mm": 3}
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical", angle=angle, side="B" if back else "F"))
    p = B["parts"]["J1"]
    rooms = {r["name"]: CN.world_box(p, r["box"]) for r in CN.mate_rooms(B, cons(J1=m))[0]}
    for name, (x, y) in (("plug room of J1", (0, 5)), ("hand room of J1 +y", (0, 10))):
        dx, dy = _lib(x, y, angle, back)
        x0, y0, x1, y1 = rooms[name]
        assert x0 < 50 + dx < x1 and y0 < 40 + dy < y1
        assert not (x0 < 50 - dx < x1 and y0 < 40 - dy < y1)
    assert {s for r in CN.mate_rooms(B, cons(J1=m))[0] for s in r["sides"]} == {"B" if back else "F"}


def test_heights_allow_and_footprint_names(tmp_path):
    B = board(tmp_path, 1.5)
    h = {"C1": 2.0}
    assert "plug room of J1" in names(B, cons(h, J1={}))
    assert not names(B, cons(h, J1={"above_mm": 2.5})) and names(B, cons(h, J1={"above_mm": 1.5}))
    assert not names(B, cons(h, J1={"allow": ["C*"]}))
    assert "plug room of J1" in names(B, cons(h, **{"Hdr_*": {}}))                 # key = footprint name
    far = board(tmp_path, 4)
    g = {"housing": [-2, -2, 2, 2], "above_mm": 0.0, "grip_mm": {"+x": 4}}
    assert names(far, cons(h, J1=g)) and not names(far, cons(h, J1=dict(g, grip_above_mm=2.5)))
    assert names(far, cons(h, J1=dict(g, above_mm=5.0, grip_above_mm=1.0))) == ["hand room of J1 +x"]


def test_default_room_is_the_turned_courtyard(tmp_path):
    kw = dict(court=(-1, -4, 1, 4))
    at = lambda x, y: names(load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical", angle=90, **kw) + cap("C1", x, y, "A")), cons(J1={}))
    assert at(53, 40) == ["plug room of J1"] and not at(50, 43)


def test_screws_count_and_card_sockets_need_no_entry(tmp_path):
    mh = g.fp("MH1", 54, 40, [g.pad("1", 0, 0, "GND", 3, 3, typ="tht")], name="MountingHole", court=(-1.5, -1.5, 1.5, 1.5))
    assert names(load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical") + mh), cons(**GRIP)) == ["hand room of J1 +x"]
    B = load(tmp_path, conn("J1", 50, 40, "M.2_Socket"))
    assert CN.classify(B, "J1", {}, {})["entry"] != "card" or not names(B, cons(J9={}))


def test_when_two_plugs_clash(tmp_path):
    w = {"housing": [-3, -2, 3, 2]}
    two = lambda **k: load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical") + conn("J2", 57, 40, "Hdr_Vertical", **k))
    clash = lambda B, **m: any("/" in n for n in names(B, cons(**m)))
    assert not clash(two(), J1=w, J2=w)
    grip = dict(w, grip_mm={"+x": 2, "-x": 2}, grip_above_mm=9)
    assert clash(two(), J1=grip, J2=w)                                              # a hand against a plug
    assert not clash(two(side="B"), J1=grip, J2=w)                              # other side of the board
    assert not clash(two(), J1=dict(grip, allow=["J2"]), J2=w)
    half = {"housing": [-2, -2, 2, 2], "grip_above_mm": 9}
    assert not clash(two(), J1=dict(half, grip_mm={"+x": 2}), J2=dict(half, grip_mm={"-x": 2}))      # hand against hand: one after the other


@pytest.mark.parametrize("m", [{"housng": [0, 0, 1, 1]}, {"housing": [0, 0, 1]}, {"housing": [1, 0, 0, 1]}, {"grip_mm": 4}, {"grip_mm": {"left": 4}},
                               {"grip_mm": {"+x": -1}}, {"travel_mm": -3}, {"above_mm": "2"}])
def test_an_entry_that_cannot_be_read_stops(tmp_path, m):
    with pytest.raises(SystemExit, match="intent.mate"):
        CN.mate_rooms(board(tmp_path, 8), cons(J1=m))


def test_unused_entry_and_unknown_entry_direction_are_reported(tmp_path):
    B = board(tmp_path, 8)
    assert [r["name"] for r in rows(B, cons({"C1": 1.0}, J1={}, J77={})) if r["met"] is False] == ["[intent.mate] J77"]
    row = dict(CN.classify(B, "J1", {}, {}), entry="unknown", key=None)
    assert CN.mate_rooms(B, cons(J1={}), rows=[row])[1] == ["J1"]


@pytest.mark.parametrize("side", ["+y", "-y", "+x"])
def test_declared_opening_and_housing_share_one_convention_on_both_sides(tmp_path, side):
    """the way out leaves the housing on the side the library drawing names, whichever way the part is turned over."""
    box = {"+y": [-2, 0, 2, 6], "-y": [-2, -6, 2, 0], "+x": [0, -2, 6, 2]}[side]
    for back in (False, True):
        B = load(tmp_path, conn("J1", 50, 40, "Plug_Horizontal", **({"side": "B"} if back else {})))
        c = cons(J1={"housing": box, "travel_mm": 5})
        c["intent"]["connectors"] = {"J1": {"entry": "side", "opening": side}}
        reg = {r["name"]: r["box"] for r in CN.mate_rooms(B, c)[0]}
        h, w = reg["plug room of J1"], reg["way out of J1"]
        i = "xy".index(side[1])
        assert (w[i] + w[i + 2]) * (h[i] + h[i + 2]) > 0, (side, back)              # both on one side of the pads


def test_an_unknown_key_beside_none_stops_and_a_header_named_h1_is_no_screw(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical"))
    with pytest.raises(SystemExit):
        CN.mate_rooms(B, cons(J1={"none": True, "grp_mm": 1}))
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical") + conn("H1", 54, 40, "PinHeader_Vertical"))
    low = cons({"H1": 2.0}, J1={"grip_mm": {"+x": 4.0}, "grip_above_mm": 3.0}, H1={"none": True})
    assert not [r for r in bad(B, low) if r["name"].startswith("hand room of J1")]


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize("angle", [0, 90, 180])
def test_every_reader_of_a_declared_side_turns_it_the_same_way(tmp_path, angle, back):
    """[intent.connectors] opening, [placement.connectors] opening and [[intent.edge]] front name one side of the library drawing."""
    from fluxplace import placechecks as PCK
    B = load(tmp_path, conn("J1", 50, 40, "Plug_Horizontal", angle=angle, side="B" if back else "F"))
    want = tuple(round(v, 6) for v in _lib(0, 1, angle, back))
    c = {"intent": {"connectors": {"J1": {"entry": "side", "opening": "+y"}}}, "placement": {"connectors": {"J1": {"opening": "+y"}}}}
    got = [CN.classify(B, "J1", c)["opening"], PCK.opening(B, "J1", c)[0], IT.front_vec(B, {}, "J1", {"front": "+y"})]
    assert [pytest.approx(want, abs=1e-6)] * 3 == [tuple(g) for g in got]


def test_a_grip_without_its_own_height_uses_the_height_of_the_housing(tmp_path):
    B = board(tmp_path, 4)
    r = {x["name"]: x["max_h"] for x in CN.mate_rooms(B, cons(J1={"above_mm": 2.5, "grip_mm": {"+x": 4.0}}))[0]}
    assert r["hand room of J1 +x"] == r["plug room of J1"] == 2.5


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_the_default_room_of_a_lopsided_courtyard_turns_with_the_part(tmp_path, angle):
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical", court=(-1, -2, 5, 3), angle=angle))
    p = B["parts"]["J1"]
    r = [x for x in CN.mate_rooms(B, cons(J1={"above_mm": 0}))[0] if x["name"] == "plug room of J1"][0]
    assert CN.world_box(p, r["box"]) == pytest.approx(tuple(p["court"]), abs=1e-6)


def _drafted(B):
    from fluxplace import intentdraft as ID
    import tomllib
    return tomllib.loads("\n".join(l[3:] if l.startswith("#? ") else l for l in ID.draft(B, {})[0].splitlines()))["intent"]["edge"]


@pytest.mark.parametrize("back", [False, True])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
@pytest.mark.parametrize("court", [(-2, -2, 2, 7), (-2, -7, 2, 2), (-2, -2, 7, 2), (-7, -2, 2, 2)])
def test_a_drafted_front_reads_back_to_the_same_side(tmp_path, court, angle, back):
    """what `intent-draft` writes, `front_vec` reads: a connector by its courtyard, an antenna module by its own keep-out area."""
    side = "B" if back else "F"
    B = load(tmp_path, conn("J1", 50, 40, "Plug_Horizontal", court=court, angle=angle, side=side))
    want = CN.classify(B, "J1", {})["opening"]
    e = [x for x in _drafted(B) if x["refs"] == ["J1"]][0]
    assert want and IT.front_vec(B, {}, "J1", e) == pytest.approx(want)
    B = load(tmp_path, conn("U1", 50, 40, "RF_Module", angle=angle, side=side), name="u.kicad_pcb")
    cx, cy = (court[0] + court[2]) * 1.0, (court[1] + court[3]) * 1.0
    B["zones"].append({"owner": "U1", "keepout": True, "pts": [(50 + cx + a, 40 + cy + b) for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))]})
    want = IT.front_vec(B, {}, "U1")
    from fluxplace import intentdraft as ID, clusters as CL, netclass as NC
    e = [x for x in _drafted(B) if x["refs"] == ["U1"]][0]
    assert want and IT.front_vec(B, {}, "U1", e) == pytest.approx(want)


def test_a_connector_rows_own_front_is_not_turned_twice(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, "Plug_Horizontal", court=(-2, -2, 2, 7), side="B"))
    row = [e for e in IT.items(B, {})["edge"] if e["refs"] == ["J1"]][0]
    assert IT.front_vec(B, {}, "J1", row) == pytest.approx(CN.classify(B, "J1", {})["opening"])


def test_a_side_entry_without_a_direction_is_reported(tmp_path):
    B = load(tmp_path, conn("J1", 50, 40, "Hdr_Vertical"))
    c = cons(J1={})
    c["intent"]["connectors"] = {"J1": {"entry": "side"}}
    assert CN.classify(B, "J1", c)["key"] is None
    assert CN.mate_rooms(B, c)[1] == ["J1"]
    assert [r["name"] for r in bad(B, c) if "J1" in str(r)]
