"""ratsnest.py: one topology for the placer and the gate; rotation, file order and incremental updates never change a count."""
import random

import numpy as np

from fluxplace import ratsnest as RN


def turn(p, q):
    x, y = p
    for _ in range(q):
        x, y = y, -x
    return x + 17.3 * bool(q), y - 4.1 * bool(q)


def count(nets, q=0):
    """nets {name: [(x, y)]} turned by q quarters -> crossings"""
    e = []
    for n, pts in nets.items():
        w = [turn(p, q) for p in pts]
        e += [(n, w[i], w[j]) for i, j in RN.mst(w)]
    return RN.crossings(e)


def test_a_quarter_turn_of_the_whole_layout_keeps_the_count():
    nets = {"A": [(0, 0), (10, 1), (1, 10)], "B": [(.1, 5), (3, 6)]}
    assert [count(nets, q) for q in range(4)] == [1, 1, 1, 1]
    rng = random.Random(3)
    for _ in range(25):
        nets = {n: [(rng.randrange(0, 12), rng.randrange(0, 12)) for _ in range(rng.randrange(2, 6))] for n in range(7)}    # a grid: many ties, touches, collinear
        assert len({count(nets, q) for q in range(4)}) == 1


def test_equal_distances_are_tied_by_identity_not_by_position_or_order():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    ids = [("U1", "1", 1), ("U2", "1", 1), ("U3", "1", 1), ("U4", "1", 1)]
    want = {frozenset((ids[i], ids[j])) for i, j in RN.mst(sq, ids)}
    assert len(want) == 3
    for q in range(4):
        pts = [turn(p, q) for p in sq]
        for o in ([0, 1, 2, 3], [3, 1, 0, 2], [2, 3, 1, 0]):
            t = [ids[k] for k in o]
            assert {frozenset((t[i], t[j])) for i, j in RN.mst([pts[k] for k in o], t)} == want


def test_ordered_lanes_cross_nothing_and_reversed_lanes_all_cross():
    for n in (8, 12):
        assert count({k: [(0, k), (20, k)] for k in range(n)}) == 0
        assert count({k: [(0, k), (20, n - 1 - k)] for k in range(n)}) == n * (n - 1) // 2


def test_a_touch_is_not_a_crossing():
    assert RN.crossings([("A", (0, 0), (10, 0)), ("B", (5, 0), (5, 8))]) == 0
    assert RN.crossings([("A", (0, 0), (10, 0)), ("B", (2, 0), (8, 0))]) == 0
    assert RN.crossings([("A", (0, 0), (10, 0)), ("B", (5, -1), (5, 8))]) == 1
    assert RN.crossings([("A", (0, 0), (10, 0)), ("A", (5, -1), (5, 8))]) == 0


def _net(rng, nb=14, nn=22):
    pads = []
    for k in range(nn):
        for c in range(rng.randrange(1, 7)):
            pads.append((k, rng.randrange(nb), round(rng.uniform(-3, 3), 1), round(rng.uniform(-3, 3), 1), (f"U{rng.randrange(99)}", str(c), c)))
    pads.sort(key=lambda p: p[0])
    net = sorted({p[0] for p in pads})
    mute = [rng.random() < .1 for _ in net]
    return RN.Net([p[1] for p in pads], [p[2] for p in pads], [p[3] for p in pads], [net.index(p[0]) for p in pads], [p[4] for p in pads], nb, mute), nb


def test_incremental_updates_equal_a_full_recount_through_moves_rejects_and_inactive_bodies():
    for seed in range(6):
        rng = random.Random(seed)
        N, nb = _net(rng)
        X, Y = (np.array([rng.uniform(0, 60) for _ in range(nb)]) for _ in range(2))
        T, act = np.zeros(nb, int), np.ones(nb, bool)
        N.update(X, Y, T, act)
        for step in range(120):
            b = rng.sample(range(nb), rng.choice((1, 1, 2, 3)))
            keep = X.copy(), Y.copy(), T.copy(), act.copy()
            for k in b:
                X[k] += rng.gauss(0, 8)
                Y[k] += rng.gauss(0, 8)
                T[k] = rng.choice((0, 90, 180, 270))
                act[k] = rng.random() < .9
            N.update(X, Y, T, act)
            if rng.random() < .6:
                X, Y, T, act = keep
                if rng.random() < .5:
                    N.update(X, Y, T, act)
            if step % 7 == 0:
                N.update(X, Y, T, act)
                tot, a, b_ = N.count(), N.a.copy(), N.b.copy()
                N.rebuild(X, Y, T, act)
                assert N.count() == tot
                assert np.array_equal(np.nan_to_num(a), np.nan_to_num(N.a)) and np.array_equal(np.nan_to_num(b_), np.nan_to_num(N.b))
