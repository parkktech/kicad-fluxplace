"""SUPPORT_MAP and SUPPLY_NO_CAP: capacitor rows that cannot hold and chips left without a capacitor."""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
from test_intent import cap, load
from fluxplace import placechecks as PCK
import pcbgen as g


def chip(ref, x, y, net, n=5, other=14):
    pads = [g.pad(str(i + 1), -4 + 0.5 * i, -2, net, 0.25, 0.6) for i in range(n)]
    pads += [g.pad(str(n + i + 1), -4 + 0.5 * i, 2, f"{ref}_{i}", 0.25, 0.6) for i in range(other)]
    return g.fp(ref, x, y, pads, name="QFN", court=(-5, -3, 5, 3))


def codes(B, sup):
    return [(f["code"], f["level"]) for f in PCK.supply_caps(B, {"power": {"+3V3": {"support": sup}}})]


def test_wrong_pin_is_not_dropped_silently(tmp_path):
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + cap("C1", 40, 34, "+3V3"))
    assert codes(B, {"C1": "U1.2"}) == []
    assert ("SUPPORT_MAP", "FAIL") in codes(B, {"C1": "U1.9"})
    assert ("SUPPORT_MAP", "FAIL") in codes(B, {"C7": "U1.2"})


def test_chip_without_its_own_capacitor(tmp_path):
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + chip("U2", 70, 40, "+3V3", n=1) + cap("C1", 70, 34, "+3V3"))
    assert ("SUPPLY_NO_CAP", "FAIL") in codes(B, {"C1": "U2.1"})
    assert codes(B, {"C1": "U1.1"}) == []


def test_the_ready_gate_runs_both_checks(tmp_path):
    from fluxplace import preroute as PR
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + chip("U2", 70, 40, "+3V3", n=1) + cap("C1", 70, 34, "+3V3"))
    r = PR.run(B, {"power": {"+3V3": {"support": {"C1": "U2.1", "C7": "U1.2"}}}}, None, escape=False)
    got = {f["code"] for f in (r[0] if isinstance(r, tuple) else r)}
    assert {"SUPPORT_MAP", "SUPPLY_NO_CAP"} <= got


def test_the_message_tells_a_capacitor_given_away_from_one_that_is_not_drawn(tmp_path):
    two = chip("U1", 40, 40, "+3V3") + chip("U2", 70, 40, "+3V3", n=1)
    msg = lambda B, sup: next(f["msg"] for f in PCK.supply_caps(B, {"power": {"+3V3": {"support": sup}}}) if f["code"] == "SUPPLY_NO_CAP")
    given = msg(load(tmp_path, two + cap("C1", 70, 34, "+3V3")), {"C1": "U2.1"})
    assert "C1 (U2.1)" in given and "no capacitor on that rail" not in given
    none = msg(load(tmp_path, two), {})
    assert "the netlist has no capacitor on that rail" in none


def test_a_planned_supply_needs_a_source_on_the_board(tmp_path):
    coil = g.fp("L1", 20, 40, [g.pad("1", -2, 0, "SW", 1.5, 1.5), g.pad("2", 2, 0, "+3V3", 1.5, 1.5)], name="L", court=(-3, -2, 3, 2))
    rail = {"pour": True, "max_current_ma": 9000}
    on = {"flow": {"autoroute": {"enable": True, "supplies": True}}}
    said = lambda B, cons: [f["msg"] for f in PCK.supply_sources(B, cons) if (f["code"], f["level"]) == ("SUPPLY_NO_SOURCE", "FAIL")]
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + coil)
    assert len(said(B, {"power": {"+3V3": rail}, **on})) == 1 and "L1" in said(B, {"power": {"+3V3": rail}, **on})[0]
    assert said(B, {"power": {"+3V3": {**rail, "source": "L1"}}, **on}) == []
    assert "J9 has no pad" in said(B, {"power": {"+3V3": {**rail, "source": "J9"}}, **on})[0]
    assert said(B, {"power": {"+3V3": {**rail, "max_current_ma": 100}}, **on}) == []      # not one the planner lays
    assert said(B, {"power": {"+3V3": rail}}) == []                                        # planner off
    # a small helper transistor named as the source of a supply that a large one carries
    fet = lambda ref, x, w: g.fp(ref, x, 40, [g.pad("1", -2, 0, "VIN", w, 1.0), g.pad("2", 2, 0, "+3V3", w, 1.0)], name="Q", court=(-3, -2, 3, 2))
    small = lambda B, src: [f["refs"] for f in PCK.supply_sources(B, {"power": {"+3V3": {**rail, "source": src}}, **on}) if f["code"] == "SUPPLY_SOURCE_SMALL"]
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + fet("Q1", 20, 1.0) + fet("Q2", 60, 5.0))
    assert small(B, "Q1") == [["Q1", "Q2"]] and small(B, "Q2") == []
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + fet("Q1", 20, 1.0) + fet("Q2", 60, 2.0))
    assert small(B, "Q1") == []                                                            # nothing clearly larger to name instead
    B = load(tmp_path, chip("U1", 40, 40, "+3V3"))
    assert "not placed yet" in said(B, {"power": {"+3V3": rail}, **on})[0]


def test_a_bulk_capacitor_no_row_names_is_reported(tmp_path):
    B = load(tmp_path, chip("U1", 40, 40, "+3V3") + "".join(cap(r, x, 60, "+3V3") for r, x in (("C1", 40), ("C2", 90), ("C3", 95))))
    for r, v in (("C1", "100uF"), ("C2", "100uF"), ("C3", "100nF")):
        B["parts"][r]["value"] = v
    rail = {"pour": True, "max_current_ma": 9000}
    def lone(sup, ma=9000, near=()):
        cons = {"power": {"+3V3": {**rail, "max_current_ma": ma, "support": sup}}, "intent": {"near": list(near)}}
        return [(f["level"], f["refs"]) for f in PCK.supply_caps(B, cons) if f["code"] == "BULK_NO_OWNER"]
    assert lone({"C1": "U1.1"}) == [("WARN", ["C2"])]                    # not the 100 nF one
    assert lone({"C1": "U1.1", "C2": "U1.2"}) == []
    assert lone({"C1": "U1.1"}, near=[{"refs": ["C2"], "to": "U1", "max_mm": 15}]) == []
    assert lone({"C1": "U1.1"}, ma=100) == [] and lone({}) == []         # not a planned supply / no table on that rail
