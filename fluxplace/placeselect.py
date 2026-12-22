"""Which placement wins.  Gates first: a start that passes (legal, every pin escapes) beats one that does not.  Among those that pass no
single number decides: the candidates that none other beats on every measure (crossings, weighted length, floorplan cost, lanes that do not fit)
are put through the planner's global router (plan-route, the predictor the route stage trusts) and the best plan wins; the
floorplan cost decides between equal plans.  `[floorplan] route_judge = true` routes the best two for real (lookahead.lean_krt, the
throw-away copy placetour judges with) and fewer opens, then vias, then copper wins; off by default: it costs two routing runs."""
import math
import os

TOP = 3


def measures(r):
    """(crossings, weighted length, cost, lanes short) of a floorplan result tuple, smaller is better."""
    a = r[0]["annealed"]
    return (a["cross"], round(a["wl"], 1), round(r[1].total(a), 1), round(a.get("corridor", 0.0), 1))


def twists(r):
    """pairs with crossing legs on the placed board."""
    from . import netclass as NC, placereport as R, ratsnest as RN, routediag as RD
    b = r[0].get("board")
    if not b or r[1] is None or not hasattr(r[1], "cls"):
        return 0
    return len(R.twisted_pairs(RN.board_edges(RD.load(b), r[1].cls), r[1].cls))


def nearest(cands):
    """the candidates with the fewest support parts beyond the limit of their pin: a tidy ratsnest does not buy a far decoupler."""
    low = min(r[0].get("far", 0) for r in cands)
    return [r for r in cands if r[0].get("far", 0) == low]


def front(rows):
    """indices of the rows no other row beats or equals everywhere (equal rows: the first)."""
    out = []
    for i, a in enumerate(rows):
        if not any((all(x <= y for x, y in zip(b, a)) and (b != a or j < i)) for j, b in enumerate(rows) if j != i):
            out.append(i)
    return out


def shortlist(rows):
    """Preserve cost, free-lane and low-crossing alternatives for the planner."""
    candidates = sorted(front(rows), key=lambda i: (rows[i][2], i))
    if len(candidates) <= TOP:
        return candidates
    kept = [candidates[0]]
    for metric in (3, 0, 1):
        if len(kept) >= TOP:
            break
        best = min(candidates, key=lambda i: rows[i][metric])
        if rows[best][metric] < min(rows[i][metric] for i in kept):
            kept.append(best)
    return (kept + [i for i in candidates if i not in kept])[:TOP]


def plan_key(path, cons, spec):
    """plan-route's own order of two boards (planroute.rank_key) with the risk and the score coarse enough that noise does not decide."""
    from . import planroute as PL, routediag as RD
    k = PL.rank_key(PL.run(RD.load(path), cons, spec, ignore_routing=True, cell=None, board_path=path, open_method="text", log=None))
    return (k[0], k[1], round(k[2], 2), float(k[3]))


def route_key(path, cons, spec, workdir):
    """(opens, vias, copper mm) of a quick real route, None when no router is at hand or it gave nothing."""
    from types import SimpleNamespace
    from . import lookahead as LA, netclass as NC, placereport as PR, routeconn as RC, routediag as RD, routerloc as RL
    try:
        loc = RL.resolve()
    except RuntimeError:
        return None
    os.makedirs(workdir, exist_ok=True)
    out = LA.lean_krt(SimpleNamespace(constraints=None, spec=None, track=None, clearance=None, router_py=loc["py"], router_dir=loc["dir"]), path, workdir,
                      float((cons.get("floorplan") or {}).get("route_judge_min", 4.0)))
    if not out:
        return None
    B = RD.load(out)
    cls = NC.classify(B, cons, spec)
    q = PR.routed(B, cls, {n: v for n, v in RC.text_open(B).items() if cls.get(n, {}).get("class") != "rail"})
    return (q["open"], q["vias"], q["copper_mm"])


