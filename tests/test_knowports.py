"""PORT_DC_TOLERANCE and ISOLATION_FIT (elec.py, docs/KNOWLEDGE.md): a port pin stands the DC foreign equipment puts on it; isolation fits the ground offset."""
from fluxplace import elec as EL, gapmap


def _port(tvs, extra=()):
    """A 5-pin radio port: PTT (idles above 5.5 V on some radios) and one audio pair, each line with a TVS array to ground."""
    return {"components": [{"ref": "J1", "value": "radio port"}, {"ref": "D7", "value": tvs, "mpn": tvs},
                           {"ref": "R1", "value": "2M"}, {"ref": "R2", "value": "499k"}, {"ref": "U1", "value": "cmp", "mpn": "CMP", "pinmap": {"INN": "4"}},
                           {"ref": "C1", "value": "470nF 50V"}, {"ref": "C2", "value": "1nF"}, {"ref": "FB1", "value": "bead"}, *extra],
            "nets": {"PTT": [["J1", "1"], ["D7", "1"], ["R1", "1"]], "MIC_P": [["J1", "3"], ["FB1", "1"]], "MIC_P_F": [["FB1", "2"], ["D7", "2"], ["C1", "1"]],
                     "PTT_DIV": [["R1", "2"], ["R2", "1"], ["U1", "INN"], ["C2", "1"]], "TAP": [["C1", "2"]],
                     "GND": [["J1", "5"], ["D7", "3"], ["R2", "2"], ["C2", "2"]]}}


FACTS = {"SP0504": {"vrwm_v": 5.5, "vbr_min_v": 6.0, "bidirectional": False, "_src": {"vrwm_v": "sp05.pdf#p2", "vbr_min_v": "sp05.pdf#p2", "bidirectional": "sp05.pdf#p1"}},
         "ESD24": {"vrwm_v": 24, "vbr_min_v": 25.5, "bidirectional": True, "_src": {"vrwm_v": "esd.pdf#p5"}},
         "CMP": {"abs_max_in_v": {"INN": 7.0}, "_src": {"abs_max_in_v": "cmp.pdf#p4"}}, "CAPX": {"v_rated": 50}}
CONS = {"env": {"transient": "auto-12v"}, "ports": {"connectors": ["J1"]}}


def _rows(spec, cons=CONS, facts=FACTS, code="PORT_DC_TOLERANCE"):
    return [x for x in EL.check_spec(spec, cons, facts=facts) if x["code"] == code]


def test_low_voltage_unidirectional_tvs_on_a_radio_port_fails():
    f = _rows(_port("SP0504"))
    fails = [x["msg"] for x in f if x["level"] == "FAIL"]
    assert any("D7 on PTT" in m and "breakdown from 6 V" in m and "sp05.pdf#p2" in m for m in fails)          # conducts at 12 V DC: it overheated
    assert any("D7 on MIC_P" in m and "unidirectional" in m and "AC net" in m for m in fails)                 # audio swings below ground
    assert any(x["level"] == "WARN" and "D7 on PTT" in x["msg"] and "low_v" in x["msg"] for x in f)           # PTT: nobody said it stays >= 0 V


def test_24v_bidirectional_array_is_info_with_margins():
    f = _rows(_port("ESD24"))
    assert [x for x in f if x["level"] == "FAIL"] == []
    info = " | ".join(x["msg"] for x in f if x["level"] == "INFO")
    assert "D7 VRWM 24 V (2.0x)" in info and "U1.INN abs max 7 V at 2.4 V" in info and "C1 50 V cap" in info  # divider 2M / 499k: 2.4 V at the pin
    assert [x["msg"] for x in f if x["level"] == "WARN"] == [m for m in (x["msg"] for x in f if x["level"] == "WARN") if "C2" in m and "v_rated" in m]


def test_missing_fact_is_a_warn_that_names_it_and_direct_pin_over_abs_max_fails():
    f = _rows(_port("NOFACT", extra=[{"ref": "U2", "value": "adc", "mpn": "CMP", "pinmap": {"INN": "1"}}]))
    assert any(x["level"] == "WARN" and "`vrwm_v`" in x["msg"] for x in f)
    s = _port("ESD24", extra=[{"ref": "U2", "value": "adc", "mpn": "CMP", "pinmap": {"INN": "1"}}, {"ref": "C3", "value": "100nF 6.3V"}])
    s["nets"]["PTT"] += [["U2", "INN"], ["C3", "1"]]
    fails = [x["msg"] for x in _rows(s) if x["level"] == "FAIL"]
    assert any("U2" in m and "absolute maximum 7 V" in m for m in fails) and any("C3" in m and "6.3 V" in m for m in fails)


def test_ports_need_a_declared_connector_and_voltage():
    f = EL.check_spec(_port("SP0504"), {}, facts=FACTS)
    assert not [x for x in f if x["code"] == "PORT_DC_TOLERANCE"]
    assert any(x["code"] == "ELEC_NOT_EVALUATED" and "[ports] connectors" in x["msg"] for x in f)
    f = EL.check_spec(_port("SP0504"), {"ports": {"connectors": ["J*"]}}, facts=FACTS)
    assert any(x["code"] == "ELEC_NOT_EVALUATED" and "dc_min_v" in x["msg"] for x in f)
    quiet = _rows(_port("SP0504"), {"ports": {"connectors": ["J1"], "dc_min_v": 5, "low_v": 0, "J1": {"dc_min_v": 5}}})
    assert [x["level"] for x in quiet if "PTT" in x["msg"] and "D7 on" in x["msg"]] == []                    # 5 V logic port that never goes negative


