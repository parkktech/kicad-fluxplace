"""The one ratsnest: which pads of a net are joined, and how many of those joins cross.  Used by the pre-route gate (preroute.py)
and by the module placer (floorplan2.py), so a placement is searched and judged by the same topology.

Topology: the Euclidean minimum spanning tree over the PADS of a net.  Equal distances are ordered by the pads' identity
(reference, pad number, occurrence), never by coordinates: turning or moving the whole board keeps every edge, and so does saving
the file with its footprints in another order.  Crossing: proper intersection of two edges of different nets; a touch (an end on
the other edge, a shared point, collinear edges) is not a crossing, with a tolerance, so a quarter turn cannot change the count.

`Net` (below) is the incremental form for a search: a net with n pads always has n - 1 edges, so every net owns a fixed slice
of the edge arrays; a move rebuilds only the nets of the moved modules and counts only their crossings.  The step before a move is
kept, so a rejected move costs almost nothing.  `Net.count()` is an integer equal to a full recount at every step (tests).
"""
import math

from . import lazy
np = lazy.module("numpy", globals(), "np")

from . import nativeplan as NP

EPS = 1e-9            # orientation tolerance, relative to the two edge lengths (sine of the angle)
Q = 1e6               # distances equal to the nanometre are a tie


def mst(pts, ids=None):
    """[(i, j)] spanning tree over pts [(x, y)]; ties by ids (default: the index).  i is the end with the smaller id."""
    n = len(pts)
    if n < 2:
        return []
    ids = list(range(n)) if ids is None else ids
    if n == 2:
        return [(0, 1) if ids[0] <= ids[1] else (1, 0)]
    rank = {k: r for r, k in enumerate(sorted(range(n), key=lambda k: ids[k]))}
    start = min(range(n), key=rank.get)
    far = (math.inf, 0, 0)
    best, par = [far] * n, [start] * n
    todo = [k for k in range(n) if k != start]
    i, out = start, []
    while todo:
        xi, yi, ri = pts[i][0], pts[i][1], rank[i]
        for k in todo:
            rk = rank[k]
            key = (round(math.hypot(xi - pts[k][0], yi - pts[k][1]) * Q), ri if ri < rk else rk, rk if ri < rk else ri)
            if key < best[k]:
                best[k], par[k] = key, i
        i = min(todo, key=best.__getitem__)
        todo.remove(i)
        out.append((par[i], i) if rank[par[i]] < rank[i] else (i, par[i]))
    return out


def pad_ids(pads):
    """stable identity of each pad of a list (one net or a board): (ref, number, occurrence of that number on that part)."""
    seen, out = {}, []
    for p in pads:
        k = (str(p["ref"]), str(p["num"]))
        seen[k] = seen.get(k, 0) + 1
        out.append(k + (seen[k],))
    return out


def cross_pairs(a0, a1, b0, b1):
    """bool: edge a0-a1 properly intersects b0-b1 (arrays (..., 2) that broadcast against each other)."""
    da, db, r = a1 - a0, b1 - b0, b0 - a0
    la, lb = np.hypot(da[..., 0], da[..., 1]), np.hypot(db[..., 0], db[..., 1])
    rx, ry, ax, ay, bx, by = r[..., 0], r[..., 1], da[..., 0], da[..., 1], db[..., 0], db[..., 1]
    den = ax * by - ay * bx                       # a0 + t da = b0 + u db
    t, u = rx * by - ry * bx, rx * ay - ry * ax
    par = np.abs(den) <= EPS * la * lb
    sg = np.where(den < 0, -1.0, 1.0)
    d, t, u = den * sg, t * sg, u * sg
    with np.errstate(invalid="ignore", divide="ignore"):
        ta, tb = 1e-7 * d / np.maximum(la, 1e-12), 1e-7 * d / np.maximum(lb, 1e-12)       # a tenth of a nanometre along each edge
    return ~par & (t > ta) & (t < d - ta) & (u > tb) & (u < d - tb)


def cross_matrix(a0, a1, b0, b1):
    """bool (len(a), len(b)): every edge a0-a1 against every b0-b1 (arrays n x 2)."""
    return cross_pairs(a0[:, None], a1[:, None], b0[None], b1[None])


def crossings(edges):
    """number of crossing pairs in [(net, (x, y), (x, y))], edges of one net never counted against each other."""
    if len(edges) < 2:
        return 0
    num = {}
    n = np.array([num.setdefault(e[0], len(num)) for e in edges])
    a = np.array([e[1] for e in edges], float)
    b = np.array([e[2] for e in edges], float)
    return _self_count(a, b, n)


