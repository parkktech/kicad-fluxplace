"""loop: findings drive the repairs until every check passes; one test per promise of the loop, on stand-in pieces (looptoy.py)."""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import looptoy as T
from fluxplace import loop as L


def run(b, p=None, seconds=1e9, store=None, clock=None, **kw):
    log = []
    lp = L.Loop(p or T.pieces(**kw), seconds=seconds, store=store, log=log.append, **({"clock": clock} if clock else {}))
    return lp.run(b), log


def kept(rec):
    return [(h["step"].split(":")[0], h["target"].split("|")[1]) for h in rec["history"] if h["kept"]]


def test_a_fault_of_every_kind_is_cured_and_the_board_passes():
    b = T.board(T.planted())
    before = copy.deepcopy(b)
    rec, log = run(b)
    assert rec["state"] == L.PASSED and rec["exit"] == 0 and not rec["left"] and not rec["not_checked"]
    assert sorted(kept(rec)) == sorted((x["cure"], x["rule"]) for x in T.planted())
    assert b == before                                                            # the input is never changed
    assert any("PASSED" in ln for ln in log) and all(ln.startswith("loop: ") for ln in log)


def test_the_worst_finding_comes_first_and_every_kept_step_is_better():
    rec, _ = run(T.board(T.planted()))
    first = rec["history"][0]
    assert first["target"].split("|")[1] in ("hole_clearance", "starved_thermal", "return_path_slot", "courtyards_overlap")    # missing 1.0
    hard = [sum(h["hard"].values()) for h in rec["history"] if h["kept"]]
    assert hard == sorted(hard, reverse=True) and hard[-1] == 0


def test_a_repair_that_fails_goes_one_rung_up():
    calls = []
    rec, _ = run(T.board([T.fault("drc", "drc", "courtyards_overlap", "parts", refs=["R7", "U2"])]), calls=calls)
    assert [c[2] for c in calls] == ["adjust", "net", "area", "supplies", "parts"]
    assert [h["kept"] for h in rec["history"]] == [False] * 4 + [True] and rec["state"] == L.PASSED


def test_nothing_is_tried_twice_on_the_same_board():
    calls = []
    run(T.board(T.planted()), calls=calls)
    assert len(calls) == len(set(calls))


def test_a_refused_step_is_undone_exactly():
    bad = T.fault("drc", "drc", "clearance", "area", nets=["X"])
    f = T.fault("signoff", "electrical", "pair_uncoupled", "net", nets=["D+", "D-"], breaks={"0": [bad]})
    p = T.pieces()
    b = T.board([f])
    lp = L.Loop(p, seconds=1e9)
    lp._open(b, None)
    lp.t0 = 0
    d = lp.s["digest"]
    assert lp._attempt(*lp._pick()) is False                                      # adjust: cures nothing -> not better
    assert lp._attempt(*lp._pick()) is False                                      # net: cures the pair but a clearance fault is new
    assert lp.s["history"][-1]["why"].startswith("new hard fault: drc|clearance")
    assert lp.s["digest"] == d and p.boards.digest(lp.s["board"]) == d and p.boards.dropped == 2


def test_a_piece_that_changes_the_board_it_was_given_is_stopped():
    def run_(b, f, v, room):
        b["tries"] += 1
        return {"board": b, "changed": None}
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("adjust", "in-place", run_)])
    with pytest.raises(RuntimeError, match="changed the board it was given"):
        run(T.board(T.planted()), p)


def test_what_cured_a_kind_of_finding_is_tried_first_the_next_time():
    calls = []
    two = [T.fault("signoff", "electrical", "return_path_slot", "area", name=n, nets=[n], at=[x, 40]) for n, x in (("CLK", 20), ("STB", 60))]
    rec, _ = run(T.board(two), calls=calls)
    rungs = [c[2] for c in calls]
    assert rungs == ["adjust", "net", "area", "area"] and rec["state"] == L.PASSED
    assert rec["learned"]["cured"]["electrical|return_path_slot"]["area"] == [2, 2]


def test_a_rung_that_never_cures_a_kind_goes_last():
    calls = []
    many = [T.fault("drc", "drc", "clearance", "net", name=f"c{i}", nets=[f"N{i}"], at=[10 * i, 5]) for i in range(5)]
    run(T.board(many), calls=calls, without=())
    assert [c[2] for c in calls].count("adjust") == 1                              # tried once, then net is known to cure it


