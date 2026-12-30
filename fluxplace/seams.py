"""Cut lines for `stretch --cuts`: a board that grows without losing its tracks.

Parts that each move a little of their own accord shear the tracks between them: on a dense board half of them no longer fit.  A cut keeps
them.  It is a line from edge to edge that runs between the parts; all that lies beyond it moves out as one body, by the same whole steps, and
a track that crosses it gets a straight piece of that length.  Along a line that runs level nothing comes closer to anything; where it climbs,
tracks that cross it there may, so climbing costs.  The line is drawn to pass where the last route left connections open: there the room
opens, on every layer at once.

A line is one number per column of a grid (`h`, between two grid points), found as the cheapest way across.  All lines are drawn one after
the other on the board as the lines before have left it."""
import math

BODY = 0.3                  # what a line pays for each step inside a part: it goes round where that costs little
TIED = 60.0                 # the same between two parts that must stay together, and in a part that broke a rule
KEPT = 4000.0               # past a part that must stay on its side
CLIMB = 0.1                 # each step up or down, and as much again for every layer with copper there
JAM = 60.0                  # what a line gets for passing an open connection
NEAR = 1.0                  # mm: how close it passes to count
REST = 0.25                 # what an open connection still counts for the next line


class Ground:
    """The board as the lines see it: points along (`u`) and across (`v`) a line, in steps of the grid from the corner."""

    def __init__(self, bbox, step):
        self.x0, self.y0, self.step = bbox[0], bbox[1], step
        self.nx, self.ny = (int(round((bbox[k + 2] - bbox[k]) / step)) + 1 for k in (0, 1))


def line(cost, climb, most=4):
    """The cheapest way from the first column to the last -> h[column].  `cost[u, v]`: between point v and v + 1 of column u;
    `climb[u, v]`: for each step up or down there."""
    import numpy as np
    nu, nv = cost.shape
    best, frm = cost[0].copy(), np.zeros((nu, nv), np.int8)
    for u in range(1, nu):
        now, by = best.copy(), np.zeros(nv, np.int8)
        run = np.concatenate([[0.0], np.cumsum(climb[u])])
        for d in range(1, most + 1):
            steep = d * d / 2.0 + 0.5            # one step a column is 45 degrees; steeper brings the tracks that cross it together
            a = best[:-d] + (run[d:-1] - run[:-d - 1]) * steep / d
            m = a < now[d:]
            now[d:][m], by[d:][m] = a[m], d
            a = best[d:] + (run[d:-1] - run[:-d - 1]) * steep / d
            m = a < now[:-d]
            now[:-d][m], by[:-d][m] = a[m], -d
        best, frm[u] = now + cost[u], by
    h = np.zeros(nu, int)
    h[-1] = int(best.argmin())
    for u in range(nu - 1, 0, -1):
        h[u - 1] = h[u] - frm[u, h[u]]
    return h, float(best.min())


def plan(g, ax, out, bodies, stays, goes, copper, stuck, ties=(), sore=()):
    """One line.  `ax`: the axis things move along (1: the line runs across, things beyond it go up or down), `out`: -1 towards the low edge, +1 the
    high one.  `bodies`: [(x0, y0, x1, y1)], `stays` / `goes`: boxes that must lie on the near / far side, `copper[ix, iy]`: layers with copper,
    `stuck`: [(x, y, weight)], `ties`: [((x, y), (x, y))] no line comes between, `sore`: bodies no line may cut. -> h per column"""
    import numpy as np
    o, st = 1 - ax, g.step
    zero = (g.x0, g.y0)
    shape = (g.nx, g.ny) if ax == 1 else (g.ny, g.nx)
    cost = np.zeros((shape[0], shape[1] - 1), np.float32)
    lay = copper if ax == 1 else copper.T

    def span(b):
        a, z = (b[o] - zero[o]) / st, (b[o + 2] - zero[o]) / st
        c, d = (b[ax] - zero[ax]) / st, (b[ax + 2] - zero[ax]) / st
        return max(0, math.ceil(a - 1e-6)), min(shape[0], math.floor(z + 1e-6) + 1), max(0, math.ceil(c - 0.5 - 1e-6)), min(shape[1] - 1, math.floor(d - 0.5 + 1e-6) + 1)
    for hard, some in ((BODY, bodies), (TIED, sore)):
        for b in some:
            i, j, k, m = span(b)
            if i < j and k < m:
                np.maximum(cost[i:j, k:m], hard, out=cost[i:j, k:m])
    for p, q in ties:
        n = max(2, int(math.dist(p, q) / st * 2))
        for t in np.linspace(0, 1, n):
            x = [p[k] + (q[k] - p[k]) * t for k in (0, 1)]
            u, v = int(round((x[o] - zero[o]) / st)), int((x[ax] - zero[ax]) / st)
            cost[max(0, u - 1):u + 2, max(0, v - 1):v + 2] = TIED
    n = int(NEAR * 2.5 / st)
    bump = np.exp(-0.5 * (np.hypot(*np.mgrid[-n:n + 1, -n:n + 1]) * st / (NEAR / 2)) ** 2).astype(np.float32)
    bump *= JAM / bump[:, n].sum()
    for x, y, w in stuck:
        p = (x, y)
        u, v = int(round((p[o] - zero[o]) / st)), int((p[ax] - zero[ax]) / st)
        a, z, c, d = max(0, u - n), min(shape[0], u + n + 1), max(0, v - n), min(shape[1] - 1, v + n + 1)
        if a < z and c < d:
            cost[a:z, c:d] -= w * bump[a - u + n:z - u + n, c - v + n:d - v + n]
    for beyond, some in ((False, stays), (True, goes)):
        for b in some:
            i, j, k, m = span(b)
            if beyond == (out > 0):              # it lies on the high side of the line: the line stays below it
                cost[i:j, max(0, k):] += KEPT
            else:
                cost[i:j, :m] += KEPT
    climb = CLIMB * (1.0 + lay[:, :-1].astype(np.float32))
    return line(cost, climb)


