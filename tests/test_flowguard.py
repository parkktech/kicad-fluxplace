"""custody.py, startcard.py, agenthook.py: an agent stays on the flow."""
import json
import os
import re
import subprocess
import sys

import planboards as g
import pytest

from fluxplace import agenthook as AH
from fluxplace import custody as CST
from fluxplace import startcard as SC

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def board(tmp_path, name="b.kicad_pcb", x=20, seg=""):
    return g.write(tmp_path, g.fp("R1", x, 20, [g.pad("1", -1, 0, "A"), g.pad("2", 1, 0, "B")]) + g.fp("R2", 60, 20, [g.pad("1", -1, 0, "A"), g.pad("2", 1, 0, "C")]) + seg, name)


SEG = '(segment (start 21 20) (end 30 20) (width 0.2) (layer "F.Cu") (net "A"))\n'


@pytest.fixture
def on(monkeypatch, tmp_path):
    monkeypatch.setenv("FLUXPLACE_CUSTODY", "1")
    (tmp_path / ".fluxplace").mkdir()
    (tmp_path / ".fluxplace" / CST.FILE).write_text("")
    return tmp_path


def test_recorded_boards_pass_and_the_first_board_is_the_origin(on):
    b = board(on)
    assert CST.check(b, {}, "route") is None and CST.rows(str(on))[0][0]["cmd"] == "origin"
    c = board(on, "c.kicad_pcb", x=30)
    CST.record(c, "floorplan")
    assert CST.check(c, {}, "route") is None
    os.rename(c, on / "renamed.kicad_pcb")
    assert CST.check(str(on / "renamed.kicad_pcb"), {}, "route") is None


def test_a_part_moved_by_hand_stops_the_next_command_and_names_it(on):
    CST.record(board(on), "floorplan")
    m = CST.check(board(on, "h.kicad_pcb", x=25), {}, "route")
    assert "changed outside" in m and "1 part(s)" in m and "R1" in m and "fluxplace floorplan" in m and "b.kicad_pcb" in m and "copper is laid" not in m


def test_foreign_copper_stops_and_a_person_adopts_it(on):
    CST.record(board(on), "floorplan")
    h = board(on, "h.kicad_pcb", seg=SEG)
    m = CST.check(h, {}, "review")
    assert "1 item(s) added" in m and "copper is laid" in m and "parts are placed by" not in m
    key = re.search(r'"([0-9a-f]{16})" = ', m).group(1)
    assert CST.check(h, {"flow": {"adopt": {key: "J. Doe, tidied by hand"}}}, "review") is None
    assert CST.check(h, {}, "review") is None                                   # adopted once, on record
    assert CST.rows(str(on))[0][-1]["note"] == "J. Doe, tidied by hand"


def test_a_row_changed_by_hand_shows(on):
    CST.record(board(on), "floorplan")
    CST.record(board(on, "c.kicad_pcb", x=30), "route")
    p = on / ".fluxplace" / CST.FILE
    p.write_text(p.read_text().replace('"cmd": "floorplan"', '"cmd": "route"'))
    assert CST.rows(str(on))[1] == 1
    assert "row 1" in CST.check(str(on / "c.kicad_pcb"), {}, "review")


def test_the_cli_stops_with_exit_3_and_the_switches_work(on):
    CST.record(board(on), "floorplan")
    h = board(on, "h.kicad_pcb", x=25)
    run = lambda *x: subprocess.run([sys.executable, os.path.join(ROOT, "cli.py"), "plan-route", h, *x], capture_output=True, text=True, env=dict(os.environ, FLUXPLACE_CUSTODY="1"))   # noqa: E731
    r = run()
    assert r.returncode == 3 and "changed outside" in r.stdout
    (on / "c.toml").write_text('[flow]\ncustody = "warn"\n')
    r = run("--constraints", str(on / "c.toml"))
    assert r.returncode != 3 and "changed outside" in r.stdout


def test_every_command_the_texts_name_exists():
    sys.path.insert(0, ROOT)
    import cli
    from fluxplace import helpbrief as HB
    have = set(HB._subs(cli.build_parser()).choices)
    named = {c.strip() for _, c in SC.JOBS for c in c.split(",")} | set(CST.GATED)
    agents = open(os.path.join(ROOT, "AGENTS.md")).read().split("## Output rules")[0]
    named |= {w.split()[0] for w in re.findall(r"\| `([^|]*)\|", agents) for w in re.findall(r"^([a-z][a-z-]+)|`([a-z][a-z-]+)", w) for w in w if w}
    assert named - have == set()