def choose(cands, cons, spec, log=print):
    """cands: [(result, Plan, model)] -> the winner."""
    from .floorplan2 import passes
    ok = [r for r in cands if passes(r[0])]
    if not ok:
        return min(cands, key=lambda r: (len(r[0]["blocked"]), r[1].total(r[0]["annealed"])))
    settings = cons.get("floorplan") or {}
    if settings.get("objective"):
        from . import routediag
        settings = dict(settings, bends=(cons.get("flexboard") or {}).get("bend", []))
        for result, _, _ in ok:
            penalties = placement_penalties(routediag.load(result["board"])["parts"], settings)
            result["placement_penalties"] = penalties
            log(f"placement {result.get('start')}: {penalties}")
    ok = nearest(ok)
    tw = [twists(r) for r in ok]                             # a pair whose legs cross cannot be laid as a pair without vias, and then fails its skew
    ok = [r for r, t in zip(ok, tw) if t == min(tw)]
    if settings.get("objective"):
        scores = [sum(r[0]["placement_penalties"].values()) for r in ok]
        best = min(scores)
        ok = [r for r, score in zip(ok, scores) if score == best]
    if len(ok) == 1:
        return ok[0]
    rows = [measures(r) for r in ok]
    keep = shortlist(rows)
    if len(keep) > 1:
        keys = {}
        for i in keep:
            try:
                k = plan_key(ok[i][0]["board"], cons, spec)
                if len(k) != 4 or not all(math.isfinite(x) for x in k):
                    raise ValueError("invalid plan metrics")
            except Exception as e:
                log(f"plan of start {ok[i][0]['start']} unavailable: {type(e).__name__}: {e}")
                continue
            keys[i] = k
        if keys:
            scale = max(1.0, min(v[3] for v in keys.values()))
            keep = sorted(keys, key=lambda i: (keys[i][:3], round(keys[i][3] / scale, 2),
                                                rows[i][2], rows[i][0], rows[i][1]))
            log("choice between " + "; ".join(
                f"{ok[i][0]['start']}: plan {keys[i][3]:.0f} (failures {keys[i][1]}, risk {keys[i][2]:g}), "
                f"crossings {rows[i][0]}, cost {rows[i][2]:.0f}" for i in keep))
        else:
            keep.sort(key=lambda i: (rows[i][2], rows[i][0], rows[i][1]))
        for i in keep:
            ok[i][0]["placement_forecast"] = dict(plan=keys.get(i), measures=rows[i],
                                                    compared=len(keys), candidates=len(rows))
    if len(keep) > 1 and (cons.get("floorplan") or {}).get("route_judge") is True:
        real = {i: route_key(ok[i][0]["board"], cons, spec, ok[i][0]["board"][:-len(".kicad_pcb")] + ".judge") for i in keep[:2]}
        if all(v is not None for v in real.values()):
            keep = sorted(real, key=lambda i: real[i])
            for i in keep:
                ok[i][0]["placement_forecast"]["routed"] = real[i]
            log("routed: " + "; ".join(f"{ok[i][0]['start']}: {real[i][0]} open, {real[i][1]} vias, {real[i][2]:.0f} mm" for i in keep))
    return ok[keep[0]]


def placement_penalties(parts, settings):
    """Score declared placement objectives in mm, using transformed pads and courtyards."""
    def point(node):
        ref, _, number = node.partition(":")
        part = parts[ref]
        if not number:
            return part["pos"]
        hits = [p for p in part["pads"] if p["num"] == number]
        if len(hits) != 1:
            raise ValueError(f"Expected exactly one pad for {node}")
        return hits[0]["x"], hits[0]["y"]

    def distance(a, b):
        x, y, u, v = a
        i, j, k, l = b
        return math.hypot(max(x-k, i-u, 0), max(y-l, j-v, 0))

    scores = {}
    for rule in settings.get("objective", []):
        kind = rule["kind"]
        refs = rule["refs"]
        weight = float(rule.get("weight", 1))
        limit = float(rule.get("mm", 0))
        if not all(math.isfinite(v) and v >= 0 for v in (limit, weight)) or not refs:
            raise ValueError("Expected references and finite nonnegative placement parameters")
        if kind in ("loop", "decoupling"):
            pts = [point(r) for r in refs]
            if len(pts) < 2:
                raise ValueError("Path needs at least two endpoints")
            if kind == "loop":
                pts.append(pts[0])
            error = max(0, sum(math.dist(a, b) for a, b in zip(pts, pts[1:])) - limit)
        elif kind == "separation":
            if len(refs) < 2:
                raise ValueError("Separation needs at least two references")
            error = sum(max(0, limit-distance(parts[r]["court"], parts[s]["court"]))
                        for i, r in enumerate(refs) for s in refs[:i])
        elif kind == "access":
            error = sum(max(0, math.dist(point(r), rule["at"])-limit) for r in refs)
        elif kind == "repeat":
            template = rule["template"]
            if len(template) != len(refs) or len(refs) < 2:
                raise ValueError("Expected corresponding reference lists")
            def offsets(group):
                x, y = point(group[0])
                return [(a-x, b-y) for a, b in map(point, group)]
            error = sum(max(0, math.dist(a, b)-limit) for a, b in zip(offsets(template), offsets(refs)))
        elif kind == "bend":
            if not settings.get("bends"):
                raise ValueError("Missing flex bend rectangles")
            error = 0
            for bend in settings.get("bends", []):
                x, y, u, v = bend["rect"]
                for r in refs:
                    a, b, c, d = parts[r]["court"]
                    overlap = max(0, min(c, u)-max(a, x))*max(0, min(d, v)-max(b, y))
                    error += math.sqrt(overlap) + max(0, limit-distance((x, y, u, v), (a, b, c, d)))
        else:
            raise ValueError(f"Unknown placement objective {kind}")
        scores[kind] = scores.get(kind, 0) + error*weight
    return {k: round(v, 6) for k, v in scores.items()}
