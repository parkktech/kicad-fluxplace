"""The `pocket-pack` repair (pocketpack.py, placegaps): a support part whose pocket is full of small parts with limits of their own is seated by an
exact joint search; when no packing exists one large movable neighbour is moved a little. Synthetic boards, no router."""
import copy
import os
import random
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "fixtures"))
import pcbgen as g  # noqa: E402
import powerboard as PW  # noqa: E402
from fluxplace import clusters as CL, flip as FL, geom as GM, intent as IT, legality as LGL, placegaps as PG, placetour as PT  # noqa: E402
from fluxplace import pocketpack as PP, routediag as RD  # noqa: E402
from test_flip import KICAD_HEAD  # noqa: E402

PINS = ["VCC", "VDD", "AVDD", "OUT", "EN", "GND"]
RAILS = {"C1": "VCC", "C2": "VDD", "C3": "AVDD"}


def wall(ref, x0, y0, x1, y1, locked=True):
    """A large part whose courtyard is the given rectangle, its two pads one above the other in the middle of it."""
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return g.fp(ref, cx, cy, [g.pad("1", 0, -1, f"{ref}_A", 1, 1), g.pad("2", 0, 1, f"{ref}_B", 1, 1)], court=(x0 - cx, y0 - cy, x1 - cx, y1 - cy), locked=locked)


def pocket_board(tmp_path, floor=31.5, coil_locked=True, boxed=None, extra="", name="b.kicad_pcb"):
    """Left of U1 a pocket 2.35 mm wide from y = 28.5 down to `floor`: a held part left and above, the coil L1 below it. Three capacitors
    (2 x 1 mm, 3 mm to their own pin) belong into it; two stand there so that the third has no seat, C3 is far away."""
    b = g.ic("U1", 30, 30, PINS, pitch=1.0)
    b += PW.cap("C1", 26, 29.0 if floor < 31 else 29.25, "GND", "VCC", "100nF")
    b += PW.cap("C2", 26, floor - 0.75 if floor > 31 else floor - 0.5, "GND", "VDD", "100nF") + PW.cap("C3", 60, 50, "AVDD", "GND", "100nF")
    b += wall("L8", 12, 16, 25, 45) + wall("L9", 25, 16, 36, 28.5)
    b += wall("L1", 25.05, floor, 27.3, 40, coil_locked) + wall("L5", 27.35, 31.45, 36, 40)
    if boxed is not None:                                         # L1 has `boxed` mm of room below it
        b += wall("L6", 25, 40 + boxed, 36, 50)
    path = g.board(tmp_path, b + extra, name=name, outline=(0, 0, 80, 60))
    assert LGL.issue_set(RD.load(path), {}) == set()
    return path


def ctx_of(board, cons=None, B=None):
    return PG.Ctx(stage="floorplan", board=board, cons=cons or {}, spec={}, ds_dir=None, B=B or RD.load(board), rows=[])


def applied(B, moves, flips=()):
    B2 = copy.deepcopy(B)
    for r in flips:
        GM.flip(B2["parts"][r])
    for r, (x, y, a) in moves.items():
        GM.place(B2["parts"][r], x, y, a)
    return B2


class ModelEval(PG.Evaluator):
    KINDS = ["support-far", "row-other"]

    def __init__(self, board, cons=None):
        self.path, self.cons, self.B = board, cons or {}, RD.load(board)

    def _gaps(self, B):
        return PG.detect(ctx_of(self.path, self.cons, B), self.KINDS)["gaps"]

    def detect(self, kinds):
        return self._gaps(self.B)

    def state(self):
        return {"illegal": 0}

    def board(self):
        return self.B

    def trial(self, cand):
        B2 = applied(self.B, cand["moves"], cand.get("flips", ()))
        return {"gaps": self._gaps(B2), "state": {"illegal": 0}, "refusal": None, "B": B2}

    def commit(self, tr):
        self.B = tr["B"]


