from datetime import date

from fluxplace import qualification as Q


def test_derating_and_compatibility():
    spec = dict(qualification=dict(pinout={"1": "A"}, polarity="positive", max_mm=dict(z=1),
                limits=dict(voltage=dict(min=0, max=9, unit="V", factor=.8))))
    part = dict(manufacturer="M", source="sheet", lifecycle="active", ratings=dict(
                voltage=dict(min=0, max=10, unit="V", page=3)))
    issues, margins = Q.qualify(spec, part)
    assert len(issues) == 4 and margins["voltage"] == -1
    assert Q.qualify({}, dict(lifecycle="Obsolete"))[0]


def test_aggregate_before_price_and_exclude_stale():
    offer = dict(source="vendor", as_of=date.today().isoformat(), mpn="X", stock=10,
                 usd=[[1, 2], [10, 1]], assembly_usd=2)
    part = dict(mpn="X", source="sheet", manufacturer="M", lifecycle="active", package="A",
                footprint="B", offers=[dict(offer, stock=9), offer])
    specs = [dict(ref=r, mpn="X", qualification=dict(package="A")) for r in ("U1", "U2")]
    result = Q.shortlist(specs, dict(U1=part, U2=part), "U1", dict(quantity=5, max_age_days=1))
    assert result["required"] == 10
    assert result["offers"][0]["usd"] == 12 and not result["offers"][0]["issues"]
    assert result["offers"][1]["issues"] == ["insufficient stock"]


def test_unverified_alternative_is_never_clean():
    spec = dict(ref="U1", mpn="X", qualification=dict(package="P"))
    alt = dict(mpn="Y", offers=[dict(usd=[[1]])])
    rows = Q.shortlist([spec], {"U1": dict(mpn="X", alternatives=[alt])}, "U1",
                       dict(quantity=1, max_age_days=2), {})["offers"]
    reasons = next(r["issues"] for r in rows if r["mpn"] == "Y")
    assert {"unpriced", "unverified datasheet or land pattern", "incomplete substitution contract"} <= set(reasons)


def test_objective_geometry():
    from fluxplace.placeselect import placement_penalties
    parts = {r: dict(pos=(x, 0), court=(x-1, -1, x+1, 1), pads=[dict(num="1", x=x+1, y=0)])
             for r, x in zip("ABCD", [0, 4, 6, 11])}
    objectives = [dict(kind="loop", refs=["A", "B"]), dict(kind="decoupling", refs=["A:1", "B"]),
                  dict(kind="access", refs=["A"], at=[0, 2]), dict(kind="bend", refs=["A"]),
                  dict(kind="separation", refs=["A", "B"], mm=5),
                  dict(kind="repeat", template=["A", "B"], refs=["C", "D"])]
    result = placement_penalties(parts, dict(objective=objectives, bends=[dict(rect=[-1,-1,1,1])]))
    assert result == dict(loop=8, decoupling=3, access=2, bend=2, separation=3, repeat=1)


def test_choose_respects_legal_placement(monkeypatch):
    from fluxplace import placeselect as ps, floorplan2, routediag
    monkeypatch.setattr(floorplan2, "passes", lambda row: row["board"] > 0)
    monkeypatch.setattr(ps, "twists", lambda r: 0)
    monkeypatch.setattr(routediag, "load", lambda x: dict(parts={"A": dict(pos=(x, 0))}))
    cons = dict(floorplan=dict(objective=[dict(kind="access", refs=["A"], at=[0,0])]))
    starts = [(dict(board=x), None, None) for x in [0, 3, 1]]
    assert ps.choose(starts, cons, None)[0]["board"] == 1


