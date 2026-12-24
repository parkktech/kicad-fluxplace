"""`floorplan --jobs N`: many tries side by side, a short first round, the full effort on the best.

A try is (arrangement, start, seed). The number of tries is `[floorplan] tries` (default 16) and never follows the machine: N only says
how many run at once, so the same board, rules and seed give the same placement on every computer. Nothing is stopped by the clock.

  round 1   every try with SHORT of the search moves and no fan-out repair rounds
  round 2   the best quarter (KEEP) again with the full effort, one at least of every arrangement that was legal in round 1
  choice    floorplan2 compares the finalists with the same judge as without --jobs (placeselect.choose)

An arrangement is one set of positions of the main parts: `[placement.arrangement.NAME] REF = [x, y, "F"|"B", angle]`, what
`[placement] main_first` found (mainfirst.py), or simply the board as it is."""
import copy
import os
import sys

TRIES = 16
SHORT = 0.1                 # share of --iters in round 1
KEEP = 0.25                 # share of the tries that go to round 2


def tries(cons, bases, starts, seed):
    """[(base index, start, seed)]: every start of every arrangement with the first seed, then the next seed."""
    n = max(1, int((cons.get("floorplan") or {}).get("tries", TRIES)))
    combos = [(b, s) for s in starts for b in range(len(bases))]
    return [combos[k % len(combos)] + (seed + k // len(combos),) for k in range(max(n, len(bases)))]


def rank(res):
    """order of two short tries: legal and complete first, then pins that escape, supports at their pins, cost."""
    from .floorplan2 import Plan
    new = sum(len(v) for v in (res.get("legality_new") or {}).values())
    return (len(res["construct_failed"]), new, len(res["blocked"]), int(res.get("far", 0)), round(float(Plan.total(res["annealed"])), 1))


def _run(job):
    """one try in a process of its own -> (result, Plan, board model), or the result alone for a short try, or the error text."""
    from . import floorplan2 as F
    base, start, args, wd, tag, whole = job
    try:
        r = F._one(base["board"], base["cons"], args.spec_data, args.grow_now, args, base["text"], wd, tag, start, log=lambda *a, **k: None)
    except Exception as e:                       # noqa: BLE001 - one try that cannot run must not cost the others
        return f"{type(e).__name__}: {e}"
    return r if whole else r[0]


def _quiet(job):
    """a try's own report goes to TAG.log next to its board: sixteen of them at once would be unreadable."""
    import contextlib
    with open(os.path.join(job[3], job[4] + ".log"), "w") as fh, contextlib.redirect_stdout(fh):
        return _run(job)


def _pool(jobs, n, log):
    """results in the order of `jobs`, `n` at a time."""
    if n < 2 or len(jobs) < 2 or os.environ.get("FLUXPLACE_SERIAL"):
        return [_quiet(j) for j in jobs]
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    sys.stdout.flush()
    old = os.environ.get("FLUXPLACE_INNER_JOBS")
    os.environ["FLUXPLACE_INNER_JOBS"] = str(max(1, (os.cpu_count() or 1) // (2 * n)))       # block-first forks starts of its own
    try:
        with ProcessPoolExecutor(min(n, len(jobs)), mp_context=mp.get_context("fork")) as ex:
            return [f.result() for f in [ex.submit(_quiet, j) for j in jobs]]
    except (BrokenProcessPool, OSError, AttributeError, TypeError) as e:      # a killed child, no fork, a model that does not pickle
        log(f"floorplan: tries run one after the other ({type(e).__name__}: {e})")
        return [_quiet(j) for j in jobs]
    finally:
        os.environ.pop("FLUXPLACE_INNER_JOBS", None) if old is None else os.environ.__setitem__("FLUXPLACE_INNER_JOBS", old)


def finalists(rows, n):
    """indices of the tries that get the full effort: the best n, and the best legal one of every arrangement."""
    order = sorted((i for i, r in enumerate(rows) if r["rank"]), key=lambda i: (rows[i]["rank"], i))
    keep = order[:n]
    seen = {rows[i]["arrangement"] for i in keep}
    for i in order[n:]:
        if rows[i]["arrangement"] not in seen and rows[i]["rank"][:2] == (0, 0):
            keep.append(i)
            seen.add(rows[i]["arrangement"])
    return sorted(keep)


def candidates(bases, cons, spec, grow, args, starts, workdir, tag, log=print):
    """-> ([(result, Plan, board model)] of the finalists, the score table)."""
    T = tries(cons, bases, starts, args.seed)
    n = max(1, int(args.jobs))

    def job(k, short):
        b, start, seed = T[k]
        a = copy.copy(args)
        a.spec_data, a.grow_now, a.seed, a.shuffle = spec, grow, seed, seed - args.seed
        if short:
            a.iters, a.rounds = max(200, int(args.iters * SHORT)), 0
        return (bases[b], start, a, workdir, f"{tag}_t{k:02d}{'s' if short else ''}", not short)

    name = lambda k: f"{bases[T[k][0]]['name']}/{T[k][1]}/{T[k][2]}"                                         # noqa: E731
    rows = [{"try": k, "arrangement": bases[T[k][0]]["name"], "start": T[k][1], "seed": T[k][2], "rank": None, "final": False} for k in range(len(T))]
    keep = list(range(len(T)))
    m = max(1, int(round(len(T) * KEEP)))
    if len(T) > m:
        log(f"floorplan: {len(T)} tries, {n} at a time: short round")
        for k, r in enumerate(_pool([job(k, True) for k in keep], n, log)):
            if isinstance(r, str):
                rows[k]["error"] = r
            else:
                rows[k].update(rank=rank(r), short=_score(r))
        keep = finalists(rows, m)
        if not keep:
            raise RuntimeError("floorplan: no try finished: " + "; ".join(sorted({r["error"] for r in rows})[:3]))
        log(f"floorplan: {len(keep)} tries go on with the full effort: " + ", ".join(name(k) for k in keep))
    out = []
    for k, r in zip(keep, _pool([job(k, False) for k in keep], n, log)):
        if isinstance(r, str):
            rows[k]["error"] = r
            continue
        rows[k].update(final=True, full=_score(r[0]))
        r[0].update(start=T[k][1], seed=T[k][2], arrangement=bases[T[k][0]]["name"])
        out.append(r)
    if not out:
        raise RuntimeError("floorplan: no try finished: " + "; ".join(sorted({r["error"] for r in rows if r.get("error")})[:3]))
    for ln in table(rows):
        log(ln)
    return out, rows


def _score(r):
    from .floorplan2 import Plan, passes
    a = r["annealed"]
    return {"pass": bool(passes(r)), "unplaced": len(r["construct_failed"]), "illegal": sum(len(v) for v in (r.get("legality_new") or {}).values()),
            "blocked": len(r["blocked"]), "far": int(r.get("far", 0)), "crossings": a["cross"], "wire_mm": round(a["wl"]), "cost": round(float(Plan.total(a))),
            "secs": r.get("secs")}


def table(rows):
    """one line a try, best first: what every try reached in the last round it ran."""
    L = [f"  {'try':>3s} {'arrangement':14s} {'start':9s} {'seed':>4s} {'round':5s} {'pass':4s} {'unplaced':>8s} {'illegal':>7s} {'blocked':>7s} {'far':>4s} {'cross':>6s} {'wire mm':>8s} {'cost':>8s}"]
    key = lambda r: (not r["final"], r["rank"] or (9e9,), r["try"])                                         # noqa: E731
    for r in sorted(rows, key=key):
        s = r.get("full") or r.get("short")
        head = f"  {r['try']:3d} {r['arrangement'][:14]:14s} {r['start']:9s} {r['seed']:4d} {'full' if r['final'] else 'short':5s} "
        L.append(head + (r.get("error", "not run")[:90] if not s or r.get("error") else
                         f"{'yes' if s['pass'] else 'no':4s} {s['unplaced']:8d} {s['illegal']:7d} {s['blocked']:7d} {s['far']:4d} {s['crossings']:6.0f} {s['wire_mm']:8d} {s['cost']:8d}"))
    return L
