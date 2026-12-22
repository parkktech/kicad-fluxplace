"""Which way a net leaves a pad row: straight, or from the back past some neighbours and forward again, through a gap between two pads
or round one end of the row.

A ratsnest line leaves every pad straight towards its target.  Copper does not have to: from a row of pads (a connector, a terminal
block) a track can leave on the far side, pass behind its neighbours and come back through a gap or round an end: it changes places with the
nets it passed, and a group that goes round an end arrives in the REVERSED order.  Which nets do that decides how many crossings a board needs, and a router that lays one net at a time never sees it.

`rows` finds the pad rows, `choose` picks straight / a gap / an end for every connection at one, for the fewest crossings
(a crossing is worth CROSS_MM of copper), `lay` writes the choice as short escape copper the router starts from."""
import math

import numpy as np

from . import ratsnest as RN

CROSS_MM = 12.0          # two vias and the room they take, in mm of track
LANE_MM = 0.45           # lane spacing used while choosing
GAP_MM = 0.6             # narrowest gap between two pads offered as a way through; `plan` checks the real rule
ROUNDS = 25
SHUT = 1e9               # mm: a choice that is off the table
REACH = 4                # gaps on offer to either side of a pad (and both ends)


def _banks(pads, min_pads):
    """Detect one or two parallel banks, including rotated headers."""
    if len(pads) < min_pads:
        return
    points = np.array([(p["x"], p["y"]) for p in pads])
    _, sizes, axes = np.linalg.svd(points - points.mean(0), full_matrices=False)
    if sizes[0] <= 1e-9:
        return
    across = points @ axes[1]
    if np.ptp(across) <= 0.02:
        yield pads, points, axes[0]
    elif len(pads) >= 2 * min_pads:
        # Split before the line tolerance test so long narrow headers stay two rows.
        mask = across < (across.max() + across.min()) / 2
        if all(m.sum() >= min_pads and np.ptp(across[m]) <= 0.02 for m in (mask, ~mask)):
            for m in (mask, ~mask):
                yield [p for p, keep in zip(pads, m) if keep], points[m], axes[0]
        elif sizes[1] <= 0.05 * sizes[0]:
            yield pads, points, axes[0]
    elif sizes[1] <= 0.05 * sizes[0]:
        yield pads, points, axes[0]


def rows(B, min_pads=4):
    """Build row geometry once per placement, keyed by reference and bank."""
    out = {}
    for ref, part in sorted(B["parts"].items()):
        pads = [p for p in part["pads"] if p.get("net")]
        for bank, (q, v, axis) in enumerate(_banks(pads, min_pads)):
            r = ref if not bank else ref + "#2"
            u = axis if tuple(axis) > (0, 0) else -axis
            n = np.array((-u[1], u[0]))
            t = v @ u
            k = int(t.argmin())
            e = [abs(n[0]) * x["ex"] + abs(n[1]) * x["ey"] for x in q]
            el = [abs(u[0]) * x["ex"] + abs(u[1]) * x["ey"] for x in q]
            out[r] = {"o": v[k], "u": u, "n": n, "at": {(round(x["x"], 3), round(x["y"], 3)): float(a - t.min()) for x, a in zip(q, t)},
                      "half": max(e), "end": max(el), "len": float(t.max() - t.min())}
            out[r]["ref"] = ref
    return out


def outs(row):
    """the places along a row where a track can come through: [(place, None)] for the gaps, and the two ends as (None, 0) / (None, 1)"""
    t = sorted(row["at"].values())
    return [((x + y) / 2, None) for x, y in zip(t, t[1:]) if y - x - 2 * row["end"] >= GAP_MM] + [(None, 0), (None, 1)]


def way(row, p, q, out, lane):
    """the points from pad p behind its neighbours to `out` and through to the side of q, on lane number `lane` (0 = next to the pads)."""
    o, u, n = row["o"], row["u"], row["n"]
    back = -1.0 if np.dot(np.asarray(q) - o, n) > 0 else 1.0
    d = back * (row["half"] + LANE_MM * (lane + 1))
    s = float(np.dot(np.asarray(p) - o, u))
    at, end = out
    if end is None:                                     # nets from the left keep to the left half of the gap, nested turns
        side = 1.0 if at > s else -1.0
        e = at + side * (-0.25 + 0.04 * min(lane, 5))
    else:
        e = -(row["end"] + LANE_MM * (lane + 1)) if end == 0 else row["len"] + row["end"] + LANE_MM * (lane + 1)
    f = lambda a, b: tuple(o + a * u + b * n)                          # noqa: E731
    return [f(s, d), f(e, d), f(e, -d)]