class Cut:
    """A line and what lies beyond it: `k` whole steps out along `ax`."""

    def __init__(self, g, ax, out, k, h):
        self.g, self.ax, self.out, self.h, self.d = g, ax, out, h, out * k * g.step

    def beyond(self, x, y):
        import numpy as np
        g, p = self.g, (np.asarray(x, float), np.asarray(y, float))
        zero = (g.x0, g.y0)
        u = np.clip(np.rint((p[1 - self.ax] - zero[1 - self.ax]) / g.step).astype(int), 0, len(self.h) - 1)
        v = zero[self.ax] + (self.h[u] + 0.5) * g.step
        return p[self.ax] > v if self.out > 0 else p[self.ax] < v

    def vec(self, on=True):
        return ((self.d, 0.0) if self.ax == 0 else (0.0, self.d)) if on else (0.0, 0.0)


def copper(B, g):
    """[ix, iy] -> on how many layers a track lies there."""
    import numpy as np
    out = np.zeros((g.nx, g.ny), np.uint8)
    by = {}
    for s in B["segs"]:
        by.setdefault(s["layer"], []).append(s)
    for segs in by.values():
        on = np.zeros_like(out, bool)
        for s in segs:
            (ax, ay), (zx, zy) = s["a"], s["b"]
            t = np.linspace(0, 1, max(1, int(max(abs(zx - ax), abs(zy - ay)) / g.step)) + 1)
            i, j = (np.rint((a + (z - a) * t - o) / g.step).astype(int) for a, z, o in ((ax, zx, g.x0), (ay, zy, g.y0)))
            on[np.clip(i, 0, g.nx - 1), np.clip(j, 0, g.ny - 1)] = True
        out += on
    return out


