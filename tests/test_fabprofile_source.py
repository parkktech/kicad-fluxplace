"""Whose fab limits apply: the flag, else the project's [fab], else the old default, which is then named as nobody's choice."""
import pytest

from fluxplace import profiles as P


def test_order_of_authority():
    said = []
    assert P.resolve("proto", {"fab": {"profile": "jlcpcb"}}, "jlcpcb", log=said.append)[0] == "proto"
    assert P.resolve(None, {"fab": {"profile": "proto"}}, "jlcpcb", log=said.append) == ("proto", P.PROFILES["proto"]) and not said
    assert P.resolve(None, {}, "jlcpcb", log=said.append) == ("jlcpcb", P.PROFILES["jlcpcb"]) and "neither" in said[0]


def test_a_shop_without_a_profile_is_its_numbers():
    name, p = P.resolve(None, {"fab": {"min_track_mm": 0.05, "min_clearance_mm": 0.06, "min_drill_mm": 0.1, "min_annular_mm": 0.075, "min_via_dia_mm": 0.2}}, "jlcpcb")
    assert name == "[fab]" and (p["track_min"], p["clearance_min"], p["via_drill_min"], p["via_dia_min"], p["floor"]) == (0.05, 0.06, 0.1, 0.25, 0.06)
    assert set(P.PROFILES["proto"]) <= set(p) and p["hole_to_hole"] == P.PROFILES["proto"]["hole_to_hole"]
    assert "jlc" not in P.order_guidance(name, 4, 2, (10, 10), {}).lower()


def test_capability_table_names_and_unknown_ones():
    p = P.get("pcbway-standard", 4)
    assert p["track_min"] == 0.1 and p["via_dia_min"] == pytest.approx(0.454) and p["edge_clearance"] == 0.25
    two = P.resolve(None, {"fab": {"profile": ["pcbway-standard", "jlcpcb-standard"]}}, "jlcpcb")
    assert two[0] == "pcbway-standard + jlcpcb-standard" and two[1]["track_min"] >= 0.1
    with pytest.raises(KeyError, match="unknown fab profile"):
        P.get("nobody-best")
