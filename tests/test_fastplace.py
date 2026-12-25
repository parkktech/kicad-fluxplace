"""The native annealing placer (fastplace.py, native/fastplace.rs) on synthetic boards: what may not move does not move, no rule is
broken, intent and decoupling are honoured, and the old placement stays unless the flow's own score and rules prefer the new one."""
import json
import math
import os
import random
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cli
import pcbgen as g
from fluxplace import fastplace as F, geom as GM, intent as IT, legality as LGL, routediag as RD

needs_rust = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_pcbnew = pytest.mark.skipif(not os.path.exists("/usr/bin/python3") or os.system("/usr/bin/python3 -c 'import pcbnew' 2>/dev/null") != 0, reason="no pcbnew")
FAST = {"enable": True, "seconds": 2, "starts": 4, "threads": 4, "seed": 5}


def chip(ref, x, y, n1, n2, **kw):
    return g.fp(ref, x, y, [g.pad("1", -0.5, 0, n1, 0.5, 0.5), g.pad("2", 0.5, 0, n2, 0.5, 0.5)], name="R_0402", court=(-0.95, -0.5, 0.95, 0.5), **kw)


def quad(ref, x, y, nets, **kw):
    n = (len(nets) + 1) // 2
    return g.ic(ref, x, y, nets, pitch=0.8, court=(-2.7, -0.4 * n - 0.3, 2.7, 0.4 * n + 0.3), **kw)


def circuit(chips=36, size=(50, 40), seed=1, locked=True):
    """Four 12-pin parts on a ring of signals, a series resistor in every signal, a capacitor per part, all thrown on a grid in random order."""
    rng = random.Random(seed)
    w, h = size
    pins = {u: ["VDD", "GND"] + [None] * 10 for u in range(4)}
    nets = []
    for k in range(chips - 4):
        a, b = k % 4, (k + 1) % 4
        if None not in pins[a] or None not in pins[b]:
            a, b = (k + 2) % 4, (k + 3) % 4
        if None not in pins[a] or None not in pins[b]:
            break
        pins[a][pins[a].index(None)], pins[b][pins[b].index(None)] = f"A{k}", f"B{k}"
        nets.append(k)
    spots = [(x, y) for y in range(3, h - 2, 4) for x in range(3, w - 2, 5)]
    rng.shuffle(spots)
    at = [(w * 0.25, h * 0.25), (w * 0.75, h * 0.75), (w * 0.75, h * 0.25), (w * 0.25, h * 0.75)]
    body = "".join(quad(f"U{u + 1}", *at[u], [n or "" for n in pins[u]], locked=locked and u == 0) for u in range(4))
    spots = [s for s in spots if all(abs(s[0] - x) > 4 or abs(s[1] - y) > 4 for x, y in at)]
    refs = [(f"C{u + 1}", "VDD", "GND") for u in range(4)] + [(f"R{k + 1}", f"A{k}", f"B{k}") for k in nets]
    extra = chips - len(refs)
    refs += [(f"R{100 + k}", f"A{k % len(nets)}", "GND") for k in range(extra)]
    return body + "".join(chip(r, *spots.pop(), a, b) for r, a, b in refs)


def cons_of(**kw):
    return dict({"flow": {"fastplace": dict(FAST, **kw.pop("fast", {}))}}, **kw)


def solved(B, cons, tmp_path, k=0):
    """The board model after the engine's result number `k` (the engine alone, no judge)."""
    text, refs = F.export(B, cons)
    sols, res = F.solve(text, refs, F.config(cons), str(tmp_path))
    return F.moved_board(B, F.poses(B, sols[k]["at"])), sols, res


def broken(B, cons):
    return {k: v for k, v in LGL.Legal(B, cons, ()).issues().items() if v}


def dist(B, a, b):
    return IT.link(B, a, b)[0]


@needs_rust
def test_off_without_the_constraint(tmp_path):
    p = g.board(tmp_path, circuit(12), outline=(0, 0, 50, 40))
    before = open(p).read()
    assert F.stage_step(p, {}) is None and F.stage_step(p, {"flow": {"fastplace": {"seconds": 1}}}) is None
    assert open(p).read() == before and os.listdir(tmp_path) and not list(tmp_path.glob("*.fastplace.json"))


@needs_rust
def test_forty_parts_beat_the_grid_and_keep_every_rule(tmp_path):
    p = g.board(tmp_path, circuit(), outline=(0, 0, 50, 40))
    B0, cons = RD.load(p), cons_of()
    assert len(B0["parts"]) == 40 and not broken(B0, cons)
    rec = F.stage_step(p, cons)
    B = RD.load(p)
    assert rec["status"] == "placed", rec["line"]
    assert rec["after"]["score"] < 0.8 * rec["before"]["score"] and rec["after"]["hpwl_mm"] < 0.7 * rec["before"]["hpwl_mm"]
    assert not broken(B, cons) and not [x for x in LGL.collisions(B, cons) if x["level"] == "FAIL"]
    assert F.worse(rec["after"], rec["before"]) == []
    u, v = B0["parts"]["U1"], B["parts"]["U1"]                              # locked: neither moved nor turned
    assert v["pos"] == u["pos"] and v["angle"] == u["angle"] and v["side"] == u["side"]
    assert json.load(open(p[:-len(".kicad_pcb")] + ".fastplace.json"))["status"] == "placed"


@needs_rust
def test_locks_from_the_constraints_hold_with_their_angle(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(20, locked=False), outline=(0, 0, 50, 40)))
    p = B["parts"]["U2"]
    cons = cons_of(lock={"at": {"U2": [*p["pos"], p["angle"]]}}, placement={"fixed": ["C1"]})
    N, _s, _r = solved(B, cons, tmp_path)
    for r in ("U2", "C1"):
        assert N["parts"][r]["pos"] == B["parts"][r]["pos"] and N["parts"][r]["angle"] == B["parts"][r]["angle"]
    assert N["parts"]["U3"]["pos"] != B["parts"]["U3"]["pos"]


