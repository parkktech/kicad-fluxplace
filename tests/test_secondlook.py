"""Past the target is said and passes; past the hard limit stops."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import review as R, secondlook as SL


def found():
    return [R._f("FAIL", "PAIR_SKEW", "PCIE_TX_P/PCIE_TX_N: skew 42.00 ps > 20 ps limit"),
            R._f("WARN", "PAIR_VIA_MISMATCH", "USB3_RX_P/USB3_RX_N: 3 vias on one leg, 2 on the other"),
            R._f("FAIL", "OPEN", "GND is open"), R._f("FAIL", "POWER_WIDTH", "+5V too narrow"),
            R._f("FAIL", "PAIR_UNMEASURED", "ETH_P0_P/ETH_P0_N: not measured")]


def test_past_the_hard_limit_stops_the_board_and_short_of_it_is_worth_a_second_look():
    got = SL.grade(found())
    assert [f["code"] for f in got if f["level"] == "FAIL"] == ["PAIR_SKEW", "OPEN", "POWER_WIDTH", "PAIR_UNMEASURED"]
    assert [(f["code"], f["second"]) for f in got if f.get("second")] == [("PAIR_SKEW", SL.OUTSIDE), ("PAIR_VIA_MISMATCH", SL.BORDERLINE)]
    text = "\n".join(SL.section(got))
    assert text.startswith("NOTICE: 1 place") and "2.1 times the limit" in text and "can be built" not in text
    assert "lspci" in text and "meander" in text and "USB 2 speed" in text and "GND" not in text
    for code in ("PAIR_STUB", "PAIR_IMPEDANCE_OFF"):
        both = SL.grade([R._f(level, code, "PCIE_TX_P/PCIE_TX_N: x") for level in ("FAIL", "WARN")])
        assert [(f["level"], f["second"]) for f in both] == [("FAIL", SL.OUTSIDE), ("WARN", SL.BORDERLINE)]


def test_a_board_with_nothing_past_its_limit_can_be_built_and_a_clean_one_has_no_section():
    text = SL.section(SL.grade(found()[1:2]))
    assert "can be built" in text[0] and SL.section(found()) == []


def test_every_symptom_belongs_to_a_kind_the_net_names_give():
    assert [SL._kind(n + ": x") for n in ("PCIE_TX_P/N", "USB3_RX_P/N", "SGMII_TXP/N", "LVDS_P/N")] == ["pcie", "usb3", "sgmii", ""]
