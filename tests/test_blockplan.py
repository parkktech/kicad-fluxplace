"""blockplan.py: block-first placement: legal, deterministic, blocks together, fewer crossings than the plain constructive pass."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "fixtures"))
import planboards as PB  # noqa: E402

from fluxplace import blockplan as BP, floorplan2 as FP, modules as MD, routediag as RD  # noqa: E402


def _board(tmp):
    """two connectors, eight ICs in two interleaved circuits of four: A hangs on J1, B on J2."""
    body = PB.fp("J1", 5, 40, [PB.pad(str(i + 1), 0, i * 2.0, f"A{i}", 1.2, 1.2) for i in range(6)])
    body += PB.fp("J2", 95, 40, [PB.pad(str(i + 1), 0, i * 2.0, f"B{i}", 1.2, 1.2) for i in range(6)])
    for k in range(8):
        net = "AB"[k % 2]
        nets = [f"{net}{(i + k) % 6}" for i in range(6)]
        body += PB.fp(f"U{k + 1}", 90 - 10 * k if net == "A" else 10 + 10 * k, 20 + 12 * (k % 4),
                      [PB.pad(str(i + 1), 0, i * 1.0, n, 0.6, 0.6) for i, n in enumerate(nets)], court=(-1.5, -1.5, 1.5, 6.0))
    return PB.write(tmp, body)


def _plan(tmp, blocks):
    cons = {"placement": {"fixed": ["J1", "J2"], "use_blocks": blocks},
            "blocks": {"a": ["U1", "U3", "U5", "U7"], "b": ["U2", "U4", "U6", "U8"]}}
    B = RD.load(_board(tmp))
    P = FP.Plan(B, cons, None, MD.build(B, cons, None, arrange=False))
    P.set_claims({})
    P.freeze_baseline()
    return P


def test_block_first_is_legal_holds_fixed_parts_and_is_deterministic(tmp_path):
    res = []
    for _ in range(2):
        P = _plan(tmp_path, True)
        assert FP._construct(P, seed=1, log=lambda t: None) == []
        assert not any(P.L.issues().values())
        assert tuple(P.B["parts"]["J1"]["pos"]) == (5.0, 40.0)
        res.append(FP.all_moves(P))
    assert res[0] == res[1]


def test_block_first_beats_the_plain_pass_and_separates_the_circuits(tmp_path):
    a, b = _plan(tmp_path, False), _plan(tmp_path, True)
    FP.construct(a, seed=1, log=lambda t: None)
    FP._construct(b, seed=1, log=lambda t: None)
    ca, cb = a.cost_parts(), b.cost_parts()
    assert b.total(dict(cb, block=0.0)) <= a.total(dict(ca, block=0.0)) + 1e-6
    x = {n: b.X[b.blk[n]].mean() for n in ("a", "b")}
    assert x["a"] < x["b"]                                         # each circuit on its own connector's side


def test_parallel_starts_leave_the_model_and_the_plan_in_step(tmp_path):
    P = _plan(tmp_path, True)
    assert FP.construct(P, seed=1, log=lambda t: None) == []
    assert not any(P.L.issues().values())
    for i, m in enumerate(P.mods):
        if not P.fixed[i]:
            x, y, _ = P.B["parts"][m["anchor"]]["pos"][0], P.B["parts"][m["anchor"]]["pos"][1], 0
            assert abs(x - P.X[i]) < 1e-6 and abs(y - P.Y[i]) < 1e-6


def test_targets_do_not_change_the_plan(tmp_path):
    P = _plan(tmp_path, True)
    before = (P.X.copy(), P.Y.copy(), P.T.copy())
    BP.targets(P, seed=3, sweeps=3, log=lambda t: None)
    assert (P.X == before[0]).all() and (P.Y == before[1]).all() and (P.T == before[2]).all()


def test_lane_margin_uses_the_room_there_is():
    assert BP.lane([(0, 0, 2, 2)] * 10, 1000.0) == BP.LANE_MAX     # an empty board: the cap
    assert BP.lane([(0, 0, 2, 2)] * 10, 41.0) == 0.0               # a full one: nothing to give
    assert 0.0 < BP.lane([(0, 0, 2, 2)] * 10, 70.0) < BP.LANE_MAX


def test_tidy_puts_a_row_in_line_and_stays_legal(tmp_path):
    body = PB.fp("J1", 5, 40, [PB.pad("1", 0, 0, "A0", 1.2, 1.2)])
    for k, (x, y) in enumerate(((30, 30.0), (34, 30.6), (38, 29.5), (42, 30.9))):
        body += PB.fp(f"U{k + 1}", x, y, [PB.pad(str(i + 1), 0, i * 1.0 - 1.0, f"A{k + i}", 0.6, 0.6) for i in range(3)], court=(-1.2, -2, 1.2, 2))
    cons = {"placement": {"fixed": ["J1"], "use_blocks": True}, "blocks": {"a": ["U1", "U2", "U3", "U4"]}}
    B = RD.load(PB.write(tmp_path, body))
    P = FP.Plan(B, cons, None, MD.build(B, cons, None, arrange=False))
    P.set_claims({})
    P.freeze_baseline()
    assert BP.tidy(P, log=lambda t: None) >= 2
    assert len({round(B["parts"][f"U{k}"]["pos"][1], 3) for k in range(1, 5)}) <= 2
    assert not any(P.L.issues().values())


def test_local_crossing_count_changes_as_the_full_count_does(tmp_path):
    P = _plan(tmp_path, True)
    i = P.idx["U4"]
    nets = sorted(set(P.pn[P.pm == i]))
    full, part = P.crossings(), P.crossings(nets)
    for x, y, th in ((20.0, 60.0, 90), (70.0, 15.0, 180), (50.0, 50.0, 0)):
        P.X[i], P.Y[i], P.T[i] = x, y, th
        assert P.crossings() - full == P.crossings(nets) - part


def test_the_source_start_is_skipped_once_block_first_passed(monkeypatch):
    from types import SimpleNamespace as NS
    ran = []

    def one(board, cons, spec, grow, args, text_in, workdir, tag, start, log=None):
        ran.append(start)
        return ({"annealed": {"cross": 1, "wl": 1.0}, "escaped": 1, "required": 1, "blocked": [], "ok": start in ok}, NS(total=lambda a: 0.0), None)
    monkeypatch.setattr(FP, "_one", one)
    monkeypatch.setattr(FP, "passes", lambda r: r["ok"])
    monkeypatch.setattr("fluxplace.placeselect.choose", lambda cands, *a: cands[0])
    monkeypatch.setattr(FP, "lane_pass", lambda win, *a: win)
    cons = {"placement": {"use_blocks": True}}
    for ok, want in (({"construct"}, ["construct"]), ((), ["construct", "source"])):
        ran.clear()
        FP.floorplan_once(None, cons, None, None, NS(start="both"), None, None, "t", log=lambda t: None)
        assert ran == want


def test_refine_seats_a_module_without_a_pose_and_never_ends_worse(tmp_path):
    P = _plan(tmp_path, True)
    FP._construct(P, 1, lambda t: None)
    i = next(k for k in range(P.n) if not P.fixed[k])
    c0 = P.total(P.cost_parts())
    P.unplace(i)
    conn = __import__("numpy").zeros((P.n, P.n))
    BP.refine(P, lambda order, aim, seated: FP._construct_pass(P, order, conn, 0.5, aim, seated), rounds=20, log=lambda t: None)
    assert not any(P.unplaced(k) for k in range(P.n))
    assert P.total(P.cost_parts()) < c0 + BP.NOSEAT / 2


def test_a_support_part_is_pulled_to_the_pin_it_serves(tmp_path):
    body = PB.column_ic("U1", 40, 40, ["VX"] + [f"S{i}" for i in range(7)])
    body += PB.fp("C1", 80, 70, [PB.pad("1", -0.5, 0, "VX", 0.5, 0.5), PB.pad("2", 0.5, 0, "GND", 0.5, 0.5)])
    cons = {"placement": {"use_blocks": True}, "blocks": {"a": ["U1", "C1"]}, "power": {"VX": {"support": {"C1": "U1.1"}}}}
    pads, info = FP.support_links(RD.load(PB.write(tmp_path, body)), cons, None)
    (a, b), = pads.values()
    assert (a["ref"], b["ref"], b["num"]) == ("C1", "U1", "1")
    assert info["support/C1"]["budget"] > 0


def _pair_chain(tmp, turned=False, blocker=False):
    """a fixed PHY, an array in the middle, fixed magnetics; three pairs run through. `turned`: the array stands upside down.
    `blocker`: a resistor of the array's block stands on the first lane."""
    side = lambda s, x, flip=False: [PB.pad(str(i + 1 + (6 if s == "B" else 0)), x, (5 - i if flip else i) * 0.8 - 2.0, f"{s}{i // 2}_{'PN'[i % 2]}", 0.4, 0.4) for i in range(6)]
    body = PB.fp("U1", 10, 40, side("A", 2.0), court=(-3, -4, 3, 4))
    mid = side("A", 1.5 if turned else -1.5, turned) + side("B", -1.5 if turned else 1.5, turned)
    body += PB.fp("U2", 30, 40, mid, court=(-2.5, -4, 2.5, 4))
    body += PB.fp("T1", 50, 40, side("B", -2.0), court=(-3, -4, 3, 4))
    if blocker:
        body += PB.fp("R1", 20, 38.4, [PB.pad("1", -0.5, 0, "X0", 0.5, 0.5), PB.pad("2", 0.5, 0, "X1", 0.5, 0.5)])
        body += PB.fp("R2", 70, 70, [PB.pad("1", -0.5, 0, "X0", 0.5, 0.5), PB.pad("2", 0.5, 0, "X1", 0.5, 0.5)])
    cons = {"placement": {"fixed": ["U1", "T1"], "use_blocks": True}, "blocks": {"eth": ["U1", "U2", "T1"]},
            "pairs": {"A": {"impedance_diff": 100}, "B": {"impedance_diff": 100}}}
    B = RD.load(PB.write(tmp, body))
    P = FP.Plan(B, cons, None, MD.build(B, cons, None, arrange=False))
    P.set_claims({})
    P.freeze_baseline()
    return P


