"""What the judged step of the placer keeps of the router's word (fluxplace/placejudge.py), with a stand-in for the router: which
supplies count as missed, a router the time limit ended, supplies that are planned and laid before the signals.  Synthetic boards only."""
import json
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import boardgen as G
from fluxplace import autoroute as AR, drcguard as DG, fastplace as F, placejudge as T, routediag as RD, supplyplan as SP
from fastkit import needs_pcbnew, needs_rust

CLEAN = {"conflicts": 0, "sealed": 0, "blind": 0, "rule_errors": 0, "open": 0, "width_short": 0, "tracks": 9, "vias": 2, "length": 40.0, "time": 0.1, "rounds": 1}
WIDE = ["width VBUS: needs 2 mm, reaches 3 mm", "width VSYS: needs 1 mm, reaches 1.5 mm"]
STOP = "stopped on the time limit after 5 s: 3 conflicts stood"
SHORT = {"VDD": "NOT MET (0.4 mm of 1 mm at the neck)", "VIO": "met (1.2 mm of 1 mm)"}
NECK = "NOT MET (width): U2 3.0 A needs 4.0 mm for 10 K, {:.1f} mm measured (14.0 K) at 10.0,5.0 on In1.Cu"


def judge(tmp_path, **route):
    """A judge without the router's input: only what a run of the router is given and what is kept of its answer."""
    J = object.__new__(T.Judge)
    J.board = str(tmp_path / "b.kicad_pcb")
    open(J.board, "w").write("(kicad_pcb)\n")
    J.wd, J.cfg, J.cons, J.rules, J.B = str(tmp_path), dict(route), {"flow": {"autoroute": dict(route)}}, J.board, {"bbox": (0, 0, 10, 10)}
    J.supplies = bool(route.get("supplies"))
    return J


def cand(routed):
    return {"routed": routed, "box": (0, 0, 10, 10), "grade": {"rules": {}, "score": 1.0}}


def test_a_supply_that_is_wide_enough_is_no_missed_width(tmp_path, monkeypatch):
    """The router writes a line for every supply it measured, wide enough or not, and counts the short ones itself (`width_short`).
    Only those are missed widths of a candidate: a placement whose supplies are all wide enough does not rank behind one without
    a measured supply."""
    said = []
    monkeypatch.setattr(AR, "solve", lambda txt, sol, cfg, budget_s=None, log=None: dict(said.pop(0)))
    J = judge(tmp_path)
    said += [dict(CLEAN, notes=list(WIDE)), dict(CLEAN, notes=[]), dict(CLEAN, width_short=1, notes=WIDE + ["width V5 SHORT: needs 2 mm, reaches 1 mm"])]
    wide, none, short = (J.route("", t, 1, 1) for t in "abc")
    assert (wide["widths"], none["widths"], short["widths"]) == (0, 0, 1) and short["faults"] == 0
    assert T.key(cand(wide)) == T.key(cand(none)) < T.key(cand(short))


def test_a_router_the_time_limit_ended_says_so(tmp_path, monkeypatch):
    """Numbers of a router that ran out of time are what stood, not what it reaches.  Its own word for that stays with the
    candidate, from the short run that ranks it and from the route KiCad reads, and is in what is said of it."""
    late = dict(CLEAN, conflicts=3, stopped=1, notes=["open N1: 2 pads", STOP])
    said = [late, dict(CLEAN, notes=[])]
    monkeypatch.setattr(AR, "solve", lambda txt, sol, cfg, budget_s=None, log=None: dict(said.pop(0)))
    J = judge(tmp_path)
    r, quiet = J.route("", "a", 5, 1), J.route("", "b", 5, 1)
    assert r["stopped"] == STOP and r["faults"] == 3 and "stopped" not in quiet
    assert T.said_of(r) == STOP and T.said_of(quiet) == ""
    asked = []

    def repair(base, out, cons, work, budget_s=None, log=None, traces=None):
        asked.append(AR.config(cons))
        return dict(late, status="not clean", why=STOP)
    monkeypatch.setattr(AR, "repair", repair)
    k = T.kicad_check(J, str(tmp_path / "cand.kicad_pcb"), 5, 1)
    assert k["stopped"] == STOP and k["status"] == "not clean" and k["bad"] == 3 and STOP in k["why"]
    assert asked[0]["enable"] is True and asked[0]["seconds"] == 5     # the judge routes with this router, whatever the route stage uses


