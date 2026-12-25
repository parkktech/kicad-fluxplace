"""The trace planner of the native placer (native/fastplace.rs) on synthetic boards: what it lays, when it stops, what its exact
check finds, and that a run never loses its placements to it."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import fastplace as F, routediag as RD
from fastkit import chip, circuit, cons_of, faults, needs_rust, one_engine, planned   # noqa: F401  (one_engine: a fixture)


@needs_rust
def test_the_trace_planner_lays_every_connection_and_the_exact_check_agrees(tmp_path):
    """What the grid calls clean is clean when the laid traces themselves are measured; the same input gives the same plan.
    Spring starts without one move of the search: the parts lie spread out."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 3, "plan": 3_000_000})
    sols = planned(B, cons, tmp_path, (2, 3, 3))
    for s in sols:
        p = s["plan"]
        assert p["stop"] == "clean" and p["jammed"] == p["open"] == p["close"] == p["exact"] == 0, p
        assert p["length_mm"] > 0.9 * s["wire_mm"] and p["work"] > 0
    assert planned(B, dict(cons, flow={"fastplace": dict(F.config(cons), threads=1)}), tmp_path, (2, 3, 3), tag="again") == sols
    bare = planned(B, cons_of(fast={"seconds": 0, "threads": 3}), tmp_path, (2, 3, 3), tag="bare")
    assert all("plan" not in s for s in bare) and [s["at"] for s in bare] == [s["at"] for s in sols]     # a plan changes no placement
    assert (F.plan_work({"plan": True}, 10), F.plan_work({"plan": 500}, 10), F.plan_work({}, 10)) == (10 * F.PLAN_WORK, 500, 0)


