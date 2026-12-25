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
from fluxplace import autoroute as AR, drcguard as DG, fastplace as F, placejudge as T, routediag as RD
from fastkit import needs_pcbnew, needs_rust

CLEAN = {"conflicts": 0, "sealed": 0, "blind": 0, "rule_errors": 0, "open": 0, "width_short": 0, "tracks": 9, "vias": 2, "length": 40.0, "time": 0.1, "rounds": 1}
WIDE = ["width VBUS: needs 2 mm, reaches 3 mm", "width VSYS: needs 1 mm, reaches 1.5 mm"]
STOP = "stopped on the time limit after 5 s: 3 conflicts stood"
SHORT = {"VDD": "NOT MET (0.4 mm of 1 mm at the neck)", "VIO": "met (1.2 mm of 1 mm)"}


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
