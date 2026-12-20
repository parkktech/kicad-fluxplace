"""Finish pass F1 of the trace-finish stage: routed copper redrawn the way a careful hand would, nothing reconnected.

The router joins pads; it lays one net at a time and leaves steps, detours and changes of layer that later rips made pointless.  On the
finished board every run of track (one net, one layer, one width, between two fixed points) is redrawn, longest gain first:

  shortcut   any stretch of a run becomes one octilinear connection (45 degree turns) when that is shorter, or as long with fewer bends
  layer      a run between two vias of its net goes over to the layer its neighbours are on when it fits there: both vias go
  bundle     a straight piece between two bends slides to the spacing of the track it runs beside: even gaps, turns nested in each other
  curve      ([finish] curves = true) a bend becomes an arc; the bends of a bundle share one centre, so the gaps stay even round the turn

Fixed: pads, locked copper, arcs, pairs, RF and length-tuned nets, nets joined by a fill, every point where three things meet.  Each new
piece keeps the clearance of the board's own rules against everything (hrgeom.Model, the model `probe` uses); the stage then
compares the DRC of the board before and after and keeps the board only when nothing got worse."""
import math
from collections import defaultdict

from . import geom as GM

EPS = 1e-4
MAX_SPAN = 40            # bends of one run looked at together
LOOSE = 0.15             # a gap up to this much over the rule (a router's grid) is a bundle too, worth a little less
ROUNDS = 4
ARC_TOL = 0.001          # how far a polyline may stand off the arc it stands for
BEND_MM = 0.25           # what one bend is worth
HUG = 0.7                # what a mm of track beside its neighbour at the rule's spacing is worth: a bundle stays a bundle


def _k(p):
    return (round(p[0] / EPS), round(p[1] / EPS))


