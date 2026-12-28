"""The copies grades() makes of the process (fluxplace/fastplace.py) with a declared heavy supply and the real supply planner: what
the checks need of the board file is read before the fork.  Synthetic boards only."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import supplyboards as SB
from fluxplace import fastplace as F, routediag as RD, supplyplan as SP
from fastkit import needs_pcbnew


@needs_pcbnew
def test_the_copies_that_judge_candidates_read_no_board_with_a_heavy_supply(tmp_path, monkeypatch):
    """A board with a declared 12 A supply: its terminals are the supply planner's, and that planner reads the board with KiCad's
    library.  A forked copy of a process that has used that library hangs in it: every copy sat out its whole wait, per candidate,
    and the candidates were then judged one after the other.  The terminals are read once, before the fork: the copies answer,
    all of them, well inside the wait, with the answers of one after the other; and a copy that would load a board ends at once."""
    board, cons = SB.two_parts(tmp_path, 12.0)
    B = RD.load(str(board))
    read = []
    monkeypatch.setattr(SP, "terminals", lambda *a, real=SP.terminals, **k: read.append(1) or real(*a, **k))
    assert F.grade(B, cons)["rules"] is not None and len(read) == 1    # the process has used the library now; one read for all its checks
    assert [(w["net"], w["a"], w["b"], w["amps"]) for w in F.ways(B, cons)] == [("VP", "U1", "U2", 12.0)]
    (x, y), ang = B["parts"]["U2"]["pos"], B["parts"]["U2"].get("angle", 0.0)
    moves = [{"U2": (x + dx, y, ang, False)} for dx in (0.0, -1.0, -2.0, 1.0)]
    one = [F.grade(F.moved_board(B, m), cons) for m in moves]
    monkeypatch.setattr(F, "GRADE_WAIT", (20.0, 2.0))
    del read[:]
    t0 = time.time()
    told = []
    got = F.grades(B, cons, None, moves, workers=3, log=told.append)
    took = time.time() - t0
    assert got == one and F.GRADED == {"copies": 4, "here": 0} and len(read) == 1, (F.GRADED, read)
    assert took < 15.0, f"{took:.0f} s: the copies sat out their wait"
    assert F._ENDS is None and F._COPY is False and told == []         # nothing is held after the call, and nothing to say

    def loads(M, cons):                                                # a check that loads the board in a copy: ended, and its share done here
        import pcbnew
        pcbnew.LoadBoard(M["file"])
        return []
    monkeypatch.setattr(F, "narrowed", loads)
    t0 = time.time()
    again = F.grades(B, cons, None, moves, workers=3, log=told.append)
    assert again == one and F.GRADED == {"copies": 0, "here": 4} and time.time() - t0 < 15.0, F.GRADED
    # judged one after the other is the same answer in the time of one core: the log says so, it is not only a number in the module
    assert len(told) == 1 and "the 3 copies that judge placements gave 0 of 4 answers" in told[0] and "one after the other" in told[0], told
    assert F.grades(B, cons, None, moves[:1], workers=3, log=told.append) == one[:1] and len(told) == 1   # no copies asked: nothing missing