def test_a_place_that_keeps_failing_gets_more_room():
    tight = T.fault("drc", "drc", "clearance", "region", nets=["A", "B"], at=[22, 31], room=2.5)
    rec, _ = run(T.board([tight]))
    assert rec["state"] == L.PASSED
    assert rec["learned"]["room"] and rec["learned"]["room"][0][0] == [20.0, 30.0, 25.0, 35.0] and rec["learned"]["room"][0][1] >= 2.5


def test_a_stall_raises_the_variation_and_is_not_an_end():
    f = T.fault("signoff", "electrical", "pair_uncoupled", "net", nets=["D+", "D-"], **{"from": 2})
    rec, _ = run(T.board([f]))
    assert rec["state"] == L.PASSED and rec["history"][-1]["step"] == "net:toy-net#2"


def test_a_stall_opens_another_placement_and_only_then_a_larger_board():
    calls = []
    f = [T.fault("drc", "drc", "courtyards_overlap", "placement", refs=["U1", "U2"], index=1),
         T.fault("drc", "drc", "clearance", "board", nets=["A", "B"])]
    rec, _ = run(T.board(f), calls=calls, placements=2, steps=2, top=0)
    starts = [(c[2], c[3]) for c in calls if c[1] is None]
    assert starts == [("placement", 0), ("placement", 1), ("placement", 2), ("board", 0)]
    assert rec["state"] == L.PASSED and rec["larger_board_steps"] == 1


def test_what_kicad_finds_goes_back_in_and_is_written_down_as_an_escape():
    late = T.fault("kicad", "drc", "hole_to_hole", "area", nets=["VA"], at=[33, 9])
    rec, log = run(T.board(T.planted()[:2] + [late]))
    assert rec["state"] == L.PASSED
    assert [(e["rule"], e["at"], e["nets"]) for e in rec["escapes"]] == [("hole_to_hole", [33, 9], ["VA"])]
    assert any("final judge: 1 fault" in ln for ln in log) and any("final judge: clean" in ln for ln in log)


def test_a_check_without_its_input_is_never_a_pass():
    rec, _ = run(T.board(T.planted()[:1], no_input=[["signoff", "[power.VB] max_current_ma"]]))
    assert rec["state"] == L.NOT_CHECKED and rec["exit"] == 1 and not rec["left"]
    assert rec["not_checked"] == [{"check": "signoff", "missing_input": "[power.VB] max_current_ma"}]


def test_a_repair_cannot_cure_a_fault_by_taking_the_input_from_its_check():
    f = T.fault("signoff", "electrical", "supply_width", "adjust", nets=["VB"], loses=[["signoff", "the copper of VB"]])
    rec, _ = run(T.board([f]), top=0)
    assert rec["state"] == L.EXHAUSTED and rec["exit"] == 1 and len(rec["left"]) == 1
    assert rec["history"][0]["why"].startswith("a check lost its input")


def test_a_need_that_cannot_be_met_ends_with_its_proof():
    f = T.fault("signoff", "heat", "pad_current", "board", nets=["VM"], proof="6 A through a pad rated for 3 A")
    calls = []
    rec, _ = run(T.board([f] + T.planted()[:1]), calls=calls)
    assert rec["state"] == L.IMPOSSIBLE and rec["exit"] == 1
    assert [x["proof"] for x in rec["left"]] == ["6 A through a pad rated for 3 A"] and all(c[1] != L.key(T.as_finding(f)) for c in calls)


def test_when_no_piece_has_anything_further_the_end_is_exhausted_not_passed():
    rec, _ = run(T.board([T.fault("drc", "drc", "clearance", "nothing", nets=["A", "B"])]), placements=1, steps=1)
    assert rec["state"] == L.EXHAUSTED and rec["exit"] == 1 and rec["left"][0]["rule"] == "clearance" and rec["larger_board_steps"] == 1


