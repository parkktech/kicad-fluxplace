"""The trace planner of the native placer (native/fastplace.rs) on synthetic boards: what it lays, when it stops, what its exact
check finds, and that a run never loses its placements to it."""
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import fastplace as F, routediag as RD
from fastkit import checked, chip, circuit, cons_of, faults, needs_rust, one_engine, planned, quad, sheet   # noqa: F401  (one_engine: a fixture)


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


# ---- the exact check on traces written by hand (`check=1`): every rule it measures has a case that is clean and one that is not ----

LEFT, RIGHT, LOW, FAR = (2.2, 6.2, 1, 0), (17.8, 6.2, 1, 0), (2.2, 2.2, 1, 1), (17.8, 2.2, 1, 1)      # two nets, each a pad at both ends
BACK = (17.8, 9.8, 2, 0)                                                                          # the first net's far pad on the back
ROW = lambda net, y: (net, 0, [(0, 2.2, y), (0, 17.8, y)])                                        # noqa: E731
TWO = [ROW(0, 6.2), ROW(1, 2.2)]
HOP = (0, 0, [(0, 2.2, 6.2), (0, 10.2, 6.2), (1, 10.2, 6.2), (1, 10.2, 9.8), (1, 17.8, 9.8)])     # to the back by a via at 10.2, 6.2
AREA = [(8, 5), (12, 5), (12, 7.4), (8, 7.4)]


@needs_rust
def test_the_exact_check_measures_the_hole_the_edge_and_the_end_of_a_trace(tmp_path):
    """Traces written by hand, 0.2 mm wide on a board with 0.2 mm clearance, 0.25 mm to a hole and 0.3 mm to the edge.  Two rows
    with room are clean.  A hole of a part 0.2 mm from a trace is found, a small one and one of 6 mm (wider than the squares the
    check sorts its copper into: a hole lies in every square it reaches into); 0.3 mm away both are clean.  A trace 0.1 mm from
    the outline and a trace that ends short of its pad are found."""
    pads = [LEFT, RIGHT, LOW, FAR]
    assert checked(sheet(pads, TWO), tmp_path) == (0, [])
    for hole, y in (((10.2, 7.0, 0.5), 7.1), ((10.2, 9.5, 3.0), 9.6)):
        n, at = checked(sheet(pads, TWO, holes=[hole]), tmp_path)
        assert n > 0 and all(q[1] == 6.2 and abs(q[0] - 10.2) < 1 for q in at), (hole, at)
        assert checked(sheet(pads, TWO, holes=[(hole[0], y, hole[2])]), tmp_path)[0] == 0
    n, at = checked(sheet([LEFT, RIGHT, (2.2, 0.2, 1, 1), (17.8, 0.2, 1, 1)], [ROW(0, 6.2), ROW(1, 0.2)]), tmp_path)
    assert n > 30 and {q[1] for q in at} == {0.2}
    assert checked(sheet(pads, [ROW(0, 6.2), (1, 0, [(0, 2.2, 2.2), (0, 15.0, 2.2)])]), tmp_path) == (1, [(17.8, 2.2)])


@needs_rust
def test_the_exact_check_measures_a_via_as_copper_and_as_a_hole(tmp_path):
    """A via of 0.5 mm with a 0.3 mm hole.  Alone it is clean.  On a pad it is found.  A hole of a part 0.55 mm from its hole is
    clean while two holes may be 0.25 mm apart and found when they must be 0.6 mm apart.  A trace of another net that ends
    0.57 mm from its middle keeps the 0.2 mm to its copper; it keeps 0.32 mm to its hole: clean with a hole clearance of 0.25 mm,
    found with one of 0.35 mm (the hole of a via is a hole like that of a part)."""
    pads = [LEFT, BACK, LOW, FAR]
    assert checked(sheet(pads, [HOP, ROW(1, 2.2)]), tmp_path) == (0, [])
    on_pad = (0, 0, [(0, 2.2, 6.2), (1, 2.2, 6.2), (1, 2.2, 9.8), (1, 17.8, 9.8)])
    assert checked(sheet(pads, [on_pad, ROW(1, 2.2)]), tmp_path) == (1, [(2.2, 6.2)])
    hole = [(11.4, 6.2, 0.5)]
    assert checked(sheet(pads, [HOP, ROW(1, 2.2)], holes=hole), tmp_path)[0] == 0
    assert checked(sheet(pads, [HOP, ROW(1, 2.2)], holes=hole, plan=(0.2, 0.2, 0.5, 0.3, 0.6, 0.3)), tmp_path) == (1, [(10.2, 6.2)])
    pads, past = [LEFT, BACK, (17.8, 5.8, 1, 1), (10.6, 2.2, 1, 1)], (1, 0, [(0, 17.8, 5.8), (0, 10.6, 5.8), (0, 10.6, 2.2)])
    assert checked(sheet(pads, [HOP, past]), tmp_path)[0] == 0
    n, at = checked(sheet(pads, [HOP, past], hole_gap=0.35), tmp_path)
    assert n > 1 and (10.2, 6.2) in at and all(abs(q[0] - 10.2) < 1 and abs(q[1] - 6.2) < 1 for q in at), at      # the via and the trace