def _bus(mpn):
    return {"components": [{"ref": "U4", "value": mpn, "mpn": mpn, "pinmap": {"CANH": "7", "CANL": "6"}}], "nets": {"CAN_H": [["U4", "CANH"]]}}


BUS = {"XCVR": {"cm_range_v": 12, "isolated": False, "_src": {"cm_range_v": "x.pdf#p6"}},
       "ISO": {"cm_range_v": 12, "isolated": True, "_src": {"cm_range_v": "i.pdf#p9"}}}


def test_isolation_fit():
    def run(mpn, env):
        return _rows(_bus(mpn), {"env": env}, BUS, "ISOLATION_FIT")
    f = run("XCVR", {"ground_offset_v": 30})
    assert f[0]["level"] == "FAIL" and "needs isolation or a wider common-mode transceiver" in f[0]["msg"] and "x.pdf#p6" in f[0]["msg"]
    assert run("XCVR", {"ground_offset_v": 2})[0]["level"] == "INFO"
    f = run("ISO", {"ground_offset_v": 2, "same_ground": True})
    assert f[0]["level"] == "INFO" and "isolation may be unnecessary" in f[0]["msg"] and "SLLA486A" in f[0]["msg"]
    assert run("ISO", {"ground_offset_v": 30, "same_ground": True}) == [] and run("ISO", {"ground_offset_v": 2}) == []
    f = run("NOFACT", {"ground_offset_v": 2})
    assert f[0]["level"] == "WARN" and "`cm_range_v`" in f[0]["msg"]                                          # found by its CANH/CANL pins
    assert any(x["code"] == "ELEC_NOT_EVALUATED" and "ground_offset_v" in x["msg"] for x in EL.check_spec(_bus("XCVR"), {}, facts=BUS))


def test_new_codes_have_a_gap_owner():
    assert gapmap._X["PORT_DC_TOLERANCE"] == gapmap._X["ISOLATION_FIT"] == (None, gapmap.OWNER_DATA)


def test_series_fed_pin_is_graded_by_clamp_current():
    def run(r, facts):
        s = {"components": [{"ref": "J1", "value": "hdr"}, {"ref": "R1", "value": r}, {"ref": "R2", "value": "10k"}, {"ref": "U1", "value": "adc", "mpn": "ADC"}],
             "nets": {"ID": [["J1", "1"], ["R1", "1"]], "ID_A": [["R1", "2"], ["R2", "2"], ["U1", "3"]], "+3V3": [["R2", "1"]]}}
        return [(x["level"], x["msg"]) for x in _rows(s, facts={"ADC": facts})]
    adc = {"abs_max_in_v": 3.6, "clamp_ma": 10, "_src": {"clamp_ma": "adc.pdf#p5"}}
    assert [(lv, "8.4 mA" in m and "adc.pdf#p5" in m) for lv, m in run("1k", adc)] == [("WARN", True)]     # inside the stress rating, far over a tenth of it
    assert [(lv, "0.84 mA of 10 mA" in m) for lv, m in run("10k", adc)] == [("INFO", True)]
    assert run("470R", adc)[0][0] == "FAIL"                                                                 # 17.9 mA: over the absolute maximum
    lv, m = run("1k", {"abs_max_in_v": 3.6})[0]
    assert lv == "WARN" and "`clamp_ma`" in m


def test_clamp_behind_a_series_resistor_is_graded_by_its_heat():
    clamp = {"vrwm_v": 8.5, "vbr_min_v": 9.4, "vbr_max_v": 10.4, "clamp_w": 5, "bidirectional": True, "_src": {"clamp_w": "clamp.pdf#p3"}}

    def run(rs, facts, lim=13.2, direct=False, low=0):
        s = {"components": [{"ref": "J1", "value": "hdr"}, {"ref": "D1", "value": "clamp", "mpn": "CL"}, {"ref": "U1", "value": "drv", "mpn": "DRV"},
                            *({"ref": f"R{i}", "value": r} for i, r in enumerate(rs))],
             "nets": {"TX": [["J1", "1"], *([f"R{i}", "1"] for i in range(len(rs)))], "TX_CHIP": [*([f"R{i}", "2"] for i in range(len(rs))), ["U1", "3"]],
                      "GND": [["D1", "2"]]}}
        s["nets"]["TX" if direct else "TX_CHIP"].append(["D1", "1"])
        cons = {"ports": {"connectors": ["J1"], "dc_min_v": 35, "low_v": low}}
        return [(x["level"], x["msg"]) for x in _rows(s, cons, facts={"CL": facts, "DRV": {"abs_max_in_v": lim}})]
    rows = run(["2k", "2k"], clamp)
    assert [lv for lv, _ in rows] == ["INFO"] and "26.5 mA" in rows[0][1] and "clamp.pdf#p3" in rows[0][1] and "11.4 V" in rows[0][1]
    assert any(lv == "FAIL" and "U1" in m for lv, m in run(["2k", "2k"], clamp, lim=11))                    # the hot clamp voltage is over the pin's limit
    assert any(lv == "WARN" and "D1" in m and "raise the series resistor" in m for lv, m in run(["2k", "2k", "1k"], clamp))
    assert any(lv == "FAIL" and "D1" in m for lv, m in run(["47R"], clamp))                                 # over the power rating
    assert any(lv == "FAIL" and "D1" in m for lv, m in run(["2k", "2k"], {k: x for k, x in clamp.items() if k != "clamp_w"}))
    assert any(lv == "FAIL" and "D1" in m for lv, m in run(["2k"], clamp, direct=True))                     # straight on the port: no allowance
    assert any(lv == "FAIL" and "unidirectional" in m for lv, m in run(["2k"], {**clamp, "bidirectional": False}, low=-28))
