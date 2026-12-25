"""The placer's step in the flow (fastplace.stage_step, place) on synthetic boards: the old placement stays unless the flow's own
score and rules prefer the new one, a lack of room is said and nothing is written, a routed board is left alone."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import cli
import pcbgen as g
from fluxplace import fastplace as F, routediag as RD
from fastkit import broken, circuit, cons_of, needs_rust, one_engine, quad   # noqa: F401  (one_engine: a fixture)


@needs_rust
def test_no_room_is_reported_and_not_written(tmp_path, capsys):
    body = "".join(quad(f"U{k + 1}", 4, 3 + 9 * k, [f"N{j}" for j in range(8)]) for k in range(2))
    p = g.board(tmp_path, body, outline=(0, 0, 8, 20))
    cons = cons_of(keepout=[{"rect": [0, 4.5, 8, 20], "side": "both", "name": "taken"}])
    txt = open(p).read()
    rec = F.stage_step(p, cons)
    assert rec["status"] == "no room" and rec["moved"] == 0 and open(p).read() == txt
    assert "no room" in capsys.readouterr().out


@needs_rust
def test_a_limit_nobody_can_meet_is_not_a_lack_of_room(tmp_path):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    rec = F.stage_step(p, cons_of(intent={"away": [{"name": "a", "a": ["U2"], "b": ["U3"], "min_mm": 200.0, "hard": True}]}))
    assert rec["status"] == "placed", rec["line"]


@needs_rust
def test_the_old_placement_stays_when_the_score_is_no_better(tmp_path, monkeypatch):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    txt = open(p).read()
    real = F.grade
    monkeypatch.setattr(F, "grade", lambda B, c, s=None, quick=False: dict(real(B, c, s, quick), score=7.0))
    rec = F.stage_step(p, cons_of())
    assert rec["status"] == "kept the old placement" and "PLAN_SCORE" in rec["why"] and open(p).read() == txt
    monkeypatch.setattr(F, "grade", real)
    rec = F.stage_step(p, cons_of(), check=lambda path: 0 if path == p else 2)          # the stage's own fan-out test has the last word
    assert "fan-out blocks 2" in rec["why"] and open(p).read() == txt


@needs_rust
def test_the_smallest_outline_is_reported_and_the_outline_stays(tmp_path):
    p = g.board(tmp_path, circuit(20, locked=False), outline=(0, 0, 50, 40))
    rec = F.stage_step(p, cons_of(fast={"smallest": True, "seconds": 1}))
    w, h = rec["smallest_mm"]
    assert 0 < w * h < 0.5 * 50 * 40 and "outline not changed" in rec["line"]
    assert RD.load(p)["bbox"] == (0, 0, 50, 40)


@needs_rust
def test_a_routed_board_is_left_alone(tmp_path):
    seg = '(segment (start 1 1) (end 5 1) (width 0.2) (layer "F.Cu") (net "A0"))\n'
    p = g.board(tmp_path, circuit(12) + seg, outline=(0, 0, 50, 40))
    assert F.stage_step(p, cons_of())["status"] == "not applicable"


@needs_rust
def test_place_runs_it_after_the_old_placer(tmp_path, capsys):
    p = g.board(tmp_path, circuit(20), outline=(0, 0, 50, 40))
    c = tmp_path / "c.toml"
    c.write_text("[flow.fastplace]\nenable = true\nseconds = 1\nstarts = 4\nthreads = 4\n")
    out = str(tmp_path / "out.kicad_pcb")
    cli.main(["place", "--board", p, "--strategy", "routable", "--constraints", str(c), "--out", out])
    assert "fastplace: " in capsys.readouterr().out and os.path.exists(str(tmp_path / "out.fastplace.json"))
    assert not broken(RD.load(out), {})


@needs_rust
def test_floorplan_runs_it_with_its_own_checks(tmp_path, monkeypatch, capsys):
    from test_floorplan import _fake_stage
    board, c, out = _fake_stage(monkeypatch, tmp_path, extra="[flow.fastplace]\nenable = true\nseconds = 1\nstarts = 2\nthreads = 2\n")
    given, real = {}, F.stage_step
    monkeypatch.setattr(F, "stage_step", lambda *a, **k: given.update(k) or real(*a, **k))
    cli.main(["floorplan", board, "--out", out, "--constraints", c, "--assume-defaults"])
    assert callable(given["check"]) and callable(given["refuse"]) and callable(given["fixed"])
    rec = json.load(open(out[:-len(".kicad_pcb")] + ".fastplace.json"))
    assert "fastplace: " in capsys.readouterr().out and rec["status"] in ("placed", "kept the old placement"), rec
    assert not F.worse(rec["after"], rec["before"])