def test_supplies_that_are_laid_first_are_judged_as_the_route_stage_lays_them(tmp_path, monkeypatch):
    """With `[flow.autoroute] supplies = true` the route stage plans, lays and measures the heavy supplies before any signal.  A
    candidate is then judged the same way, as a board: a supply that does not measure as met is a missed width, a reason the plan
    fails is a hard fault, and the router's status and its word on every supply stay with the numbers."""
    asked, said = [], []

    def repair(base, out, cons, work, budget_s=None, log=None, traces=None):
        asked.append((AR.config(cons), open(base).read()))
        return dict(said.pop(0))
    monkeypatch.setattr(AR, "repair", repair)
    monkeypatch.setattr(AR, "solve", lambda *a, **k: pytest.fail("judged from its text: the supplies are not laid"))
    J = judge(tmp_path, supplies=True, seed=4)
    met = {k: "met (2 mm of 1 mm)" for k in SHORT}
    said += [dict(CLEAN, status="ran", supplies=met, supply_fail=[]), dict(CLEAN, status="supplies short", supplies=SHORT, supply_fail=[]),
             {"status": "supplies failed", "supplies": SHORT, "supply_fail": ["VDD cuts the ground under U1 in two"]},
             {"status": "not applicable", "why": "no layer to route on"}]
    ok, short, failed = (J.laid({}, None, t, 7, 1) for t in "abc")
    assert asked[0][0] == {"supplies": True, "seed": 4, "enable": True, "seconds": 7, "threads": 1} and asked[0][1] == open(J.board).read()
    assert (ok["faults"], ok["widths"], ok["status"]) == (0, 0, "ran") and ok["supplies"] == met
    assert (short["faults"], short["widths"], short["status"], short["unmet"]) == (0, 1, "supplies short", ["VDD"])
    assert (failed["faults"], failed["widths"], failed["status"]) == (1, 1, "supplies failed")
    assert T.key(cand(ok)) < T.key(cand(short)) < T.key(cand(failed))
    assert T.said_of(short) == "supply VDD: " + SHORT["VDD"] and "supplies failed: VDD cuts the ground" in T.said_of(failed)
    with pytest.raises(RuntimeError, match="no layer to route on"):
        J.laid({}, None, "d", 7, 1)


@needs_rust
@needs_pcbnew
def test_short_supplies_rank_a_placement_and_stay_short_to_the_route_stage(tmp_path, monkeypatch):
    """A whole judged step with a stand-in for the router that lays every board with one supply narrower than asked; two on the
    board as it came (where its time is gone as well) and on what the plain step wrote.  A placement with fewer missed widths
    wins; its routed board is kept with the status "supplies short", and the route stage that takes that board reports it short,
    not "ran".  The step says which supply, and that a time limit ended a run: this result need not repeat."""
    board, cons = G.board(tmp_path, ics=3), G.cons(fast={"seconds": 0.4, "threads": 4, "tournament": {"route_seconds": 5, "rounds": 1}}, route={"supplies": True})
    first = open(board, "rb").read()
    calls = []

    def repair(base, out, cons, work, budget_s=None, log=None, traces=None):
        here = open(base, "rb").read() == first
        calls.append(here)
        shutil.copyfile(base, out)
        two = here or len(calls) == 2                                  # the second board that is judged is the plain step's
        r = dict(CLEAN, status="supplies short", supplies=dict(SHORT, VIO=SHORT["VDD"]) if two else SHORT, supply_fail=[], notes=[])
        return dict(r, stopped=1, notes=[STOP], why=STOP) if here else r
    monkeypatch.setattr(AR, "repair", repair)
    monkeypatch.setattr(AR, "solve", lambda *a, **k: pytest.fail("judged from its text: the supplies are not laid"))
    monkeypatch.setattr(DG, "drc_json", lambda path, **k: {"violations": [], "unconnected_items": []})
    rec = F.stage_step(board, cons)
    tn = rec["tournament"]
    assert rec["status"] == "placed" and calls[0] and not all(calls), rec
    w, old, plain = tn["winner"], *(next(x for x in tn["losers"] if x["name"] == n) for n in ("the board as it is", T.PLAIN))
    assert (w["routed"]["widths"], w["routed"]["status"], w["routed"]["unmet"]) == (1, "supplies short", ["VDD"])
    assert (old["routed"]["widths"], old["routed"]["stopped"]) == (2, STOP)
    assert plain["routed"]["widths"] == 2 and plain["reason"] == "routed, ranked behind the winner: supply widths missed 2 > 1"
    assert w["kicad"]["status"] == "supplies short" and w["kicad"]["bad"] == 0 and w["kicad"]["supplies"] == SHORT
    assert "1 supply width(s) missed; the router supply VDD: " + SHORT["VDD"] in tn["line"]
    assert rec["repeatable"] is False and "the router on 1 candidate(s)" in rec["cut_short"] and "this result cannot be repeated" in rec["line"]
    kept = json.load(open(os.path.splitext(tn["routed_board"])[0] + ".json"))
    assert kept["kicad"]["status"] == "supplies short"
    monkeypatch.setattr(AR, "repair", lambda *a, **k: pytest.fail("routed again: the board KiCad passed is beside it"))
    out = str(tmp_path / "routed.kicad_pcb")
    r = T.route_stage(AR, board, out, cons, str(tmp_path))
    assert r["status"] == "supplies short" and r["supplies"] == SHORT and r["width_short"] == 1 and r["taken"] == tn["routed_board"]
    assert F.same_placement(RD.load(out), RD.load(board))


