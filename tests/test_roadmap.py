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
