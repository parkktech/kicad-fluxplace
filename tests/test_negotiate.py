"""negotiate rung: off by default, refuses boards it does not support, lays crossing nets legally, moves only named parts."""
import math
import os
import shutil
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import gaps as GP, negotiate as NG

pcbnew = pytest.importorskip("pcbnew")
needs_cxx = pytest.mark.skipif(not (shutil.which("g++") or shutil.which("clang++")), reason="no C++ compiler")
COURT = (-1.0, -0.6, 1.0, 0.6)
ON = {"flow": {"negotiate": {"enable": True, "threads": 2, "route_s": 5, "move_s": 0}}}


def make(tmp_path, body, layers=2, size=(0, 0, 14, 10)):
    x0, y0, x1, y1 = size
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]            # lines: KiCad fills no zone inside a text-made gr_rect
    edge = "".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))\n'
                   for a, b in zip(pts, pts[1:] + pts[:1]))
    p = PG.board(tmp_path, body, edge=edge)
    if layers == 2:
        t = open(p).read().replace('(4 "In1.Cu" signal) ', "")
        open(p, "w").write(t)
    return p


def crossing(tmp_path, **kw):
    """A and B cross: one of them needs the back."""
    return make(tmp_path, PG.two("R1", 3, 2, "A", "B", court=COURT) + PG.two("R2", 3, 8, "B", "A", court=COURT)
                + PG.two("R3", 10, 5, "A", "B", court=COURT), **kw)


def cfg(**kw):
    return {"flow": {"negotiate": dict(ON["flow"]["negotiate"], **kw)}}


def run(board, tmp_path, cons):
    out = str(tmp_path / "out.kicad_pcb")
    return NG.repair(board, out, cons, str(tmp_path)), out


def opens(path):
    b = pcbnew.LoadBoard(path)
    b.BuildConnectivity()
    return b.GetConnectivity().GetUnconnectedCount(False)


def test_off_without_the_constraint(tmp_path):
    r, out = run(crossing(tmp_path), tmp_path, {})
    assert r == {"status": "off"} and not os.path.exists(out)


def test_not_on_the_ladder_unless_enabled():
    assert "negotiate" in GP.RUNGS and GP.LEVEL["negotiate"] == "L1"
    assert all("negotiate" not in GP.dispatch(k, {}) for k in GP.DISPATCH)
    assert GP.dispatch("open-free", ON)[0] == GP.dispatch("open-gap", ON)[0] == "negotiate"
    assert GP.dispatch("open-free", ON)[1:] == GP.DISPATCH["open-free"]
    assert GP.dispatch("clearance", ON) == GP.DISPATCH["clearance"]


def test_refuses_more_than_two_layers(tmp_path):
    p = PG.four_layers(crossing(tmp_path, layers=3))
    r, out = run(p, tmp_path, ON)
    assert r["status"] == "not applicable" and "copper layers" in r["why"] and not os.path.exists(out)


def test_an_area_name_that_matches_nothing_is_refused(tmp_path):
    r, _ = run(crossing(tmp_path), tmp_path, cfg(area=[{"name": "bend_*", "cross": "x"}]))
    assert r["status"] == "not applicable" and "bend_*" in r["why"]


@needs_cxx
def test_crossing_nets_are_laid_without_an_open(tmp_path):
    p = crossing(tmp_path)
    assert opens(p) == 4
    r, out = run(p, tmp_path, ON)
    assert r["status"] == "ran" and r["moved"] == 0
    assert opens(out) == 0


@needs_cxx
def test_two_nets_whose_names_differ_by_a_blank_only_stay_two_nets(tmp_path):
    """The search reads a net by one word: "A B" and "A_B" became the same word, were laid as one net, and all the copper was
    written to one of the two."""
    parts = [("R1", 3, 2, "A B", "A_B"), ("R2", 3, 8, "A_B", "A B"), ("R3", 10, 5, "A B", "A_B")]
    p = make(tmp_path, "".join(PG.two(*v, court=COURT) for v in parts))
    r, out = run(p, tmp_path, ON)
    assert r["status"] == "ran" and opens(out) == 0
    b = pcbnew.LoadBoard(out)
    assert {t.GetNetname() for t in b.GetTracks()} == {"A B", "A_B"}
    b.BuildConnectivity()
    for t in b.GetTracks():             # no track of one net ends on a pad of the other
        assert not [q for f in b.GetFootprints() for q in f.Pads() if q.GetNetname() != t.GetNetname() and q.IsOnLayer(t.GetLayer())
                    and (q.HitTest(t.GetStart()) or q.HitTest(t.GetEnd()))], t.GetNetname()


