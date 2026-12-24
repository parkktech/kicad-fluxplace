"""One answer per DRC question: `kicad-cli pcb drc` reports kept by content.

A DRC takes 15 to 20 CPU seconds on a small routed board and the flow asks about the same copper again and again (a stage's output is
the next stage's input, a guard's result its next baseline).  procs.run looks here first, so every caller has it without knowing.

Key: the bytes of the board, of its .kicad_pro and .kicad_dru, the flags, and the kicad-cli file itself.  The report is the one
kicad-cli wrote for those bytes; nothing is derived.  Never kept: a run that saves the board or compares a schematic, a failed run.
Place: $XDG_CACHE_HOME/fluxplace/drc, the newest KEEP reports.  FLUXPLACE_DRC_CACHE=0 turns it off; tests run without it unless =1."""
import hashlib
import os
import shutil
import subprocess

KEEP = 400
OUT = ("--output", "-o")
NEVER = ("--save-board", "--schematic-parity")


def where():
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "fluxplace", "drc")


def on():
    v = os.environ.get("FLUXPLACE_DRC_CACHE")
    return v != "0" and (v == "1" or "PYTEST_CURRENT_TEST" not in os.environ)


def question(cmd, cwd=None, env=None):
    """(key, report path) of a DRC command line, or None when it is not one this cache answers."""
    from . import drclibs
    cmd = [str(c) for c in cmd]
    at = next((i for i in range(len(cmd) - 2) if cmd[i + 1:i + 3] == ["pcb", "drc"]), None)
    if at is None or not on() or any(c in NEVER for c in cmd):
        return None
    rest, flags, out, board = cmd[at + 3:], [], None, None
    k = 0
    while k < len(rest):
        c = rest[k]
        if c in OUT and k + 1 < len(rest):
            out = rest[k + 1]
            k += 1
        elif c.endswith(".kicad_pcb"):
            board = c
        else:
            flags.append(c)
        k += 1
    exe = shutil.which(cmd[at])
    if not out or not board or not exe:
        return None
    board, out = (os.path.join(cwd or os.getcwd(), p) for p in (board, out))
    # Library lookups depend on external tables and mutable footprint trees.
    # A board-content key cannot establish freshness for those results.
    if os.path.isfile(os.path.join(os.path.dirname(board), "fp-lib-table")):
        return None
    if os.path.isdir(out):
        return None
    h = hashlib.sha256()
    try:
        st = os.stat(exe)
        # flags stay in order: an option's value follows it
        h.update(repr((flags, os.path.realpath(exe), st.st_size, st.st_mtime_ns)).encode())
        if drclibs.skipped(env):                        # a report made without the global libraries answers only such a question
            h.update(b"|no global footprint libraries")
        stem = os.path.splitext(board)[0]
        for p in (board, stem + ".kicad_pro", stem + ".kicad_dru"):
            h.update(b"|" + os.path.splitext(p)[1].encode())
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    h.update(hashlib.sha256(f.read()).digest())
            elif p == board:
                return None
    except OSError:
        return None
    return h.hexdigest(), out


def fetch(q, cmd):
    """the kept answer written to the report path -> CompletedProcess, or None"""
    p = os.path.join(where(), q[0] + ".json")
    try:
        shutil.copyfile(p, q[1])
        os.utime(p)
    except OSError:
        return None
    return subprocess.CompletedProcess(cmd, 0, "", "")


def store(q, fresh):
    """keep the report a finished run wrote. fresh: the report path did not exist (or was older) before the run"""
    import tempfile
    d = where()
    try:
        if not fresh or not os.path.getsize(q[1]):
            return
        os.makedirs(d, exist_ok=True)
        fd, t = tempfile.mkstemp(dir=d, suffix=".part")
        os.close(fd)
        shutil.copyfile(q[1], t)
        os.replace(t, os.path.join(d, q[0] + ".json"))
        fs = sorted((e for e in os.scandir(d) if e.name.endswith(".json")), key=lambda e: e.stat().st_mtime)
        for e in fs[:-KEEP]:
            os.unlink(e.path)
    except OSError:
        pass