def run(board, cons=None, rungs=None, monkeypatch=None):
    if rungs is not None:
        monkeypatch.setitem(PG.DISPATCH, "support-far", rungs)
    c, ev = ctx_of(board, cons), ModelEval(board, cons)
    return c, ev, PG.close(c, ModelEval.KINDS, ev)


def solve(board, cons=None, ref="C3", **kw):
    B, cons = RD.load(board), cons or {}
    mov = PT._movable(B, cons, PT.params(cons))
    return B, PP.solve(B, cons, CL.build(B, cons, {})[0], ref, mov, **kw)


def proven(B0, cons, B1):
    """No new legality issue and no support beyond its limit."""
    assert LGL.issue_set(B1, cons) <= (LGL.issue_set(B0, cons) if B0 else set())
    assert CL.far_parts(CL.build(B1, cons, {})[0]) == []


# ---------------------------------------------------------------- joint packing
def test_a_full_pocket_is_packed_again_as_a_whole(tmp_path, monkeypatch):
    """Two capacitors stand so that the third has no seat; each keeps its limit, so no single move helps. Together they fit."""
    board = pocket_board(tmp_path)
    B0 = RD.load(board)
    assert [s["ref"] for _ic, s in CL.far_parts(CL.build(B0, {}, {})[0])] == ["C3"]
    old = [r for r in PG.DISPATCH["support-far"] if r != "pocket-pack"]
    assert old and run(board, rungs=old, monkeypatch=monkeypatch)[2]["accepted"] == []            # the steps before it have no answer
    _c, ev, res = run(board, rungs=old + ["pocket-pack"], monkeypatch=monkeypatch)
    assert [a["rung"] for a in res["accepted"]] == ["pocket-pack"] and res["gaps_out"] == []
    assert set(res["accepted"][0]["refs"]) == {"C1", "C2", "C3"}
    proven(B0, {}, ev.B)


def test_the_large_neighbour_moves_by_the_smallest_step_that_frees_the_pocket(tmp_path):
    B, r = solve(pocket_board(tmp_path, floor=30.75, coil_locked=False))
    assert r["status"] == "fits" and r["shifted"] == ("L1", 0.0, 1.0)                               # 0.5 mm is not enough, 1 mm is
    assert set(r["moves"]) <= {"L1", "C1", "C2", "C3"}
    proven(B, {}, applied(B, r["moves"]))


def test_a_shift_and_a_new_packing_together_close_the_gap(tmp_path, monkeypatch):
    """The neighbour has room for 0.6 mm only: too little for the third part alone, enough when the other two close up as well."""
    board = pocket_board(tmp_path, floor=31.0, coil_locked=False, boxed=0.6)
    B0, old = RD.load(board), [r for r in PG.DISPATCH["support-far"] if r != "pocket-pack"]
    assert run(board, rungs=old, monkeypatch=monkeypatch)[2]["accepted"] == []
    c, ev, res = run(board, rungs=old + ["pocket-pack"], monkeypatch=monkeypatch)
    assert [a["rung"] for a in res["accepted"]] == ["pocket-pack"] and res["gaps_out"] == [] and not c.get("row_reports")
    assert ev.B["parts"]["L1"]["pos"][1] - B0["parts"]["L1"]["pos"][1] == pytest.approx(0.5)
    proven(B0, {}, ev.B)


def test_a_pocket_without_any_packing_is_named_with_its_parts_and_the_part_tried(tmp_path):
    board = pocket_board(tmp_path, floor=30.75, coil_locked=False, boxed=0.1)
    c, ev, res = run(board)
    assert res["accepted"] == [] and [x["id"] for x in res["gaps_out"]] == ["support-far:C3"]
    why = next(x["why"] for x in res["refused"] if x["rung"] == "pocket-pack")
    assert "no packing exists on this grid" in why and "stopped" not in why
    assert "C1" in why and "C2" in why and "moving L1" in why
    assert c["row_reports"]["support-far:C3"] == {"name": "C3", "why": why}