def test_local_repair_limits(tmp_path):
    from fluxplace.gaps import scope_refusal, priority_nets
    a, b = tmp_path / "a", tmp_path / "b"
    base = '(kicad_pcb (net 1 "A") (net 2 "B") (arc (net 2) (width 1)) %s)'
    a.write_text(base % "")
    b.write_text(base % "(via (net 1))")
    assert not scope_refusal(a, b, dict(editable=["A"]))
    assert "via" in scope_refusal(a, b, dict(editable=["A"], max_added_vias=0))
    assert "outside" in scope_refusal(a, b, dict(editable=["B"]))
    b.write_text(base.replace("width 1", "width 2") % "")
    assert "outside" in scope_refusal(a, b, dict(editable=["A"]))
    gaps = [dict(nets=["A", "B", "C"]), dict(nets=["B"])]
    assert priority_nets(gaps, dict(repair_scope=dict(priority=["C"]))) == ["C", "B", "A"]


def test_engineering_screen():
    from fluxplace import engineering as e
    facts = dict(track_geom=[dict(net="A", layer="F.Cu", width=.1, len=5)] * 2,
                 vias=[dict(net="A", x=0, y=0, drill_mm=.2, layers="F.Cu-B.Cu")])
    rail = dict(net="A", amps=1, oz=1)
    drop = e.estimate(facts, dict(rail, kind="drop"))[0]
    assert drop > 0 and e.estimate(facts, dict(rail, kind="density"))[0] > 0
    assert e.estimate(facts, dict(rail, kind="rise"))[0] > 0
    rules = [dict(rail, kind="drop", max=drop/2),
             dict(kind="bend", neutral_offset_mm=.05, radius_mm=5, max=1),
             dict(kind="thermal_vias", net="A", rect=[-1,-1,1,1], min_drill_mm=.2, span="F.Cu-B.Cu", min=2),
             dict(kind="impedance", net="A", target_ohm=50, max=5)]
    rows = e.check(facts, dict(engineering=dict(screen=rules)))
    assert [r["level"] for r in rows] == ["FAIL", "INFO", "FAIL", "FAIL"]
    assert rows[-1]["code"] == "ENGINEERING_UNRESOLVED"


def test_inspection_and_delivery_binding(tmp_path):
    from fluxplace import inspection as ins
    import pytest
    board = tmp_path / "b"
    board.write_text("board")
    d = tmp_path / "jlcpcb"
    d.mkdir()
    f = d / "CPL-JLCPCB.csv"
    f.write_text("Designator,Layer,Rotation,Mid X,Mid Y\nU1,Bottom,270,1,2\n")
    policy = dict(orientation=dict(U1=dict(side="Bottom", degrees=-90, source="sheet")))
    inventory = dict(jlcpcb=[f.name])
    assert not ins.review(board, tmp_path, policy, inventory, False)[1]
    f.write_text(f.read_text().replace("270", "180"))
    assert len(ins.review(board, tmp_path, policy, inventory, True)[1]) == 2
    offer = dict(boards=5, fabrication=10, assembly=3, parts=10, fees=0, shipping=1, tax=1)
    assert "5.0000 per board" in ins.quotes([dict(offer,source="A"),dict(offer,source="B", tax=2)])[0]
    with pytest.raises(ValueError):
        ins.quotes([dict(source="X", boards=1)])


def test_stencil_on_rigid_sample():
    from pathlib import Path
    from fluxplace import inspection, jlcset
    path = Path(__file__).resolve().parents[1] / "fluxplace/sample/sample.kicad_pcb"
    checked, failures = inspection.stencil(path, jlcset.board_parts(path), dict(min_paste_mm=100, min_mask_expansion_mm=0))
    assert checked and len(failures) >= checked