@needs_rust
def test_the_exact_check_measures_by_the_class_and_the_width_of_a_net(tmp_path):
    """Two rows 0.8 mm apart, 0.6 mm of room between them: clean by the board's 0.2 mm, found on both rows when the class of one
    net asks for 1.0 mm.  Two rows 0.4 mm apart (the second comes up from its pads below): clean as 0.2 mm traces, found when one net is 1.0 mm wide (a wide net is
    measured at its width, not at the least track)."""
    near, rows = [LEFT, RIGHT, (2.2, 5.4, 1, 1), (17.8, 5.4, 1, 1)], [ROW(0, 6.2), ROW(1, 5.4)]
    assert checked(sheet(near, rows), tmp_path)[0] == 0
    n, at = checked(sheet(near, rows, nets={1: (0.4, 1.0)}), tmp_path)
    assert n > 60 and {q[1] for q in at} == {6.2, 5.4}
    tight = [LEFT, RIGHT, (4.2, 2.2, 1, 1), (15.8, 2.2, 1, 1)]
    rows = [ROW(0, 6.2), (1, 0, [(0, 4.2, 2.2), (0, 4.2, 5.8), (0, 15.8, 5.8), (0, 15.8, 2.2)])]
    assert checked(sheet(tight, rows), tmp_path)[0] == 0
    n, at = checked(sheet(tight, rows, nets={1: (1.2, 0)}), tmp_path)
    assert n > 50 and {6.2, 5.8} <= {q[1] for q in at}


@needs_rust
def test_the_exact_check_keeps_traces_and_vias_out_of_rule_areas(tmp_path):
    """A rule area across a trace.  Without tracks on the trace's layer: every piece in it is found; on the other layer, or
    closed to vias only: clean.  A via in an area without vias is found, also when only its copper reaches into the area;
    one track pitch farther it is clean."""
    pads = [LEFT, RIGHT, LOW, FAR]
    n, at = checked(sheet(pads, TWO, bars=[(1, 1, 1, AREA)]), tmp_path)
    assert n >= 10 and all(7.5 < q[0] < 12.5 and q[1] == 6.2 for q in at), at
    assert checked(sheet(pads, TWO, bars=[(1, 0, 2, AREA)]), tmp_path)[0] == 0
    assert checked(sheet(pads, TWO, bars=[(0, 1, 3, AREA)]), tmp_path)[0] == 0
    pads, rows = [LEFT, BACK, LOW, FAR], [HOP, ROW(1, 2.2)]
    assert checked(sheet(pads, rows, bars=[(0, 1, 3, AREA)]), tmp_path) == (1, [(10.2, 6.2)])
    beside = lambda x: [(x, 5), (12, 5), (12, 7.4), (x, 7.4)]                                     # noqa: E731
    assert checked(sheet(pads, rows, bars=[(0, 1, 3, beside(10.4))]), tmp_path) == (1, [(10.2, 6.2)])
    assert checked(sheet(pads, rows, bars=[(0, 1, 3, beside(10.8))]), tmp_path)[0] == 0


# ---- the planner on boards with rule areas, a wide hole clearance, a class of its own, wide nets and pads that only need a via ----

