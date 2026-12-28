"""looppieces: the repair loop on real boards with the pieces of this tree; faults are planted into laid boards, KiCad judges the end."""
import json
import math
import os
import shutil
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
import test_autoroute as TA
from fluxplace import coplace as CP, autoroute as AR, loop as L, looppieces as LP

pcbnew = pytest.importorskip("pcbnew")
pytestmark = [TA.needs_rust, TA.needs_cli]
COURT = (-1.5, -0.8, 1.5, 0.8)


def cons(seconds=150, **kw):
    c = TA.cons(seconds=5, **kw)
    c["flow"]["loop"] = {"enable": True, "seconds": seconds, "threads": 4, "seed": 1}
    return c


def without_signoff(c, files, origin, budget, drop=("signoff", "look", "silk")):
    """The pieces of this tree but the electrical checks and the texts: what is left can pass or fail on a board without supplies
    whose generator puts every reference on its pads.  One other seed is tried to make a passed board better, so that a test ends
    when the work is done and not when the time is over."""
    p = LP.today(c, files, origin, budget)
    seed = [LP.lay_all(files, c, 1, budget, L.OPTIMIZE, top=1)]
    return p._replace(checks=[k for k in p.checks if k.name not in drop], repairs=[r for r in p.repairs if r.rung != L.OPTIMIZE] + seed)


def with_silk(c, files, origin, budget):
    return without_signoff(c, files, origin, budget, drop=("signoff", "look"))


def laid(tmp_path, board, c):
    """`board` laid once and clean: the place to plant a fault."""
    out = str(tmp_path / "laid.kicad_pcb")
    r = AR.repair(board, out, c, str(tmp_path))
    assert r["status"] == "ran" and TA.violations(out) == ({}, 0)
    return out


def edit(path, change):
    b = pcbnew.LoadBoard(path)
    change(b)
    b.Save(path)
    return path


def track(b, net, a, c, width=0.2, layer="F.Cu"):
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(a[0]), pcbnew.FromMM(a[1])))
    t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(c[0]), pcbnew.FromMM(c[1])))
    t.SetWidth(pcbnew.FromMM(width))
    t.SetLayer(b.GetLayerID(layer))
    t.SetNet(b.FindNet(net))
    b.Add(t)


def via(b, net, at, dia=0.6, drill=0.3):
    v = pcbnew.PCB_VIA(b)
    v.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(at[0]), pcbnew.FromMM(at[1])))
    v.SetWidth(pcbnew.FromMM(dia))
    v.SetDrill(pcbnew.FromMM(drill))
    v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    v.SetNet(b.FindNet(net))
    b.Add(v)


def loop(tmp_path, board, c, pieces=without_signoff):
    out, log = str(tmp_path / "out.kicad_pcb"), []
    code = LP.command(board, out, c, pieces=pieces, log=log.append)
    rec = json.load(open(str(tmp_path / "out.route.json")))["loop"]
    return code, rec, out, log


def faults(path):
    return [f["rule"] for f in LP.report_findings(LP.kicad_reports(LP.Files(os.path.dirname(path) + "/k"))(path)) if f["hard"]]


def test_a_report_row_becomes_a_finding_with_nets_place_and_the_missing_amount():
    v = {"type": "clearance", "severity": "error", "description": "Clearance violation (netclass 'Default' clearance 0.2000 mm; actual 0.0500 mm)",
         "items": [{"uuid": "u1", "description": "Track [A] on F.Cu, length 1.0000 mm", "pos": {"x": 3.0, "y": 2.0}},
                   {"uuid": "u2", "description": "Pad 2 [B] of R1 on F.Cu", "pos": {"x": 3.5, "y": 2.0}}]}
    f = LP.report_findings({"violations": [v], "unconnected_items": [dict(v, type="unconnected_items", severity="warning")]})
    assert f[0]["kind"] == "drc" and f[0]["nets"] == ["A", "B"] and f[0]["refs"] == ["R1"] and f[0]["box"] == [3.0, 2.0, 3.5, 2.0]
    assert f[0]["missing"] == pytest.approx(0.75) and f[0]["action"] == "net" and f[0]["hard"]
    assert f[1]["kind"] == "open" and f[1]["hard"] and f[1]["rule"] == "unconnected_items"


def test_a_clean_board_passes_without_a_round(tmp_path):
    code, rec, out, _ = loop(tmp_path, TA.crossing(tmp_path), cons())
    assert code == 0 and rec["state"] == L.PASSED and faults(out) == [] and os.path.exists(str(tmp_path / "out.loop" / "state.json"))
    assert os.path.exists(str(tmp_path / "out.review-request.md"))


def test_without_the_electrical_checks_the_end_is_not_checked_and_says_what_is_missing(tmp_path, capsys):
    code, rec, out, _ = loop(tmp_path, TA.crossing(tmp_path), cons(), pieces=LP.today)
    try:
        import fluxplace.signoff                                                     # noqa: F401
        want = "[flow.signoff] enable"
    except ImportError:
        want = "fluxplace/signoff.py is not in this tree"
    assert code == 1 and rec["state"] == L.NOT_CHECKED and {"check": "signoff", "missing_input": want} in rec["not_checked"]
    assert {u["check"] for u in rec["not_checked"]} <= {"signoff", "look"}           # each only while its module is not in the tree
    assert faults(out) == [] and "not checked: signoff: needs " + want in capsys.readouterr().out


def test_a_track_too_close_and_an_open_net_are_laid_again(tmp_path):
    c = cons()
    b = laid(tmp_path, TA.crossing(tmp_path), c)

    def plant(bd):
        for t in [t for t in bd.GetTracks() if t.GetNetname() == "B"]:
            bd.Delete(t)                                                            # net B is open
        track(bd, "A", (2.0, 8.45), (4.5, 8.45))                                   # a stray track 0.1 mm beside the pads of R2
    edit(b, plant)
    assert {"clearance", "unconnected_items"} <= set(faults(b)) or "shorting_items" in faults(b)
    work = tmp_path / "w"
    work.mkdir()
    lp_files = LP.Files(str(work))
    rec = L.Loop(without_signoff(c, lp_files, b, LP.Budget(150)), seconds=150).run(b)
    assert rec["state"] == L.PASSED and faults(rec["board"]) == []
    assert {h["step"].split("#")[0] for h in rec["history"] if h["kept"] and h["target"] != "-"} <= {"net:coplace-through", "net:scoperoute-group", "net:scoperoute-nets", "area:scoperoute-area"}
    assert rec["learned"]["cured"]


def test_a_hole_too_near_the_bar_of_a_net_tie_is_cured(tmp_path):
    c = cons()
    b = laid(tmp_path, TA.tie(tmp_path), c)
    edit(b, lambda bd: via(bd, "S", (10.0, 5.95)))                                  # its hole 0.3 mm from the bar of GA and GB
    assert faults(b)
    work = tmp_path / "w"
    work.mkdir()
    rec = L.Loop(without_signoff(c, LP.Files(str(work)), b, LP.Budget(150)), seconds=150).run(b)
    assert rec["state"] == L.PASSED and faults(rec["board"]) == []


def close_parts(tmp_path):
    """Two parts whose courtyards overlap by half a millimetre, and a third to reach."""
    body = (PG.two("R1", 4, 3, "A", "B", court=COURT) + PG.two("R2", 6.5, 3, "B", "C", court=COURT) + PG.two("R3", 12, 7, "C", "A", court=COURT))
    return TA.make(tmp_path, body, (16, 10), layers=2)


def test_parts_too_close_are_pushed_apart_and_their_nets_laid_again(tmp_path):
    code, rec, out, _ = loop(tmp_path, close_parts(tmp_path), cons())
    assert code == 0 and rec["state"] == L.PASSED and faults(out) == []
    assert any(h["kept"] and h["step"].startswith("parts:push-apart") for h in rec["history"])


def test_a_run_out_of_time_keeps_the_best_board_and_is_continued_with_more(tmp_path):
    b, c = close_parts(tmp_path), cons(seconds=0)
    code, rec, out, log = loop(tmp_path, b, c)
    assert code == 1 and rec["state"] == L.BUDGET and rec["next"].startswith("parts:push-apart#0 on drc|courtyards_overlap")
    assert [f["rule"] for f in rec["left"] if f["hard"]] == ["courtyards_overlap"] and faults(out) == ["courtyards_overlap"]
    assert any("first lay" in ln for ln in log)
    c["flow"]["loop"].update(seconds=150, threads=2)
    code, rec, out, log = loop(tmp_path, b, c)
    assert any("continuing at round 0" in ln for ln in log) and not any("first lay" in ln for ln in log)
    assert code == 0 and rec["state"] == L.PASSED and faults(out) == []
    c["flow"]["loop"]["seed"] = 2
    code, rec, out, log = loop(tmp_path, b, c)
    assert any("first lay" in ln for ln in log) and code == 0                        # another seed is another run


def test_the_place_flow_pushes_parts_apart_in_the_board_and_lays_no_copper(tmp_path):
    b = close_parts(tmp_path)
    assert LP.stage_step(b, {"flow": {}}) is None                                    # off: nothing happens
    rec = LP.stage_step(b, cons(), log=lambda m: None)
    assert rec["state"] == L.PASSED and rec["exit"] == 0 and "courtyards_overlap" not in faults(b)
    assert not list(pcbnew.LoadBoard(b).GetTracks()) and [h["step"] for h in rec["history"] if h["kept"]] == ["parts:push-apart#0"]