def lines(B, c, grp, rides, still, grow, step, number, stuck, ties, sore, log=None):
    """The cuts of one turn, in order.  `B`: the routed board, `c`: [n, 4] courtyards, `grp`: the parts of one number go as one, `rides` / `still`: which
    parts go all the way with an edge / keep their place (as in `stretch.run`), `ties`: [(i, j)] parts that must stay together, `sore`: parts no line cuts.
    -> ([Cut], beyond[cut, part])"""
    import numpy as np
    x0, y0, x1, y1 = B["bbox"]
    g = Ground(B["bbox"], step)
    lay = copper(B, g)
    c = c.copy()
    J = np.array([[x, y, 1.0] for x, y in stuck], float).reshape(-1, 3)
    area = (c[:, 2] - c[:, 0]) * (c[:, 3] - c[:, 1])
    lead = {k: int(np.flatnonzero(grp == k)[area[grp == k].argmax()]) for k in np.unique(grp)}
    first = np.array([lead[k] for k in grp])
    cuts, sides = [], []
    order = [(ax, out, e) for ax, out, e in ((1, -1, 2), (1, 1, 3), (0, -1, 0), (0, 1, 1)) if grow[e]]
    for n in range(number):
        for ax, out, e in order:
            whole = int(round(grow[e] / step))
            k = whole * (n + 1) // number - whole * n // number
            if not k:
                continue
            goes, stays = rides[:, e] & ~still[:, ax], still[:, ax]
            h, _ = plan(g, ax, out, c.tolist(), c[stays].tolist(), c[goes].tolist(), lay, J.tolist(),
                        [((c[i, :2] + c[i, 2:]) / 2, (c[j, :2] + c[j, 2:]) / 2) for i, j in ties], c[sorted(sore)].tolist())
            cut = Cut(g, ax, out, k, h)
            mid = (c[:, :2] + c[:, 2:]) / 2
            on = cut.beyond(mid[:, 0], mid[:, 1])[first]                # the largest of a group decides
            for v in (goes, stays):                                     # and what must go or stay decides for its group
                on = np.where(np.isin(grp, grp[v]), v is goes, on)
            c[:, [ax, ax + 2]] += np.where(on, cut.d, 0.0)[:, None]
            u = (np.arange(len(h)) * step + (g.x0, g.y0)[1 - ax])
            v = (g.x0, g.y0)[ax] + (h + 0.5) * step
            if len(J):
                d = np.array([np.hypot(u - p[1 - ax], v - p[ax]).min() for p in J])
                if log:
                    log(f"  cut {len(cuts) + 1}: {k} step(s) {('left', 'right')[out > 0] if ax == 0 else ('up', 'down')[out > 0]}, past {int(((d < NEAR) & (J[:, 2] > REST)).sum())} open connection(s) not passed yet")
                far = cut.beyond(J[:, 0], J[:, 1])
                J[:, ax] += np.where(far, cut.d, 0.0)
                J[d < NEAR, 2] *= REST
            cuts.append(cut)
            sides.append(on)
    return cuts, np.array(sides)


def along(cuts, a, z, ga=None, gz=None):
    """The way of a straight track from `a` to `z` after the cuts -> [(x, y), ...].  `ga`, `gz`: per cut whether the part goes in whose pad the end lies
    (None: the end is free).  Where a cut crosses the track it gets a straight piece; an end whose part goes another way than its ground does, too."""
    import numpy as np
    pts, ends = [tuple(a), tuple(z)], (ga, gz)
    for n, cut in enumerate(cuts):
        want = [None if e is None else bool(e[n]) for e in ends]
        dx, dy = cut.vec()
        new, last = [], None
        for i, (p, q) in enumerate(zip(pts, pts[1:])):
            size = max(abs(q[0] - p[0]), abs(q[1] - p[1]))
            m = max(1, int(round(size / cut.g.step)))
            free = i == len(pts) - 2 and ends[1] is None and ends[0] is not None        # count the steps from the end that lies on the grid
            s, r = (q, p) if free else (p, q)
            ux, uy = ((r[k] - s[k]) / size if size else 0.0 for k in (0, 1))
            t = np.minimum(np.arange(m + 1) * cut.g.step, size)
            t[-1] = size
            X, Y = s[0] + ux * t, s[1] + uy * t
            if free:
                X, Y = X[::-1], Y[::-1]
            X[0], Y[0], X[-1], Y[-1] = *p, *q
            on = np.atleast_1d(cut.beyond(X, Y))
            if i == 0:
                last = bool(on[0]) if want[0] is None else want[0]
                new.append((p[0] + dx * last, p[1] + dy * last))
            for x, y, o in zip(X, Y, on.tolist()):
                if o != last:
                    new += [(x + dx * last, y + dy * last), (x + dx * o, y + dy * o)]
                    last = o
            new.append((q[0] + dx * last, q[1] + dy * last))
        if want[1] is not None and want[1] != last:
            new.append((pts[-1][0] + dx * want[1], pts[-1][1] + dy * want[1]))
        out = []
        for p in new:                            # no piece of no length, no point in the middle of a straight run
            if out and math.dist(out[-1], p) < 1e-6:
                continue
            while len(out) > 1 and _straight(out[-2], out[-1], p):
                out.pop()
            out.append(p)
        pts = out if len(out) > 1 else [new[0], new[-1]]
    return pts


def _straight(a, b, c):
    u, v = (b[0] - a[0], b[1] - a[1]), (c[0] - b[0], c[1] - b[1])
    return abs(u[0] * v[1] - u[1] * v[0]) < 1e-7 and u[0] * v[0] + u[1] * v[1] > 0


def spot(cuts, p, goes=None):
    """Where a point ends up."""
    x, y = p
    for n, cut in enumerate(cuts):
        dx, dy = cut.vec(bool(cut.beyond(x, y)) if goes is None else bool(goes[n]))
        x, y = x + dx, y + dy
    return x, y