def as_measured(work, **reached):
    """Write the measurement of supplies that need 4.00 mm and reach `reached` (mm, by name) into the folder `work`, as the
    supply planner's judge leaves it there. -> {supply: the verdict in words}, made from that measurement as the router makes it."""
    path = os.path.join(work, "supplymeasure.out")
    with open(path, "w") as f:
        for n, got in reached.items():
            f.write(f"MSET net={n} loads=U2 amps=3.000 need_mm=4.00 reached_mm={got:.2f} rise_c=10.1 carried={3.0 * got / 4.0:.3f} met=0 more=0 "
                    f"at=10.00,5.00 layer=In1.Cu cut_vias=0\nMNET net={n} amps=3.000 carried={3.0 * got / 4.0:.3f} met=0 why=width rule_c=10.0 "
                    "cell=0.100 cells=9 via_max=0.000 via_limit=0.000 via_over=0 via_at=0.00,0.00\n")
    return {n: SP._verdict(m) for n, m in SP._measured(path).items()}


def whole_step(tmp_path, monkeypatch, smaller, first=lambda r, work: r):
    """A judged step that may make the outline smaller, on a small board, with a stand-in for the router: every board in the
    outline as it came is laid clean as `first(result, folder)` says, one in a smaller outline as `smaller(result, folder)`.
    -> the record of the step."""
    board = G.board(tmp_path, ics=3)
    cons = G.cons(fast={"seconds": 0.4, "threads": 4, "smallest": True, "tournament": {"route_seconds": 5, "rounds": 1, "sizes": 2}}, route={"supplies": True})
    full = RD.load(board)["bbox"]

    def repair(base, out, cons, work, budget_s=None, log=None, traces=None):
        box = RD.load(base)["bbox"]
        r = dict(CLEAN, status="supplies short", supplies={"VDD": NECK.format(3.0)}, supply_fail=[], notes=[])
        r = smaller(r, work) if box[2] - box[0] < full[2] - full[0] - 0.5 else first(r, work)
        if not r["conflicts"]:
            shutil.copyfile(base, out)
        return r
    monkeypatch.setattr(AR, "repair", repair)
    monkeypatch.setattr(DG, "drc_json", lambda path, **k: {"violations": [], "unconnected_items": []})
    return F.stage_step(board, cons)


