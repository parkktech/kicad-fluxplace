"""pairgroups: the differential pairs laid by the whole-board engine, group by group, of several starts the best one kept.

`[flow.pairs] engine = "native"` turns it on for `pairs` and the pipeline's pairs stage (needs `[flow.autoroute] enable`).
One lay of all pairs at once is clean but leaves some pairs with uneven legs, and which ones changes with the start.  So: the
pairs of the part with the most pairs first, then the next part; every group is laid (scoperoute, everything else fixed) from
several starts at once, each result is graded by the pair audit, the best is kept and locked, and the next group is laid around it.
Keys of [flow.pairs]: groups = [["PREFIX", ..], ..] (laid first, in this order; the other pairs follow by part), starts (8),
at_once (4), seconds (120, one start), grid_mm ([0.1, 0.05], taken in turn), threads (of one start)."""
import json
import os
import subprocess
import sys
import tempfile
import time

GROUP_MAX = 12                          # pairs of one group: more in one lay makes one start slower than it is worth


def config(cons):
    return ((cons or {}).get("flow") or {}).get("pairs") or {}


def on(cons):
    from . import autoroute as AR
    return config(cons).get("engine") == "native" and bool(AR.config(cons).get("enable"))


def groups(pairs, parts, prefixes=()):
    """[[pair, ..]]: the groups named in the constraints in their order, then by the part with the most pairs left.
    `parts`: {pair: set of the parts it ends at}."""
    left, out = sorted(pairs), []
    for pre in prefixes or ():
        g = [p for p in left if p[0].startswith(tuple(pre))]
        left = [p for p in left if p not in g]
        out += [g] if g else []
    while left:
        n = {}
        for p in left:
            for ref in parts.get(p) or ():
                n[ref] = n.get(ref, 0) + 1
        ref = min(n, key=lambda r: (-n[r], r)) if n else None
        g = [p for p in left if ref in (parts.get(p) or ())][:GROUP_MAX] if ref else left[:GROUP_MAX]
        left = [p for p in left if p not in g]
        out.append(g)
    return out


def score(audit):
    """Smaller is better: (pairs over their limit or not measured, pairs with uneven legs, the share of the limits used)."""
    rows = list(audit.values())
    over = [r for r in rows if r.get("status") in ("unknown", "open") or (r.get("skew") or 0) > (r.get("limit") or float("inf"))]
    return (len(over), sum(r.get("status") == "mismatch" for r in rows), round(sum((r.get("skew") or 0) / (r.get("limit") or 1) for r in rows), 4))


def one(job):
    """One start of one group: laid, written locked and graded -> the record (also in job["rec"])."""
    from . import constraints as C, pairaudit as PA, routediag as RD, scoperoute as SR
    cons = C.load(job["constraints"]) if job.get("constraints") else dict(job["cons"])
    flow = dict(cons.get("flow") or {})
    flow["autoroute"] = dict(flow.get("autoroute") or {}, seed=job["seed"], grid_mm=job["grid"], threads=job["threads"], seconds=job["seconds"], supplies=False)
    pairs = [tuple(p) for p in job["pairs"]]
    r = SR.run(job["board"], job["out"], dict(cons, flow=flow), lock=True, nets=sorted({n for p in pairs for n in p}), budget_s=job["seconds"])
    rec = {"seed": job["seed"], "status": r["status"], "why": r.get("why") or (f"{r['conflicts']:.0f} places in conflict after {r['time']:.0f} s" if r.get("conflicts") else None), "time": r.get("time")}
    if r["status"] == "ran":
        rec["score"] = score(PA.audit(RD.load(job["out"]), pairs, cons, {}))
    with open(job["rec"], "w") as f:
        json.dump(rec, f)
    return rec


