"""pairgroups: the differential pairs laid by the whole-board engine, group by group, of several starts the best one kept.

`[flow.pairs] engine = "native"` turns it on for `pairs` and the pipeline's pairs stage (needs `[flow.autoroute] enable`).
One lay of all pairs at once is clean but leaves some pairs with uneven legs, and which ones changes with the start.  So: the
pairs of the part with the most pairs first, then the next part; every group is laid (scoperoute, everything else fixed) from
several starts at once, each result is graded by the pair audit, the best is kept and locked, and the next group is laid around it.
A pair may be perfect and still close the way out of a pin beside it, which no router can cure while the pair stays.  So a start is
also graded by the connections it leaves no way (autoroute.walled), and the next starts lay the group together with those nets: they
take their share of the room.  Only the pairs are written; the others are laid later, and are asked for again after every group.
"Together" means: every pin near a pair pin, and every pin of a net shut in before, is laid a short way to any free via place.

`[flow.pairs] together = true` lays pairs and all other nets at once first, from `starts_together` (2) starts of
`seconds_together` (900) s, and keeps the pairs alone: they have made room for every other net, so no pin is shut in.  `vias` (4) is
the most vias of one leg there.  Pairs that come out open, over their limit or in conflict are taken out and laid again by group.
Keys of [flow.pairs]: groups = [["PREFIX", ..], ..] (laid first, in this order; the other pairs follow by part), starts (8),
at_once (4), seconds (120, one start), grid_mm ([0.1, 0.05], taken in turn), threads (of one start)."""
import json
import os
import subprocess
import sys
import tempfile
import time

COPPER = ("clearance", "shorting_items", "tracks_crossing", "hole_clearance", "hole_to_hole", "copper_edge_clearance")
OVER = 4                                # one pair over its limit weighs as much as so many connections left no way
NEAR_MM = 1.5                           # a pin this near to a pin of a pair is asked to keep a way out
SAME_MM = 1.2                           # pins of one net this near to each other leave by one via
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


def score(audit, shut=()):
    """Smaller is better: (pairs open or not measured, OVER for every pair over its limit and one for every connection left no way,
    pairs with uneven legs, the share of the limits used).  A pair a little too uneven can be tuned later, a shut-in pin cannot be
    freed while the pair lies there."""
    rows = list(audit.values())
    blind = sum(r.get("status") in ("unknown", "open") for r in rows)
    over = sum((r.get("skew") or 0) > (r.get("limit") or float("inf")) for r in rows)
    return (blind, OVER * over + len(shut), sum(r.get("status") == "mismatch" for r in rows),
            round(sum((r.get("skew") or 0) / (r.get("limit") or 1) for r in rows), 4))


def _faults(board):
    """Places where copper breaks a rule, by KiCad's own check."""
    from . import drcguard as DG
    return sum(v.get("severity") == "error" and v.get("type") in COPPER for v in DG.drc_json(board).get("violations") or [])


def ways(board, nets):
    """The copper of `nets` as planned ways [(net, width, [(layer, x, y), ...])]: one per track, and one per via from layer to layer."""
    import pcbnew
    b, mm = pcbnew.LoadBoard(board), pcbnew.ToMM
    out, on, vias = [], {}, []
    for t in b.GetTracks():
        n = t.GetNetname()
        if n not in nets:
            continue
        if t.Type() == pcbnew.PCB_VIA_T:
            vias.append(t)
            continue
        ends = [(t.GetLayerName(), mm(p.x), mm(p.y)) for p in (t.GetStart(), t.GetEnd())]
        out.append((n, mm(t.GetWidth()), ends))
        for p in (t.GetStart(), t.GetEnd()):
            on.setdefault((n, p.x, p.y), {"w": mm(t.GetWidth()), "la": set()})["la"].add((t.GetLayer(), t.GetLayerName()))
    for v in vias:
        p, n = v.GetPosition(), v.GetNetname()
        m = on.get((n, p.x, p.y))
        la = [name for _, name in sorted(m["la"])] if m else []
        out += [(n, m["w"], [(a, mm(p.x), mm(p.y)), (z, mm(p.x), mm(p.y))]) for a, z in zip(la, la[1:])]
    return out