def octi(a, b):
    """the octilinear polylines from a to b with at most two bends: [[points], ...]"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    ax, ay = abs(dx), abs(dy)
    if ax < EPS or ay < EPS or abs(ax - ay) < EPS:
        return [[a, b]]
    sx, sy, m = math.copysign(1, dx), math.copysign(1, dy), min(ax, ay)
    r = lambda p: (round(p[0], 6), round(p[1], 6))                                  # noqa: E731
    first, last = r((a[0] + sx * m, a[1] + sy * m)), r((b[0] - sx * m, b[1] - sy * m))      # the diagonal at the start / at the end
    ex, ey = (ax - ay) / 2 if ax > ay else 0.0, (ay - ax) / 2 if ay > ax else 0.0
    mid = [a, r((a[0] + sx * ex, a[1] + sy * ey)), r((b[0] - sx * ex, b[1] - sy * ey)), b]
    return [[a, first, b], [a, last, b], mid]


def length(v):
    return sum(math.dist(p, q) for p, q in zip(v, v[1:]))


def bends(v):
    n = 0
    for p, q, r in zip(v, v[1:], v[2:]):
        a, b = (q[0] - p[0], q[1] - p[1]), (r[0] - q[0], r[1] - q[1])
        n += abs(a[0] * b[1] - a[1] * b[0]) > 1e-6 * max(1e-9, math.hypot(*a) * math.hypot(*b))
    return n


def sharp(v):
    """a turn tighter than 90 degrees."""
    for p, q, r in zip(v, v[1:], v[2:]):
        a, b = (q[0] - p[0], q[1] - p[1]), (r[0] - q[0], r[1] - q[1])
        if a[0] * b[0] + a[1] * b[1] < -1e-6 * math.hypot(*a) * math.hypot(*b):
            return True
    return False


def tidy(v):
    """without repeated points and points on a straight line."""
    out = [v[0]]
    for p in v[1:]:
        if math.dist(p, out[-1]) > EPS:
            out.append(p)
    k = 1
    while k < len(out) - 1:
        a, b, c = out[k - 1], out[k], out[k + 1]
        u, w = (b[0] - a[0], b[1] - a[1]), (c[0] - b[0], c[1] - b[1])
        if abs(u[0] * w[1] - u[1] * w[0]) <= 1e-6 * math.hypot(*u) * math.hypot(*w) and u[0] * w[0] + u[1] * w[1] > 0:
            del out[k]
        else:
            k += 1
    return out


def arc_of(p, q, r, rad):
    """the arc of radius `rad` in the bend p-q-r: -> (start, middle, end, setback) or None on a straight line."""
    a, b = math.dist(p, q), math.dist(q, r)
    if a < EPS or b < EPS:
        return None
    u, w = ((p[0] - q[0]) / a, (p[1] - q[1]) / a), ((r[0] - q[0]) / b, (r[1] - q[1]) / b)
    half = math.acos(max(-1.0, min(1.0, u[0] * w[0] + u[1] * w[1]))) / 2              # half the angle between the two pieces
    if not 0.05 < half < math.pi / 2 - 1e-3:
        return None
    back = rad / math.tan(half)
    bx, by = u[0] + w[0], u[1] + w[1]
    n = math.hypot(bx, by)
    far = rad / math.sin(half) - rad
    return (tuple(q[k] + back * u[k] for k in (0, 1)), (q[0] + far * bx / n, q[1] + far * by / n), tuple(q[k] + back * w[k] for k in (0, 1)), back)


def arc_centre(p, q, r, rad):
    a, b = math.dist(p, q), math.dist(q, r)
    bx, by = (p[0] - q[0]) / a + (r[0] - q[0]) / b, (p[1] - q[1]) / a + (r[1] - q[1]) / b
    n = math.hypot(bx, by)
    half = math.acos(max(-1.0, min(1.0, ((p[0] - q[0]) * (r[0] - q[0]) + (p[1] - q[1]) * (r[1] - q[1])) / (a * b)))) / 2
    d = rad / math.sin(half)
    return (q[0] + d * bx / n, q[1] + d * by / n)


class Run:
    __slots__ = ("net", "layer", "w", "v", "ids", "n", "was", "arcs", "n_ob")

    def __init__(self, net, layer, w, v, ids, n):
        self.net, self.layer, self.w, self.v, self.ids, self.n, self.was = net, layer, w, v, ids, n, (layer, list(v))
        self.arcs = {}                                  # bend index -> radius


def _clip(a, b, r):
    """(t0, t1) of the part of a-b inside rectangle r, or None."""
    t0, t1 = 0.0, 1.0
    for k in (0, 1):
        d = b[k] - a[k]
        if abs(d) < 1e-12:
            if not r[k] <= a[k] <= r[k + 2]:
                return None
            continue
        u, v = sorted(((r[k] - a[k]) / d, (r[k + 2] - a[k]) / d))
        t0, t1 = max(t0, u), min(t1, v)
    return (t0, t1) if t0 < t1 else None


class Smooth:
    """M: hrgeom.Model.  skip: nets left alone."""

    def __init__(self, M, skip=()):
        from . import hrgeom as G
        self.M, self.G = M, G
        self.hash = {l: GM.Hash(2.0) for l in M.cu}
        self.ob = {}
        filled = {z["net"] for z in M.zones if z["net"]}
        self.skip = set(skip) | filled
        tracks, self.vias, self.pads = [], defaultdict(dict), defaultdict(list)
        for i, o in enumerate(M.obs):
            if o.kind == "track" and o.net and o.net not in self.skip and not o.locked and not o.extra.get("arc"):
                tracks.append(o)
            else:
                self._add(("o", i), o)
            if o.kind == "via":
                self.vias[o.net][_k(o.g[1])] = o
            if o.kind == "pad":
                self.pads[o.net].append(o)
        self.fixed_tracks = defaultdict(list)
        for o in M.obs:
            if o.kind == "track" and (o.locked or o.extra.get("arc")):
                self.fixed_tracks[o.net].append(o)
        self.runs = self._runs(tracks)
        for r in self.runs:
            self._put(r)

    # -- obstacles
    def _add(self, key, o):
        self.ob[key] = o
        for l in o.layers:
            if l in self.hash:
                self.hash[l].add(key, o.bb, "x")

    def _drop(self, key):
        o = self.ob.pop(key, None)
        if o:
            for l in o.layers:
                if l in self.hash:
                    self.hash[l].remove(key)

    def _put(self, r):
        clr = self.M._clr(r.net)
        v = self.drawn(r)
        r.n_ob = len(v) - 1
        for k, (a, b) in enumerate(zip(v, v[1:])):
            self._add(("r", r.n, k), self.G.Ob("track", r.net, [r.layer], ("seg", a, b, r.w / 2), clr, self.M.hole_clr))

    def _take(self, r):
        for k in range(r.n_ob):
            self._drop(("r", r.n, k))

    def drawn(self, r):
        """the run as it is laid: its arcs as fine polylines"""
        if not r.arcs:
            return r.v
        v = [r.v[0]]
        for i in range(1, len(r.v)):
            v += self.arc_points(r.v[i - 1:i + 2], r.arcs[i]) if i in r.arcs else [r.v[i]]
        return v

    def gap(self, net, layer, w, a, b, stop=True):
        """smallest margin (gap less needed clearance) of a piece of track; `stop`: the first one below zero will do."""
        M, hw, best = self.M, w / 2, 1e9
        reach = hw + 1.0
        box = (min(a[0], b[0]) - reach, min(a[1], b[1]) - reach, max(a[0], b[0]) + reach, max(a[1], b[1]) + reach)
        for key in self.hash[layer].hits(box, "x"):
            o = self.ob[key]
            if not M.foreign(o, net, "track"):
                continue
            need = o.clr if o.kind in ("edge", "hole") else 0.0 if o.kind == "ko" else M.need(net, o)
            m = self.G.ob_gap(a, b, hw, o)[0] - need
            if m < best:
                best = m
                if stop and best < -1e-6:
                    return best
        return best

    def clear(self, r, v, layer=None, seen=None):
        """`seen`: answers of this call's pieces, kept while nothing else on the board moves."""
        for a, b in zip(v, v[1:]):
            k = (a, b)
            ok = seen.get(k) if seen is not None else None
            if ok is None:
                ok = self.gap(r.net, layer or r.layer, r.w, a, b) >= -1e-6
                if seen is not None:
                    seen[k] = ok
            if not ok:
                return False
        return True

    def hug(self, r, v, seen=None):
        """mm of `v` that run beside a track of another net at the needed spacing, each side counted."""
        tot = 0.0
        for a, b in zip(v, v[1:]):
            got = seen.get((a, b)) if seen is not None else None
            if got is None:
                got, L = 0.0, math.dist(a, b)
                if L >= 0.5:
                    ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
                    side = {}
                    for key in self.hash[r.layer].hits((min(a[0], b[0]) - 1, min(a[1], b[1]) - 1, max(a[0], b[0]) + 1, max(a[1], b[1]) + 1), "x"):
                        o = self.ob[key]
                        if o.kind != "track" or o.net == r.net:
                            continue
                        c, d = o.g[1], o.g[2]
                        M_ = math.dist(c, d)
                        if M_ < 0.5 or abs((d[0] - c[0]) * uy - (d[1] - c[1]) * ux) > 1e-4 * M_:
                            continue
                        off = (c[0] - a[0]) * -uy + (c[1] - a[1]) * ux
                        wide = abs(off) - (r.w / 2 + o.g[3] + self.M.need(r.net, o))
                        if wide < -0.02 or wide > LOOSE:
                            continue
                        t = sorted(((c[0] - a[0]) * ux + (c[1] - a[1]) * uy, (d[0] - a[0]) * ux + (d[1] - a[1]) * uy))
                        side.setdefault(off > 0, []).append((max(t[0], 0.0), min(t[1], L), 1.0 if wide <= 0.02 else 0.7))
                    for iv in side.values():
                        end = 0.0
                        for x, y, f in sorted(iv):
                            got += f * max(0.0, y - max(x, end))
                            end = max(end, y)
                if seen is not None:
                    seen[(a, b)] = got
            tot += got
        return tot

    def worth(self, r, v, seen=None):
        """what a shape of a run costs: its length and bends, less what it runs in a bundle."""
        return length(v) + BEND_MM * bends(v) - HUG * self.hug(r, v, seen)

    # -- runs
    def _runs(self, tracks):
        by = defaultdict(list)
        for o in tracks:
            by[o.net].append(o)
        out = []
        for net in sorted(by):
            ends = defaultdict(list)
            for o in by[net]:
                for e in (o.g[1], o.g[2]):
                    ends[_k(e)].append(o)
            pts = [(e, o) for o in by[net] + self.fixed_tracks[net] for e in (o.g[1], o.g[2])] + [(v.g[1], v) for v in self.vias[net].values()]
            segs = []
            for o in sorted(by[net], key=lambda o: (o.g[1], o.g[2], o.id)):           # a track another one ends on is two tracks
                a, b, hw = o.g[1], o.g[2], o.g[3]
                cut = {}
                for e, q in pts:
                    if q is o or not (q.layers & o.layers) or _k(e) in (_k(a), _k(b)):
                        continue
                    if self.G.pt_seg(e, a, b)[0] <= hw:
                        L = math.dist(a, b)
                        t = ((e[0] - a[0]) * (b[0] - a[0]) + (e[1] - a[1]) * (b[1] - a[1])) / (L * L) if L else 0
                        if 0 < t < 1:
                            cut[round(t, 6)] = 1
                for p in self.pads[net]:                                              # a pad the track crosses is joined to it there
                    if p.layers & o.layers and (t := _clip(a, b, (p.bb[0] - hw, p.bb[1] - hw, p.bb[2] + hw, p.bb[3] + hw))) and t[0] > 0 and t[1] < 1:
                        cut[round((t[0] + t[1]) / 2, 6)] = 1
                q = [a] + [(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])) for t in sorted(cut)] + [b]
                segs += [(x, y, next(iter(o.layers)), round(2 * hw, 6), o.id) for x, y in zip(q, q[1:]) if math.dist(x, y) > EPS]
                for t in cut:
                    ends[_k((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))] += [o, o, o]
            at = defaultdict(list)
            for n, s in enumerate(segs):
                at[_k(s[0])].append(n)
                at[_k(s[1])].append(n)

            def through(k, p):
                """two pieces of one layer and width meet here and nothing else does."""
                v = at[k]
                if len(v) != 2 or len(ends[k]) > 2 or k in self.vias[net] or segs[v[0]][2:4] != segs[v[1]][2:4]:
                    return False
                if any(o.g[0] == "seg" and self.G.pt_seg(p, o.g[1], o.g[2])[0] <= o.g[3] for o in self.vias[net].values()):
                    return False
                if any(self.G.pt_seg(p, o.g[1], o.g[2])[0] <= o.g[3] for o in self.fixed_tracks[net]):
                    return False
                return not any(segs[v[0]][2] in o.layers and o.bb[0] <= p[0] <= o.bb[2] and o.bb[1] <= p[1] <= o.bb[3] for o in self.pads[net])
            used = set()
            for n, s in enumerate(segs):
                if n in used:
                    continue
                used.add(n)
                v, ids = [s[0], s[1]], {s[4]}
                for side in (1, 0):
                    while True:
                        p = v[-1] if side else v[0]
                        k = _k(p)
                        if not through(k, p):
                            break
                        m = next((q for q in at[k] if q not in used), None)
                        if m is None:
                            break
                        used.add(m)
                        q = segs[m]
                        e = q[1] if _k(q[0]) == k else q[0]
                        ids.add(q[4])
                        v.append(e) if side else v.insert(0, e)
                out.append(Run(net, s[2], s[3], v, ids, len(out)))
        return out

    # -- moves
    def shortcut(self, r):
        """-> what the new shape is worth over the old one"""
        self._take(r)
        seen, hugs = {}, {}
        v = tidy(r.v) if len(r.v) > 2 else list(r.v)
        base = now = self.worth(r, v, hugs)
        hit = len(v) > 2
        while hit:
            hit = False
            n = len(v)
            cum = [0.0]
            for p, q in zip(v, v[1:]):
                cum.append(cum[-1] + math.dist(p, q))
            cand = []
            for i in range(n - 1):
                for j in range(min(n - 1, i + MAX_SPAN), i + 1, -1):
                    old = cum[j] - cum[i]
                    for c in octi(v[i], v[j]):
                        if length(c) > old + 1e-6:
                            continue
                        new = tidy(v[:i] + c + v[j + 1:])
                        g = now - self.worth(r, new, hugs)
                        if g > 1e-3 and not sharp(new[max(0, i - 2):i + len(c) + 2]):
                            cand.append((-round(g, 6), i, j, c, new))
            for g, i, j, c, new in sorted(cand):
                if self.clear(r, c, seen=seen):
                    v, now, hit = new, now + g, True
                    break
        r.v = v
        self._put(r)
        return base - now

    def one_layer(self, at):
        """a run between two vias that nothing else uses goes to the layer of the runs on their other side: the vias are dropped."""
        gone = []
        for r in self.runs:
            e = [_k(r.v[0]), _k(r.v[-1])]
            vs = [self.vias[r.net].get(k) for k in e]
            if None in vs or e[0] == e[1] or any(v.locked for v in vs):
                continue
            other = [[q for q in at[(r.net, k)] if q is not r] for k in e]
            if any(len(o) != 1 or o[0].w != r.w for o in other) or other[0][0].layer != other[1][0].layer or other[0][0].layer == r.layer:
                continue
            if any(self.G.pt_seg(v.g[1], o.g[1], o.g[2])[0] <= o.g[3] + v.g[-1] for v in vs for o in self.fixed_tracks[r.net] if o.g[0] == "seg"):
                continue                                         # copper this pass does not move hangs on the via
            if any(any(p.bb[0] <= v.g[1][0] <= p.bb[2] and p.bb[1] <= v.g[1][1] <= p.bb[3] for p in self.pads[r.net]) for v in vs):
                continue
            lay = other[0][0].layer
            self._take(r)
            c = next((c for c in [r.v] + octi(r.v[0], r.v[-1]) if self.clear(r, c, lay)), None)
            if c is None:
                self._put(r)
                continue
            r.v, r.layer = list(c), lay
            self._put(r)
            for k, v in zip(e, vs):
                del self.vias[r.net][k]
                for key in [q for q, o in self.ob.items() if o.id and o.id == v.id]:
                    self._drop(key)
                gone.append(v.id)
        return gone

    def ends_at(self):
        at = defaultdict(list)
        for r in self.runs:
            at[(r.net, _k(r.v[0]))].append(r)
            at[(r.net, _k(r.v[-1]))].append(r)
        return at

    def slides(self, r, i, reach):
        """offsets that bring the straight piece i of a run to the rule's spacing beside a parallel track, either side of it."""
        a, b = r.v[i], r.v[i + 1]
        L = math.dist(a, b)
        ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
        out = set()
        for key in self.hash[r.layer].hits((min(a[0], b[0]) - reach, min(a[1], b[1]) - reach, max(a[0], b[0]) + reach, max(a[1], b[1]) + reach), "x"):
            o = self.ob[key]
            if o.kind != "track" or o.net == r.net:
                continue
            c, d = o.g[1], o.g[2]
            M_ = math.dist(c, d)
            if M_ < 1.0 or abs((d[0] - c[0]) * uy - (d[1] - c[1]) * ux) > 1e-4 * M_:
                continue
            t = sorted(((c[0] - a[0]) * ux + (c[1] - a[1]) * uy, (d[0] - a[0]) * ux + (d[1] - a[1]) * uy))
            if min(t[1], L) - max(t[0], 0.0) < 0.5:
                continue
            off = (c[0] - a[0]) * -uy + (c[1] - a[1]) * ux
            pitch = r.w / 2 + o.g[3] + self.M.need(r.net, o)
            out |= {round(off - pitch, 6), round(off + pitch, 6)}
        return sorted((s for s in out if 1e-3 < abs(s) <= reach), key=abs)

    def bundle(self, r, reach=1.5):
        """straight inner pieces slide beside their parallel neighbours at the rule's spacing while that is worth it."""
        n = 0
        for i in range(1, len(r.v) - 2):
            if i > len(r.v) - 3 or math.dist(r.v[i], r.v[i + 1]) < 1.0:
                continue
            p, a, b, q = r.v[i - 1:i + 3]
            L = math.dist(a, b)
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            nx, ny = -uy, ux
            todo = self.slides(r, i, reach)
            if not todo:
                continue
            self._take(r)
            seen = {}
            now, best = self.worth(r, r.v, seen), None
            for s in todo:
                new = []
                for f, (x, y) in ((p, a), (q, b)):              # the bend slides along the piece before / after it
                    dx, dy = x - f[0], y - f[1]
                    dn = dx * nx + dy * ny
                    k = (dn + s) / dn if abs(dn) > 1e-9 else 0.0
                    if k < 0.02:
                        break
                    new.append((round(f[0] + k * dx, 6), round(f[1] + k * dy, 6)))
                if len(new) != 2 or (new[1][0] - new[0][0]) * ux + (new[1][1] - new[0][1]) * uy < 0.3:
                    continue
                v = r.v[:i] + new + r.v[i + 2:]
                w = self.worth(r, v, seen)
                if w < (best[0] if best else now) - 0.02 and self.clear(r, v[i - 1:i + 3]):
                    best = (w, v)
            if best:
                r.v = best[1]
                n += 1
            self._put(r)
        return n

    def run(self, curves=False):
        res = {"shorter_mm": 0.0, "bends": 0, "vias": [], "bundled": 0}
        l0, b0 = sum(length(r.v) for r in self.runs), sum(bends(r.v) for r in self.runs)
        for _ in range(ROUNDS):
            g = sum(self.shortcut(r) for r in sorted(self.runs, key=lambda r: (-len(r.v), r.n)))
            gone = self.one_layer(self.ends_at())
            res["vias"] += gone
            if gone:
                self.join()
            if g < 0.5 and not gone:
                break
        for k in range(2 * ROUNDS):
            n = sum(self.bundle(r) for r in self.runs)
            res["bundled"] += n
            if not n:
                break
            for r in self.runs:
                self.shortcut(r)
        res["arcs"] = self.curve() if curves else 0
        res["shorter_mm"] = round(l0 - sum(length(r.v) for r in self.runs), 2)
        res["bends"] = b0 - sum(bends(r.v) for r in self.runs)
        return res

    def curve(self, most=6.0, least=0.2):
        """arcs in the bends.  The bends of one bundle (same turn, next to each other) get one centre: the innermost takes the radius its
        pieces leave room for, each next one that radius plus its distance.  A bend that does not fit stays a corner."""
        n = 0
        B = []                                                          # (run, bend, unit in, unit out, room)
        for r in self.runs:
            for i in range(1, len(r.v) - 1):
                p, q, t = r.v[i - 1:i + 2]
                a, b = math.dist(p, q), math.dist(q, t)
                if arc_of(p, q, t, 1.0) is None:
                    continue
                ra = a / 2 if i > 1 else a * 0.9                        # a piece between two bends is shared by both
                rb = b / 2 if i < len(r.v) - 2 else b * 0.9
                B.append((r, i, ((q[0] - p[0]) / a, (q[1] - p[1]) / a), ((t[0] - q[0]) / b, (t[1] - q[1]) / b), min(ra, rb)))
        by = defaultdict(list)
        for k, (r, i, u, w, room) in enumerate(B):                      # a turn walked the other way is the same turn
            f = tuple(round(x, 2) + 0.0 for x in u + w)
            g = tuple(round(x, 2) + 0.0 for x in (-w[0], -w[1], -u[0], -u[1]))
            by[(r.layer, min(f, g))].append(k)
        done = set()
        for key in sorted(by):
            ks = by[key]
            for k in ks:
                if k in done:
                    continue
                grp, todo = {k}, [k]                                    # neighbours at bundle spacing, through each other
                while todo:
                    x = todo.pop()
                    rx, ix = B[x][0], B[x][1]
                    for y in ks:
                        if y in grp or y in done or B[y][0].net == rx.net:
                            continue
                        ry, iy = B[y][0], B[y][1]
                        if math.dist(rx.v[ix], ry.v[iy]) <= 1.6 * (rx.w / 2 + ry.w / 2 + self.M.need(rx.net, self.ob[("r", ry.n, 0)])):
                            grp.add(y)
                            todo.append(y)
                done |= grp
                n += self._nest([B[g] for g in sorted(grp)], most, least)
        return n

    def _nest(self, grp, most, least):
        r, i, u, w, _ = grp[0]
        bis = (w[0] - u[0], w[1] - u[1])                                 # towards the inside of the turn
        L = math.hypot(*bis)
        bis = (bis[0] / L, bis[1] / L)
        half = math.acos(max(-1.0, min(1.0, -(u[0] * w[0] + u[1] * w[1])))) / 2
        row = sorted(((q[0] * bis[0] + q[1] * bis[1], g) for g in grp for q in (g[0].v[g[1]],)), key=lambda t: -t[0])
        top, n = row[0][0], 0
        # radius of bend k for one centre: R0 + (top - s_k) * sin(half); the smallest room decides R0
        extra = [(top - s) * math.sin(half) for s, _ in row]
        R0 = min([most] + [g[4] * math.tan(half) - e for (_, g), e in zip(row, extra)])
        if R0 < least:
            extra, R0 = [0.0] * len(row), None
        for (_, (r, i, *_x, room)), e in zip(row, extra):
            rad = (R0 + e) if R0 else min(most, room * math.tan(half))
            if rad < least:
                continue
            for f in (1.0, 0.6, 0.35):
                if rad * f < least:
                    break
                a = arc_of(r.v[i - 1], r.v[i], r.v[i + 1], rad * f)
                fine = self.arc_points(r.v[i - 1:i + 2], rad * f)
                if all(self.gap(r.net, r.layer, r.w, x, y) >= -ARC_TOL for x, y in zip(fine, fine[1:])):
                    self._take(r)
                    r.arcs[i] = round(rad * f, 4)
                    self._put(r)                                 # the next one out turns round this arc, not round the corner it replaces
                    n += 1
                    break
        return n

    @staticmethod
    def arc_points(t, rad):
        a = arc_of(*t, rad)
        c = arc_centre(*t, rad)
        a0, a1 = (math.atan2(a[k][1] - c[1], a[k][0] - c[0]) for k in (0, 2))
        d = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi
        n = max(4, math.ceil(abs(d) / (2 * math.acos(max(0.0, 1 - ARC_TOL / 2 / rad)))))
        return [(c[0] + rad * math.cos(a0 + d * k / n), c[1] + rad * math.sin(a0 + d * k / n)) for k in range(n + 1)]

    def join(self):
        """runs that meet where a via was are one run from here on."""
        at = self.ends_at()
        for (net, k), rs in sorted(at.items(), key=lambda t: (t[0][0], t[0][1])):
            rs = [r for r in at[(net, k)] if r.v]
            if len(rs) != 2 or rs[0] is rs[1] or k in self.vias[net] or (rs[0].layer, rs[0].w) != (rs[1].layer, rs[1].w):
                continue
            a, b = rs
            p = a.v[0] if _k(a.v[0]) == k else a.v[-1]
            if any(a.layer in o.layers and o.bb[0] <= p[0] <= o.bb[2] and o.bb[1] <= p[1] <= o.bb[3] for o in self.pads[net]) or any(
                    self.G.pt_seg(p, o.g[1], o.g[2])[0] <= o.g[3] for o in self.fixed_tracks[net]):
                continue
            self._take(a)
            self._take(b)
            va = a.v if _k(a.v[-1]) == k else a.v[::-1]
            vb = b.v if _k(b.v[0]) == k else b.v[::-1]
            far = _k(vb[-1])
            a.v, a.ids = va + vb[1:], a.ids | b.ids
            a.was = (None, [])
            b.v = []
            at[(net, far)] = [a if r is b else r for r in at[(net, far)]]
            self._put(a)
        self.runs = [r for r in self.runs if r.v]


