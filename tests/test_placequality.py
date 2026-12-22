"""corridor.py, repeats.py, lanes.py, placeselect.py, flow start: the placer's search terms and passes on synthetic boards."""
import random
from types import SimpleNamespace as NS

import benchboards as BB
import numpy as np
import planboards as g
import pytest

from fluxplace import constraints as C, floorplan2 as F, lanes as LN, modules as MD, netclass as NC, placeselect as PS, preroute as PR, ratsnest as RN, repeats as RP, routediag as RD


def two(ref, x, y, a, b, ang=0.0):
    return g.fp(ref, x, y, [g.pad("1", -.8, 0, a, .8, .8), g.pad("2", .8, 0, b, .8, .8)], ang, court=(-1.4, -.7, 1.4, .7))


def bar(ref, x, nets, pitch=3.0, y0=40.0):
    n = len(nets)
    return g.fp(ref, x, y0, [g.pad(str(i + 1), 0, (i - (n - 1) / 2) * pitch, v, 1, 1) for i, v in enumerate(nets)], court=(-1, -n * pitch / 2, 1, n * pitch / 2))


def plan(path, cons=None, release=False):
    B, cons = RD.load(path), cons or {}
    M = MD.build(B, cons, None, arrange=False)
    if release:
        M = LN.release(M, B, LN.in_line(B, M, NC.classify(B, cons), MD.fixed_set(B, cons)))
    P = F.Plan(B, cons, None, M, log=lambda *a, **k: None)
    P.freeze_baseline()
    return P


@pytest.fixture(scope="module")
def boards(tmp_path_factory):
    d = tmp_path_factory.mktemp("bb")
    return {k: BB.write(d, k, 1) for k in BB.KINDS}


def test_the_placer_counts_the_crossings_the_gate_counts(boards):
    for k, (b, c) in boards.items():
        cons = C.load(c)
        P = plan(b, cons)
        rails = [n for n in P.rats_names if P.cls[n]["class"] == "rail" and n not in P.plane_info]
        assert P.crossings() == PR.ratsnest_crossings(RN.board_edges(P.B, P.cls, also=rails))
        if k == "powerbank":                                                        # its 1 mm outputs have no plane: tracks that cross things
            assert len(rails) >= 8 and P.crossings() > PR.ratsnest_crossings(PR.routed_edges(P.B, P.cls))


def test_cost_after_many_moves_equals_the_cost_afresh(boards):
    b, c = boards["powerbank"]
    P = plan(b, C.load(c))
    rng = random.Random(4)
    for k in range(60):
        i = rng.randrange(P.n)
        keep = P.X[i], P.Y[i], P.T[i]
        P.X[i], P.Y[i], P.T[i] = P.X[i] + rng.gauss(0, 10), P.Y[i] + rng.gauss(0, 10), rng.choice(F.THETA)
        P.cost_parts()
        if k % 2:
            P.X[i], P.Y[i], P.T[i] = keep
    a = P.cost_parts()
    P.rats.pose = P._hp = None
    P.cor.restart()
    b_ = P.cost_parts()
    assert a["cross"] == b_["cross"] and all(a[k] == pytest.approx(b_[k], abs=1e-4) for k in a)


def test_lanes_that_do_not_fit_are_charged_at_the_pinch_point(tmp_path):
    nets = [f"N{i}" for i in range(20)]
    body = bar("J1", 10, nets, 2.5) + bar("J2", 90, nets, 2.5)
    cons = {"preroute": {"signal_layers": 1}}
    open_ = plan(g.write(tmp_path, body), cons)
    shut = plan(g.write(tmp_path, body + g.keepout(48, 0, 52, 37) + g.keepout(48, 43, 52, 80), "s.kicad_pcb"), cons)
    assert open_.cost_parts()["corridor"] == 0 and shut.cost_parts()["corridor"] > 0
    assert 46 <= shut.cor.pinches(1)[0][1] <= 54