@needs_rust
def test_nothing_in_a_keepout_or_a_cut_out(tmp_path):
    edge = "".join(f'(gr_rect (start {a} {b}) (end {c} {d}) (layer "Edge.Cuts"))\n' for a, b, c, d in ((0, 0, 50, 40), (20, 15, 30, 25)))
    body = circuit(24, locked=False)
    p = g.board(tmp_path, body, outline=(0, 0, 50, 40), edge=edge)
    B, cons = RD.load(p), cons_of(keepout=[{"rect": [0, 0, 12, 40], "side": "both", "name": "strip"}])
    for k in range(FAST["starts"]):
        N, sols, _r = solved(B, cons, tmp_path, k)
        assert sols[k]["hard"] == 0 and not broken(N, cons)
        for r, q in N["parts"].items():
            assert q["court"][0] >= 12 - 1e-3, r
            assert not GM.overlap(q["court"], (20, 15, 30, 25), -0.001), r


@needs_rust
def test_near_away_and_region_are_honoured(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(24), outline=(0, 0, 50, 40)))
    cons = cons_of(intent={"near": [{"name": "n", "refs": ["R1"], "to": "U1", "max_mm": 4.0, "hard": True}],
                           "away": [{"name": "a", "a": ["U2"], "b": ["U3"], "min_mm": 15.0}],
                           "region": [{"name": "r", "rect": [0, 20, 20, 40], "keep": "in", "refs": ["U4"]},
                                      {"name": "free", "rect": [30, 0, 50, 12], "side": "F"}]})
    N, _s, _r = solved(B, cons, tmp_path)
    rows = [r for r in IT.check(N, cons, None) if r["kind"] in ("near", "away", "region")]
    assert len(rows) >= 4 and all(r["met"] for r in rows), [r for r in rows if not r["met"]]
    assert dist(N, "R1", "U1") <= 4.0 and not broken(N, cons)


@needs_rust
def test_height_limits_a_region(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(16, size=(30, 24), locked=False), outline=(0, 0, 30, 24)))
    cons = cons_of(placement={"heights": {"U*": 3.0, "R*": 0.5, "C*": 0.5}, "height_region": [{"rect": [0, 0, 15, 24], "side": "F", "max_height_mm": 1.0}]})
    N, _s, _r = solved(B, cons, tmp_path)
    assert all(N["parts"][f"U{k}"]["court"][0] >= 15 - 1e-3 for k in (1, 2, 3, 4))
    F_, _s, _r = solved(B, cons_of(), tmp_path)
    assert any(F_["parts"][f"U{k}"]["court"][0] < 15 for k in (1, 2, 3, 4))              # without the limit they use that half


@needs_rust
def test_a_capacitor_ends_beside_its_pin(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40)))
    N, _s, _r = solved(B, cons_of(), tmp_path)
    for k in range(1, 5):
        cap = N["parts"][f"C{k}"]["pads"][0]
        best = min(math.hypot(cap["x"] - q["x"], cap["y"] - q["y"]) for u in range(1, 5) for q in N["parts"][f"U{u}"]["pads"] if q["net"] == "VDD")
        assert best < 3.0, (k, best)


def crowded():
    """Parts whose courtyards need 89 % of one face of a 14 x 9 mm board."""
    return "".join(quad(f"U{k + 1}", 60 + 8 * k, 6, [f"N{k}_{j}" for j in range(8)]) for k in range(4)) + "".join(
        chip(f"R{k + 1}", 60 + 3 * k, 20, f"N{k % 4}_{k // 4}", f"N{(k + 1) % 4}_{4 + k // 4}") for k in range(16))


@needs_rust
def test_two_faces_only_where_the_constraints_allow_it(tmp_path):
    B = RD.load(g.board(tmp_path, crowded(), outline=(0, 0, 14, 9)))
    one = cons_of()
    N, sols, _r = solved(B, one, tmp_path)
    assert sols[0]["hard"] > 0 and {p["side"] for p in N["parts"].values()} == {"F.Cu"}           # one face is too small
    two = cons_of(placement={"side": {"flip_cost": 0.0, "override": {"U1": "F"}}})
    N, sols, _r = solved(B, two, tmp_path)
    assert sols[0]["hard"] == 0 and not broken(N, two), broken(N, two)
    assert {p["side"] for p in N["parts"].values()} == {"F.Cu", "B.Cu"} and N["parts"]["U1"]["side"] == "F.Cu"
    parts = list(N["parts"].values())
    assert any(GM.overlap(a["court"], b["court"], -0.1) for a in parts for b in parts if a["side"] < b["side"])     # nested on the two faces


@needs_rust
def test_a_through_hole_part_keeps_both_faces_free(tmp_path):
    post = g.fp("J1", 15, 12, [g.pad(str(k), 2.54 * k - 3.81, 0, f"N{k}_0", 1.7, 1.7, typ="thru_hole").replace('(layers "F.Cu")', '(drill 1.0) (layers "*.Cu")')
                               for k in range(4)], name="Header", locked=True, court=(-5.5, -1.5, 5.5, 1.5))
    B = RD.load(g.board(tmp_path, crowded() + post, outline=(0, 0, 30, 24)))
    cons = cons_of(placement={"side": {"flip_cost": 0.0}})
    N, sols, _r = solved(B, cons, tmp_path)
    assert B["parts"]["J1"]["tht"] and sols[0]["hard"] == 0 and not broken(N, cons)
    assert not [r for r, p in N["parts"].items() if r != "J1" and GM.overlap(p["court"], N["parts"]["J1"]["court"], -0.001)]


@needs_rust
def test_no_room_is_reported_and_not_written(tmp_path, capsys):
    body = "".join(quad(f"U{k + 1}", 4, 3 + 9 * k, [f"N{j}" for j in range(8)]) for k in range(2))
    p = g.board(tmp_path, body, outline=(0, 0, 8, 20))
    cons = cons_of(keepout=[{"rect": [0, 4.5, 8, 20], "side": "both", "name": "taken"}])
    txt = open(p).read()
    rec = F.stage_step(p, cons)
    assert rec["status"] == "no room" and rec["moved"] == 0 and open(p).read() == txt
    assert "no room" in capsys.readouterr().out


