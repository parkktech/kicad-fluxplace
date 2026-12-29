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
    monkeypatch.setattr(AR.subprocess, "Popen", lambda a, **k: (a[0] == "nice" and asked.append(int(a[2])), popen(a, **k))[1])
    c = cons()
    SR.lay(board(tmp_path), c, nets={"D1_P"})
    c["flow"]["autoroute"]["nice"] = 5
    SR.lay(board(tmp_path), c, nets={"D1_P"})
    assert asked[0] == 19 and asked[-1] == 5


def test_a_connection_left_no_way_counts_more_than_uneven_legs():
    even, uneven = {"status": "complete", "skew": 0.1, "limit": 1.0}, {"status": "mismatch", "skew": 0.9, "limit": 1.0}
    assert GR.score({1: uneven}) < GR.score({1: even}, ["XTAL"]) < GR.score({1: even}, ["XTAL", "GND U1.7"])
    over = {"status": "mismatch", "skew": 1.2, "limit": 1.0}
    assert GR.score({1: {"status": "open"}}) > GR.score({1: over}) > GR.score({1: even}, ["XTAL"]) and GR.score({1: over}) < GR.score({1: even}, list("ABCDE"))


def test_the_next_starts_lay_the_nets_that_were_left_no_way_along(monkeypatch, tmp_path):
    """The first batch shuts XTAL and a ground pin in: XTAL joins the next batch, a pin of a plane cannot, and later groups get it too."""
    import json
    seen = []

    class Done:
        returncode = 0

        def __init__(self, args, **_):
            with open(args[-1]) as f:
                job = json.load(f)
            seen.append(job["along"])
            shut = [] if job["along"] else ["GND U1.7", "XTAL"]
            with open(job["rec"], "w") as f:
                json.dump({"seed": job["seed"], "status": "ran", "shut": shut, "score": [0, len(shut), 0, 0.1]}, f)

        def wait(self):
            return 0
    monkeypatch.setattr(GR.subprocess, "Popen", Done)
    along = set()
    best = GR._starts("b", [("A_P", "A_N")], 1, {"starts": 6, "at_once": 2, "threads": 1}, {}, None, str(tmp_path), lambda m: None, along=along)
    assert seen == [[], [], ["XTAL"], ["XTAL"]] and best[:2] == ((0, 0, 0, 0.1), 3) and along == {"XTAL"}


def test_a_net_with_a_blank_in_its_name_is_carried_whole(monkeypatch, tmp_path):
    """The net was cut out of "NET REF.PIN" at the first blank: a net "Net A" ended the run with a KeyError."""
    from fluxplace import autoroute as AR, gaps as GP, pairaudit as PA, routediag as RT
    jobs = []
    monkeypatch.setattr(RT, "load", lambda b: {"pads": [{"net": n} for n in ("Net A", "Net A", "GND X")]})
    monkeypatch.setattr(AR, "walled_nets", lambda b, c, out=(), work=None: {"Net A": "Net A", "GND X U1.7": "GND X"}, raising=False)
    monkeypatch.setattr(AR, "walled", lambda b, c, out=(), work=None: {"Net A", "GND X U1.7"})
    monkeypatch.setattr(PA, "audit", lambda *a: {("P", "N"): {"status": "complete", "skew": 0.1, "limit": 1.0}})
    monkeypatch.setattr(GR, "_without", lambda *a: None)
    monkeypatch.setattr(GP, "_sidecars", lambda *a: None)
    monkeypatch.setattr(GR, "_run_jobs", lambda js: jobs.extend(js) or [])
    GR._room("b", [("P", "N")], {("P", "N"): True}, {"starts_room": 1, "rounds_room": 1}, {}, None, str(tmp_path), set(), lambda m: None)
    assert jobs and jobs[0]["whole"] == ["GND X", "Net A"]


@needs_rust
def test_pairs_laid_together_with_every_other_net_are_written_alone(tmp_path):
    """The common lay gives the board its pairs only, locked; the other nets keep a way and stay to be laid."""
    import pcbnew
    from fluxplace import autoroute as AR
    c, out = cons(), str(tmp_path / "out.kicad_pcb")
    c["flow"]["pairs"] = dict(engine="native", starts=2, at_once=2, seconds=20, threads=1, together=True, starts_together=1, seconds_together=20, vias=2)
    rep = PR.run(board(tmp_path), c, None, out)
    assert rep["complete"] == rep["total"] and rep["groups"][0]["group"] == "all at once" and rep["no_way"] == []
    own = {n for r in rep["pairs"] for n in r["pair"]}
    laid = list(pcbnew.LoadBoard(out).GetTracks())
    assert laid and all(t.IsLocked() and t.GetNetname() in own for t in laid)
    assert AR.walled(out, c) == set()


def test_a_cap_is_written_once_and_an_own_limit_stays(tmp_path):
    from fluxplace import autoroute as AR
    p = tmp_path / "in.txt"
    p.write_text("NET A S 0.15 0.12 0.0 B 0.25 2\nNET RF S 0.178 0.12 0.0 - 0.0 0 0 0 1 33\nNET C S 0.15 0.12 0.0 - 0.0 0\n")
    AR._capped(str(p), {"A": 4, "RF": 4})
    assert [ln.split()[9:] for ln in p.read_text().splitlines()] == [["0", "0", "4", "0"], ["0", "0", "1", "33"], []]
