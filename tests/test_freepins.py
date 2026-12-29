"""`fluxplace free-pins`: pins of a routed board that cannot leave their side get a via.  Synthetic boards; KiCad's check is the judge."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import coplace as CP, freepins as FP
from test_coplace import judge, make, needs_cli, needs_rust, part

pytestmark = [needs_rust, needs_cli]
CONS = {"placement": {"edge_clearance_mm": 0.3}, "flow": {"autoroute": {"grid_mm": 0.1}}}
Q = dict(log=lambda *_: None, threads=2, secs=20)
SIZE = (40, 24)


def seg(net, *pts, locked=False, w=0.2):
    return "".join(f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {w}){" (locked yes)" if locked else ""} (layer "F.Cu") (net "{net}"))\n' for a, b in zip(pts, pts[1:]))


def ring(x, y, r, net, **kw):
    """A track nearly round a pin; its two ends go away to the left."""
    return seg(net, (x - r - 2, y - 0.3), (x - r, y - 0.3), (x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r), (x - r, y + 0.3), (x - r - 2, y + 0.3), **kw)


def shut_in(tmp_path, locked=False, places=((8, 8), (30, 8), (8, 18))):
    """One pin of S0, S1 ... stands in a narrow loop of another net, with no room for a via; the other pin is far off, on the back."""
    body = ""
    for i, (x, y) in enumerate(places):
        body += part(f"R{i}", x, y, [("1", 0, 0, f"S{i}", 0.5, 0.5)], locked=True)
        body += ring(x, y, 0.55, f"L{i}", locked=locked)
        body += part(f"J{i}", x - 3.05, y, [("1", 0, -0.6, f"L{i}", 0.5, 0.5), ("2", 0, 0.6, f"L{i}", 0.5, 0.5)], locked=True)
        body += seg(f"L{i}", (x - 3.05, y - 0.6), (x - 2.55, y - 0.3), locked=locked) + seg(f"L{i}", (x - 3.05, y + 0.6), (x - 2.55, y + 0.3), locked=locked)
        body += part(f"T{i}", 19, 4 + 6 * i, [("1", 0, 0, f"S{i}", 0.5, 0.5)], locked=True)
    return make(tmp_path, body, SIZE, areas=())


def test_a_shut_in_pin_gets_its_via_and_the_net_in_the_way_is_whole_again(tmp_path):
    board, out = shut_in(tmp_path), str(tmp_path / "out.kicad_pcb")
    r = FP.run(board, CONS, out, **Q)
    assert r["written"] and r["before"] == 6 and r["after"] < 4 and r["open"][1] <= r["open"][0]
    assert not {p for p in r["left"] if p[0] == "R"} and not r["moved"]
    bad, left = judge(out, board)
    bad.pop("via_dangling", None)
    assert bad == {} and left == 3                                     # the way itself is for the router


def test_copper_that_is_locked_stays_and_the_pin_is_named(tmp_path):
    board, out = shut_in(tmp_path, locked=True), str(tmp_path / "out.kicad_pcb")
    r = FP.run(board, CONS, out, **Q)
    assert {"R0.1", "R1.1", "R2.1"} <= set(r["left"])


def test_a_net_may_be_laid_again_in_one_tile_only(tmp_path):
    """The loop of one net lies in two tiles: only one of them may take its copper out."""
    body = seg("L", (4, 4), (10, 4)) + seg("L", (24, 4), (34, 4)) + part("R1", 20, 20, [("1", 0, 0, "L", 0.5, 0.5)]) + part("R2", 4, 4, [("1", 0, 0, "L", 0.5, 0.5)])
    sc = CP.Scene(make(tmp_path, body, SIZE, areas=()), CONS, str(tmp_path))
    a, b = FP.share(sc, [(0, 0, 19, 24), (21, 0, 40, 24)])
    assert ("L" in a[0]) != ("L" in b[0])


def test_tiles_stand_apart_and_hold_the_whole_group(tmp_path):
    sc = CP.Scene(shut_in(tmp_path), CONS, str(tmp_path))
    _, shut = FP.groups(sc)
    for k in range(4):
        got = FP.tiles(sc, shut, 10.0, k)
        for i, (p, gs) in enumerate(got):
            assert all(p[0] <= x <= p[2] and p[1] <= y <= p[3] for g in gs for x, y in g["at"])
            for q, _ in got[:i]:
                assert max(p[0] - q[2], q[0] - p[2], p[1] - q[3], q[1] - p[3]) >= FP.APART_MM - 1e-9


def test_one_seed_gives_one_board(tmp_path):
    board = shut_in(tmp_path)
    r = [FP.run(board, CONS, str(tmp_path / f"o{k}.kicad_pcb"), **Q) for k in range(2)]
    assert r[0] == r[1]
