"""Test isolation: a test may write under the temp directory and nowhere else, may not call a model, and may not leave this machine.

A Python audit hook, so it also sees writes that the code under test swallows as "best effort" logging.  A violation is refused AND
recorded; conftest fails the test that caused it.  Python children get the same hook through tests/guard/sitecustomize.py.  Native writers
(pcbnew, kicad-cli, java) are outside its sight: tools/test-isolated.sh runs the suite with every other project mounted read-only."""
import os
import sys
import tempfile

ENV_LOG, ENV_ROOTS = "FXGUARD_LOG", "FXGUARD_ROOTS"
MODEL_CLIS = {"claude", "codex", "gemini"}
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# event -> ((path argument, its dir_fd argument or None), ...)
_PATHS = {"os.mkdir": ((0, 2),), "os.rename": ((0, 2), (1, 3)), "os.remove": ((0, 1),), "os.rmdir": ((0, 1),), "os.link": ((1, 3),),
          "os.symlink": ((1, 2),), "os.truncate": ((0, None),), "os.chmod": ((0, 2),), "os.chown": ((0, 3),), "os.utime": ((0, 3),),
          "shutil.rmtree": ((0, None),)}
_on = False


def roots():
    r = [tempfile.gettempdir(), "/dev", "/proc/self"] + [p for p in os.environ.get(ENV_ROOTS, "").split(os.pathsep) if p]
    return tuple(os.path.realpath(p) for p in r)


def allowed(path, ok):
    if isinstance(path, int):
        return True                                           # a descriptor: judged when it was opened
    p = os.fsdecode(path)
    if "__pycache__" in p or p.endswith(".pyc"):
        return True
    q = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(p))), os.path.basename(p))
    return any(q == r or q.startswith(r + os.sep) for r in ok)


def install():
    global _on
    if _on:
        return
    _on = True
    ok, busy = roots(), []

    def refuse(what):
        log = os.environ.get(ENV_LOG)
        if log:
            fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            os.write(fd, (what.replace("\n", " ")[:400] + "\n").encode())
            os.close(fd)
        raise PermissionError("test isolation: " + what)

    def hook(ev, args):
        if busy:
            return
        busy.append(1)
        try:
            if ev == "open":
                path, mode, flags = args
                write = any(c in mode for c in "wax+") if isinstance(mode, str) else bool((flags or 0) & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
                if write and path is not None and not allowed(path, ok):
                    refuse(f"write to {os.fsdecode(path)}")
            elif ev in _PATHS:
                for i, d in _PATHS[ev]:
                    p = args[i]
                    if d is not None and len(args) > d and isinstance(args[d], int) and args[d] >= 0 and not isinstance(p, int):
                        p = os.path.join(os.readlink(f"/proc/self/fd/{args[d]}"), os.fsdecode(p))      # relative to an open directory
                    if not allowed(p, ok):
                        refuse(f"{ev} {os.fsdecode(p)}")
            elif ev == "subprocess.Popen":
                argv = args[1] if not isinstance(args[1], (str, bytes)) else [args[1]]
                if argv and os.path.basename(os.fsdecode(argv[0])).split(" ")[0] in MODEL_CLIS:
                    refuse(f"model call {os.fsdecode(argv[0])}")
            elif ev == "socket.connect":
                a = args[1]
                if isinstance(a, tuple) and not (str(a[0]).startswith("127.") or a[0] in ("::1", "localhost", "")):
                    refuse(f"network connection to {a[0]}")
        finally:
            busy.pop()
    sys.addaudithook(hook)
