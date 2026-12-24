"""What every command and every MCP call pays before its own work starts."""
import json
import os
import subprocess
import sys
import time

import pytest

import cli
from fluxplace import bytecode, deps, mcp_server as M

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _python(code, **env):
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, env={**os.environ, **env})
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_building_the_parser_loads_neither_kicad_nor_numpy():
    out = _python("import sys, cli; cli.build_parser(); print([m for m in ('pcbnew', '_pcbnew', 'numpy') if m in sys.modules])")
    assert out.strip() == "[]"


def test_the_server_builds_the_parser_once_and_calls_stay_independent(monkeypatch):
    built = []
    real = cli.build_parser

    def build():
        built.append(1)
        ap = real()
        p = ap._subparsers._group_actions[0].add_parser("x-list")
        p.add_argument("--item", action="append", default=[])

        def fn(a):
            a.item.append("from the command")
            print(a.item)
        p.set_defaults(fn=fn)
        return ap
    monkeypatch.setattr(cli, "build_parser", build)
    monkeypatch.setitem(M.POLICY, "x-list", ("read", "test"))
    monkeypatch.setitem(M.LISTED, "x-list", ("item",))
    srv = M.Server()
    srv.on_tools_list({})
    texts = [srv.on_tools_call({"name": "fluxplace_x_list", "arguments": {}})["content"][0]["text"] for _ in range(3)]
    assert [t.strip() for t in texts] == ["['from the command']"] * 3
    brief = srv.on_tools_call({"name": "fluxplace_help_brief", "arguments": {"command": "x-list"}})
    assert "x-list" in brief["content"][0]["text"] and not brief["isError"]
    assert len(built) == 1


def test_the_server_start_checks_the_core_only(monkeypatch):
    seen = []
    monkeypatch.setattr(deps, "check_one", lambda r, v=None: seen.append(r["key"]) or {"ok": False, "tier": r["tier"], "key": r["key"]})
    assert [r["key"] for r in deps.blocking()] == seen == ["pcbnew", "numpy", "kicad-cli"]


def _fake_cli(path, version, counter, age=1000):
    path.write_text(f"#!/bin/sh\necho x >> {counter}\necho {version}\n")
    path.chmod(0o755)
    os.utime(path, (time.time() - age,) * 2)


def test_the_kicad_version_is_asked_again_when_the_file_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    exe, counter = tmp_path / "kicad-cli", tmp_path / "calls"
    _fake_cli(exe, "10.0.5", counter)
    assert [deps.known_kicad_cli_version() for _ in range(3)] == [(10, 0)] * 3
    assert counter.read_text().count("x") == 1
    _fake_cli(exe, "9.0.12", counter, age=500)
    assert deps.known_kicad_cli_version() == (9, 0)
    assert [r["key"] for r in deps.blocking() if r["key"] == "kicad-cli"] == ["kicad-cli"]


def test_a_kicad_file_written_this_moment_is_not_remembered(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    _fake_cli(tmp_path / "kicad-cli", "10.0.5", tmp_path / "calls", age=0)
    assert deps.known_kicad_cli_version() == (10, 0)
    assert not (tmp_path / "cache").exists()


def test_an_unreadable_kicad_version_is_not_remembered(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    _fake_cli(tmp_path / "kicad-cli", "no answer", tmp_path / "calls")
    assert deps.known_kicad_cli_version() is None
    assert not (tmp_path / "cache").exists()


@pytest.fixture
def locked_pcbnew(tmp_path):
    """A pcbnew.py in a folder Python cannot write to, as KiCad's package installs it."""
    if os.geteuid() == 0:
        pytest.skip("root can write everywhere")
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "pcbnew.py").write_text("ANSWER = 42\n")
    lib.chmod(0o555)
    yield lib
    lib.chmod(0o755)


SHOW = "import sys; sys.path.insert(0, {lib!r}); import fluxplace, pcbnew; print(pcbnew.ANSWER, sys.pycache_prefix)"


def test_a_locked_pcbnew_is_compiled_once_and_follows_its_source(tmp_path, locked_pcbnew):
    env = {"FLUXPLACE_CACHE_HOME": str(tmp_path / "cache"), "PYTHONDONTWRITEBYTECODE": ""}
    code = SHOW.format(lib=str(locked_pcbnew))
    assert _python(code, **env).split() == ["42", "None"]
    kept = list((tmp_path / "cache" / "pycache").rglob("pcbnew*.pyc"))
    assert len(kept) == 1
    before = kept[0].stat().st_mtime_ns
    assert _python(code, **env).split() == ["42", "None"]
    assert kept[0].stat().st_mtime_ns == before                # read, not written again
    locked_pcbnew.chmod(0o755)
    (locked_pcbnew / "pcbnew.py").write_text("ANSWER = 'changed'\n")
    locked_pcbnew.chmod(0o555)
    assert _python(code, **env).split() == ["changed", "None"]


def _kept(tmp_path):
    return sorted((tmp_path / "cache" / "pycache").rglob("*.pyc"))


def test_another_kicad_build_does_not_use_the_bytecode_of_the_last_one(tmp_path, locked_pcbnew):
    env = {"FLUXPLACE_CACHE_HOME": str(tmp_path / "cache"), "PYTHONDONTWRITEBYTECODE": ""}
    code = SHOW.format(lib=str(locked_pcbnew))
    source, library = locked_pcbnew / "pcbnew.py", locked_pcbnew / "_pcbnew.so"
    os.utime(source, (1000, 1000))
    locked_pcbnew.chmod(0o755)
    library.write_bytes(b"build 1")
    locked_pcbnew.chmod(0o555)
    assert _python(code, **env).split()[0] == "42" and len(_kept(tmp_path)) == 1
    source.write_text("ANSWER = 43\n")
    os.utime(source, (1000, 1000))                             # same time and size as before: only the library tells the builds apart
    library.write_bytes(b"build two")
    assert _python(code, **env).split()[0] == "43" and len(_kept(tmp_path)) == 2


@pytest.mark.parametrize("damage", ["cut short", "folder is a file"])
def test_a_broken_cache_is_passed_over_in_silence(tmp_path, locked_pcbnew, damage):
    env = {"FLUXPLACE_CACHE_HOME": str(tmp_path / "cache"), "PYTHONDONTWRITEBYTECODE": ""}
    code = SHOW.format(lib=str(locked_pcbnew))
    if damage == "cut short":
        _python(code, **env)
        kept = _kept(tmp_path)[0]
        kept.write_bytes(kept.read_bytes()[:20])
    else:
        (tmp_path / "cache").write_text("")
    assert _python(code, **env).split() == ["42", "None"]


def test_a_normal_pcbnew_keeps_pythons_own_loader(tmp_path, monkeypatch):
    (tmp_path / "pcbnew.py").write_text("ANSWER = 1\n")
    monkeypatch.setattr(sys, "path", [str(tmp_path)])
    spec = bytecode._Finder.find_spec("pcbnew")
    assert not isinstance(spec.loader, bytecode._CachedLoader)
    assert bytecode._Finder.find_spec("json") is None