def test_wide_copper_takes_more_room_and_pulls_harder(tmp_path):
    p = g.write(tmp_path, bar("J1", 10, ["PWR", "A"]) + bar("J2", 90, ["PWR", "A"]))
    thin, wide = plan(p, {"power": {"PWR": {"width_mm": .5}}}), plan(p, {"power": {"PWR": {"width_mm": 3.0}}})
    f = [P.cor.width[P.rats_names.index("PWR")] if P.cost_parts() else 0 for P in (thin, wide)]
    assert f[1] > f[0] + 2 and wide.net_w[wide.net_name.index("PWR")] > thin.net_w[thin.net_name.index("PWR")] > 0
    assert not wide.rats.mute.any() and wide.cost_parts()["cross"] == 0


def channel(i, dx, dy, dest):
    return (g.fp(f"U{i}", 20 + dx, 20 + dy, [g.pad(str(k + 1), (k % 2) * 4 - 2, (k // 2) * 2 - 1, n, .8, .8) for k, n in enumerate((f"IN{i}", f"O{i}", "VCC", "GND"))], court=(-3, -2, 3, 2))
            + two(f"R{i}", 27 + dx, 20 + dy, f"O{i}", f"X{i}"), f"X{dest}")


def test_channels_are_found_whatever_their_destination_pins(tmp_path):
    order = [3, 1, 4, 2]
    body = "".join(channel(i, 0, 12 * i, 0)[0] for i in range(1, 5)) + bar("J1", 90, [f"X{i}" for i in order]) + bar("J2", 5, [f"IN{i}" for i in (1, 2, 3, 4)]) \
        + g.fp("U9", 50, 70, [g.pad(str(k), k, 0, n) for k, n in enumerate(("VCC", "GND", "Z"))], court=(-1, -1, 4, 1))
    B = RD.load(g.write(tmp_path, body))
    got = RP.find(B, {"J1", "J2"})
    assert len(got) == 1 and sorted(sorted(i.values()) for i in got[0]) == [[f"R{i}", f"U{i}"] for i in range(1, 5)]
    assert RP.find(RD.load(g.write(tmp_path, channel(1, 0, 0, 0)[0] + two("R7", 60, 60, "Q", "W"), "one.kicad_pcb"))) == []


def test_a_channel_with_another_value_is_not_a_twin(boards):
    B = RD.load(boards["powerbank"][0])
    n = max(len(x) for x in RP.find(B, {"J1", "J2"}))
    B["parts"]["R1"]["value"] = "other"
    assert max(len(x) for x in RP.find(B, {"J1", "J2"})) == n - 1


def test_lane_pass_uncrosses_a_shuffled_row_and_straightens_it(tmp_path):
    n, rng = 8, random.Random(2)
    perm = list(range(n))
    rng.shuffle(perm)
    body = bar("J1", 8, [f"A{i}" for i in range(n)]) + bar("J2", 92, [f"B{i}" for i in range(n)])
    body += "".join(two(f"R{i + 1}", 50 + .2 * (i % 3), 40 + (k - 3.5) * 3.0, f"A{i}", f"B{i}") for k, i in enumerate(perm))
    cons = {"placement": {"fixed": ["J1", "J2"]}}
    P = plan(g.write(tmp_path, body), cons, release=True)
    refs = [f"R{i + 1}" for i in range(n)]
    assert LN.in_line(P.B, MD.build(P.B, cons, None, arrange=False), P.cls, {"J1", "J2"}) == refs
    where = {r: (P.X[P.idx[r]], P.Y[P.idx[r]]) for r in ("J1", "J2")}
    assert P.crossings() > 5
    ps = LN.Pass(P, refs, {}, seed=1)
    ps.run(150)
    assert P.crossings() == 0 and ps.crooked() < 1.0
    assert all(P.legal(P.idx[r]) for r in refs) and where == {r: (P.X[P.idx[r]], P.Y[P.idx[r]]) for r in ("J1", "J2")}


def test_a_part_stays_inside_the_limit_of_its_pin(tmp_path):
    body = bar("J1", 8, ["A0", "A1"]) + bar("J2", 92, ["B0", "B1"]) + two("R1", 12, 38.5, "A0", "B0") + two("R2", 12, 41.5, "A1", "B1")
    P = plan(g.write(tmp_path, body), {"placement": {"fixed": ["J1", "J2"]}}, release=True)
    ps = LN.Pass(P, ["R1", "R2"], {"R1": ("J1", "1", "1", 6.0)}, seed=3)
    ps.run(150)
    q = P.B["parts"]["R1"]["pads"][0]
    assert np.hypot(q["x"] - 8, q["y"] - 38.5) <= 6.0


def test_flow_targets_stand_in_order_between_the_fixed_ends(tmp_path):
    def ic(r, x, a, b):
        return g.fp(r, x, 60, [g.pad("1", -2, 0, a), g.pad("2", 2, 0, b), g.pad("3", 0, 2, "GND")], court=(-3, -3, 3, 3))
    body = bar("J1", 10, ["S0"]) + bar("J2", 90, ["S3"]) + ic("U2", 20, "S1", "S2") + ic("U1", 70, "S0", "S1") + ic("U3", 45, "S2", "S3")
    P = plan(g.write(tmp_path, body), {"placement": {"fixed": ["J1", "J2"]}})
    t = F.flow_goal(P)
    xs = [t[P.idx[r]][0] for r in ("U1", "U2", "U3")]
    assert xs == sorted(xs) and xs[0] == pytest.approx(30, abs=2) and xs[2] == pytest.approx(70, abs=2)
    P.fixed[:] = False
    assert F.flow_goal(P) is None


def cand(start, cross, wl, total, ok=True, blocked=0):
    a = {"cross": cross, "wl": wl}
    return ({"start": start, "annealed": a, "fanout_ok": ok, "construct_failed": [], "legality_new": {}, "blocked": [0] * blocked, "board": start}, NS(total=lambda p, t=total: t), None)


def test_choice_gates_first_then_the_plan_among_candidates_none_beats(monkeypatch):
    plans = {"a": (0, 0, 0.0, 300.0), "b": (0, 0, 0.0, 120.0), "c": (0, 0, 0.0, 1.0)}
    monkeypatch.setattr(PS, "plan_key", lambda p, *_: plans[p])
    say = []
    a, b = cand("a", 10, 900, 950), cand("b", 12, 700, 760)
    c, bad = cand("c", 13, 950, 999), cand("d", 0, 1, 2, ok=False)
    assert PS.choose([a, b, c, bad], {}, None, say.append) is b                  # c is beaten everywhere: its plan is never asked
    assert "c:" not in say[0]
    monkeypatch.setattr(PS, "plan_key", lambda *_: 1 / 0)
    assert PS.choose([a, b], {}, None, say.append) is b                          # no plan: the cost decides
    assert PS.choose([cand("x", 1, 1, 5, ok=False, blocked=3), cand("y", 9, 9, 9, ok=False, blocked=1)], {}, None)[0]["start"] == "y"
    assert PS.front([(1, 1), (1, 1), (0, 2)]) == [0, 2]


def test_mst_of_the_gate_is_the_one_of_ratsnest(boards):
    B = RD.load(boards["mixed"][0])
    cls = NC.classify(B, C.load(boards["mixed"][1]))
    assert PR.routed_edges(B, cls) == RN.board_edges(B, cls)


def test_a_wider_lane_never_takes_less_room(tmp_path):
    p, last = g.write(tmp_path, bar("J1", 10, ["PWR", "A"]) + bar("J2", 90, ["PWR", "A"])), 0.0
    for w in (.5, 1.39, 1.41, 2, 4, 8, 20):
        c = plan(p, {"power": {"PWR": {"width_mm": w}}}).cor
        e = [i for i, k in enumerate(c.xe) if c.net.en[k] == 1]
        tot = sum(c.xw[i] for i in e)
        assert tot >= last - 1e-9 and all(c.xw[i] <= c.full + 1e-9 for i in e)
        last = tot


def row_board(tmp_path, nets_l, nets_r):
    return RD.load(g.write(tmp_path, bar("J1", 10, nets_l) + bar("J2", 80, nets_r)))


def test_the_exit_side_untangles_a_reversed_row(tmp_path):
    from fluxplace import exits as X
    n = [f"N{i}" for i in range(8)]
    B = row_board(tmp_path, n, n[::-1])
    e = RN.board_edges(B, NC.classify(B, {}))
    pick, opts, rec = X.choose(B, e)
    assert rec["before"] == 28 and rec["after"] < 8 and rec["round"] >= 4
    B = row_board(tmp_path, n, ["N1", "N0"] + n[2:])                     # two neighbours swapped: one passes behind the other, through the gap
    pick, opts, rec = X.choose(B, RN.board_edges(B, NC.classify(B, {})))
    assert (rec["before"], rec["after"], rec["round"]) == (1, 0, 1) and rec["extra_mm"] < 12
    B = row_board(tmp_path, n, n)
    assert X.choose(B, RN.board_edges(B, NC.classify(B, {})))[2] == {"before": 0, "after": 0, "extra_mm": 0.0, "round": 0, "can": 8}


def test_no_drc_is_run_twice_for_the_same_board(tmp_path, monkeypatch):
    import os
    import stat
    from fluxplace import procs
    monkeypatch.setenv("FLUXPLACE_DRC_CACHE", "1")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
    cli, n, b = tmp_path / "kicad-cli", tmp_path / "n", tmp_path / "b.kicad_pcb"
    cli.write_text(f'#!/bin/sh\necho x >> {n}\nwhile [ $# -gt 1 ]; do [ "$1" = "-o" ] && echo "{{}}" > "$2"; shift; done\n')
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    b.write_text("one")

    def ask(*flags):
        out = str(tmp_path / "r.json")
        if os.path.exists(out):
            os.unlink(out)
        procs.run([str(cli), "pcb", "drc", *flags, "-o", out, str(b)], capture_output=True, text=True)
        return open(out).read().strip() == "{}", len(n.read_text().split())
    assert ask() == (True, 1) and ask() == (True, 1) and ask("--refill-zones") == (True, 2)
    b.write_text("two")
    assert ask() == (True, 3)
    (tmp_path / "b.kicad_dru").write_text("rule")
    assert ask() == (True, 4) and ask() == (True, 4)
    assert ask("--save-board") == (True, 5) and ask("--save-board") == (True, 6)


def test_a_try_that_squeezes_through_is_refused(monkeypatch):
    from fluxplace import drcguard as DG, pipeline as PL
    rep = {"old": 1, "same": 1, "worse": 3, "clean": 0}
    monkeypatch.setattr(DG, "drc_json", lambda p, **k: {"violations": [{"type": "clearance"}] * rep[p] + [{"type": "silk_overlap"}] * 9})
    assert not PL._more_violations("old", "same") and PL._more_violations("old", "worse")
    assert PL._more_violations("clean", "worse", 3) and not PL._more_violations("clean", "worse", 4)      # worth it for four nets, not for three
    assert not PL._more_violations("old", "worse", 1)                                                    # a dirty board is the gate's business
    assert not PL._more_violations("old", "no such report")


def test_forecast_diversity_and_partial_failure(monkeypatch):
    starts = [cand(str(i), 5-i, 10, i) for i in range(5)]
    starts[3][0]["annealed"]["corridor"] = 0
    for i in (0, 1, 2, 4):
        starts[i][0]["annealed"]["corridor"] = 2
    seen = []
    def plan(name, *_):
        seen.append(name)
        if name == "0":
            raise ValueError("incomplete")
        return (0, 0, .1 if name == "3" else .9, 15)
    monkeypatch.setattr(PS, "plan_key", plan)
    winner = PS.choose(starts, {}, None)
    assert seen == ["0", "3", "4"]
    assert winner is starts[3]
    assert winner[0]["placement_forecast"]["compared"] == 2