def test_a_missing_piece_is_passed_over_and_named():
    rec, _ = run(T.board(T.planted()), without=("net",), top=0)
    assert rec["state"] == L.EXHAUSTED and [x["rule"] for x in rec["left"]] == ["pair_uncoupled"]
    rec, _ = run(T.board(T.planted()[:1]), top=-1)                               # every piece says "not here"
    assert rec["cannot"]["adjust:toy-adjust"] >= 1 and rec["state"] == L.EXHAUSTED


def test_only_what_changed_is_judged_again():
    scopes = []
    run(T.board(T.planted()[:2]), scopes=scopes)
    first, later = scopes[:4], [s for s in scopes[4:] if s[0] != "kicad"]
    assert all(s is None for _, s in first) and all(s is not None for _, s in later[:4])
    assert later[0][1]["nets"] in (["TIE_A"], ["VA"])


def test_the_time_left_after_a_pass_makes_the_board_better_but_never_breaks_it():
    moves = [{"name": "shorter", "gain": 2.0},
             {"name": "tighter", "gain": 5.0, "breaks": [T.fault("drc", "drc", "clearance", "net", nets=["Q"])]},
             {"name": "fewer vias", "gain": 1.0},
             {"name": "over the slot", "gain": 4.0, "breaks": [T.fault("kicad", "drc", "copper_edge_clearance", "net", nets=["Z"])]}]
    rec, _ = run(T.board(T.planted()[:2], cost=20.0), moves=moves)
    assert rec["state"] == L.PASSED and rec["exit"] == 0 and rec["rank"] == [0] * 11 + [17.0]
    assert rec["board"]["done"] == ["shorter", "fewer vias"] and not rec["board"]["faults"]
    undone = [h["why"] for h in rec["history"] if h["step"].startswith("optimize") and not h["kept"]]
    assert len(undone) >= 2 and {w.split(":")[0] for w in undone} == {"new hard fault"}


def test_soft_findings_are_worked_on_only_after_the_pass():
    soft = T.fault("look", "look", "acute_corner", "adjust", nets=["S1"], hard=False, missing=0.5)
    rec, _ = run(T.board(T.planted()[:2] + [soft]))
    steps = [h["target"].split("|")[1] for h in rec["history"] if h["kept"]]
    assert steps[-1] == "acute_corner" and rec["state"] == L.PASSED and rec["counts"] == {"hard": {}, "soft": {}}


def test_the_budget_ends_with_the_best_board_what_is_left_and_the_next_repair(tmp_path):
    clock = T.Clock()
    p = T.pieces()
    lp = L.Loop(p, seconds=7, store=L.FileStore(str(tmp_path / "s" / "state.json")), clock=clock)
    tick = lp._round
    lp._round = lambda: (tick(), setattr(clock, "now", clock.now + 1))[0]
    rec = lp.run(T.board(T.planted()))
    assert rec["state"] == L.BUDGET and rec["exit"] == 1 and rec["rounds"] == 7 and len(rec["left"]) == 6
    assert rec["next"] == "net:toy-net#0 on drc|starved_thermal|VA|C4@(6, 1)"
    assert len(rec["board"]["faults"]) == 6 and os.path.exists(tmp_path / "s" / "state.json")


def test_a_stopped_run_continues_to_the_same_result(tmp_path):
    whole, _ = run(T.board(T.planted()))
    store, clock = L.FileStore(str(tmp_path / "state.json")), T.Clock()
    parts = []
    for _ in range(40):
        lp = L.Loop(T.pieces(), seconds=4, store=store, clock=clock)
        tick = lp._round
        lp._round = lambda tick=tick: (tick(), setattr(clock, "now", clock.now + 1))[0]
        parts.append(lp.run(T.board(T.planted())))
        if parts[-1]["state"] != L.BUDGET:
            break
    strip = lambda rec: [(h["step"], h["target"], h["kept"]) for h in rec["history"]]            # noqa: E731
    assert len(parts) > 2 and parts[-1]["state"] == L.PASSED
    assert strip(parts[-1]) == strip(whole) and parts[-1]["board"] == whole["board"]