def pins_near(B, ends, more=(), near=NEAR_MM, every=False):
    """"REF.PIN" of the other nets' pins that pair copper may shut in: within `near` of a pin of the nets `ends`, and every pin of
    the nets `more` that were shut in before (`every`: of those with many pins too).  Of pins of one net side by side one is asked: one via serves both."""
    size, out, taken = {}, set(), {}
    for q in B["pads"]:
        size[q["net"]] = size.get(q["net"], 0) + 1
    at = [(q["x"], q["y"]) for q in B["pads"] if q["net"] in ends]
    for q in sorted((q for q in B["pads"] if q["net"] and q["net"] not in ends and size[q["net"]] > 1 and not q.get("drill")), key=lambda q: (q["ref"], q["num"])):
        x, y, n = q["x"], q["y"], q["net"]
        if not ((n in more and (every or size[n] <= 12)) or any(abs(x - a) < near and abs(y - b) < near for a, b in at)):
            continue
        if any(abs(x - a) < SAME_MM and abs(y - b) < SAME_MM for a, b in taken.get(n, ())):
            continue
        taken.setdefault(n, []).append((x, y))
        out.add(f"{q['ref']}.{q['num']}")
    return out


def one(job):
    """One start of one group: laid, written locked and graded -> the record (also in job["rec"])."""
    from . import autoroute as AR, constraints as C, pairaudit as PA, routediag as RD, scoperoute as SR
    cons = C.load(job["constraints"]) if job.get("constraints") else dict(job["cons"])
    flow = dict(cons.get("flow") or {})
    flow["autoroute"] = dict(flow.get("autoroute") or {}, seed=job["seed"], grid_mm=job["grid"], threads=job["threads"], seconds=job["seconds"], supplies=False)
    pairs = [tuple(p) for p in job["pairs"]]
    cons, own, along = dict(cons, flow=flow), {n for p in pairs for n in p}, set(job.get("along") or ())
    whole = set(job.get("whole") or ())
    leave = pins_near(RD.load(job["board"]), {n for p in job.get("ends") or pairs for n in p}, along, every=bool(job.get("plan")))
    plan = ways(job["plan"], own - set(job.get("anew") or ())) if job.get("plan") else None
    r = SR.lay(job["board"], cons, nets=sorted(own | whole), budget_s=job["seconds"], keep=True, leave=leave, traces=plan)
    rec = {"seed": job["seed"], "status": r["status"], "why": r.get("why") or (f"{r['conflicts']:.0f} places in conflict after {r['time']:.0f} s" if r.get("conflicts") else None), "time": r.get("time")}
    good = r["status"] == "ran"
    if good or r["status"] in ("partial", "not clean"):          # what is open or in conflict may be the way out of a pin, which is not written
        SR.write(job["board"], job["out"], [i for i in r["items"] if i["net"] in own], r["ripped"], lock=True)
        good = good or _faults(job["out"]) <= _faults(job["board"])
    if good:
        shut = AR.walled(job["out"], cons, out=job.get("later") or ()) - set(job.get("known") or ())
        rec.update(status="ran", shut=sorted(shut), score=score(PA.audit(RD.load(job["out"]), pairs, cons, {}), shut))
    with open(job["rec"], "w") as f:
        json.dump(rec, f)
    return rec