def test_corpus_blocks_rules_and_history(tmp_path):
    import json
    from pathlib import Path
    import pytest
    from fluxplace import corpus as c
    board = tmp_path / "a.kicad_pcb"
    board.touch()
    board.with_suffix(".kicad_dru").write_text("rules")
    block = tmp_path / "shared.json"
    block.write_text("{}")
    spec = tmp_path / "a.json"
    spec.write_text(json.dumps({"replicate": [{"block": str(block)}]}))
    manifest = tmp_path / "boards.toml"
    manifest.write_text('[[board]]\nname="a"\nboard="a.kicad_pcb"\nspec="a.json"\nfamily="sensor"')
    entries, _ = c.load_manifest(manifest)
    d, paths, _, hashes = c._stage(entries[0], tmp_path / "work")
    assert Path(paths["dru"]).read_text() == "rules"
    assert Path(d, c._j(paths["spec"])["replicate"][0]["block"]).read_text() == "{}"
    assert c.sha256(spec) == hashes["spec"]
    row = dict(family=entries[0]["family"], blocks=[hashes["block-0.json"]], metrics={"rr.FAIL.X": 1})
    sc = dict(tool={"git_sha": "a"}, generated="t", boards={"a": row, "b": row})
    first = c._history(sc, [])
    assert first["shared_blocks"][c.sha256(block)] == ["a", "b"]
    assert c._history(sc, [first])["families"]["sensor"]["recurring"] == 2
    row["metrics"] = {}
    assert c._history(sc, [first])["boards"]["a"]["cleared"] == ["rr.FAIL.X"]
    manifest.write_text(manifest.read_text().replace('name="a"', 'name=".."'))
    with pytest.raises(ValueError):
        c.load_manifest(manifest)


def test_corpus_refuses_regressed_baseline(tmp_path, monkeypatch):
    import argparse
    from fluxplace import corpus as c
    (tmp_path / "a.kicad_pcb").touch()
    manifest = tmp_path / "boards.toml"
    manifest.write_text('[rules]\nmax_added_vias=0\nmax_added_mm=1\n[[board]]\nname="a"\nboard="a.kicad_pcb"')
    baseline = tmp_path / "base.json"
    p = argparse.ArgumentParser()
    c.add_parsers(p.add_subparsers())
    args = p.parse_args(["corpus", "--manifest", str(manifest), "--baseline", str(baseline),
                         "--update-baseline", "--out", str(tmp_path)])
    metrics = {"routed.drc.errors": 0, "routed.drc.unconnected": 0, "routed.board.vias": 2,
               "routed.board.track_mm": 15}
    row = dict(metrics=metrics, runtime={}, runtime_s=1, family="x", blocks=[], inputs_unchanged=True)
    monkeypatch.setattr(c, "run_all", lambda *a: dict(tool={"git_sha": "t"}, generated="t", boards={"a": row}))
    assert c.main(args) == 0
    saved = baseline.read_bytes()
    del metrics["routed.drc.errors"]
    metrics.update({"routed.drc.unconnected": 1, "routed.board.vias": 3, "routed.board.track_mm": 17})
    assert c.main(args) == 1
    assert len(c._j(tmp_path / "fast/compare.json")["regressions"]) == 4
    assert baseline.read_bytes() == saved
    args.baseline = str(tmp_path / "fast/scorecard.json")
    assert c.main(args) == 2


def test_shared_demand_and_basket():
    import pytest
    c = dict(fab=dict(profile="jlcpcb"), bom=dict(quantity_target=10))
    with pytest.raises(ValueError):
        Q.purchasing_policy(dict(quantity=9), c)
    policy = Q.purchasing_policy(dict(quantity=10, max_age_days=3), c)
    assert Q.demand(2, policy) == 29
    specs = [dict(ref=r, mpn="X", qualification=dict(package="P")) for r in ("U1", "U2")]
    part = dict(mpn="X", package="P", footprint="L:F", manufacturer="M", lifecycle="active", source="sheet",
                datasheet=dict(file="d", sha256="hash", pin_check_by="a", land_check_by="b"))
    offer = dict(source="vendor", as_of=date.today().isoformat(), mpn="X", stock=30,
                 usd=[[1, 2], [30, 1]], assembly_usd=2)
    records = dict(U1=part, U2=dict(part, offers=[offer]))
    assert Q.basket(specs, records, policy, {"d": "hash"})["components_usd"] == 32
    offer["manufacturer"] = "wrong"
    assert Q.basket(specs, records, policy, {"d": "hash"})["components_usd"] is None


