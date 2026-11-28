"""procs.isolated: board-reading steps of a long-lived process run in a fresh interpreter, so what pcbnew never frees dies with it
(resume-6: the close supervisor reached 10.8 GB after 15 attempts and the host OOM-killed it)."""
import os
import time

import pytest

from fluxplace import gaps, procs

_HOLD = []


def _grow(mb):
    _HOLD.append(bytearray(mb * 1048576))
    return {"pid": os.getpid(), "held": len(_HOLD), "mb": mb, "nested": procs.isolated(_pid)}


def _pid():
    return os.getpid()


class Refill(Exception):
    pass


def _boom(kind):
    if kind == "typed":
        raise Refill("refill failed: x")

    class Local(Exception):
        pass
    raise Local("inner words")


def _die(how):
    if how == "exit":
        os._exit(9)
    os.kill(os.getpid(), 9)


def _live():
    return len(procs._LIVE)


def _runaway():
    hold = []
    while True:
        hold.append(bytearray(50 * 1048576))
        time.sleep(0.05)


for _f in (_grow, _pid, _boom, _die, _live, _runaway):
    _f._isolate = True


def _rss_mb():
    with open("/proc/self/statm") as fh:
        return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576.0


def test_result_comes_back_and_the_memory_does_not():
    r0 = _rss_mb()
    for _ in range(3):
        r = procs.isolated(_grow, 200)
        assert r["pid"] != os.getpid() and r["held"] == 1 and r["mb"] == 200
        assert r["nested"] == r["pid"]                  # no child of a child
    assert not _HOLD and _rss_mb() - r0 < 100           # 600 MB were held; in-process they would all still be


def test_a_closure_or_test_double_runs_in_process(monkeypatch):
    assert procs.isolated(lambda: os.getpid()) == os.getpid()
    from fluxplace import versions
    monkeypatch.setattr(versions, "copper_fingerprint", lambda path: "patched")
    assert gaps._fingerprint("x.kicad_pcb") == "patched"                 # a patched name is seen, never bypassed by a child


def test_exception_keeps_its_type():
    with pytest.raises(Refill, match="refill failed"):
        procs.isolated(_boom, "typed")
    with pytest.raises(RuntimeError, match="inner words"):              # does not pickle: the child's traceback
        procs.isolated(_boom, "local")


def test_dead_child_is_an_error_not_a_hang():
    for how in ("exit", "kill"):
        with pytest.raises(procs.IsolatedDied):
            procs.isolated(_die, how)


def test_child_owns_none_of_the_parents_children():
    p = procs.popen(["sleep", "30"])
    try:
        assert procs.isolated(_live) == 0 and p.poll() is None
    finally:
        procs._reap_proc(p, 0.5)


def test_memory_cap_ends_the_child():
    t0 = time.time()
    with pytest.raises(procs.MemoryExceeded):
        procs.isolated(_runaway, mem_cap_mb=300)
    assert time.time() - t0 < 20


def test_no_isolate_switch(monkeypatch):
    monkeypatch.setenv("FLUXPLACE_NO_ISOLATE", "1")
    assert procs.isolated(_pid) == os.getpid()


def test_gaps_board_readers_load_outside_the_caller(monkeypatch, tmp_path):
    """Every pcbnew load the close supervisor's own steps make (rows, zone nets, fingerprint, power review, pair audit) happens
    in a child: a load in the calling process fails this test."""
    import pcbnew
    me, real = os.getpid(), pcbnew.LoadBoard

    def load(*a, **k):
        assert os.getpid() != me, "pcbnew.LoadBoard in the supervisor process"
        return real(*a, **k)
    monkeypatch.setattr(pcbnew, "LoadBoard", load)
    monkeypatch.setattr(procs, "mem_available_mb", lambda: 64000.0)
    b = pcbnew.NewBoard(str(tmp_path / "b.kicad_pcb"))
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pcbnew.VECTOR2I(pcbnew.FromMM(10), pcbnew.FromMM(10)))
    t.SetEnd(pcbnew.VECTOR2I(pcbnew.FromMM(20), pcbnew.FromMM(10)))
    t.SetLayer(pcbnew.F_Cu)
    b.Add(t)
    path = str(tmp_path / "b.kicad_pcb")
    pcbnew.SaveBoard(path, b)
    gaps._ROWS.clear()
    gaps._ZONES.clear()
    rows = gaps._board_rows(path)
    assert len(rows["tracks"]) == 1 and gaps._board_rows(path) is rows          # cached in the caller
    assert gaps._zones_of(path, "fp-x") == set()
    assert len(gaps._fingerprint(path)) == 40
    assert gaps._blocker_items(path, [{"nets": [], "at": [15.0, 10.0]}], (), 2.0) == set()
    rows_out, failed = gaps.review_gaps(path, {})                           # power review + pair audit
    assert isinstance(rows_out, list)