def area(x0, y0, x1, y1, layers='"F.Cu" "In1.Cu" "B.Cu"', tracks="not_allowed", vias="not_allowed"):
    return (f'(zone (net 0) (net_name "") (layers {layers}) (name "area") (hatch edge 0.5) '
            f'(keepout (tracks {tracks}) (vias {vias}) (pads allowed) (copperpour allowed) (footprints allowed)) '
            f'(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1}))))\n')


def lane(tmp_path, name, more="", project=None):
    """Eight connections from the left of a 20 x 12 mm board to the right; only one resistor in a corner may move."""
    nets = [f"N{k}" for k in range(8)]
    side = lambda ref, x: g.fp(ref, x, 6, [g.pad(str(k + 1), 0, -3.5 + k, n, 0.5, 0.5) for k, n in enumerate(nets)], locked=True, court=(-0.5, -4, 0.5, 4))   # noqa: E731
    d = tmp_path / name
    d.mkdir()
    path = g.board(d, side("J1", 3) + side("J2", 17) + chip("R1", 6, 11, "X", "Y") + more, outline=(0, 0, 20, 12))
    if project:
        (d / "b.kicad_pro").write_text(json.dumps(project))
    return RD.load(path), d


LANE = dict(fast={"seconds": 0, "threads": 1, "plan": 3_000_000}, lock={"refs": ["J1", "J2"]})


def rules(text):
    """track, clearance, via, drill of an engine input, and its lines by their first word."""
    rows = [ln.split() for ln in text.split("\n") if ln]
    return [float(v) for v in next(r for r in rows if r[0] == "PLAN")[1:5]], lambda word: [r for r in rows if r[0] == word]


def clean(s):
    p = s["plan"]
    return p["stop"] == "clean" and p["jammed"] + p["open"] + p["close"] + p["exact"] == 0


def hops(s):
    """Where the traces of a result change layer: the middles of its vias."""
    return {(a[1], a[2]) for _net, _tap, pts in s["laid"] for a, z in zip(pts, pts[1:]) if a[0] != z[0]}


@needs_rust
def test_the_planner_lays_no_trace_through_an_area_without_tracks(tmp_path):
    """A rule area without tracks and vias closes the board from 2.4 mm upwards on every layer: all eight connections pass
    below it and no piece of a trace reaches into it, by the planner's own count, by the exact check and measured here."""
    B, d = lane(tmp_path, "wall", area(9, 2.4, 11, 12))
    text, _refs = F.export(B, cons_of(**LANE), starts=[(0, 1.0, 0.0, 1.0)])
    (track, _gap, _via, _drill), rows = rules(text)
    assert [r[1:4] for r in rows("BAR")] == [["1", "1", "7"]]
    s = planned(B, cons_of(**LANE), d, (0,))[0]
    assert clean(s) and len(s["laid"]) >= 8, s["plan"]
    lines = [(a, z) for _net, _tap, pts in s["laid"] for a, z in zip(pts, pts[1:])]
    inside = [(a, z) for a, z in lines if max(a[1], z[1]) > 9 - track / 2 and min(a[1], z[1]) < 11 + track / 2 and max(a[2], z[2]) > 2.4 - track / 2]
    assert lines and not inside, inside[:3]


@needs_rust
def test_the_planner_sets_no_via_in_an_area_without_vias(tmp_path):
    """The front is closed to tracks across the board, so every connection changes layer twice.  Left alone the planner sets
    the first via just before that wall; there, over the last 3 mm, vias are not allowed.  Every via stands clear of that area
    with all its copper."""
    B, d = lane(tmp_path, "pocket", area(9, 0, 11, 12, '"F.Cu"', vias="allowed") + area(6, 0, 9, 12, tracks="allowed"))
    text, _refs = F.export(B, cons_of(**LANE), starts=[(0, 1.0, 0.0, 1.0)])
    (_track, _gap, via, _drill), rows = rules(text)
    assert sorted(r[1:4] for r in rows("BAR")) == [["0", "1", "7"], ["1", "0", "1"]]
    s = planned(B, cons_of(**LANE), d, (0,))[0]
    assert clean(s) and len(hops(s)) >= 16, s["plan"]
    assert not [q for q in hops(s) if 6 - via / 2 < q[0] < 9 + via / 2], sorted(hops(s))