def _starts(board, g, k, cfg, cons, cons_path, wd, log):
    """The starts of group `k`, at_once at a time, until one is even and within its limits -> the best (score, start, board) or None."""
    n, at_once = int(cfg.get("starts", 8)), max(1, int(cfg.get("at_once", 4)))
    grids = cfg.get("grid_mm", [0.1, 0.05])
    grids = grids if isinstance(grids, list) else [grids]
    threads = int(cfg.get("threads") or max(1, (os.cpu_count() or 4) // (2 * at_once)))
    best = None
    for i in range(0, n, at_once):
        run = []
        for s in range(i + 1, min(i + at_once, n) + 1):
            stem = os.path.join(wd, f"g{k}-s{s}")
            job = {"board": board, "out": stem + ".kicad_pcb", "rec": stem + ".rec", "pairs": g, "seed": s, "grid": float(grids[(s - 1) % len(grids)]),
                   "threads": threads, "seconds": float(cfg.get("seconds", 120)), "constraints": cons_path, "cons": None if cons_path else cons}
            with open(stem + ".job", "w") as f:
                json.dump(job, f)
            with open(stem + ".log", "w") as f:
                run.append((job, stem, subprocess.Popen([sys.executable, "-m", "fluxplace.pairgroups", stem + ".job"], stdout=f, stderr=f,
                                                        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
        for job, stem, p in run:
            p.wait()
            with open(stem + ".log") as f:
                rec = {"status": "failed", "why": (f.read().strip().splitlines() or [f"exit {p.returncode}"])[-1][:200]}
            if os.path.exists(job["rec"]):
                with open(job["rec"]) as f:
                    rec = json.load(f)
            log(f"pair group {k}, start {job['seed']}: {rec['status']} {rec.get('score') or rec.get('why') or ''}")
            if rec.get("score") and (best is None or (tuple(rec["score"]), job["seed"]) < best[:2]):
                best = (tuple(rec["score"]), job["seed"], job["out"])
        if best and best[0][:2] == (0, 0):
            break
    return best


def run(board, cons, out, cons_path=None, only=None, log=lambda m: None):
    """`board` with its pairs laid and locked -> `out`; the report has the form of pairs.run."""
    import shutil
    from . import gaps as GP, netclass as NC, pairaudit as PA, preroute as PRE, routediag as RD
    board, out, cons_path = (p and os.path.abspath(p) for p in (board, out, cons_path))      # the starts run in another folder
    t0, cfg, B = time.time(), config(cons), RD.load(board)
    cls = NC.classify(B, cons=cons)
    pairs = [p for p in PA.pair_list(cls) if not only or set(p) & set(only)]
    parts = {p: {q["ref"] for q in B["pads"] if q["net"] in p} for p in pairs}
    todo, cur, rows, state = groups(pairs, parts, cfg.get("groups")), board, [], {}
    with tempfile.TemporaryDirectory(prefix="pairgroups-", dir=os.path.dirname(out)) as wd:
        for k, g in enumerate(todo, 1):
            best = _starts(cur, g, k, cfg, cons, cons_path, wd, log)
            rows.append({"group": ["/".join(p) for p in g], "start": best and best[1], "score": best and list(best[0])})
            state.update({p: best is not None for p in g})
            cur = best[2] if best else cur
            log(f"pair group {k} of {len(todo)} ({len(g)} pairs): " + (f"start {best[1]} kept, {best[0]}" if best else "no clean lay, left open"))
        shutil.copyfile(cur, out)
        GP._sidecars(board, out)
    A = PA.audit(RD.load(out), [p for p in pairs if state[p]], cons, {})
    recs = []
    for p in pairs:
        a = A.get(p)
        r = {"pair": list(p), "class": (cls.get(p[0]) or {}).get("class", ""), "plan": "native", "secs": 0, "why": "" if a else "no clean lay of its group"}
        if a is None:
            r["status"] = "failed"
        else:
            inside = a.get("skew") is not None and a["skew"] <= (a.get("limit") or float("inf"))
            r.update(status="complete" if a["status"] == "complete" or (a["status"] == "mismatch" and inside) else a["status"], why=a.get("why") or "",
                     skew=a.get("skew"), limit=a.get("limit"), unit=a.get("unit"), layers=a["p"]["layers"], vias=a["p"]["vias"],
                     length=[round(a[x]["length"], 3) for x in "pn"])
            if a["status"] == "mismatch" and inside:
                r["state"] = "uneven legs"
        recs.append(r)
    ok = sum(r["status"] == "complete" for r in recs)
    sig, planes = PRE.layer_split(B, cons)
    return {"verdict": "PAIRS_OK" if ok == len(recs) else "PAIRS_INCOMPLETE", "engine": "native", "complete": ok, "total": len(recs), "pairs": recs,
            "groups": rows, "plan_only": False, "signal_layers": sig, "plane_layers": planes, "secs": round(time.time() - t0, 1)}


def format_text(rep, top=None):
    out = [f"pairs: {rep['verdict']} - {rep['complete']}/{rep['total']} complete, laid by the whole-board engine in {len(rep['groups'])} group(s); {rep['secs']} s"]
    for r in sorted(rep["pairs"], key=lambda r: (r["status"] == "complete" and not r.get("state"), r["pair"]))[:top or None]:
        nm = "/".join(r["pair"])
        if r["status"] == "complete":
            out.append(f"  {nm}: {'[' + r['state'] + '] ' if r.get('state') else ''}complete {r['length'][0]:.2f} / {r['length'][1]:.2f} mm, skew {r['skew']:.3f} "
                       f"(limit {r['limit']:g} {r['unit']}), {r['vias']} via(s), {'>'.join(x[:-3] for x in r['layers'])}" + (f"; {r['why']}" if r["why"] else ""))
        else:
            out.append(f"PAIR_NOT_LAID {nm} [{r['status']}/native] {r['why'] or 'open connections remain'}")
    return "\n".join(out)


if __name__ == "__main__":
    with open(sys.argv[1]) as _f:
        one(json.load(_f))