@needs_rust
@needs_pcbnew
def test_a_router_the_time_limit_ended_in_a_smaller_outline_is_a_result_that_need_not_repeat(tmp_path, monkeypatch):
    """The router is cut short only in the smaller outlines, and they lose for it.  With more time the outline could have come
    out smaller: the result is not one that repeats, and the step says which runs were cut."""
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: dict(r, conflicts=3, stopped=1, notes=[STOP], status="not clean"))
    tn = rec["tournament"]
    cut = [x for x in tn["losers"] if (x.get("routed") or {}).get("stopped")]
    assert rec["status"] == "placed" and cut and "stopped" not in tn["winner"]["routed"], rec
    assert all(x["outline_mm"] != tn["sizes"][0]["outline_mm"] and STOP in x["reason"] for x in cut)
    assert rec["repeatable"] is False and f"the router on {len(cut)} candidate(s)" in rec["cut_short"] and "cannot be repeated" in rec["line"]


@needs_rust
@needs_pcbnew
def test_an_outline_that_makes_a_short_supply_shorter_is_no_smaller_board(tmp_path, monkeypatch):
    """One supply is short on every board, by a quarter of its width; in a smaller outline by half.  The count is the same, one
    short supply: the measure decides, the outline stays, and each smaller board says what it lost by."""
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: dict(r, supplies={"VDD": NECK.format(2.0)}))
    tn = rec["tournament"]
    w = tn["winner"]
    assert rec["status"] == "placed" and w["outline_mm"] == tn["sizes"][0]["outline_mm"] and (w["routed"]["widths"], w["routed"]["lack"]) == (1, 0.25), rec
    small = [x for x in tn["losers"] if x["outline_mm"] != w["outline_mm"] and x.get("routed")]
    assert small and all((x["routed"]["widths"], x["routed"]["lack"]) == (1, 0.5) for x in small)
    assert any("its supplies are shorter there: VDD lacks 0.5 of its width against 0.25" in x["reason"] for x in small), [x["reason"] for x in small]
    assert len(tn["sizes"]) > 1 and not any(s["routed_clean"] for s in tn["sizes"][1:]) and tn["shrink"].startswith("no smaller outline")


@needs_rust
@needs_pcbnew
def test_a_supply_that_is_nearly_met_is_not_behind_one_that_reaches_half(tmp_path, monkeypatch):
    """A supply that needs 4.00 mm measures 3.97 mm in the outline as it came, and 2.00 mm in every smaller one.  The router's
    words print a tenth of a millimetre: "needs 4.0 mm, 4.0 mm measured", not met.  Read from the words that was the whole width
    missing, and the smaller outline with half the width won.  The measure is taken from the measurement itself: the outline
    stays."""
    said = {}
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: dict(r, supplies=as_measured(work, VDD=2.0)),
                     lambda r, work: dict(r, supplies=said.setdefault("first", as_measured(work, VDD=3.97))))
    assert "needs 4.0 mm for 10 K, 4.0 mm measured" in said["first"]["VDD"] and said["first"]["VDD"].startswith("NOT MET (width)")
    tn = rec["tournament"]
    w = tn["winner"]
    assert rec["status"] == "placed" and w["outline_mm"] == tn["sizes"][0]["outline_mm"], rec
    assert (w["routed"]["widths"], w["routed"]["lacks"]) == (1, {"VDD": 0.0075}) and w["kicad"]["status"] == "supplies short"
    small = [x for x in tn["losers"] if x["outline_mm"] != w["outline_mm"] and x.get("routed")]
    assert small and all(x["routed"]["lacks"] == {"VDD": 0.5} for x in small)
    assert any("its supplies are shorter there: VDD lacks 0.5 of its width against 0.0075" in x["reason"] for x in small), [x["reason"] for x in small]
    assert not any(s["routed_clean"] for s in tn["sizes"][1:]) and tn["shrink"].startswith("no smaller outline")


