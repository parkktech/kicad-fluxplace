"""The suite's own isolation (tests/guard): what it must refuse, in this process and in a Python child."""
import os
import shutil
import subprocess
import sys

import fxguard
import pytest

from fluxplace import decider as DC

HERE = os.path.dirname(os.path.abspath(__file__))


def seen(monkeypatch, tmp_path):
    """Violations go to a log of this test, so the suite's fixture does not fail it."""
    log = tmp_path / "v.txt"
    monkeypatch.setenv(fxguard.ENV_LOG, str(log))
    return lambda: log.read_text() if log.exists() else ""


def test_writes_outside_the_temp_directory_are_refused(tmp_path, monkeypatch):
    got = seen(monkeypatch, tmp_path)
    for act in (lambda: open(os.path.join(HERE, "x.tmp"), "w"), lambda: os.mkdir(os.path.join(HERE, "x")), lambda: os.remove(os.path.join(HERE, "nothing"))):
        with pytest.raises(PermissionError, match="test isolation"):
            act()
    assert got().count("\n") == 3
    assert DC._write(HERE, {"id": "q", "choice": "a", "by": "x"}) is None and "decisions.jsonl" in got()     # a swallowed write is still recorded


def test_temp_directory_is_free(tmp_path, monkeypatch):
    got = seen(monkeypatch, tmp_path)
    (tmp_path / "d" / "e").mkdir(parents=True)
    (tmp_path / "d" / "e" / "f").write_text("x")
    shutil.rmtree(tmp_path / "d")
    assert got() == ""


def test_python_children_are_covered(tmp_path, monkeypatch):
    got = seen(monkeypatch, tmp_path)
    r = subprocess.run([sys.executable, "-c", f"open({os.path.join(HERE, 'x.tmp')!r}, 'w')"], capture_output=True, text=True)
    assert r.returncode and "test isolation" in r.stderr and "x.tmp" in got()


def test_no_model_call_and_the_off_switch_is_honoured(tmp_path, monkeypatch):
    got = seen(monkeypatch, tmp_path)
    with pytest.raises(PermissionError):
        subprocess.run(["claude", "--version"])
    assert "model call" in got()
    fake = {"ai": {"decide_cmd": [sys.executable, "-c", "print('{}')"]}}
    monkeypatch.setenv("FLUXPLACE_AI", "0")
    assert DC.call_model("q", fake, "m") == (None, "offline (FLUXPLACE_AI=0 or FLUXPLACE_AI_OFFLINE)")
    monkeypatch.setenv("FLUXPLACE_AI", "1")
    assert DC.call_model("q", fake, "m")[0] == "{}\n"
