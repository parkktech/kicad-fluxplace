"""`fluxplace stretch`: grow the board by a little and share the new room out between the parts.

Growing an edge alone puts all the new ground into a strip where nothing is needed.  Here every part goes along with the edge in
proportion to its distance from the line that stays put, so the gaps between the parts open evenly: that is where a dense board lacks
room for vias.  Turned round no part, changed side none, and the order of the parts stays as it was.

  * What keeps its place: `[stretch] hold` (globs), and every locked part that does not stand at a growing edge: hole patterns and
    plugs that a second board fits on.  What rides with the edge: the parts at it (`planopts.edge_parts`) and `[stretch] edge` (globs).
  * Parts that overlap on one side, and small parts behind a large one (its decoupling), move as one; so does each list of globs in
    `[stretch] together`.
  * One axis after the other.  A part moves at most so far that the gap to the next one ahead of it stays at least `keep_mm` (0.25), or
    as it was when it was smaller.  Not moving is always allowed, so there is always an answer.
  * A move that breaks a rule the input kept: parts that must stay near each other are tied together, others go half as far and at last
    not at all.  The result breaks no rule that held before.

Runs on a placement without copper: the first vias are set afterwards.  `[stretch.follow] REGION = "REF"` lets a named region of the
constraints go with a part; `--constraints-out` writes the constraints with the new seats (`[lock.at]`) and regions."""
import fnmatch
import json
import math
import os
import re

STEP = 0.05                 # mm; all moves are whole steps
KEEP = 0.25
BIG = 40.0                  # mm2 of courtyard: what stands behind such a part goes with it


def _groups(parts, sides, big=BIG):
    """[ref] -> group number: overlapping courtyards on one side, and small parts behind a large one."""
    import numpy as np
    refs = sorted(parts)
    c = np.array([parts[r]["court"] for r in refs], float)
    s = np.array([[k in sides[r] for k in ("F", "B")] for r in refs])
    area = (c[:, 2] - c[:, 0]) * (c[:, 3] - c[:, 1])
    mid = (c[:, :2] + c[:, 2:]) / 2
    top = list(range(len(refs)))

    def find(i):
        while top[i] != i:
            top[i] = top[top[i]]
            i = top[i]
        return i
    for i in range(len(refs)):
        over = (np.minimum(c[:, 2], c[i, 2]) - np.maximum(c[:, 0], c[i, 0]) > 1e-3) & (np.minimum(c[:, 3], c[i, 3]) - np.maximum(c[:, 1], c[i, 1]) > 1e-3)
        with_ = over & (s & s[i]).any(1)
        if area[i] >= big:
            with_ |= (area < area[i] / 4) & (mid[:, 0] > c[i, 0]) & (mid[:, 0] < c[i, 2]) & (mid[:, 1] > c[i, 1]) & (mid[:, 1] < c[i, 3])
        for j in np.flatnonzero(with_):
            top[find(int(j))] = find(i)
    return refs, np.array([find(i) for i in range(len(refs))]), c, s


