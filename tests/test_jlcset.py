"""jlcset: JLCPCB BOM/CPL/gerber-zip set (offline; live LCSC lookup stubbed)."""
import csv
import os
import pytest
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import jlcset as J

FP = '''	(footprint "%(fp)s"
		(layer "%(layer)s")
		(at 1 2 0)
		(property "Reference" "%(ref)s" (at 0 0 0))
		(property "Value" "%(val)s" (at 0 0 0))
		(property "MPN" "%(mpn)s" (at 0 0 0))
		%(attr)s
	)
'''


def _board(tmp_path):
    parts = [
        dict(fp="R_0603_1608Metric", layer="F.Cu", ref="R1", val="10k", mpn="RC1", attr="(attr smd)"),
        dict(fp="R_0603_1608Metric", layer="F.Cu", ref="R2", val="10k", mpn="RC1", attr="(attr smd)"),
        dict(fp="R_0603_1608Metric", layer="F.Cu", ref="R3", val="100k", mpn="RC2", attr="(attr smd dnp)"),
        dict(fp="SOT-23", layer="F.Cu", ref="Q1", val="MMBT", mpn="Q-MPN", attr="(attr smd)"),
        dict(fp="SOT-23", layer="B.Cu", ref="Q2", val="MMBT", mpn="Q-MPN", attr="(attr smd)"),
        dict(fp="Lib:Hole", layer="F.Cu", ref="MH1", val="hole", mpn="", attr="(attr exclude_from_bom)"),
        dict(fp="Conn", layer="F.Cu", ref="J1", val="CONN", mpn="J-MPN", attr="(attr smd)"),
        dict(fp="Card", layer="F.Cu", ref="MOD1", val="CARD", mpn="CARD-MPN", attr="(attr exclude_from_pos_files)"),
    ]
    p = tmp_path / "b.kicad_pcb"
    p.write_text("(kicad_pcb\n" + "".join(FP % d for d in parts) + ")\n")
    pos = tmp_path / "pos.csv"
    rows = [("R1", "R_0603_1608Metric", 1, 1, 0, "top"), ("R2", "R_0603_1608Metric", 2, 1, 90, "top"),
            ("Q1", "SOT-23", 3, 1, 0, "top"), ("Q2", "SOT-23", 4, 1, 30, "bottom"),
            ("MH1", "Hole", 5, 5, 0, "top"), ("J1", "Conn", 6, 1, 0, "top"), ("X9", "Orphan", 7, 7, 0, "top")]
    with open(pos, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side"])
        for r, pk, x, y, rot, side in rows:
            w.writerow([r, "v", pk, x, y, rot, side])
    return str(p), str(pos)


def _rules():
    """Rules from the pinned DB if it is fetchable/cached, else skip (the suite stays offline-safe)."""
    r, warn = J.rotation_rules()
    if warn:
        pytest.skip(warn)
    return r


def test_rotation_correction_top_bottom_and_last_match_wins():
    rules = _rules()
    assert J.correct("R_0603_1608Metric", "top", 1, 1, 30, rules) == (1, 1, 30)
    assert J.correct("SOT-23", "top", 1, 1, 0, rules)[2] == 270        # "^SOT-23" = -90
    assert J.correct("SOT-23-5", "top", 1, 1, 0, rules)[2] == 270
    assert J.correct("SOT-223", "top", 1, 1, 0, rules)[2] == 180      # "^SOT-223" is the later rule; it wins over "^SOT-23"
    assert J.correct("SOT-23", "bottom", 1, 1, 30, rules)[2] == (-(30 + 90) + 180) % 360
    x, y, r = J.correct("PinHeader_2x05_P1.27mm_Vertical", "top", 1, 1, 0, rules)
    assert (x, y, r) == (1 + 2.54, 1 + 0.635, 90)


def test_emit_bom_cpl_dnp_and_consigned(tmp_path):
    board, pos = _board(tmp_path)
    out = tmp_path / "out"
    for d in ("gerbers", "drill"):
        (out / d).mkdir(parents=True)
    for n in ("b-F_Cu.gtl", "b-B_Cu.gbl", "b-In1_Cu.g1", "b-F_Courtyard.gbr", "b-F_Fab.gbr", "b-job.gbrjob", "b-User_1.gbr", "b-Edge_Cuts.gm1"):
        (out / "gerbers" / n).write_text("x")
    for n in ("b-PTH.drl", "b-NPTH.drl", "b-drl_map.gbr"):
        (out / "drill" / n).write_text("x")
    cons = {"sourcing": {"cn_need": 100, "lcsc": {"RC1": "C25804"}, "consign": ["^J1$"]}}
    calls = []

    def check(mpns, need, by_code=False):
        calls.append(sorted(mpns))
        if by_code:
            return {}
        return {"Q-MPN": {"grade": "CN_LOW", "row": {"lcsc": "C81464", "stock": 40}}}

    s = J.emit(board, str(out), pos, cons, None, check, log=lambda *_: None, rotations=([], None))
    jd = out / "jlcpcb"
    assert calls == [["Q-MPN"], ["C25804", "C81464"]]  # confirm fixed and discovered codes
    assert all(line["result"] == "unknown" for line in s["order"])
    bom = list(csv.reader(open(jd / "BOM-JLCPCB.csv")))
    assert bom[0] == ["Comment", "Designator", "Footprint", "LCSC Part #"]
    assert ["10k", "R1,R2", "R_0603_1608Metric", "C25804"] in bom
    assert ["MMBT", "Q1,Q2", "SOT-23", "C81464"] in bom
    flat = ",".join(r[1] for r in bom[1:])
    assert "R3" not in flat and "MH1" not in flat      # DNP and exclude_from_bom
    cpl_rows = list(csv.reader(open(jd / "CPL-JLCPCB.csv")))
    assert cpl_rows[0] == ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
    cpl = {r[0]: r for r in cpl_rows[1:]}
    assert set(cpl) == {"R1", "R2", "Q1", "Q2", "J1"}   # orphan X9 and MH1 dropped: CPL refs == BOM refs
    assert cpl["Q2"][3] == "Bottom" and cpl["Q1"][3] == "Top" and cpl["R1"][1] == "1.0000mm"
    assert s["consigned"] == ["J1"] and s["thin"] == ["Q1", "Q2"] and s["cpl_missing"] == []
    txt = (jd / "CONSIGNED.txt").read_text()
    assert "J1\tJ-MPN" in txt and "Q1\tQ-MPN\tC81464" in txt
    assert "MOD1" not in flat and "HAND-FITTED" in txt and "MOD1\tCARD-MPN" in txt      # a hand-fitted card is no JLC line and no CPL miss
    names = zipfile.ZipFile(jd / "b-gerbers.zip").namelist()
    assert sorted(names) == ["b-B_Cu.gbl", "b-Edge_Cuts.gm1", "b-F_Cu.gtl", "b-In1_Cu.g1", "b-NPTH.drl", "b-PTH.drl"]


def test_previous_bom_notes_supply_lcsc(tmp_path):
    p = tmp_path / "prev.csv"
    p.write_text("Refs,Qty,Value,Footprint,MPN,Manufacturer,Notes\nC1,1,1u,C_0603,CMPN,x,swap; LCSC C342614 7.3k\nC2,1,2u,C_0603,NOPE,x,\n")
    assert J.previous_picks(str(p)) == {"CMPN": "C342614"}


def test_deliver_ships_jlcpcb_set_loose(tmp_path):
    from fluxplace import fab
    fd = tmp_path / "fab"
    for d in ("gerbers", "drill", "place", "jlcpcb"):
        (fd / d).mkdir(parents=True)
    (fd / "gerbers" / "g.gtl").write_text("x")
    (fd / "place" / "pos.csv").write_text("x")
    (fd / "jlcpcb" / "BOM-JLCPCB.csv").write_text("x")
    (fd / "MANIFEST.txt").write_text("FILE         : gerbers/g.gtl\nFILE         : place/pos.csv\nFILE         : jlcpcb/BOM-JLCPCB.csv\n")
    r = fab.deliver(str(fd), str(tmp_path / "d"), "G", centroid_name="c.csv", log=lambda *_: None)
    assert (tmp_path / "d" / "jlcpcb" / "BOM-JLCPCB.csv").is_file()
    assert "jlcpcb" not in " ".join(zipfile.ZipFile(r["zip"]).namelist())


def test_rotation_table_sha_refusal_and_offline_warning(tmp_path):
    r, w = J.rotation_rules(str(tmp_path), fetch=lambda u: b"tampered")
    assert r == [] and "sha256" in w and not list(tmp_path.iterdir())

    def boom(u):
        raise OSError("offline")
    r, w = J.rotation_rules(str(tmp_path), fetch=boom)
    assert r == [] and "offline" in w
    assert J.correct("SOT-23", "top", 1, 2, 30, []) == (1, 2, 30)


def test_offline_cpl_warns_with_refs(tmp_path):
    board, pos = _board(tmp_path)
    out = tmp_path / "o"
    (out / "gerbers").mkdir(parents=True)
    (out / "drill").mkdir()
    logs = []
    s = J.emit(board, str(out), pos, {}, None, None, log=logs.append, rotations=([], "offline"))
    assert s["uncorrected"] == ["J1", "Q1", "Q2"] and any("JLC_ROTATION_UNCORRECTED" in l and "Q1" in l for l in logs)


def _jset(tmp_path, bom, cpl, consigned=""):
    d = tmp_path / "jlcpcb"; d.mkdir(exist_ok=True)
    (d / "BOM-JLCPCB.csv").write_text("Comment,Designator,Footprint,LCSC Part #\n" + bom)
    (d / "CPL-JLCPCB.csv").write_text("Designator,Mid X,Mid Y,Layer,Rotation\n" + cpl)
    (d / "CONSIGNED.txt").write_text("CONSIGNED: x\n" + consigned + "\nTHIN STOCK: y\n")
    return str(tmp_path)


def test_check_ok_and_problems(tmp_path):
    from fluxplace import jlcset
    cpl = "R1,1mm,1mm,Top,0\nU1,1mm,1mm,Top,0\n"
    o = _jset(tmp_path, '10k,R1,0603,C25804\nIC,U1,QFN,\n', cpl, "U1\tmpn\twhy\n")
    assert jlcset.check(o, [], []) == []
    o = _jset(tmp_path, '10k,R1,0603,C25804\nIC,U1,QFN,\n', cpl + "R9,1mm,1mm,Top,0\n")
    p = " | ".join(jlcset.check(o, [], ["R1"]))
    assert "U1 has no LCSC" in p or "no LCSC # and no consigned" in p
    assert "DNP R1" in p and "R9 is in the JLC CPL but not the BOM" in p
    assert jlcset.check(str(tmp_path / "none"), [], [])[0].startswith("JLCPCB set incomplete")


def test_jlc_lookup_runs_with_constraints_or_prev_bom_and_says_when_it_has_no_source():
    """k8: a fab/deliver run with constraints or a previous BOM does the live LCSC lookup; with neither (or --no-api) it says so."""
    from fluxplace import fab
    logs = []
    assert fab.jlc_lookup({}, None, logs.append) is None and "JLC_NO_LCSC_SOURCE" in logs[0] and "no constraints" in logs[0]
    assert callable(fab.jlc_lookup({"sourcing": {}}, None)) and callable(fab.jlc_lookup({}, "prev.csv"))
    logs.clear()
    assert fab.jlc_lookup({"x": 1}, None, logs.append, live=False) is None and "--no-api" in logs[0]


def test_mpn_map_beside_the_board_fills_footprints_without_an_mpn_field(tmp_path):
    board, _pos = _board(tmp_path)
    (tmp_path / "mpn_map.json").write_text('{"MH1": "", "J1": "OTHER", "R9": "X"}')
    txt = open(board).read().replace('(property "MPN" "RC1"', '(property "MPN" ""', 1)
    open(board, "w").write(txt)
    (tmp_path / "mpn_map.json").write_text('{"R1": "RC1-MAP", "J1": "OTHER"}')
    parts = J.board_parts(board)
    J._fill_mpns(board, parts)
    assert parts["R1"]["mpn"] == "RC1-MAP" and parts["J1"]["mpn"] == "J-MPN"       # the footprint's own field wins
