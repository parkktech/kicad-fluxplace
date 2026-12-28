"""Not ideal is said and passes; broken stops."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import review as R, secondlook as SL


def found():
    return [R._f("FAIL", "PAIR_SKEW", "PCIE_TX_P/PCIE_TX_N: skew 42.00 ps > 20 ps limit"),
            R._f("WARN", "PAIR_VIA_MISMATCH", "USB3_RX_P/USB3_RX_N: 3 vias on one leg, 2 on the other"),
            R._f("FAIL", "OPEN", "GND is open"), R._f("FAIL", "POWER_WIDTH", "+5V too narrow"),
            R._f("FAIL", "PAIR_UNMEASURED", "ETH_P0_P/ETH_P0_N: not measured")]


def test_a_matter_of_degree_passes_with_a_notice_and_the_rest_still_stops():
    got = SL.grade(found())
    assert [f["code"] for f in got if f["level"] == "FAIL"] == ["OPEN", "POWER_WIDTH", "PAIR_UNMEASURED"]
    text = "\n".join(SL.section(got))
    assert text.startswith("NOTICE: 1 place") and "2.1 times the limit" in text
    assert "lspci" in text and "meander" in text and "USB 2 speed" in text and "GND" not in text


def test_a_project_can_keep_the_strict_way_and_a_clean_board_has_no_section():
    assert SL.grade(found(), {"review": {"strict_quality": True}}) == found() and SL.section(found()) == []


def test_every_symptom_belongs_to_a_kind_the_net_names_give():
    assert [SL._kind(n + ": x") for n in ("PCIE_TX_P/N", "USB3_RX_P/N", "SGMII_TXP/N", "LVDS_P/N")] == ["pcie", "usb3", "sgmii", ""]