def options(B, edges, fixed=None, only=None, geometry=None):
    """per ratsnest edge: the list of (polyline, extra mm, choice) it can take. choice = ((ref, pad point, way out) ...).
    only: the nets that may choose (None = all)."""
    R = rows(B) if geometry is None else geometry
    at = {}
    for r, row in R.items():
        if fixed is not None and row["ref"] not in fixed:
            continue
        pl = sorted(row["at"].items(), key=lambda t: t[1])
        gaps = [(w, (0 if w[1] == 0 else len(pl)) - 1 if w[0] is None else
                    sum(x < w[0] for _, x in pl) - 1) for w in outs(row)]
        for k, (pt, s) in enumerate(pl):
            at[pt] = (r, row, k, gaps)
    out = []
    front = {(round(q["x"], 3), round(q["y"], 3)) for q in B["pads"] if "F.Cu" in q["layers"] or "*.Cu" in q["layers"]}
    for net, a, b in ((e[0], e[1], e[2]) for e in edges):
        base = math.dist(a, b)
        ends = []
        for p, q in ((a, b), (b, a)):
            key = (round(p[0], 3), round(p[1], 3))
            hit = at.get(key) if key in front and (only is None or net in only) else None
            v = [([], None)]
            if hit and abs(np.dot(np.asarray(q) - hit[1]["o"], hit[1]["n"])) > hit[1]["half"]:
                r, row, k, gaps = hit
                for w, i in gaps:
                    lane = i - k if i >= k else k - i - 1                                                # pads it passes: the nearest has the inner lane
                    if w[0] is None or lane < REACH:
                        v.append((way(row, p, q, w, lane), (r, p, w)))
            ends.append(v)
        opt = []
        for wa, ca in ends[0]:
            for wb, cb in ends[1]:
                line = [tuple(a)] + wa + wb[::-1] + [tuple(b)]
                opt.append((line, sum(math.dist(x, y) for x, y in zip(line, line[1:])) - base, tuple(c for c in (ca, cb) if c)))
        out.append(opt)
    return out


def table(edges, opts):
    """crossings between every two options of two edges: (matrix over all options, first option of each edge)"""
    first, sa, sb, who = [], [], [], []
    k = 0
    for o in opts:
        first.append(k)
        for line, *_ in o:
            for x, y in zip(line, line[1:]):
                sa.append(x)
                sb.append(y)
                who.append(k)
            k += 1
    sa, sb, who = np.array(sa, float), np.array(sb, float), np.array(who)
    X = np.zeros((k, k), np.int16)
    for lo in range(0, len(sa), 1500):
        for l2 in range(0, len(sa), 1500):
            i, j = np.nonzero(RN.cross_matrix(sa[lo:lo + 1500], sb[lo:lo + 1500], sa[l2:l2 + 1500], sb[l2:l2 + 1500]))
            np.add.at(X, (who[i + lo], who[j + l2]), 1)
    own = np.repeat(np.arange(len(opts)), [len(o) for o in opts])
    net = np.unique(np.array([e[0] for e in edges]), return_inverse=True)[1][own]
    X[net[:, None] == net[None, :]] = 0
    return X, np.array(first + [k])


