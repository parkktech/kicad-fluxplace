"""tune.round_plan / meander_to(rounded=True): S-turns with round corners that add the exact length."""
import math

import pcbnew
import pytest

import planboards as g
from fluxplace import tune as TU


def board(tmp_path, walls=""):
    segs = '(segment (start 10 40) (end 60 40) (width 0.2) (layer "F.Cu") (net 1) (uuid "00000000-0000-0000-0000-00000000a001"))' + walls
    p = g.write(tmp_path, g.fp("J1", 10, 40, [g.pad("1", 0, 0, "A", .5, .5)]) + g.fp("J2", 60, 40, [g.pad("1", 0, 0, "A", .5, .5)]) + segs)
    return pcbnew.LoadBoard(p)


@pytest.mark.parametrize("need", [1.0, 3.7, 9.0])
def test_round_bumps_add_the_exact_length(need):
    n, h, r = TU.round_plan(40, need, 1.2, 1.2, 0.6)
    pts = TU._bump_polyline(40, n, h, 1.2)
    ln = 0.0
    for a, m, b in TU._round_line(pts, r):
        if m:
            c = math.dist(a, b)
            s = math.dist(m, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
            R = c * c / (8 * s) + s / 2
            ln += 2 * R * math.asin(min(1, c / 2 / R))
        else:
            ln += math.dist(a, b)
    assert ln - 40 == pytest.approx(need, abs=1e-6) and h <= 1.2 + 1e-9 and 0 < r <= 0.3 + 1e-9


def test_no_room_is_none():
    assert TU.round_plan(2, 5, .6, .8, .6) is None and TU.round_plan(20, 0, .6, .8, .6) is None


def test_the_board_gets_arcs_and_the_length(tmp_path):
    b = board(tmp_path)
    if not [t for t in b.GetTracks()]:
        pytest.skip("planboards writes no net for the track")
    net = [t.GetNetname() for t in b.GetTracks()][0]
    assert TU.meander_to(b, net, 4.0, amp_mm=1.0, period_mm=1.2, clearance_mm=.15, rounded=True) == pytest.approx(4.0, abs=1e-3)
    tr = list(b.GetTracks())
    assert sum(t.GetLength() for t in tr) / 1e6 == pytest.approx(54.0, abs=1e-3) and sum(t.GetClass() == "PCB_ARC" for t in tr) >= 4


@pytest.mark.parametrize("L, need, amp, period, margin", [(5.2, 3, 3, 4, .6), (6.0, 2, 2, 2, .3), (4.2, 1.5, 2, 2, 0.0)])
def test_the_first_corner_stays_on_the_segment(L, need, amp, period, margin):
    got = TU.round_plan(L, need, amp, period, margin, .2)
    if got:
        n, h, r = got
        assert r <= (L - n * period) / 2 + 1e-9
        pieces = TU._round_line(TU._bump_polyline(L, n, h, period), r)
        assert min(min(a[0], b[0]) for a, _m, b in pieces) >= -1e-9 and all(b == c for (_a, _m, b), (c, _n, _d) in zip(pieces, pieces[1:]))
