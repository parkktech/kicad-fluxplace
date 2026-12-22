"""Tests for fluxplace.review — facts fixtures, no pcbnew, no network.

Each test is one failure class from the utv-comms V1.4 external review
(2026-09-03) that reached a human reviewer with every tool green.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import review as R
from fluxplace import partdata as PD
from fluxplace import constraints as C
from fluxplace import intake as IN


# PCBWay 6-layer 1.6 mm, as written into the V1.4 board
STACK6 = [
    {"type": "copper", "name": "F.Cu", "thickness": 0.035},
    {"type": "prepreg", "name": None, "thickness": 0.1, "epsilon_r": 4.1},
    {"type": "copper", "name": "In1.Cu", "thickness": 0.0152},
    {"type": "core", "name": None, "thickness": 0.2, "epsilon_r": 4.5},
    {"type": "copper", "name": "In2.Cu", "thickness": 0.0152},
    {"type": "prepreg", "name": None, "thickness": 0.8692, "epsilon_r": 4.4},
    {"type": "copper", "name": "In3.Cu", "thickness": 0.0152},
    {"type": "core", "name": None, "thickness": 0.2, "epsilon_r": 4.5},
    {"type": "copper", "name": "In4.Cu", "thickness": 0.0152},
    {"type": "prepreg", "name": None, "thickness": 0.1, "epsilon_r": 4.1},
    {"type": "copper", "name": "B.Cu", "thickness": 0.035},
]


def part(value, fp, pads, **kw):
    d = {"value": value, "footprint": fp, "pads": pads,
         "connectable_pads": len(pads), "mech": False, "tht": False}
    d.update(kw)
    return d


def facts(**over):
    f = {
        "size_mm": (76.5, 86.6), "copper_layers": 6,
        "parts": {
            "J1A": part("TB5M", "utv:XLR5", {"1": "PTT_THRU", "2": "GND"}),
            "J2A": part("TB5M", "utv:XLR5", {"1": "PTT_THRU", "2": "GND"}),
        },
        "net_pads": {"PTT_THRU": [("J1A", "1"), ("J2A", "1")], "GND": []},
        "net_tracks": {},
        "stackup": STACK6, "plane_layers": ["In1.Cu", "In4.Cu"],
        "mpn_map": {},
    }
    f.update(over)
    return f


def codes(finds, level=None):
    return {f["code"] for f in finds if level is None or f["level"] == level}


# ----------------------------------------------------------------- net rules
def test_straight_copper_flags_esd_on_ptt():
    f = facts()
    f["parts"]["D7"] = part("SP0504", "Package_TO_SOT_SMD:SOT-23-5",
                            {"1": "PTT_THRU", "2": "GND"})
    f["net_pads"]["PTT_THRU"].append(("D7", "1"))
    cons = {"nets": {"PTT_THRU": {"straight_copper": ["J1A:1", "J2A:1"]}}}
    out = R.check_net_rules(f, cons)
    assert codes(out) == {"NET_STRAIGHT_COPPER"}
    assert out[0]["level"] == "FAIL" and "D7.1" in out[0]["msg"]


def test_straight_copper_quiet_when_clean():
    cons = {"nets": {"PTT_THRU": {"straight_copper": ["J1A:1", "J2A:1"]}}}
    assert R.check_net_rules(facts(), cons) == []


# ---------------------------------------------------------------- diff pairs
def test_pair_skew_and_layer_mismatch():
    f = facts(net_pads={"ETH_L0_P": [], "ETH_L0_N": []},
              net_tracks={
                  "ETH_L0_P": {"length": 35.1, "layers": {"In2.Cu": 31.5, "F.Cu": 3.6},
                               "vias": 1, "segments": []},
                  "ETH_L0_N": {"length": 80.4, "layers": {"In3.Cu": 78.4, "F.Cu": 2.0},
                               "vias": 3, "segments": []}})
    out = R.check_pairs(f, {})
    assert "PAIR_SKEW" in codes(out, "FAIL")
    assert {"PAIR_LAYER_MISMATCH", "PAIR_VIA_MISMATCH"} <= codes(out, "WARN")


def test_is_rf_is_token_based():
    assert R.is_rf("RF_GNSS") and R.is_rf("RF_INT_SW") and R.is_rf("ANT1_RF")
    assert not R.is_rf("PWRFAIL") and not R.is_rf("ANT_SEL1") and not R.is_rf("GNSS_RX")


def test_audio_pair_skew_is_advice_not_stop_ship():
    f = facts(net_pads={"MIC_P": [], "MIC_N": []},
              net_tracks={"MIC_P": {"length": 57.9, "layers": {"F.Cu": 57.9}, "vias": 3, "segments": []},
                          "MIC_N": {"length": 68.0, "layers": {"In2.Cu": 68.0}, "vias": 4, "segments": []}})
    out = R.check_pairs(f, {})
    assert codes(out, "WARN") == {"PAIR_SKEW"} and not codes(out, "FAIL")
    out = R.check_pairs(f, {"pairs": {"MIC_": {"skew_mm": 1.0}}})
    assert "PAIR_SKEW" in codes(out, "FAIL")


def test_pair_within_family_limit_is_quiet():
    f = facts(net_pads={"ETH_L0_P": [], "ETH_L0_N": []},
              net_tracks={
                  "ETH_L0_P": {"length": 35.1, "layers": {"In2.Cu": 35.1}, "vias": 1, "segments": []},
                  "ETH_L0_N": {"length": 36.0, "layers": {"In2.Cu": 36.0}, "vias": 1, "segments": []}})
    assert R.check_pairs(f, {"pairs": {"ETH_": {"skew_mm": 2.0}}}) == []


# ------------------------------------------------------------- RF impedance
def test_outer_layer_0p15_is_50_ohm_inner_is_not():
    g_outer = R.layer_geometry(STACK6, {"In1.Cu", "In4.Cu"}, "F.Cu")
    z, model = R.z0_on_layer(0.15, g_outer)
    assert model == "microstrip" and 45 < z < 55
    g_in2 = R.layer_geometry(STACK6, {"In1.Cu", "In4.Cu"}, "In2.Cu")
    z2, model2 = R.z0_on_layer(0.15, g_in2)
    assert model2 == "stripline" and z2 > 58        # ~66 ohm: the V1.4 miss


def test_rf_graded_on_actual_layer():
    f = facts(net_pads={"RF_GNSS": []},
              net_tracks={"RF_GNSS": {"length": 41.1, "vias": 2,
                                      "layers": {"In2.Cu": 34.8, "F.Cu": 3.0, "B.Cu": 3.3},
                                      "segments": [("In2.Cu", 0.15, 34.8),
                                                   ("F.Cu", 0.15, 3.0),
                                                   ("B.Cu", 0.15, 3.3)]}})
    out = R.check_rf(f, {})
    assert "RF_IMPEDANCE_OFF" in codes(out, "FAIL")
    assert "RF_VIA_COUNT" in codes(out)
    msg = next(o["msg"] for o in out if o["code"] == "RF_IMPEDANCE_OFF")
    assert "In2.Cu" in msg


def test_rf_outer_only_is_quiet():
    f = facts(net_pads={"RF_GNSS": []},
              net_tracks={"RF_GNSS": {"length": 20.0, "vias": 0,
                                      "layers": {"F.Cu": 20.0},
                                      "segments": [("F.Cu", 0.15, 20.0)]}})
    assert R.check_rf(f, {}) == []


# ------------------------------------------------------------- packages
def test_package_key_readings():
    assert ("SOT23", 5) in R.package_key("SOT-23-5")
    assert ("SOT23", 5) in R.package_key("SC-74A, SOT-753")
    assert ("SOT23", 6) in R.package_key("SOT-23-6 Thin, TSOT-23-6")
    assert ("SOIC", 8) in R.package_key('8-SOIC (0.154", 3.90mm Width)')
    assert ("SOIC", 8) in R.package_key("SOIC-8_3.9x4.9mm_P1.27mm")
    assert ("SOIC", 8) in R.package_key("HSOP-8-1EP_3.9x4.9mm_P1.27mm_EP2.41x3.1mm")
    assert ("POWERDI", 8) in R.package_key("8-PowerDI5060")
    assert ("POWERDI", 8) in R.package_key("PowerDI5060-8")
    assert ("CHIP", "0603") in R.package_key("0603 (1608 Metric)")
    assert ("CHIP", "0603") in R.package_key("R_0603_1608Metric")
    assert ("SMC", 2) in R.package_key("DO-214AB, SMC")
    assert ("SMC", 2) in R.package_key("D_SMC")
    assert ("DFN", 10) in R.package_key("10-WSON (2x3)")
    assert ("DFN", 10) in R.package_key("WSON-10-1EP_2x3mm_P0.5mm_EP0.84x2.4mm")


def test_packages_agree_verdicts():
    assert R.packages_agree("8-PowerDI5060", "SOIC-8_3.9x4.9mm_P1.27mm")[0] == "family"
    assert R.packages_agree("SOT-23-6", "SOT-23-5")[0] == "pins"
    assert R.packages_agree("SOT-23-5", "SOT-23-5")[0] == "ok"
    assert R.packages_agree('8-SOIC (0.154", 3.90mm Width)', "SOIC-8_3.9x4.9mm_P1.27mm")[0] == "ok"
    assert R.packages_agree("Module", "ublox_MAX")[0] == "unknown"
    assert R.packages_agree("1008 (2520 Metric)", "L_0805_2012Metric")[0] == "family"
    assert R.packages_agree("0603 (1608 Metric)", "C_0603_1608Metric")[0] == "ok"


def test_check_parts_q1_powerdi_on_soic():
    f = facts(mpn_map={"Q1": "DMP4015SPS-13"})
    f["parts"]["Q1"] = part("DMP4015SPS", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
                            {str(i): "N" for i in range(1, 9)})
    pd = {"DMP4015SPS-13": {"package": "8-PowerDI5060", "pins": 8,
                            "temp_min": -55, "temp_max": 150, "lifecycle": "Active"}}
    out = R.check_parts(f, None, pd, {})
    assert "FOOTPRINT_PACKAGE_MISMATCH" in codes(out, "FAIL")


def test_temp_rating_against_env():
    f = facts(mpn_map={"T3": "749020111A"})
    f["parts"]["T3"] = part("749020111A", "utv:WE_749020111A_SOIC24",
                            {str(i): "N" for i in range(1, 25)})
    pd = {"749020111A": {"package": None, "pins": None, "temp_min": 0,
                         "temp_max": 70, "lifecycle": "Active"}}
    cons = {"env": {"temp_min_c": -30, "temp_max_c": 85}}
    out = R.check_parts(f, None, pd, cons)
    assert "TEMP_RATING" in codes(out, "FAIL")
    assert R.check_parts(f, None, pd, {}) == [] or "TEMP_RATING" not in codes(
        R.check_parts(f, None, pd, {}))


def test_unchecked_parts_are_reported_not_passed():
    f = facts(mpn_map={"U9": "NOPE-123"})
    f["parts"]["U9"] = part("x", "lib:SOT-23-6", {"1": "A"})
    out = R.check_parts(f, None, {"NOPE-123": None}, {})
    assert "PART_DATA_UNAVAILABLE" in codes(out, "FAIL")      # strict docs by default
    out = R.check_parts(f, None, {"NOPE-123": None}, {"docs": {"strict": False}})
    assert "PART_DATA_UNAVAILABLE" in codes(out, "WARN")


# ------------------------------------------------------ pinmap vs library
SYM = '''(kicad_symbol_lib
\t(symbol "SP0504BAHT"
\t\t(property "Value" "SP0504BAHT" (at 0 0 0))
\t\t(symbol "SP0504BAHT_0_1"
\t\t\t(pin passive line (at 0 0 0) (length 2.54)
\t\t\t\t(name "A" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "2" (effects (font (size 1.27 1.27))))
\t\t\t)
\t\t\t(pin passive line (at 0 0 0) (length 2.54)
\t\t\t\t(name "K" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "1" (effects (font (size 1.27 1.27))))
\t\t\t)
\t\t\t(pin passive line (at 0 0 0) (length 2.54)
\t\t\t\t(name "K" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "3" (effects (font (size 1.27 1.27))))
\t\t\t)
\t\t\t(pin passive line (at 0 0 0) (length 2.54)
\t\t\t\t(name "K" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "4" (effects (font (size 1.27 1.27))))
\t\t\t)
\t\t\t(pin passive line (at 0 0 0) (length 2.54)
\t\t\t\t(name "K" (effects (font (size 1.27 1.27))))
\t\t\t\t(number "5" (effects (font (size 1.27 1.27))))
\t\t\t)
\t\t)
\t)
\t(symbol "Other_1"
\t\t(property "Value" "x" (at 0 0 0))
\t)
)
'''


def _libdir():
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "Power_Protection.kicad_sym"), "w") as fh:
        fh.write(SYM)
    return d


def test_lib_index_and_pins():
    idx = R.lib_index([_libdir()])
    assert "SP0504BAHT" in idx
    path, name = idx["SP0504BAHT"]
    assert R.lib_pins(path, name) == {"2": "A", "1": "K", "3": "K", "4": "K", "5": "K"}
    assert R.lib_symbol_for("SP0504BAHTG", "SP0504", idx)[1] == "SP0504BAHT"
    assert R.lib_symbol_for("LM", "LM", idx) is None


def test_pinmap_gnd_on_wrong_pin_fails():
    idx = R.lib_index([_libdir()])
    f = facts(mpn_map={"D7": "SP0504BAHTG"})
    f["parts"]["D7"] = part("SP0504", "Package_TO_SOT_SMD:SOT-23-5",
                            {"1": "PTT", "2": "SPK", "3": "SPK_N", "4": "GND", "5": "MIC"})
    spec = {"components": [{"ref": "D7", "value": "SP0504", "fp": "SOT-23-5",
                            "pinmap": {"IO1": "1", "IO2": "2", "IO3": "3",
                                       "IO4": "5", "GND": "4"}}]}
    out = R.check_parts(f, spec, {}, {}, idx=idx)
    roles = [o for o in out if o["code"] == "PINMAP_ROLE_MISMATCH"]
    assert roles and all(o["level"] == "FAIL" for o in roles)
    assert any("GND on pin 4" in o["msg"] for o in roles)
    assert any("IO2 on pin 2" in o["msg"] for o in roles)


def test_pinmap_correct_is_quiet():
    idx = R.lib_index([_libdir()])
    f = facts(mpn_map={"D7": "SP0504BAHTG"})
    f["parts"]["D7"] = part("SP0504", "Package_TO_SOT_SMD:SOT-23-5",
                            {"1": "A", "2": "GND", "3": "B", "4": "C", "5": "D"})
    spec = {"components": [{"ref": "D7", "value": "SP0504", "fp": "SOT-23-5",
                            "pinmap": {"IO1": "1", "GND": "2", "IO2": "3",
                                       "IO3": "4", "IO4": "5"}}]}
    assert R.check_parts(f, spec, None, {}, idx=idx) == []


def test_pinmap_without_evidence_warns():
    f = facts()
    f["parts"]["U3"] = part("MAX-M10S", "RF_GPS:ublox_MAX", {"1": "GND"})
    spec = {"components": [{"ref": "U3", "value": "MAX-M10S", "fp": "ublox_MAX",
                            "pinmap": {"GND1": "1"}}]}
    out = R.check_parts(f, spec, None, {}, idx=R.lib_index([_libdir()]))
    assert "PINMAP_UNVERIFIED" in codes(out, "WARN")
    spec["components"][0]["pinmap_source"] = "MAX-M10S integration manual p.12"
    assert R.check_parts(f, spec, None, {}, idx=R.lib_index([_libdir()])) == []


def test_pin_role():
    for n, r in (("GND", "GND"), ("AGND", "GND"), ("VSS", "GND"), ("VCC", "PWR"),
                 ("VIN", "PWR"), ("+5V", "PWR"), ("A", "COMMON"), ("K", "IO"),
                 ("NC", "NC"), ("SDA", "IO"), ("GND12", "GND"), ("V-", "GND")):
        assert R.pin_role(n) == r, n


# ----------------------------------------------------------------- spec sync
def test_spec_sync_size_layers_components():
    spec = {"board": {"width_mm": 65, "height_mm": 50, "layer_count": 4},
            "components": [{"ref": "J1A"}, {"ref": "J2A"}, {"ref": "U99"}]}
    out = R.check_spec_sync(facts(), spec)
    assert codes(out, "FAIL") == {"SPEC_SIZE_MISMATCH", "SPEC_LAYER_MISMATCH",
                                  "SPEC_COMPONENT_MISMATCH"}
    good = {"board": {"width_mm": 76.5, "height_mm": 86.6, "layer_count": 6},
            "components": [{"ref": "J1A"}, {"ref": "J2A"}]}
    assert R.check_spec_sync(facts(), good) == []


# -------------------------------------------------------------------- vias
def test_via_type_blind_fails_without_fab_flag():
    f = facts(vias=[
        {"net": "VBAT_CHG", "type": "blind", "x": 28.2, "y": 4.065, "layers": "B.Cu-In2.Cu"},
        {"net": "SW_SETUP", "type": "blind", "x": 27.619, "y": 2.647, "layers": "In3.Cu-B.Cu"},
        {"net": "GND", "type": "through", "x": 10.0, "y": 10.0, "layers": "F.Cu-B.Cu"},
    ])
    out = R.check_via_types(f, {})
    assert codes(out, "FAIL") == {"VIA_TYPE"}
    assert "2 blind/buried/micro via" in out[0]["msg"]
    assert out[0]["refs"] == ["SW_SETUP", "VBAT_CHG"]


def test_via_type_through_only_is_quiet():
    f = facts(vias=[{"net": "GND", "type": "through", "x": 0, "y": 0, "layers": "F.Cu-B.Cu"}])
    assert R.check_via_types(f, {}) == []
    assert R.check_via_types(facts(vias=[]), {}) == []


def test_via_type_blind_allowed_by_fab_flag():
    f = facts(vias=[{"net": "VBAT_CHG", "type": "blind", "x": 28.2, "y": 4.065,
                      "layers": "B.Cu-In2.Cu"}])
    assert R.check_via_types(f, {"fab": {"blind_vias": True}}) == []
    # buried_vias/microvias don't cover a blind via
    assert codes(R.check_via_types(f, {"fab": {"buried_vias": True}}), "FAIL") == {"VIA_TYPE"}


# ------------------------------------------------------- fab capability
def test_fab_min_track_flags_narrow_stub():
    # the PCBWay upload-audit incident: two 0.09 mm GND stubs, board's own
    # design-rule minimum (0.088 mm) looser than the fab's real floor
    f = facts(track_geom=[
        {"net": "GND", "layer": "F.Cu", "width": 0.09, "x": 12.3, "y": 4.5, "kind": "track"},
        {"net": "GND", "layer": "F.Cu", "width": 0.09, "x": 12.9, "y": 5.1, "kind": "track"},
        {"net": "+5V", "layer": "F.Cu", "width": 0.4, "x": 1.0, "y": 1.0, "kind": "track"},
    ], design_min={"track_mm": 0.088, "via_mm": 0.4, "drill_mm": 0.2, "clearance_mm": 0.1})
    out = R.check_fab_capability(f, {"fab": {}})
    assert codes(out, "FAIL") == {"FAB_MIN_TRACK"}
    fail = [o for o in out if o["code"] == "FAB_MIN_TRACK"][0]
    assert "2 track/arc segment(s)" in fail["msg"]
    assert "0.09mm" in fail["msg"]
    assert fail["refs"] == ["GND"]
    # the board's own minimum being looser than the profile is a WARN
    assert codes(out, "WARN") == {"FAB_DESIGN_RULE_BELOW_PROFILE"}


def test_fab_min_track_clean_at_015():
    f = facts(track_geom=[
        {"net": "GND", "layer": "F.Cu", "width": 0.15, "x": 1.0, "y": 1.0, "kind": "track"},
    ], design_min={"track_mm": 0.15, "via_mm": 0.45, "drill_mm": 0.25, "clearance_mm": 0.12})
    out = R.check_fab_capability(f, {"fab": {}})
    assert codes(out, "FAIL") == set()
    assert codes(out, "WARN") == set()
    assert codes(out, "INFO") == {"FAB_DESIGN_RULE_OK"}


def test_fab_design_rule_below_profile_warns_even_with_no_narrow_copper():
    # the root-cause finding: a loose board minimum is a WARN on its own,
    # independent of whether any copper actually landed under the floor
    f = facts(track_geom=[], design_min={"track_mm": 0.088, "via_mm": 0.4,
                                          "drill_mm": 0.2, "clearance_mm": 0.1})
    out = R.check_fab_capability(f, {"fab": {}})
    assert codes(out, "FAIL") == set()
    assert codes(out, "WARN") == {"FAB_DESIGN_RULE_BELOW_PROFILE"}
    assert "track_mm 0.088 < 0.1" in out[0]["msg"]


def test_fab_min_drill_annular_and_via_diameter():
    f = facts(
        track_geom=[],
        vias=[{"net": "GND", "type": "through", "x": 1.0, "y": 1.0,
               "layers": "F.Cu-B.Cu", "dia_mm": 0.34, "drill_mm": 0.15}],
        pth_pads=[{"ref": "J1A", "pad": "1", "drill_mm": 0.18, "dia_mm": 0.5,
                   "x": 5.0, "y": 5.0}],
        design_min={"track_mm": 0.1, "via_mm": 0.4, "drill_mm": 0.2, "clearance_mm": 0.1},
    )
    out = R.check_fab_capability(f, {"fab": {}})
    assert codes(out, "FAIL") == {"FAB_MIN_DRILL", "FAB_MIN_ANNULAR", "FAB_MIN_VIA"}
    by_code = {o["code"]: o for o in out}
    assert "J1A.1" in by_code["FAB_MIN_DRILL"]["msg"]
    assert "GND" in by_code["FAB_MIN_DRILL"]["msg"]
    assert "GND" in by_code["FAB_MIN_VIA"]["msg"]


def test_fab_capability_no_opinion_without_fab_constraints():
    # no [fab] block at all -> the gate has nothing to grade against
    f = facts(track_geom=[{"net": "GND", "layer": "F.Cu", "width": 0.01,
                            "x": 0, "y": 0, "kind": "track"}])
    assert R.check_fab_capability(f, {}) == []
    assert R.check_fab_capability(f, None) == []


def test_fab_capability_wired_into_run():
    f = facts(track_geom=[
        {"net": "GND", "layer": "F.Cu", "width": 0.09, "x": 1.0, "y": 1.0, "kind": "track"},
    ], design_min={"track_mm": 0.088, "via_mm": 0.4, "drill_mm": 0.2, "clearance_mm": 0.1})
    out = R.run(f, cons={"fab": {}})
    assert "FAB_MIN_TRACK" in codes(out, "FAIL")


# ------------------------------------------------------------------ power
def test_holdup_math():
    f = facts(net_pads={"+5V": [], "GND": []})
    f["parts"]["C12"] = part("1500uF", "Capacitor_THT:CP_Radial", {"1": "+5V", "2": "GND"})
    f["parts"]["C13"] = part("1500uF", "Capacitor_THT:CP_Radial", {"1": "+5V", "2": "GND"})
    cons = {"power": {"+5V": {"holdup_ms": 20, "nominal_v": 5.0, "min_v": 4.75,
                              "load_a": 1.0}}}
    out = R.check_power(f, cons)
    assert codes(out, "FAIL") == {"HOLDUP_SHORT"}
    assert "0.75 ms" in out[0]["msg"]
    cons["power"]["+5V"]["holdup_ms"] = 0.5
    assert R.check_power(f, cons) == []


def test_tvs_margin():
    cons = {"protection": {"tvs_ref": "D1", "downstream_max_v": 40, "clamp_v": 38.9}}
    out = R.check_power(facts(), cons)
    assert codes(out, "WARN") == {"TVS_MARGIN"}
    cons["protection"]["clamp_v"] = 45
    assert codes(R.check_power(facts(), cons), "FAIL") == {"TVS_MARGIN"}
    cons["protection"]["clamp_v"] = 30
    assert R.check_power(facts(), cons) == []


# -------------------------------------------------------------------- env
def test_env_undefined_warns_and_profile_parses():
    assert "ENV_UNDEFINED" in codes(R.check_env(facts(), {}), "WARN")
    cons = {"env": {"temp_min_c": -40, "temp_max_c": 85, "vibration": "HIGH"}}
    assert R.check_env(facts(), cons) == []
    assert C.env_profile(cons)["vibration"] == "high"
    assert C.env_profile({"env": {"vibration": "high"}}) is None
    assert C.env_toml({"temp_min_c": -40, "temp_max_c": 85, "vibration": "high"}) \
        .startswith("[env]\ntemp_min_c = -40\ntemp_max_c = 85\n")


def test_intake_environment_answers_and_prompt():
    # pre-filled answers pass straight through
    ans = {"interfaces": [], "mounting": {"holes": False},
           "environment": {"temp_min_c": -40, "temp_max_c": 85}}
    assert IN.run(answers=ans)["environment"]["temp_min_c"] == -40
    # driven prompt: choose 'exposed-vehicle' then 'auto-12v'
    seq = iter(["3", "2"])
    env = IN.ask_environment(lambda p: next(seq), lambda s: None)
    assert env["temp_min_c"] == -40 and env["vibration"] == "high"
    assert env["moisture"] == "outdoor" and env["transient"] == "auto-12v"


# ---------------------------------------------------------------- partdata
def test_partdata_parsers():
    assert PD.parse_temp_range("-40°C ~ 125°C (TJ)") == (-40, 125)
    assert PD.parse_temp_range("0°C ~ 70°C") == (0, 70)
    assert PD.parse_temp_range("-40 C to +85 C") == (-40, 85)
    assert PD.parse_temp_range("125°C") is None
    assert PD.parse_pins("8-Pin") == 8 and PD.parse_pins("SOT-23-5") is None
    assert R._pins_from_pkg("SOT-23-5") == 5 and R._pins_from_pkg("SOT-23") == 3
    assert PD.parse_clamp_v("38.9V") == 38.9
    n = PD.normalize({"Package / Case": "SOT-23-5",
                      "Operating Temperature": "-40°C ~ 125°C"})
    assert n["package"] == "SOT-23-5" and n["pins"] is None and n["temp_max"] == 125
    n = PD.normalize({"Minimum Operating Temperature": "- 40 C",
                      "Maximum Operating Temperature": "+ 85 C"})
    assert (n["temp_min"], n["temp_max"]) == (-40, 85)


# -------------------------------------------------------------- run/waive
def test_run_orders_and_waives():
    f = facts()
    f["parts"]["D7"] = part("SP0504", "lib:SOT-23-5", {"1": "PTT_THRU"})
    f["net_pads"]["PTT_THRU"].append(("D7", "1"))
    cons = {"nets": {"PTT_THRU": {"straight_copper": ["J1A:1", "J2A:1"]}}}
    out = R.run(f, cons=cons)
    assert out[0]["level"] == "FAIL" and out[0]["code"] == "NET_STRAIGHT_COPPER"
    out = R.run(f, cons=cons, waivers=["NET_STRAIGHT_COPPER:PTT_THRU"])
    assert "NET_STRAIGHT_COPPER" not in codes(out)


def test_parse_stackup_text():
    raw = '''(general)
\t(layers)
\t(setup
\t\t(stackup
\t\t\t(layer "F.SilkS" (type "Top Silk Screen"))
\t\t\t(layer "F.Cu"
\t\t\t\t(type "copper")
\t\t\t\t(thickness 0.035)
\t\t\t)
\t\t\t(layer "dielectric 1"
\t\t\t\t(type "prepreg")
\t\t\t\t(thickness 0.1)
\t\t\t\t(material "FR4")
\t\t\t\t(epsilon_r 4.1)
\t\t\t\t(loss_tangent 0.02)
\t\t\t)
\t\t\t(layer "In1.Cu"
\t\t\t\t(type "copper")
\t\t\t\t(thickness 0.0152)
\t\t\t)
\t\t\t(copper_finish "ENIG")
\t\t)
\t\t(pad_to_mask_clearance 0)
\t)
'''
    rows = R.parse_stackup_text(raw)
    assert [r["type"] for r in rows] == ["copper", "prepreg", "copper"]
    assert rows[1]["thickness"] == 0.1 and rows[1]["epsilon_r"] == 4.1
    assert rows[2]["name"] == "In1.Cu"


# ------------------------------------------------------------- drcfix parse
def test_drc_item_description_regex():
    from fluxplace import drcfix as DF
    m = DF._DESC.match("Track [RF_GNSS] on In2.Cu, length 17.6112 mm")
    assert m.groups() == ("Track", None, "RF_GNSS", None, "In2.Cu", "17.6112")
    m = DF._DESC.match("Via [ETH_P0_P] on F.Cu - B.Cu")
    assert m.group(1) == "Via" and m.group(3) == "ETH_P0_P"
    m = DF._DESC.match("Pad 5 [VBATT_IN] of Q1 on F.Cu")
    assert m.group(2) == "5" and m.group(3) == "VBATT_IN" and m.group(4) == "Q1"
    assert DF._DESC.match("Reference field of Q1") is None


def test_review_waivers_from_constraints_shape():
    # [review] waive entries are plain CODE:REGEX strings, same as --waive
    cons = {"review": {"waive": ["TEMP_RATING:^T3 "]}}
    f = facts(mpn_map={"T3": "X"})
    f["parts"]["T3"] = part("X", "lib:SOIC-24", {"1": "A"})
    pd = {"X": {"package": None, "pins": None, "temp_min": 0, "temp_max": 70}}
    env = {"env": {"temp_min_c": -40, "temp_max_c": 85}}
    out = R.run(f, cons=env, partdata=pd, waivers=cons["review"]["waive"])
    assert "TEMP_RATING" not in codes(out)


def test_landpattern_geometry_and_gate(tmp_path):
    """Pulse HX5084: 24 pads, 0.99 pitch, two rows 8.99 apart. A footprint
    drawn at 1.27 pitch against a spec citing 0.99 must FAIL; a matching one
    with an unreadable drawing page WARNs; an uncited project footprint FAILs."""
    import os
    from fluxplace import review as R
    def pads(pitch):
        g = []
        for i in range(12):
            x = round((i - 5.5) * pitch, 3)
            g.append((str(i + 1), x, 4.495, 0.64, 1.78))
            g.append((str(24 - i), x, -4.495, 0.64, 1.78))
        return g
    geo = R.landpattern_geometry(pads(0.99))
    assert geo["pitch"] == 0.99 and geo["rows"] == 8.99 and geo["pins"] == 24 and geo["pad"] == (0.64, 1.78)
    lib = tmp_path / "proj.pretty"
    lib.mkdir()
    (lib / "Pulse_H5084_SMD24.kicad_mod").write_text("(footprint)")
    (lib / "Other_Drawn.kicad_mod").write_text("(footprint)")
    ds = tmp_path / "ds"
    ds.mkdir()
    (ds / "HX.pdf").write_bytes(b"%PDF-1.4\n")   # unreadable drawing
    facts = {"parts": {
        "T3": {"footprint": "Pulse_H5084_SMD24", "pad_geom": pads(1.27), "mech": False},
        "T4": {"footprint": "Pulse_H5084_SMD24", "pad_geom": pads(0.99), "mech": False},
        "X1": {"footprint": "Other_Drawn", "pad_geom": pads(0.99), "mech": False},
        "C1": {"footprint": "C_0402_1005Metric", "pad_geom": [], "mech": False},
    }}
    lp = {"source": "HX.pdf#p3", "pitch": 0.99, "pad": [0.64, 1.78], "rows": 8.99, "pins": 24}
    spec = {"components": [{"ref": "T3", "landpattern": lp}, {"ref": "T4", "landpattern": lp},
                           {"ref": "X1"}, {"ref": "C1"}]}
    finds = R.check_landpattern(facts, spec, str(ds), project_libs=[str(lib)], strict=True)
    codes = {(f["code"], f["refs"][0], f["level"]) for f in finds}
    assert ("LANDPATTERN_MISMATCH", "T3", "FAIL") in codes
    assert ("LANDPATTERN_PAGE_UNREADABLE", "T4", "WARN") in codes
    assert not any(c == "LANDPATTERN_MISMATCH" and r == "T4" for c, r, _ in codes)
    assert ("LANDPATTERN_UNCITED", "X1", "FAIL") in codes
    assert not any(r == "C1" for _, r, _ in codes)


def test_landpattern_rows_closer_together_than_the_pins():
    """A 0603-size 6-pin part: pins 0.5 apart, its two rows 0.45 apart; turned a quarter it measures the same."""
    g = [(str(i + 1 + 3 * r), (i - 1) * 0.5, 0.225 - 0.45 * r, 0.3, 0.25) for r in (0, 1) for i in range(3)]
    for pads in (g, [(n, y, x, h, w) for n, x, y, w, h in g]):
        geo = R.landpattern_geometry(pads)
        assert (geo["pitch"], geo["rows"], geo["pins"]) == (0.5, 0.45, 6)


def _valid_step_text(n=60):
    """A trivial STEP with >=50 CARTESIAN_POINTs — enough for
    model_file_readable() to consider it a real, parseable body (same
    floor model_verify.verify_footprint uses)."""
    lines = ["ISO-10303-21;", "HEADER; FILE_DESCRIPTION(('x'),'2;1'); ENDSEC;",
            "DATA;", "#1=SI_UNIT(.MILLI.,.METRE.);"]
    for i in range(n):
        lines.append(f"#{10+i}=CARTESIAN_POINT('',({i * 0.01},0.,0.));")
    lines.append("ENDSEC; END-ISO-10303-21;")
    return "\n".join(lines) + "\n"


def test_models_gate(tmp_path):
    from fluxplace import review as R
    good = tmp_path / "ok.step"
    good.write_text(_valid_step_text())
    facts = {"board_path": str(tmp_path / "b.kicad_pcb"), "parts": {
        "U1": {"footprint": "X", "models": [str(good)], "mech": False},
        "U2": {"footprint": "Y", "models": [], "mech": False},
        "J1": {"footprint": "Z", "models": [str(tmp_path / "nope.step")], "mech": False},
        "MH1": {"footprint": "Hole", "models": [], "mech": True},
        "A1": {"footprint": "Patch", "models": [str(tmp_path / "Taoglas_patch_standin.wrl")], "mech": False},
    }}
    codes = {(f["code"], f["refs"][0]) for f in R.check_models(facts)}
    assert codes == {("MODEL_MISSING", "U2"), ("MODEL_FILE_MISSING", "J1"), ("MODEL_STANDIN", "A1")}


def test_models_gate_flags_unreadable_step_and_wrl(tmp_path):
    # J12, 2026-09-04-ish: an EasyEDA STEP/WRL that resolved to a real file
    # (exists, not a MODEL_MISSING/MODEL_FILE_MISSING/MODEL_STANDIN name)
    # but never loaded a body in the 3D viewer — nothing upstream of the
    # viewer itself ever checked that far. Every other check in this test
    # module passes a good model with real content (see _valid_step_text);
    # here the content itself is the defect.
    from fluxplace import review as R
    truncated = tmp_path / "truncated.step"
    truncated.write_text("ISO-10303-21;\nHEADER; ENDSEC;\nDATA;\n"
                         "#10=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\n")
    bad_wrl = tmp_path / "bad.wrl"
    bad_wrl.write_text("#VRML V2.0 utf8\n# empty stand-in, no geometry\n")
    good_wrl = tmp_path / "good.wrl"
    good_wrl.write_text("#VRML V2.0 utf8\nShape { geometry IndexedFaceSet { } }\n")
    facts = {"board_path": str(tmp_path / "b.kicad_pcb"), "parts": {
        "J12": {"footprint": "RJ45", "models": [str(truncated)], "mech": False},
        "J13": {"footprint": "RJ45", "models": [str(bad_wrl)], "mech": False},
        "J14": {"footprint": "RJ45", "models": [str(good_wrl)], "mech": False},
    }}
    finds = R.check_models(facts)
    codes = {(f["code"], f["refs"][0], f["level"]) for f in finds}
    assert ("MODEL_FILE_UNREADABLE", "J12", "FAIL") in codes
    assert ("MODEL_FILE_UNREADABLE", "J13", "FAIL") in codes
    assert not any(r == "J14" for _, r, _ in codes)


def test_check_models_messages_start_with_ref_space_not_colon():
    # every finding's msg must be waivable the same way the rest of this
    # module's checks are: "{ref} rest..." — a colon right after ref
    # (the old "ANT1: 3D model..." shape) defeats "CODE:^REF " waivers.
    facts = {"board_path": "/x/b.kicad_pcb", "parts": {
        "U2": {"footprint": "Y", "models": [], "mech": False},
        "J1": {"footprint": "Z", "models": ["/x/nope.step"], "mech": False},
        "A1": {"footprint": "Patch", "models": ["/x/Taoglas_patch_standin.wrl"], "mech": False},
    }}
    for f in R.check_models(facts):
        ref = f["refs"][0]
        assert f["msg"].startswith(ref + " "), f["msg"]


def test_model_standin_waiver_matches_after_colon_fix(tmp_path):
    # the literal regression: ANT1's Taoglas patch has no vendor STEP and no
    # EasyEDA body (D-something, constraints-v15.toml), waived as
    # "MODEL_STANDIN:^ANT1 " — that waiver must actually suppress it now.
    facts = {"board_path": str(tmp_path / "b.kicad_pcb"), "parts": {
        "ANT1": {"footprint": "Patch", "models": [str(tmp_path / "ANT-GP1575_standin.wrl")],
                 "mech": False},
    }}
    finds = R.check_models(facts)
    assert [f["code"] for f in finds] == ["MODEL_STANDIN"]
    assert R._waived(finds[0], ["MODEL_STANDIN:^ANT1 "])
    surviving = [f for f in finds if not R._waived(f, ["MODEL_STANDIN:^ANT1 "])]
    assert surviving == []


def test_is_mechanical_mounting_hole_with_grounded_pad():
    # MH1-4/MK1-4 on utv-comms V1.5: a mounting hole's pad tied to GND for
    # chassis bonding is not, by that tie, an electrical component.
    assert R.is_mechanical("MH1", "MountingHole_3.2mm_M3_Pad", {"1": "GND"})
    assert R.is_mechanical("MK1", "MountingHole_2.7mm_M2.5_DIN965_Pad_TopBottom",
                           {"1": "GND"})
    # ref-prefix convention alone also qualifies, even with an odd footprint name
    assert R.is_mechanical("TP3", "SomeCustomTestPad", {"1": "RX_TAP"})
    # a genuinely grounded electrical part must NOT be exempted
    assert not R.is_mechanical("C1", "C_0402_1005Metric", {"1": "GND", "2": "3V3"})
    # the base rule (no net at all) still applies regardless of name
    assert R.is_mechanical("U9", "Some_IC_Footprint", {"1": "", "2": ""})


import pytest  # noqa: E402

pcbnew = pytest.importorskip("pcbnew")


def test_facts_from_board_exempts_grounded_mounting_hole(tmp_path):
    board_path = tmp_path / "b.kicad_pcb"
    board = pcbnew.BOARD()
    gnd = pcbnew.NETINFO_ITEM(board, "GND")
    board.Add(gnd)

    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference("MH1")
    fp.SetFPID(pcbnew.LIB_ID("MountingHole", "MountingHole_3.2mm_M3_Pad"))
    p = pcbnew.PAD(fp)
    p.SetNumber("1")
    p.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    p.SetAttribute(pcbnew.PAD_ATTRIB_PTH)
    p.SetSize(pcbnew.VECTOR2I(int(3.2e6), int(3.2e6)))
    p.SetDrillSize(pcbnew.VECTOR2I(int(3.2e6), int(3.2e6)))
    p.SetNet(gnd)
    fp.Add(p)
    board.Add(fp)
    pcbnew.SaveBoard(str(board_path), board)

    facts = R.facts_from_board(str(board_path))
    assert facts["parts"]["MH1"]["mech"] is True


def test_facts_from_board_classifies_blind_buried_and_through_vias(tmp_path):
    board_path = tmp_path / "vb.kicad_pcb"
    board = pcbnew.BOARD()
    board.SetCopperLayerCount(6)
    gnd = pcbnew.NETINFO_ITEM(board, "GND")
    board.Add(gnd)

    def add_via(x_mm, top, bot, vtype):
        v = pcbnew.PCB_VIA(board)
        v.SetPosition(pcbnew.VECTOR2I(int(x_mm * 1e6), int(1 * 1e6)))
        v.SetViaType(vtype)
        v.SetLayerPair(top, bot)
        v.SetWidth(pcbnew.FromMM(0.4))
        v.SetDrill(pcbnew.FromMM(0.2))
        v.SetNet(gnd)
        board.Add(v)

    add_via(1.0, pcbnew.B_Cu, pcbnew.In2_Cu, pcbnew.VIATYPE_BLIND)
    add_via(2.0, pcbnew.In2_Cu, pcbnew.In3_Cu, pcbnew.VIATYPE_BURIED)
    add_via(3.0, pcbnew.F_Cu, pcbnew.B_Cu, pcbnew.VIATYPE_THROUGH)
    pcbnew.SaveBoard(str(board_path), board)

    facts = R.facts_from_board(str(board_path))
    kinds = sorted(v["type"] for v in facts["vias"])
    assert kinds == ["blind", "buried", "through"]
    assert facts["via_type_counts"] == {"blind": 1, "buried": 1, "through": 1}
    out = R.check_via_types(facts, {})
    assert codes(out, "FAIL") == {"VIA_TYPE"}
    assert "2 blind/buried/micro via" in out[0]["msg"]


def test_gnd_via_created_by_repair_is_through(tmp_path):
    from fluxplace import repair as RP
    board = pcbnew.BOARD()
    board.SetCopperLayerCount(6)
    gnd = pcbnew.NETINFO_ITEM(board, "GND")
    board.Add(gnd)
    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference("U1")
    fp.SetPosition(pcbnew.VECTOR2I(0, 0))
    p = pcbnew.PAD(fp)
    p.SetNumber("1")
    p.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    p.SetSize(pcbnew.VECTOR2I(int(0.5e6), int(0.5e6)))
    p.SetPosition(pcbnew.VECTOR2I(int(1e6), 0))
    fp.Add(p)
    board.Add(fp)

    via = RP._gnd_via(board, fp, p, gnd)
    assert via.GetViaType() == pcbnew.VIATYPE_THROUGH
    assert via.TopLayer() == pcbnew.F_Cu and via.BottomLayer() == pcbnew.B_Cu


def test_patch_apply_path_via_is_through(tmp_path):
    from fluxplace import patch as PT
    board = pcbnew.BOARD()
    board.SetCopperLayerCount(6)
    net = pcbnew.NETINFO_ITEM(board, "SIG")
    board.Add(net)

    class Grid:
        def mm(self, gx, gy):
            return float(gx), float(gy)
        layers = {0: pcbnew.F_Cu, 1: pcbnew.In1_Cu}

    grid = Grid()
    path = [(0, 0.0, 0.0), (1, 1.0, 1.0)]   # layer change 0 -> 1: forces a via
    added = PT.apply_path(board, grid, path, "SIG", width_mm=0.2, via_mm=0.4,
                          drill_mm=0.2)
    vias = [a for a in added if a.GetClass() == "PCB_VIA"]
    assert vias, "expected apply_path to create a via on the layer change"
    assert all(v.GetViaType() == pcbnew.VIATYPE_THROUGH for v in vias)


def test_model_path_resolves_through_ancestor_is_info_not_fail(tmp_path):
    # PHASE3G G5a: lib/ sits beside W14/; the board is in W14/stageD/B (two folders below lib's parent).
    # ${KIPRJMOD}/../lib/... misses the board's own folder and resolves from the ancestor W14 -> one INFO.
    from fluxplace import review as R
    from fluxplace import modelpaths as MP
    lib = tmp_path / "lib" / "3dmodels"
    lib.mkdir(parents=True)
    (lib / "x.step").write_text(_valid_step_text())
    run = tmp_path / "W14" / "stageD" / "B"
    run.mkdir(parents=True)
    board = run / "b.kicad_pcb"
    facts = {"board_path": str(board), "parts": {
        "U1": {"footprint": "X", "models": ["${KIPRJMOD}/../lib/3dmodels/x.step"], "mech": False},
        "U2": {"footprint": "Y", "models": ["${KIPRJMOD}/../lib/3dmodels/gone.step"], "mech": False},
    }}
    finds = R.check_models(facts)
    assert [(f["code"], f["refs"][0]) for f in finds if f["level"] == "FAIL"] == [("MODEL_FILE_MISSING", "U2")]
    info = [f for f in finds if f["code"] == "MODEL_PATH_VIA_ANCESTOR"]
    assert len(info) == 1 and info[0]["level"] == "INFO"
    assert "1 model paths resolve from" in info[0]["msg"] and str(tmp_path / "W14") in info[0]["msg"]
    # the board-level scan used by placement-check agrees: the ancestor-resolved path is not unresolved
    board.write_text('(kicad_pcb (footprint "X" (model "${KIPRJMOD}/../lib/3dmodels/x.step")))\n')
    assert MP.scan(str(board))["unresolved"] == []
    assert MP.ancestor_hit("${KIPRJMOD}/../lib/3dmodels/x.step", str(run))[1] == str(tmp_path / "W14")
    assert MP.ancestor_hit("${KIPRJMOD}/../lib/3dmodels/x.step", str(tmp_path / "elsewhere")) is None


def test_model_outside_project_library_fails_in_review(tmp_path):
    from fluxplace import review as R
    (tmp_path / "lib" / "3dmodels").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "o.step").write_text(_valid_step_text())
    (tmp_path / "lib" / "3dmodels" / "i.step").write_text(_valid_step_text())
    facts = {"board_path": str(tmp_path / "b.kicad_pcb"), "parts": {
        "U1": {"footprint": "X", "models": [str(tmp_path / "other" / "o.step")], "mech": False},
        "U2": {"footprint": "Y", "models": [str(tmp_path / "lib" / "3dmodels" / "i.step")], "mech": False}}}
    assert [(f["code"], f["refs"][0]) for f in R.check_models(facts) if f["level"] == "FAIL"] == [("MODEL_OUTSIDE_LIB", "U1")]


def test_model_outside_lib_not_graded_at_deliver_stage_which_bundles(tmp_path):
    from fluxplace import review as R
    (tmp_path / "lib" / "3dmodels").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "o.step").write_text(_valid_step_text())
    facts = {"board_path": str(tmp_path / "b.kicad_pcb"), "parts": {
        "U1": {"footprint": "X", "models": [str(tmp_path / "other" / "o.step")], "mech": False}}}
    assert not [f for f in R.check_models(facts, bundled=True) if f["code"] == "MODEL_OUTSIDE_LIB"]
    assert [f["code"] for f in R.check_models(facts) if f["level"] == "FAIL"] == ["MODEL_OUTSIDE_LIB"]


def test_spec_sync_padless_board_part_is_not_only_in_spec():
    # a plugged-in module / screw: in the spec, on the board as a footprint without copper
    f = facts()
    f["parts"]["MOD1"] = part("M2CARD", "utv:Card", {})
    spec = {"components": [{"ref": "J1A"}, {"ref": "J2A"}, {"ref": "MOD1"}]}
    assert R.check_spec_sync(f, spec) == []
    spec["components"].append({"ref": "MOD2"})
    assert "MOD2" in R.check_spec_sync(f, spec)[0]["msg"] and "MOD1" not in R.check_spec_sync(f, spec)[0]["msg"]


def test_unclassified_distributor_package_is_settled_by_a_datasheet_cite():
    """W16: 15 PACKAGE_UNCHECKED kept the review INCOMPLETE; the message asked for a datasheet cite that nothing read."""
    f = R._package_cited("L3", "LQW", "-", "L_0402_1005Metric", {})
    assert [x["code"] for x in f] == ["PACKAGE_UNCHECKED"]
    assert R._package_cited("L1", "X", "-", "Wurth_6060", {"landpattern": {"source": "x.pdf#p1"}}) == []
    ok = R._package_cited("L3", "LQW", "-", "L_0402_1005Metric", {"package_cite": {"value": "0402 (1005 Metric)", "source": "l.pdf#p7"}})
    assert [x["code"] for x in ok] == ["PACKAGE_CITED"] and "l.pdf#p7" in ok[0]["msg"]
    bad = R._package_cited("L3", "LQW", "-", "L_0402_1005Metric", {"package_cite": {"value": "0603 (1608 Metric)", "source": "l.pdf#p7"}})
    assert [x["level"] for x in bad] == ["FAIL"]
    mod = R._package_cited("MOD1", "M", "Module", "Vendor_M2_3052_Card", {"package_cite": {"value": "M.2 Key-B card 30 x 52 mm", "source": "m.pdf#p17"}})
    assert [x["code"] for x in mod] == ["PACKAGE_CITED"]
    assert R._package_cited("L3", "LQW", "-", "L_0402_1005Metric", {"package_cite": {"value": "0402"}})[0]["code"] == "PACKAGE_UNCHECKED"


def test_no_mpn_at_all_is_a_fail_and_the_constraints_can_name_the_map(tmp_path):
    from fluxplace import sourcing as S
    spec = {"components": [{"ref": "U1", "mpn": "ABC"}, {"ref": "R1"}]}
    f = R.mpn_map_missing({"mpn_map": {}}, spec)
    assert [x["code"] for x in f] == ["MPN_MAP_MISSING"] and f[0]["level"] == "FAIL"
    assert R.mpn_map_missing({"mpn_map": {"U1": "ABC"}}, spec) == [] and R.mpn_map_missing({"mpn_map": {}}, {"components": [{"ref": "R1"}]}) == []
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "mpn_map-v9.json").write_text('{"U1": "ABC"}')
    cons_path = tmp_path / "in" / "c.toml"
    cons_path.parent.mkdir()
    try:
        got = S.resolve_map(None, {"project": {"mpn_map": "../tools/mpn_map-v9.json"}}, str(cons_path))
        assert got == str(tmp_path / "tools" / "mpn_map-v9.json")
        assert S.find_map(str(tmp_path / "elsewhere" / "board.kicad_pcb")) == got       # any copy of the board reads the same map
        assert S.resolve_map("/x/explicit.json", {"project": {"mpn_map": "../tools/mpn_map-v9.json"}}, str(cons_path)) == "/x/explicit.json"
        with pytest.raises(SystemExit):
            S.resolve_map(None, {"project": {"mpn_map": "nope.json"}}, str(cons_path))
    finally:
        S.MAP_OVERRIDE = None


# ---- review grading: PAIR_VIA_STUB by physics -------------------------------------
def test_via_stub_graded_by_resonance():
    from fluxplace import review as RV
    vs = {"net": "USB_DP", "x": 1.0, "y": 2.0, "used": ["F.Cu", "In1.Cu"], "stub_mm": 0.62, "dead": False}
    f = RV._via_stub_finding(vs, "USB_DP", 4.4, {})
    assert f["level"] == RV.INFO and "0.62 mm" in f["msg"] and "GHz" in f["msg"]            # ~57 GHz >> 1.2 GHz
    f = RV._via_stub_finding(dict(vs, net="PCIE_TX_P", stub_mm=0.62), "PCIE_TX_P", 4.4, {})
    assert f["level"] == RV.INFO                                                              # 57 GHz > 20 GHz
    f = RV._via_stub_finding(dict(vs, stub_mm=3.0), "PCIE_TX_P", None, {})
    assert f["level"] == RV.WARN and "er 4.0 assumed" in f["msg"]                             # 3 mm -> 12.5 GHz < 20 GHz
    f = RV._via_stub_finding(vs, "FOO_P", 4.4, {})
    assert f["level"] == RV.WARN and "rate unknown" in f["msg"]
    f = RV._via_stub_finding(vs, "FOO_P", 4.4, {"pairs": {"FOO_": {"bit_rate_mbps": 100000}}})
    assert f["level"] == RV.WARN