@needs_rust
@needs_pcbnew
def test_one_supply_that_gets_much_shorter_is_not_paid_for_by_another(tmp_path, monkeypatch):
    """Two supplies are short by half each in the outline as it came.  In a smaller outline one lacks 0.9 of its width and the
    other 0.05: less in sum, and one supply nearly gone.  Each supply is compared for itself: the outline stays, and the reason
    names the supply that got shorter."""
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: dict(r, supplies=as_measured(work, VDD=0.4, VIO=3.8)),
                     lambda r, work: dict(r, supplies=as_measured(work, VDD=2.0, VIO=2.0)))
    tn = rec["tournament"]
    w = tn["winner"]
    assert rec["status"] == "placed" and w["outline_mm"] == tn["sizes"][0]["outline_mm"], rec
    assert (w["routed"]["lacks"], w["routed"]["worst"], w["routed"]["lack"]) == ({"VDD": 0.5, "VIO": 0.5}, 0.5, 1.0)
    small = [x for x in tn["losers"] if x["outline_mm"] != w["outline_mm"] and x.get("routed")]
    assert small and all((x["routed"]["lacks"], x["routed"]["lack"]) == ({"VDD": 0.9, "VIO": 0.05}, 0.95) for x in small)
    assert any(x["reason"].split("its supplies are shorter there: ")[-1].startswith("VDD lacks 0.9 of its width against 0.5") for x in small), [x["reason"] for x in small]
    assert not any("VIO lacks" in x["reason"] for x in small) and tn["shrink"].startswith("no smaller outline")


def tracks(r, *lacks):
    """The result `r` of a router that laid the supply VDD as several tracks, each lacking the given share of its 1.00 mm: one
    line per short track, all with the name of the supply, as the engine writes them."""
    lines = [f"width VDD 3.0 A: needs 1.00 mm, reaches {1.0 - v:.2f} mm as a track: SHORT" for v in lacks]
    return dict(r, status="ran", supplies={}, width_short=len(lacks), notes=lines)


@needs_rust
@needs_pcbnew
def test_every_short_track_of_a_supply_counts_not_only_its_worst(tmp_path, monkeypatch):
    """One supply is laid as three short tracks: they lack 0.8, 0.3 and 0.3 of their width in the outline as it came, 0.8 each in
    every smaller one.  The count and the worst track are the same.  Kept by its worst track alone the supply looked the same
    on both and the smaller outline won: all its tracks are compared, the outline stays, and the reason says so."""
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: tracks(r, 0.8, 0.8, 0.8), lambda r, work: tracks(r, 0.3, 0.8, 0.3))
    tn = rec["tournament"]
    w = tn["winner"]
    assert rec["status"] == "placed" and w["outline_mm"] == tn["sizes"][0]["outline_mm"], rec
    assert (w["routed"]["widths"], w["routed"]["branches"], w["routed"]["worst"], w["routed"]["lack"]) == (3, {"VDD": [0.8, 0.3, 0.3]}, 0.8, 1.4)
    small = [x for x in tn["losers"] if x["outline_mm"] != w["outline_mm"] and x.get("routed")]
    assert small and all((x["routed"]["widths"], x["routed"]["worst"], x["routed"]["lack"]) == (3, 0.8, 2.4) for x in small)
    assert any("shorter there: VDD lacks 2.4 widths over 3 short track(s) against 1.4 over 3" in x["reason"] for x in small), [x["reason"] for x in small]
    assert len(tn["sizes"]) > 1 and not any(s["routed_clean"] for s in tn["sizes"][1:]) and tn["shrink"].startswith("no smaller outline")


@needs_rust
@needs_pcbnew
def test_a_smaller_outline_with_more_short_tracks_is_not_routed_clean(tmp_path, monkeypatch):
    """One supply has one short track in the outline as it came and three in every smaller one, each lacking the same 0.3.  A
    smaller outline was called routed clean and the search went on to shrink from it: with more short widths than the best
    clean board it is refused, and the search looks for a larger one."""
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: tracks(r, 0.3, 0.3, 0.3), lambda r, work: tracks(r, 0.3))
    tn = rec["tournament"]
    w = tn["winner"]
    assert rec["status"] == "placed" and w["outline_mm"] == tn["sizes"][0]["outline_mm"] and w["routed"]["widths"] == 1, rec
    sizes = [s["outline_mm"][0] for s in tn["sizes"]]
    assert len(sizes) == 3 and not any(s["routed_clean"] for s in tn["sizes"][1:]) and sizes[1] < sizes[2] < sizes[0], tn["sizes"]
    small = [x for x in tn["losers"] if x["outline_mm"] != w["outline_mm"] and x.get("routed")]
    assert any("3 short supply width(s) against 1" in x["reason"] for x in small), [x["reason"] for x in small]


