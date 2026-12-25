"""layerplan: what each copper layer is for, whether the count is enough, when a search has stalled, and the question to the person."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import layerplan as LY, layerstacks as ST, routediag as RD


def grid(tmp_path, layers, nx=4, ny=4, links=2, pitch=8.0, supply="VA"):
    """nx x ny ICs on `layers` copper layers, each with ground, a supply and `links` signals to its right and lower neighbour."""
    nets = [["GND", supply] for _ in range(nx * ny)]
    for i in range(nx * ny):
        for j in [i + 1] * (i % nx < nx - 1) + [i + nx] * (i < nx * (ny - 1)):
            for k in range(links):
                nets[i].append(f"S{i}_{j}_{k}")
                nets[j].append(f"S{i}_{j}_{k}")
    body = "".join(PG.ic(f"U{i}", 5 + pitch * (i % nx), 5 + pitch * (i // nx), v, pitch=0.5) for i, v in enumerate(nets))
    w, h = pitch * nx + 2, pitch * ny + 2
    pts = [(0, 0), (w, 0), (w, h), (0, h)]
    edge = "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n'
                   for a, b in zip(pts, pts[1:] + pts[:1]))
    p = PG.board(tmp_path, body, edge=edge)
    t = open(p).read()
    old = t[t.index("(layers (0"):t.index("\n", t.index("(layers (0"))]
    ids = {"F.Cu": 0, "B.Cu": 2}
    new = " ".join(f'({ids.get(n, 2 + 2 * i)} "{n}" signal)' for i, n in enumerate(LY.names(layers)))
    open(p, "w").write(t.replace(old, f'(layers {new} (25 "Edge.Cuts" user))', 1))
    return p


def cons(planes=None, layers=6, amps=3.0, engine=True, **kw):
    c = {"flow": {"autoroute": {"enable": engine}}, "power": {"VA": {"pour": True, "current_a": amps}}}
    if planes is not None:
        c["preroute"] = {"plane_layers": list(planes), "signal_layers": [n for n in LY.names(layers) if n not in planes]}
    return dict(c, **kw)


# ------------------------------------------------------------------ 1 roles
def test_every_structure_keeps_the_rules_or_names_the_one_it_breaks():
    for n, rows in LY.STRUCTURES.items():
        for r in rows:
            assert len(r["stack"]) == n and set(r["stack"]) <= set("SGP") and r["stack"][0] == r["stack"][-1] == "S"
            assert LY.violations(r["stack"]) == r["gives_up"], r["stack"]
            assert r["when"]
        supply = [r["stack"].count("P") for r in rows]
        assert supply == sorted(supply)                              # the lightest first: structure() takes the first that will do


def test_the_rules_find_a_bad_structure():
    assert "signal without ground" in LY.violations("SPSSGS")
    assert "supply without ground" in LY.violations("SGSPSS")
    assert "planes not mirrored" in LY.violations("SGSSSS")
    assert LY.violations("SGSSSGS") == ["signal without ground", "three signal layers together"]


def test_structures_and_rules_rest_on_a_source_or_say_they_do_not():
    """A layer order of our own once stood in the table beside published ones."""
    rows = [r for rows in ST.STRUCTURES.values() for r in rows]
    for r in rows + list(ST.RULES.values()):
        assert r["costs"]
        assert r["cites"] or r["basis"] == ST.OWN
        for key, says in r["cites"] + r["against"]:
            assert says and ST.SOURCES[key][0] and ST.SOURCES[key][1].startswith("https://")
        assert bool(r["against"]) == bool(r["choose"]), r            # sources that disagree: both, and what decides
    assert all(r["basis"] != ST.OWN for r in rows)
    assert {g for r in rows for g in r["gives_up"]} <= set(ST.RULES)
    used = {k for r in rows + list(ST.RULES.values()) for k, _ in r["cites"] + r["against"]}
    assert set(ST.SOURCES) - used <= {"amd"}                         # amd: the ring estimate, docs/LAYERS.md
    for table in (LY.THRESHOLDS, LY.PLATEAU):
        assert all(v[-1].startswith(("our own measurement", "our own estimate")) for v in table.values())


def test_the_doc_shows_every_structure_and_source():
    t = open(os.path.join(os.path.dirname(__file__), "..", "docs", "LAYERS.md")).read()
    assert not [r["stack"] for rows in ST.STRUCTURES.values() for r in rows if f"| {LY.spell(r['stack'])} |" not in t]
    assert not [u for _, u in ST.SOURCES.values() if u not in t]


def test_structure_follows_the_supplies():
    assert LY.spell(LY.structure(6, 0)["stack"]) == "Sig/GND/Sig/Sig/GND/Sig"
    assert LY.spell(LY.structure(6, 1)["stack"]) == "Sig/GND/Sig/PWR/GND/Sig"
    assert LY.structure(6, 2)["stack"] == "SGPPGS"
    assert LY.structure(4, 2)["stack"] == "SGPS"                     # the most this count offers
    assert LY.structure(5) is None


def test_controlled_nets_get_layers_beside_ground():
    assert LY.controlled_layers("SGPS") == [0]                       # the back refers to the supply layer
    assert LY.controlled_layers("SGSPGS") == [0, 5, 2]               # beside a supply layer comes last
    b = {"copper": LY.names(4), "bbox": (0, 0, 10, 10), "zones": [
        {"net": net, "keepout": False, "layers": [l], "pts": [(0, 0), (10, 0), (10, 10), (0, 10)]} for net, l in (("GND", "In1.Cu"), ("VA", "In2.Cu"))]}
    c = {"preroute": {"plane_layers": ["In1.Cu", "In2.Cu"]},
         "pairs": {"USB": {"layers": ["F.Cu", "B.Cu"]}}}
    said = [f for f in LY.conflict(b, c) if f[1] == "LAYER_PAIR_NO_GROUND"]
    assert said and "B.Cu" in said[0][2].split(":")[0] and "F.Cu" not in said[0][2].split(":")[0]


def test_a_board_that_shows_nothing_gets_the_structure_of_its_supplies(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    assert LY.roles(B, cons())["stack"] == "SGSPGS" and LY.roles(B, cons(amps=0.2))["stack"] == "SGSSGS"
    assert LY.roles(B, cons())["source"] == "structure table"


def test_written_roles_win(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    r = LY.roles(B, cons(["In1.Cu", "In4.Cu"]))
    assert r["stack"] == "SGSSGS" and r["source"].startswith("[preroute]")


def test_a_supply_without_a_layer_is_said_before_routing(tmp_path):
    """Two ground planes, a supply of several amps as a pour: the engine laid it as a thin track over the signal layers and nothing said so."""
    B = RD.load(grid(tmp_path, 6))
    c = cons(["In1.Cu", "In4.Cu"])
    (level, code, text, d), = LY.conflict(B, c)
    assert (level, code) == ("FAIL", "LAYER_ROLES_NO_AREA") and d["propose"] == "SGSPGS"
    assert 'plane_layers = ["In1.Cu", "In3.Cu", "In4.Cu"]' in text and 'signal_layers = ["F.Cu", "In2.Cu", "B.Cu"]' in text
    assert LY.conflict(B, cons(["In1.Cu", "In3.Cu", "In4.Cu"])) == []            # the proposed lines cure it
    assert LY.conflict(B, cons(["In1.Cu", "In4.Cu"], engine=False))[0][0] == "WARN"      # that flow pours on the layers of its tracks


def test_a_narrow_pour_is_a_track_and_no_finding(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    assert LY.conflict(B, cons(["In1.Cu", "In4.Cu"], amps=0.3)) == []


def test_four_layers_have_no_area_layer_for_the_engine(tmp_path):
    B = RD.load(grid(tmp_path, 4))
    (_, _, text, d), = LY.conflict(B, cons(["In1.Cu", "In2.Cu"], layers=4))
    assert d["propose"] is None and "No structure of 4 layers" in text


def test_ready_carries_the_finding(tmp_path):
    from fluxplace import questions as QS, ready as RY
    p = grid(tmp_path, 6)
    c, detail = cons(["In1.Cu", "In4.Cu"]), {}
    ln = RY.layer_line({}, c, RD.load(p), QS.Session(p, c, {}, False, "ready"), detail)
    assert ln["status"] == "FAIL" and "LAYER_ROLES_NO_AREA" in ln["blockers"][0] and detail["layers"]["roles"]["In3.Cu"] == "S"


# ------------------------------------------------------------------ 2 enough
GOOD = ["In1.Cu", "In3.Cu", "In4.Cu"]


def test_the_same_wires_need_more_on_fewer_layers(tmp_path):
    B, c = RD.load(grid(tmp_path, 6, links=3)), cons(amps=0.2)
    m = LY.measure(B, c)
    share = {s: next(r["value"] for r in LY.judge(m, s, c)["rows"] if r["key"] == "wire") for s in ("SS", "SGGS", "SGSSGS")}
    assert share["SS"] == pytest.approx(share["SGGS"], rel=0.2) and share["SGSSGS"] < 0.6 * share["SGGS"]
    assert LY.judge(m, "SS", c, grow_mm=10)["rows"][0]["value"] < share["SS"]          # more room, less crowded


def test_verdict_goes_from_ok_to_tight_to_not_enough(tmp_path):
    B, c = RD.load(grid(tmp_path, 6, links=3)), cons(amps=0.2)
    wire = LY.assess(B, c)["rows"][0]["value"]
    at = lambda **k: LY.assess(B, dict(c, layer_plan=k))["level"]                                  # noqa: E731
    assert at(wire_tight=wire * 1.1) == LY.OK
    assert at(wire_tight=wire * 0.9, wire_short=wire * 1.1) == LY.TIGHT
    assert at(wire_tight=wire * 0.5, wire_short=wire * 0.9) == LY.SHORT


def test_a_supply_laid_as_a_track_takes_signal_room(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    m = LY.measure(B, cons())
    a, b = (LY.judge(m, s, cons()) for s in ("SGSPGS", "SGSSGS"))
    assert a["rows"][0]["value"] * 3 < b["rows"][0]["value"] * 4                         # as lengths: three signal layers against four
    assert next(r for r in b["rows"] if r["key"] == "supplies")["level"] == LY.SHORT


def test_supply_areas_that_crowd_their_layer_are_said(tmp_path):
    B = RD.load(grid(tmp_path, 6))
    level = lambda amps: next(r for r in LY.assess(B, cons(GOOD, amps=amps))["rows"] if r["key"] == "supplies")["level"]      # noqa: E731
    assert level(3) == LY.OK and level(30) == LY.TIGHT


def test_rings_and_pins_warn_and_never_refuse(tmp_path):
    B, c = RD.load(grid(tmp_path, 6)), cons(amps=0.2)
    m = dict(LY.measure(B, c), rings=[("U1", 9, 6)])
    assert LY.judge(m, "SGSSGS", c)["level"] == LY.TIGHT and "U1" in LY.summary(LY.judge(m, "SGSSGS", c))
    assert LY.judge(dict(m, rings=[], pins=10 ** 6), "SGSSGS", c)["level"] == LY.TIGHT
    for key, (_v, calibrated, why) in LY.THRESHOLDS.items():
        assert why and (calibrated or not key.endswith("_short")), key


def test_the_fewest_layers_come_first(tmp_path):
    B = RD.load(grid(tmp_path, 6, links=1))
    assert LY.assess(B, cons(amps=0.2, engine=False))["fewest"] == 2
    assert LY.assess(B, cons(amps=0.2, engine=False, pairs={"USB": {"impedance_diff": 90}}))["fewest"] == 4     # a pair wants ground beside it
    assert LY.assess(B, cons())["fewest"] == 6                                           # the engine wants three plane layers for an area
    assert "2 layers would do" in LY.summary(LY.assess(B, cons(amps=0.2, engine=False)))


# ------------------------------------------------------------------ 3 the stall
def log_of(best, start=100, again=60, rounds=400, steps=1.0):
    """An engine log whose conflicts fall to `best` in 40 rounds and stay above it; from `again` rounds later on in another order."""
    out = [f"units {start} blind pads 0", f"route 0: laid {start} in conflict {start} (900 places) sealed 0 pres 0.5 {steps:.1f}M steps 0.4 s"]
    for it in range(5, rounds, 5):
        left = max(best, start - (start - best) * it // 40) + (3 if it > 45 else 0)
        if it == 40 + again + 5:
            out.append(f"route {it - 1}: {left} left in conflict, start 1 in another order")
        out.append(f"route {it}: laid 20 in conflict {left} (99 places) sealed 0 pres 6.6 {steps:.1f}M steps {it}.0 s")
    return out


def read(lines, c=None, seconds=None):
    p = LY.Plateau(c or {}, seconds)
    return next((g for g in map(p.line, lines) if g), None), p


def test_a_stalled_search_is_seen_from_the_log():
    got, _ = read(log_of(12))
    need = LY.PLATEAU["plateau_rounds"][0]
    assert got["best"] == 12 and got["connections"] == 100 and need <= got["round"] - got["best_round"] < need + 10
    assert "12 of 100 connections" in LY.plateau_text(got)


def test_no_stall_while_conflicts_fall_or_before_a_new_start():
    assert read([f"route {i}: laid 9 in conflict {500 - i} (9 places) sealed 0 pres 6.6 1.0M steps {i}.0 s" for i in range(0, 495, 5)])[0] is None
    assert read(log_of(12, again=10 ** 6))[0] is None                  # the engine has not tried another order yet
    assert read([ln.replace("in conflict 3 ", "in conflict 0 ") for ln in log_of(0)])[0] is None       # nothing in conflict
    few = [ln.replace("1.0M", "0.0M") if ln.startswith("route ") and not ln.startswith("route 0:") else ln for ln in log_of(12)]
    assert read(few)[0] is None                                        # rounds that did no work are no evidence


def test_time_only_warns():
    got, p = read(log_of(12, again=10 ** 6), seconds=100)              # four times the time allowed
    assert got is None and p.warn.startswith("WARN half of the 100 s")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """A stand-in for the compiled engine that prints a stalled log and then hangs."""
    from fluxplace import autoroute as AR
    exe = tmp_path / "engine"
    exe.write_text("#!/bin/sh\ncat <<'X'\n" + "\n".join(log_of(12)) + "\nX\nexec sleep 60\n")
    exe.chmod(0o755)
    monkeypatch.setattr(AR, "binary", lambda cache=None: str(exe))
    return AR


def test_the_engine_is_stopped_on_the_plateau(tmp_path, engine):
    import time
    p, t0 = grid(tmp_path, 6), time.time()
    r = engine.repair(p, str(tmp_path / "o.kicad_pcb"), cons(GOOD), str(tmp_path))
    assert r["status"] == "not clean" and r["plateau"]["best"] == 12 and "stalled" in r["why"] and time.time() - t0 < 40
    assert LY.watch(cons(GOOD, layer_plan={"plateau_stop": False}), 10) is None
    c = cons(GOOD)
    c["flow"]["loop"] = {"enable": True}
    assert LY.watch(c, 10) is None                                     # the loop starts from the lay the engine writes at its end


# ------------------------------------------------------------------ 4 the question
def session(p, c, **kw):
    from fluxplace import questions as QS
    return QS.Session(p, c, kw.get("answers"), kw.get("assume", False), "test")


def crowded(tmp_path, planes=GOOD, **kw):
    """A board whose wires are over the limit on its present layers but not on two more."""
    p = grid(tmp_path, 6, links=3)
    c = cons(planes, **kw)
    B = RD.load(p)
    now = LY.assess(B, c)
    more = LY.judge(now["measured"], LY.structure(8, 1)["stack"], c)
    c["layer_plan"] = {"wire_tight": (now["rows"][0]["value"] + more["rows"][0]["value"]) / 2}
    return p, c, B


def test_the_question_ranks_the_ways_out_and_adds_layers_last(tmp_path):
    p, c, B = crowded(tmp_path)
    S = session(p, c)
    choice, state, v = LY.ask(S, B, c)
    (q,), keys = S.open, [o["choice"] for o in S.open[0]["options"]]
    assert state == "open" and v["level"] == LY.TIGHT and q["default"] == "keep"
    assert keys[0] == "keep" and keys[-1] == "layers-8" and any(k.startswith("grow-") for k in keys)
    text = {o["choice"]: o["consequence"] for o in q["options"]}
    assert "Sig/GND/Sig/PWR/GND/Sig/GND/Sig" in text["layers-8"] and "OK: wire" in text["layers-8"] and "cost x1.40" in text["layers-8"]
    assert all("cost x" in t for k, t in text.items() if k != "keep")


def test_other_roles_are_free_and_come_first(tmp_path):
    p = grid(tmp_path, 6)
    c, B = cons(["In1.Cu", "In4.Cu"]), RD.load(p)
    S = session(p, c)
    LY.ask(S, B, c)
    assert [o["choice"] for o in S.open[0]["options"]][1] == "roles-SGSPGS"
    qid = S.open[0]["id"]
    S = session(p, c, answers={qid: "roles-SGSPGS"})
    assert LY.ask(S, B, c)[1] == "answered" and not S.open
    done = S.apply(c, None)[0]
    assert done["preroute"]["plane_layers"] == GOOD and LY.conflict(B, done) == [] and c["preroute"]["plane_layers"] != GOOD


def test_an_answer_is_not_asked_twice_but_a_changed_board_is(tmp_path):
    p, c, B = crowded(tmp_path)
    qid = LY.question_id(B)
    S = session(p, c, answers={qid: "keep"})
    LY.ask(S, B, c)
    S.persist()
    S = session(p, c)
    assert LY.ask(S, B, c)[:2] == ("keep", "answered") and not S.open
    x0, y0, x1, y1 = B["bbox"]
    assert LY.question_id(dict(B, bbox=(x0, y0, x1 + 3, y1))) != qid and LY.question_id(B, {"best": 1}) != qid


def test_assumed_defaults_keep_the_layers_and_say_so(tmp_path):
    p, c, B = crowded(tmp_path)
    S, said = session(p, c, assume=True), []
    assert LY.ask(S, B, c)[:2] == ("keep", "assumed")
    assert S.gate(out=said.append) == 0 and "kept at 6 without an answer" in "\n".join(said) and "ASSUMED: layer-count:" in "\n".join(said)
    assert S.apply(c, None)[0]["preroute"] == c["preroute"]


def test_the_model_never_answers_for_the_person(tmp_path, monkeypatch):
    from fluxplace import decider as DC
    p, c, B = crowded(tmp_path, ai={"decide": "on"})
    monkeypatch.setattr(DC, "decide", lambda *a, **k: pytest.fail("asked the model"))
    S = session(p, c)
    assert LY.ask(S, B, c)[1] == "open"


def test_nothing_is_asked_when_the_layers_do(tmp_path):
    p, c = grid(tmp_path, 6, links=1), cons(GOOD)
    S = session(p, c)
    assert LY.ask(S, RD.load(p), c)[:2] == (None, "ok") and not S.open


def test_an_answer_that_changes_the_board_is_held_until_it_is_done(tmp_path):
    from fluxplace import ready as RY
    p, c, B = crowded(tmp_path)
    line = lambda **k: RY.layer_line({}, c, B, session(p, c, **k), {})                             # noqa: E731
    qid = LY.question_id(B)
    assert line()["status"] == "OPEN" and line(answers={qid: "keep"})["status"] == "WARN"
    assert line(answers={qid: "layers-8"})["status"] == "FAIL" and "not carried out" in line(answers={qid: "layers-8"})["blockers"][0]


def test_a_stalled_route_asks(tmp_path, engine, capsys):
    """`route` on its own: exit 3 with the ways out, and exit 1 once the person has said to keep the layers."""
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from types import SimpleNamespace
    import cli
    p, c = grid(tmp_path, 6), cons(GOOD)
    a = SimpleNamespace(board=p, out=str(tmp_path / "o.kicad_pcb"), guides=False, answer=[], assume_defaults=False)
    old = cli._route_gate, cli._text_ctx
    cli._route_gate, cli._text_ctx = (lambda *k, **q: None), (lambda a: (c, None))
    try:
        with pytest.raises(SystemExit) as e:
            cli.cmd_route(a)
        said = capsys.readouterr().out
        assert e.value.code == 3 and "layer-stall:6L" in said and "layers-8:" in said and "stalled" in said
        a.answer = [f"{LY.question_id(RD.load(p), True)}=keep"]
        with pytest.raises(SystemExit) as e:
            cli.cmd_route(a)
        assert e.value.code == 1 and "answered before: keep" in capsys.readouterr().out
    finally:
        cli._route_gate, cli._text_ctx = old
    assert LY.stalled({"conflicts": 3.0, "stopped": 1.0}) is None and LY.stalled({"conflicts": 3.0, "stopped": 0.0}) == {"best": 3}


def test_wires_are_not_judged_before_the_parts_are_placed(tmp_path):
    B, c = RD.load(grid(tmp_path, 6, links=3)), cons(GOOD, layer_plan={"wire_tight": 0.001, "wire_short": 0.002})
    assert LY.assess(B, c)["level"] == LY.SHORT
    for p in B["parts"].values():
        p["pos"] = (p["pos"][0] + 500, p["pos"][1])
    v = LY.assess(B, c)
    assert v["level"] == LY.OK and "not placed yet" in LY.summary(v) and v["fewest"] is None


def test_a_part_turned_by_45_degrees_does_not_stop_the_budget(tmp_path):
    """The box of a long pad at 45 degrees is wider than two pitches: no pad was left to count rings on, and the check ended in a ValueError."""
    from fluxplace import budget as BG
    pads = [PG.pad(i + 1, 0.5 * i, 0, f"N{i}", w=0.3, h=1.5, ang=45) for i in range(24)]
    assert BG.escape_rows(RD.load(PG.board(tmp_path, PG.fp("U1", 20, 20, pads))), {}) == []