@needs_rust
def test_a_limit_nobody_can_meet_is_not_a_lack_of_room(tmp_path):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    rec = F.stage_step(p, cons_of(intent={"away": [{"name": "a", "a": ["U2"], "b": ["U3"], "min_mm": 200.0, "hard": True}]}))
    assert rec["status"] == "placed", rec["line"]


@needs_rust
def test_the_old_placement_stays_when_the_score_is_no_better(tmp_path, monkeypatch):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    txt = open(p).read()
    real = F.grade
    monkeypatch.setattr(F, "grade", lambda B, c, s=None, quick=False: dict(real(B, c, s, quick), score=7.0))
    rec = F.stage_step(p, cons_of())
    assert rec["status"] == "kept the old placement" and "PLAN_SCORE" in rec["why"] and open(p).read() == txt
    monkeypatch.setattr(F, "grade", real)
    rec = F.stage_step(p, cons_of(), check=lambda path: 0 if path == p else 2)          # the stage's own fan-out test has the last word
    assert "fan-out blocks 2" in rec["why"] and open(p).read() == txt


@needs_rust
def test_same_seed_same_result_with_any_number_of_threads(tmp_path):
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    a = solved(B, cons_of(fast={"threads": 1, "seconds": 0.5}), tmp_path)[1]
    b = solved(B, cons_of(fast={"threads": 4, "seconds": 0.5}), tmp_path)[1]
    c = solved(B, cons_of(fast={"threads": 4, "seconds": 0.5, "seed": 6}), tmp_path)[1]
    assert a == b and a != c


@needs_rust
def test_a_spring_start_lays_the_parts_out_by_their_nets(tmp_path):
    """Three scattered starts and three spring starts without one move of the search: only the engine's seating follows."""
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 0, "threads": 3})
    text, refs = F.export(B, cons, starts=[(k, 1.0, 0.0, 1.0) for k in (2, 2, 2, 3, 3, 3)])
    sols, _ = F.solve(text, refs, F.config(cons), str(tmp_path))
    wire = {s["start"]: s["wire_mm"] for s in sols}
    assert all(s["hard"] == 0 for s in sols if s["start"] >= 3)                         # seated: no rule is broken
    assert max(wire[k] for k in (3, 4, 5)) < 0.5 * min(wire[k] for k in (0, 1, 2))
    assert len({tuple(sorted(s["at"].items())) for s in sols if s["start"] >= 3}) == 3   # each start its own layout
    again, _ = F.solve(text, refs, dict(F.config(cons), threads=1), str(tmp_path), tag="again")
    assert again == sols                                                                 # and the same one every time
    held = [r for r in refs if r not in sols[0]["at"]]
    assert held and all(r not in s["at"] for s in sols for r in held)                    # what is held stays where it is


def planned(B, cons, tmp_path, starts, text=None, tag="plan"):
    t, refs = F.export(B, cons, starts=[(k, 1.0, 0.0, 1.0) for k in starts])
    return F.solve(text(t) if text else t, refs, F.config(cons), str(tmp_path), tag=tag)[0]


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


def faults(s):
    p = s["plan"]
    return p["jammed"] + p["close"] + p["exact"] + 50 * p["open"]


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
def test_the_smallest_outline_is_reported_and_the_outline_stays(tmp_path):
    p = g.board(tmp_path, circuit(20, locked=False), outline=(0, 0, 50, 40))
    rec = F.stage_step(p, cons_of(fast={"smallest": True, "seconds": 1}))
    w, h = rec["smallest_mm"]
    assert 0 < w * h < 0.5 * 50 * 40 and "outline not changed" in rec["line"]
    assert RD.load(p)["bbox"] == (0, 0, 50, 40)


@needs_rust
def test_a_routed_board_is_left_alone(tmp_path):
    seg = '(segment (start 1 1) (end 5 1) (width 0.2) (layer "F.Cu") (net "A0"))\n'
    p = g.board(tmp_path, circuit(12) + seg, outline=(0, 0, 50, 40))
    assert F.stage_step(p, cons_of())["status"] == "not applicable"


@needs_rust
def test_place_runs_it_after_the_old_placer(tmp_path, capsys):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    c = tmp_path / "c.toml"
    c.write_text("[flow.fastplace]\nenable = true\nseconds = 1\nstarts = 4\nthreads = 4\n")
    out = str(tmp_path / "out.kicad_pcb")
    cli.main(["place", "--board", p, "--strategy", "routable", "--constraints", str(c), "--out", out])
    assert "fastplace: " in capsys.readouterr().out and os.path.exists(str(tmp_path / "out.fastplace.json"))
    assert not broken(RD.load(out), {})


@needs_rust
@needs_pcbnew
def test_flipped_parts_are_written_as_the_model_has_them(tmp_path):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    src = str(tmp_path / "even.kicad_pcb")
    shutil.copyfile(g.four_layers(p), src)
    B = RD.load(src)
    cons = cons_of(placement={"side": {"flip_cost": 0.0}})
    N, sols, _r = solved(B, cons, tmp_path, 1)
    mv = F.poses(B, sols[1]["at"])
    assert any(m[3] for m in mv.values())
    F.write(src, str(tmp_path / "out.kicad_pcb"), mv)
    W = RD.load(str(tmp_path / "out.kicad_pcb"))
    for r, q in N["parts"].items():
        w = W["parts"][r]
        assert w["side"] == q["side"], r
        assert all(abs(x["x"] - y["x"]) < 2e-3 and abs(x["y"] - y["y"]) < 2e-3 for x, y in zip(w["pads"], q["pads"])), r


@needs_rust
def test_the_result_does_not_crowd_the_cells_of_the_congestion_check(tmp_path):
    """The engine prices channels as the check counts them; with area smeared over the net boxes it packed tighter than the check allows."""
    from fluxplace import preroute as PR
    B = RD.load(g.board(tmp_path, circuit(), outline=(0, 0, 50, 40)))
    N, _s, _r = solved(B, cons_of(), tmp_path)
    assert not [x for x in PR.run(N, cons_of(), None)[0] if x["code"] == "CONGESTION"]


