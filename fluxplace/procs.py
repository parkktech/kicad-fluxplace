"""Child processes that never outlive their caller.

Every child starts in its own session (a process group of its own), so a timeout, Ctrl-C, an exception, SIGTERM/SIGHUP
on the parent, or normal interpreter exit signals the WHOLE group (router, kicad-cli, rung jobs and their grandchildren),
SIGTERM first, SIGKILL after GRACE_S.

  run(cmd, timeout=..., **kw)  drop-in for subprocess.run (same CompletedProcess / TimeoutExpired / CalledProcessError);
                               mem_cap_mb=N kills the group and raises MemoryExceeded when the child's process TREE holds more
                               resident memory (a watchdog, not RLIMIT_AS: a JVM or pcbnew reserves address space it never uses)
  popen(cmd, **kw)             subprocess.Popen in a new session, registered for reap_all()
  forget(p)                    a popen() child the caller has finished with
  isolated(fn, *a, **kw)       fn in a fresh interpreter -> its result: what the call leaves in memory (a pcbnew board is never
                               freed) dies with the child; mem_cap_mb / timeout as in run()
  mem_cap_mb(gb)               a tree cap in MB that also fits the memory the host has free now
  reap_all()                   kill every registered group
  pool(n)                      a fork pool whose workers end with the block (never `with Pool(n)`)
  install()                    atexit reap_all + SIGTERM/SIGHUP -> reap, exit 128+sig; SIGINT -> reap, KeyboardInterrupt

A group kill does not cross sessions, so a fluxplace child (rung job, candidate worker, nested cli) must reap its OWN
children when its parent signals it: popen() installs the handlers in every process that uses it (install() is implied),
and a signalled process uses SIGNAL_GRACE_S < GRACE_S so it is done before its parent's SIGKILL.
A disposition somebody else set is kept (nohup's ignored SIGHUP, tune.Budget's handlers).
"""
import atexit
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time

from . import drccache as DC         # with this module, not at the first call: a frozen copy of the code may lack it

GRACE_S = 5.0
SIGNAL_GRACE_S = 2.0            # a signalled process reaps its sessions before the sender's GRACE_S runs out
_LIVE = {}                      # pgid -> Popen
_LOCK = threading.RLock()       # re-entrant: the signal handler runs in the main thread, maybe inside a locked block
_atexit = False
_signals = False
_closing = False                # SIGTERM/SIGHUP seen: no new children
_handling = False


class Closing(RuntimeError):
    """popen() after SIGTERM/SIGHUP: the process is going down."""


class MemoryExceeded(RuntimeError):
    """run(mem_cap_mb=...): the child's process tree went over the cap and was killed."""

    def __init__(self, cmd, rss_mb, cap_mb, output=None, stderr=None):
        super().__init__(f"memory: process tree at {rss_mb:.0f} MB, cap {cap_mb:.0f} MB")
        self.cmd, self.rss_mb, self.cap_mb, self.output, self.stderr = cmd, rss_mb, cap_mb, output, stderr


MEM_POLL_S = 1.0                # a runaway seen live grew ~0.6 GB/s: one sample a second overshoots the cap by about that much


