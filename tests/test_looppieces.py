"""looppieces: the repair loop on real boards with the pieces of this tree; faults are planted into laid boards, KiCad judges the end."""
import json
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
from fluxplace import autoroute as AR, loop as L, looppieces as LP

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
    assert {h["step"].split("#")[0] for h in rec["history"] if h["kept"] and h["target"] != "-"} <= {"net:scoperoute-group", "net:scoperoute-nets", "area:scoperoute-area"}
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
    assert kept[-1] == "parts:make-room" and all(h["hard"] for h in rec["history"][:-1])       # no lay of the net or the area cures it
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
    assert {p.GetReference() for p in LP._beside(bd, f, LP._held(b, c))} == {"C1", "C2"}
    c["lock"] = {"at": {"C1": [6.7, 5.58], "C2": [6.7, 6.45]}}
    assert LP._beside(bd, f, LP._held(b, c)) == []
    p = without_signoff(c, files, b, LP.Budget(30))
    rec = L.Loop(p._replace(repairs=[r for r in p.repairs if r.name == "make-room"]), seconds=30).run(b)
    LP._name_locks(files, rec)                                                       # the fault that is left names the lock
    assert rec["state"] != L.PASSED and rec["left"][0]["hard"] and rec["left"][0].get("held") == ["C1", "C2"]