def test_repair_returns_and_pair_budget(tmp_path, monkeypatch):
    from collections import Counter
    from fluxplace import gaps
    import pytest
    old = [dict(kind="pair-skew", nets=["P", "N"], skew=.5)]
    assert gaps.skew_refusal(old, [dict(old[0], nets=["N", "P"], skew=.6)])
    assert gaps.skew_refusal(old, [dict(old[0], skew=None)])
    assert not gaps.skew_refusal(old, [dict(old[0], skew=.4)])
    a, b = tmp_path / "start", tmp_path / "end"
    for path in (a, b):
        path.write_text("(kicad_pcb)")
    cons = dict(repair_scope=dict(guard_returns=True))
    def counts(path, actual):
        assert actual is cons
        return Counter({("REF_PLANE_GAP", ("P" if path == a else "N",)): 1})
    monkeypatch.setattr(gaps, "_return_counts", counts)
    assert "REF_PLANE_GAP on N" in gaps.scope_refusal(a, b, gaps._repair_policy(cons))
    with pytest.raises(ValueError):
        gaps.scope_refusal(a, b, dict(max_added_vias=-1))


def test_arc_copper_loss_and_bend_margin(tmp_path):
    import math
    import pytest
    from fluxplace import engineering as e, boardfile
    board = tmp_path / "arc.kicad_pcb"
    board.write_text('''(kicad_pcb (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
        (net 1 "A") (arc (start 1 0) (mid -1 0) (end 0 1) (width 0.2) (layer "F.Cu") (net 1)))''')
    facts = boardfile.facts_from_file(str(board))
    assert facts["track_geom"][0]["len"] == pytest.approx(1.5*math.pi, abs=.0001)
    row = dict(net="A", amps=2, oz={"F.Cu": 1}, kind="loss")
    assert e.estimate(facts, row)[0] == pytest.approx(2*e.estimate(facts, dict(row, kind="drop"))[0])
    facts["vias"] = [dict(x=3, y=1, dia_mm=.6)]
    bend = dict(kind="bend_via_clearance", rect=[0,0,2,2], min=.8)
    assert e.estimate(facts, bend)[0] == pytest.approx(.7)
    assert e.check(facts, dict(engineering=dict(screen=[bend])))[0]["level"] == "FAIL"


def test_cam_archive_and_record(tmp_path):
    import zipfile
    from fluxplace import inspection as ins
    cam = tmp_path / "gerbers"
    cam.mkdir()
    layer = cam / "board.gtl"
    layer.write_bytes(b"aaaa")
    board = tmp_path / "board.kicad_pcb"
    for path in (board, tmp_path/"drc.json", tmp_path/"MANIFEST.txt"):
        path.touch()
    inventory = dict(gerbers=[layer.name])
    before = ins.export_record(board, tmp_path, inventory)
    with zipfile.ZipFile(tmp_path/"test.zip", "w") as z:
        z.write(layer, layer.name)
        assert not ins.archive_issues(z, tmp_path, inventory, {})
        layer.write_bytes(b"bbbb")
        z.writestr("stale.drl", b"x")
        errors = ins.archive_issues(z, tmp_path, inventory, {})
        assert len(errors) == 2 and "content mismatch" in errors[-1]
    assert before != ins.export_record(board, tmp_path, inventory)


def test_incomplete_corpus_and_route_findings():
    from fluxplace import corpus
    row = dict(inputs_unchanged=True, family="flex", blocks=[], metrics={"rr.verdict": "NOT READY"})
    sc = dict(generated="now", tool={"git_sha": "x"}, boards=dict(a=row))
    assert not corpus._incomplete(sc)
    assert corpus._history(sc, [])["families"]["flex"]["affected"] == 1
    row["metrics"]["error.parse.drc"] = 1
    assert corpus._incomplete(sc)