@needs_rust
def test_the_planner_keeps_the_hole_clearance_and_the_clearance_of_a_class(tmp_path):
    """The project asks for 0.5 mm from copper to a hole and for 0.4 mm round the nets of one class.  Both reach the engine (the
    RULE record, the fifth value of that net).  The front is closed, so every connection has two vias; with the other layers
    left an opening of 3 mm all of them crowd there.  Both plans are clean by the exact check, which measures the hole of a
    via and the clearance of a class (the tests of the exact check above)."""
    project = {"board": {"design_settings": {"rules": {"min_hole_clearance": 0.5}}},
               "net_settings": {"classes": [{"name": "Default", "track_width": 0.15, "clearance": 0.15}, {"name": "apart", "clearance": 0.4}],
                                "netclass_patterns": [{"netclass": "apart", "pattern": "N3"}]}}
    front = area(9, 0, 11, 12, '"F.Cu"', vias="allowed")
    for name, more in (("rows", front), ("opening", front + area(9, 3, 11, 12))):  # (rows: each trace passes the pads of the others)
        B, d = lane(tmp_path, name, more, project)
        text, _refs = F.export(B, cons_of(**LANE), starts=[(0, 1.0, 0.0, 1.0)])
        _plan, rows = rules(text)
        assert float(rows("RULE")[0][2]) == 0.5
        assert [float(r[5]) for r in rows("NET")] == [0.4 if n == "N3" else 0.0 for n in sorted([f"N{k}" for k in range(8)] + ["X", "Y"])]
        s = planned(B, cons_of(**LANE), d, (0,))[0]
        assert clean(s) and len(hops(s)) >= 16, (name, s["plan"])


@needs_rust
def test_a_wide_net_is_laid_at_its_width(tmp_path):
    """Two of the eight connections through the opening are 0.6 mm wide (the width of their NET records, as a supply has it).
    They are laid with the room their width takes: the exact check, which measures them at 0.6 mm, finds nothing."""
    B = RD.load(g.board(tmp_path, gate(6.0) + chip("R1", 5, 10.5, "X", "Y"), outline=(0, 0, 20, 12)))
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 3_000_000}, lock={"refs": ["J1", "J2", "W1"]})

    def wide(text):
        rows, k, track = text.split("\n"), -1, rules(text)[0][0]
        for i, ln in enumerate(rows):
            if ln.startswith("NET "):
                k, v = k + 1, ln.split()
                if k in (2, 5):                                           # N2 and N5: N0 .. N7 sort first
                    rows[i] = " ".join(v[:2] + [f"{0.6 - track + float(v[2]):.4f}"] + v[3:])
        return "\n".join(rows)

    s = planned(B, cons, tmp_path, (0,), text=wide)[0]
    assert s["plan"]["exact"] == 0 and clean(s), s["plan"]
    thin = planned(B, cons, tmp_path, (0,), tag="thin")[0]
    assert clean(thin) and s["laid"] != thin["laid"]


