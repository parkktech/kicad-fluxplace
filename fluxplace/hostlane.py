"""Lookups side by side: the network waits of several parts overlap, one request at a time per host.

Fetching documents is waiting for many different manufacturer hosts, so `each` works on several parts at once. A host sees no
more than before: inside a run `lane` lets one request at a time through per host and keeps the distributor's gap between two
requests. Outside a run `lane` does nothing."""
import collections
import contextlib
import threading
import time
import urllib.parse
from concurrent.futures import Future

WORKERS = 6
_locks = collections.defaultdict(threading.RLock)
_locks_guard = threading.Lock()
_here = threading.local()                       # in a worker: `go` lets the next part start, `busy` marks the run


@contextlib.contextmanager
def lane(url, gap=0.0, last=None):
    """One request to the host of `url`. last: [epoch of the previous request], kept `gap` seconds apart from this one."""
    if not getattr(_here, "busy", False):
        yield
        return
    _next_may_start()
    host = urllib.parse.urlsplit(url).hostname or url
    with _locks_guard:
        lock = _locks[host]
    with lock:
        if last is not None:
            time.sleep(max(0.0, min(gap, gap - (time.time() - last[0]))))
            last[0] = time.time()
        yield


def _next_may_start():
    go, _here.go = getattr(_here, "go", None), None
    if go:
        go()


def each(items, fn, key, log=lambda m: None):
    """{item: fn(item, log)} for all items, up to WORKERS at once. Items with the same key run one after the other, in order.
    A part starts when the one before it waits for the network or is done, so parts that need no network run strictly in order.
    Lines reach `log` in the order of `items`; the first exception in that order is raised."""
    items = list(dict.fromkeys(items))
    groups = {}
    for it in items:
        groups.setdefault(key(it), []).append(it)
    if len(groups) < 2 or getattr(_here, "busy", False):
        return {it: fn(it, log) for it in items}
    queue, turn = collections.deque(groups.values()), threading.Lock()
    lines, done = {it: [] for it in items}, {it: Future() for it in items}

    def work():
        _here.busy = True
        while True:
            turn.acquire()
            _here.go = turn.release
            group = queue.popleft() if queue else ()
            for it in group:
                try:
                    done[it].set_result(fn(it, lines[it].append))
                except BaseException as e:      # noqa: BLE001 - raised again in the caller's thread
                    done[it].set_exception(e)
            _next_may_start()
            if not group:
                return

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(WORKERS, len(groups)))]
    for t in threads:
        t.start()
    out = {}
    try:
        for it in items:
            err = done[it].exception()
            for m in lines[it]:
                log(m)
            if err:
                raise err
            out[it] = done[it].result()
    except Exception:
        queue.clear()
        for t in threads:
            t.join()
        raise
    finally:
        queue.clear()
    return out