def test_what_the_pieces_note_beside_the_state_is_there_again_in_a_continued_run(tmp_path):
    store, clock, asked = L.FileStore(str(tmp_path / "state.json")), T.Clock(), []

    def go(seed=1):
        notes = {}

        def say(board, f, v, room):                                                  # notes once, in the first run, and offers nothing
            if not asked:
                notes[L.key(f)] = ["C1"]
            asked.append(v)
        p = T.pieces()
        lp = L.Loop(p._replace(repairs=[L.Repair(r, "say", say) for r in L.LOCAL] + list(p.repairs)), seconds=2, seed=seed, store=store,
                    clock=clock, notes=notes)
        tick = lp._round
        lp._round = lambda: (tick(), setattr(clock, "now", clock.now + 1))[0]
        return lp.run(T.board(T.planted())), notes
    (first, a), (second, b) = go(), go()
    assert first["state"] == L.BUDGET and list(a.values()) == [["C1"]] and b == a and b is not a
    assert second["rounds"] > first["rounds"] and go(seed=2)[1] == {}                # another run starts without them


def test_same_input_same_sequence():
    a, _ = run(T.board(T.planted()), placements=2, steps=1, clock=T.Clock())
    b, _ = run(T.board(T.planted()), placements=2, steps=1, clock=T.Clock())
    assert a["history"] == b["history"] and a["board"] == b["board"]


def test_another_input_starts_again(tmp_path):
    store = L.FileStore(str(tmp_path / "state.json"))
    run(T.board(T.planted()[:1]), store=store)
    rec, log = run(T.board(T.planted()[:2]), store=store)
    assert not any("continuing" in ln for ln in log) and rec["state"] == L.PASSED and rec["rounds"] >= 2


def test_the_progress_line_counts_per_kind():
    _, log = run(T.board(T.planted()))
    assert "hard 8 (drc 3, electrical 3, making 1, silk 1) soft 0 not-checked 0 | adjust:toy-adjust#0 drc|courtyards_overlap||R7,U2@(14, 2) -> undone: not better" in log[0]


def test_a_finding_of_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        L.finding("cosmetic", "x")
    with pytest.raises(ValueError):
        L.finding("drc", "x", action="pray")


class Strict(T.Boards):
    """Boards that are gone once discarded, like files."""

    def __init__(self):
        super().__init__()
        self.gone = []

    def digest(self, b):
        assert not any(b is g for g in self.gone), "a discarded board was asked for"
        return super().digest(b)

    def discard(self, b):
        assert not any(b is g for g in self.gone), "a board was discarded twice"
        self.gone.append(b)


def test_no_board_is_discarded_twice_or_used_after_it_is_gone():
    p = T.pieces(placements=2, steps=1, moves=[{"name": "shorter", "gain": 2.0}, {"name": "worse", "gain": -1.0}])._replace(boards=Strict())
    rec, _ = run(T.board(T.planted(), cost=10.0), p)
    assert rec["state"] == L.PASSED and not any(rec["board"] is g for g in p.boards.gone)


def test_a_fault_two_checks_both_report_counts_once_and_stays_hard():
    f = L.finding("drc", "clearance", hard=False, at=(3, 2), nets=["A", "B"])
    g = L.finding("drc", "clearance", hard=True, at=(3.4, 2.2), nets=["A", "B"])
    other = L.finding("drc", "clearance", at=(30, 2), nets=["A", "B"])
    view = {"own": {"findings": [f, f], "not_checked": [], "cost": 0}, "kicad": {"findings": [g, other], "not_checked": [], "cost": 0}}
    assert [(x["hard"], x["at"]) for x in L.findings(view)] == [(True, [3.4, 2.2]), (True, [30, 2]), (False, [3, 2])]


def test_findings_of_other_rules_that_ask_for_the_same_cure_go_to_a_group_repair_together():
    seen = []

    def group(b, f, v, room):
        seen.append([f["rule"]] + [g["rule"] for g in f["like"]])
        return None
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("net", "group", group, "group")] + list(p.repairs))
    faults = [T.fault("drc", "drc", "shorting_items", "net", "s", nets=["A", "B"], at=(1, 1), says="net"),
              T.fault("drc", "drc", "tracks_crossing", "net", "x", nets=["A", "B"], at=(2, 1), says="net"),
              T.fault("drc", "open", "unconnected_items", "net", "o", nets=["C"], at=(9, 1), says="net"),
              T.fault("drc", "drc", "courtyards_overlap", "parts", "p", refs=["R1", "R2"], at=(3, 1), says="parts")]
    rec, _ = run(T.board(faults), p)
    assert rec["state"] == L.PASSED and sorted(seen[0][1:]) == sorted({"shorting_items", "tracks_crossing", "unconnected_items"} - {seen[0][0]})
    assert all("courtyards_overlap" not in s or s == ["courtyards_overlap"] for s in seen)


