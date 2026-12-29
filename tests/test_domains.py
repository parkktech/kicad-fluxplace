"""One small complete board per kind of design, as good and with one planted defect: simple digital, RF, high current, high speed (an analog
stage runs end to end in test_blockflow).  A check of one domain must not ask anything of the others."""
import pytest

pytest.importorskip("pcbnew")
import boardmake as M
from fluxplace import review as R

H = lambda n: ("Connector_PinHeader_2.54mm", f"PinHeader_1x{n:02d}_P2.54mm_Vertical")
COAX = ("Connector_Coaxial", "U.FL_Hirose_U.FL-R-SMT-1_Vertical")
R0603 = ("Resistor_SMD", "R_0603_1608Metric")
STACK = {"stackup": {"profile": "generic-4l-1.6", "planes": ["In1.Cu", "In2.Cu"]}}


def make(tmp_path, parts, nets, pos, size=(50, 30)):
    comps = [{"ref": r, "value": "FIXTURE", "mpn": "FIXTURE", "lib": f[0], "fp": f[1]} for r, f in parts.items()]
    spec = {"components": comps, "nets": {n: [list(p) for p in v] for n, v in nets.items()}}
    return M.make(str(tmp_path / "b.kicad_pcb"), spec, pos, size), spec


def fails(path, spec, cons):
    """Review FAIL codes about the design itself; part data (datasheet, maker, stock) is not given in a fixture."""
    data = ("MPN_", "DATASHEET_", "PART_", "SOURCING_", "LANDPATTERN_", "BOM_", "FP_")
    got = R.run(R.facts_from_board(path), spec=spec, cons=cons)
    assert not [f["msg"] for f in got if f["code"] == "UNROUTED_UNAVAILABLE"]                 # the open-connection check itself ran
    return {f["code"]: f for f in got if f["level"] == "FAIL" and not f["code"].startswith(data)}


def digital(tmp_path, done=True):
    p, s = make(tmp_path, {"J1": H(4), "J2": H(4)}, {"GND": [("J1", "1"), ("J2", "1")], **{f"D{i}": [("J1", str(i + 1)), ("J2", str(i + 1))] for i in (1, 2, 3)}},
                {"J1": (10, 10, 0), "J2": (40, 10, 0)})
    a, b = M.pads(p, "J1"), M.pads(p, "J2")
    M.track(p, *[(f"D{i}", "F.Cu", 0.2, [a[str(i + 1)], b[str(i + 1)]]) for i in ((1, 2, 3) if done else (1, 2))])
    return p, s


def test_simple_digital_needs_no_declarations(tmp_path):
    p, s = digital(tmp_path)
    assert fails(p, s, {}) == {}                                       # no environment, rail, impedance or approval is demanded of it
    p, s = digital(tmp_path, done=False)
    assert any("D3" in str(f) for f in fails(p, s, {}).values())


def test_rf_line_width_against_its_impedance(tmp_path):
    cons = {**STACK, "rf": {"nets": ["ANT"], "impedance": 50}}
    nets = {"ANT": [("J1", "1"), ("J2", "1")], "GND": [("J1", "2"), ("J2", "2")]}
    got = {}
    for w in (0.12, 0.2, 0.25, 0.3, 0.35, 0.4, 0.9):
        p, s = make(tmp_path, {"J1": COAX, "J2": COAX}, nets, {"J1": (10, 15, 0), "J2": (40, 15, 180)})
        M.track(p, ("ANT", "F.Cu", w, [M.pads(p, "J1")["1"], M.pads(p, "J2")["1"]]))
        got[w] = sorted(c for c in fails(p, s, cons) if c.startswith("RF_"))
    assert got[0.12] and got[0.9] and any(not got[w] for w in (0.2, 0.25, 0.3, 0.35, 0.4)), got


def test_high_current_rail_width(tmp_path):
    cons = {"power": {"VIN": {"max_current_ma": 6000, "nominal_v": 12}}}
    nets = {"VIN": [("J1", "1"), ("J2", "1")], "GND": [("J1", "2"), ("J2", "2")]}
    res = {}
    for w in (0.3, 6.0):
        p, s = make(tmp_path, {"J1": H(2), "J2": H(2)}, nets, {"J1": (10, 8, 0), "J2": (40, 8, 0)})
        a, b = M.pads(p, "J1")["1"], M.pads(p, "J2")["1"]
        M.track(p, ("VIN", "F.Cu", w, [a, (a[0], a[1] - (2.5 if w > 1 else 0)), (b[0], b[1] - (2.5 if w > 1 else 0)), b]))
        res[w] = fails(p, s, cons)
    assert "POWER_WIDTH" in res[0.3] and "POWER_WIDTH" not in res[6.0], res


