"""waysout: the stub and via of an open pin stay through the next run, and go when nobody used them."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import waysout as WO
from test_autoroute import make, needs_cli, needs_rust, rules, run, violations

pcbnew = pytest.importorskip("pcbnew")
X = ".kicad" + "_pcb"


def pad(b, ref, net):
    return next(p for f in b.GetFootprints() if f.GetReference() == ref for p in f.Pads() if p.GetNetname() == net)


def lay(board, out, rows):
    """`rows`: (net, layer, x1, y1, x2, y2) for a track, (net, x, y) for a via."""
    b = pcbnew.LoadBoard(board)
    P = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))                           # noqa: E731
    for net, *r in rows:
        if len(r) == 2:
            t = pcbnew.PCB_VIA(b)
            t.SetPosition(P(*r)); t.SetWidth(pcbnew.FromMM(0.45)); t.SetDrill(pcbnew.FromMM(0.2))   # noqa: E702
        else:
            t = pcbnew.PCB_TRACK(b)
            t.SetLayer(b.GetLayerID(r[0])); t.SetStart(P(*r[1:3])); t.SetEnd(P(*r[3:])); t.SetWidth(pcbnew.FromMM(0.2))      # noqa: E702
        t.SetNetCode(b.GetNetcodeFromNetname(net))
        b.Add(t)
    pcbnew.SaveBoard(out, b)
    return out


def two(tmp_path):
    """R1 and R2 joined by net A only; R1's pin of A has a stub to a via, R2's has nothing."""
    b = rules(make(tmp_path, PG.two("R1", 4, 4, "A", "B") + PG.two("R2", 11, 8, "A", "C"), (16, 12)))
    at = pad(pcbnew.LoadBoard(b), "R1", "A").GetPosition()
    x, y = at.x / 1e6, at.y / 1e6
    return b, lay(b, str(tmp_path / ("was" + X)), [("A", "F.Cu", x, y, x, y - 1.2), ("A", x, y - 1.2)]), (x, y)


def count(board, net="A"):
    ts = [t for t in pcbnew.LoadBoard(board).GetTracks() if t.GetNetname() == net]
    return len([t for t in ts if t.Type() == pcbnew.PCB_VIA_T]), len(ts), [t.IsLocked() for t in ts]


def test_the_way_out_of_an_open_pin_is_fixed_copper_and_is_free_again_afterwards(tmp_path):
    b, was, (x, y) = two(tmp_path)
    out = str(tmp_path / ("held" + X))
    keys = WO.hold(b, was, out)
    assert len(keys) == 2 and count(out) == (1, 2, [True, True])
    assert WO.free(out, keys) == 0 and count(out) == (1, 2, [False, False])                        # the net is still open: it stays


def test_the_loose_end_of_a_cut_track_behind_the_via_is_not_held(tmp_path):
    b, was, (x, y) = two(tmp_path)
    long = lay(was, str(tmp_path / ("long" + X)), [("A", "B.Cu", x, y - 1.2, x + 4, y - 1.2), ("A", x + 4, y - 1.2)])
    assert len(WO.hold(b, long, str(tmp_path / ("held" + X)))) == 2


def test_a_pin_that_moved_or_a_net_that_is_whole_keeps_nothing(tmp_path):
    b, was, (x, y) = two(tmp_path)
    moved = str(tmp_path / ("moved" + X))
    m = pcbnew.LoadBoard(b)
    next(f for f in m.GetFootprints() if f.GetReference() == "R1").Move(pcbnew.VECTOR2I(100000, 0))
    pcbnew.SaveBoard(moved, m)
    assert WO.hold(moved, was, str(tmp_path / ("o1" + X))) == []
    to = pad(pcbnew.LoadBoard(b), "R2", "A").GetPosition()
    done = lay(was, str(tmp_path / ("done" + X)), [("A", "F.Cu", x, y, to.x / 1e6, to.y / 1e6)])
    assert WO.hold(b, done, str(tmp_path / ("o2" + X))) == []


def test_copper_that_only_the_board_to_route_has_keeps_a_way_out_away(tmp_path):
    b, was, (x, y) = two(tmp_path)
    for k, (net, gap, kept) in enumerate((("C", 0.5, 0), ("C", 2.0, 2), ("A", 0.5, 2))):
        wall = lay(b, str(tmp_path / (f"wall{k}" + X)), [(net, "B.Cu", x - 2, y - 1.2 - gap + 0.2, x + 2, y - 1.2 - gap + 0.2)])
        assert len(WO.hold(wall, was, str(tmp_path / (f"o{k}" + X)))) == kept


def test_a_way_out_that_nobody_used_is_taken_out(tmp_path):
    b, was, (x, y) = two(tmp_path)
    held = str(tmp_path / ("held" + X))
    keys = WO.hold(b, was, held)
    to = pad(pcbnew.LoadBoard(b), "R2", "A").GetPosition()
    past = lay(held, str(tmp_path / ("past" + X)), [("A", "F.Cu", x, y, to.x / 1e6, to.y / 1e6)])
    assert WO.free(past, keys) == 2 and count(past)[:2] == (0, 1)
    inner = lay(held, str(tmp_path / ("inner" + X)), [("A", "B.Cu", x, y - 1.2, to.x / 1e6, to.y / 1e6), ("A", to.x / 1e6, to.y / 1e6)])
    assert WO.free(inner, keys) == 0 and count(inner)[:2] == (2, 4)


@needs_rust
@needs_cli
def test_a_route_that_goes_on_from_a_board_with_a_way_out_uses_it_or_removes_it(tmp_path):
    b, was, _ = two(tmp_path)
    r, out, _ = run(b, tmp_path, {"flow": {"autoroute": {"enable": True, "threads": 1, "seconds": 60, "seed": 1, "start": was, "keep_ways_out": True}},
                                  "preroute": {"signal_layers": ["F.Cu", "B.Cu"]}})
    assert r["status"] == "ran" and r["open"] == 0 and r["ways_out"]["kept"] == 2 and violations(out) == ({}, 0)
    assert not any(count(out)[2])


@needs_rust
@needs_cli
def test_a_way_out_is_free_again_on_a_board_that_is_handed_over_unfilled(tmp_path, monkeypatch):
    """That board is written by a process of its own, which gets the ways out that were held by a file."""
    import json
    from fluxplace import autoroute as AR
    b, was, _ = two(tmp_path)
    monkeypatch.setattr(AR, "far_from_done", lambda r: True)
    out = str(tmp_path / ("over" + X))
    AR.command(b, out, {"flow": {"autoroute": {"enable": True, "threads": 1, "seconds": 60, "seed": 1, "start": was, "keep_ways_out": True}},
                        "preroute": {"signal_layers": ["F.Cu", "B.Cu"]}})
    r = json.load(open(tmp_path / "over.route.json"))["engine"]
    assert r["ways_out"]["kept"] == 2 and r["open"] == 0 and count(out)[1] and not any(count(out)[2])


def test_fixed_round_copper_is_handed_over_in_its_true_size(tmp_path):
    """Drawn 0.005 mm too large, a kept via shut the grid line beside it that has 0.003 mm to spare: good tracks were laid anew."""
    from fluxplace import autoroute as AR
    b, was, (x, y) = two(tmp_path)
    WO.hold(b, was, str(tmp_path / ("held" + X)))
    txt = str(tmp_path / "t.txt")
    AR.export(str(tmp_path / ("held" + X)), txt, {"flow": {"autoroute": {"enable": True}}, "preroute": {"signal_layers": ["F.Cu", "B.Cu"]}})
    via = next(ln.split() for ln in open(txt) if ln.startswith("PAD @lock") and float(ln.split()[5]) > 0)
    v = [float(q) for q in via[10:]]
    far = [((a - x) ** 2 + (c - (y - 1.2)) ** 2) ** 0.5 for a, c in zip(v[0::2], v[1::2])]
    assert 0.225 - 1e-4 <= min(far) and max(far) < 0.225 + 0.002
