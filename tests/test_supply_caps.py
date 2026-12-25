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