@needs_rust
@needs_pcbnew
def test_both_placements_are_judged_by_the_rules_of_the_source_project(tmp_path, monkeypatch):
    """`place --out` runs before the project file lies beside the output, and pcbnew saves a default one with a flipped part."""
    src = g.four_layers(g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40)))
    pro = str(tmp_path / "rules.kicad_pro")
    with open(pro, "w") as f:
        json.dump({"net_settings": {"classes": [{"name": "Default", "track_width": 0.21, "clearance": 0.17}]}}, f)
    out = str(tmp_path / "elsewhere.kicad_pcb")
    shutil.copyfile(src, out)
    seen, real = [], F.grade
    monkeypatch.setattr(F, "grade", lambda B, c, s=None, quick=False: seen.append((B["track"], B["clearance"])) or real(B, c, s, quick))
    rec = F.stage_step(out, cons_of(placement={"side": {"flip_cost": 0.0}}), project=pro)
    assert rec["status"] == "placed" and rec["flipped"] and set(seen) == {(0.21, 0.17)}


@needs_rust
def test_floorplan_runs_it_with_its_own_checks(tmp_path, monkeypatch, capsys):
    from test_floorplan import _fake_stage
    board, c, out = _fake_stage(monkeypatch, tmp_path, extra="[flow.fastplace]\nenable = true\nseconds = 1\nstarts = 2\nthreads = 2\n")
    given, real = {}, F.stage_step
    monkeypatch.setattr(F, "stage_step", lambda *a, **k: given.update(k) or real(*a, **k))
    cli.main(["floorplan", board, "--out", out, "--constraints", c, "--assume-defaults"])
    assert callable(given["check"]) and callable(given["refuse"]) and callable(given["fixed"])
    rec = json.load(open(out[:-len(".kicad_pcb")] + ".fastplace.json"))
    assert "fastplace: " in capsys.readouterr().out and rec["status"] in ("placed", "kept the old placement"), rec
    assert not F.worse(rec["after"], rec["before"])


@needs_rust
def test_a_separation_from_a_named_keepout_is_kept(tmp_path):
    from fluxplace import budget as BG
    B = RD.load(g.board(tmp_path, circuit(16, size=(40, 30), locked=False), outline=(0, 0, 40, 30)))
    cons = cons_of(separation=[{"name": "ant", "a": ["keepout:ant"], "b": ["U*"], "min_mm": 12.0, "hard": True}],
                   placement={"keepout": {"ant": {"rect": [0, 0, 6, 30], "layers": "all", "source": "test"}}})
    N, _s, _r = solved(B, cons, tmp_path)
    assert [r["verdict"] for r in BG.separation_rows(N, cons)] == ["ok"], BG.separation_rows(N, cons)
    assert "separation" in F.grade(B, cons)["rules"] and "separation" not in F.grade(N, cons)["rules"]


# ---------------------------------------------------------------- room a placement must leave for spokes and vias
AREA = ('(zone (net "GND") (net_name "GND") (layer "F.Cu") (connect_pads{} (clearance 0.2)) (min_thickness 0.2) '
        '(fill (thermal_gap {}) (thermal_bridge_width 0.3)) (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20))))\n')
ROOM = {"flow": {"fastplace": dict(FAST, seconds=1)}}


def grid(mid, **kw):
    """Nine small parts side by side and courtyard to courtyard; the one in the middle carries the nets `mid`."""
    return "".join(chip(f"C{i}{j}", 10 + 1.9 * i, 5 + 1.0 * j, *(mid if (i, j) == (1, 1) else (f"S{i}{j}", f"T{i}{j}")), **kw) for i in range(3) for j in range(3))


def without_needs(B, cons, tmp_path):
    """The engine's result when the room is not asked for: what the rule is for."""
    text, refs = F.export(B, cons)
    sols, _res = F.solve("".join(ln + "\n" for ln in text.splitlines() if not ln.startswith("NEED")), refs, F.config(cons), str(tmp_path))
    return F.moved_board(B, F.poses(B, sols[0]["at"]))


@needs_rust
def test_a_pad_in_a_copper_area_keeps_two_sides_free_for_its_spokes(tmp_path):
    """A pad joined to a copper area by spokes with pads of other nets on three sides gets one spoke, which KiCad reports as a starved
    thermal.  The sizes are the area's own; an area that joins its pads without spokes asks for nothing."""
    row = "".join(chip(f"C{k}", 10, 5 + k * 1.0, f"S{k}", "GND" if k == 2 else f"T{k}") for k in range(5))
    B = RD.load(g.board(tmp_path, AREA.format("", 0.3) + row, outline=(0, 0, 30, 20)))
    (nd,) = F.needs(B, ROOM)
    assert (nd["ref"], nd["pad"], nd["kind"], nd["need"], nd["layers"]) == ("C2", "2", "relief", 2, 1)
    assert len(nd["rects"]) == 3                                         # the fourth side is the part's own other pad: no placement changes it
    right = max(nd["rects"], key=lambda r: r[0])
    assert right[2] - right[0] == pytest.approx(0.3 + 0.2 + 0.2)         # the area's gap, its least width and its clearance
    wide = RD.load(g.board(tmp_path, AREA.format("", 0.5) + row, name="wide.kicad_pcb", outline=(0, 0, 30, 20)))
    assert max(r[2] - r[0] for r in F.needs(wide, ROOM)[0]["rects"]) == pytest.approx(0.5 + 0.2 + 0.2)
    solid = RD.load(g.board(tmp_path, AREA.format(" yes", 0.3) + row, name="solid.kicad_pcb", outline=(0, 0, 30, 20)))
    assert F.needs(solid, ROOM) == []
    name = F.ROOM["relief"]
    assert F.lacking(B, ROOM, [nd]) == {name: 1} and F.grade(B, ROOM, quick=True)["rules"] == {name: 1}
    N, sols, res = solved(B, ROOM, tmp_path)
    assert sols[0]["hard"] == 0 and res["drift"] < 1e-6
    assert F.grade(N, ROOM, quick=True)["rules"] == {} and not broken(N, ROOM)
    assert F.worse(F.grade(B, ROOM, quick=True), F.grade(N, ROOM, quick=True))        # a placement that takes the room away is refused