def _solve(c, s, grp, want, ax, keep, lead, step=STEP):
    """Whole steps per part along axis `ax`, as near to `want` as the parts ahead allow.  A group goes as far as its slowest part,
    or as its part in `lead` (at the growing edge) when it has one."""
    import numpy as np
    o = 1 - ax
    A, Z, L = [], [], []
    for i in range(len(c)):                      # i lies before j along the axis and shares its band across it
        j = np.flatnonzero((np.minimum(c[:, o + 2], c[i, o + 2]) - np.maximum(c[:, o], c[i, o]) > -keep) & (s & s[i]).any(1)
                           & (c[:, ax] >= c[i, ax + 2] - 1e-3) & (grp != grp[i]))
        gap = c[j, ax] - c[i, ax + 2]
        near = gap < 2 * np.abs(want).max() * step + 2 * keep
        A += [i] * int(near.sum())
        Z += j[near].tolist()
        L += np.floor((np.maximum(0.0, gap[near] - keep) + 1e-6) / step).tolist()
    A, Z, L = grp[np.array(A, int)], grp[np.array(Z, int)], np.array(L, int)
    g = np.zeros(len(c), int)
    for k in np.unique(grp):
        m = grp == k
        w = want[m & lead] if (m & lead).any() and want[m].all() else want[m]
        g[k] = w[np.abs(w).argmin()]
    while len(A):
        bad = g[A] - g[Z] > L
        if not bad.any():
            break
        a, z, l = A[bad], Z[bad], L[bad]
        new = g.copy()
        fwd = g[a] > 0                           # the one behind waits; where it does not move forward, the one ahead comes back less far
        np.minimum.at(new, a[fwd], np.maximum(0, g[z[fwd]] + l[fwd]))
        np.maximum.at(new, z[~fwd], np.minimum(0, g[a[~fwd]] - l[~fwd]))
        g = new
    return g[grp]


def jams(path):
    """Where the last route left connections open: the `sealed ... at X,Y` lines of its `<board>.autoroute.txt` -> [(x, y)]."""
    with open(path, errors="replace") as fh:
        at = [(float(m[1]), float(m[2])) for m in re.finditer(r"^sealed .* at (-?[\d.]+),(-?[\d.]+) \S+$", fh.read(), re.M)]
    if not at:
        raise SystemExit(f"stretch: {path} names no open connection; give the .autoroute.txt beside a board that `route` left unfinished")
    return at