def test_the_short_tracks_of_a_supply_are_compared_one_supply_at_a_time():
    """What `shorter` says of supplies with several short tracks: a worse worst one, more lacking together, more of them although
    they lack less together; nothing for the same tracks in another order, or for fewer.  A supply the plan judged keeps the
    plan's word, and its short tracks are compared as well."""
    run = lambda *v, **k: {"routed": T.measured(dict(tracks(dict(CLEAN), *v), **k))}                # noqa: E731
    a = run(0.8, 0.3, 0.3)
    assert T.shorter(run(0.3, 0.3, 0.8), a) == [] and T.shorter(run(0.8, 0.3), a) == []
    assert T.shorter(run(0.9, 0.1, 0.1), a) == ["VDD lacks 0.9 of its width against 0.8"]
    assert T.shorter(run(0.2, 0.2), run(0.5)) == ["2 short supply width(s) against 1"]
    plan = lambda v, mm: run(v, supplies={"VDD": NECK.format(mm)})                                 # noqa: E731
    assert (plan(0.9, 3.0)["routed"]["widths"], plan(0.9, 3.0)["routed"]["lacks"], plan(0.9, 3.0)["routed"]["branches"]) == (2, {"VDD": 0.25}, {"VDD": [0.9, 0.25]})
    assert T.shorter(plan(0.5, 2.0), plan(0.9, 3.0)) == ["VDD lacks 0.5 of its width against 0.25"]
    assert T.shorter(plan(0.9, 3.0), plan(0.5, 3.0)) == ["VDD lacks 0.9 of its width on its worst track against 0.5"]


@needs_rust
@needs_pcbnew
def test_what_the_plain_step_says_reaches_the_log_of_the_tournament(tmp_path, monkeypatch, capsys):
    """The plain step inside the tournament judges its placements in copies too.  When the copies give no answer it says so and
    works one after the other; it was started without a log, so nobody heard it."""
    def place(board, cons, spec=None, fixed=None, check=None, refuse=None, log=None, *a, real=F.place, **k):
        if log:
            log("fastplace: judged here, one after the other")
        return real(board, cons, spec, fixed, check, refuse, log, *a, **k)
    monkeypatch.setattr(F, "place", place)
    rec = whole_step(tmp_path, monkeypatch, lambda r, work: r)
    assert "tournament" in rec and "tournament: the plain step: fastplace: judged here, one after the other" in capsys.readouterr().out