@needs_cxx
def test_no_via_area_and_crossing_direction(tmp_path):
    area = {"rect": [5.0, 0.0, 8.0, 10.0], "cross": "x", "track_mm": 0.4, "no_vias": True}
    r, out = run(crossing(tmp_path), tmp_path, cfg(area=[area]))
    assert r["status"] == "ran" and opens(out) == 0
    mm = pcbnew.ToMM
    seen = 0
    for t in pcbnew.LoadBoard(out).GetTracks():
        a, b = t.GetStart(), t.GetEnd()
        if t.Type() == pcbnew.PCB_VIA_T:
            assert not 5.0 <= mm(a.x) <= 8.0
        elif 5.05 < (mm(a.x) + mm(b.x)) / 2 < 7.95:
            seen += 1
            assert a.y == b.y and math.isclose(mm(t.GetWidth()), 0.4, abs_tol=1e-6)
    assert seen


@needs_cxx
def test_a_wall_on_one_layer_is_crossed_with_vias(tmp_path):
    body = PG.two("R1", 3, 5, "A", "", court=COURT) + PG.two("R2", 11, 5, "A", "", court=COURT)
    body += '(segment (start 7 0.1) (end 7 9.9) (width 0.2) (layer "F.Cu") (net "W") (locked yes))\n'
    r, out = run(make(tmp_path, body), tmp_path, ON)
    assert r["status"] == "ran" and r["vias"] == 2 and opens(out) == 0


@needs_cxx
def test_locked_copper_stays_and_is_avoided(tmp_path):
    body = PG.two("R1", 3, 5, "A", "", court=COURT) + PG.two("R2", 11, 5, "A", "", court=COURT)
    for layer in ("F.Cu", "B.Cu"):
        body += f'(segment (start 7 0.5) (end 7 8) (width 0.2) (layer "{layer}") (net "W") (locked yes))\n'
    p = make(tmp_path, body)
    r, out = run(p, tmp_path, ON)
    assert r["status"] == "ran" and opens(out) == 0
    ys = [pcbnew.ToMM(max(t.GetStart().y, t.GetEnd().y)) for t in pcbnew.LoadBoard(out).GetTracks() if t.GetNetname() == "A"]
    assert max(ys) > 8.0
    assert sum(t.IsLocked() for t in pcbnew.LoadBoard(out).GetTracks()) == 2


@needs_cxx
@pytest.mark.parametrize("wall,left", [("", 0), ('(segment (start 7 0) (end 7 10) (width 0.2) (layer "{}") (net "W") (locked yes))\n', 1)])
def test_no_part_may_move_but_time_to_move_parts_is_given(tmp_path, wall, left):
    """Every part locked: the search must neither crash nor spin; an unreachable net is reported as a conflict, long before the time is over."""
    body = PG.two("R1", 3, 5, "A", "", court=COURT, locked=True) + PG.two("R2", 11, 5, "A", "", court=COURT, locked=True)
    body += "".join(wall.format(y) for y in ("F.Cu", "B.Cu"))
    t = time.monotonic()
    said = []
    r = NG.repair(make(tmp_path, body), str(tmp_path / "out.kicad_pcb"), cfg(move=["*"], route_s=2, move_s=60, polish_s=60), str(tmp_path), log=said.append)
    assert r["status"] == ("conflicts left" if left else "ran") and time.monotonic() - t < 40
    tries = [int(ln.split(" evals ")[1].split()[0]) for ln in said if ln.startswith("negotiate: move ")]
    assert not left or tries == [0]                             # walled in on every layer: given up at once, however slow the machine