@needs_rust
def test_the_exact_check_finds_what_the_grid_lets_through(tmp_path):
    """A grid that keeps no clearance round the pads (the seventh value of the PLAN record, for this test) sees no trace collide.
    The check that measures the traces is not misled: it uses the board's clearance."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 3_000_000})
    blind = lambda t: "\n".join(ln + " 0" if ln.startswith("PLAN ") else ln for ln in t.split("\n"))     # noqa: E731
    p = planned(B, cons, tmp_path, (3,), text=blind)[0]["plan"]
    assert p["jammed"] == 0 and p["exact"] > 0 and p["hot"], p
    assert p["stop"] == "clean on the grid, but the exact check faults a trace or a via"


def gate(opening):
    """Eight connections from the left of a 12 mm high board to the right, through a wall of drilled pads that leaves at least `opening` mm at the bottom."""
    nets = [f"N{k}" for k in range(8)]
    side = lambda ref, x: g.fp(ref, x, 6, [g.pad(str(k + 1), 0, -3.5 + k, n, 0.5, 0.5) for k, n in enumerate(nets)], locked=True, court=(-0.5, -4, 0.5, 4))   # noqa: E731
    posts = [g.pad(str(k + 1), 0, k * 1.1, "", 1.0, 1.0, typ="thru_hole") for k in range(int((11.5 - opening) / 1.1) + 1)]
    return side("J1", 3) + side("J2", 17) + g.fp("W1", 10, 0.6, posts, locked=True, court=(-0.6, -0.6, 0.6, 11))


@needs_rust
def test_where_traces_have_no_room_the_plan_counts_it_and_says_why_it_stopped(tmp_path):
    """Nothing may move.  Through a wide opening all eight traces pass; through one of 1 mm they cannot, on three layers."""
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 3_000_000}, lock={"refs": ["J1", "J2", "W1"]})
    plan = {}
    for name, opening in (("wide", 6.0), ("narrow", 0.6)):
        d = tmp_path / name
        d.mkdir()
        B = RD.load(g.board(d, gate(opening) + chip("R1", 5, 10.5, "X", "Y"), outline=(0, 0, 20, 12)))
        plan[name] = planned(B, cons, d, (0,))[0]["plan"]
    assert plan["wide"]["stop"] == "clean" and plan["wide"]["jammed"] + plan["wide"]["exact"] + plan["wide"]["open"] == 0, plan["wide"]
    p = plan["narrow"]
    assert p["jammed"] + p["open"] > 0 and p["exact"] > 0 and p["stop"] == "no fewer faults for the rounds it may wait", p
    assert all(8 < x < 12 for x, _y, _w in p["hot"]), p["hot"]                             # where it jams: at the wall
    B = RD.load(str(tmp_path / "narrow" / "b.kicad_pcb"))
    short = planned(B, cons_of(fast={"seconds": 0, "threads": 1, "plan": 1}, lock={"refs": ["J1", "J2", "W1"]}), tmp_path, (0,), tag="short")[0]["plan"]
    assert short["stop"] == "the work it may do is used" and short["jammed"] + short["open"] > 0


@needs_rust
def test_a_plan_begun_from_saved_traces_lays_only_what_a_move_disturbed(tmp_path):
    """The traces of a plan come back with the placement.  Given to the next plan of the same placement they are all kept, at no
    work; after one part moved to a free place its own traces are laid again and little else."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 3_000_000, "tidy": False})   # (the placement the figures below were taken on)
    cold = planned(B, cons, tmp_path, (3,))[0]
    assert cold["plan"]["stop"] == "clean" and cold["plan"]["work"] > 50_000 and len(cold["laid"]) > 60
    B2 = F.moved_board(B, F.poses(B, cold["at"]))

    def again(board, tag, laid=cold["laid"]):
        text, refs = F.export(board, cons, starts=[(0, 1.0, 0.0, 1.0)], laid=laid)
        return F.solve(text, refs, F.config(cons), str(tmp_path), tag=tag)[0][0]

    same = again(B2, "same")
    assert (same["plan"]["rounds"], same["plan"]["work"], same["plan"]["stop"]) == (0, 0, "clean"), same["plan"]
    assert sorted(same["laid"]) == sorted(cold["laid"])
    assert again(B2, "bare", laid=None)["plan"]["work"] == cold["plan"]["work"]            # without them: the whole work again
    stays = lambda s, but=None: all(v[:2] == B2["parts"][r]["pos"] or r == but for r, v in s["at"].items())   # noqa: E731
    assert stays(same)
    names = sorted({q["net"] for p in B["parts"].values() for q in p["pads"] if q["net"]})
    for ref, (dx, dy) in ((r, d) for r in sorted(cold["at"]) if r.startswith("R") for d in ((-3, 0), (3, 0), (0, -3), (0, 3))):
        x, y = B2["parts"][ref]["pos"]
        moved = again(F.moved_board(B2, F.poses(B2, {ref: (x + dx, y + dy, 0, False)})), "moved")
        if moved["hard"] == 0 and stays(moved, ref) and moved["at"][ref][:2] == (x + dx, y + dy):
            break                                                                          # a free place: the engine left it there
    else:
        raise AssertionError("no resistor can move 3 mm to a free place")
    mine = {names.index(q["net"]) for q in B["parts"][ref]["pads"]}
    changed = {t[0] for t in set(map(repr_of, cold["laid"])) ^ set(map(repr_of, moved["laid"]))}
    assert moved["plan"]["stop"] == "clean" and mine <= changed and len(changed) <= 6, (mine, changed)
    assert 0 < moved["plan"]["work"] < 0.3 * cold["plan"]["work"], moved["plan"]


def repr_of(t):
    return t[0], t[1], tuple(t[2])


@needs_rust
def test_where_the_plan_jams_the_parts_there_move_apart_until_it_is_clean(tmp_path):
    """A short search leaves one of three starts with traces that cannot be laid.  With the jam loop the parts round the jam are
    moved, the least that clears it, and the plan comes clean; a start whose plan was clean is not touched."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    fast = {"seconds": 0.5, "threads": 3, "plan": 30_000_000, "seed": 1, "tidy": False}   # (with the rows straightened no plan of these three jams)
    off = planned(B, cons_of(fast=fast), tmp_path, (0, 2, 3), tag="off")
    on = planned(B, cons_of(fast=dict(fast, jam=8)), tmp_path, (0, 2, 3), tag="on")
    off, by = {s["start"]: s for s in off}, {s["start"]: s for s in on}                    # the results come best first
    bad = [k for k, s in off.items() if faults(s)]
    assert bad and len(bad) < len(off), [faults(s) for s in off.values()]
    for k, a in off.items():
        b = by[k]
        assert b["hard"] == 0 and faults(b) == 0 and b["plan"]["stop"] == "clean", b["plan"]
        if k in bad:
            assert b["plan"]["loops"] > 0 and b["plan"]["faults_before"] == faults(a) and b["at"] != a["at"]
            assert b["wire_mm"] < 1.1 * a["wire_mm"]
        else:
            assert b == a
    assert planned(B, cons_of(fast=dict(fast, jam=8, threads=1)), tmp_path, (0, 2, 3), tag="again") == on


@needs_rust
def test_the_hard_stop_of_a_run_also_ends_its_plan_and_says_so(tmp_path):
    """The time limit only guards against an overloaded machine, but it holds for the whole run: a plan that went on after it was
    killed together with the engine, and no start had a result.  Scattered parts, no search: a plan that needs many rounds."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    text, _refs = F.export(B, cons_of(), starts=[(2, 1.0, 0.0, 1.0)])
    (tmp_path / "in.txt").write_text(text)
    run = subprocess.run([F.binary(), str(tmp_path / "in.txt"), str(tmp_path / "out.sol"), "threads=1", "moves=0", "cap=0", "plan=30000000", "jam=8"],
                         capture_output=True, text=True)
    plan = [ln.split() for ln in (tmp_path / "out.sol").read_text().splitlines() if ln.startswith("PLAN ")]
    assert run.returncode == 0 and " cut 1 " in run.stdout and len(plan) == 1, run.stdout
    fig = dict(zip(F.PLAN, plan[0][2:]))
    assert F.STOPS[int(plan[0][-1])] == "the time limit of the run struck" and int(fig["rounds"]) <= 1 and int(fig["loops"]) == 0, fig