def together(job):
    """One start of the lay of everything at once: the pairs of it, locked, on job["out"] -> the record (also in job["rec"])."""
    from . import autoroute as AR, constraints as C, pairaudit as PA, routediag as RD
    cons = C.load(job["constraints"]) if job.get("constraints") else dict(job["cons"])
    flow = dict(cons.get("flow") or {})
    flow["autoroute"] = dict(flow.get("autoroute") or {}, seed=job["seed"], threads=job["threads"], seconds=job["seconds"])
    cons, pairs = dict(cons, flow=flow), [tuple(p) for p in job["pairs"]]
    own = {n for p in pairs for n in p}
    with tempfile.TemporaryDirectory(prefix="together-", dir=os.path.dirname(job["out"])) as wd:
        r = AR.repair(job["board"], job["out"], cons, wd, budget_s=job["seconds"], only=own, caps={n: job["vias"] for n in own})
    rec = {"seed": job["seed"], "status": r["status"], "why": r.get("why"), "conflicts": r.get("conflicts"), "time": r.get("time")}
    if r["status"] == "part":
        bad = _touching(job["out"], own)
        audit = PA.audit(RD.load(job["out"]), pairs, cons, {})
        again = [p for p in pairs if set(p) & bad or audit[p]["status"] in ("unknown", "open")
                 or (audit[p].get("skew") or 0) > (audit[p].get("limit") or float("inf"))]
        shut = AR.walled(job["out"], cons) - set(job.get("known") or ())
        rec.update(again=again, shut=sorted(shut), score=(OVER * len(again) + len(shut), *score(audit)[2:]))
    with open(job["rec"], "w") as f:
        json.dump(rec, f)
    return rec


def _touching(board, nets):
    """The nets of `nets` whose copper breaks a rule of KiCad's own check."""
    import re
    from . import drcguard as DG
    said = " ".join(i.get("description", "") for v in DG.drc_json(board).get("violations") or []
                    if v.get("severity") == "error" and v.get("type") in COPPER for i in v.get("items") or [])
    return set(re.findall(r"\[([^\]]+)\]", said)) & set(nets)