def test_a_group_repair_is_told_how_often_in_a_row_it_was_kept():
    seen = []

    def group(b, f, v, room):
        seen.append(f["streak"])
        if len(seen) == 3:                                                                # the third try makes a short: refused
            short = T.fault("drc", "drc", "shorting_items", "none", "n", nets=["X", "Y"], at=(50, 1))
            return {"board": dict(b, faults=dict(b["faults"], n=short), tries=b["tries"] + 1), "changed": {"nets": f["nets"]}}
        return {"board": dict(b, faults={n: x for n, x in b["faults"].items() if x["nets"] != f["nets"]}), "changed": {"nets": f["nets"]}}
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("net", "group", group, "group")] + list(p.repairs))
    faults = [T.fault("drc", "open", "unconnected_items", "net", n, nets=[n], at=(i, 1), says="net") for i, n in enumerate("ABCDE")]
    rec, _ = run(T.board(faults), p)
    assert rec["state"] == L.PASSED and seen[:5] == [0, 1, 2, 0, 1]


def test_a_refused_try_hands_the_fault_it_made_to_the_next_try_of_the_same_repair():
    seen = []

    def lay(b, f, v, room):
        seen.append([m["nets"] for m in f["made"]])
        short = T.fault("drc", "drc", "shorting_items", "net", "n", nets=["B", "C"], at=(2, 1))
        return {"board": dict(b, faults={} if f["made"] else {"n": short}, tries=b["tries"] + 1), "changed": {"nets": ["A", "B"]}}
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("net", "lay", lay)] + [r for r in p.repairs if r.rung != "net"])
    rec, _ = run(T.board([T.fault("drc", "drc", "clearance", "none", "c", nets=["A", "B"], at=(1, 1))]), p)
    steps = [(h["step"], h["kept"]) for h in rec["history"] if h["step"].startswith("net:")]
    assert rec["state"] == L.PASSED and seen == [[], [["B", "C"]]] and steps == [("net:lay#0", False), ("net:lay#0", True)]


def test_a_step_that_did_not_help_a_finding_is_not_asked_again_until_a_kept_step_touches_it():
    asked = []

    def lay(b, f, v, room):
        if v:
            return None
        asked.append(f["nets"][0])
        if f["nets"] == ["H", "I"]:                                                       # the hard spot: its lay leaves a net open
            gap = T.fault("drc", "open", "unconnected_items", "net", "o", nets=["I"], at=(1, 1))
            return {"board": dict(b, faults=dict(b["faults"], o=gap), tries=b["tries"] + 1), "changed": {"nets": ["H", "I"]}}
        return {"board": dict(b, faults={n: x for n, x in b["faults"].items() if x["nets"] != f["nets"]}), "changed": {"nets": f["nets"]}}
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("net", "lay", lay)])
    faults = [T.fault("drc", "drc", "clearance", "none", "h", nets=["H", "I"], at=(1, 1), missing=0.9)]
    faults += [T.fault("drc", "drc", "clearance", "none", n, nets=[n, n + "2"], at=(30 + i, 1), missing=0.2) for i, n in enumerate("ABC")]
    rec, _ = run(T.board(faults), p)
    assert asked.count("H") == 1 and asked[:4] == ["H", "A", "B", "C"]                    # not once more after each kept step
    assert [f["nets"] for f in rec["left"]] == [["H", "I"]]


def test_steps_that_offer_nothing_do_not_run_past_the_time():
    now, asked = [0.0], []

    def slow(b, f, v, room):
        asked.append(v)
        now[0] += 40.0
        return None
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("net", f"slow{i}", slow) for i in (1, 2, 3)] + list(p.repairs))
    rec = L.Loop(p, seconds=60, clock=lambda: now[0]).run(T.board([T.fault("drc", "drc", "clearance", "net", "c", nets=["A", "B"], at=(1, 1))]))
    assert rec["state"] == L.BUDGET and len(asked) == 2 and rec["next"].startswith("net:slow3#0")