def _self_count(a, b, n, block=512):
    """edges in the order of their left end: a block meets only the edges that start before it ends."""
    tot = 0
    left = np.minimum(a[:, 0], b[:, 0])
    o = np.argsort(left, kind="stable")                # NaN (unused slots) last
    a, b, n, left = a[o], b[o], n[o], left[o]
    right = np.maximum(a[:, 0], b[:, 0])
    for s in range(0, len(n), block):
        e = slice(s, s + block)
        top = right[e][~np.isnan(right[e])]
        if not len(top):
            break
        z = int(np.searchsorted(left, top.max(), side="right"))
        hit = cross_matrix(a[e], b[e], a[s:z], b[s:z]) & (n[e][:, None] != n[None, s:z])
        tot += int(np.triu(hit, 1).sum())
    return tot


class Net:
    """Incremental ratsnest of rigid bodies.

    body, rx, ry   per pad: the body it rides on and its offset from that body's origin (body at 0 degrees)
    net, ids       per pad: net number 0..N-1 (pads sorted by net) and stable identity
    update(X, Y, T, active) brings the edges to the poses (T in degrees, multiples of 90; KiCad sense) and returns the bodies that changed.
    mute: per net, True = spanned (corridor.py needs its edges) but not counted in the crossings.
    A pad of an inactive body is not there: the net is spanned over the others, unused slots are NaN (they cross nothing)."""

    def __init__(self, body, rx, ry, net, ids, nbody, mute=None):
        self.body, self.net = np.asarray(body, int), np.asarray(net, int)
        self.rx, self.ry = np.asarray(rx, float), np.asarray(ry, float)
        self.ids = list(ids)
        self.nbody = nbody
        nn = int(self.net.max()) + 1 if len(self.net) else 0
        self.p0 = np.searchsorted(self.net, np.arange(nn + 1))
        size = np.maximum(np.diff(self.p0) - 1, 0)
        self.e0 = np.concatenate([[0], np.cumsum(size)]).astype(int)
        m = int(self.e0[-1])
        self.a, self.b = np.full((m, 2), np.nan), np.full((m, 2), np.nan)
        self.ia, self.ib = np.full(m, -1), np.full(m, -1)                     # pad index of each end
        self.en = np.repeat(np.arange(nn), size)
        self.mute = np.zeros(m, bool) if mute is None else np.asarray(mute, bool)[self.en]
        self.wx, self.wy = np.zeros(len(self.net)), np.zeros(len(self.net))
        self.pads_of = [np.where(self.body == k)[0] for k in range(nbody)]
        self.nets_of = [np.unique(self.net[p]) for p in self.pads_of]
        self.pose = None
        self.native = None                 # nativeplan.py: where the arrays above are
        self.tot = 0
        self.old = None                    # (bodies, their poses, slots, a, b, ia, ib, pads, wx, wy, total)
        self.ranks = np.zeros(len(self.net), int)                             # per pad: the order of its identity within its net
        self.still = np.zeros(nn, bool)    # nets whose tree no move can change: two pads, or all pads on one body
        for k in range(nn):
            v = range(self.p0[k], self.p0[k + 1])
            self.still[k] = len(v) == 2 or len(set(self.body[self.p0[k]:self.p0[k + 1]])) == 1
            self.ranks[sorted(v, key=lambda p: self.ids[p])] = np.arange(len(v))

    def __getstate__(self):
        return dict(self.__dict__, native=None)

    def _pads(self, bodies):
        return np.concatenate([self.pads_of[k] for k in bodies]) if len(bodies) else np.zeros(0, int)

    def _place(self, p, X, Y, T):
        k = self.body[p]
        q = (T[k].astype(int) // 90) % 4
        c = np.array([1.0, 0.0, -1.0, 0.0])[q]
        s = np.array([0.0, 1.0, 0.0, -1.0])[q]
        self.wx[p] = X[k] + self.rx[p] * c + self.ry[p] * s
        self.wy[p] = Y[k] - self.rx[p] * s + self.ry[p] * c

    def _spans(self, nets, act):
        L = NP.lib()
        if L:
            return NP.rats_span(L, self, nets, act)
        for k in nets:
            self._span(k, act)

    def _span(self, k, act):
        p0, p1, e0, e1 = self.p0[k], self.p0[k + 1], self.e0[k], self.e0[k + 1]
        if e1 == e0:
            return
        if act is None and self.still[k] and self.ia[e0] >= 0:
            i, j = self.ia[e0:e1], self.ib[e0:e1]
            self.a[e0:e1, 0], self.a[e0:e1, 1], self.b[e0:e1, 0], self.b[e0:e1, 1] = self.wx[i], self.wy[i], self.wx[j], self.wy[j]
            return
        pads = range(p0, p1)
        if act is not None:
            pads = [p for p in pads if act[self.body[p]]]
        ed = mst([(self.wx[p], self.wy[p]) for p in pads], [self.ranks[p] for p in pads])
        n = len(ed)
        if n:
            i = np.fromiter((pads[a] for a, _ in ed), int, n)
            j = np.fromiter((pads[b] for _, b in ed), int, n)
            self.ia[e0:e0 + n], self.ib[e0:e0 + n] = i, j
            self.a[e0:e0 + n, 0], self.a[e0:e0 + n, 1] = self.wx[i], self.wy[i]
            self.b[e0:e0 + n, 0], self.b[e0:e0 + n, 1] = self.wx[j], self.wy[j]
        self.a[e0 + n:e1] = np.nan
        self.b[e0 + n:e1] = np.nan
        self.ia[e0 + n:e1] = self.ib[e0 + n:e1] = -1

    def _against(self, sl):
        """crossings of the edges in slots `sl` with every other edge, pairs inside `sl` once."""
        L = NP.lib()
        if L:
            return NP.rats_count(L, self, sl)
        sl = sl[~np.isnan(self.a[sl, 0]) & ~self.mute[sl]]
        if not len(sl):
            return 0
        a, b, n = self.a[sl], self.b[sl], self.en[sl]
        lo = np.minimum(a, b).min(0)
        hi = np.maximum(a, b).max(0)
        with np.errstate(invalid="ignore"):
            near = np.where((np.maximum(self.a, self.b) >= lo).all(1) & (np.minimum(self.a, self.b) <= hi).all(1) & ~self.mute)[0]
        hit = cross_matrix(a, b, self.a[near], self.b[near]) & (n[:, None] != self.en[near][None, :])
        mine = np.isin(near, sl)
        return int(hit.sum()) - int(hit[:, mine].sum()) // 2

    def _total(self):
        L = NP.lib()
        if L:
            return NP.rats_count(L, self)
        ok = ~np.isnan(self.a[:, 0]) & ~self.mute
        return _self_count(self.a[ok], self.b[ok], self.en[ok])

    def rebuild(self, X, Y, T, active=None):
        """everything afresh (the reference of the tests)."""
        act = np.ones(self.nbody, bool) if active is None else np.asarray(active, bool).copy()
        self._place(np.arange(len(self.net)), np.asarray(X, float), np.asarray(Y, float), np.asarray(T))
        self._spans(np.arange(len(self.e0) - 1), None if act.all() else act)
        self.pose = np.stack([np.asarray(X, float), np.asarray(Y, float), np.asarray(T, float), act.astype(float)], 1)
        self.tot = self._total()
        self.old = None
        return np.arange(self.nbody)

    def update(self, X, Y, T, active=None):
        if self.pose is None:
            return self.rebuild(X, Y, T, active)
        new = np.stack([X, Y, T, np.ones(self.nbody) if active is None else active], 1).astype(float)
        ch = np.where((new != self.pose).any(1))[0]
        if not len(ch):
            return ch
        back = ch[:0]
        if self.old is not None and (new[self.old[0]] == self.old[1]).all():       # the last move was rejected: the step before it stands again
            back, pose, sl, a, b, ia, ib, pd, wx, wy, tot = self.old
            self.a[sl], self.b[sl], self.ia[sl], self.ib[sl], self.wx[pd], self.wy[pd], self.tot = a, b, ia, ib, wx, wy, tot
            self.pose[back] = pose
            self.old = None
            ch = np.where((new != self.pose).any(1))[0]
            if not len(ch):
                return back
        if len(ch) > max(8, self.nbody // 3):
            return self.rebuild(X, Y, T, active)
        act = new[:, 3] > 0
        nets = np.unique(np.concatenate([self.nets_of[k] for k in ch]))
        sl = np.concatenate([np.arange(self.e0[k], self.e0[k + 1]) for k in nets]) if len(nets) else np.zeros(0, int)
        pd = self._pads(ch)
        old = (ch, self.pose[ch].copy(), sl, self.a[sl].copy(), self.b[sl].copy(), self.ia[sl].copy(), self.ib[sl].copy(),
               pd, self.wx[pd].copy(), self.wy[pd].copy(), self.tot)
        before = self._against(sl)
        self._place(pd, new[:, 0], new[:, 1], new[:, 2])
        al = None if act.all() else act
        self._spans(nets, al)
        self.tot += self._against(sl) - before
        self.pose[ch] = new[ch]
        self.old = old
        return np.union1d(back, ch)

    def count(self):
        return self.tot

    def count_of(self, nets):
        """the crossings the nets (numbers) take part in, a crossing between two of them once."""
        return self._against(np.concatenate([np.arange(self.e0[k], self.e0[k + 1]) for k in nets])) if len(nets) else 0


def board_edges(B, cls, also=()):
    """[(net, (x, y), (x, y))] of every signal net of a board model; rails leave by via or pour; `also`: rails that do not."""
    out = []
    for net, ps in sorted(signal_pads(B, cls, also).items()):
        for i, j in mst([(p["x"], p["y"]) for p in ps], pad_ids(ps)):
            out.append((net, *sorted(((ps[i]["x"], ps[i]["y"]), (ps[j]["x"], ps[j]["y"])))))      # one direction: the coarse router starts at the first end
    return out


def signal_pads(B, cls, also=()):
    """{net: pads} the ratsnest is drawn for: classified, not a rail, two pads or more."""
    from . import netclass as NC
    return {n: ps for n, ps in NC.net_pads(B).items() if len(ps) > 1 and n in cls and (cls[n]["class"] != "rail" or n in also)}