def _shares(B, mid, line, dense, stuck=None, cell=2.0, wide=6.0, low=0.15):
    """How much of the growth of its side each part goes along, 0 at the line that stays put, 1 at the edge -> (n, 2).
    The room goes where pins without a hole stand closer than `dense` per cm2: the ground across a part counts by what is above that, so
    the gaps open there and hardly elsewhere.  With `stuck`, the places the last route left open, their number counts instead of the pins.
    `wide`: mm over which the density is smoothed, `low`: what the ground counts at least."""
    import numpy as np
    x0, y0, x1, y1 = B["bbox"]
    nx, ny = (max(2, int(math.ceil((b - a) / cell))) for a, b in ((x0, x1), (y0, y1)))
    pins = np.zeros((nx, ny))
    if stuck:
        dense, low = 0.0, 0.05
    for x, y in stuck or [(q["x"], q["y"]) for p in B["parts"].values() for q in p["pads"] if not q.get("drill")]:
        i, j = int((x - x0) // cell), int((y - y0) // cell)
        if 0 <= i < nx and 0 <= j < ny:
            pins[i, j] += 1
    k = np.exp(-0.5 * (np.arange(-3 * wide, 3 * wide + 1e-9, cell) / wide) ** 2)
    full = np.ones_like(pins)
    for ax in (0, 1):
        pins, full = (np.apply_along_axis(lambda v: np.convolve(v, k)[len(k) // 2:][:len(v)], ax, m) for m in (pins, full))
    over = np.maximum(0.0, pins / full / (cell * cell / 100.0) - dense)
    over = over / max(1e-9, over.max()) + low
    out = np.zeros((len(mid), 2))
    for ax, a in ((0, x0), (1, y0)):
        m = over if ax == 0 else over.T
        run = np.vstack([np.zeros(m.shape[1]), np.cumsum(m, 0)])                    # from the low edge up to each step
        step = np.arange(run.shape[0]) * cell
        for i, c in enumerate(mid):
            col = run[:, min(m.shape[1] - 1, max(0, int((c[1 - ax] - (y0, x0)[ax]) // cell)))]
            at, on = np.interp(c[ax] - a, step, col), np.interp(line[ax] - a, step, col)
            whole = on if c[ax] < line[ax] else col[-1] - on
            out[i, ax] = min(1.0, abs(at - on) / max(1e-9, whole))
    return out


def _owned(B, cons, spec):
    """The support parts with the pin each one serves, taken once: which pin is nearest may change on the way, whose part it is does not."""
    from . import clusters as CL, intent as IT
    if not IT.enabled(cons):
        return []
    it = IT.items(B, cons)
    # a `near` rule takes the place of the limit only when it is a hard one, as in the check before the route: a wish does not
    out = IT.near_refs({"near": [n for n in it["near"] if n["hard"]]}) | set(it["support"]["waive"])
    return [(c["ic"], s) for c in CL.build(B, cons, spec)[0] for s in c["supports"] if s["ref"] not in out and (s["sure"] or s["how"] == "spread")]


def _broken(B, cons, spec, owned):
    """{(kind, what): (how far off, the parts it names, whether they belong together)}: the rules that do not hold."""
    from . import clusters as CL, intent as IT, legality as LGL
    out, P = {}, B["parts"]
    for kind, v in LGL.Legal(B, cons).issues().items():
        for d in v:
            out[(kind, d)] = (0.0, {x.split(".")[0] for x in re.split(r"[/ ]", d)} & set(P), False)
    if not IT.enabled(cons):
        return out
    for r in IT.check(B, cons, spec, only_kinds=("edge", "near", "away", "region", "group")):
        if r["met"] is not False:
            continue
        if r["kind"] == "region":                # one entry for each part in it: a new one must not hide behind an old one
            for ref in r["refs"]:
                out[("region", f"{r['name']}: {ref}")] = (0.0, {ref} & set(P), False)
        else:
            off = float(r["value"]) * (-1 if r["kind"] == "away" else 1)
            out[(r["kind"], r["name"])] = (off, set(r["refs"]) & set(P), r["kind"] in ("near", "group"))
    for ic, x in owned:
        a = next(p for p in P[x["ref"]]["pads"] if p["num"] == x["via"])
        z = next(p for p in P[ic]["pads"] if p["num"] == x["pad"])
        d = CL.support_dist(x, a, z, CL.HALO_MM if CL._pitch(P[ic]) <= 0.5 else 0.0)
        if x["how"] == "near":                   # it serves this pin only as long as the pin lies within the limit, pad to pad: past it, it is counted to another part
            d = max(d, math.hypot(a["x"] - z["x"], a["y"] - z["y"]))
        if d > x["limit"] + 1e-6:
            out[("support", f"{x['ref']} - {ic}")] = (d, {x["ref"], ic}, True)
    return out


def _tracks(text):
    """(start, end, kind) of every track, arc and via of the board itself."""
    from . import boardwrite as BW
    return [(s, e, m[1]) for s, e in BW._children(text, 0, BW._end(text, text.index("("))) for m in [re.match(r"\((segment|arc|via)\s", text[s:s + 10])] if m]


_AT = re.compile(r"\((start|mid|end|at)\s+(-?[\d.]+)\s+(-?[\d.]+)")


def carry(text, B, by, step):
    """The text with every track and via of the board gone along with the parts.  `B`: the board as it was, `by`: {ref: (dx, dy)}.
      * What ends in a pad of its net goes with that part, to the micrometre.
      * Locked copper that hangs on parts which all go the same way goes with them as one piece: a via beside its pin, a laid pair.
      * All else goes with the ground between the parts, their moves weighed by how near they stand, in whole steps.  With the step
        equal to the grid of the router its tracks stay on that grid, and only where the ground opens does one lie apart from the next.
    The result is a board to go on from, not a finished one: tracks may have come too close to each other or to a pad."""
    import numpy as np
    x0, y0, x1, y1 = B["bbox"]
    P, cell, reach = B["parts"], 0.5, 12.0
    nx, ny = int((x1 - x0) / cell) + 2, int((y1 - y0) / cell) + 2
    top, low = np.zeros((nx, ny, 2)), np.full((nx, ny), 1e-12)
    X, Y = x0 + np.arange(nx) * cell, y0 + np.arange(ny) * cell
    for ref in sorted(P):
        a = P[ref]["court"]
        i0, i1 = (min(nx, max(0, int((v - x0) / cell))) for v in (a[0] - reach, a[2] + reach))
        j0, j1 = (min(ny, max(0, int((v - y0) / cell))) for v in (a[1] - reach, a[3] + reach))
        if i0 >= i1 or j0 >= j1:
            continue
        dx = np.maximum(0, np.maximum(a[0] - X[i0:i1], X[i0:i1] - a[2]))[:, None]
        dy = np.maximum(0, np.maximum(a[1] - Y[j0:j1], Y[j0:j1] - a[3]))[None, :]
        w = 1.0 / (np.hypot(dx, dy) + 0.2) ** 3
        top[i0:i1, j0:j1] += w[..., None] * np.array(by.get(ref, (0.0, 0.0)), float)
        low[i0:i1, j0:j1] += w
    ground = np.round(top / low[..., None] / step) * step
    pads = {}
    for ref in sorted(P):
        for q in P[ref]["pads"]:
            for i in range(int((q["x"] - q["ex"]) // 1), int((q["x"] + q["ex"]) // 1) + 1):
                for j in range(int((q["y"] - q["ey"]) // 1), int((q["y"] + q["ey"]) // 1) + 1):
                    pads.setdefault((q["net"], i, j), []).append((ref, q))

    def pad(net, x, y, lays):
        for ref, q in pads.get((net, int(x // 1), int(y // 1)), ()):
            if abs(x - q["x"]) <= q["ex"] + 1e-3 and abs(y - q["y"]) <= q["ey"] + 1e-3 and (lays is None or lays & q["layers"]):
                return ref
        return None
    names = dict(re.findall(r'^\s*\(net (\d+) "([^"]*)"\)', text, re.M))        # boards before KiCad 10 number their nets
    rows, seat = [], {}                                  # a point of a net is one point on every layer
    for s, e, kind in _tracks(text):
        node = text[s:e]
        net = (re.search(r'\(net\s+(?:\d+\s+)?"((?:[^"\\]|\\.)*)"', node) or re.search(r"\(net\s+(\d+)", node) or [None, ""])[1]
        net = names.get(net, net)
        lays = None if kind == "via" else set(re.findall(r'\(layer\s+"([^"]+)"', node))
        pts = [(net, float(a), float(b)) for _k, a, b in _AT.findall(node)]
        rows.append((s, e, pts, "(locked yes)" in node))
        for k in pts:
            if seat.get(k) is None:
                seat[k] = pad(k[0], k[1], k[2], lays)
    up = {k: k for k in seat}

    def find(k):
        while up[k] != k:
            up[k] = up[up[k]]
            k = up[k]
        return k
    held = {k for _s, _e, pts, lock in rows if lock for k in pts}
    for _s, _e, pts, lock in rows:
        if lock:
            for k in pts[1:]:
                up[find(k)] = find(pts[0])
    to = {k: tuple(by.get(r, (0.0, 0.0))) for k, r in seat.items() if r}
    ways = {}
    for k in held & set(to):
        ways.setdefault(find(k), set()).add(to[k])
    for k in held - set(to):
        w = ways.get(find(k), ())
        if len(w) == 1:
            to[k] = next(iter(w))
    new, last = [], 0
    for s, e, pts, _lock in rows:
        it = iter(pts)

        def put(m):
            k = next(it)
            d = to.get(k)
            if d is None:
                d = ground[min(nx - 1, max(0, int(round((k[1] - x0) / cell)))), min(ny - 1, max(0, int(round((k[2] - y0) / cell))))]
            return f"({m[1]} {_num(k[1] + float(d[0]))} {_num(k[2] + float(d[1]))}"
        new += [text[last:s], _AT.sub(put, text[s:e])]
        last = e
    return "".join(new) + text[last:]


def _num(v):
    return f"{v:.6f}".rstrip("0").rstrip(".")


def run(board, cons, spec, grow, out, split=None, keep=KEEP, log=print, stuck=None, step=STEP, copper=False, routed=None, routed_out=None):
    """Writes `out`; -> {"moves", "held", "grow", "rounds"}.  `copper`: the tracks of the board go along (`carry`).  `routed`: a routed
    board of the same placement; it is stretched just the same, tracks and all, into `routed_out`."""
    import numpy as np
    from . import boardwrite as BW, legality as LGL, planopts as PO, routediag as RD
    B = RD.load(board)
    P = B["parts"]
    cfg = (cons or {}).get("stretch") or {}
    gl, gr, gt, gb = grow
    text = open(board, errors="surrogateescape").read()
    laid = bool(re.search(r"^\s*\((segment|via|arc)\s", text, re.M))
    if laid and not copper:
        raise SystemExit("stretch: the board has tracks or vias; run it on the placement, before the fanout, or with --copper to take them along")
    if (copper or routed) and any(abs(v / step - round(v / step)) > 1e-3 for v in grow):
        raise SystemExit(f"stretch: with tracks the board grows by whole steps of {step:g} mm: " + ",".join(f"{round(v / step) * step:g}" for v in grow))
    if routed:
        R = RD.load(routed)["parts"]
        off = sorted(r for r in set(P) | set(R) if r not in P or r not in R or math.dist(P[r]["pos"], R[r]["pos"]) > 1e-3 or P[r]["side"] != R[r]["side"])
        if off:
            raise SystemExit(f"stretch: {routed} is not a route of this placement: {len(off)} part(s) stand elsewhere, " + ", ".join(off[:8]))
    x0, y0, x1, y1 = B["bbox"]
    line = list(split or cfg.get("split") or (None, None))
    line = [line[0] if line[0] is not None else (x1 if gl and not gr else x0 if not gl else x0 + (x1 - x0) * gl / (gl + gr)),
            line[1] if line[1] is not None else (y1 if gt and not gb else y0 if not gt else y0 + (y1 - y0) * gt / (gt + gb))]
    L0 = LGL.Legal(B, cons)
    sides = {r: L0.M.sides(r) for r in P}
    refs, grp, c, s = _groups(P, sides, float(cfg.get("big_mm2", BIG)))
    n = len(refs)
    at = {r: i for i, r in enumerate(refs)}
    for names in cfg.get("together", []):        # one body by order
        g = sorted({int(grp[i]) for i, r in enumerate(refs) if any(fnmatch.fnmatch(r, x) for x in names)})
        if g:
            grp[np.isin(grp, g)] = g[0]
    fit = lambda key: np.array([any(fnmatch.fnmatch(r, g) for g in cfg.get(key, [])) for r in refs])
    ep = PO.edge_parts(B, cons)
    rides = np.zeros((n, 4), bool)
    for i, r in enumerate(refs):
        if r in ep:
            rides[i] = ep[r]
    for i in np.flatnonzero(fit("edge")):        # to the nearest growing edge
        d = [c[i, 0] - x0 if gl else 1e9, x1 - c[i, 2] if gr else 1e9, c[i, 1] - y0 if gt else 1e9, y1 - c[i, 3] if gb else 1e9]
        rides[i, int(np.argmin(d))] = True
    hold = fit("hold")
    locked = np.array([bool(P[r].get("locked")) for r in refs]) & ~(rides & (np.array(grow) > 0)).any(1)
    hold |= locked
    rides[hold] = False
    still = np.stack([hold | fit("hold_x"), hold | fit("hold_y")], 1)
    share = np.ones((n, 2))                       # what is left of the wish after a broken rule
    dense = cfg.get("dense")
    far = _shares(B, (c[:, :2] + c[:, 2:]) / 2, line, float(dense or 0), stuck) if dense or stuck else None
    owned = _owned(B, cons, spec)
    was = _broken(B, cons, spec, owned)
    log(f"stretch: {n} parts in {len(np.unique(grp))} groups, {int(hold.sum())} keep their place, lines x {line[0]:.2f} y {line[1]:.2f}; {len(was)} rule(s) broken before"
        + (" (" + ", ".join(f"{k} {sum(1 for x in was if x[0] == k)}" for k in sorted({x[0] for x in was})) + ")" if was else ""))
    corners = _corners(text, B)
    pos = {r: (P[r]["pos"][0], P[r]["pos"][1], P[r]["angle"]) for r in refs}
    for turn in range(1, 40):
        cc, mv = c.copy(), np.zeros((n, 2), int)
        for ax, (lo, hi) in enumerate(((gl, gr), (gt, gb))):
            if not (lo or hi):
                continue
            a, z = (x0, x1) if ax == 0 else (y0, y1)
            mid = (c[:, ax] + c[:, ax + 2]) / 2
            w = np.where(mid < line[ax], -lo * (line[ax] - mid) / max(1e-9, line[ax] - a), hi * (mid - line[ax]) / max(1e-9, z - line[ax]))
            if far is not None:
                w = np.where(mid < line[ax], -lo, hi) * far[:, ax]
            w[rides[:, 2 * ax]] = -lo
            w[rides[:, 2 * ax + 1]] = hi
            w[still[:, ax]] = 0
            lead = (rides[:, 2 * ax] | rides[:, 2 * ax + 1]) & ~still[:, ax]
            mv[:, ax] = _solve(cc, s, grp, np.fix(w * share[:, ax] / step + np.sign(w) * 1e-6).astype(int), ax, keep, lead, step)
            cc[:, [ax, ax + 2]] += mv[:, [ax]] * step
        moves = {r: (round(pos[r][0] + mv[i, 0] * step, 6), round(pos[r][1] + mv[i, 1] * step, 6), pos[r][2]) for i, r in enumerate(refs)}
        # an inner corner of the outline (a recess for a plug) goes with the part that stands in it, at the edge or not
        by = [{}, {}]
        for q in corners:
            d = np.maximum(np.maximum(c[:, 0] - q[0], q[0] - c[:, 2]), np.maximum(c[:, 1] - q[1], q[1] - c[:, 3]))
            i = int(np.argmin(np.where(rides.any(1) | hold, d, 1e9)))
            for ax in (0, 1):
                was_ = by[ax].get(q[ax])
                if was_ is None or d[i] < was_[0]:
                    by[ax][q[ax]] = (d[i], mv[i, ax] * step if d[i] < 2.0 else 0.0)
        go = lambda ax, a, z, lo, hi: lambda v: v - lo if abs(v - a) < 1e-3 else v + hi if abs(v - z) < 1e-3 else v + by[ax].get(round(v, 3), (0, 0.0))[1]
        grown = PO.grow_text(text, B, grow, cons, outline=(go(0, x0, x1, gl, gr), go(1, y0, y1, gt, gb)))
        new, _ = BW.apply_moves(grown, moves)
        with open(out, "w", errors="surrogateescape") as fh:
            fh.write(new)
        now_cons = follow(cons, cfg, {r: mv[i] * step for i, r in enumerate(refs)})
        bad = {k: v for k, v in _broken(RD.load(out), now_cons, spec, owned).items() if k not in was or v[0] > was[k][0] + STEP / 2}
        if not bad:
            break
        tied = 0                                 # parts that belong together move together; what breaks a rule otherwise goes less far
        less = set()
        for (kind, what), (_off, who, tie) in bad.items():
            to = next((r for n_, r in (cfg.get("follow") or {}).items() if r in at and (f" in {n_}" in what + " " or what.startswith(n_ + ":"))), None)
            if to:                               # in the way of a region that goes with a part: it goes with that part too
                who, tie = who | {to}, True
            g = {int(grp[at[r]]) for r in who}
            if tie and len(g) > 1:
                grp[np.isin(grp, sorted(g))] = min(g)
                tied += 1
            else:
                less |= who
        hit = np.isin(grp, grp[[at[r] for r in sorted(less)]]) & (mv != 0).any(1) & ~rides.any(1) if less else np.zeros(n, bool)
        log(f"  turn {turn}: {len(bad)} rule(s) newly broken, {tied} times parts tied together, {int(hit.sum())} parts go less far: " + ", ".join(f"{k[0]} {k[1]}" for k in sorted(bad)[:6]))
        if not tied and not hit.any() or turn > 30:
            os.remove(out)
            raise SystemExit("stretch: a rule breaks although the parts it names have not moved: " + "; ".join(f"{k[0]} {k[1]}" for k in sorted(bad)[:12]))
        share[hit] = np.where(share[hit] > 0.3, share[hit] / 2, 0.0)
    by_ref = {r: (mv[i] * step).tolist() for i, r in enumerate(refs) if mv[i].any()}
    if laid:
        with open(out, "w", errors="surrogateescape") as fh:
            fh.write(carry(new, B, by_ref, step))
    if routed:
        text = open(routed, errors="surrogateescape").read()
        new, _ = BW.apply_moves(PO.grow_text(text, B, grow, cons, outline=(go(0, x0, x1, gl, gr), go(1, y0, y1, gt, gb))), moves)
        with open(routed_out, "w", errors="surrogateescape") as fh:
            fh.write(carry(new, B, by_ref, step))
    d = np.abs(mv) * step
    return {"grow": list(grow), "turns": turn, "moves": {r: [round(float(v) * step, 3 if step == STEP else 6) for v in mv[i]] for i, r in enumerate(refs) if mv[i].any()},
            "held": int(hold.sum()), "moved": int((mv != 0).any(1).sum()), "mean_mm": [round(float(v), 3) for v in d.mean(0)], "constraints": now_cons}


def _corners(text, B):
    """The corner points of the outer outline."""
    from . import boardwrite as BW, planopts as PO
    nodes = [(s, e) for s, e in BW._children(text, 0, BW._end(text, text.index("("))) if text.startswith("(gr_", s) and '"Edge.Cuts"' in text[s:e]]
    outer = PO._outer_loop_items(text, B, nodes)
    return sorted({(round(float(a), 3), round(float(b), 3)) for i, (s, e) in enumerate(nodes) if i in outer for _k, a, b in PO._PT.findall(text[s:e])})


def follow(cons, cfg, by):
    """The constraints with the regions of `[stretch.follow]` moved with their parts."""
    import copy
    to = cfg.get("follow") or {}
    out = copy.copy(cons or {})
    if to and (out.get("intent") or {}).get("region"):
        out["intent"] = dict(out["intent"])
        out["intent"]["region"] = [dict(r, rect=shift(r["rect"], by[to[r["name"]]])) if r.get("name") in to and to[r["name"]] in by else r
                                   for r in out["intent"]["region"]]
    return out


def shift(rect, d):
    return [round(float(v) + float(d[k % 2]), 4) for k, v in enumerate(rect)]


def constraints_text(text, cons, moves, cfg):
    """The constraints file with the new seats and regions; everything else stays letter by letter."""
    def seat(m):
        d = moves.get(m.group(2).strip('"'))
        if not d:
            return m.group(0)
        v = m.group(4).split(",")
        return m.group(1) + m.group(2) + m.group(3) + ", ".join([f"{round(float(v[0]) + d[0], 4):g}", f"{round(float(v[1]) + d[1], 4):g}"] + [x.strip() for x in v[2:]]) + "]"
    m = re.search(r"^\[lock\.at\]", text, re.M)
    if m:
        e = re.search(r"^\[", text[m.end():], re.M)
        e = m.end() + e.start() if e else len(text)
        text = text[:m.end()] + re.sub(r'^(\s*)("?[\w.+-]+"?)(\s*=\s*\[)([^\]]*)\]', seat, text[m.end():e], flags=re.M) + text[e:]
    for name, ref in (cfg.get("follow") or {}).items():
        if ref not in moves:
            continue
        for b in re.finditer(r"^\[\[intent\.region\]\].*?(?=^\[|\Z)", text, re.M | re.S):
            if re.search(r'^\s*name\s*=\s*"' + re.escape(name) + '"', b.group(0), re.M):
                new = re.sub(r"(^\s*rect\s*=\s*)\[([^\]]*)\]", lambda q: q.group(1) + str(shift(q.group(2).split(","), moves[ref])), b.group(0), count=1, flags=re.M)
                text = text[:b.start()] + new + text[b.end():]
                break
    return text


def cmd_stretch(a):
    from . import plancli as PC
    cons, spec = PC._ctx(a)
    grow = tuple(float(v) for v in a.grow.split(","))
    if len(grow) != 4 or min(grow) < 0 or not any(grow):
        raise SystemExit("--grow needs four numbers L,R,T,B (mm), at least one above 0")
    if bool(a.routed) != bool(a.routed_out):
        raise SystemExit("stretch: --routed and --routed-out go together")
    if a.routed and os.path.abspath(a.routed_out) in {os.path.abspath(v) for v in (a.routed, a.board, a.out)}:
        raise SystemExit("stretch never overwrites its input: give another --routed-out")
    if os.path.abspath(a.out) == os.path.abspath(a.board):
        raise SystemExit("stretch never overwrites its input: give another --out")
    r = run(a.board, cons, spec, grow, a.out, split=[None if v in ("", "-") else float(v) for v in a.split.split(",")] if a.split else None, keep=a.keep,
            stuck=jams(a.jams) if a.jams else None, step=a.step, copper=a.copper, routed=a.routed, routed_out=a.routed_out)
    r.pop("constraints")
    cfg = (cons or {}).get("stretch") or {}
    if a.constraints_out:
        with open(a.constraints_out, "w") as fh:
            fh.write(constraints_text(open(a.constraints).read(), cons, r["moves"], cfg))
    with open(os.path.splitext(a.out)[0] + ".stretch.json", "w") as fh:
        json.dump(r, fh, indent=1)
    print(f"stretch: OK (exit 0) - grown L {grow[0]:g} R {grow[1]:g} T {grow[2]:g} B {grow[3]:g} mm, {r['moved']} parts moved, "
          f"on average {r['mean_mm'][0]:.2f} mm across and {r['mean_mm'][1]:.2f} mm up or down, {r['turns']} turn(s), no rule newly broken")


def add_parser(sub):
    p = sub.add_parser("stretch", help="grow the board; a little, the new room shared out between the parts (placement without copper)")
    p.add_argument("board")
    p.add_argument("--constraints", default=None)
    p.add_argument("--spec", default=None)
    p.add_argument("--grow", required=True, help="L,R,T,B mm")
    p.add_argument("--split", default=None, help="X,Y of the lines that stay put (default: by the share of each side)")
    p.add_argument("--keep", type=float, default=KEEP, help="gap between courtyards that is never closed further, mm (0.25)")
    p.add_argument("--jams", default=None, help="the .autoroute.txt of the last route of this placement: the room goes where it left connections open")
    p.add_argument("--out", required=True)
    p.add_argument("--step", type=float, default=STEP, help="parts move by whole steps of this, mm (0.05); with tracks: the grid of the router, so that they stay on it")
    p.add_argument("--copper", action="store_true", help="the tracks and vias of the board go along with the parts")
    p.add_argument("--routed", default=None, help="a routed board of this very placement, stretched the same way: the `[flow.autoroute] start` of the next route")
    p.add_argument("--routed-out", default=None)
    p.add_argument("--constraints-out", default=None, help="constraints with the new seats and regions")
    p.set_defaults(fn=cmd_stretch)