def test_a_repair_that_falls_over_is_written_down_and_the_next_step_cures_the_fault():
    def dies(b, f, v, room):
        raise RuntimeError("engine failed (exit -9)")
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("adjust", "dies", dies)] + list(p.repairs))
    rec, _ = run(T.board([T.fault("drc", "drc", "clearance", "net", "c", nets=["A", "B"], at=(1, 1))]), p)
    assert rec["state"] == L.PASSED
    assert [(x["step"], x["why"]) for x in rec["failed"]] == [("adjust:dies#0", "engine failed (exit -9)")]      # once, never again


def test_a_check_that_falls_over_has_not_checked_and_its_board_never_passes():
    def dies(b, scope):
        raise RuntimeError("no licence")
    p = T.pieces()
    p = p._replace(checks=list(p.checks) + [L.Check("heat2", dies)])
    rec, _ = run(T.board([]), p)
    assert rec["state"] == L.NOT_CHECKED and rec["exit"] == 1
    assert rec["not_checked"] == [{"check": "heat2", "missing_input": "the check failed to run: no licence"}]


def test_a_repair_is_only_asked_about_the_kinds_it_can_cure_and_stays_untried_for_them():
    asked = []

    def texts(b, f, v, room):
        asked.append(f["kind"])
        return None if v else {"board": dict(b, faults={n: x for n, x in b["faults"].items() if x["kind"] != "silk"}), "changed": None}
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("adjust", "texts", texts, "board", ("silk",))] + list(p.repairs))
    faults = [T.fault("drc", "drc", "clearance", "net", "c", nets=["A", "B"], at=(1, 1)),
              T.fault("drc", "silk", "silk_over_copper", "none", "s", refs=["R1"], at=(9, 1), missing=0.5)]
    rec, _ = run(T.board(faults), p)
    assert rec["state"] == L.PASSED and asked == ["silk"]                                # not asked for the clearance that came first


def test_a_group_repair_is_also_asked_for_what_is_only_soft_once_the_board_passes():
    seen = []

    def group(b, f, v, room):
        seen.append([f["rule"]] + [g["rule"] for g in f["like"]])
        return None
    p = T.pieces()
    p = p._replace(repairs=[L.Repair("net", "group", group, "group")] + list(p.repairs))
    soft = [T.fault("drc", "silk", "silk_overlap", "none", n, refs=[n], at=(x, 1), hard=False, says="net") for n, x in (("R1", 1), ("R2", 5))]
    rec, _ = run(T.board(soft), p)
    assert rec["state"] == L.PASSED and sorted(seen[0]) == ["silk_overlap", "silk_overlap"]


def test_a_repair_for_a_whole_group_or_board_is_tried_once_on_a_board_not_once_per_finding():
    calls, seen = [], []

    def group(b, f, v, room):
        seen.append((f["rule"], [g["nets"] for g in f["like"]]))
        return None if v else {"board": dict(b, tries=b["tries"] + 1), "changed": None}       # changes nothing that counts: refused

    def whole(b, f, v, room):
        calls.append(v)
        return None if v else {"board": dict(b, tries=b["tries"] + 1), "changed": None}
    p = T.pieces(without=("adjust",))
    p = p._replace(repairs=[L.Repair("adjust", "all-of-a-rule", group, "group"), L.Repair("adjust", "whole", whole, "board")] + list(p.repairs))
    faults = [T.fault("drc", "open", "unconnected_items", "parts", n, nets=[n], at=(x, 1)) for n, x in (("A", 1), ("B", 30), ("C", 12))]
    rec, _ = run(T.board(faults), p)
    first = [h for h in rec["history"] if h["round"] <= 2]
    assert [h["step"] for h in first] == ["adjust:all-of-a-rule#0", "adjust:whole#0"] and not any(h["kept"] for h in first)
    assert seen[0] == ("unconnected_items", [["C"], ["B"]])                              # the others of the rule, nearest first
    boards = "".join("k" if h["kept"] else {"adjust:all-of-a-rule#0": "g", "adjust:whole#0": "w"}.get(h["step"], ".") for h in rec["history"])
    assert rec["state"] == L.PASSED and all(part.count("g") <= 1 and part.count("w") <= 1 for part in boards.split("k"))