def tree_rss_mb(pid):
    """Resident memory (MB) of `pid` and all its descendants, from /proc (children start their own sessions, so the tree is walked
    by parent pid). 0.0 when /proc is not readable."""
    kids, rss = {}, {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return 0.0
    page = os.sysconf("SC_PAGE_SIZE")
    for n in names:
        if not n.isdigit():
            continue
        try:
            with open(f"/proc/{n}/stat") as fh:
                f = fh.read().rsplit(")", 1)[1].split()     # after "(comm)": state ppid ... rss is field 24 of the line
        except (OSError, IndexError):
            continue
        kids.setdefault(int(f[1]), []).append(int(n))
        rss[int(n)] = int(f[21]) * page
    total, todo = 0, [pid]
    while todo:
        q = todo.pop()
        total += rss.get(q, 0)
        todo.extend(kids.get(q, ()))
    return total / 1048576.0


def _mem_watch(p, cap_mb, stop, hit):
    while not stop.wait(MEM_POLL_S):
        mb = tree_rss_mb(p.pid)
        if mb > cap_mb:
            hit.append(mb)
            _reap_proc(p, SIGNAL_GRACE_S)
            return


MEM_AVAIL_FRAC = 0.5            # a tree may take at most this share of the memory available when it starts


def mem_available_mb():
    """MemAvailable of the host in MB (None when /proc/meminfo cannot be read)."""
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    return None


def mem_cap_mb(gb):
    """MB cap for a process tree started NOW: `gb`, at most half of the RAM and at most MEM_AVAIL_FRAC of the memory the host has
    available at this moment (other work on the host shrinks it: a fixed 12 GB cap never fired while a global OOM kill at 10.8 GB
    took the whole run). None when gb <= 0 (no cap)."""
    gb = float(gb)
    if gb <= 0:
        return None
    mb = gb * 1024.0
    try:
        mb = min(mb, os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1048576.0 / 2)
    except (ValueError, OSError):
        pass
    avail = mem_available_mb()
    if avail is not None:
        mb = min(mb, MEM_AVAIL_FRAC * avail)
    return mb


class IsolatedDied(RuntimeError):
    """isolated(): the child ended without a result (killed, or os._exit inside fn)."""


ENV_NO_ISOLATE = "FLUXPLACE_NO_ISOLATE"     # "1": isolated() is a plain call (set for the child itself: no child of a child)
_ISO = (
    "import importlib, os, pickle, sys, traceback\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "os.environ['" + ENV_NO_ISOLATE + "'] = '1'\n"
    "with open(sys.argv[2], 'rb') as fh:\n"
    "    m, q, a, k = pickle.load(fh)\n"
    "try:\n"
    "    msg = ('ok', getattr(importlib.import_module(m), q)(*a, **k))\n"
    "except BaseException as e:\n"
    "    tb = traceback.format_exc()\n"
    "    try:\n"
    "        pickle.loads(pickle.dumps(e))\n"
    "        msg = ('err', e, tb)\n"
    "    except Exception:\n"
    "        msg = ('err', None, tb)\n"
    "try:\n"
    "    data = pickle.dumps(msg, 4)\n"
    "except Exception:\n"
    "    data = pickle.dumps(('err', None, 'isolated: the result does not pickle\\n' + traceback.format_exc()), 4)\n"
    "with open(sys.argv[3] + '.part', 'wb') as fh:\n"
    "    fh.write(data)\n"
    "os.replace(sys.argv[3] + '.part', sys.argv[3])\n")


def _iso_target(fn):
    """(module, name) when a fresh interpreter finds this very function by import: a module-level function of fluxplace (or one
    marked `_isolate = True`). A closure, a bound method or a test double patched over the name is not: it runs in-process."""
    import importlib
    m, q = getattr(fn, "__module__", None), getattr(fn, "__qualname__", "")
    if not m or not q or "<" in q or "." in q or not (m.startswith("fluxplace.") or getattr(fn, "_isolate", False)):
        return None
    try:
        if getattr(importlib.import_module(m), q, None) is not fn:
            return None
    except Exception:               # noqa: BLE001
        return None
    return m, q


def isolated(fn, *args, mem_cap_mb=None, timeout=None, **kw):
    """fn(*args, **kw) in a fresh interpreter -> its result (arguments and result are pickled; an exception is re-raised here, as
    its own type when it pickles, else RuntimeError with the child's traceback; MemoryExceeded / TimeoutExpired as run()).
    Why: pcbnew never frees a loaded board (~110 MB each for a 12 MB board file; deleting one decays the SWIG bindings), so a
    long-lived process that reads boards grows without bound. Everything the call loads dies with the child; what it changes in
    memory is NOT seen by the caller, so `fn` hands its work back as the result or on disk.
    Not a fork: pcbnew's thread pool does not survive one (a forked LoadBoard waits on a future for ever once the parent has
    used pcbnew).  A plain call when `fn` is not importable by name (_iso_target) or FLUXPLACE_NO_ISOLATE=1."""
    target = None if os.environ.get(ENV_NO_ISOLATE) == "1" else _iso_target(fn)
    if target is None:
        return fn(*args, **kw)
    import pickle
    import tempfile
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with tempfile.TemporaryDirectory(prefix="fxiso-") as td:
        a, r = os.path.join(td, "a.pkl"), os.path.join(td, "r.pkl")
        with open(a, "wb") as fh:
            pickle.dump((target[0], target[1], args, kw), fh, 4)
        p = _run([sys.executable, "-c", _ISO, root, a, r], timeout=timeout, mem_cap_mb=mem_cap_mb)   # not a patched `run`
        if not os.path.isfile(r):
            raise IsolatedDied(f"{target[0]}.{target[1]}: isolated child exited {p.returncode} without a result")
        with open(r, "rb") as fh:
            msg = pickle.load(fh)
    if msg[0] == "ok":
        return msg[1]
    if msg[1] is not None:
        raise msg[1]
    raise RuntimeError(msg[2])


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _recycled(p):
    """The leader was reaped and its pid exists again: another process now (the pid of a group that still has members
    cannot be reused, so the group is gone and the number names a stranger)."""
    return p.poll() is not None and os.path.exists(f"/proc/{p.pid}")


def kill_group(pgid, grace=None, proc=None):
    """SIGTERM the group, wait up to `grace` s for it to empty, then SIGKILL. True if anything was signalled.
    `proc` (the leader's Popen) is polled while waiting: an unreaped leader is a zombie that keeps the group "alive"."""
    grace = GRACE_S if grace is None else grace
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    end = time.time() + grace
    while time.time() < end:
        if proc is not None:
            proc.poll()
        if not _group_alive(pgid):
            return True
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return True


def _reap_proc(p, grace=None):
    if not _recycled(p):
        kill_group(p.pid, grace, p)
    try:
        p.wait(timeout=2)
    except Exception:           # noqa: BLE001
        pass
    forget(p)


def forget(p):
    with _LOCK:
        if _LIVE.get(p.pid) is p:
            del _LIVE[p.pid]


def _prune():
    """Drop finished children whose group is empty (a popen() child nobody forgot; its pid may be reused later)."""
    with _LOCK:
        for pid, p in list(_LIVE.items()):
            if p.poll() is not None and not _group_alive(pid):
                del _LIVE[pid]


def popen(cmd, **kw):
    if _closing:
        raise Closing("fluxplace is shutting down: no new child process")
    install()
    _prune()
    kw["start_new_session"] = True
    p = subprocess.Popen(cmd, **kw)
    with _LOCK:
        _LIVE[p.pid] = p
    return p


def run(cmd, *, input=None, capture_output=False, timeout=None, check=False, mem_cap_mb=None, **kw):
    """subprocess.run in its own process group; the whole group is reaped on timeout / interrupt / error / memory cap.
    A `kicad-cli pcb drc` of a board already answered is answered from drccache.py."""
    q = DC.question(cmd, kw.get("cwd"), kw.get("env")) if isinstance(cmd, (list, tuple)) and "drc" in cmd else None
    if q:
        hit = DC.fetch(q, cmd)
        if hit is not None:
            return hit
        was = os.stat(q[1]).st_mtime_ns if os.path.exists(q[1]) else None
    if capture_output:
        if kw.get("stdout") is not None or kw.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        kw["stdout"] = subprocess.PIPE
        kw["stderr"] = subprocess.PIPE
    if input is not None:
        if kw.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used.")
        kw["stdin"] = subprocess.PIPE
    p = popen(cmd, **kw)
    stop, hit = threading.Event(), []
    if mem_cap_mb:
        threading.Thread(target=_mem_watch, args=(p, float(mem_cap_mb), stop, hit), daemon=True).start()
    try:
        try:
            out, err = p.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            _reap_proc(p)
            try:
                p.communicate(timeout=2)
            except Exception:       # noqa: BLE001
                pass
            raise subprocess.TimeoutExpired(p.args, timeout, output=e.output, stderr=e.stderr) from None
        except BaseException:
            _reap_proc(p)
            raise
        rc = p.poll()
        if hit:
            raise MemoryExceeded(p.args, hit[0], float(mem_cap_mb), output=out, stderr=err)
        if q and rc == 0 and os.path.exists(q[1]):
            DC.store(q, was is None or os.stat(q[1]).st_mtime_ns != was)
        if check and rc:
            raise subprocess.CalledProcessError(rc, p.args, output=out, stderr=err)
        return subprocess.CompletedProcess(p.args, rc, out, err)
    finally:
        stop.set()
        forget(p)


_run = run                      # isolated()'s launcher: a test double over `run` (fake rung children) does not replace it


def reap_all(grace=None):
    """Kill every registered group (also groups whose leader already exited but left grandchildren)."""
    with _LOCK:
        procs = list(_LIVE.values())
    live = [p for p in procs if not _recycled(p)]
    for p in live:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    end = time.time() + (GRACE_S if grace is None else grace)
    while time.time() < end:
        for p in live:
            p.poll()                # reap the leader: a zombie keeps its group "alive"
        if not any(_group_alive(p.pid) for p in live):
            break
        time.sleep(0.05)
    for p in live:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            p.wait(timeout=0.5)
        except Exception:           # noqa: BLE001
            pass
    for p in procs:                 # only now: a second handler run in between still sees them
        forget(p)


def stop_pool(pool, grace=2.0):
    """Escalate a stuck fork worker even when terminate() is itself blocked in join.

    A child can hang before its initializer restores SIGTERM. Pin the worker
    identities while the pool owns them. Never send a delayed signal by PID.
    Platforms without Linux process descriptors keep the normal pool cleanup.
    """
    handles = []
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        for child in list(getattr(pool, "_pool", ())):
            if child.pid is None or child.exitcode is not None:
                continue
            try:
                fd = os.pidfd_open(child.pid)
            except OSError:
                continue
            # The pool can reap and replace a child while we open its descriptor.
            if child.exitcode is None:
                handles.append(fd)
            else:
                os.close(fd)
    if not handles:
        return pool.terminate()

    def escalate():
        for fd in handles:
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass

    timer = threading.Timer(grace, escalate)
    try:
        timer.start()
        pool.terminate()
    finally:
        timer.cancel()
        if timer.ident is not None:
            timer.join()
        for fd in handles:
            os.close(fd)


@contextlib.contextmanager
def pool(n):
    """A fork pool of `n` workers that is over when the block is.  `with Pool(n)` stops its workers by SIGTERM also when all work is done;
    a worker inherits the handler of install(), and a signal that comes just before it waits for its next task is noted and not acted on:
    it slept on, and the caller with it, for ever.  So the workers are asked to end, and only after an exception are they stopped."""
    import multiprocessing as mp
    p = mp.get_context("fork").Pool(n)
    try:
        yield p
        p.close()
        p.join()
    except BaseException:
        stop_pool(p)
        raise


def _on_signal(signum, _frame):
    global _closing, _handling
    if _handling:                   # a second signal must not cut the first reap short (its SIGKILL pass)
        return
    _handling = True
    try:
        if signum != signal.SIGINT:
            _closing = True
        mp = sys.modules.get("multiprocessing")
        if mp is not None:          # pool workers are not procs children; each reaps its own on SIGTERM
            try:
                for c in mp.active_children():
                    c.terminate()
            except Exception:       # noqa: BLE001
                pass
        reap_all(SIGNAL_GRACE_S)
    finally:
        _handling = False
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    raise SystemExit(128 + signum)


def _after_fork():
    """A forked worker owns none of its parent's children (its inherited handler must not kill them)."""
    global _LOCK, _closing, _handling
    _LIVE.clear()
    _LOCK = threading.RLock()
    _closing = _handling = False


os.register_at_fork(after_in_child=_after_fork)


def install():
    """Idempotent. atexit reap_all; SIGTERM/SIGHUP reap then exit 128+sig; SIGINT reap then KeyboardInterrupt.
    Only default dispositions are replaced (main thread only; a later call from the main thread completes it)."""
    global _atexit, _signals
    if not _atexit:
        _atexit = True
        atexit.register(reap_all)
    if _signals or threading.current_thread() is not threading.main_thread():
        return
    _signals = True
    for s, default in ((signal.SIGTERM, signal.SIG_DFL), (signal.SIGHUP, signal.SIG_DFL),
                       (signal.SIGINT, signal.default_int_handler)):
        if signal.getsignal(s) is default:
            signal.signal(s, _on_signal)


def write_json(path, obj, **dump):
    """`obj` as JSON to `path`; a reader, also in another thread or process, sees the old file or the complete new one."""
    path = os.path.realpath(path)                              # a linked file stays linked
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.part"
    try:
        with open(tmp, "w") as fh:
            json.dump(obj, fh, **dump)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def atomic_copy(src, dst):
    """Copy `src` to `dst` so a reader of `dst` sees the old file or the complete new one, never a part: the bytes go to a unique
    temp beside `dst` (mkstemp: two writers never share a slot), are flushed to disk, then os.replace publishes them."""
    import shutil
    import tempfile
    d = os.path.dirname(os.path.abspath(dst))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=os.path.basename(dst) + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fo, open(src, "rb") as fi:
            shutil.copyfileobj(fi, fo, 1 << 20)
            fo.flush()
            os.fsync(fo.fileno())
        shutil.copymode(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