def test_a_twisted_pair_costs_more_than_its_crossing_and_the_placer_turns_the_part_back(tmp_path):
    straight, turned = _pair_chain(tmp_path), _pair_chain(tmp_path, turned=True)
    assert straight.twists() == 0 and turned.twists() > 0
    assert FP.Plan.total(turned.cost_parts()) > FP.Plan.total(straight.cost_parts()) + FP.TWIST_COST
    for seed in range(1, 6):
        P = _pair_chain(tmp_path, turned=True)
        assert FP._construct(P, seed, lambda t: None) == []
        assert P.twists() == 0, seed


def test_a_part_on_the_straight_lane_of_a_short_pair_costs_until_it_steps_off(tmp_path):
    P = _pair_chain(tmp_path, blocker=True)
    i = P.idx[P.of["R1"]]
    assert P.pairway() > 0.5
    P.Y[i] -= 12.0
    assert P.pairway() == 0.0


def test_the_number_of_starts_does_not_follow_the_machine(tmp_path, monkeypatch):
    out = []
    monkeypatch.setattr(FP, "BLOCK_STARTS", 5)
    for cores in (2, 16):
        monkeypatch.setattr(FP.os, "cpu_count", lambda c=cores: c)
        P = _plan(tmp_path, True)
        said = []
        FP.construct(P, log=said.append)
        assert "of 5 kept" in said[-1]
        out.append(FP.all_moves(P))
    assert out[0] == out[1]


def test_a_lost_start_does_not_hold_the_others(tmp_path, monkeypatch):
    real = FP._construct
    monkeypatch.setattr(FP, "BLOCK_STARTS", 3)
    monkeypatch.setattr(FP, "_construct", lambda P, s=1, log=print, step=1.0: FP.os._exit(9) if s == 2 else real(P, s, log, step))
    said = []
    assert FP.construct(_plan(tmp_path, True), log=said.append) == [] and "of 2 kept" in said[-1]


def test_a_step_after_the_search_may_not_twist_a_pair_or_raise_the_cost(monkeypatch):
    base = {"wl": 100.0, "over": 0.0, "cross": 5, "compact": 0.0, "twist": 0, "pairway": 0.0}
    boards = {"a": base, "shorter": dict(base, wl=80.0), "twisted": dict(base, wl=10.0, twist=1), "crossed": dict(base, wl=95.0, cross=8)}
    monkeypatch.setattr(FP, "measured", lambda p, c, s: boards[p])
    assert FP.undone("a", "shorter", {}, None) == ""
    assert "twists 0 -> 1" in FP.undone("a", "twisted", {}, None)
    assert "cost" in FP.undone("a", "crossed", {}, None)