def test_one_short_or_open_weighs_more_than_any_number_of_narrow_gaps_and_not_checked_more_than_both():
    gap = [L.finding("drc", "clearance", True, at=(i, 0), nets=["A", f"N{i}"], missing=0.5) for i in range(5)]
    short, open_ = L.finding("drc", "shorting_items", True, at=(9, 9), nets=["A", "B"]), L.finding("open", "unconnected_items", True, nets=["C"])
    thin = L.finding("electrical", "supply_width", True, at=(1, 1), nets=["V"], missing=3.0)
    view = lambda fs, nc=(): {"k": {"findings": list(fs), "not_checked": list(nc), "cost": 0}}    # noqa: E731
    assert L.rank(view(gap + [thin])) < L.rank(view([short])) and L.rank(view(gap)) < L.rank(view([open_]))
    assert L.rank(view([thin, thin])) < L.rank(view([gap[0]]))                      # supply width and heat stand below spacing
    assert L.rank(view(gap[:2])) < L.rank(view(gap[:3])) and L.rank(view(gap[:3])) < L.rank(view(gap[:2] + [dict(gap[2], missing=9)]))
    assert L.rank(view([short, open_] + gap)) < L.rank(view([], [{"check": "heat", "missing_input": "x"}]))
    assert [f["rule"] for f in L.findings(view([thin] + gap + [open_, short]))][:3] == ["unconnected_items", "shorting_items", "clearance"]


def test_the_same_fault_reported_in_another_order_and_a_hair_beside_keeps_its_key():
    a = L.finding("drc", "clearance", True, at=(3.40, 2.20), nets=["A", "B"], refs=["R1", "U1"], missing=0.1)
    b = L.finding("drc", "clearance", True, at=(3.41, 2.19), nets=["B", "A"], refs=["U1", "R1"], missing=0.1)
    assert L.key(a) == L.key(b) and L._ident(a) == L._ident(b)
    view = lambda fs: {"k": {"findings": fs, "not_checked": [], "cost": 0}}                         # noqa: E731
    assert L.refusal(view([a]), view([b])) == "not better" and L.made(view([a]), view([b])) == []


def test_the_board_handed_out_is_the_best_as_the_final_judge_ranks_it():
    """The own checks are blind to three faults of the final judge; two are cured, one has no cure.  The best board is the one
    with one fault, not the start that looked clean before the final judge had spoken."""
    fs = [T.fault("kicad", "drc", f"r{i}", "net" if i < 2 else "nobody", nets=[f"N{i}"], at=[10 * i, 5]) for i in range(3)]
    rec = L.Loop(T.pieces(), seconds=1e9).run(T.board(fs))
    assert rec["state"] == L.EXHAUSTED and sorted(rec["board"]["faults"]) == ["r2"] and [f["rule"] for f in rec["left"]] == ["r2"]


def test_a_hard_placement_rule_that_is_broken_already_is_never_broken_further_for_a_gain_elsewhere():
    view = lambda *fs: {"k": {"findings": list(fs), "not_checked": [], "cost": 0}}                  # noqa: E731
    rule = lambda far, hard=True: L.finding("place", "intent_near:n", hard, at=(1, 1), refs=["C1"], missing=far)      # noqa: E731
    gap = L.finding("drc", "clearance", True, at=(3, 2), nets=["A", "B"], missing=0.5)
    assert L.refusal(view(rule(1.9), gap), view(rule(3.2))) == "hard rule broken further: place|intent_near:n||C1"
    assert L.refusal(view(rule(1.9), gap), view(rule(1.9))) is None and L.refusal(view(rule(1.9), gap), view(rule(1.2))) is None
    assert L.refusal(view(rule(1.9, False), gap), view(rule(3.2, False))) is None                   # a soft rule is weighed by the rank
    wide = L.finding("drc", "clearance", True, at=(3, 2), nets=["A", "B"], missing=0.9)
    assert L.refusal(view(gap, rule(1.9)), view(wide, rule(1.9))) == "not better" and L.refusal(view(wide), view(gap)) is None    # other kinds: the rank
