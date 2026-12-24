"""SUPPORT_PART_FAR grades by the source of its limit, and bulk is not handed to an IC whose datasheet asks for none (can1046: C406/C407,
the removed ISOW1044's 10 uF, were re-attributed to the new TCAN1046 at 48-50 mm and FAILed against the unverified 15 mm default)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import preroute as PR, clusters as CL, powerbudget as PB  # noqa: E402

UNV = "default 10/15 mm, unverified: path inductance at pour width below the ESL of a bulk part (a datasheet bulk_mm replaces it)"


def _row(ref, source, klass, role="bulk"):
    return {"ref": ref, "net": "+5V", "pad": "3", "cls": "rail", "role": role, "dist": 48.0, "limit": 15.0, "target": 10.0, "source": source,
            "klass": klass, "sure": True, "how": "bulk"}


def test_unverified_default_limit_warns_and_a_sourced_limit_fails(monkeypatch):
    cl = [{"ic": "U1", "supports": [_row("C1", UNV, "INF"), _row("C2", "datasheet fact bulk_mm of X (x.pdf#p9)", "REQ")]}]
    monkeypatch.setattr(CL, "build", lambda B, cons, spec: (cl, None))
    f = {x["refs"][0]: x for x in PR.support_far({}, None, None)}
    assert f["C1"]["level"] == "WARN" and "unverified" in f["C1"]["msg"]
    assert f["C2"]["level"] == "FAIL"


def test_ic_whose_facts_say_no_bulk_is_not_a_bulk_owner():
    spec = {"components": [{"ref": "U1", "mpn": "TCAN"}, {"ref": "U2", "mpn": "BUCK"}]}
    facts = {"TCAN": {"no_bulk": True}, "BUCK": {"bulk_mm": {"VIN": 4}}}
    assert PB.asks_no_bulk(spec, "U1", facts, {}) is True
    assert PB.asks_no_bulk(spec, "U2", facts, {}) is False
    assert PB.asks_no_bulk(spec, "U9", facts, {}) is False          # no facts: nothing is known, the default grading stands


def test_no_bulk_is_a_recordable_fact():
    from fluxplace import elec as EL
    assert "no_bulk" in EL.FACT_KEYS


def _divider_board(tmp_path, r_xy=(20, 20)):
    """a divider from the supply: its two chips stand beside it, a third chip only shares the supply, far away."""
    import pcbgen as G
    from fluxplace import routediag as RD
    nets = lambda s: [s, "+5V", "GND", "A", "B", "C"]      # noqa: E731
    return RD.load(G.board(tmp_path, G.ic("U1", 23, 20, ["DIV", "N1", "GND", "N2", "N3", "N4"], 1.0) + G.ic("U2", 23, 30, ["DIV", "M1", "GND", "M2", "M3", "M4"], 1.0)
                           + G.ic("U9", 80, 60, nets("X"), 1.0) + G.two("R1", *r_xy, "+5V", "DIV") + G.two("R2", 20, 24, "+5V", "GND")
                           + G.two("R3", 20, 40, "+5V", "GATE") + G.fp("Q1", 24, 40, [G.pad("1", 0, 0, "GATE", 0.6, 0.6), G.pad("2", 1, 0, "GND", 0.6, 0.6), G.pad("3", 2, 0, "D", 0.6, 0.6)])
                           + G.two("FB1", 40, 60, "+5V", "+3V3") + G.ic("U7", 50, 60, ["+3V3", "K1", "GND", "K2", "K3", "K4"], 1.0)))


CONS = {"power": {"+5V": {"nominal_v": 5.0, "max_current_ma": 100}, "+3V3": {"nominal_v": 3.3, "max_current_ma": 50}}}


def test_the_supply_never_names_the_chip_of_a_divider_a_load_or_a_gate_resistor(tmp_path):
    B = _divider_board(tmp_path)
    own, links = CL.ownership(B, None, CONS, None)
    assert own["R1"]["net"] == "DIV" and own["R1"]["ic"] in ("U1", "U2")           # was the far chip that only shares the supply
    assert "R2" not in own and "R3" not in own                                     # a load; the pull-up of a transistor
    assert "FB1" in links                                                          # a ferrite between two supplies stays a link between their chips
    assert not [x for x in PR.support_far(B, CONS, None) if x["level"] == "FAIL"]


def test_a_hard_near_rule_grades_its_part_and_a_missed_one_fails(tmp_path):
    import pcbgen as G
    from fluxplace import routediag as RD
    B = RD.load(G.board(tmp_path, G.ic("U1", 20, 20, ["S", "N1", "GND", "N2", "N3", "N4"], 1.0) + G.two("R1", 32, 20, "S", "OUT")))
    far = lambda c: [x for x in PR.support_far(B, c, None) if x["level"] == "FAIL"]      # noqa: E731
    assert len(far({})) == 1                                                        # the default limit
    near = lambda mm, hard=True: {"intent": {"near": [{"name": "k", "refs": ["R1"], "to": "U1", "max_mm": mm, "hard": hard}]}}      # noqa: E731
    assert far(near(20.0)) == []                                                    # its own hard rule is met: the default says nothing
    assert "near rule missed" in far(near(2.0))[0]["msg"]
    assert len(far(near(20.0, False))) == 1                                         # a soft wish does not replace the limit


def test_the_congestion_map_does_not_stop_the_engine_that_answers_it():
    rep = {"overflow": 3.0, "worst": [(1.0, 5, 5)], "overflow_cells": 1, "cells": 10, "cell_mm": 2.0, "layers": 2, "layer_names": []}
    assert PR.congestion_findings(rep, {})[0]["level"] == "FAIL"
    assert PR.congestion_findings(rep, {"flow": {"autoroute": {"enable": True}}})[0]["level"] == "WARN"


def test_a_large_power_tab_finds_its_via_site_beside_the_tab(tmp_path):
    import pcbgen as G
    from fluxplace import escres as ER, routediag as RD
    B = RD.load(G.board(tmp_path, G.fp("Q1", 30, 30, [G.pad("1", 0, 0, "+5V", 6.0, 6.0), G.pad("2", 6, 0, "S", 1.0, 1.0)])))
    r = ER.plan(B, CONS, None)
    assert r["needy"] == 1 and not r["unreserved"]                                  # 2.5 mm around the middle of the tab is all tab


def test_a_resistor_between_two_shared_supplies_is_graded_at_the_chip_beside_it(tmp_path):
    import pcbgen as G
    from fluxplace import routediag as RD
    n = lambda s, x: [s, x + "1", "GND", x + "2", x + "3", x + "4"]                    # noqa: E731
    B = RD.load(G.board(tmp_path, G.ic("U1", 23, 20, n("+2V5", "A"), 1.0) + G.ic("U2", 23, 30, n("+2V5", "B"), 1.0) + G.two("R1", 20, 20, "+5V", "+2V5")
                           + G.ic("U8", 80, 60, n("+5V", "C"), 1.0) + G.ic("U9", 80, 40, n("+5V", "D"), 1.0)))
    cons = {"power": {"+5V": {"nominal_v": 5.0, "max_current_ma": 100}, "+2V5": {"nominal_v": 2.5, "max_current_ma": 5}}}
    own, _ = CL.ownership(B, None, cons, None)
    assert own["R1"]["net"] == "+2V5"                                               # was +5V, the net of its first pad
    assert not [x for x in PR.support_far(B, cons, None) if x["level"] == "FAIL"]