@needs_rust
def test_the_work_a_plan_may_do_is_counted_inside_a_round(tmp_path):
    """The limit was read after a whole round over every net: on a large board one round was many times the budget, and a run
    with `plan = 1` laid traces for a minute.  It is read cell by cell: no plan does more work than it may."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    for work in (1, 5000):
        cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": work})
        s = planned(B, cons, tmp_path, (2,), tag=f"w{work}")[0]
        assert s["plan"]["work"] <= work and s["plan"]["stop"] == "the work it may do is used" and s["plan"]["open"] > 0, s["plan"]
        assert len(s["at"]) == 39                                       # every part that may move: 40 less the locked U1


@needs_rust
def test_a_plan_that_is_ended_from_outside_does_not_take_the_placements_with_it(tmp_path, monkeypatch):
    """The engine wrote its file once, after the last trace: killed in the plan (time, memory), the whole search was lost and the
    step kept the old board.  Every start is on file before the first trace is laid; `solve` returns them and says what happened."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0.2, "threads": 2, "plan": 2_000_000_000, "jam": 50})
    whole = planned(B, cons_of(fast={"seconds": 0.2, "threads": 2}), tmp_path, (2, 2, 3), tag="whole")

    class Killed(subprocess.Popen):
        """The engine, killed as soon as it says that the placements are written."""
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            pipe = self.stdout

            def lines():
                for line in pipe:
                    if line.startswith("placed "):
                        self.kill()
                    yield line
            self.stdout = lines()

    monkeypatch.setattr(F.subprocess, "Popen", Killed)
    said = []
    t, refs = F.export(B, cons, starts=[(k, 1.0, 0.0, 1.0) for k in (2, 2, 3)])
    sols, res = F.solve(t, refs, F.config(cons), str(tmp_path), log=said.append, tag="killed")
    assert "ended while it laid the traces" in res["unplanned"] and any("ended while it laid" in ln for ln in said), (res, said)
    assert all("plan" not in s for s in sols) and [s["at"] for s in sols] == [s["at"] for s in whole]


def test_plan_takes_a_word_for_true_and_names_a_wrong_one():
    assert (F.plan_work({"plan": "yes"}, 10), F.plan_work({"plan": "off"}, 10), F.plan_work({"plan": "700"}, 10)) == (10 * F.PLAN_WORK, 0, 700)
    with pytest.raises(ValueError, match=r"\[flow.fastplace\] plan"):
        F.plan_work({"plan": "maybe"}, 10)


@needs_rust
def test_a_board_too_large_for_the_planner_says_so(tmp_path):
    """Above 12 million cells the planner laid nothing and said nothing."""
    B = RD.load(g.board(tmp_path, chip("R1", 5, 5, "A", "B") + chip("R2", 9, 5, "A", "B"), outline=(0, 0, 1500, 1500)))
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 1000})
    t, refs = F.export(B, cons, starts=[(0, 1.0, 0.0, 1.0)])
    sols, res = F.solve(t, refs, F.config(cons), str(tmp_path))
    assert "plan" not in sols[0] and res["no_plan"].startswith("no plan: a grid of one track pitch has") and "more than the 12000000" in res["no_plan"], res