def test_a_placement_that_cannot_be_repaired_ends_with_what_is_left(tmp_path):
    body = PG.two("R1", 4, 3, "A", "B", court=COURT, locked=True) + PG.two("R2", 4.5, 3, "B", "A", court=COURT, locked=True)
    b = TA.make(tmp_path, body, (16, 10), layers=2)
    rec = LP.stage_step(b, cons(), log=lambda m: None)
    assert rec["state"] == L.EXHAUSTED and rec["exit"] == 1 and [f["rule"] for f in rec["left"]] == ["courtyards_overlap"]
    assert rec["cannot"] == {"parts:push-apart": 1, "placement:fastplace-seed": 1} or rec["cannot"]["parts:push-apart"] >= 1


def test_a_finding_of_the_electrical_checks_keeps_rule_place_amount_and_cure():
    f = LP._signoff_finding({"rule": "PDN_NECK", "limit": 0.5, "actual": 0.3, "net": "VA", "items": ["U1", "U2.1"], "at": [10, 5], "action": "widen"}, True)
    assert (f["kind"], f["rule"], f["nets"], f["refs"], f["at"], f["action"]) == ("electrical", "PDN_NECK", ["VA"], ["U1", "U2"], [10, 5], "net")
    assert f["missing"] == pytest.approx(0.4) and f["hard"]
    g = LP._signoff_finding({"rule": "HEAT_PART", "limit": 125.0, "actual": 150.0, "items": ["Q1"], "at": [3, 3], "action": "add_copper"}, False)
    assert (g["kind"], g["action"], g["hard"]) == ("heat", "adjust", False)
    assert LP._signoff_finding({"rule": "FAB_ANNULAR", "action": "change_footprint"}, True)["kind"] == "making"
    assert [LP._signoff_finding({"rule": r, "action": "move"}, True)[k] for r, k in (("NET_OPEN", "kind"), ("MASK_DAM", "kind"), ("XTALK", "action"))] == [
        "open", "making", "parts"]


def test_what_the_electrical_checks_could_not_check_is_handed_on_with_its_reason(monkeypatch):
    import sys
    import types
    result = {"hard": [{"rule": "PDN_NECK", "limit": 0.5, "actual": 0.3, "net": "VA", "items": ["U1.1"], "at": [1, 2], "action": "widen"}],
              "soft": [{"rule": "ROUTE_VIAS", "limit": 2, "actual": 4, "net": "S", "items": [], "at": [3, 4], "action": "reroute"}],
              "not_checked": [{"check": "pdn", "net": "VB", "why": "no current given for the rail"}]}
    fake = types.SimpleNamespace(config=lambda cons: {"enable": True}, check=lambda board, cons, work=None: result)
    monkeypatch.setitem(sys.modules, "fluxplace.signoff", fake)
    monkeypatch.setattr(sys.modules["fluxplace"], "signoff", fake, raising=False)
    got = LP.signoff_check({}, None).run("b", None)
    assert [(f["rule"], f["hard"], f["action"]) for f in got["findings"]] == [("PDN_NECK", True, "net"), ("ROUTE_VIAS", False, "net")]
    assert got["not_checked"] == [{"check": "signoff:pdn", "missing_input": "no current given for the rail", "net": "VB"}]


def test_what_only_kicad_finds_goes_back_in_and_is_written_down_as_an_escape(tmp_path):
    c = cons()
    b = laid(tmp_path, TA.crossing(tmp_path), c)
    edit(b, lambda bd: [track(bd, "A", (3.5, 8.0), (3.5, 8.45)), track(bd, "A", (3.5, 8.45), (2.0, 8.45))])     # a stub of A 0.1 mm below the pad of B
    assert faults(b) == ["clearance"]
    work = tmp_path / "w"
    work.mkdir()
    files = LP.Files(str(work))
    p = without_signoff(c, files, b, LP.Budget(150))
    report = LP.kicad_reports(files)

    def opens_only(board, scope):                                                    # an own check that is blind to clearances
        return {"findings": [f for f in LP.report_findings(report(board)) if f["kind"] == "open"], "scope": None, "not_checked": []}
    p = p._replace(checks=[L.Check("drc", opens_only)] + [k for k in p.checks if k.name != "drc"])
    log = []
    rec = L.Loop(p, seconds=150, log=log.append).run(b)
    assert [(e["rule"], e["nets"]) for e in rec["escapes"]] == [("clearance", ["A", "B"])]
    assert any("final judge: " in ln and "did not report" in ln for ln in log)
    assert rec["state"] == L.PASSED and faults(rec["board"]) == []


def test_without_a_clean_first_lay_the_start_is_the_rough_lay_only_when_it_is_nearer_to_the_end(tmp_path, monkeypatch):
    c, log = cons(), []
    bare = TA.crossing(tmp_path)
    rough = laid(tmp_path, bare, c)
    edit(rough, lambda bd: [track(bd, "A", (3.5, 8.0), (3.5, 8.45)), track(bd, "A", (3.5, 8.45), (2.0, 8.45))])
    files = LP.Files(str(tmp_path / "w"))
    open(os.path.join(files.work, "autoroute.sol"), "w").close()
    monkeypatch.setattr(LP, "_whole", lambda *a: (None, {"status": "not clean"}))
    monkeypatch.setattr(AR, "apply", lambda board, sol, out, keep=(): shutil.copyfile(rough, out))
    start = LP._first(files, c, bare, LP.Budget(100), log.append)()
    assert start != bare and faults(start) == ["clearance"] and "starting from the last one" in log[-1]     # one fault against four open
    worse = str(tmp_path / "worse.kicad_pcb")
    shutil.copyfile(bare, worse)
    edit(worse, lambda bd: track(bd, "A", (3.5, 8.45), (2.0, 8.45)))
    monkeypatch.setattr(AR, "apply", lambda board, sol, out, keep=(): shutil.copyfile(worse, out))
    assert LP._first(files, c, bare, LP.Budget(100), log.append)() == bare                   # five faults against four: the input stays
    assert [n for n in os.listdir(files.work) if n.endswith(".kicad_pcb")] == [os.path.basename(start)]
    gaps = str(tmp_path / "gaps.kicad_pcb")
    shutil.copyfile(rough, gaps)
    edit(gaps, lambda bd: [track(bd, "A", (2.8 - 0.12 * i, 8.45), (2.68 - 0.12 * i, 8.45)) for i in range(5)])
    assert len(faults(gaps)) > len(faults(bare)) and set(faults(gaps)) == {"clearance"}
    monkeypatch.setattr(AR, "apply", lambda board, sol, out, keep=(): shutil.copyfile(gaps, out))
    assert LP._first(files, c, bare, LP.Budget(100), log.append)() != bare                   # more faults, but narrow gaps against open nets


