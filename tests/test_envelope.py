"""The enclosure in three dimensions: a lever that meets the lid fails although the flat board passes."""
import json

import pcbgen as g
import pytest

import cli
from fluxplace import constraints as C, envelope as EN, floorplan as FP, routediag as RD

PINS = [g.pad(str(i), i * 2 - 6, 0, f"N{i}") for i in range(1, 5)]


def env(extent, z):
    return {"extent": extent, "z": z, "source": "fixture drawing"}


def enclosure(lever=(8, 20), lid=30.0, **kw):
    e = {"inner_height_mm": lid, "board_bottom_mm": 6.0, "board_thickness_mm": 1.6, "source": "fixture",
         "connector": {"J1": {"body": env([-8, -4, 8, 4], [0, 12]), "mated": env([-8, -20, 8, 4], [0, 14]), "lever": env([-9, -12, 9, 6], list(lever))}}}
    e.update(kw)
    return {"enclosure": e, "placement": {"heights": {"R*": 1.0}}}


def board(tmp_path, side="F", angle=0.0, extra=""):
    return g.board(tmp_path, g.fp("J1", 30, 30, PINS, court=(-8, -4, 8, 4), side=side, angle=angle) + g.two("R1", 80, 60, "N1", "N2", court=(-1, -.5, 1, .5)) + extra)


def codes(path, cons):
    return [(x["code"], x["msg"]) for x in EN.findings(RD.load(path), cons)]


def test_lever_meets_the_lid_while_the_flat_checks_pass(tmp_path):
    p = board(tmp_path)
    B = RD.load(p)
    assert FP.check(B, enclosure())[0] == [] and EN.verdict([]) == "fits"
    f, _rows = FP.check(B, enclosure(lever=(8, 23)))
    assert [(x["level"], x["code"]) for x in f] == [("FAIL", "ENVELOPE_COLLISION")] and "J1 lever reaches 30.60 mm, the lid is at 30.00" in f[0]["msg"]
    assert FP.check(B, {"placement": {"heights": {"R*": 1.0}}})[0] == []


def test_commands_exit_1_and_the_map_carries_it(tmp_path, capsys):
    p = board(tmp_path)
    toml = tmp_path / "c.toml"
    toml.write_text("""[enclosure]
inner_height_mm = 30.0
board_bottom_mm = 6.0
board_thickness_mm = 1.6
source = "fixture"
[enclosure.connector.J1]
body = {extent = [-8, -4, 8, 4], z = [0, 12], source = "fixture"}
mated = {extent = [-8, -20, 8, 4], z = [0, 14], source = "fixture"}
lever = {extent = [-9, -12, 9, 6], z = [8, 23], source = "fixture"}
[placement.heights]
"R*" = 1.0
""")
    assert C.unregistered_coords(C.load(str(toml))) == []
    for cmd in ("floorplan-check", "anchor-check"):
        with pytest.raises(SystemExit) as e:
            cli.main([cmd, p, "--constraints", str(toml)])
        assert e.value.code == 1 and "ENVELOPE_COLLISION" in capsys.readouterr().out
    cli.main(["map", p, "--constraints", str(toml), "--out", str(tmp_path / "m.json")])
    m = json.load(open(tmp_path / "m.json"))
    assert m["board"]["enclosure"]["verdict"] == "collision" and len(m["board"]["enclosure"]["envelopes"]) == 3