@needs_cxx
def test_a_moved_part_keeps_clear_of_locked_copper(tmp_path):
    """C1 is pulled towards R1, where a locked track of another net runs: it must not come to stand on it."""
    body = PG.two("R1", 3, 5, "A", "", court=COURT, locked=True) + PG.two("C1", 11, 5, "A", "", court=COURT)
    body += '(segment (start 5 1) (end 5 9) (width 0.2) (layer "F.Cu") (net "W") (locked yes))\n(segment (start 5.6 1) (end 5.6 9) (width 0.2) (layer "F.Cu") (net "W") (locked yes))\n'
    r, out = run(make(tmp_path, body), tmp_path, cfg(move=["C1"], near=[["C1.1", "R1.2", 0, 50]], route_s=3, move_s=6, polish_s=6))
    assert r["status"] == "ran" and r["moved"] == 1
    b = pcbnew.LoadBoard(out)
    walls = [t for t in b.GetTracks() if t.GetNetname() == "W"]
    for p in b.FindFootprintByReference("C1").Pads():
        assert not any(p.GetEffectiveShape(pcbnew.F_Cu).Collide(t.GetEffectiveShape(pcbnew.F_Cu), pcbnew.FromMM(0.1)) for t in walls)


def test_only_named_and_unlocked_parts_may_move(tmp_path):
    body = PG.two("C1", 3, 2, "A", "B", court=COURT) + PG.two("C2", 3, 8, "A", "B", court=COURT, locked=True) + PG.two("R1", 9, 5, "A", "B", court=COURT)
    p = make(tmp_path, body)
    assert NG.export(p, str(tmp_path / "i.txt"), ON)["movable"] == []
    assert NG.export(p, str(tmp_path / "i.txt"), cfg(move=["C*"]))["movable"] == ["C1"]


def test_a_part_with_locked_copper_on_a_pad_stays(tmp_path):
    body = PG.two("C1", 3, 2, "A", "B", court=COURT) + PG.two("C2", 3, 8, "A", "B", court=COURT)
    x, y = next((pcbnew.ToMM(q.GetPosition().x), pcbnew.ToMM(q.GetPosition().y)) for f in pcbnew.LoadBoard(make(tmp_path, body)).GetFootprints()
                if f.GetReference() == "C1" for q in f.Pads() if q.GetNetname() == "A")
    for lock, free in (("(locked yes)", ["C2"]), ("", ["C1", "C2"])):
        p = make(tmp_path, body + f'(segment (start {x} {y}) (end {x} {y - 1}) (width 0.2) (layer "F.Cu") (net "A") {lock})\n')
        assert NG.export(p, str(tmp_path / "i.txt"), cfg(move=["C*"]))["movable"] == free


@needs_cxx
def test_a_part_that_blocks_every_path_is_moved(tmp_path):
    """A strip board with a through-hole part across it: no path for A until C1 moves."""
    def tht(num, dy, net):
        return f'(pad "{num}" thru_hole circle (at 0 {dy}) (size 1.4 1.4) (drill 0.8) (layers "*.Cu") (net "{net}"))'
    body = PG.two("R1", 2, 1.5, "A", "", court=COURT) + PG.two("R2", 12, 1.5, "A", "", court=COURT)
    body += PG.fp("C1", 7, 1.5, [tht("1", -0.72, "X"), tht("2", 0.72, "Y")], court=(-0.75, -1.45, 0.75, 1.45))
    p = make(tmp_path, body, size=(0, 0, 14, 5))
    r, out = run(p, tmp_path, cfg(move=["C1"], move_s=10))
    assert r["status"] == "ran" and opens(out) == 0


@needs_cxx
def test_polish_brings_a_support_part_to_its_pin_and_stays_legal(tmp_path):
    body = PG.ic("U1", 3, 5, ["VDD", "GND", "A", "B"], court=(-2.6, -1, 2.6, 1)) + PG.two("C1", 12, 2, "VDD", "GND", court=COURT)
    p = make(tmp_path, body)
    near = [["C1.1", "U1.1", 1.0, 2.0]]

    def dist(path):
        f = {x.GetReference(): x for x in pcbnew.LoadBoard(path).GetFootprints()}
        a, b = f["C1"].FindPadByNumber("1").GetPosition(), f["U1"].FindPadByNumber("1").GetPosition()
        return math.hypot(a.x - b.x, a.y - b.y) / 1e6
    r, out = run(p, tmp_path, cfg(move=["C1"], near=near, move_s=5, polish_s=5))
    assert r["status"] == "ran" and opens(out) == 0
    assert dist(p) > 9 and dist(out) < 3