@needs_rust
def test_a_pad_whose_net_lies_on_another_layer_keeps_room_for_its_via(tmp_path):
    """A small pad of a supply that is laid as an area on another layer needs a via of the board's own size beside it."""
    cons = dict(ROOM, power={"VCC": {"pour": True}})
    body = grid(("X", "VCC")) + chip("C9", 25, 15, "VCC", "Y")
    B = RD.load(g.board(tmp_path, body, outline=(0, 0, 30, 20)))
    nd = F.needs(B, cons)
    assert [(n["ref"], n["pad"], n["kind"], n["need"], n["layers"]) for n in nd] == [("C11", "2", "via", 1, 3), ("C9", "1", "via", 1, 3)]
    side = nd[0]["rects"][0][2] - nd[0]["rects"][0][0]
    assert side == pytest.approx(0.45 + 2 * B["clearance"])              # the least via of the plan and the board's clearance
    pad = next(q for q in B["parts"]["C11"]["pads"] if q["num"] == "2")    # no via touches a pad, its own neither: the escape plan sets none there
    assert all(max(abs((r[0] + r[2]) / 2 - pad["x"]) - pad["ex"], abs((r[1] + r[3]) / 2 - pad["y"]) - pad["ey"]) >= side / 2 - 1e-9 for r in nd[0]["rects"])
    name = F.ROOM["via"]
    assert F.lacking(B, cons, nd) == {name: 1}
    N, sols, res = solved(B, cons, tmp_path)
    assert sols[0]["hard"] == 0 and res["drift"] < 1e-6 and F.lacking(N, cons, F.needs(N, cons)) == {} and not broken(N, cons)
    W = without_needs(B, cons, tmp_path)
    assert F.lacking(W, cons, F.needs(W, cons)) == {name: 1}
    # what parts that cannot move take from each other is counted by the judge but is nothing the search can be blamed for
    L = RD.load(g.board(tmp_path, grid(("X", "VCC"), locked=True) + chip("C9", 25, 15, "VCC", "Y"), name="locked.kicad_pcb", outline=(0, 0, 30, 20)))
    M, sols, _res = solved(L, cons, tmp_path)
    assert sols[0]["hard"] == 0 and F.lacking(M, cons, F.needs(M, cons)) == {name: 1}
    assert not F.worse(F.grade(M, cons, quick=True), F.grade(L, cons, quick=True))


@needs_rust
def test_a_net_tie_keeps_room_for_a_via_of_each_of_its_nets(tmp_path):
    """Both pads of a net tie get a via whose hole keeps the hole clearance to the bar between them."""
    body = grid(("GND", "AGND")).replace('(property "Reference" "C11"', '(net_tie_pad_groups "1, 2") (property "Reference" "C11"')
    B = RD.load(g.board(tmp_path, body + chip("C9", 25, 15, "GND", "AGND"), outline=(0, 0, 30, 20)))
    nd = [n for n in F.needs(B, ROOM) if n["kind"] == "tie"]
    assert [(n["ref"], n["pad"], n["need"], n["layers"]) for n in nd] == [("C11", "1", 1, 3), ("C11", "2", 1, 3)]
    keep = B["hole_clearance"] + 0.2 / 2                                 # the project's hole clearance and half its via drill
    bar = (11.9 - 0.75, 6.0 - 0.25, 11.9 + 0.75, 6.0 + 0.25)            # between the two pads, their copper included
    for n in nd:
        for r in n["rects"]:
            cx, cy = (r[0] + r[2]) / 2, (r[1] + r[3]) / 2
            assert not (bar[0] - keep < cx < bar[2] + keep and bar[1] - keep < cy < bar[3] + keep), r
    name = F.ROOM["tie"]
    assert F.lacking(B, ROOM, F.needs(B, ROOM)) == {name: 2}
    N, sols, _res = solved(B, ROOM, tmp_path)
    assert sols[0]["hard"] == 0 and F.lacking(N, ROOM, F.needs(N, ROOM)) == {} and not broken(N, ROOM)
    W = without_needs(B, ROOM, tmp_path)
    assert F.lacking(W, ROOM, F.needs(W, ROOM)) == {name: 2}


# ---------------------------------------------------------------- the width of a heavy supply between its source and its load
def big(ref, x, y, net):
    return g.fp(ref, x, y, [g.pad("1", 0, 0, net, 2, 2), g.pad("2", 0, 3, "GND", 2, 2)], locked=True, court=(-1.3, -1.3, 1.3, 4.3))


def corridor(locked=False):
    """A supply from J1 to U2 straight across the board, and seven small parts that stand in a column across its way: each joins a pin
    of U3 above to a pin of U4 below, so the wiring alone has no reason to move them."""
    body = big("J1", 5, 15, "VBUS") + big("U2", 35, 15, "VBUS")
    body += quad("U3", 20, 4, [f"A{k}" for k in range(7)] + [""], locked=True) + quad("U4", 20, 26, [f"B{k}" for k in range(7)] + [""], locked=True)
    return body + "".join(chip(f"R{k}", 20, 12 + k, f"A{k}", f"B{k}", locked=locked) for k in range(7))


SUPPLY = dict(ROOM, power={"VBUS": {"current_a": 6, "source": "J1", "pour": True}}, dcdrop=[{"net": "VBUS", "from": "J1", "to": "U2", "current_a": 6}])