def test_how_much_a_supply_is_short_comes_from_its_measurement(tmp_path):
    """`lack` is the share of its width a short supply lacks.  The router's words are rounded to a tenth of a millimetre; with
    the measurement they were made from, the numbers are the measurement's.  Words alone (a run without that file) count as
    printed, and a width that prints as all there is as half the last digit, never as the whole and never as nothing.  Words
    without the two numbers, or of a supply that is short for another reason than its width, are the whole.  A run keeps the
    measure per supply; the supply that lacks most ranks first, then the sum, both before the area."""
    said = as_measured(str(tmp_path), A=3.97, B=2.0, C=3.949)
    exact = T.records({"supplies": said}, str(tmp_path))
    assert said["A"].startswith("NOT MET (width)") and "needs 4.0 mm for 10 K, 4.0 mm measured" in said["A"]
    assert (T.lack(said["A"], exact["A"]), T.lack(said["B"], exact["B"]), T.lack(said["C"], exact["C"])) == (0.0075, 0.5, 0.0125)
    assert T.lack(said["A"]) == 0.0125 and T.lack(said["B"]) == 0.5    # the words alone: half a tenth of 4 mm, and what they print
    assert T.lack(said["A"], exact["B"]) == 0.0125                     # a measurement the words were not made from is not theirs
    assert T.records({"supplies": said}, str(tmp_path / "none")) == {} and T.records({}, str(tmp_path)) == {}
    assert T.lack("width VBUS 3.0 A: needs 2.00 mm, reaches 1.50 mm as a track: SHORT") == 0.25
    assert T.lack(NECK.format(1.0)) == 0.75 and T.lack("NOT MET (width): U2 3.0 A needs 4.0 mm for 10 K, at least 3.0 mm measured (at most 12 K)") == 0.25
    assert T.lack(SHORT["VDD"]) == 1.0 and T.lack("NOT MEASURED (planned only)") == 1.0
    assert T.lack("NOT MET (vias): U2 3.0 A needs 4.0 mm for 10 K, 4.0 mm measured (9.0 K) at 1,1 on F.Cu, via 3.00 of 2.00 A, 1 above the limit") == 1.0
    assert T.lack("width VBUS 3.0 A: needs 2.00 mm, reaches 2.00 mm as a track, 1 of 2 vias at a layer change: SHORT") == 1.0
    m = T.measured(dict(CLEAN, width_short=2, notes=["width A 1.0 A: needs 1.0 mm, reaches 2.0 mm from U1 to U2, pads allow 2.0 mm",
                                                     "width B 3.0 A: needs 2.0 mm, reaches 1.0 mm from U1 to U3, pads allow 1.0 mm: SHORT, not possible at these pads"]))
    assert (m["widths"], m["lacks"], m["worst"], m["lack"]) == (2, {"B": 0.5, T.UNNAMED: 1.0}, 1.0, 1.5)   # the short one without a line: the whole
    m = T.measured(dict(CLEAN, width_short=3, notes=[]))               # three short ones without a line: three wholes, none more than whole
    assert (m["widths"], m["lacks"], m["worst"], m["lack"]) == (3, {T.UNNAMED: 3.0}, 1.0, 3.0)
    run = lambda **reached: T.measured(dict(CLEAN, status="supplies short", supplies=as_measured(str(tmp_path), **reached)), str(tmp_path))   # noqa: E731
    grade = {"rules": {}, "score": 1.0}
    wide = {"name": "a", "box": (0, 0, 30, 20), "grade": grade, "routed": run(VDD=3.0)}
    tight = {"name": "b", "box": (0, 0, 20, 20), "grade": grade, "routed": run(VDD=2.0)}
    assert T.key(wide) < T.key(tight) and T.key(dict(tight, routed=wide["routed"])) < T.key(wide)
    even = {"name": "c", "box": (0, 0, 30, 20), "grade": grade, "routed": run(VDD=2.0, VIO=2.0)}
    one = {"name": "d", "box": (0, 0, 20, 20), "grade": grade, "routed": run(VDD=0.4, VIO=3.8)}
    assert (one["routed"]["lack"], even["routed"]["lack"]) == (0.95, 1.0) and T.key(even) < T.key(one)   # less in sum, one nearly gone: behind
    assert T.shorter(one, even) == ["VDD lacks 0.9 of its width against 0.5"] and T.shorter(even, one) == ["VIO lacks 0.5 of its width against 0.05"]
    assert T.shorter(wide, wide) == [] and T.shorter(tight, wide) == ["VDD lacks 0.5 of its width against 0.25"]


def test_the_router_is_the_engines_that_plan_and_measure_the_supplies_too(tmp_path, monkeypatch):
    """A routed board that was judged is taken again for the same router only.  With the supplies laid first, the copper of that
    board is the planner's and its verdict the judge's: a change in either engine is another router."""
    from fluxplace import supplyplan as SP
    code = T.router_code()
    assert {os.path.abspath(p) for p in (SP.SRC, SP.JUDGE)} <= set(code) and code[0] == os.path.abspath(AR.SRC)
    assert len(code) == len(set(code)) and all(os.path.exists(p) for p in code)
    board = tmp_path / "b.kicad_pcb"
    board.write_text("(kicad_pcb)\n")
    before = T.inputs(str(board), {})
    copies = [shutil.copy(p, tmp_path / os.path.basename(p)) for p in code]
    monkeypatch.setattr(T, "router_code", lambda: copies)
    assert T.inputs(str(board), {}) == before
    for src in (SP.SRC, SP.JUDGE):
        with open(tmp_path / os.path.basename(src), "a") as f:
            f.write("\n// a rule changed\n")
        now = T.inputs(str(board), {})
        assert now["router"] != before["router"] and {k for k in now if now[k] != before[k]} == {"router"}, src
        before = now