def test_high_speed_pair_skew(tmp_path):
    cons = {**STACK, "pairs": {"LINK": {"nets": ["LINK_P", "LINK_N"], "impedance_diff": 100, "skew_mm": 0.5}}}
    nets = {"LINK_P": [("R1", "1"), ("R3", "1")], "LINK_N": [("R2", "1"), ("R4", "1")], "GND": [("R1", "2"), ("R2", "2"), ("R3", "2"), ("R4", "2")]}
    pos = {"R1": (10, 12, 180), "R2": (10, 14, 180), "R3": (40, 12, 0), "R4": (40, 14, 0)}
    res = {}
    for bump in (0.0, 4.0):
        p, s = make(tmp_path, {r: R0603 for r in pos}, nets, pos)
        q = {r: M.pads(p, r)["1"] for r in pos}
        leg = lambda a, b, y, up: [a, (a[0] + 1.5, y), (20, y), (20, y - up), (24, y - up), (24, y), (b[0] - 1.5, y), b] if up else [a, (a[0] + 1.5, y), (b[0] - 1.5, y), b]
        M.track(p, ("LINK_P", "F.Cu", 0.2, leg(q["R1"], q["R3"], 12.83, bump)), ("LINK_N", "F.Cu", 0.2, leg(q["R2"], q["R4"], 13.17, 0)))
        res[bump] = fails(p, s, cons)
    assert "PAIR_SKEW" in res[4.0] and "PAIR_SKEW" not in res[0.0], res


def test_the_two_halves_of_a_pair_with_series_parts_are_added_up(tmp_path):
    """Two halves of 0.8 mm each pass a limit of 1 mm, the whole way is 1.6 mm uneven. The leg goes on through the pads of the part:
    behind the capacitors the names are crossed here, so equal names would be the wrong way round."""
    cons = {**STACK, "pairs": {f: {"nets": [f + "_P", f + "_N"], "skew_mm": 1.0} for f in ("LINKA", "LINKB")}}
    nets = {"LINKA_P": [("R1", "1"), ("C1", "1")], "LINKA_N": [("R2", "1"), ("C2", "1")], "LINKB_N": [("C1", "2"), ("R3", "1")], "LINKB_P": [("C2", "2"), ("R4", "1")],
            "GND": [(r, "2") for r in ("R1", "R2", "R3", "R4")]}
    pos = {"R1": (6, 12, 180), "R2": (6, 16, 180), "C1": (25, 12, 0), "C2": (25, 16, 0), "R3": (44, 12, 0), "R4": (44, 16, 0)}

    def leg(p, net, a, b, up):
        (a, n), (b, m) = a, b
        a, b, x = M.pads(p, a)[n], M.pads(p, b)[m], (M.pads(p, a)[n][0] + M.pads(p, b)[m][0]) / 2
        return net, "F.Cu", 0.2, [a, (x, a[1]), (x, a[1] - up), (x + 2, a[1] - up), (x + 2, a[1]), b] if up else [a, b]
    res = {}
    for name, second in (("same", "LINKB_N"), ("other", "LINKB_P"), ("open", None)):
        p, s = make(tmp_path, {r: R0603 for r in pos}, nets, pos)
        lay = [("LINKA_P", ("R1", "1"), ("C1", "1"), 0.4), ("LINKA_N", ("R2", "1"), ("C2", "1"), 0),
               ("LINKB_N", ("C1", "2"), ("R3", "1"), 0.4 * (second == "LINKB_N")), ("LINKB_P", ("C2", "2"), ("R4", "1"), 0.4 * (second == "LINKB_P"))]
        M.track(p, *(leg(p, *q) for q in (lay if second else lay[:3])))
        got = R.run(R.facts_from_board(p), spec=s, cons=cons)
        res[name] = [(f["level"], f["code"], f["msg"]) for f in got if f["code"] in ("PAIR_SKEW", "PAIR_UNMEASURED")]
    assert len(res["same"]) == 1 and res["same"][0][:2] == ("FAIL", "PAIR_SKEW"), res
    assert all(t in res["same"][0][2] for t in ("skew 1.60 mm > 1 mm", "C2/C1", "LINKA_N/LINKA_P -0.80", "LINKB_N/LINKB_P -0.80")), res
    assert res["other"] == [] and [q[:2] for q in res["open"]] == [("FAIL", "PAIR_UNMEASURED")] and "LINKB_N/LINKB_P open" in res["open"][0][2], res