@needs_rust
def test_parts_leave_the_way_of_a_heavy_supply(tmp_path):
    """The copper of a supply needs its width from the source to the load.  Parts that stand in it are moved out; the wiring cost alone
    leaves them there.  The width comes from the supply's declared current."""
    from fluxplace import power as PW
    B = RD.load(g.board(tmp_path, corridor(), outline=(0, 0, 40, 30)))
    (w,) = F.ways(B, SUPPLY)
    r = PW.rail(SUPPLY, "VBUS", layers=2)
    assert (w["a"], w["b"], w["pa"], w["pb"], w["la"] & w["lb"]) == ("J1", "U2", (5.0, 15.0), (35.0, 15.0), 1)
    assert w["width"] == pytest.approx(PW._ceil05(PW.ipc2221_width_mm(6, r["rise_c"], r["oz_outer"], False))) and w["width"] > 2
    ((_w, free),) = F.narrowed(B, SUPPLY)
    assert free < w["width"] and F.grade(B, SUPPLY, quick=True)["rules"][F.WAY] == 1
    for seed in range(1, 6):
        cons = dict(SUPPLY, flow={"fastplace": dict(FAST, seconds=1, seed=seed)})
        N, sols, res = solved(B, cons, tmp_path)
        assert sols[0]["hard"] == 0 and res["drift"] < 1e-6, seed
        assert F.narrowed(N, cons) == [] and F.WAY not in F.grade(N, cons, quick=True)["rules"] and not broken(N, cons), seed
    text, refs = F.export(B, SUPPLY)
    sols, _res = F.solve("".join(ln + "\n" for ln in text.splitlines() if not ln.startswith("WAY")), refs, F.config(SUPPLY), str(tmp_path))
    assert F.narrowed(F.moved_board(B, F.poses(B, sols[0]["at"])), SUPPLY)                 # without the rule they stay in the way
    assert F.worse(F.grade(B, SUPPLY, quick=True), F.grade(N, SUPPLY, quick=True))         # and a placement that narrows a supply is refused
    # parts that cannot move: counted by the judge, not held against the search
    L = RD.load(g.board(tmp_path, corridor(locked=True) + chip("R9", 30, 5, "X1", "X2"), name="locked.kicad_pcb", outline=(0, 0, 40, 30)))
    M, sols, _res = solved(L, SUPPLY, tmp_path)
    assert sols[0]["hard"] == 0 and len(F.narrowed(M, SUPPLY)) == 1
    assert not F.worse(F.grade(M, SUPPLY, quick=True), F.grade(L, SUPPLY, quick=True))


def test_the_ends_of_a_supply_come_from_what_is_declared(tmp_path, monkeypatch):
    """No current, no way: a load without a declared current is left out, not guessed.  The supply planner's list is used when it is there."""
    import types
    B = RD.load(g.board(tmp_path, corridor(), outline=(0, 0, 40, 30)))
    assert F.ways(B, dict(SUPPLY, dcdrop=[])) == [] and F.ways(B, dict(SUPPLY, power={"VBUS": {"source": "J1", "pour": True}})) == []
    seen = []
    stub = types.SimpleNamespace(terminals=lambda board, cons, layers=None: seen.append(board) or ["SRC VBUS J1", "LOAD VBUS U2 6.0000", "LOAD VBUS R0 ?"])
    monkeypatch.setitem(sys.modules, "fluxplace.supplyplan", stub)
    assert [(w["a"], w["b"], w["amps"]) for w in F.ways(B, dict(SUPPLY, dcdrop=[]))] == [("J1", "U2", 6.0)] and seen == [B["file"]]


def switch(ref, x, y, **kw):
    """A power switch: two heavy supplies leave on one edge with the small boost pin between them, an exposed pad lies under the body."""
    nets = ["VIN", "VIN", "BOOT", "SW", "SW", "GND", "EN", "FB", "PG", "GND"]
    pads = [g.pad(str(i + 1), -2.0 if i < 5 else 2.0, ((i if i < 5 else 9 - i) - 2) * 0.5, n, 0.8, 0.3) for i, n in enumerate(nets)]
    return g.fp(ref, x, y, pads + [g.pad("11", 0, 0, "GND", 2.4, 2.0)], court=(-2.7, -1.6, 2.7, 1.6), **kw)


def boost(side="B", **cap):
    """The switch between its source J1 and its load U5, and the boost capacitor straight behind the boost pin."""
    return big("J1", 5, 6, "VIN") + big("U5", 5, 14, "SW") + switch("U1", 20, 10, locked=True) + chip("C1", 18.5, 10.25, "BOOT", "SW", side=side, **cap)


HEAVY = dict(ROOM, power={"VIN": {"current_a": 9, "source": "J1", "pour": True}, "SW": {"current_a": 9, "source": "U1", "pour": True}},
             dcdrop=[{"net": "VIN", "from": "J1", "to": "U1", "current_a": 9}, {"net": "SW", "from": "U1", "to": "U5", "current_a": 9}])


