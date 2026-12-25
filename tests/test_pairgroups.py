"""pairgroups: differential pairs laid group by group by the whole-board engine, the best of several starts kept."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import pcbgen as PG
from fluxplace import pairgroups as GR, pairs as PR
from test_autoroute import cons, make, needs_cli, needs_rust, rules


def test_the_named_groups_come_first_then_the_part_with_the_most_pairs():
    ps = [("A_N", "A_P"), ("B_N", "B_P"), ("C_N", "C_P"), ("D_N", "D_P")]
    parts = {ps[0]: {"U1", "J1"}, ps[1]: {"U1", "J1"}, ps[2]: {"U1", "J2"}, ps[3]: {"U3", "J2"}}
    assert GR.groups(ps, parts) == [ps[:3], [ps[3]]]
    assert GR.groups(ps, parts, [["D_"], ["C_", "NONE"]])[:2] == [[ps[3]], [ps[2]]]
    assert sorted(p for g in GR.groups(ps, parts) for p in g) == ps
    many = [(f"X{i:02d}_N", f"X{i:02d}_P") for i in range(30)]
    assert max(len(g) for g in GR.groups(many, {p: {"U1"} for p in many})) == GR.GROUP_MAX


def test_a_pair_over_its_limit_counts_before_uneven_legs_and_an_unmeasured_one_is_never_good():
    ok = {"status": "complete", "skew": 0.1, "limit": 1.0}
    uneven, over, blind = dict(ok, status="mismatch"), {"status": "mismatch", "skew": 2.0, "limit": 1.0}, {"status": "unknown"}
    assert GR.score({1: ok}) < GR.score({1: uneven}) < GR.score({1: over}) and GR.score({1: blind})[0] == 1


def test_off_without_the_engine():
    assert not GR.on({}) and not GR.on({"flow": {"pairs": {"engine": "native"}}})
    assert GR.on({"flow": {"pairs": {"engine": "native"}, "autoroute": {"enable": True}}})


def board(tmp_path):
    body = "".join(PG.two(a, x, y, "D%d_P" % i, "D%d_N" % i) for i, y in ((1, 3), (2, 9)) for a, x in (("R%d" % i, 3), ("R%d" % (i + 4), 17)))
    return rules(make(tmp_path, body, (20, 12), layers=2))


@needs_rust
@needs_cli
def test_the_pairs_are_laid_locked_and_reported(tmp_path, monkeypatch):
    pcbnew = pytest.importorskip("pcbnew")
    c, out = cons(), str(tmp_path / "out.kicad_pcb")
    c["flow"]["pairs"] = {"engine": "native", "starts": 2, "at_once": 2, "seconds": 20, "threads": 1}
    src = os.path.basename(board(tmp_path))
    monkeypatch.chdir(tmp_path)                                    # the starts run in another folder: relative names must hold
    rep = PR.run(src, c, None, "out.kicad_pcb")
    assert rep["engine"] == "native" and rep["total"] == 2 and rep["complete"] == 2, rep
    b = pcbnew.LoadBoard(out)
    assert {t.GetNetname() for t in b.GetTracks()} == {"D1_P", "D1_N", "D2_P", "D2_N"} and all(t.IsLocked() for t in b.GetTracks())
    json.dumps(rep)
    assert PR.format_text(rep).startswith("pairs: PAIRS_OK - 2/2")


@needs_rust
def test_a_group_without_a_clean_lay_is_reported_open(tmp_path, monkeypatch):
    c, out = cons(), str(tmp_path / "out.kicad_pcb")
    c["flow"]["pairs"] = {"engine": "native"}
    monkeypatch.setattr(GR, "_starts", lambda *a: None)
    rep = PR.run(board(tmp_path), c, None, out)
    assert rep["verdict"] == "PAIRS_INCOMPLETE" and rep["complete"] == 0 and "PAIR_NOT_LAID D1_N/D1_P" in PR.format_text(rep)


@needs_rust
def test_the_engine_steps_back_as_far_as_asked(tmp_path, monkeypatch):
    from fluxplace import autoroute as AR, scoperoute as SR
    asked = []
    popen = AR.subprocess.Popen
    monkeypatch.setattr(AR.os, "nice", asked.append)
    monkeypatch.setattr(AR.subprocess, "Popen", lambda *a, preexec_fn=None, **k: (preexec_fn and preexec_fn(), popen(*a, **k))[1])
    c = cons()
    SR.lay(board(tmp_path), c, nets={"D1_P"})
    c["flow"]["autoroute"]["nice"] = 5
    SR.lay(board(tmp_path), c, nets={"D1_P"})
    assert asked[0] == 19 and asked[-1] == 5
