"""tracesmooth.py: redrawn copper is shorter, joins the same points, keeps its clearance and keeps bundles together."""
import math

import pytest

import planboards as g
from fluxplace import hrgeom as G, routediag as RD, tracesmooth as TS

N = [0]


def seg(net, a, b, w=0.2, layer="F.Cu", lock=""):
    N[0] += 1
    return f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {w}) {lock}(layer "{layer}") (net "{net}") (uuid "00000000-0000-0000-0000-{N[0]:012d}"))'


def via(net, p):
    N[0] += 1
    return f'(via (at {p[0]} {p[1]}) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "00000000-0000-0000-0000-{N[0]:012d}"))'


def ends(net, a, b):
    return "".join(g.fp(f"{net}{k}", *p, [g.pad("1", 0, 0, net, .4, .4)]) for k, p in enumerate((a, b)))


def path(net, v, **kw):
    return "".join(seg(net, p, q, **kw) for p, q in zip(v, v[1:]))


def redraw(tmp_path, body, skip=(), curves=False):
    src, dst = g.write(tmp_path, body), str(tmp_path / "out.kicad_pcb")
    from fluxplace.freshproc import in_fresh_process                  # as the stage runs it: a board.Remove decays pcbnew's bindings for the next test
    r = in_fresh_process("fluxplace.tracesmooth", "_worker", src, dst, list(skip), None, curves)
    return r, RD.load(dst)


def total(B, net):
    return sum(math.dist(s["a"], s["b"]) for s in B["segs"] if s["net"] == net)


def test_a_detour_becomes_the_direct_way_and_stays_joined(tmp_path):
    from fluxplace import routeconn as RC
    r, B = redraw(tmp_path, ends("A", (10, 20), (50, 20)) + path("A", [(10, 20), (20, 20), (20, 30), (30, 30), (30, 20), (50, 20)]))
    assert total(B, "A") == pytest.approx(40, abs=1e-3) and r["bends"] == 4 and not RC.text_open(B)


def test_a_wall_in_the_way_keeps_the_detour_and_the_clearance(tmp_path):
    body = ends("A", (10, 20), (50, 20)) + path("A", [(10, 20), (20, 20), (20, 30), (30, 30), (30, 20), (50, 20)]) + ends("W", (25, 5), (25, 27)) + path("W", [(25, 5), (25, 27)], lock="(locked yes) ")
    _r, B = redraw(tmp_path, body)
    M = G.Model(str(tmp_path / "out.kicad_pcb"), None, refill=False)
    w = next(o for o in M.obs if o.kind == "track" and o.net == "W")
    for s in B["segs"]:
        if s["net"] == "A":
            assert G.ob_gap(s["a"], s["b"], s["w"] / 2, w)[0] >= M.need("A", w) - 1e-6
    assert 40 < total(B, "A") < 60


def test_two_vias_nobody_needs_go(tmp_path):
    body = ends("A", (10, 20), (50, 20)) + path("A", [(10, 20), (20, 20)]) + via("A", (20, 20)) + path("A", [(20, 20), (40, 20)], layer="B.Cu") + via("A", (40, 20)) + path("A", [(40, 20), (50, 20)])
    r, B = redraw(tmp_path, body)
    assert r["vias"] == 2 and not B["vias"] and {s["layer"] for s in B["segs"]} == {"F.Cu"} and total(B, "A") == pytest.approx(40, abs=1e-3)


def test_branches_locked_copper_and_left_alone_nets_stay(tmp_path):
    v = [(10, 20), (20, 20), (20, 30), (30, 30), (30, 20), (50, 20)]
    body = ends("A", (10, 20), (50, 20)) + path("A", v, lock="(locked yes) ") + ends("B", (10, 40), (50, 40)) + path("B", [(x, y + 20) for x, y in v])
    r, B = redraw(tmp_path, body, skip=["B"])
    assert r["nets"] == [] and total(B, "A") == total(B, "B") == 60


def test_a_tee_is_not_moved(tmp_path):
    body = ends("A", (10, 20), (50, 20)) + path("A", [(10, 20), (30, 20), (30, 30), (50, 30), (50, 20)]) + g.fp("T", 30, 45, [g.pad("1", 0, 0, "A", .4, .4)]) + path("A", [(30, 30), (30, 45)])
    from fluxplace import routeconn as RC
    _r, B = redraw(tmp_path, body)
    assert not RC.text_open(B)


def test_arcs_of_a_bundle_share_a_centre(tmp_path):
    body = "".join(ends(n, (10, 50 + d), (40 + d, 10)) + path(n, [(10, 50 + d), (40 + d, 50 + d), (40 + d, 10)]) for n, d in (("A", 0), ("B", .4), ("C", .8)))
    M = G.Model(g.write(tmp_path, body), None, refill=False)
    S = TS.Smooth(M)
    n = S.curve()
    c = [TS.arc_centre(*r.v[0:3], r.arcs[1]) for r in S.runs]
    assert n == 3 and all(math.dist(c[0], x) < 1e-3 for x in c) and len({round(r.arcs[1], 2) for r in S.runs}) == 3


def test_matched_nets_are_protected():
    cls = {"D0": {"class": "other"}, "D1": {"class": "other"}, "X": {"class": "other"}, "P": {"class": "pair"}}
    assert TS.protected(cls, {"match": {"D": {"nets": ["D\\d"], "tolerance_mm": .2}}}) == {"D0", "D1", "P"}


def test_a_reference_net_is_protected_with_its_group():
    cls = {n: {"class": "signal"} for n in ("CLK", "D0", "X")}
    assert TS.protected(cls, {"match": {"bus": {"nets": ["D0"], "reference": "CLK", "tolerance_mm": 1.0}}}) == {"CLK", "D0"}


def test_a_pad_the_track_crosses_stays_joined(tmp_path):
    from fluxplace import routeconn as RC
    assert TS._clip((0, 0), (10, 0), (4, -1, 6, 1)) == (0.4, 0.6) and TS._clip((0, 0), (10, 0), (4, 1, 6, 2)) is None
    v = [(20, 20), (20, 30), (40, 30), (40, 20)]
    _r, B = redraw(tmp_path, ends("A", v[0], v[-1]) + g.fp("A9", 30, 30, [g.pad("1", 0, 0, "A", .4, .4)]) + path("A", v))     # A9 stands on the middle of a track
    assert not RC.text_open(B) and total(B, "A") < 40
