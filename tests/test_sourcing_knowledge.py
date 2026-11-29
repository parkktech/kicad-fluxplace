"""Sourcing knowledge gates: require_stock availability (D71hf), NRND lifecycle + alternates (D71hg), one part number per line
(D71hd), BOM cost visibility. Synthetic fixtures; no network."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fluxplace import parts as P, sourcing as S, packrules as PR      # noqa: E402
from tests.test_packrules import _ctx, _rows                         # noqa: E402


def spec(*mpns):
    return {"components": [{"ref": f"U{i + 1}", "value": m, "mpn": m, "footprint": "SOIC-8"} for i, m in enumerate(mpns)], "nets": {}}


def run(sp, cons, stock):
    return P.run(sp, cons, data={}, stock=stock)["findings"]


def lv(fs, code):
    return sorted(((f["refs"] or ["-"])[0], f["level"]) for f in fs if f["code"] == code)


def test_require_stock_fails_every_shortfall_and_waiver_stays_visible():
    sp = spec("A", "B", "C", "D")
    stock = {"A": {"verdict": "LEAD", "stock": 0, "required": 100}, "B": {"verdict": "LOW", "stock": 40, "required": 100},
             "C": {"verdict": "OK", "stock": 900}, "D": {"verdict": "NONE", "stock": 0, "required": 100}}
    assert lv(run(sp, {}, stock), "SOURCING_NOT_AVAILABLE") == []                        # off: LOW is a WARN, no new code
    cons = {"sourcing": {"require_stock": True}}
    assert lv(run(sp, cons, stock), "SOURCING_NOT_AVAILABLE") == [("U1", "FAIL"), ("U2", "FAIL"), ("U4", "FAIL")]
    cons["parts"] = {"waive": ["PART_NO_STOCK:^U1$ -- single source, bulk is a lead-time buy", "PART_NO_STOCK:^U4$"]}
    fs = run(sp, cons, stock)
    assert lv(fs, "SOURCING_NOT_AVAILABLE") == [("U2", "FAIL")]
    w = [f["msg"] for f in fs if f["code"] == "SOURCING_WAIVED"]
    assert len(w) == 2 and all(m.startswith("waived unavailable part: ") for m in w)
    assert any("single source, bulk is a lead-time buy" in m for m in w)


def test_nrnd_is_warn_info_with_an_approved_alternate_and_eol_stays_fail():
    sp = spec("N1", "E1")
    stock = {"N1": {"verdict": "OK", "stock": 500, "lifecycle": "NRND"}, "E1": {"verdict": "RISK", "stock": 0},
             "ALT": {"verdict": "OK", "stock": 77}, "ALT2": {"verdict": "LEAD", "stock": 0}}
    fs = run(sp, {}, stock)
    assert lv(fs, "PART_NRND") == [("U1", "WARN")] and lv(fs, "PART_NO_STOCK") == [("U2", "FAIL")]
    fs = run(sp, {"parts": {"alternates": {"N1": ["ALT2", "ALT"]}}}, stock)
    assert lv(fs, "PART_NRND") == [("U1", "INFO")] and "ALT " in [f for f in fs if f["code"] == "PART_NRND"][0]["msg"] + " "
    fs = run(sp, {"parts": {"alternates": {"N1": ["ALT2"]}}}, stock)
    assert lv(fs, "PART_NRND") == [("U1", "WARN")]                                      # alternate out of stock, not documented
    fs = run(sp, {"parts": {"alternates": {"N1": ["ALT2"]}, "pin_compatible": ["ALT2"]}}, stock)
    assert lv(fs, "PART_NRND") == [("U1", "INFO")]


def test_nrnd_status_is_not_risk_but_eol_is():
    dk = [500, "Not Recommended for New Designs", 1.0, "", "", None]
    assert S.grade(dk, None, 100) == ("OK", 500) and S.lifecycle(dk, None) == "NRND"
    assert S.grade([500, "Last Time Buy", 1.0], None, 100)[0] == "RISK"


def test_value_must_match_bom_mpn(tmp_path):
    board = '''(kicad_pcb (footprint "A:U" (property "Reference" "U600") (property "Value" "TCA9539QPWRQ1"))
 (footprint "A:R" (property "Reference" "R1") (property "Value" "10k")))'''
    rows = _rows(("U600", "TCA9539PWR", "", ""), ("R1", "RC0402FR-0710KL", "", ""))
    probs = PR.value_mpn_problems(_ctx(tmp_path, board=board)["board"], rows)
    assert probs == ["U600 Value TCA9539QPWRQ1 != BOM MPN TCA9539PWR: centroid/JLC Comment would name the old part"]
    assert "U600 Value" in _status_p4(tmp_path, board, rows)


def _status_p4(tmp_path, board, rows):
    return next(r for r in PR.check(_ctx(tmp_path, board=board, bom_rows=rows)) if r["rule"] == "P4")["reason"]


def test_cost_summary_top10_unknown_and_target():
    lines = {f"M{i}": {"cost": i * 100.0, "refs": [f"U{i}"]} for i in range(1, 13)}
    lines["NOPRICE"] = {"cost": None, "refs": ["U99"]}
    lines["HAND"] = {"cost": 5000.0, "refs": ["MOD"], "why": "hand-fitted"}
    cs = S.cost_summary(lines, 100)
    assert cs["per_board"] == 78.0 and len(cs["top"]) == 10 and cs["top"][0][:2] == ("M12", 12.0) and cs["unknown"] == ["NOPRICE"]
    sp = spec("M1")
    stock = {"M1": {"verdict": "OK", "stock": 9, "cost": 9000.0, "refs": ["U1"]}}
    cons = {"bom": {"quantity_target": 100, "cost_target_usd": 100}}
    assert lv(run(sp, cons, stock), "BOM_COST_OVER_TARGET") == []        # $90 per board, within target
    cons["bom"]["cost_target_usd"] = 50
    assert lv(run(sp, cons, stock), "BOM_COST_OVER_TARGET") == [("-", "WARN")]


def test_review_check_sourcing_is_silent_without_the_key_and_fails_with_it():
    from fluxplace import review as R
    sp = spec("A")
    stock = {"A": {"verdict": "LEAD", "stock": 0, "required": 100}}
    assert R.check_sourcing({"mpn_map": {}}, {}, sp, stock=stock) == []
    f = R.check_sourcing({"mpn_map": {}}, {"sourcing": {"require_stock": True}}, sp, stock=stock)
    assert [(x["code"], x["level"]) for x in f] == [("SOURCING_NOT_AVAILABLE", "FAIL")]