def _worker(src, dst, skip, cons_path=None, curves=False):
    """fresh-process body: redraw `src` into `dst`. -> the result of Smooth.run"""
    import pcbnew
    from . import hrgeom as G
    from .projfile import save_board
    M = G.Model(src, cons_path, refill=False)
    S = Smooth(M, skip)
    res = S.run(curves)
    b = M.b
    by = {t.m_Uuid.AsString(): t for t in b.GetTracks()}
    P = lambda p: pcbnew.VECTOR2I(int(round(p[0] * 1e6)), int(round(p[1] * 1e6)))      # noqa: E731
    changed = [r for r in S.runs if (r.layer, r.v) != r.was or r.arcs]
    nets = {r.net for r in changed}
    keep = [r for r in S.runs if r.net in nets]                                       # a net is drawn afresh as a whole: pieces of one track can lie in two runs
    kill = {i for r in keep for i in r.ids} | set(res["vias"])
    for r in keep:
        line, at = [], r.v[0]                                                       # (start, middle of an arc or None, end)
        for i in range(1, len(r.v)):
            a = arc_of(*r.v[i - 1:i + 2], r.arcs[i]) if i in r.arcs else None
            line.append((at, None, a[0] if a else r.v[i]))
            if a:
                line.append(a[:3])
            at = a[2] if a else r.v[i]
        for p, m, q in line:
            if P(p) == P(q):
                continue
            t = pcbnew.PCB_ARC(b) if m else pcbnew.PCB_TRACK(b)
            t.SetStart(P(p))
            if m:
                t.SetMid(P(m))
            t.SetEnd(P(q))
            t.SetWidth(int(round(r.w * 1e6)))
            t.SetLayer(M.lid[r.layer])
            t.SetNet(b.FindNet(r.net))
            b.Add(t)
    for i in sorted(kill):
        if i in by:
            b.Remove(by[i])
    save_board(pcbnew, b, dst)
    return dict(res, vias=len(res["vias"]), nets=sorted(nets), runs=len(S.runs))