@needs_rust
def test_a_pad_that_only_needs_a_via_gets_one(tmp_path):
    """TAP records: the supply pads of the circuit reach their net through a via each (their net is a copper area on another
    layer).  Every such pad has a trace of its own that ends in a via, and the plan is clean.  Two pads of one net that stand side by
    side may end in the same via (the planner's rule); pads of two nets never do."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 3_000_000})
    taps = rules(F.export(B, cons)[0])[1]("TAP")
    s = planned(B, cons, tmp_path, (3,))[0]
    own = [(net, pts) for net, tap, pts in s["laid"] if tap]
    assert len(taps) > 10 and len(own) == len(taps) and clean(s), (len(taps), len(own), s["plan"])
    ends = {}
    for net, pts in own:
        assert len(pts) >= 2, pts
        ends.setdefault(pts[-1][1:], set()).add(net)
    assert all(len(v) == 1 for v in ends.values()) and len(taps) / 2 <= len(ends) <= s["plan"]["vias"], ends


def lattice(n=12, m=9, step=7.0, seed=3):
    """`n` x `m` locked 12-pin parts, every pin joined to a pin of a part one to three places away, each part with a supply and a ground pin."""
    import random
    rng = random.Random(seed)
    pins = {(i, j): ["VDD", "GND"] + [None] * 10 for i in range(n) for j in range(m)}
    k = 0
    for at in sorted(pins):
        while None in pins[at]:
            to = (at[0] + rng.randint(-3, 3), at[1] + rng.randint(-3, 3))
            if to == at or None not in pins.get(to, ()):
                if rng.random() < 0.05:
                    pins[at][pins[at].index(None)] = ""
                continue
            pins[at][pins[at].index(None)] = pins[to][pins[to].index(None)] = f"S{k}"
            k += 1
    body = "".join(quad(f"U{i + j * n + 1}", step * (i + 0.5), step * (j + 0.5), v, locked=True) for (i, j), v in sorted(pins.items()))
    return body + chip("R1", step * n + 3, 3, "VDD", "GND"), (0, 0, step * n + 6, step * m)


@needs_rust
def test_a_plan_is_the_same_with_one_thread_and_with_many(tmp_path):
    """Traces are laid side by side only where they cannot reach each other's cells, and the work is added up in the order of the jobs:
    the threads change the time and nothing else.  The log says that they were used."""
    body, box = lattice()
    B = RD.load(g.board(tmp_path, body, outline=box))
    got, said = {}, {}
    for n in (1, 2):
        cons = cons_of(fast={"seconds": 0, "starts": 1, "threads": n, "plan": 6_000_000})
        text, refs = F.export(B, cons, starts=[(0, 1.0, 0.0, 1.0)])
        said[n] = []
        got[n] = F.solve(text, refs, F.config(cons), str(tmp_path), tag=f"t{n}", log=said[n].append)[0][0]
    assert got[1]["plan"] == got[2]["plan"] and got[1]["laid"] == got[2]["laid"]
    assert got[1]["plan"]["rounds"] >= 2 and got[1]["plan"]["work"] > 200_000, got[1]["plan"]
    assert any("up to 2 threads laid traces" in ln for ln in said[2]) and not any("threads laid traces" in ln for ln in said[1]), said


@needs_rust
def test_the_way_from_a_pad_to_its_plane_is_measured_at_the_width_it_is_laid_with(tmp_path):
    """The supply pads reach their plane through a via each, by a trace of the least width; the net itself is 1.2 mm wide, as a heavy
    supply is.  A grid without a fault was said to have faults, because the check measured those short ways at 1.2 mm: the jam loop
    then moved parts that stood well."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 1, "plan": 3_000_000})
    tapped = set()

    def wide(text):
        rows = text.split("\n")
        pads = [ln.split() for ln in rows if ln.startswith("PAD ")]
        tapped.update(int(pads[int(ln.split()[1])][-1]) for ln in rows if ln.startswith("TAP "))
        k = -1
        for i, ln in enumerate(rows):
            if ln.startswith("NET "):
                k, v = k + 1, ln.split()
                rows[i] = " ".join(v[:2] + ["1.4000"] + v[3:]) if k in tapped else ln
        return "\n".join(rows)

    s = planned(B, cons, tmp_path, (3,), text=wide)[0]
    assert tapped and s["plan"]["jammed"] == 0 and s["plan"]["exact"] == 0 and s["plan"]["stop"] == "clean", s["plan"]


def test_as_many_threads_as_named_but_never_more_than_eight_copies(monkeypatch):
    """The engine takes the threads it is given, up to the cores there are; the copies of this process that judge placements hold a
    whole board each and stay at eight."""
    monkeypatch.setattr(F.os, "cpu_count", lambda: 32)
    assert [F.threads(c) for c in ({}, {"threads": 1}, {"threads": 20}, {"threads": 99})] == [8, 1, 20, 32]
    assert [F.copies(c) for c in ({}, {"threads": 2}, {"threads": 20})] == [8, 2, 8]
    monkeypatch.setattr(F.os, "cpu_count", lambda: 4)
    assert F.threads({}) == 1 and F.threads({"threads": 20}) == 4
