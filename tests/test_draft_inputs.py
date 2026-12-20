"""Draft inputs that must not reach layout: an unwired part, a footprint no library holds."""
import json

import cli
from fluxplace import deps, fpcheck as FC, parts as P, partsgate as PG


def draft():
    return {"components": [{"ref": "U1", "value": "DRV", "mpn": "DRV", "mfr": "X", "lib": "PENDING", "fp": "RXZ_UNVERIFIED", "pinmap": {"A": "1"}},
                           {"ref": "R1", "value": "5mOhm", "lib": "Resistor_SMD", "fp": "R_2512_6332Metric"},
                           {"ref": "R2", "value": "10k", "lib": "Resistor_SMD", "fp": "R_0402_1005Metric"}],
            "nets": {"N": [["U1", "A"], ["R2", "1"]]}}


def hard(spec, cons=None, **kw):
    return sorted((f["code"], f["refs"][0]) for f in P.run(spec, cons, **kw)["findings"] if f["code"] in P.NO_WAIVER)


def test_unconnected_part_and_unresolved_footprint_block_without_a_waiver():
    want = [("FP_UNRESOLVED", "U1"), ("PART_UNCONNECTED", "R1")]
    assert hard(draft()) == want
    assert hard(draft(), {"parts": {"generic_passives": True, "waive": ["FP_UNRESOLVED:.*", "PART_UNCONNECTED:.*"]}}) == want
    res = P.run(draft(), {"parts": {"generic_passives": True}})
    assert {f["code"] for f in PG.gate(draft(), {}, None, dict(res, stock_data=None))["geometry"]} == {"FP_UNRESOLVED", "PART_UNCONNECTED"}


def test_project_library_board_and_parts_list_still_pass(tmp_path):
    lib = tmp_path / "p.pretty"
    lib.mkdir()
    (lib / "RXZ_UNVERIFIED.kicad_mod").write_text('(footprint "RXZ_UNVERIFIED")')
    s = draft()
    assert FC.unresolved(s, {"docs": {"project_libs": [str(lib)]}}) == []
    assert FC.unresolved(s, facts={"parts": {"U1": {"footprint": "x:RXZ_UNVERIFIED"}}}) == []
    s["components"][1]["lib"] = "MINE"
    assert [(f["level"], f["code"], f["refs"]) for f in FC.unresolved(s)] == [("FAIL", "FP_UNRESOLVED", ["U1"]), ("WARN", "FP_LIB_UNKNOWN", ["R1"])]
    assert not [f for f in P.run({"components": s["components"]})["findings"] if f["code"] == "PART_UNCONNECTED"]      # no netlist: nothing to judge


def test_doctor_names_the_revision_and_libraries(capsys):
    ev = {e["key"]: e for e in deps.evidence()}
    assert set(ev) == {"revision", "lib-footprints", "lib-symbols"} and ev["revision"]["detail"]
    cli.main(["doctor", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert "revision" in [r["key"] for r in rows] and "pcbnew" in [r["key"] for r in rows]