def test_unknown_geometry_is_never_a_pass(tmp_path):
    p = board(tmp_path, extra=g.fp("U9", 60, 20, [g.pad("1", 0, 0, "N1")], court=(-3, -3, 3, 3)))
    got = codes(p, enclosure())
    assert [c for c, _ in got] == ["ENVELOPE_UNKNOWN"] and "height unknown for 1 part(s) (U9)" in got[0][1]
    p = board(tmp_path)
    c = enclosure(require=["body", "lever"])
    j1 = c["enclosure"]["connector"]["J1"]
    del j1["lever"]
    assert codes(p, c) == [("ENVELOPE_UNKNOWN", "J1: lever envelope not given")]
    j1["lever"] = "none"
    assert codes(p, c) == []
    j1["mated"].pop("source")
    assert codes(p, c) == []                                                    # a source is asked for only when the project says so
    c["enclosure"]["require_source"] = True
    assert codes(p, c) == [("ENVELOPE_UNKNOWN", "J1: mated envelope has no source")]
    j1["mated"] = {"extent": [0, 0, 1], "z": [0, 1], "source": "fixture"}
    assert codes(p, c) == [("ENVELOPE_UNKNOWN", "J1: mated envelope needs extent and z")]
    assert "inner_height_mm not given" in codes(p, enclosure(lid=None))[0][1]
    c = enclosure(connector={}, zone=[], cover="connectors")
    assert "no envelope declared for connector(s) J1" in codes(p, c)[0][1]
    f = EN.findings(RD.load(p), enclosure(connector={}, zone=[], cover="connectors", unknown="WARN"))
    assert [x["level"] for x in f] == ["WARN"] and EN.verdict(f) == "unknown"    # a lower level still never reads as "fits"


def test_any_part_any_envelope_clearance_and_passage(tmp_path):
    p = board(tmp_path)
    sink = {"R1": {"body": {"extent": [-1, -1, 1, 1], "z": [0, 2]}, "heatsink": {"extent": [-5, -5, 5, 5], "z": [2, 21]}}}
    c = enclosure(connector={}, part=sink)
    assert codes(p, c) == [("ENVELOPE_UNKNOWN", "height unknown for 1 part(s) (J1); give [placement.heights]")]
    c["placement"]["heights"]["J1"] = 5.0
    assert codes(p, c) == []
    c["enclosure"]["clearance_mm"] = 2.0                                         # 7.6 + 21 = 28.6, lid 30
    assert [m for _c, m in codes(p, c)] == ["R1 heatsink reaches 28.60 mm, the lid is at 30.00 mm with 2 mm clearance"]
    c["enclosure"]["clearance_mm"] = 0.0
    sink["R1"]["service"] = [{"extent": [-1, -1, 1, 1], "z": [0, 5]}, {"extent": [-1, -40, 1, -1], "z": [0, 5]}]       # straight, then out of the wall
    c["enclosure"]["zone"] = [{"name": "wall", "rect": [0, 30, 100, 33], "z": [0, 30]}]
    c["placement"]["heights"]["J1"] = 1.0
    hit = codes(p, c)
    assert ("ENVELOPE_COLLISION", "zone wall meets R1 service") in hit
    sink["R1"]["passes"] = ["wall"]
    assert not any("R1" in m for _c, m in codes(p, c))


def test_zone_neighbour_floor_and_rotation(tmp_path):
    boss = {"name": "boss", "rect": [20, 8, 26, 14], "z": [0, 30], "source": "fixture"}
    assert codes(board(tmp_path), enclosure(zone=[boss])) == [("ENVELOPE_COLLISION", "zone boss meets J1 mated")]
    assert codes(board(tmp_path, angle=180.0), enclosure(zone=[boss])) == []               # the plug now leaves the other way
    assert codes(board(tmp_path, side="B"), enclosure())[0][1].startswith("J1 body reaches 6.00 mm below")
    two = g.fp("J2", 50, 30, PINS, court=(-8, -4, 8, 4))
    c = enclosure()
    c["enclosure"]["connector"]["J2"] = {"body": env([-8, -4, 8, 4], [0, 12]), "mated": "none", "lever": env([-13, -12, 9, 6], [8, 20])}
    assert ("ENVELOPE_COLLISION", "J1 lever meets J2 lever") in codes(board(tmp_path, extra=two), c)


def test_floor_of_the_stack_with_no_parts(tmp_path):
    assert EN.active({"enclosure": {"inner_height_mm": 20}}) and not EN.active({"enclosure": {"max_size_mm": [1, 1]}}) and not EN.active({})


def test_size_limit_alone_stays_inert(tmp_path):
    assert EN.findings(RD.load(board(tmp_path)), {"enclosure": {"max_size_mm": [100, 80]}}) == []
