"""Held parts and keep-outs that belong to a part in the native placer (fluxplace/fastplace.py, native/fastplace.rs), on synthetic
boards: a part with a `[lock.at]` row stands on it before anything is searched or judged, a part that owns a keep-out is counted
like any other where it stands in someone else's, and a keep-out under a part that may move goes with it."""
import math
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import budget as BG, fastplace as F, placejudge as TN, routediag as RD
from fastkit import broken, chip, circuit, cons_of, needs_pcbnew, needs_rust, one_engine, planned   # noqa: F401  (one_engine: a fixture)

REPAIR = {"seconds": 0, "threads": 1, "tidy": False}
STRIP = [{"rect": [0, 0, 10, 20], "side": "both", "name": "strip"}]
UNDER = {"keepout": {"coil": {"under": "L1", "margin_mm": 0.5, "layers": "all"}}}


def area(name, x, y, h=3.2):
    return (f'(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (name "{name}") (hatch edge 0.5) (keepout (tracks not_allowed) (vias not_allowed) '
            f'(pads allowed) (copperpour not_allowed) (footprints allowed)) (polygon (pts (xy {x - h} {y - h}) (xy {x + h} {y - h}) (xy {x + h} {y + h}) (xy {x - h} {y + h}))))')


def coil(ref, x, y, own=None):
    """A large two-pad part; `own`: the name of a rule area of its footprint that covers its courtyard on both faces."""
    s = g.fp(ref, x, y, [g.pad("1", -2.2, 0, "SW", 1.2, 3.0), g.pad("2", 2.2, 0, "OUT", 1.2, 3.0)], name="L_6x6", court=(-3.2, -3.2, 3.2, 3.2))
    return s.replace(")\n", f" {area(own, x, y)})\n", 1) if own else s