def test_a_net_that_owns_a_filled_area_is_never_taken_out_whole(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(LP, "_scoped", lambda files, cons, seed, budget, board, **scope: asked.append(scope) or (None, {}))
    item = {"description": "Zone [GND] on F.Cu", "pos": {"x": 5, "y": 5}}
    f = LP._finding({"type": "starved_thermal", "severity": "error", "items": [item]})
    gap = LP._finding({"items": [item, {"description": "Pad 1 [S1] of R1", "pos": {"x": 6, "y": 5}}]}, True)
    files = LP.Files(str(tmp_path / "w"))
    bare = TA.supplies(tmp_path, seed=1, nx=2, ny=2)
    assert files.pours(bare) == set() and "GND" in files.pours(laid(tmp_path, bare, TA.cons(("In1.Cu", "In2.Cu"))))   # the lay makes the areas
    files._pours["b"] = {"GND"}
    assert (f["nets"], f["action"]) == (["GND"], "adjust")
    assert LP.lay_nets(files, cons(), 1, LP.Budget(9)).run("b", f, 0, None) is None and asked == []
    LP.lay_group(files, cons(), 1, LP.Budget(9)).run("b", dict(gap, like=[f]), 0, None)
    LP.lay_area(files, cons(), 1, LP.Budget(9)).run("b", f, 0, None)
    assert asked == [{"nets": ["S1"]}, {"area": (3.0, 3.0, 7.0, 7.0)}]


def test_a_first_lay_whose_engine_is_killed_leaves_the_input_as_the_start(tmp_path, monkeypatch):
    def killed(*a):
        raise RuntimeError("autoroute engine failed (exit -9)")
    bare, log = TA.crossing(tmp_path), []
    monkeypatch.setattr(LP, "_whole", killed)
    assert LP._first(LP.Files(str(tmp_path / "w")), cons(), bare, LP.Budget(100), log.append)() == bare
    assert log == ["loop: first lay failed to run: autoroute engine failed (exit -9)"]


def test_a_poor_number_of_the_look_is_a_soft_finding_at_its_worst_place():
    m = {"numbers": {"short_segments": {"value": 0.25, "of": 90, "worst": [{"at": [12.0, 3.5], "what": "A 0.1 mm"}]}, "detour": {"value": 1.2, "of": 40}}}
    got = LP.look_findings(m, {"short_segments": 0.18, "detour": 1.0})
    assert [(f["kind"], f["rule"], f["hard"], f["at"], f["items"], round(f["missing"], 2)) for f in got] == [
        ("look", "short_segments", False, [12.0, 3.5], ["A 0.1 mm"], 0.82)]


def silk_fails(board):
    from fluxplace import silk as SK
    return sorted(f["code"] for f in SK.run_check(board, cons())[2] if f["level"] == "FAIL")


def test_a_text_on_a_pad_is_moved_and_neither_parts_nor_copper_change(tmp_path):
    c = cons()
    b = laid(tmp_path, TA.crossing(tmp_path), c)
    assert "SILK_OVER_PAD" in silk_fails(b)                                          # the generator puts every reference on its pads
    code, rec, out, _ = loop(tmp_path, b, c, pieces=with_silk)
    kept = [h for h in rec["history"] if h["kept"] and h["target"] != "-"]
    assert rec["state"] == L.PASSED and code == 0 and kept[0]["step"] == "adjust:silk-fit#0" and kept[0]["target"].startswith("silk|SILK_OVER_PAD")
    assert silk_fails(out) == [] and faults(out) == []
    places = lambda p: sorted((f.GetReference(), f.GetPosition().x, f.GetPosition().y) for f in pcbnew.LoadBoard(p).GetFootprints())   # noqa: E731
    alone = LP.fit_silk(LP.Files(str(tmp_path / "s")), c).run(b, {"kind": "silk"}, 0, None)["board"]
    assert silk_fails(alone) == [] and LP.copper_cost(alone) == LP.copper_cost(b) and places(alone) == places(b)
    assert rec["learned"]["cured"]["silk|SILK_OVER_PAD"]["adjust"] == [1, 1]


TOML = """[flow.autoroute]
enable = true
threads = 4
seconds = 5
seed = 1
"""


def route(tmp_path, capsys, text):
    import cli
    b, out = TA.crossing(tmp_path), str(tmp_path / "o.kicad_pcb")
    (tmp_path / "c.toml").write_text(text)
    with pytest.raises(SystemExit) as e:
        cli.main(["route", "--board", b, "--constraints", str(tmp_path / "c.toml"), "--out", out])
    return e.value.code, json.load(open(str(tmp_path / "o.route.json"))), capsys.readouterr().out


def test_the_route_command_runs_the_loop_only_when_the_constraints_switch_it_on(tmp_path, capsys):
    code, rec, text = route(tmp_path, capsys, TOML)
    assert code == 0 and "loop" not in rec and "loop:" not in text                  # off: the command is what it was
    code, rec, text = route(tmp_path, capsys, TOML + "\n[flow.loop]\nenable = true\nseconds = 150\n")
    assert rec["loop"]["state"] == L.NOT_CHECKED and code == 1                       # honest until the electrical checks are switched on
    assert "route: not checked: signoff: needs " in text and "route: loop NOT_CHECKED after " in text
    assert faults(str(tmp_path / "o.kicad_pcb")) == [] and os.path.exists(str(tmp_path / "o.loop" / "learned.json"))
    assert not silk_fails(str(tmp_path / "o.kicad_pcb"))                             # the texts were on the pads: fitted on the way


def test_a_group_lay_that_keeps_being_kept_takes_twice_as_many_findings(monkeypatch):
    took = []
    monkeypatch.setattr(LP, "_laid_nets", lambda files, cons, seed, budget, board, nets: took.append(len(nets)) or {"board": "b", "changed": {"nets": nets}})
    monkeypatch.setattr(LP, "_to_lay", lambda files, board, f: f["nets"])
    lay = LP.lay_group(None, {}, 1, None)
    like = [{"nets": [f"N{i}"]} for i in range(2000)]
    for streak in (0, 1, 2, 9):
        lay.run("b", {"nets": ["N"], "like": like, "streak": streak}, 0, [])
    assert took == [LP.GROUP_NETS, 2 * LP.GROUP_NETS, 4 * LP.GROUP_NETS, LP.GROUP_NETS << LP.GROUP_GROWS]


def pour(b, net, box, clearance=0.25, layer="F.Cu"):
    """A filled area the way the engine writes it."""
    z = pcbnew.ZONE(b)
    z.SetLayer(b.GetLayerID(layer))
    z.SetNet(b.FindNet(net))
    z.SetLocalClearance(pcbnew.FromMM(clearance))
    z.SetMinThickness(pcbnew.FromMM(0.2))
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
    z.SetThermalReliefGap(pcbnew.FromMM(0.2))
    z.SetThermalReliefSpokeWidth(pcbnew.FromMM(0.3))
    z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
    z.Outline().NewOutline()
    x0, y0, x1, y1 = box
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        z.Outline().Append(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
    b.Add(z)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())


def starved(tmp_path, more=()):
    """A ground pad with pads of other nets on three sides: one spoke into the area, room for a second one only at a slant."""
    pads = [PG.pad("1", 0, 0, "GND"), PG.pad("2", 0, -0.95, "A", 0.2, 0.5), PG.pad("3", 0, 0.95, "B", 0.2, 0.5), PG.pad("4", 0.95, 0, "C", 0.5, 0.2)]
    b = TA.make(tmp_path, PG.fp("U1", 8, 6, pads + list(more)) + PG.two("R1", 13, 9, "GND", "S"), (16, 12), layers=2)
    return edit(b, lambda bd: pour(bd, "GND", (1, 1, 15, 11)))


def pocket(tmp_path):
    """A ground pad that reaches its net by its own track through a slot too narrow for the area; its one spoke goes into a pocket
    of the area that pads of other nets wall in."""
    pads = [PG.pad("1", 0, 0, "GND"), PG.pad("2", 1.125, -0.72, "A", 2.95, 0.3), PG.pad("3", 1.125, 0.72, "B", 2.95, 0.3),
            PG.pad("4", 2.97, 0, "C", 0.3, 1.2), PG.pad("5", -1.0, -0.47, "D", 0.8, 0.3), PG.pad("6", -1.0, 0.47, "E", 0.8, 0.3)]
    b = TA.make(tmp_path, PG.fp("U1", 8, 6, pads) + PG.two("R1", 13, 9, "GND", "S"), (16, 12), layers=2)

    def lay(bd):
        track(bd, "GND", (8, 6), (7, 6))                                            # ends in the slot: KiCad counts no spoke for it
        track(bd, "GND", (7, 6), (5.5, 6))
        pour(bd, "GND", (1, 1, 15, 11))
    return edit(b, lay)


def thermal(tmp_path, b):
    work = tmp_path / "w"
    work.mkdir()
    rec = L.Loop(without_signoff(cons(), LP.Files(str(work)), b, LP.Budget(150)), seconds=150).run(b)
    kept = [h["step"].split("#")[0] for h in rec["history"] if h["kept"] and h["target"] != "-"]
    u1 = pcbnew.LoadBoard(rec["board"]).FindFootprintByReference("U1").FindPadByNumber("1")
    return rec, kept, u1, [t for t in pcbnew.LoadBoard(rec["board"]).GetTracks() if t.GetNetname() == "GND"]


def test_a_pad_with_one_spoke_into_its_area_gets_an_own_spoke_where_there_is_room(tmp_path):
    b = starved(tmp_path)
    assert faults(b) == ["starved_thermal"]
    rec, kept, pad, tracks = thermal(tmp_path, b)
    assert rec["state"] == L.PASSED and faults(rec["board"]) == [] and kept == ["adjust:thermal"]
    assert len(tracks) == 1 and pad.GetLocalZoneConnection() != pcbnew.ZONE_CONNECTION_NONE
    assert 0.5 < tracks[0].GetLength() / 1e6 <= LP.SPOKE_REACH_MM and tracks[0].GetStart() == pad.GetPosition()


def test_a_pad_with_its_own_track_whose_only_spoke_goes_into_a_pocket_is_taken_off_the_area(tmp_path):
    b = pocket(tmp_path)
    assert faults(b) == ["starved_thermal"]
    rec, kept, pad, tracks = thermal(tmp_path, b)
    assert rec["state"] == L.PASSED and faults(rec["board"]) == [] and kept == ["adjust:thermal"]
    assert len(tracks) == 2 and pad.GetLocalZoneConnection() == pcbnew.ZONE_CONNECTION_NONE
    assert TA.violations(rec["board"]) == ({}, 0)                                    # the pad still reaches its net: by its track


def test_a_supply_pad_shut_off_from_its_area_on_four_sides_gets_an_own_track_between_its_neighbours(tmp_path):
    side = [PG.pad("5", -0.95, 0, "D", 0.5, 0.2)]
    b = starved(tmp_path, more=side)
    assert TA.violations(b)[1] == 1 and "starved_thermal" not in faults(b)           # no spoke fits: the pad is open
    rec, kept, pad, tracks = thermal(tmp_path, b)
    assert rec["state"] == L.PASSED and faults(rec["board"]) == [] and TA.violations(rec["board"]) == ({}, 0)
    assert kept == ["net:to-area"] and len(tracks) == 1 and pad.HitTest(tracks[0].GetStart())
    s, e = tracks[0].GetStart(), tracks[0].GetEnd()
    assert e.x != s.x and e.y != s.y                                                 # it leaves at a slant between two neighbours


def test_an_engine_that_does_not_end_is_ended_at_the_loops_time(tmp_path, monkeypatch):
    from fluxplace import scoperoute as SR
    monkeypatch.setattr(LP, "KILL_AFTER_S", 0.2)
    monkeypatch.setattr(SR, "run", lambda *a, **k: subprocess.run(["sleep", "60"], check=True))
    AR.binary()                                                                      # the build is no part of a step's time
    t0 = time.monotonic()
    with pytest.raises(L.FAILS):                                                     # the loop counts such a step as one that offered nothing
        LP._scoped(LP.Files(str(tmp_path)), cons(), 1, LP.Budget(0.5), "b.kicad_pcb", nets=["A"])
    assert time.monotonic() - t0 < 10


def boxed(tmp_path):
    """A fine pin between its two neighbours, the large pad of its part behind it and two small parts in front of it that leave
    0.37 mm between them where a track needs 0.39: its track was laid across the pads of the nearer one.  The small parts hang on
    a ground area on the back by their own holes."""
    pins = [PG.pad(str(i + 1), -2.0, -0.75 + 0.5 * i, n, 0.8, 0.3) for i, n in enumerate(("V1", "S", "V2", "T"))]
    body = PG.fp("U1", 10, 6, pins + [PG.pad("5", 0.15, 0, "GND", 2.8, 2.8)])
    body += PG.two("C1", 6.7, 5.58, "GND", "V1", court=(-0.9, -0.3, 0.9, 0.3)) + PG.two("C2", 6.7, 6.45, "GND", "V2", court=(-0.9, -0.3, 0.9, 0.3))
    b = TA.rules(TA.make(tmp_path, body + PG.two("R1", 3, 5.75, "X", "S"), (14, 12), layers=2))

    def lay(bd):
        track(bd, "V1", (8.0, 5.25), (7.2, 5.4))
        track(bd, "V2", (8.0, 6.25), (7.2, 6.3))
        for y, to in ((5.58, 4.7), (6.45, 7.2)):
            track(bd, "GND", (6.2, y), (6.2, to))
            via(bd, "GND", (6.2, to), 0.45, 0.2)
        via(bd, "GND", (10.15, 6.0), 0.45, 0.2)
        track(bd, "S", (8.0, 5.75), (3.5, 5.75), 0.13)
        pour(bd, "GND", (1, 1, 13, 11), 0.2, "B.Cu")
    return edit(b, lay)


def test_a_fine_pin_boxed_in_gets_room_by_a_shifted_small_part_whose_feed_moves_with_it(tmp_path, monkeypatch):
    b = boxed(tmp_path)
    assert faults(b) and set(faults(b)) <= {"shorting_items", "clearance"} and TA.violations(b)[1] == 0     # nothing open: the engine's "nearly"
    monkeypatch.setattr(LP, "VARIATIONS", 1)                                         # one try per rung on the way up: a short test
    c, work = cons(300), tmp_path / "w"
    c["flow"]["autoroute"]["seconds"] = 3
    work.mkdir()
    was = {r: pcbnew.LoadBoard(b).FindFootprintByReference(r).GetPosition() for r in ("U1", "C1", "C2", "R1")}
    rec = L.Loop(without_signoff(c, LP.Files(str(work)), b, LP.Budget(300)), seconds=300).run(b)
    kept = [h["step"].split("#")[0] for h in rec["history"] if h["kept"] and h["target"] != "-"]
    assert rec["state"] == L.PASSED and faults(rec["board"]) == [] and TA.violations(rec["board"]) == ({}, 0)
    assert kept[-1] in ("parts:coplace", "parts:coplace-group", "parts:make-room")
    assert all(h["hard"] for h in rec["history"] if h["target"] != "-" and not h["step"].startswith("parts:"))       # no lay of the net, the area or the board cures it
    bd = pcbnew.LoadBoard(rec["board"])
    moved = [r for r in was if bd.FindFootprintByReference(r).GetPosition() != was[r]]
    assert moved == ["C1"]
    pad = bd.FindFootprintByReference("C1").FindPadByNumber("1")
    assert any(t.GetClass() == "PCB_TRACK" and t.GetNetname() == "GND" and pad.HitTest(t.GetStart()) for t in bd.GetTracks())


def test_a_part_the_constraints_hold_is_not_shifted_to_make_room(tmp_path):
    b = boxed(tmp_path)
    c, files = cons(), LP.Files(str(tmp_path / "w"))
    f = [f for f in LP.report_findings(LP.kicad_reports(files)(b)) if f["hard"]][0]
    bd = pcbnew.LoadBoard(b)
    held = lambda: LP.Files(str(tmp_path / "h")).fixed(b, c)                         # noqa: E731
    assert {p.GetReference() for p in LP._beside(bd, f, held())} == {"C1", "C2"}
    c["lock"] = {"at": {"C1": [6.7, 5.58], "C2": [6.7, 6.45]}}
    assert LP._beside(bd, f, held()) == []
    p = without_signoff(c, files, b, LP.Budget(30))
    rec = L.Loop(p._replace(repairs=[r for r in p.repairs if r.name == "make-room"]), seconds=30).run(b)
    LP._name_locks(files, rec)                                                       # the fault that is left names the lock
    assert rec["state"] != L.PASSED and rec["left"][0]["hard"] and rec["left"][0].get("held") == ["C1", "C2"]


@pytest.mark.parametrize("off,free", [(1.5, True), (2.1, False)])
def test_no_shift_takes_a_part_further_than_the_limit_from_where_the_run_began(tmp_path, off, free):
    """The two small parts stand `off` mm beside their first place already: over the limit every further step is one too many."""
    b, c, files = boxed(tmp_path), cons(), LP.Files(str(tmp_path / "w"))

    def back(bd):
        for ref in ("C1", "C2"):
            q = bd.FindFootprintByReference(ref)
            q.SetPosition(q.GetPosition() + pcbnew.VECTOR2I(pcbnew.FromMM(-off), 0))
    first = str(tmp_path / "first.kicad_pcb")
    shutil.copy(b, first)
    files.start(edit(first, back))
    f = [f for f in LP.report_findings(LP.kicad_reports(files)(b)) if f["hard"]][0]
    budget = LP.Budget(60)
    room = LP.make_room(files, c, 1, budget).run(b, f, 0, [])
    engine = LP.move_parts(files, c, 1, budget).run(b, f, 0, [])
    assert bool(room) == free and (free is False or engine)
    for r in [r for r in (room, engine) if r]:                                       # over the limit only the way back is open
        for ref in ("C1", "C2"):
            assert math.dist(at(r["board"], ref), at(first, ref)) <= max(off, CP.DRIFT_MM) + 1e-3
    apart = LP.push_parts(files, c, 1, budget).run(b, L.finding("drc", "courtyards_overlap", at=(6.7, 6), refs=["C1", "C2"]), 0, [])
    assert bool(apart) == free


def fenced(tmp_path, locked=False):
    """X lies in two halves, the open end in the middle of the board; each of its plugs stands behind a bow of another net, far
    outside the box of the finding.  The straight way of both other nets would leave X room."""
    one = lambda ref, x, y, n: PG.fp(ref, x, y, [PG.pad("1", 0, 0, n, 0.5, 0.5)], locked=True)     # noqa: E731
    body = one("J1", 1.5, 6, "X") + one("J2", 28.5, 6, "X") + "".join(
        one(f"K{i}", x, y, n) for i, (x, y, n) in enumerate(((6, 1.5, "A"), (6, 3.5, "A"), (24, 1.5, "B"), (24, 3.5, "B"))))
    b = TA.rules(TA.make(tmp_path, body, (30, 8), layers=2))

    def lay(bd):
        for net, x, s in (("A", 6, 1), ("B", 24, -1)):
            way = [(x, 1.5), (x + 2 * s, 1.5), (x + 2 * s, 7.4), (x, 7.4), (x, 3.5)]
            for p, q in zip(way, way[1:]):
                track(bd, net, p, q)
        for t in bd.GetTracks():
            t.SetLocked(locked)
        z = pcbnew.ZONE(bd)                                                          # nothing on the back, no via: one layer to go
        z.SetIsRuleArea(True)
        z.SetDoNotAllowTracks(True), z.SetDoNotAllowVias(True), z.SetDoNotAllowPads(False), z.SetDoNotAllowZoneFills(False), z.SetDoNotAllowFootprints(False)
        z.SetLayer(pcbnew.B_Cu)
        z.Outline().NewOutline()
        for p in ((0, 0), (30, 0), (30, 8), (0, 8)):
            z.Outline().Append(pcbnew.VECTOR2I(pcbnew.FromMM(p[0]), pcbnew.FromMM(p[1])))
        bd.Add(z)
        track(bd, "X", (14, 6), (16, 6))
    return edit(b, lay)


@pytest.mark.parametrize("locked", [False, True])
def test_a_net_is_joined_through_blockers_outside_the_box_of_its_finding_unless_they_are_locked(tmp_path, locked):
    b, files = fenced(tmp_path, locked), LP.Files(str(tmp_path / "w"))
    files.start(b)
    f = L.finding("open", "unconnected_items", at=(15, 6), nets=["X"], box=(14.5, 5.5, 15.5, 6.5))
    f["like"] = []
    r = LP.lay_through(files, cons(), 1, LP.Budget(60)).run(b, f, 0, [])
    if locked:
        assert r is None
        return
    places = lambda p: sorted((q.GetReference(), q.GetPosition().x, q.GetPosition().y) for q in pcbnew.LoadBoard(p).GetFootprints())     # noqa: E731
    assert r and set(r["changed"]["nets"]) == {"A", "B", "X"} and r["changed"]["refs"] == [] and places(r["board"]) == places(b)
    assert TA.violations(r["board"]) == ({}, 0)
    small = LP._window(files, cons(), 1, LP.Budget(60), b, f, LP.WINDOWS_MM[0], steps=0)              # the box alone does not reach them
    assert small is None


def test_a_fault_of_courtyards_alone_is_not_for_the_engine_that_lays_nets():
    f = L.finding("drc", "courtyards_overlap", at=(1, 1), refs=["R1", "R2"])
    for r in (LP.move_parts(None, {}, 1, None), LP.move_group(None, {}, 1, None)):
        assert f["kind"] in r.kinds and f["rule"] in r.but


def at(path, ref):
    p = pcbnew.LoadBoard(path).FindFootprintByReference(ref).GetPosition()
    return round(pcbnew.ToMM(p.x), 3), round(pcbnew.ToMM(p.y), 3)


def drilled(num, dx, dy, net, size=1.6, drill=0.8):
    return f'(pad "{num}" thru_hole rect (at {dx} {dy}) (size {size} {size}) (drill {drill}) (layers "*.Cu") (net "{net}"))'


@pytest.mark.parametrize("hold", [{"placement": {"fixed": ["R1"]}}, {"lock": {"at": {"R1": [4, 3]}}}], ids=["fixed", "lock-at"])
def test_a_part_the_constraints_hold_is_never_pushed_the_other_one_gives_way(tmp_path, hold):
    place, route, c = tmp_path / "p", tmp_path / "r", dict(cons(), **hold)
    place.mkdir(), route.mkdir()
    b = close_parts(place)
    rec = LP.stage_step(b, c, log=lambda m: None)
    assert rec["state"] == L.PASSED and at(b, "R1") == (4.0, 3.0) and at(b, "R2") != (6.5, 3.0)
    code, rec, out, _ = loop(route, close_parts(route), c)
    assert code == 0 and rec["state"] == L.PASSED and faults(out) == [] and at(out, "R1") == (4.0, 3.0) and at(out, "R2") != (6.5, 3.0)


def test_two_held_parts_too_close_stay_and_the_fault_names_them(tmp_path):
    b = close_parts(tmp_path)
    rec = LP.stage_step(b, dict(cons(), placement={"fixed": ["R1", "R2"]}), log=lambda m: None)
    assert rec["state"] == L.EXHAUSTED and rec["exit"] == 1 and (at(b, "R1"), at(b, "R2")) == ((4.0, 3.0), (6.5, 3.0))
    assert [(f["rule"], f.get("held")) for f in rec["left"]] == [("courtyards_overlap", ["R1", "R2"])]


def test_a_pushed_part_on_a_net_with_areas_leaves_the_holes_of_that_net_where_they_are(tmp_path):
    body = PG.two("C1", 5, 5, "GND", "A", court=COURT) + PG.two("R2", 7.5, 5, "A", "B", court=COURT)
    b = TA.make(tmp_path, body + PG.fp("J1", 16, 8, [drilled("1", 0, 0, "GND"), drilled("2", 0, 2.54, "B")]), (30, 20), layers=2)

    def lay(bd):
        for x in (3, 9, 14, 20, 26):
            for y in (3, 16):
                via(bd, "GND", (x, y))
        pour(bd, "GND", (1, 1, 29, 19))
        pour(bd, "GND", (1, 1, 29, 19), layer="B.Cu")
    edit(b, lay)
    holes = lambda p: sorted((t.GetPosition().x, t.GetPosition().y) for t in pcbnew.LoadBoard(p).GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == "GND")   # noqa: E731
    was, work = holes(b), tmp_path / "w"
    work.mkdir()
    rec = L.Loop(without_signoff(cons(90), LP.Files(str(work)), b, LP.Budget(90)), seconds=90).run(b)
    assert rec["state"] == L.PASSED and any(h["kept"] and h["step"].startswith("parts:push-apart") for h in rec["history"])
    assert len(was) == 10 and holes(rec["board"]) == was and TA.violations(rec["board"]) == ({}, 0)


def test_a_shift_that_breaks_a_hard_rule_of_the_placement_is_undone(tmp_path):
    from fluxplace import intent as IT, routediag as RD
    b, c = boxed(tmp_path), cons(60)
    c["flow"]["autoroute"]["seconds"] = 3
    bare = dict(c)
    c["intent"] = {"near": [{"name": "decap", "refs": ["C1"], "to": "C2", "max_mm": 9.0, "hard": True}]}
    c["intent"]["near"][0]["max_mm"] = [r for r in IT.check(RD.load(b), c) if r["kind"] == "near"][0]["value"] + 0.02
    work = tmp_path / "w"
    work.mkdir()
    files = LP.Files(str(work))
    p = without_signoff(c, files, b, LP.Budget(60))
    rec = L.Loop(p._replace(repairs=[r for r in p.repairs if r.name == "make-room"]), seconds=60).run(b)
    tried = [h for h in rec["history"] if h["step"].startswith("parts:make-room")]
    assert tried and not any(h["kept"] for h in tried) and any(h["why"].startswith("new hard fault: place|intent_near:decap") for h in tried)
    assert rec["state"] != L.PASSED and (at(rec["board"], "C1"), at(rec["board"], "C2")) == ((6.7, 5.58), (6.7, 6.45))
    assert IT.gate(rec["board"], c, None, out=lambda m: None) == 0
    assert LP.intent_check(bare, files) is None                                      # no [intent] table: no rule to break
    assert [k.name for k in p.checks if k.name == "intent"] == ["intent"] and LP.intent_check(c, files).run(b, None)["findings"] == []
    moved = {"refs": ["C1"]}
    assert LP.intent_check(c, files).run(b, {"nets": ["S"]}) == {"findings": [], "scope": {}, "not_checked": []}       # copper only
    assert LP.intent_check(c, files).run(b, moved)["scope"] is None                                                     # parts moved: all of it


def test_a_drilled_pad_starved_on_one_side_keeps_its_spokes_on_the_other(tmp_path):
    pads = [drilled("1", 0, 0, "GND", 0.5, 0.3), PG.pad("2", 1.125, -0.72, "A", 2.95, 0.3), PG.pad("3", 1.125, 0.72, "B", 2.95, 0.3),
            PG.pad("4", 2.97, 0, "C", 0.3, 1.2), PG.pad("5", -1.0, -0.47, "D", 0.8, 0.3), PG.pad("6", -1.0, 0.47, "E", 0.8, 0.3)]
    b = TA.make(tmp_path, PG.fp("U1", 8, 6, pads) + PG.two("R1", 13, 9, "GND", "S"), (16, 12), layers=2)

    def lay(bd):
        track(bd, "GND", (8, 6), (7, 6))
        track(bd, "GND", (7, 6), (5.5, 6))
        via(bd, "GND", (3, 3))
        pour(bd, "GND", (1, 1, 15, 11))
        pour(bd, "GND", (1, 1, 15, 11), layer="B.Cu")
    edit(b, lay)

    def spokes(path):
        bd = pcbnew.LoadBoard(path)
        fill = [z for z in bd.Zones() if z.GetLayer() == pcbnew.B_Cu][0].GetFilledPolysList(pcbnew.B_Cu)
        c, r = bd.FindFootprintByReference("U1").FindPadByNumber("1").GetPosition(), pcbnew.FromMM(0.38)
        return sum(fill.Contains(pcbnew.VECTOR2I(c.x + x * r, c.y + y * r)) for x, y in ((1, 0), (-1, 0), (0, 1), (0, -1)))
    assert "starved_thermal" in faults(b) and spokes(b) == 4
    work = tmp_path / "w"
    work.mkdir()
    p = without_signoff(cons(), LP.Files(str(work)), b, LP.Budget(60))
    rec = L.Loop(p._replace(repairs=[r for r in p.repairs if r.name == "thermal"]), seconds=60).run(b)
    pad = pcbnew.LoadBoard(rec["board"]).FindFootprintByReference("U1").FindPadByNumber("1")
    assert spokes(rec["board"]) == 4 and pad.GetLocalZoneConnection() != pcbnew.ZONE_CONNECTION_NONE
    assert rec["state"] != L.PASSED and "starved_thermal" in [f["rule"] for f in rec["left"] if f["hard"]]    # left and said, not hidden


def test_other_rules_beside_the_board_start_the_run_again_and_go_out_with_the_result(tmp_path):
    """A run that did not pass is continued only on the same input, and the rules beside the board are part of it."""
    b, c = TA.crossing(tmp_path), cons(60)
    stays = L.finding("electrical", "RESISTANCE", hard=True, nets=["A"], limit=1.0, value=2.0)

    def pieces(*a):
        p = without_signoff(*a)
        return p._replace(checks=p.checks + [L.Check("signoff", lambda board, scope: {"findings": [stays], "scope": None, "not_checked": []})], repairs=[])
    code, rec, out, _ = loop(tmp_path, b, c, pieces=pieces)
    assert code == 1 and rec["state"] == L.EXHAUSTED
    code, rec, out, log = loop(tmp_path, b, dict(c, flow=dict(c["flow"], loop=dict(c["flow"]["loop"], seconds=61))), pieces=pieces)
    assert any("continuing" in ln for ln in log)                                     # the time allowed is not part of the input
    pro = b[:-len("kicad_pcb")] + "kicad_pro"
    old = json.load(open(pro)) if os.path.exists(pro) else {}
    old.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rules", {})["min_track_width"] = 0.9
    json.dump(old, open(pro, "w"))
    code, rec, out, log = loop(tmp_path, b, c, pieces=pieces)
    assert any("first lay" in ln for ln in log) and not any("continuing" in ln for ln in log)
    assert json.load(open(out[:-len("kicad_pcb")] + "kicad_pro"))["board"]["design_settings"]["rules"]["min_track_width"] == 0.9
    assert code == 1 and set(faults(out)) <= {f["rule"] for f in rec["left"] if f["hard"]}


def test_a_fault_of_a_whole_net_without_a_place_ends_the_run_with_a_record_and_no_older_result_stays(tmp_path):
    b, out = TA.crossing(tmp_path), tmp_path / "out.kicad_pcb"
    out.write_text("OLDER RESULT")
    f = LP._signoff_finding({"rule": "RESISTANCE", "limit": 1.0, "actual": 2.0, "net": "A", "items": [], "action": "widen"}, True)
    assert f["box"] is None and LP._beside(pcbnew.LoadBoard(b), f, set()) == []

    def pieces(*a):
        p = without_signoff(*a)
        whole = L.Check("signoff", lambda board, scope: {"findings": [f], "scope": None, "not_checked": []})
        return p._replace(checks=p.checks + [whole], repairs=[r for r in p.repairs if r.name in ("make-room", "scoperoute-nets")])
    code, rec, path, _ = loop(tmp_path, b, cons(60), pieces=pieces)
    assert code == 1 and rec["state"] in (L.EXHAUSTED, L.BUDGET) and [g["rule"] for g in rec["left"] if g["hard"]] == ["RESISTANCE"]
    assert out.read_text().startswith("(kicad_pcb") and rec["failed"] == []

    def falls(*a):
        raise TypeError("a piece with a mistake in it")
    out.write_text("OLDER RESULT")
    with pytest.raises(TypeError):
        LP.command(b, str(out), cons(60), pieces=falls, log=lambda m: None)
    assert not out.exists() and not (tmp_path / "out.route.json").exists()           # no result is better than another run's


def test_a_new_start_keeps_the_copper_areas_the_user_drew(tmp_path):
    b = TA.crossing(tmp_path)
    edit(b, lambda bd: pour(bd, "A", (1, 1, 13, 9), layer="B.Cu"))
    def areas(p):
        bd = pcbnew.LoadBoard(p)
        return [(z.GetNetname(), bd.GetLayerName(z.GetFirstLayer())) for z in bd.Zones()]
    bare = str(tmp_path / "bare.kicad_pcb")
    LP._bare(b, bare)
    assert areas(bare) == areas(b) == [("A", "B.Cu")]
    work = tmp_path / "w"
    work.mkdir()
    r = LP.other_start(LP.Files(str(work)), cons(60), 1, LP.Budget(60), b).run(b, None, 0, [])
    assert r is None or areas(r["board"]) == [("A", "B.Cu")]                         # the engine refuses a board whose areas it would lose


def test_a_copy_that_ends_in_the_middle_leaves_the_board_that_was_there(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.kicad_pcb", tmp_path / "b.kicad_pcb"
    src.write_text("NEW BOARD")
    dst.write_text("OLD BOARD")

    def half(a, b):
        with open(b, "w") as f:
            f.write("NEW")
        raise OSError("ended")
    monkeypatch.setattr(LP.shutil, "copyfile", half)
    with pytest.raises(OSError):
        LP.Files(str(tmp_path / "w")).save(str(src), str(dst))
    assert dst.read_text() == "OLD BOARD" and sorted(os.listdir(tmp_path)) == ["a.kicad_pcb", "b.kicad_pcb", "w"]


def test_another_spec_starts_the_run_again_in_both_flows(tmp_path):
    """The placement rules are judged with the spec: a run that did not pass is not continued under another one."""
    place, route, c = tmp_path / "p", tmp_path / "r", cons(60)
    place.mkdir(), route.mkdir()
    b, stays = TA.crossing(route), L.finding("electrical", "RESISTANCE", hard=True, nets=["A"], limit=1.0, value=2.0)

    def pieces(*a):
        p = without_signoff(*a)
        return p._replace(checks=p.checks + [L.Check("signoff", lambda board, scope: {"findings": [stays], "scope": None, "not_checked": []})], repairs=[])

    def routed(spec):
        log = []
        assert LP.command(b, str(route / "out.kicad_pcb"), c, pieces=pieces, log=log.append, spec=spec) == 1
        return any("continuing" in ln for ln in log)
    assert [routed({"blocks": 1}), routed({"blocks": 1}), routed({"blocks": 2})] == [False, True, False]
    b, c = close_parts(place), dict(c, placement={"fixed": ["R1", "R2"]})

    def placed(spec):
        log = []
        assert LP.stage_step(b, c, log=log.append, spec=spec)["state"] == L.EXHAUSTED
        return any("continuing" in ln for ln in log)
    assert [placed({"blocks": 1}), placed({"blocks": 1}), placed({"blocks": 2})] == [False, True, False]
    assert LP._input(b, c, spec={"blocks": 1}) == LP._input(b, c, spec={"blocks": 1}) != LP._input(b, c, spec={"blocks": 2}) != LP._input(b, c)


def test_a_hard_rule_broken_at_the_start_is_not_broken_further_by_a_shift(tmp_path):
    from fluxplace import intent as IT, routediag as RD
    b, c = boxed(tmp_path), cons(60)
    c["flow"]["autoroute"]["seconds"] = 3
    c["intent"] = {"near": [{"name": "decap", "refs": ["C1"], "to": "C2", "max_mm": 0.3, "hard": True}]}
    have = [r for r in IT.check(RD.load(b), c) if r["kind"] == "near"][0]
    assert have["met"] is False and have["value"] > 0.6                              # more than the limit again beyond it: far off
    work = tmp_path / "w"
    work.mkdir()
    p = without_signoff(c, LP.Files(str(work)), b, LP.Budget(60))
    rec = L.Loop(p._replace(repairs=[r for r in p.repairs if r.name == "make-room"]), seconds=60).run(b)
    tried = [h for h in rec["history"] if h["step"].startswith("parts:make-room")]
    assert tried and not any(h["kept"] for h in tried) and any(h["why"].startswith("hard rule broken further: place|intent_near:decap") for h in tried)
    assert (at(rec["board"], "C1"), at(rec["board"], "C2")) == ((6.7, 5.58), (6.7, 6.45)) and rec["state"] != L.PASSED
    left = [f for f in rec["left"] if f["rule"].startswith("intent_near:decap")]
    assert len(left) == 1 and left[0]["hard"] and left[0]["missing"] == pytest.approx((have["value"] - 0.3) / 0.3, abs=1e-6)


def test_rules_no_longer_beside_the_input_do_not_stay_beside_the_result_to_judge_it(tmp_path):
    b, stale = TA.crossing(tmp_path), tmp_path / "out.kicad_dru"
    stale.write_text('(version 1)\n(rule wide (constraint track_width (min 2mm)))\n')
    code, rec, out, _ = loop(tmp_path, b, cons(60))
    assert code == 0 and rec["state"] == L.PASSED and not stale.exists() and faults(out) == []
    assert (tmp_path / "out.kicad_dru.old").read_text().startswith("(version 1)")    # moved, not removed
    work = tmp_path / "w"
    work.mkdir()
    (work / "c1.kicad_dru").write_text(stale.name)
    assert LP.Files(str(work)).new() == str(work / "c1.kicad_pcb") and not (work / "c1.kicad_dru").exists()


def test_the_engine_is_built_before_the_timer_of_a_step_starts(tmp_path, monkeypatch):
    import contextlib
    calls, inside, real, limit = [], [0], AR.binary, LP.Budget.limit

    @contextlib.contextmanager
    def timed(self, secs, grace=None):
        with limit(self, secs, grace):
            inside[0] += 1
            try:
                yield
            finally:
                inside[0] -= 1
    monkeypatch.setattr(LP.Budget, "limit", timed)
    monkeypatch.setattr(AR, "binary", lambda *a, **k: (calls.append(inside[0]), real(*a, **k))[1])
    b, work = TA.crossing(tmp_path), tmp_path / "w"
    work.mkdir()
    files, c = LP.Files(str(work)), cons()
    out, _ = LP._whole(files, c, 1, LP.Budget(60), b)
    assert out and calls[0] == 0 and 1 in calls                                      # asked for outside the timer first, then by the engine's run
    del calls[:]
    LP._scoped(files, c, 1, LP.Budget(60), out, nets=["A"])
    assert calls and calls[0] == 0


def test_the_engine_is_built_before_the_time_of_the_loop_starts_and_a_missing_compiler_does_not_end_the_command(tmp_path, monkeypatch):
    class Stop(Exception):
        pass

    def stop(*a):
        raise Stop
    seen, clock, built, said = [], LP.Budget.__init__, AR.binary, []
    monkeypatch.setattr(LP.Budget, "__init__", lambda self, s: (seen.append("clock"), clock(self, s))[1])
    monkeypatch.setattr(AR, "binary", lambda *a, **k: (seen.append("built"), built(*a, **k))[1])
    b = TA.crossing(tmp_path)
    with pytest.raises(Stop):
        LP.command(b, str(tmp_path / "out.kicad_pcb"), cons(), pieces=stop, log=said.append)
    assert seen == ["built", "clock"] and said == []

    def none(*a, **k):
        raise RuntimeError("no compiler")
    monkeypatch.setattr(AR, "binary", none)
    with pytest.raises(Stop):
        LP.command(b, str(tmp_path / "out.kicad_pcb"), cons(), pieces=stop, log=said.append)
    assert said == ["loop: the engine is not built: no compiler"]


def test_a_pushed_part_takes_its_feed_to_the_area_along(tmp_path):
    body = PG.two("C1", 5, 5, "GND", "A", court=COURT) + PG.two("R2", 7.5, 5, "A", "B", court=COURT)
    b = TA.make(tmp_path, body, (30, 20), layers=2)

    def lay(bd):
        track(bd, "GND", (4.5, 5), (4.5, 3.8))
        via(bd, "GND", (4.5, 3.8))
        via(bd, "GND", (20, 15))
        pour(bd, "GND", (1, 1, 29, 19), layer="B.Cu")
    edit(b, lay)

    def holes(path):
        return sorted((round(pcbnew.ToMM(t.GetPosition().x), 3), round(pcbnew.ToMM(t.GetPosition().y), 3))
                      for t in pcbnew.LoadBoard(path).GetTracks() if t.GetClass() == "PCB_VIA")
    work = tmp_path / "w"
    work.mkdir()
    f = L.finding("drc", "courtyards_overlap", at=(6.2, 5), refs=["C1", "R2"])
    r = LP.push_parts(LP.Files(str(work)), cons(), 1, LP.Budget(60), lay=False).run(b, f, 0, [])
    dx, dy = at(r["board"], "C1")[0] - 5.0, at(r["board"], "C1")[1] - 5.0
    assert (dx, dy) != (0.0, 0.0) and r["changed"]["refs"] == ["C1"]
    assert holes(b) == [(4.5, 3.8), (20.0, 15.0)] and holes(r["board"]) == [(round(4.5 + dx, 3), round(3.8 + dy, 3)), (20.0, 15.0)]
    ends = sorted((round(pcbnew.ToMM(p.x), 3), round(pcbnew.ToMM(p.y), 3)) for t in pcbnew.LoadBoard(r["board"]).GetTracks()
                  if t.GetClass() == "PCB_TRACK" for p in (t.GetStart(), t.GetEnd()))
    assert ends == sorted([(round(4.5 + dx, 3), round(5 + dy, 3)), (round(4.5 + dx, 3), round(3.8 + dy, 3))])


def test_the_intent_check_is_off_when_the_table_is_and_says_nothing_on_rows_it_cannot_judge(tmp_path, monkeypatch):
    from fluxplace import intent as IT
    b, files = close_parts(tmp_path), LP.Files(str(tmp_path / "w"))
    rule = {"near": [{"name": "n", "refs": ["R1"], "to": "R2", "max_mm": 1.0, "hard": True}]}
    assert LP.intent_check(dict(cons(), intent=dict(rule, enabled=False)), files) is None
    assert [k.name for k in LP.placing(dict(cons(), intent=dict(rule, enabled=False)), files, b, LP.Budget(5)).checks] == ["kicad"]
    row = lambda name, hard, met, value: {"kind": "near", "name": name, "hard": hard, "met": met, "value": value, "limit": 1.0, "detail": "", "refs": ["R1"]}   # noqa: E731
    rows = [row("a", True, None, None), row("b", True, True, 0.5), row("c", True, False, 4.0), row("d", False, False, 2.0)]
    monkeypatch.setattr(IT, "check", lambda B, cons, spec=None, **kw: rows)
    fs = LP.intent_check(dict(cons(), intent=rule), files).run(b, None)["findings"]
    assert [(f["rule"], f["hard"], f["missing"], f["at"]) for f in fs] == [("intent_near:c", True, 3.0, [4.0, 3.0]), ("intent_near:d", False, 1.0, [4.0, 3.0])]


def test_the_place_flow_judges_with_the_rules_beside_the_project(tmp_path):
    b, c = close_parts(tmp_path), dict(cons(), placement={"fixed": ["R1", "R2"]})
    (tmp_path / "proj").mkdir()
    pro = str(tmp_path / "proj" / "other.kicad_pro")

    def least(mm):
        doc = json.load(open(b[:-len("kicad_pcb")] + "kicad_pro"))
        doc.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rules", {})["min_track_width"] = mm
        json.dump(doc, open(pro, "w"))

    def placed():
        log = []
        LP.stage_step(b, c, project=pro, log=log.append)
        return any("continuing" in ln for ln in log)
    least(0.9)
    assert placed() is False
    first = json.load(open(b[:-len(".kicad_pcb")] + ".loop/c1.kicad_pro"))
    assert first["board"]["design_settings"]["rules"]["min_track_width"] == 0.9      # the start board carries the project's rules
    assert placed() is True
    least(0.8)
    assert placed() is False                                                         # other rules beside the project: another run


def test_a_build_slower_than_the_time_of_a_step_does_not_cost_the_step_its_lay(tmp_path, monkeypatch):
    """The compiler is a child that runs longer than the timer of the step waits: started inside the timer it would be ended."""
    slow = [True]

    def binary(*a, **k):
        if slow and slow.pop():
            subprocess.run(["sleep", "2"], check=True)
        return "engine"

    def repair(board, out, c, work, **k):
        AR.binary()                                                                  # the engine's run asks for it first
        shutil.copy(board, out)
        return {}
    monkeypatch.setattr(LP, "KILL_AFTER_S", 0.2)
    monkeypatch.setattr(AR, "binary", binary)
    monkeypatch.setattr(AR, "repair", repair)
    b, work, c = TA.crossing(tmp_path), tmp_path / "w", cons()
    work.mkdir()
    c["flow"]["autoroute"]["seconds"] = 0.2                                          # the timer ends the step's children after 0.7 s
    out, _ = LP._whole(LP.Files(str(work)), c, 1, LP.Budget(0), b)
    assert out and not slow


def test_the_users_own_rules_and_project_beside_the_result_are_moved_aside_and_named_never_removed(tmp_path, capsys):
    b = TA.rules(TA.crossing(tmp_path))                                              # the input has a project and no rules file
    mine = {".kicad_dru": '(version 1)\n(rule mine (constraint track_width (min 2mm)))\n', ".kicad_pro": '{"mine": true}'}
    for ext, text in mine.items():
        (tmp_path / ("out" + ext)).write_text(text)
    (tmp_path / "out.kicad_dru.old").write_text("older")                             # an earlier one is not written over either
    code, rec, out, _ = loop(tmp_path, b, cons(60))
    said = [ln for ln in capsys.readouterr().out.splitlines() if "moved to" in ln]
    assert code == 0 and rec["state"] == L.PASSED and faults(out) == []
    assert (tmp_path / "out.kicad_dru.old").read_text() == "older" and (tmp_path / "out.kicad_dru.old.1").read_text() == mine[".kicad_dru"]
    assert (tmp_path / "out.kicad_pro.old").read_text() == mine[".kicad_pro"] and not (tmp_path / "out.kicad_dru").exists()
    pro = json.load(open(tmp_path / "out.kicad_pro"))                                # the input's, as KiCad wrote it out again
    assert "mine" not in pro and pro["board"]["design_settings"]["rules"]["min_track_width"] == 0.13
    assert len(said) == 2 and all(str(tmp_path / n) in ln for n, ln in zip(("out.kicad_pro", "out.kicad_dru.old.1"), said))
    pro["meta"], pro["board"]["3dviewports"], pro["text_variables"] = {"version": 3}, [], {"REV": "B"}      # as KiCad writes it out
    pro["board"]["design_settings"].setdefault("defaults", {})["silk_text_size_h"] = 1.5                    # again when the result is
    kept = json.dumps(pro, indent=2, sort_keys=True)                                                        # opened, and what a user
    (tmp_path / "out.kicad_pro").write_text(kept)                                                           # sets there for the views
    code, rec, out, _ = loop(tmp_path, b, cons(60))                                  # the same rules: it stays as it is
    assert code == 0 and "moved to" not in capsys.readouterr().out and (tmp_path / "out.kicad_pro").read_text() == kept
    assert sorted(p.name for p in tmp_path.iterdir() if ".old" in p.name) == ["out.kicad_dru.old", "out.kicad_dru.old.1", "out.kicad_pro.old"]
    pro["board"]["design_settings"]["rules"]["min_track_width"] = 0.5                # another value for a rule: not the input's
    (tmp_path / "out.kicad_pro").write_text(json.dumps(pro))
    code, rec, out, _ = loop(tmp_path, b, cons(60))
    assert code == 0 and "moved to" in capsys.readouterr().out and json.load(open(tmp_path / "out.kicad_pro.old.1")) == pro
    assert json.load(open(tmp_path / "out.kicad_pro"))["board"]["design_settings"]["rules"]["min_track_width"] == 0.13


def test_a_project_beside_the_result_is_the_inputs_when_it_judges_a_board_the_same(tmp_path):
    def pro(name, doc):
        (tmp_path / name).write_text(doc if isinstance(doc, str) else json.dumps(doc))
        return str(tmp_path / name)

    def other(doc, path, value):
        doc = json.loads(json.dumps(doc))
        at = doc
        for k in path[:-1]:
            at = at[k]
        if value is None:
            del at[path[-1]]
        else:
            at[path[-1]] = value
        return doc
    cls = {"name": "Default", "clearance": 0.2, "track_width": 0.25}
    ds = {"rules": {"min_clearance": 0.13}, "rule_severities": {"clearance": "error"}, "drc_exclusions": [], "defaults": {"text": 1.0}}
    doc = {"board": {"design_settings": ds, "3dviewports": []}, "net_settings": {"classes": [cls]}, "meta": {"filename": "a.kicad_pro"},
           "component_class_settings": {"assignments": [], "sheet_component_classes": {"enabled": False}}}
    a = pro("a.kicad_pro", doc)
    opened = other(other(other(doc, ("meta",), {"filename": "b.kicad_pro"}), ("board", "design_settings", "defaults"), {"text": 2.0}),
                   ("net_settings", "classes"), [dict(cls, clearance=0.2000000000001)])
    opened["text_variables"] = {"A": "1"}
    b = pro("b.kicad_pro", opened)
    assert LP.same_rules(a, b) and LP.same_rules(b, a)
    for path, value in ((("board", "design_settings", "rules", "min_clearance"), 0.2), (("board", "design_settings", "rules", "min_hole"), 0.3),
                        (("board", "design_settings", "rules"), None), (("board", "design_settings", "rule_severities", "clearance"), "ignore"),
                        (("board", "design_settings", "drc_exclusions"), ["clearance|1|2"]), (("net_settings", "classes"), [cls, cls]),
                        (("net_settings", "classes"), [dict(cls, track_width=0.3)]), (("net_settings",), None), (("board",), {}),
                        (("component_class_settings", "assignments"), [{"component_class": "HOT", "conditions": {"REFERENCE": "U*"}}]),
                        (("component_class_settings", "sheet_component_classes", "enabled"), True), (("component_class_settings",), None)):
        c = pro("c.kicad_pro", other(opened, path, value))
        assert not LP.same_rules(a, c) and not LP.same_rules(c, a), path
    assert not LP.same_rules(a, pro("d.kicad_pro", "no project")) and not LP.same_rules(a, pro("e.kicad_pro", "[1]"))
    r1, r2 = pro("a.kicad_dru", "(version 1)\n"), pro("b.kicad_dru", "(version 1)\n(rule x)\n")
    assert LP.same_rules(r1, r1) and not LP.same_rules(r1, r2)


def test_a_copy_of_the_inputs_own_project_beside_the_result_is_the_inputs_and_stays(tmp_path, capsys):
    b = TA.rules(TA.crossing(tmp_path))                                              # a project that names a few rules only
    own = open(b[:-len("kicad_pcb")] + "kicad_pro").read()
    (tmp_path / "out.kicad_pro").write_text(own)                                     # copied beside the result by hand
    code, rec, out, _ = loop(tmp_path, b, cons(60))
    best = json.load(open(tmp_path / "out.loop" / "state.json"))["best"]["board"]
    work = json.load(open(os.path.splitext(best)[0] + ".kicad_pro"))                 # KiCad wrote all it knows into the loop's copy
    assert code == 0 and rec["state"] == L.PASSED and len(work["board"]["design_settings"]["rules"]) > len(json.loads(own)["board"]["design_settings"]["rules"])
    assert "moved to" not in capsys.readouterr().out and (tmp_path / "out.kicad_pro").read_text() == own
    assert not [p.name for p in tmp_path.iterdir() if ".old" in p.name] and faults(out) == []


def test_a_board_name_with_a_dot_in_it_keeps_the_same_project_beside_the_result(tmp_path):
    src, dst = tmp_path / "demo.rev1.kicad_pcb", tmp_path / "out.rev1.kicad_pcb"
    src.write_text("(kicad_pcb)")
    doc = {"board": {"design_settings": {"rules": {"min_clearance": 0.13}}}, "net_settings": {"classes": []}}
    (tmp_path / "demo.rev1.kicad_pro").write_text(json.dumps(doc))
    mine = json.dumps(dict(doc, text_variables={"MINE": "1"}))                       # the same rules and something of the user's
    (tmp_path / "out.rev1.kicad_pro").write_text(mine)
    LP.put(str(src), str(dst))
    assert dst.read_text() == "(kicad_pcb)" and (tmp_path / "out.rev1.kicad_pro").read_text() == mine


def facing(tmp_path, order="BA"):
    """Two chips with a row of pins each facing the other; the pairs A and B stand in `order` at the second one."""
    row = lambda o: [f"{p}_{leg}" for p in o for leg in "PN"]                        # noqa: E731
    chip = lambda ref, x, nets: PG.fp(ref, x, 5, [PG.pad(str(i + 1), 0, -1.5 + i, n, 0.8, 0.4) for i, n in enumerate(nets)])     # noqa: E731
    return TA.rules(TA.make(tmp_path, chip("U1", 3, row("AB")) + chip("U2", 13, row(order)), (16, 10), layers=2))


@pytest.mark.parametrize("order,crossed", [("BA", True), ("AB", False)])
def test_pairs_in_crossed_order_are_reported_with_both_orders_and_not_repaired(tmp_path, order, crossed):
    from fluxplace import preroute as PR, routediag as RD
    b, files, asked = facing(tmp_path, order), LP.Files(str(tmp_path / "w")), []
    B = RD.load(b)
    rows = [x for x in PR.run(B, cons(), None, escape=False)[0] if x["code"] == "PAIR_ORDER_CROSSED"]
    assert [(x["level"], x["refs"]) for x in rows] == ([("WARN", ["U1", "U2"])] if crossed else [])
    r = LP._not_for_crossed(files, cons(), L.Repair("net", "any", lambda board, f, v, room: asked.append([g["nets"] for g in [f] + f["like"]]), "group"))
    between, other = L.finding("drc", "tracks_crossing", at=(8, 5), nets=["A_P", "B_N"]), L.finding("drc", "clearance", at=(8, 5), nets=["A_P", "X"])
    r.run(b, dict(between, like=[]), 0, [])
    r.run(b, dict(other, like=[between]), 0, [])
    if crossed:
        why = files.said[L.key(between)]["why"]
        assert "at U1 they stand A_P/A_N, B_P/B_N; at U2 B_P/B_N, A_P/A_N" in why and why in rows[0]["msg"]
        assert asked == [[["A_P", "X"]]]                                             # neither itself nor in the group of another
    else:
        assert files.said == {} and asked == [[["A_P", "B_N"]], [["A_P", "X"], ["A_P", "B_N"]]]


def test_a_start_with_more_faults_than_the_time_can_cure_is_said_and_still_repaired(tmp_path, monkeypatch):
    assert LP._heavy(1700, 600) and "1700 hard faults" in LP._heavy(1700, 600) and LP._heavy(138, 600) is None
    b, log, files = TA.crossing(tmp_path), [], LP.Files(str(tmp_path / "w"))
    rough = str(tmp_path / "rough.kicad_pcb")
    shutil.copy(b, rough)
    monkeypatch.setattr(LP, "_whole", lambda *a: (None, {"status": "not clean", "stopped": 1, "conflicts": 40}))
    monkeypatch.setattr(LP, "_rough", lambda *a: rough)
    monkeypatch.setattr(LP, "CURES_PER_S", 0.0)
    assert LP._first(files, cons(), b, LP.Budget(100), log.append)() == rough
    assert any("time was used up" in m for m in log) and files.heavy and any(files.heavy in m for m in log)


def test_a_window_that_ran_out_of_time_says_so_and_does_not_pass_for_a_cure_that_does_not_exist(tmp_path, monkeypatch):
    b, files = TA.crossing(tmp_path), LP.Files(str(tmp_path / "w"))
    rep = {"status": "nothing", "why": None, "moved": [], "kept": {}, "result": {"open": 1.0, "clash": 0.0, "kept": 0.0, "time": 20.0, "cut": "clock"}}
    monkeypatch.setattr(CP, "cure", lambda *a, **k: dict(rep))
    f = L.finding("open", "unconnected_items", at=(5, 5), nets=["A"])
    assert LP._window(files, cons(), 1, LP.Budget(60), b, f, 3.0) is None and "ran out of time (20 s)" in files.said[L.key(f)]["why"]
