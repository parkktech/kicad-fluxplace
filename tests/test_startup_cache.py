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


def _script(path, version, counter, age=1000):
    path.write_text(f"#!/bin/sh\necho x >> {counter}\necho {version}\n")
    path.chmod(0o755)
    os.utime(path, (time.time() - age,) * 2)


def _program(path, version, age=1000):
    path.write_bytes(b"\x7fELF" + version.encode())
    path.chmod(0o755)
    os.utime(path, (time.time() - age,) * 2)


@pytest.fixture
def kicad(tmp_path, monkeypatch):
    """bin/kicad-cli on the PATH and an empty cache. A program file "answers" with the version written in it, a script really runs;
    kicad.asked counts both. The clock is an hour ahead, so a file written by the test is not one written this moment."""
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("FLUXPLACE_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ["PATH"])
    real, now = deps.kicad_cli_version, time.time

    class Kicad:
        exe, cache, calls, ahead = tmp_path / "bin" / "kicad-cli", tmp_path / "cache", tmp_path / "calls", 3600

        @property
        def asked(self):
            return self.calls.read_text().count("x") if self.calls.exists() else 0
    k = Kicad()

    def version(binary="kicad-cli"):
        body = k.exe.read_bytes()
        if not body.startswith(b"\x7fELF"):
            return real(binary)
        with open(k.calls, "a") as f:
            f.write("x")
        n = body[4:].decode().split(".")
        return (int(n[0]), int(n[1])) if n[0].isdigit() else None
    monkeypatch.setattr(deps, "kicad_cli_version", version)
    monkeypatch.setattr(deps.time, "time", lambda: now() + k.ahead)
    return k


def test_the_kicad_version_is_asked_again_when_the_file_changes(kicad):
    _program(kicad.exe, "10.0.5")
    assert [deps.known_kicad_cli_version() for _ in range(3)] == [(10, 0)] * 3
    assert kicad.asked == 1
    _program(kicad.exe, "9.0.12", age=500)
    assert deps.known_kicad_cli_version() == (9, 0)
    assert [r["key"] for r in deps.blocking() if r["key"] == "kicad-cli"] == ["kicad-cli"]


def test_a_wrapper_script_is_asked_every_time(kicad):
    """flatpak, snap or a plain `exec`: the KiCad behind the script changes and the script does not."""
    _script(kicad.exe, "$(cat %s)" % (kicad.exe.parent / "behind"), kicad.calls)
    (kicad.exe.parent / "behind").write_text("10.0.5")
    assert deps.known_kicad_cli_version() == (10, 0)
    (kicad.exe.parent / "behind").write_text("9.0.12")
    assert deps.known_kicad_cli_version() == (9, 0) and kicad.asked == 2
    assert not kicad.cache.exists()


def test_a_launcher_with_another_name_is_asked_every_time(kicad):
    """snap links every command to its own launcher, one program file for all."""
    _program(kicad.exe.parent / "snap", "10.0.5")
    kicad.exe.symlink_to("snap")
    assert [deps.known_kicad_cli_version() for _ in range(2)] == [(10, 0)] * 2
    assert kicad.asked == 2 and not kicad.cache.exists()


def test_a_kicad_file_written_this_moment_is_not_remembered(kicad):
    kicad.ahead = 0
    _program(kicad.exe, "10.0.5", age=1000)                    # an installer sets an old modification time; the change time tells
    assert deps.known_kicad_cli_version() == (10, 0)
    assert not kicad.cache.exists()


def test_an_unreadable_kicad_version_is_not_remembered(kicad):
    _program(kicad.exe, "no answer")
    assert deps.known_kicad_cli_version() is None
    assert not kicad.cache.exists()


BROKEN = "raise ImportError('libopenblas.so.0: cannot open shared object file')\n"


@pytest.fixture
def broken_numpy(tmp_path):
    (tmp_path / "broken" / "numpy").mkdir(parents=True)
    (tmp_path / "broken" / "numpy" / "__init__.py").write_text(BROKEN)
    return {"PYTHONPATH": str(tmp_path / "broken")}


def test_a_numpy_that_is_installed_but_broken_is_reported(broken_numpy):
    out = _python("from fluxplace import deps; print([(r['key'], r['detail']) for r in deps.blocking() if r['key'] == 'numpy'])", **broken_numpy)
    assert "numpy" in out and "does not load" in out and "libopenblas" in out


@pytest.mark.parametrize("command", ["route-ready", "floorplan-check", "anchor-check", "clusters", "plan-route"])
def test_a_broken_numpy_stops_a_command_before_it_judges_a_board(broken_numpy, tmp_path, command):
    from pcbgen import board, ic, two
    b = board(tmp_path, ic("U1", 30, 30, ["VCC", "GND", "A", "B"]) + two("R1", 40, 30, "A", "VCC"))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "cli.py"), command, str(b)], capture_output=True, text=True, cwd=tmp_path,
                       env={**os.environ, **broken_numpy})
    assert r.returncode == 1 and "numpy does not load" in r.stderr and not r.stdout.strip()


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