def small(n=8):
    return "".join(chip(f"R{k}", 20 + 2.5 * (k % 4), 5 + 3 * (k // 4), "OUT" if k % 2 else "SW", f"N{k}") for k in range(n))


def gaps(B, cons):
    return [r["verdict"] for r in BG.separation_rows(B, cons)]


@needs_rust
def test_a_part_that_owns_a_keep_out_is_counted_where_it_stands_in_another(tmp_path):
    """A coil with a keep-out under it stands in a keep-out of the board.  It is no exception for owning one: the engine's total counts
    it (where no legal seat exists the result says so), and the repair alone moves it out."""
    B = RD.load(g.board(tmp_path, coil("L1", 6, 10) + small(), outline=(0, 0, 32, 20)))
    cons = cons_of(fast=REPAIR, keepout=STRIP, placement=UNDER)
    assert "L1" not in F.held_parts(B, cons) and broken(B, cons) == {"forbidden": ["L1 in strip"]}
    text, refs = F.export(B, cons)
    assert sum(ln.startswith(f"FORBID {refs.index('L1')} ") for ln in text.splitlines()) == 1
    for kind in (0, 1, 2, 3):                                          # the board as drawn, warm, scattered, spring
        (s,) = planned(B, cons, tmp_path, [kind], tag=f"out{kind}")
        N = F.moved_board(B, F.poses(B, s["at"]))
        assert s["hard"] == 0 and not broken(N, cons) and N["parts"]["L1"]["court"][0] >= 10 - 1e-3, kind
    wide = dict(cons, keepout=[dict(STRIP[0], rect=[0, 0, 27, 20])])    # 5 mm are left: the small parts fit there, the coil does not
    for kind in (0, 3):
        (s,) = planned(B, wide, tmp_path, [kind], tag=f"in{kind}")
        N = F.moved_board(B, F.poses(B, s["at"]))
        bad = broken(N, wide)                                         # in the keep-out or over the edge: counted either way, and only the coil
        assert s["hard"] > 0 and bad and all(k in ("forbidden", "outside") and [v.split()[0] for v in w] == ["L1"] for k, w in bad.items()), (kind, bad)


@needs_rust
def test_a_keep_out_under_a_part_that_moves_goes_with_it(tmp_path):
    """The small parts must keep a distance to the keep-out under the coil, and the coil may move.  The distance is kept to the coil
    where it ends, not to where it was drawn: every start is legal and the separation holds on its board."""
    B = RD.load(g.board(tmp_path, coil("L1", 6, 10) + small(), outline=(0, 0, 32, 20)))
    sep = [{"a": ["R*"], "b": ["keepout:coil"], "min_mm": 2.5}]
    for name, strip in (("free", []), ("strip", STRIP)):
        cons = cons_of(fast=REPAIR, keepout=strip, placement=UNDER, separation=sep)
        text, refs = F.export(B, cons)
        rooms = [ln.split() for ln in text.splitlines() if ln.startswith("ROOM ")]
        assert len(rooms) == 1 and rooms[0][1:4] == ["2.5000", "0.5000", "8"] and rooms[0][-2:] == ["1", str(refs.index("L1"))]
        assert not any(ln.startswith(f"FORBID {refs.index('R0')} ") and "strip" not in name for ln in text.splitlines())
        sols = F.solve(text, refs, F.config(cons), str(tmp_path), tag=name)[0]
        assert len(sols) == 4
        moved = 0
        for s in sols:
            N = F.moved_board(B, F.poses(B, s["at"]))
            assert s["hard"] == 0 and gaps(N, cons) == ["ok"] and not broken(N, cons), (name, s["start"])
            moved += N["parts"]["L1"]["pos"] != B["parts"]["L1"]["pos"]
        assert moved >= (4 if strip else 1), name                       # (the coil did move: the distance was not kept by standing still)
    held = cons_of(fast=REPAIR, placement=dict(UNDER, fixed=["L1"]), separation=sep)
    text, refs = F.export(B, held)                                     # a coil that is held: its keep-out is a rectangle, as before
    assert "ROOM " not in text and sum(ln.startswith(f"FORBID {refs.index('R0')} ") for ln in text.splitlines()) == 1


def test_a_held_part_in_a_keep_out_is_named_before_the_search(tmp_path, monkeypatch):
    """A part with a rule area of its own is held (its area would move with it).  When it stands in a keep-out of the board, or in the
    rule area of another part, the gate refuses every result: the step says so first, with the part and the place, and searches nothing.
    Its own area is no fault, and without the keep-out the step runs."""
    body = coil("L1", 6, 10, own="coil room") + coil("L2", 22, 10, own="choke room") + small(4)
    board = g.board(tmp_path, body, outline=(0, 0, 32, 20))
    B = RD.load(board)
    cons = cons_of(fast={"seconds": 0.2, "threads": 1})
    held = F.held_parts(B, cons)
    assert {"L1", "L2"} <= held and F.stuck(B, cons, held) == []
    cons = dict(cons, keepout=STRIP)
    assert F.stuck(B, cons, F.held_parts(B, cons)) == [{"ref": "L1", "fault": "stands in strip"}]
    assert F.grade(B, cons, quick=True)["rules"]["legality forbidden"] == 1          # the gate's count, which the statement explains
    ran = []
    monkeypatch.setattr(F, "solve", lambda *a, **k: ran.append(1))
    for run in (F.place, TN.run):
        rec = run(str(board), cons)
        assert rec["status"] == "kept the old placement" and rec["stuck"] == [{"ref": "L1", "fault": "stands in strip"}], rec
        assert "L1 stands in strip" in rec["why"] and not ran
    near = g.board(tmp_path, coil("L1", 16, 10, own="coil room") + coil("L2", 21, 10, own="choke room") + small(4), outline=(0, 0, 32, 20), name="near.kicad_pcb")
    N = RD.load(near)                                                  # each in the other's area: both are named
    assert [(b["ref"], b["fault"]) for b in F.stuck(N, cons, F.held_parts(N, cons))] == [("L1", "stands in choke room"), ("L2", "stands in coil room")]


def test_a_held_part_in_the_room_of_another_held_part_is_named_before_the_search(tmp_path, monkeypatch):
    """A coil has a room round it that other parts must keep a distance to; the room goes with the coil.  A part held with its edge inside
    that room, with the coil held too, breaks the distance in every result: the step names it first and searches nothing, for a part
    that is fixed and for one whose `[lock.at]` row is there (and that stands elsewhere in the board).  With the coil free, or the
    part, the search can keep the distance and the step runs; a distance that is not hard stops nothing."""
    body = coil("L1", 16, 10) + chip("R9", 20.4, 10, "SW", "N9") + small(4)
    board = g.board(tmp_path, body, outline=(0, 0, 32, 20))
    B = RD.load(board)
    sep = [{"name": "coil room", "a": ["R*"], "b": ["keepout:coil"], "min_mm": 1.0}]
    cons = lambda fixed, **kw: cons_of(fast={"seconds": 0.2, "threads": 1}, placement=dict(UNDER, fixed=fixed), separation=sep, **kw)   # noqa: E731
    fault = "stands 0 mm from keepout:coil (it goes with L1), which cannot move either: coil room asks 1 mm"
    both = cons(["L1", "R9"])
    assert F.stuck(B, both, F.held_parts(B, both)) == [{"ref": "R9", "fault": fault}] and gaps(B, both) == ["fail"]
    for free in (["L1"], ["R9"], []):
        assert F.stuck(B, cons(free), F.held_parts(B, cons(free))) == [], free
    soft = dict(both, separation=[dict(sep[0], hard=False)])
    assert F.stuck(B, soft, F.held_parts(B, soft)) == []
    ran = []
    monkeypatch.setattr(F, "solve", lambda *a, **k: ran.append(1))
    for run in (F.place, TN.run):
        rec = run(str(board), both)
        assert rec["status"] == "kept the old placement" and rec["stuck"] == [{"ref": "R9", "fault": fault}] and fault in rec["why"] and not ran, rec
    far = g.board(tmp_path, coil("L1", 16, 10) + chip("R9", 28, 16, "SW", "N9") + small(4), outline=(0, 0, 32, 20), name="far.kicad_pcb")
    row = cons(["L1"], lock={"at": {"R9": [20.4, 10.0]}})             # the row is in the room: the part is put there, then named
    rec = F.place(str(far), row)
    assert [b["ref"] for b in rec["seated"]] == ["R9"] and rec["stuck"] == [{"ref": "R9", "fault": fault}] and not ran, rec


def test_held_parts_that_no_placement_can_part_are_named_before_the_search(tmp_path, monkeypatch):
    """Two parts that are both held and stand nearer than a hard distance asks, a held part nearer to a keep-out of the board than
    one asks, and a held part outside the outline: nothing the search may move changes any of them, so each is named first, with
    what it is too near to, and nothing is searched.  With one of the two free the search can part them and nothing is said."""
    body = chip("Q1", 14, 10, "A", "B") + chip("Q2", 16.5, 10, "B", "C") + chip("Q3", 7.5, 4, "C", "D") + small(4)
    board = g.board(tmp_path, body, outline=(0, 0, 32, 20))
    B = RD.load(board)
    sep = [{"name": "apart", "a": ["Q1"], "b": ["Q2"], "min_mm": 3.0}, {"name": "edge room", "a": ["Q3"], "b": ["keepout:edge"], "min_mm": 2.0}]
    room = {"keepout": {"edge": {"rect": [0, 0, 6, 20], "layers": "all", "source": "test"}}}
    cons = lambda fixed, **kw: cons_of(fast={"seconds": 0.2, "threads": 1}, placement=dict(room, fixed=fixed), separation=sep, **kw)   # noqa: E731
    court = lambda r: B["parts"][r]["court"]                                                        # noqa: E731
    two = round(court("Q2")[0] - court("Q1")[2], 2)
    one = round(court("Q3")[0] - 6, 2)
    assert 0 < two < 3 and 0 < one < 2 and gaps(B, cons([])) == ["fail", "fail"]
    pair = [{"ref": "Q1", "fault": f"stands {two:g} mm from Q2, which cannot move either: apart asks 3 mm"},
            {"ref": "Q2", "fault": f"stands {two:g} mm from Q1, which cannot move either: apart asks 3 mm"}]
    edge = [{"ref": "Q3", "fault": f"stands {one:g} mm from keepout:edge, which cannot move either: edge room asks 2 mm"}]
    stuck = lambda c: F.stuck(B, c, F.held_parts(B, c))                                             # noqa: E731
    assert stuck(cons(["Q1", "Q2"])) == pair and stuck(cons(["Q3"])) == edge and stuck(cons(["Q1", "Q2", "Q3"])) == pair + edge
    assert stuck(cons(["Q1"])) == stuck(cons(["Q2"])) == stuck(cons([])) == []
    soft = dict(cons(["Q1", "Q2", "Q3"]), separation=[dict(e, hard=False) for e in sep])
    assert stuck(soft) == []
    ran = []
    monkeypatch.setattr(F, "solve", lambda *a, **k: ran.append(1))
    for run in (F.place, TN.run):
        rec = run(str(board), cons(["Q1", "Q2", "Q3"]))
        assert rec["status"] == "kept the old placement" and rec["stuck"] == pair + edge and edge[0]["fault"] in rec["why"] and not ran, rec
    out = g.board(tmp_path, chip("Q1", 31.8, 10, "A", "B") + small(4), outline=(0, 0, 32, 20), name="out.kicad_pcb")
    O, held = RD.load(out), cons_of(fast={"seconds": 0.2, "threads": 1}, placement={"fixed": ["Q1"]})
    assert F.stuck(O, held, F.held_parts(O, held)) == [{"ref": "Q1", "fault": "stands outside the outline"}]
    assert F.stuck(O, cons_of(), F.held_parts(O, cons_of())) == []
    rec = F.place(str(out), held)
    assert rec["status"] == "kept the old placement" and "Q1 stands outside the outline" in rec["why"] and not ran, rec


def lock_board(tmp_path):
    """Four chips with a capacitor each and their resistors, none held; U2 gets a row elsewhere, at another angle, on the other face."""
    board = g.four_layers(g.board(tmp_path, circuit(20, locked=False), outline=(0, 0, 50, 40)))       # (a file KiCad reads: it does the flip)
    B = RD.load(board)
    p = B["parts"]["U2"]
    row = [25.0, 20.0, "B", (p["angle"] + 90) % 360]
    assert math.hypot(row[0] - p["pos"][0], row[1] - p["pos"][1]) > 8 and p["side"] == "F.Cu"
    return board, B, row


def same_file(a, b):
    return open(a, "rb").read() == open(b, "rb").read()


def on_row(part, row):
    return (abs(part["pos"][0] - row[0]) < 1e-3 and abs(part["pos"][1] - row[1]) < 1e-3 and part["side"][0] == row[2]
            and abs((part["angle"] - row[3] + 180) % 360 - 180) < 1e-3)


@needs_rust
@needs_pcbnew
def test_a_locked_part_is_on_its_row_before_any_start(tmp_path, monkeypatch, capsys):
    """A board from an older layout: the part with a `[lock.at]` row stands elsewhere, at another angle, on the other face.  The step
    puts it on its row first and names it; the engine's input (one for the start from the board, the warm starts and the others) has it
    held there, the board before the search is judged with it there, and the capacitor that belongs to it ends at its pin on the row."""
    board, B, row = lock_board(tmp_path)
    cons = cons_of(fast={"seconds": 0.5}, lock={"at": {"U2": row}}, placement={"side": {"flip_cost": 0.5}})
    assert F.seats(B, cons) == {"U2": (row[0], row[1], row[3], True)}
    texts, solve = [], F.solve

    def spy(text, refs, *a, **k):
        texts.append((text, refs))
        return solve(text, refs, *a, **k)
    monkeypatch.setattr(F, "solve", spy)
    was = dict(B["parts"]["U2"])
    rec = F.stage_step(str(board), cons)
    said = capsys.readouterr().out
    assert rec["seated"] == [{"ref": "U2", "from": [*was["pos"], was["angle"] % 360, "F"], "to": [row[0], row[1], row[3], "B"]}]
    assert "[lock.at] moved back U2" in said and rec["line"].endswith("moved back to the [lock.at] row first: U2")
    (text, refs), = texts
    parts = [ln.split() for ln in text.splitlines() if ln.startswith("PART ")]
    u2 = parts[refs.index("U2")]
    assert u2[1] == "1" and [float(u2[3]), float(u2[4])] == row[:2] and u2[-2] == "2"        # held, on the row, on the back
    assert sum(ln.startswith("START ") for ln in text.splitlines()) in (0, 4) and rec["before"]["rules"].get("decoupling beyond its limit", 0) >= 1
    N = RD.load(board)
    shutil.copyfile(board, tmp_path / "kept.kicad_pcb")
    assert on_row(N["parts"]["U2"], row) and rec["status"] == "placed" and "U2" not in rec["flipped"], rec["line"]
    cap, pin = N["parts"]["C2"]["pads"], [q for q in N["parts"]["U2"]["pads"] if q["net"] == "VDD"]
    assert min(math.hypot(c["x"] - q["x"], c["y"] - q["y"]) for c in cap for q in pin) < 3.0
    assert not rec["after"]["rules"].get("decoupling beyond its limit") and F.seats(N, cons) == {}
    said = []                                                          # on its row already: nothing is moved back, nothing is said
    assert F.seated(str(board), N, cons, None, said.append)[1] == [] and not said and same_file(board, tmp_path / "kept.kicad_pcb")


@needs_pcbnew
def test_a_locked_part_is_on_its_row_when_the_step_then_places_nothing(tmp_path):
    """The row holds whatever the step does next: with every other part held nothing may move, and the board still has the locked
    part on its row, by the plain step and by the tournament; both name it."""
    for k, run in enumerate((F.place, TN.run)):
        d = tmp_path / str(k)
        d.mkdir()
        board, B, row = lock_board(d)
        cons = cons_of(lock={"at": {"U2": row}}, placement={"fixed": sorted(B["parts"])})
        rec = run(str(board), cons)
        assert rec["status"] == "not applicable" and rec["why"] == "no part may move" and [b["ref"] for b in rec["seated"]] == ["U2"], rec
        N = RD.load(board)
        assert on_row(N["parts"]["U2"], row)
        assert all(N["parts"][r]["pos"] == p["pos"] for r, p in B["parts"].items() if r != "U2")
