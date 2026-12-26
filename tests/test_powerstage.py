"""STAGE_PART_FAR: the parts that switch a power transistor stand beside it."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import powerstage as PS, preroute as PR, routediag as RD
import pcbgen as g


def fet(ref, x, y, gate, drain, source):
    return g.fp(ref, x, y, [g.pad("1", -2.3, 5, gate, 1.4, 2.0), g.pad("2", 0, 0, drain, 5.8, 6.4), g.pad("3", 2.3, 5, source, 1.4, 2.0)])


def big(ref, x, y, n1, n2):
    return g.fp(ref, x, y, [g.pad("1", -2.5, 0, n1, 1.5, 3.0), g.pad("2", 2.5, 0, n2, 1.5, 3.0)])


def stage(tmp_path, rg=(24, 22), drv=(20, 25), shunt=(36, 32), diode=(30, 12), sense=(90, 70)):
    b = fet("Q1", 30, 20, "GATE1", "OUT1", "SRC1")
    b += g.two("R1", *rg, "DRV1", "GATE1") + g.two("R2", 27, 29, "GATE1", "GND")
    b += g.ic("U1", *drv, ["VCC", "IN1", "GND", "DRV1", "GND", "VCC"])
    b += big("R3", *shunt, "SRC1", "GND") + big("D1", *diode, "OUT1", "VLOAD")
    b += g.two("R4", *sense, "OUT1", "SENSE1")                       # a small sense resistor on the output may stand at its amplifier
    b += g.two("R5", 80, 70, "VCC", "IN1") + fet("Q9", 80, 20, "GATE9", "OUT9", "GND")
    return RD.load(g.board(tmp_path, b))


def far(B):
    return {(x["refs"][0], x["refs"][1]) if x["refs"][1].startswith("Q") else tuple(reversed(x["refs"]))
            for x in PR.stage_far(B, PR.NC.classify(B)) if x["level"] == "FAIL"}


def test_a_stage_that_stands_together_is_no_fault(tmp_path):
    B = stage(tmp_path)
    assert {(r["ref"], r["to"], r["role"]) for r in PS.rows(B)} == {
        ("R1", "Q1", "gate"), ("R2", "Q1", "gate"), ("U1", "Q1", "driver"), ("R3", "Q1", "shunt"), ("D1", "Q1", "diode")}
    assert far(B) == set()


def test_driver_shunt_and_diode_across_the_board_fail(tmp_path):
    B = stage(tmp_path, rg=(78, 45), drv=(75, 45), shunt=(70, 70), diode=(90, 60))
    assert {tuple(sorted(x)) for x in far(B)} == {("Q1", "R1"), ("Q1", "U1"), ("Q1", "R3"), ("D1", "Q1")}