@needs_rust
def test_a_small_net_on_both_faces_keeps_a_via_place_outside_the_heavy_supplies(tmp_path):
    """A pin between two heavy supplies, its capacitor behind it on the other face: every place for the one via the net needs lies in the
    width one of the supplies needs.  That is a fault of the placement, seen before any routing, and the capacitor is moved."""
    B = RD.load(g.board(tmp_path, boost(), outline=(0, 0, 30, 20)))
    assert sorted((w["net"], w["a"], w["b"]) for w in F.ways(B, HEAVY)) == [("SW", "U1", "U5"), ("VIN", "J1", "U1")]
    nd = F.needs(B, HEAVY)
    assert [(n["ref"], n["pad"], n["side"], n["group"], n["need"]) for n in nd if n["kind"] == "hop"] == [("C1", "1", 2, "BOOT", 1), ("U1", "3", 1, "BOOT", 1)]
    assert all(n["rects"] for n in nd if n["kind"] == "hop")             # the part's own copper leaves places: it is the supplies that take them
    name = F.ROOM["hop"]
    assert F.lacking(B, HEAVY, nd) == {name: 1} and F.grade(B, HEAVY, quick=True)["rules"][name] == 1
    assert F.lacking(B, dict(HEAVY, dcdrop=[]), F.needs(B, dict(HEAVY, dcdrop=[]))) == {}          # no declared current, no width, no fault
    for seed in range(1, 6):
        cons = dict(HEAVY, flow={"fastplace": dict(FAST, seconds=1, seed=seed)})
        N, sols, res = solved(B, cons, tmp_path)
        assert sols[0]["hard"] == 0 and res["drift"] < 1e-6, seed
        assert F.lacking(N, cons, F.needs(N, cons)) == {} and F.narrowed(N, cons) == [] and not broken(N, cons), seed
    W = without_needs(B, HEAVY, tmp_path)
    assert name in F.lacking(W, HEAVY, F.needs(W, HEAVY))                # without the record the capacitor stays where no via can stand
    assert F.worse(F.grade(B, HEAVY, quick=True), F.grade(N, HEAVY, quick=True))
    # a capacitor that cannot move: counted by the judge, not held against the search
    L = RD.load(g.board(tmp_path, boost(locked=True) + chip("R9", 25, 4, "EN", "PG"), name="locked.kicad_pcb", outline=(0, 0, 30, 20)))
    M, sols, _res = solved(L, HEAVY, tmp_path)
    assert sols[0]["hard"] == 0 and F.lacking(M, HEAVY, F.needs(M, HEAVY)) == {name: 1}
    assert not F.worse(F.grade(M, HEAVY, quick=True), F.grade(L, HEAVY, quick=True))


@needs_rust
def test_a_part_that_may_turn_over_is_asked_for_the_via_only_on_the_other_face(tmp_path):
    """On the face of its pin the capacitor needs no via: the judge asks for none.  The search knows the need for the case that it turns
    the part over, and whether it moves or turns it, the result has a place for every via it needs."""
    turn = dict(HEAVY, placement={"side": {"flip_cost": 0.0}})
    for side in "FB":
        B = RD.load(g.board(tmp_path, boost(side=side), name=side + ".kicad_pcb", outline=(0, 0, 30, 20)))
        hop = [n for n in F.needs(B, turn) if n["kind"] == "hop"]
        assert bool(hop) == (side == "B")                                 # what the judge counts: the faces as they are
        text, _refs = F.export(B, turn)
        groups = {ln.split()[5] for ln in text.splitlines() if ln.startswith("NEED")}
        assert groups == {"-1", "0"}                                     # what the search is told: the net's via, whichever face the part ends on
        assert {ln.split()[5] for ln in F.export(B, HEAVY)[0].splitlines() if ln.startswith("NEED")} == ({"-1", "0"} if side == "B" else {"-1"})
        for seed in (1, 2, 3):
            cons = dict(turn, flow={"fastplace": dict(FAST, seconds=1, seed=seed)})
            N, sols, res = solved(B, cons, tmp_path)
            assert sols[0]["hard"] == 0 and res["drift"] < 1e-6 and F.lacking(N, cons, F.needs(N, cons)) == {} and not broken(N, cons), (side, seed)


def in_rows(B):
    """Parts with a like part (face, courtyard as it stands, number of pads) on their centre line, at most three of their lengths away."""
    like = lambda p: (p["side"], round(20 * (p["court"][2] - p["court"][0])), round(20 * (p["court"][3] - p["court"][1])), len(p["pads"]))   # noqa: E731
    mid = lambda p: ((p["court"][0] + p["court"][2]) / 2, (p["court"][1] + p["court"][3]) / 2)                                               # noqa: E731
    n = 0
    for r, p in B["parts"].items():
        (x, y), w, h = mid(p), p["court"][2] - p["court"][0], p["court"][3] - p["court"][1]
        others = [mid(q) for o, q in B["parts"].items() if o != r and like(q) == like(p)]
        n += any((abs(v - y) < 0.03 and abs(u - x) <= 3 * w) or (abs(u - x) < 0.03 and abs(v - y) <= 3 * h) for u, v in others)
    return n


@needs_rust
def test_like_parts_go_into_rows_where_that_costs_nothing(tmp_path):
    """Neatness comes after every other rule.  The same search with and without it: no start breaks a rule more or is dearer by any
    amount, held parts stay, the capacitors stay at their pins, and more parts stand in a row of like parts."""
    B = RD.load(g.board(tmp_path, circuit(36), outline=(0, 0, 50, 40)))
    cons = cons_of(fast={"seconds": 1})
    text, refs = F.export(B, cons)
    assert F.tidy({}) == F.tidy({"tidy": True}) == 0 and F.tidy({"tidy": False}) == -1 and F.tidy({"tidy": 0.5}) == 0.5
    off = {s["start"]: s for s in F.solve(text, refs, dict(F.config(cons), tidy=False), str(tmp_path), tag="off")[0]}
    on = {s["start"]: s for s in F.solve(text, refs, F.config(cons), str(tmp_path), tag="on")[0]}
    assert sorted(on) == sorted(off) == [0, 1, 2, 3]
    for k, s in on.items():
        assert s["hard"] <= off[k]["hard"] + 1e-9 and s["cost"] <= off[k]["cost"] + 1e-6, k
        assert "U1" not in s["at"] and off[k]["neat"]["moved"] == 0, k
        N = F.moved_board(B, F.poses(B, s["at"]))
        assert in_rows(N) == s["neat"]["in_a_row"], k                    # the engine's figure, counted again on the board
        assert in_rows(F.moved_board(B, F.poses(B, off[k]["at"]))) == off[k]["neat"]["in_a_row"], k
        for c in range(1, 5):
            cap = N["parts"][f"C{c}"]["pads"][0]
            assert min(math.hypot(cap["x"] - q["x"], cap["y"] - q["y"]) for u in range(1, 5) for q in N["parts"][f"U{u}"]["pads"] if q["net"] == "VDD") < 3.0, (k, c)
    rows = lambda v: sum(s["neat"]["in_a_row"] for s in v.values())     # noqa: E731
    assert rows(on) >= rows(off) + 8, (rows(on), rows(off))            # without the rule: as many as chance leaves
    assert sum(s["neat"]["moved"] for s in on.values()) > 0
    assert "in a row of like parts" in F.neatness(on[0]["neat"]) and "none" in F.neatness(dict(on[0]["neat"], blocks=0))