def test_a_locked_neighbour_is_never_moved(tmp_path):
    board = pocket_board(tmp_path, floor=30.75, coil_locked=True)
    _B, r = solve(board)
    assert r["status"] == "none" and r["moves"] == {} and r["tried"] == []
    assert "no large part beside it may move" in r["why"] and "L1" in r["why"] and "held" in r["why"]
    board = pocket_board(tmp_path, floor=30.75, coil_locked=False, name="c.kicad_pcb")            # held by the constraints: the same
    assert solve(board, {"placement": {"fixed": ["L1"]}})[1]["status"] == "none"
    assert solve(board, {"lock": {"at": {"L1": [30.0, 35.0]}}})[1]["status"] == "none"


def test_a_locked_small_part_in_the_pocket_stays(tmp_path):
    board = pocket_board(tmp_path)
    cons = {"placement": {"fixed": ["C2"]}}
    _B, r = solve(board, cons)
    assert r["status"] == "none" and "C2" not in r["group"] and "C2" in r["why"]


@pytest.mark.parametrize("floor", [31.5, 30.75])
def test_the_same_board_gives_the_same_result(tmp_path, floor):
    board = pocket_board(tmp_path, floor=floor, coil_locked=False)
    a, b = solve(board)[1], solve(board)[1]
    assert a["status"] == "fits" and a == b


def test_a_time_stop_is_not_called_a_proof(tmp_path):
    board, t = pocket_board(tmp_path, floor=30.75, coil_locked=False), [0.0]

    def clock():
        t[0] += 0.01
        return t[0]
    _B, r = solve(board, clock=clock, seconds=0.5)
    assert r["status"] == "time" and r["moves"] == {}
    assert "stopped by time" in r["why"] and "no packing exists" not in r["why"]
    _B, r = solve(board, max_nodes=1)
    assert r["status"] == "steps" and "no packing exists" not in r["why"]


# ---------------------------------------------------------------- the limits the search keeps
def test_a_hard_near_rule_is_repaired_and_kept_like_a_support_limit(tmp_path):
    """C3 is placed by a hard [[intent.near]] rule: its miss is a row of its own, and the same repair closes it."""
    cons = {"intent": {"near": [{"name": "n1", "refs": ["C3"], "to": "U1", "max_mm": 2.5, "hard": True}]}}
    board = pocket_board(tmp_path)
    _c, ev, res = run(board, cons)
    assert res["gaps_in"][0]["kind"] == "row-other" and [a["rung"] for a in res["accepted"]] == ["pocket-pack"]
    assert all(r["met"] for r in IT.check(ev.B, cons, {}, only_kinds={"near"}))
    assert LGL.issue_set(ev.B, cons) == set()


def test_a_least_distance_between_two_parts_of_the_group_is_kept(tmp_path):
    board = pocket_board(tmp_path)
    cons = {"intent": {"away": [{"name": "a1", "a": ["C1"], "b": ["C3"], "min_mm": 0.8, "hard": True}]}}
    B, r = solve(board, cons)
    assert r["status"] == "fits"
    B1 = applied(B, r["moves"])
    assert GM.rect_gap(B1["parts"]["C1"]["court"], B1["parts"]["C3"]["court"]) >= 0.8 - 1e-6
    cons["intent"]["away"][0]["min_mm"] = 6.0
    assert solve(board, cons)[1]["status"] == "none"


def test_a_packing_the_caller_refuses_is_reported_with_its_reason(tmp_path):
    _B, r = solve(pocket_board(tmp_path), accept=lambda moves, flips: "row x would miss its limit")
    assert r["status"] == "refused" and r["moves"] == {} and "row x would miss its limit" in r["why"] and "no packing exists" not in r["why"]