@needs_cxx
def test_stitching_ties_the_pours_and_respects_a_no_via_area(tmp_path):
    p = make(tmp_path, PG.two("R1", 3, 5, "GND", "A", court=COURT) + PG.two("R2", 11, 5, "GND", "A", court=COURT))
    b = pcbnew.LoadBoard(p)
    for layer in (pcbnew.F_Cu, pcbnew.B_Cu):
        z = pcbnew.ZONE(b)
        z.SetLayer(layer)
        z.SetNet(b.GetNetsByName()["GND"])
        z.Outline().NewOutline()
        for x, y in ((0.5, 0.5), (13.5, 0.5), (13.5, 9.5), (0.5, 9.5)):
            z.Outline().Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        b.Add(z)
    b.Save(p)
    area = {"rect": [5.0, 0.0, 8.0, 10.0], "no_vias": True}
    r, out = run(p, tmp_path, cfg(stitch=[["GND", 2.0]], area=[area]))
    assert r["status"] == "ran" and r["stitched"] >= 4 and opens(out) == 0
    xs = [t.GetPosition().x / 1e6 for t in pcbnew.LoadBoard(out).GetTracks() if t.Type() == pcbnew.PCB_VIA_T]
    assert len(xs) >= 4 and not any(5.0 <= x <= 8.0 for x in xs)
    b = pcbnew.LoadBoard(out)                                     # vias that are already there and locked count: none beside their holes, none nearer than the pitch
    for t in b.GetTracks():
        t.SetLocked(True)
    b.Save(p)
    r, out = run(p, tmp_path, cfg(stitch=[["GND", 1.2]], area=[area]))
    v = [(t.GetPosition().x / 1e6, t.GetPosition().y / 1e6) for t in pcbnew.LoadBoard(out).GetTracks() if t.Type() == pcbnew.PCB_VIA_T]
    assert r["status"] == "ran" and len(v) > len(xs) and min(math.dist(i, j) for i in v for j in v if i != j) >= 1.19


def test_the_whole_board_rung_goes_first_and_once_per_round():
    """17 single-net groups went to the net-by-net router before the whole-board rung was reached (flex ring board, 2026-12-21)"""
    from fluxplace import closeexec as CX
    units = [{"key": "a", "kind": "open-gap", "prio": (0, 0, 0), "rungs": ["joingaps", "krt"]},
             {"key": "b", "kind": "open-free", "prio": (0, 1, 0), "rungs": ["krt", "negotiate"]},
             {"key": "c", "kind": "open-gap", "prio": (0, 0, 1), "rungs": ["negotiate", "krt"]}]
    u, r = CX.next_task(units, set(), {})
    assert (u["key"], r) == ("c", "negotiate")
    seen, done = [], {("c", "negotiate")}
    while (t := CX.next_task(units, done, {})) is not None:
        done.add((t[0]["key"], t[1]))
        seen.append(t[1])
    assert "negotiate" not in seen and len(seen) == 4
    assert CX.next_task(units[:1], set(), {})[1] == "joingaps"       # not enabled: nothing changes


@needs_cxx
def test_a_solved_problem_is_not_searched_again(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path / "cache"))
    p = crossing(tmp_path)
    r, out = run(p, tmp_path, ON)
    assert r["status"] == "ran" and not r["reused"]
    monkeypatch.setattr(NG, "solve", lambda *a, **k: pytest.fail("searched again"))
    r, out = run(p, tmp_path, ON)
    assert r["reused"] and opens(out) == 0
    monkeypatch.setattr(NG, "solve", lambda *a, **k: 3)
    r, out = run(p, tmp_path, cfg(seed=2))                     # another seed is another search; its failure is not kept
    assert r["status"] == "conflicts left"


def test_the_same_board_drawn_in_another_order_is_the_same_problem(tmp_path):
    a, b = PG.two("R1", 3, 2, "A", "B", court=COURT), PG.two("R2", 3, 8, "B", "A", court=COURT)
    txt = []
    for i, body in enumerate((a + b, b + a)):
        d = tmp_path / str(i)
        d.mkdir()
        NG.export(make(d, body), str(d / "n.txt"), ON)
        txt.append(str(d / "n.txt"))
    assert NG.saved(txt[0], NG.config(ON)) == NG.saved(txt[1], NG.config(ON))