SMALL = ("C", "RA", "RB", "RC", "RP")
MODEL = {"C": (-3.9, -1.2, 0), "RA": (-3.9, 0.2, 0), "RB": (3.9, 1.2, 0), "RC": (3.9, -0.2, 0), "RP": (1.0, -3.4, 90)}


def channels(n=4, seed=1, model=None):
    """One circuit `n` times: a chip with the same five small parts on the same pins, each time thrown round its chip in another order
    and with the chip at another turn, and a held connector.  `model`: the first circuit is held, its small parts at these offsets."""
    rng = random.Random(seed)
    pins = ["VDD", "GND"] + [f"IN{u}" for u in range(n)] + [f"X{u}" for u in range(n)]
    w, h = 36, max(1.5 * len(pins) + 3, 10 * -(-n // 2) + 2)
    body = g.fp("J1", 3.0, h / 2, [g.pad(str(i + 1), 0, (i - (len(pins) - 1) / 2) * 1.5, p, 1.6, 0.9) for i, p in enumerate(pins)],
                name="Conn", court=(-1.3, -0.75 * len(pins) - 0.1, 1.3, 0.75 * len(pins) + 0.1), locked=True)
    for u in range(n):
        x, y, held = 14 + 12 * (u % 2), 6 + 10 * (u // 2), model is not None and u == 0
        nets = {"C": ("VDD", "GND"), "RA": (f"IN{u}", f"I{u}"), "RB": (f"F{u}", f"O{u}"), "RC": (f"O{u}", f"X{u}"), "RP": (f"P{u}", "VDD")}
        body += quad(f"U{u}", x, y, ["VDD", "GND", f"I{u}", f"F{u}", f"O{u}", f"P{u}", "", ""], angle=0 if held else rng.choice([0, 90, 180, 270]), locked=held)
        seats = rng.sample([(-3.9, -1.5, 0), (-3.9, 1.5, 0), (3.9, -1.5, 0), (3.9, 1.5, 0), (0.0, -3.0, 0)], 5)
        for r, seat in zip(SMALL, seats):
            dx, dy, turn = model[r] if held else seat
            body += chip(f"{r}{u}", x + dx, y + dy, *nets[r], angle=turn, locked=held)
    return body, (0, 0, w, h)


def alike(B, n):
    """The circuits of `channels` that stand like another one: every pad as far from every other pad of its circuit, pad for pad."""
    def figure(u):
        pads = [q for r in ("U",) + SMALL for q in B["parts"][f"{r}{u}"]["pads"]]
        return [math.hypot(p["x"] - q["x"], p["y"] - q["y"]) for k, p in enumerate(pads) for q in pads[:k]]
    return [u for u in range(n) if any(t != u and max(abs(a - b) for a, b in zip(figure(u), figure(t))) < 0.02 for t in range(n))]


@needs_rust
def test_circuits_that_repeat_take_one_arrangement(tmp_path):
    """Four times the same circuit, each thrown down differently.  Without the rule no two end alike.  With it they are searched as one
    arrangement and that result is taken where it breaks no rule and is within the allowance; with none (the default) no start is dearer
    than without the rule.  A circuit that is held is the model: the others take its arrangement and it stays."""
    power = {"VDD": {"pour": True, "max_current_ma": 500}}
    body, outline = channels(4)
    B = RD.load(g.board(tmp_path, body, outline=outline))
    cons = cons_of(fast={"seconds": 1}, power=power)
    text, refs = F.export(B, cons)
    run = lambda tag, **kw: {s["start"]: s for s in F.solve(text, refs, dict(F.config(cons), **kw), str(tmp_path), tag=tag)[0]}    # noqa: E731
    off, free, wide = run("off", tidy=False), run("free"), run("wide", tidy=5.0)
    done = 0
    for k, s in off.items():
        assert s["neat"]["blocks"] == 4 and s["neat"]["alike"] == 0 and alike(F.moved_board(B, F.poses(B, s["at"])), 4) == [], k
        assert free[k]["hard"] <= s["hard"] + 1e-9 and free[k]["cost"] <= s["cost"] + 1e-6, k     # nothing given: never dearer
        N = F.moved_board(B, F.poses(B, wide[k]["at"]))
        assert alike(N, 4) == ([0, 1, 2, 3] if wide[k]["neat"]["alike"] == 4 else []), k          # the engine's figure, measured again
        if wide[k]["neat"]["alike"] == 4:
            done += 1
            assert wide[k]["hard"] <= s["hard"] + 1e-9 and "J1" not in wide[k]["at"], k
            for u in range(4):                                           # every capacitor at the supply pin of its own chip
                cap, pin = N["parts"][f"C{u}"]["pads"][0], N["parts"][f"U{u}"]["pads"][0]
                assert cap["net"] == pin["net"] == "VDD" and math.hypot(cap["x"] - pin["x"], cap["y"] - pin["y"]) < 3.0, (k, u)
    assert done >= 2, done
    again = {s["start"]: s for s in F.solve(text, refs, dict(F.config(cons), tidy=5.0, threads=1), str(tmp_path), tag="again")[0]}
    assert all(again[k]["at"] == wide[k]["at"] and again[k]["cost"] == wide[k]["cost"] for k in wide)   # the same board from the same seed
    body, outline = channels(4, model=MODEL)
    H = RD.load(g.board(tmp_path, body, name="held.kicad_pcb", outline=outline))
    text, refs = F.export(H, cons)
    held = [s for s in F.solve(text, refs, dict(F.config(cons), tidy=5.0), str(tmp_path), tag="held")[0] if s["neat"]["alike"] == 4]
    assert held
    for s in held:
        assert s["hard"] < 1e-6 and not ({"U0"} | {r + "0" for r in SMALL}) & set(s["at"])
        assert alike(F.moved_board(H, F.poses(H, s["at"])), 4) == [0, 1, 2, 3]
