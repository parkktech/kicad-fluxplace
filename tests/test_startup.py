"""Startup: a command that reads no board does not pay for pcbnew or numpy."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fluxplace import lazy

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
HEAVY = ("pcbnew", "numpy", "urllib.request")
PROBE = """
import sys
sys.path.insert(0, {root!r})
import cli
try:
    cli.main({argv!r})
except SystemExit as e:
    code = e.code or 0
else:
    code = 0
print("\\nLOADED", code, *[m for m in {heavy!r} if m in sys.modules])
"""


def loaded(argv, cwd):
    r = subprocess.run([sys.executable, "-c", PROBE.format(root=ROOT, argv=argv, heavy=HEAVY)], capture_output=True, text=True, cwd=cwd)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout.rsplit("LOADED", 1)[1].split()


@pytest.mark.parametrize("argv", (["--help"], ["help-brief", "route"], ["route", "--help"], ["open-nets", "--help"]), ids=" ".join)
def test_a_command_that_reads_no_board_imports_neither_pcbnew_nor_numpy(tmp_path, argv):
    assert loaded(argv, tmp_path) == ["0"]


def test_the_modules_the_parser_needs_are_imported_without_pcbnew_or_numpy(tmp_path):
    code = ("import sys; sys.path.insert(0, %r); from fluxplace import planes, kicad_io, patch, netisland, pourtie, schsync, hrgeom, ratsnest, "
            "closure, pocket, pairs, pairlay, pairpath, floorplan2; print([m for m in %r if m in sys.modules])" % (ROOT, HEAVY))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stdout + r.stderr[-2000:]


def test_a_lazy_module_is_the_real_one_from_its_first_use(monkeypatch):
    monkeypatch.delitem(sys.modules, "colorsys", raising=False)
    scope = {}
    scope["cs"] = lazy.module("colorsys", scope, "cs")
    kept = scope["cs"]
    assert "colorsys" not in sys.modules and "not imported" in repr(kept)
    assert scope["cs"].rgb_to_hsv(1, 0, 0) == (0.0, 1.0, 1)
    assert scope["cs"] is sys.modules["colorsys"]               # the name now holds the module itself: no cost per use
    assert kept.ONE_THIRD == scope["cs"].ONE_THIRD              # a reference taken earlier still works
    kept.MARK = 7                                               # and writes through, as a test patching the module expects
    assert scope["cs"].MARK == 7
    del kept.MARK
    assert not hasattr(scope["cs"], "MARK")
