"""Offline manufacturing-package regressions. No distributor calls."""
import json
import time
import zipfile
from types import SimpleNamespace

import pytest

from fluxplace import fab, fabxcheck, jlcset as J, lcsc as L, sourcing as S


def listing(**kwargs):
    row = dict(lcsc="C123", mfr="MP-1", stock=100, min_buy=5, library="expand",
               tiers=[dict(startNumber=5, endNumber=9, productPrice=.2),
                      dict(startNumber=10, endNumber=0, productPrice=.1)])
    return dict(row, **kwargs)


def hit(**kwargs):
    return dict(row=listing(**kwargs), checked=12345, grade="CN_OK")


def test_turn_local_fix_and_preserve_table_frame():
    rules = J.parse_rotations("^PK,30,5,8")
    assert J.correct("PK", "top", 1, 2, 90, rules) == (6, 10, 120)
    fix = {"PK": dict(rotation=45, dx=1, dy=2)}
    assert J.correct("PK", "bottom", 1, 2, 90, rules, fix) == pytest.approx((-1, 3, 135))


def test_unmatched_footprints_and_negative(tmp_path):
    pos = tmp_path / "pos.csv"
    pos.write_text("Ref,Package,Side,PosX,PosY,Rot\nR1,R_0402,bottom,2,-3,0\n")
    parts = {"R1": dict(value="1", mpn="M", dnp=False, excl_bom=False, fp="R_0402")}
    result = J.write_bom_cpl(parts, {"R1": ("C123", "")}, pos, tmp_path, (J.parse_rotations("PK,90"), None))
    assert result["negative"] == ["R1"]
    assert "R_0402 R1" in (tmp_path / "VIEWER.txt").read_text()


def test_two_sided_flex_and_missing_layer(tmp_path):
    flex = dict(stiffener=[dict(side="bottom", material="PI", thickness=.2),
                           dict(side="top", layer="User.4", material="steel", thickness=.1)], bend=[{}])
    cons = dict(flexboard=flex)
    for i in range(1, 5):
        (tmp_path / f"x-User_{i}.gbr").write_text(str(i))
    z = tmp_path / "out.zip"
    J.write_gerber_zip(tmp_path, tmp_path, z, cons)
    with zipfile.ZipFile(z) as archive:
        assert set(archive.namelist()) == {"pib_0.2.gbr", "gpt_0.1.gbr", "User_2.gbr"}
        assert archive.read("gpt_0.1.gbr") == b"4"
    (tmp_path / "x-User_2.gbr").unlink()
    with pytest.raises(ValueError, match="drawing"):
        J.write_gerber_zip(tmp_path, tmp_path, z, cons)


def test_bom_package_must_match_exactly(tmp_path):
    board, bom = tmp_path / "a.kicad_pcb", tmp_path / "bom.csv"
    board.write_text('(kicad_pcb (footprint "Lib:A" (property "Reference" "U1")))')
    for fp in ("A", "Lib:A", "Other:A", "AA", ""):
        bom.write_text("Reference,Footprint\nU1," + fp + "\n")
        assert bool(fabxcheck.check(board, bom=bom)) == (fp not in ("A", "Lib:A"))


def test_exact_lookup_and_no_project_data(monkeypatch):
    import sys
    def post(url, json, **kwargs):
        assert json["keyword"] == "C123"
        rows = [dict(componentCode=c, componentModelEn="MP-1", stockCount=n, componentPrices=listing()["tiers"])
                for c, n in [("C1234", 500), ("C123", 10)]]
        return SimpleNamespace(status_code=200, json=lambda: dict(data=dict(componentPageInfo=dict(list=rows))))
    monkeypatch.setitem(sys.modules, "curl_cffi", SimpleNamespace(requests=SimpleNamespace(post=post)))
    monkeypatch.setattr(L, "_last", [0])
    row = L.lookup("C123", by_code=True)
    assert row["stock"] == 10 and len(row["tiers"]) == 2


@pytest.mark.parametrize("qty,buy,unit", [(1, 5, .2), (9, 9, .2), (10, 10, .1), (999, 999, .1)])
def test_tiers_and_moq(qty, buy, unit):
    p = L.price(listing(), qty)
    assert (p["buy"], p["unit"]) == (buy, unit)


def test_cache_without_tiers_and_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path))
    file = tmp_path / L.CACHE_NAME
    file.write_text(json.dumps({"code:C123": dict(_t=time.time(), row=dict(stock=10, price=1))}))
    calls = []
    monkeypatch.setattr(L, "lookup", lambda code, by_code: calls.append(code) or listing())
    for refresh in (False, False, True):
        result = fab.jlc_lookup(dict(fab={}), None, refresh=refresh)(["C123"], 1, by_code=True)
        assert result["C123"]["checked"]
    assert calls == ["C123", "C123"]


def test_match_or_explicit_alias_only():
    assert L.evaluate("MP-1", "C123", hit(mfr="MP-1X"), 1, {})["result"] == "wrong model"
    assert L.evaluate("MP-1", "C123", hit(mfr="MP-1X"), 1, dict(cn_alias={"MP-1": "MP-1X"}))["result"] == "OK"
    assert L.evaluate("MP-1", "C12", hit(), 1, {})["result"] != "OK"


def test_spares_class_fee_and_stock():
    assert L.need_for(2, 2, {}) == 10
    assert L.need_for(2, 2, dict(cn_need=30)) == 30
    line = L.evaluate("MP-1", "C123", hit(stock=9), 10, {})
    line.update(refs=["U1", "U2"])
    assert line["result"] == "short"
    text = "\n".join(L.describe([line], 2, dict(cn_extended_fee=2)))
    assert "3.0000 build, 1.5000 per board" in text and "consign" in text
    assert "not included" in "\n".join(L.describe([line], 2, {}))
    assert L.evaluate("MP-1", "C123", hit(preferred=True), 10, {})["kind"] == "preferred"


def test_price_lines_includes_lcsc():
    r = dict(required=2, digikey=None, mouser=None, lcsc=listing(), cn_need=10)
    S.price_lines({"MP": r}, 2)
    assert r["chosen"] == "lcsc" and r["chosen_ext"] == 1
    assert S.totals({"MP": r})["lcsc"]["ext"] == 1


def test_consignment_requires_other_stock():
    parts = {"A": dict(mpn="MP-1", dnp=False, excl_bom=False)}
    picks = J.pick_lcsc(parts, dict(sourcing=dict(consign=["^A$"])))
    for stock in (1, 10):
        other = {"MP-1": dict(mouser=[stock, "", "", "", "", [[1, .1]]])}
        rows, _ = L.order(parts, picks, {}, None, other)
        assert (rows[0]["result"] == "OK") == (stock == 10)


def test_failure_never_prices_as_zero():
    r = L.evaluate("MP", "C123", dict(grade="ERR", why="timeout"), 10, {})
    r.update(refs=["U"])
    assert r["ext"] is None and r["result"] == "unknown"
    assert "price unknown" in "\n".join(L.describe([r], 1, {}))


def test_review_and_missing_files_block_order(tmp_path):
    reasons = fab.order_summary(None, tmp_path, dict(fab=dict(profile=["pcbway", "jlcpcb"])), {}, "FAIL", "FAIL")
    assert {"DRC FAIL", "Review FAIL", "Missing drc.json", "JLCPCB sourcing not checked"} <= set(reasons)
    assert (tmp_path / "ORDER.txt").read_text().startswith("NOT READY")
