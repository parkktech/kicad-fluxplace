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
        other = {"MP-1": dict(checked=time.time(), mouser=[stock, "Active", "", "", "", [[1, .1]], "MP-1"])}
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


def test_fab_ready_then_delivery_rechecks_stock(tmp_path, monkeypatch):
    import cli
    from pathlib import Path
    board = tmp_path / "demo.kicad_pcb"
    board.write_text('''(kicad_pcb (general (thickness 1.6))
(layers (0 "F.Cu" signal) (31 "B.Cu" signal)
  )
(setup (aux_axis_origin 11 7))
(footprint "Lib:A" (layer "F.Cu") (at 1 2)
(property "Reference" "U1") (property "MPN" "MP-1")))''')
    out = tmp_path / "package"
    toml = tmp_path / "demo.toml"
    toml.write_text('[fab]\nprofile="jlcpcb-standard"\n[bom]\nquantity_target=5\n[sourcing]\ncn_extended_fee=2\n[sourcing.lcsc]\n"MP-1"="C123"\n')
    from fluxplace import constraints, drcfull
    def run(args, log):
        dest = Path(args[args.index("--output") + 1])
        if "gerbers" in args:
            assert "--use-drill-file-origin" not in args
            for ext in ("gtl", "gbl", "gm1"):
                (dest / ("demo." + ext)).write_text("gerber")
        elif "drill" in args:
            assert args[args.index("--drill-origin") + 1] == "absolute"
            (dest / "demo.drl").write_text("drill")
        elif "pos" in args:
            assert "--use-drill-file-origin" not in args
            dest.write_text("Ref,Package,PosX,PosY,Rot,Side\nU1,A,1,-2,0,top\n")
        elif "drc" in args:
            dest.write_text('{"violations": [], "unconnected_items": []}')
        return True
    calls = []
    def fake(code, by_code):
        assert code == "C123" and by_code
        calls.append(code)
        return listing(stock=20 if len(calls) == 1 else 10)
    monkeypatch.setattr(L, "lookup", fake)
    monkeypatch.setattr(J, "rotation_rules", lambda: ([], None))
    monkeypatch.setattr(fab, "_run", run)
    monkeypatch.setattr(fab.GC, "run_stage", lambda *a, **kw: dict(word="PASS", blocking=False))
    monkeypatch.setattr(drcfull, "complete", lambda board, data: data)
    fab.emit(str(board), str(out), formats=[], cons=constraints.load(str(toml)), review="PASS")
    assert "2 layers, jlcpcb-standard" in (out / "MANIFEST.txt").read_text()
    assert (out / "ORDER.txt").read_text().startswith("READY")
    args = SimpleNamespace(board=str(board), fab_dir=str(out), constraints=str(toml), quantity=None,
                           prev_bom=None, prev_delivery=None, sourcing_json=None)
    with pytest.raises(SystemExit, match="NOT READY"):
        cli._deliver_jlc(args)
    assert calls == ["C123", "C123"]
    assert "short 1" in (out / "ORDER.txt").read_text()


@pytest.mark.parametrize("grade", ["CN_LOW", "ERR", "CN_ABSENT"])
def test_sourcing_blocks_incomplete_lines(tmp_path, monkeypatch, grade):
    import cli
    file = tmp_path / "map.json"
    file.write_text('{"U1":"MP-1"}')
    monkeypatch.setattr(S, "check", lambda *a, **kw: ({}, {}))
    monkeypatch.setattr(L, "check", lambda terms, **kw: {
        term: dict(grade=grade, row=listing(stock=1) if grade == "CN_LOW" else None) for term in terms})
    args = SimpleNamespace(board=None, mpn_map=str(file), qty=1, constraints=None, sourcing_need=1,
                           sourcing_refresh=False, sourcing_both=False, china=True, cn_need=None, json=None)
    with pytest.raises(SystemExit) as exc:
        cli.cmd_sourcing(args)
    assert exc.value.code == 1


def test_consignment_provenance_and_moq():
    quote = [7, "Active", None, "", "", [[8, .1]], "MP-1"]
    now = time.time()
    for timestamp in (None, now - S.CACHE_TTL, now + 60):
        assert L.consignment("MP-1", 3, dict(checked=timestamp, mouser=quote))["result"] == "unknown"
    for invalid in (quote[:6], quote[:6] + ["MP-1X"], [100, "Obsolete", *quote[2:]]):
        assert L.consignment("MP-1", 3, dict(checked=now, mouser=invalid))["result"] == "unknown"
    report = dict(checked=now, mouser=quote)
    assert L.consignment("MP-1", 3, report)["result"] == "short"
    report["digikey"] = [8, *quote[1:]]
    ready = L.consignment("MP-1", 3, report)
    assert ready["source"] == "digikey" and ready["need"] == 8 and ready["ext"] == .8


def test_order_must_match_reference_and_code(tmp_path):
    (tmp_path/"BOM-JLCPCB.csv").write_text("Designator,LCSC Part #\nR1,C10\nR2,C20\n")
    (tmp_path/"CPL-JLCPCB.csv").write_text("Designator\nR1\nR2\n")
    lines = [dict(code="C10", refs=["R1"]), dict(code="C20", refs=["R2"])]
    assert J.check(tmp_path, [], [], order=lines) == []
    lines[0]["refs"], lines[1]["refs"] = ["R2"], ["R1"]
    assert "LCSC codes" in J.check(tmp_path, [], [], order=lines)[0]
