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


def two_loops(tmp_path):
    """The nets round two shut-in pins are one net, and the pins lie in two tiles."""
    body = "".join(part(f"R{i}", x, 8, [("1", 0, 0, f"S{i}", 0.5, 0.5)], locked=True) + ring(x, 8, 0.55, "L") + part(f"T{i}", x, 18, [("1", 0, 0, f"S{i}", 0.5, 0.5)], locked=True)
                   + part(f"J{i}", x - 3.05, 8, [("1", 0, -0.6, "L", 0.5, 0.5), ("2", 0, 0.6, "L", 0.5, 0.5)], locked=True)
                   + seg("L", (x - 3.05, 7.4), (x - 2.55, 7.7)) + seg("L", (x - 3.05, 8.6), (x - 2.55, 8.3)) for i, x in enumerate((8, 30)))
    return make(tmp_path, body, SIZE, areas=())


def test_a_net_in_the_way_in_two_tiles_gives_way_in_both(tmp_path):
    """Held to one tile, the net kept the other pin shut in for the whole round."""
    r = FP.run(two_loops(tmp_path), CONS, str(tmp_path / "out.kicad_pcb"), rounds=1, tile=20, **Q)
    assert r["written"] and not {p for p in r["left"] if p[0] == "R"} and r["open"][1] <= r["open"][0]


def test_of_two_tiles_that_took_a_net_apart_the_one_that_freed_more_stays():
    win = lambda i, out, rows, moved=(): {"i": i, "out": out, "rows": rows, "moved": [{"part": p} for p in moved], "refs": {"P": "P"}, "idx": {1: (0, "A"), 2: (0, "B")}, "names": {}}   # noqa: E731
    a, b, c = win(0, ["x", "y"], "GONE 1\nGONE 2"), win(1, ["z"], "GONE 1"), win(2, ["u"], "", ["P"])
    assert FP.back([a, b, c], set(), {"A"}) == [b]
    assert FP.back([a, b, c], set(), {"A", "B"}) in ([b, a], [a])
    assert FP.back([a, b, c], {"P"}, set()) == [c]
    assert FP.back([a, b, c], set(), set()) == []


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


def test_with_cut_the_nets_in_the_way_are_cut_and_every_pin_has_its_via(tmp_path):
    """No round of the engine: only the outlets, and what they take away."""
    board, out = shut_in(tmp_path), str(tmp_path / "out.kicad_pcb")
    r = FP.run(board, CONS, out, rounds=0, bends=0, cut=1, **Q)
    assert r["written"] and not {p for p in r["left"] if p[0] == "R"} and {"L0", "L1", "L2"} <= set(r["cut"])
    bad, _ = judge(out, board)
    assert not set(bad) - {"via_dangling", "track_dangling"}


def test_tracks_that_pass_where_a_via_goes_are_laid_round_it_at_once(tmp_path):
    """No round of the engine and nothing left cut: the via is there and every net that gave way is whole."""
    board, out = shut_in(tmp_path), str(tmp_path / "out.kicad_pcb")
    r = FP.run(board, CONS, out, rounds=0, **Q)
    assert r["written"] and not {p for p in r["left"] if p[0] == "R"} and r["bent"] and not r["cut"] and r["open"][1] <= r["open"][0]
    bad, left = judge(out, board)
    bad.pop("via_dangling", None)
    assert bad == {} and left == 3


def test_where_the_tracks_find_no_way_round_everything_stays(tmp_path, monkeypatch):
    """One of three outlets cannot be closed again: it goes, with what it cut, and the other two stay."""
    real = FP._bend
    monkeypatch.setattr(FP, "_bend", lambda i: None if "R1.1" in FP._JOB["tiles"][i]["g"]["pins"] else real(i))
    board, out = shut_in(tmp_path), str(tmp_path / "out.kicad_pcb")
    r = FP.run(board, CONS, out, rounds=0, **dict(Q, threads=1))
    assert {p for p in r["left"] if p[0] == "R"} == {"R1.1"} and "L1" not in r["bent"] and {"L0", "L2"} <= set(r["bent"])
    bad, left = judge(out, board)
    bad.pop("via_dangling", None)
    assert bad == {} and left == 3


def test_locked_copper_and_the_way_of_another_pin_to_its_via_are_never_cut(tmp_path):
    assert not FP.run(shut_in(tmp_path, locked=True), CONS, str(tmp_path / "a.kicad_pcb"), rounds=0, bends=0, cut=9, **Q)["cut"]


def test_the_way_of_a_pin_to_its_via_is_the_short_one():
    import pcbnew
    from fluxplace import firmways as FW
    b = pcbnew.BOARD()
    V = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))                             # noqa: E731
    f = pcbnew.FOOTPRINT(b)
    p = pcbnew.PAD(f)
    p.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    p.SetLayerSet(pcbnew.PAD.SMDMask())
    p.SetSize(V(0.5, 0.5))
    f.Add(p)
    b.Add(f)
    ts = []
    for a, c in (((0, 0), (1, 0)), ((1, 0), (9, 0)), ((0, 0), (0, 3))):
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(V(*a)), t.SetEnd(V(*c)), t.SetWidth(200000), t.SetLayer(pcbnew.F_Cu)
        ts.append(t)
    for at in ((1, 0), (0, 3)):
        t = pcbnew.PCB_VIA(b)
        t.SetPosition(V(*at)), t.SetWidth(500000), t.SetDrill(250000), t.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        ts.append(t)
    for t in ts:
        b.Add(t)
    assert FW.outlets(pcbnew, [pcbnew.F_Cu, pcbnew.B_Cu], [p], ts) == {0: [3, 0]}


def test_a_scene_read_again_is_the_scene_of_the_new_copper(tmp_path):
    board, out = shut_in(tmp_path), str(tmp_path / "out.kicad_pcb")
    old = CP.Scene(board, CONS, str(tmp_path))
    FP.run(board, CONS, out, rounds=0, **Q)
    a, b = old.again(out), CP.Scene(out, CONS, str(tmp_path))
    assert FP.groups(a) == FP.groups(b) != FP.groups(old)
    assert a.rows == b.rows and a.net == b.net and a.over == b.over and a.kept == b.kept and a.want == b.want
    assert CP.window(a, (1, 1, 39, 23), ["S0"], steps=False)["text"] == CP.window(b, (1, 1, 39, 23), ["S0"], steps=False)["text"]


def test_bend_ends_when_its_passes_gain_next_to_nothing():
    """Sixteen passes of a minute each on a dense board: the last eight freed one pin."""
    seen = [(157, 43, 15), (142, 26, 10), (117, 7, 2), (116, 7, 1), (115, 4, 0)]
    assert [FP.worn_out(seen[:n]) for n in range(6)] == [False] * 5 + [True]
    assert not FP.worn_out([(2, 1, 0), (2, 1, 0)])                         # a small board: every group gets all its tries