def protected(cls, cons):
    """nets this pass leaves alone: pairs, RF, switch nodes and everything with a length or delay target."""
    out = {n for n, c in cls.items() if c.get("class") in ("pair", "rf", "switch_node")}
    from . import lengthmatch as LM
    for g in LM.groups(cons or {}):
        out |= set(LM.members(g, sorted(cls))) | ({g["reference"]} if g.get("reference") else set())
    return out


def smooth(board, out, cls, cons, kicad_cli="kicad-cli", cons_path=None, leave=()):
    """leave: more nets this pass does not touch.  redraw `board` into `out`, kept only when the DRC (fills renewed) is not worse. -> record {"kept", "why", ...}"""
    import os
    import shutil
    from . import drcguard as DG, tracefinish as TF
    from .freshproc import in_fresh_process
    curves = ((cons or {}).get("finish") or {}).get("curves") is True
    res = in_fresh_process("fluxplace.tracesmooth", "_worker", board, out, sorted(protected(cls, cons) | set(leave)), cons_path, curves)
    if not res["nets"]:
        shutil.copyfile(board, out)
        return dict(res, kept=False, why="nothing to improve")

    def rules():
        for x in (".kicad_pro", ".kicad_dru"):
            if os.path.exists(os.path.splitext(board)[0] + x):
                shutil.copyfile(os.path.splitext(board)[0] + x, os.path.splitext(out)[0] + x)
    rules()
    leave, skip = set(leave), set()
    for _ in range(4):                                            # a net that costs a new DRC item stays as it was
        d0 = DG.drc_json(board, kicad_cli=kicad_cli)
        d1 = DG.drc_json(out, kicad_cli=kicad_cli)
        if TF._guard_ok(d0, d1):
            return dict(res, kept=True, left_alone=sorted(skip))
        new = DG.new_keys(DG.keys_per_net(d0), DG.keys_per_net(d1))
        bad = {n for n in res["nets"] if any(n in str(k) for k in new)} - skip
        if not bad:
            break
        skip |= bad
        res = in_fresh_process("fluxplace.tracesmooth", "_worker", board, out, sorted(protected(cls, cons) | leave | skip), cons_path, curves)
        rules()
    shutil.copyfile(board, out)
    return dict(res, kept=False, why="the DRC got worse: " + "; ".join(str(k)[:80] for k in list(new)[:3]))