# ---------------------------------------------------------------- both sides
def test_the_other_side_is_used_only_where_the_board_allows_it(tmp_path):
    board = pocket_board(tmp_path, floor=30.75)
    assert solve(board)[1]["status"] == "none"
    B, r = solve(board, back=lambda ref: ref != "C1")
    assert r["status"] == "fits" and r["flips"] and "C1" not in r["flips"]
    B1 = applied(B, r["moves"], r["flips"])
    assert all(B1["parts"][x]["side"] == "B.Cu" for x in r["flips"])
    proven(B, {}, B1)


@pytest.mark.skipif(not FL.available(), reason="needs pcbnew")
def test_a_part_that_changes_sides_is_written_as_the_search_placed_it(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "HEAD", KICAD_HEAD)                    # a layer table pcbnew loads
    cons = {"placement": {"sides": "both", "heights": {"C1": 1.0, "C2": 1.0, "C3": 1.0}}}
    board = pocket_board(tmp_path, floor=30.75)
    c = PG.Ctx(stage="floorplan", board=board, cons=cons, spec={}, ds_dir=None, rows=[])
    ev = PG.FileEval(c, board, board, str(tmp_path / "work"))
    gp = next(x for x in ev.detect(["support-far"]) if x["kind"] == "support-far")
    cand = PG.RUNGS["pocket-pack"](gp, c)[0]
    assert cand["flips"]
    B0, p = RD.load(board), ev.trial(cand)
    assert not str(p["refusal"]).startswith("legal"), p["refusal"]
    B1, want = RD.load(p["board"]), applied(B0, cand["moves"], cand["flips"])
    for r in cand["moves"]:
        assert B1["parts"][r]["side"] == want["parts"][r]["side"]
        for q, w in zip(sorted(B1["parts"][r]["pads"], key=lambda q: q["num"]), sorted(want["parts"][r]["pads"], key=lambda q: q["num"])):
            assert (q["x"], q["y"], q["layers"]) == (pytest.approx(w["x"], abs=0.005), pytest.approx(w["y"], abs=0.005), w["layers"])


# ---------------------------------------------------------------- the search itself
class _Fake:
    def __init__(self, n, cost):
        self.ref, self.cost = "", np.array(cost, dtype=float)
        self.n = n

    def __len__(self):
        return self.n

    def cut(self, keep):
        new = copy.copy(self)
        new.keep = keep
        return new


def test_the_search_agrees_with_trying_everything(monkeypatch):
    """Random yes/no tables of four parts: a packing is found exactly when one exists."""
    import itertools
    rnd, seen = random.Random(5), set()
    for _ in range(150):
        ns = [rnd.randint(1, 11) for _ in range(4)]
        T = {(i, j): np.array([[rnd.random() < 0.42 for _ in range(ns[j])] for _ in range(ns[i])]) for i in range(4) for j in range(i + 1, 4)}
        S = [_Fake(n, [rnd.random() for _ in range(n)]) for n in ns]
        for i, s in enumerate(S):
            s.ref = i
        monkeypatch.setattr(PP, "_fits", lambda B, a, b, *k: T[a.ref, b.ref][a.keep])
        good = lambda c: all(T[i, j][c[i], c[j]] for i, j in T)
        any_ = any(good(c) for c in itertools.product(*map(range, ns)))
        got = PP.search(S, *PP.table(None, S, None, None, None))
        assert (got is not None) == any_ and (got is None or good(got))
        seen.add(any_)
    assert seen == {True, False}


def test_a_part_without_a_seat_in_a_small_group_is_still_searched_with_the_whole_one(tmp_path, monkeypatch):
    """C1 stands upright in the middle, so neither C2 (which overlaps it) nor C3 has a seat; the search of C3 and C2 alone must not write C2 off."""
    B = RD.load(pocket_board(tmp_path))
    GM.place(B["parts"]["C1"], 26.15, 30.0, 90.0)
    monkeypatch.setattr(PP, "GROUPS", (1, 2, 3))
    r = PP.solve(B, {}, CL.build(B, {}, {})[0], "C3", ["C1", "C2", "C3"])
    assert r["status"] == "fits" and r["group"] == ["C1", "C2", "C3"]
    proven(None, {}, applied(B, r["moves"]))