def choose(B, edges, fixed=None, sweeps=30, seed=0, starts=6, shut=(), made=None):
    """-> (option picked per edge, options, {"before", "after" crossings, "extra_mm"}).  shut: choices that found no room;
    made: [] on the first of several calls for the same edges, it keeps the options and their crossings for the next."""
    if made:
        opts, X, first = made
    else:
        opts = options(B, edges, fixed)
        X, first = table(edges, opts)
    if made == []:
        made += [opts, X, first]
    extra = np.array([SHUT if shut and any(c in shut for c in ch) else e for o in opts for _, e, ch in o])
    n = len(opts)
    free = [i for i in range(n) if len(opts[i]) > 1]
    base = first[:-1].copy()
    rng, best = np.random.default_rng(seed), None

    def total(p):
        return CROSS_MM * X[np.ix_(p, p)].sum() / 2 + extra[p].sum()
    for k in range(starts):
        pick = base.copy()
        if k:
            for i in free:
                pick[i] = first[i] + rng.integers(len(opts[i]))
        load = X[:, pick].sum(1).astype(float)
        for _ in range(sweeps):
            moved = False
            for i in rng.permutation(free):
                s = slice(first[i], first[i + 1])
                c = CROSS_MM * load[s] + extra[s]
                j = first[i] + int(c.argmin())
                if c[j - first[i]] < c[pick[i] - first[i]] - 1e-9:
                    load += X[:, j].astype(float) - X[:, pick[i]]
                    pick[i] = j
                    moved = True
            if not moved:
                break
        t = total(pick)
        if best is None or t < best[0] - 1e-9:
            best = (t, pick)
    p = best[1]
    return p - first[:-1], opts, {"before": int(X[np.ix_(base, base)].sum() // 2), "after": int(X[np.ix_(p, p)].sum() // 2), "extra_mm": round(float(extra[p].sum()), 1),
                                  "round": int((p != base).sum()), "can": len(free)}


def plan(M, B, edges, pick, opts, width, layer="F.Cu", geometry=None):
    """the escape copper of the chosen exits, lanes packed from the pads outwards: [{"net", "pts", "w"}], and the choices that found no room.
    M: hrgeom.Model. width(net) -> mm."""
    from .tracesmooth import Smooth
    R = rows(B) if geometry is None else geometry
    S = Smooth(M)
    want = []
    for (net, *_), k, o in zip(edges, pick, opts):
        for ref, p, w in o[k][2]:
            line = o[k][0] if tuple(o[k][0][0]) == tuple(p) else o[k][0][::-1]
            row = R[ref]
            s = float(np.dot(np.asarray(p) - row["o"], row["u"]))
            to = w[0] if w[1] is None else (0.0 if w[1] == 0 else row["len"])
            back = 1.0 if float(np.dot(np.asarray(line[1]) - row["o"], row["n"])) > 0 else -1.0
            want.append((ref, abs(to - s), net, p, s, w, back))
    out, left = [], []
    for ref, _span, net, p, s, (at, end), back in sorted(want, key=lambda t: (t[0], t[1], t[2])):         # the shortest way round is the inner lane
        row = R[ref]
        o, u, n = row["o"], row["u"], row["n"]
        f = lambda a, b: (round(float(o[0] + a * u[0] + b * n[0]), 4), round(float(o[1] + a * u[1] + b * n[1]), 4))      # noqa: E731,B023
        w, rule, got = width(net), M.net_rule(net)["clearance"], None
        ok = lambda pts: all(S.gap(net, layer, w, x, y) >= -1e-6 for x, y in zip(pts, pts[1:]))          # noqa: E731,B023
        for k in range(120):
            d = rule + w / 2 + 0.05 * k
            a = back * (row["half"] + d)
            if end is None:
                tries = [at + x for x in sorted((0.05 * i for i in range(-12, 13)), key=lambda x: (abs(x), x))]
            else:
                tries = [-(row["end"] + d) if end == 0 else row["len"] + row["end"] + d]
            if not ok([(round(p[0], 4), round(p[1], 4)), f(s, a)]):
                continue
            for e in tries:
                pts = [(round(p[0], 4), round(p[1], 4)), f(s, a), f(e, a), f(e, -back * row["half"])]
                if ok(pts):
                    got = pts
                    break
            if got:
                break
        if not got:
            left.append((ref, p, (at, end)))
            continue
        out.append({"net": net, "pts": got, "w": w})
        for k, (x, y) in enumerate(zip(got, got[1:])):
            S._add(("exit", net, ref, k), S.G.Ob("track", net, [layer], ("seg", x, y, w / 2), M._clr(net), M.hole_clr))
    return out, left


def lay(src, dst, cons_path=None):
    """choose and write the exits of a placed board. -> {"before", "after", "laid", "no_room"}; `dst` is written in every case."""
    from . import constraints as C, hrgeom as G, netclass as NC, routediag as RD
    from .projfile import save_board
    cons = C.load(cons_path) if cons_path else {}
    B = RD.load(src)
    cls = NC.classify(B, cons)
    edges = [e for e in RN.board_edges(B, cls) if cls.get(e[0], {}).get("class") not in ("pair", "rf", "switch_node")]
    if not edges:
        import shutil
        shutil.copyfile(src, dst)
        return {"before": 0, "after": 0, "laid": 0, "no_room": 0}
    laid = {s["net"] for s in B["segs"]} | {v["net"] for v in B["vias"]}              # a net with copper keeps the way out it has
    geometry = rows(B)
    opts = options(B, edges, geometry=geometry, only={e[0] for e in edges} - laid)
    made = [opts, *table(edges, opts)]
    M, shut, best = G.Model(src, cons_path, refill=False), set(), None
    for _ in range(ROUNDS):                                        # what has no room is off the table and everybody chooses again
        pick, opts, rec = choose(B, edges, shut=shut, made=made)
        todo, left = plan(M, B, edges, pick, opts, lambda n: M.net_rule(n)["width"], geometry=geometry)
        if not left:
            best = (todo, rec)
            break
        shut |= set(left)
    todo, rec = best or ([], dict(rec, after=rec["before"]))        # a plan with holes in it is no plan
    pcbnew, b = M.pcbnew, M.b
    for t in todo:
        for p, q in zip(t["pts"], t["pts"][1:]):
            s = pcbnew.PCB_TRACK(b)
            s.SetStart(pcbnew.VECTOR2I(*(int(round(x * 1e6)) for x in p)))
            s.SetEnd(pcbnew.VECTOR2I(*(int(round(x * 1e6)) for x in q)))
            s.SetWidth(int(round(t["w"] * 1e6)))
            s.SetLayer(M.lid["F.Cu"])
            s.SetNet(b.FindNet(t["net"]))
            b.Add(s)
    save_board(pcbnew, b, dst)
    return dict(rec, laid=len(todo), no_room=len(shut))