def _together(board, pairs, cfg, cons, cons_path, wd, known, log):
    """The best start of the common lay -> (the board with its good pairs, the pairs to lay again), or None."""
    from . import gaps as GP
    n = int(cfg.get("starts_together", 2))
    jobs = [{"together": True, "board": board, "out": os.path.join(wd, f"all-s{s}.kicad_pcb"), "rec": os.path.join(wd, f"all-s{s}.rec"), "pairs": pairs, "seed": s,
             "threads": max(1, (os.cpu_count() or 4) * 7 // (8 * n)), "seconds": float(cfg.get("seconds_together", 900)), "vias": int(cfg.get("vias", 4)),
             "constraints": cons_path, "cons": None if cons_path else cons, "known": sorted(known)} for s in range(1, n + 1)]
    best = None
    for job, rec in _run_jobs(jobs):
        log(f"pairs together with every other net, start {job['seed']}: {rec['status']} {rec.get('score') or rec.get('why') or ''}"
            + (f", {len(rec['shut'])} connections shut in, {len(rec['again'])} pairs to lay again" if rec.get("score") else ""))
        if rec.get("score") and (best is None or (tuple(rec["score"]), job["seed"]) < best[:2]):
            best = (tuple(rec["score"]), job["seed"], job["out"], [tuple(p) for p in rec["again"]])
    if best is None:
        return None
    cut = os.path.join(wd, "all.kicad_pcb")
    _without(best[2], cut, {n for p in best[3] for n in p})
    GP._sidecars(board, cut)
    return cut, best[3]


def _without(board, out, nets):
    """`board` without the tracks and vias of `nets` -> `out`."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    for t in [t for t in b.GetTracks() if t.GetNetname() in nets]:
        b.Delete(t)
    b.Save(out)


def _run_jobs(jobs):
    """Every job in a process of its own, all at once -> [(job, record)]."""
    run = []
    for job in jobs:
        stem = os.path.splitext(job["out"])[0]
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
        yield job, rec


def _starts(board, g, k, cfg, cons, cons_path, wd, log, later=(), known=(), along=None, ends=()):
    """The starts of group `k`, at_once at a time, until one is even, within its limits and leaves every other net a way -> the best
    (score, start, board) or None.  later: the nets of pairs not laid yet, known: what had no way before any pair was laid.
    along: the nets laid with the group; those a start left no way join them, for this group's next starts and for the next groups."""
    along = set() if along is None else along
    n, at_once = int(cfg.get("starts", 8)), max(1, int(cfg.get("at_once", 4)))
    grids = cfg.get("grid_mm", [0.1, 0.05])
    grids = grids if isinstance(grids, list) else [grids]
    threads = int(cfg.get("threads") or max(1, (os.cpu_count() or 4) // (2 * at_once)))
    best = None
    for i in range(0, n, at_once):
        jobs = [{"board": board, "out": os.path.join(wd, f"g{k}-s{s}.kicad_pcb"), "rec": os.path.join(wd, f"g{k}-s{s}.rec"), "pairs": g, "seed": s,
                 "grid": float(grids[(s - 1) % len(grids)]), "threads": threads, "seconds": float(cfg.get("seconds", 120)), "constraints": cons_path,
                 "cons": None if cons_path else cons, "later": sorted(later), "known": sorted(known), "along": sorted(along), "ends": ends}
                for s in range(i + 1, min(i + at_once, n) + 1)]
        shut = []
        for job, rec in _run_jobs(jobs):
            log(f"pair group {k}, start {job['seed']}: {rec['status']} {rec.get('score') or rec.get('why') or ''}")
            shut.append(rec.get("shut"))
            if rec.get("score") and (best is None or (tuple(rec["score"]), job["seed"]) < best[:2]):
                best = (tuple(rec["score"]), job["seed"], job["out"])
        if best and best[0][:3] == (0, 0, 0):
            break
        along |= {s for row in shut for s in row or () if " " not in s}                  # "NET REF.PIN" is one pin of a plane: not a net to lay
    return best


def _room(cur, pairs, state, cfg, cons, cons_path, wd, known, log):
    """All pairs once more, with their copper as the plan: the nets they shut in are laid along (the small ones whole, of the others every
    pin a way out), pairs over their limit are laid anew, and the engine works only where they meet.  A round counts only when the whole
    set is better by the same score.  -> the board to go on with."""
    from . import autoroute as AR, gaps as GP, pairaudit as PA, routediag as RD
    n = int(cfg.get("starts_room", 8))
    if not n or not pairs or not all(state[p] for p in pairs):
        return cur
    own = {n for p in pairs for n in p}
    base = os.path.join(wd, "bare.kicad_pcb")
    _without(cur, base, own)
    GP._sidecars(cur, base)
    for turn in range(int(cfg.get("rounds_room", 3))):
        B = RD.load(cur)
        at, audit = AR.walled_nets(cur, cons), PA.audit(B, pairs, cons, {})
        shut = set(at) - set(known)
        now = score(audit, shut)
        over = [p for p in pairs if (audit[p].get("skew") or 0) > (audit[p].get("limit") or float("inf"))]
        if now[:2] == (0, 0):
            break
        size = {}
        for q in B["pads"]:
            size[q["net"]] = size.get(q["net"], 0) + 1
        nets = {at[s] for s in shut}
        jobs = [{"board": base, "plan": cur, "out": os.path.join(wd, f"r{turn}-s{s}.kicad_pcb"), "rec": os.path.join(wd, f"r{turn}-s{s}.rec"), "pairs": pairs, "seed": s + n * turn,
                 "grid": 0.05, "threads": max(1, (os.cpu_count() or 4) * 3 // (4 * n)), "seconds": float(cfg.get("seconds", 120)), "constraints": cons_path,
                 "cons": None if cons_path else cons, "known": sorted(known), "along": sorted(m for m in nets if size[m] > 12), "whole": sorted(m for m in nets if size[m] <= 12),
                 "anew": sorted(m for p in over for m in p)} for s in range(1, n + 1)]
        best = None
        for job, rec in _run_jobs(jobs):
            log(f"pairs, room for others, start {job['seed']}: {rec['status']} {rec.get('score') or rec.get('why') or ''}")
            if rec.get("score") and (best is None or tuple(rec["score"]) < best[0]):
                best = (tuple(rec["score"]), job["out"])
        if best is None or best[0] >= now:
            log(f"pairs, room for others: no start is better than {now}")
            break
        log(f"pairs, room for others: {now} -> {best[0]}")
        cur = best[1]
    return cur


def run(board, cons, out, cons_path=None, only=None, log=lambda m: None):
    """`board` with its pairs laid and locked -> `out`; the report has the form of pairs.run."""
    import shutil
    from . import autoroute as AR, gaps as GP, netclass as NC, pairaudit as PA, preroute as PRE, routediag as RD
    board, out, cons_path = (p and os.path.abspath(p) for p in (board, out, cons_path))      # the starts run in another folder
    t0, cfg, B = time.time(), config(cons), RD.load(board)
    cls = NC.classify(B, cons=cons)
    pairs = [p for p in PA.pair_list(cls) if not only or set(p) & set(only)]
    parts = {p: {q["ref"] for q in B["pads"] if q["net"] in p} for p in pairs}
    todo, cur, rows, state = groups(pairs, parts, cfg.get("groups")), board, [], {}
    ends, along = {n for p in pairs for n in p}, set()
    known = AR.walled(board, cons, out=ends)
    if known:
        log(f"pairs: {len(known)} connections have no way before any pair is laid: {', '.join(sorted(known))}")
    with tempfile.TemporaryDirectory(prefix="pairgroups-", dir=os.path.dirname(out)) as wd:
        got = _together(board, pairs, cfg, cons, cons_path, wd, known, log) if cfg.get("together") and not only else None
        if got:
            cur, again = got
            state.update({p: True for p in pairs if p not in again})
            todo = groups(again, parts, cfg.get("groups"))
            rows.append({"group": "all at once", "kept": len(pairs) - len(again), "again": ["/".join(p) for p in again]})
        for k, g in enumerate(todo, 1):
            best = _starts(cur, g, k, cfg, cons, cons_path, wd, log, {n for p in todo[k:] for q in p for n in q}, known, along, pairs)
            rows.append({"group": ["/".join(p) for p in g], "start": best and best[1], "score": best and list(best[0])})
            state.update({p: best is not None for p in g})
            cur = best[2] if best else cur
            log(f"pair group {k} of {len(todo)} ({len(g)} pairs): " + (f"start {best[1]} kept, {best[0]}" if best else "no clean lay, left open"))
        cur = _room(cur, pairs, state, cfg, cons, cons_path, wd, known, log)
        shutil.copyfile(cur, out)
        shut = sorted(AR.walled(cur, cons, out={n for p in pairs if not state[p] for n in p}) - known)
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
    return {"verdict": "PAIRS_OK" if ok == len(recs) and not shut else "PAIRS_INCOMPLETE", "engine": "native", "complete": ok, "total": len(recs), "pairs": recs,
            "groups": rows, "no_way": shut, "no_way_before": sorted(known), "plan_only": False, "signal_layers": sig, "plane_layers": planes, "secs": round(time.time() - t0, 1)}


def format_text(rep, top=None):
    out = [f"pairs: {rep['verdict']} - {rep['complete']}/{rep['total']} complete, laid by the whole-board engine in {len(rep['groups'])} group(s); {rep['secs']} s"]
    if rep.get("no_way"):
        out.append(f"  PAIRS_SHUT_IN {len(rep['no_way'])} connections of other nets have no way left past the pairs: {', '.join(rep['no_way'])}")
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
        _job = json.load(_f)
    (together if _job.get("together") else one)(_job)