def test_start_card_gives_state_and_next(tmp_path):
    assert "NEXT" not in SC.card(str(tmp_path)) and "JOBS" in SC.card(str(tmp_path))
    board(tmp_path)
    (tmp_path / "c.toml").write_text("[placement]\n")
    t = SC.card(str(tmp_path))
    assert "NEXT: fluxplace ready" in t and "c.toml" in t and len(t) < 2600
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "STOP.json").write_text(json.dumps({"stage": "pairs", "reason": "2 pairs open", "resume": "fluxplace pipeline b.kicad_pcb --workdir w"}))
    t = SC.card(str(tmp_path))
    assert "stopped at pairs: 2 pairs open" in t and "NEXT: fluxplace pipeline b.kicad_pcb --workdir w" in t
    from fluxplace import mcp_server as M
    assert "JOBS" in M._instructions()


MOVE = "import pcbnew\nb = pcbnew.LoadBoard('x.kicad_pcb')\nb.FindFootprintByReference('R1').SetPosition(p)\npcbnew.SaveBoard('x.kicad_pcb', b)\n"


@pytest.mark.parametrize("cmd,no", [
    ("python3 -c \"" + MOVE.replace('"', "'") + "\"", True),
    ("python3 - <<'E'\n" + MOVE + "E", True),
    ("/v/bin/python /opt/KRT/py_router/route.py in.kicad_pcb out.kicad_pcb", True),
    ("java -jar /opt/freerouting-2.5.0.jar -de a.dsn", True),
    ("sed -i 's/a/b/' x.kicad_pcb", True),
    ("cat y > x.kicad_pcb", True),
    ("fluxplace route x.kicad_pcb --out y.kicad_pcb", False),
    ("python3 /opt/fp/cli.py floorplan x.kicad_pcb --out y.kicad_pcb 2> log.txt", False),
    ("kicad-cli pcb drc x.kicad_pcb -o x.rpt", False),
    ("grep -c segment x.kicad_pcb", False),
    ("cp x.kicad_pcb y.kicad_pcb", False),
    ("python3 -c \"import pcbnew; print(len(pcbnew.LoadBoard('x.kicad_pcb').GetTracks()))\"", False),
])
def test_hook_refuses_home_made_work_and_lets_the_rest_through(tmp_path, cmd, no):
    ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(tmp_path)}
    assert bool(AH.judge(ev)) is no


def test_hook_reads_the_script_and_honours_the_allow_list(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    (tmp_path / "mine.py").write_text(MOVE)
    ev = {"tool_name": "Bash", "tool_input": {"command": "python3 mine.py"}, "cwd": str(tmp_path)}
    assert "fluxplace floorplan" in AH.judge(ev)
    (tmp_path / ".fluxplace").mkdir()
    (tmp_path / ".fluxplace" / "allowed-scripts").write_text("mine.py\n")
    assert AH.judge(ev) is None
    assert AH.judge({"tool_name": "Write", "tool_input": {"file_path": "/a/x.kicad_pcb"}, "cwd": str(tmp_path)})
    r = subprocess.run([sys.executable, "-P", AH.__file__], input="not json", capture_output=True, text=True)
    assert r.returncode == 0 and not r.stdout


def _small(tmp_path, name, x=20.0, net="A"):
    import planboards as g
    return g.write(tmp_path, g.fp("R1", x, 20, [g.pad("1", -1, 0, net), g.pad("2", 1, 0, "B")]) + g.fp("R2", 40, 20, [g.pad("1", -1, 0, net), g.pad("2", 1, 0, "B")]), name)


def test_two_boards_in_one_repository_have_an_origin_each(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CUSTODY", "1")
    (tmp_path / ".git").mkdir()
    a, b, moved = _small(tmp_path, "a.kicad_pcb"), _small(tmp_path, "b.kicad_pcb", net="C"), _small(tmp_path, "c.kicad_pcb", x=25)
    assert CST.check(a, {}, "review") is None and CST.check(b, {}, "review") is None
    assert "was changed outside" in CST.check(moved, {}, "review")
    assert "a.kicad_pcb" in CST.check(moved, {}, "review")


def _rec(a):
    import os
    os.environ["FLUXPLACE_CUSTODY"] = "1"
    for k in range(5):
        CST.record(a[0], f"cmd{a[1]}-{k}", root=a[2])


def test_parallel_writers_keep_one_chain(tmp_path, monkeypatch):
    import multiprocessing as mp
    monkeypatch.setenv("FLUXPLACE_CUSTODY", "1")
    b = _small(tmp_path, "a.kicad_pcb")
    with mp.get_context("spawn").Pool(4) as p:
        p.map(_rec, [(b, i, str(tmp_path)) for i in range(4)])
    r, bad = CST.rows(str(tmp_path))
    assert len(r) == 20 and bad is None
