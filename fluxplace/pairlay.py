"""Coupled-path construction for one differential-pair section (used by pairs.py).

  Grid      whole-board clearance field (pocket.Field at `step`): per signal layer the cells where the pair's CENTRE LINE may
            run (envelope 2w + gap, plus clearance), and where a matched via pair fits on every copper layer
  astar     centre-line search between two terminals: 8 directions, 45 degree turns only, at least K cells between turns,
            layer change only as a via pair across the direction of travel; cost = length + turns + vias
  legs      both legs as the +-(w + gap)/2 mitred parallels of the centre line, fanned to the via pair at a layer change
  breakout  short uncoupled dog-leg from each pad to its leg end, checked exactly (pairgeo.Items)
  bump      skew compensation: a 45 degree trapezoid on the short leg, away from its partner

Nothing here knows a board: sizes come from the caller's rules, obstacles from the board file."""
import heapq
import math

from . import lazy
np = lazy.module("numpy", globals(), "np")

from . import pairgeo as G
from . import pairpath as PP
from . import pocket as PK
from . import routeconn as RC

DIRS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))      # (di, dj)
DLEN = tuple(math.hypot(a, b) for a, b in DIRS)
DVEC = tuple((a / l, b / l) for (a, b), l in zip(DIRS, DLEN))
T22 = math.tan(math.radians(22.5))
SIN_MIN = 0.38                     # a gate never leaves a terminal along its pad axis


class Grid:
    def __init__(self, B, sig, clr, edge_clr, step, pair_nets):
        x0, y0, x1, y1 = B["bbox"]
        half = max(x1 - x0, y1 - y0) / 2 + 1.0
        ign = {("seg", k) for k, s in enumerate(B["segs"]) if s["net"] in pair_nets}
        ign |= {("via", k) for k, v in enumerate(B["vias"]) if v["net"] in pair_nets}
        self.F = PK.Field(B, ((x0 + x1) / 2, (y0 + y1) / 2), half, step, ignore=ign, clearance=clr, edge_clearance=edge_clr)
        for z in B["zones"]:                              # pocket.Field knows a rule area only as inside / outside: give it an edge distance
            if z["keepout"] and z["no_tracks"] and len(z["pts"]) >= 3:
                for a, b in zip(z["pts"], z["pts"][1:] + z["pts"][:1]):
                    for l in (z["layers"] or B["copper"]):
                        if l in self.F.dist:
                            self.F.block_seg(a, b, 0.0, l, "")
                            self.F.items[-1] = ("keepout", z.get("name") or "rule area", "", "rule area " + (z.get("name") or ""))
        self.B, self.sig, self.clr, self.step = B, [l for l in B["copper"] if l in sig], clr, step
        self.nx, self.ny = self.F.nx, self.F.ny
        self.old = {}
        for kind, src in (("seg", B["segs"]), ("via", B["vias"])):
            for o in src:
                if o["net"] in pair_nets:
                    self.old.setdefault(o["net"], []).append((kind, o))

    def cell(self, x, y):
        return self.F.cell(x, y)

    def xy(self, j, i):
        return self.F.xy(j, i)

    def view(self):
        """per-pair distance arrays (a copy of the base field).  The fan-out copper of pair nets is not in it: a laid pair
        replaces its own, and what an unlaid pair keeps is decided at the end (pairs.plan: only what the new copper does not foul)."""
        return {l: a.copy() for l, a in self.F.dist.items()}, {l: a.copy() for l, a in self.F.owner.items()}

    def put(self, D, O, pieces, net, label="escape"):
        """extra obstacles (a terminal's kept fan-out stub + via) in a view."""
        F = self.F
        for p in pieces:
            if p[0] == "seg":
                sl = F._sl(min(p[2][0], p[3][0]), min(p[2][1], p[3][1]), max(p[2][0], p[3][0]), max(p[2][1], p[3][1]))
                sdf, ls = (PK.seg_sdf(p[2], p[3], p[4], F.X[sl], F.Y[sl]), [p[1]]) if sl else (None, [])
            else:
                sl = F._sl(p[1], p[2], p[1], p[2])
                sdf, ls = (np.hypot(F.X[sl] - p[1], F.Y[sl] - p[2]) - p[3] / 2, F.copper) if sl else (None, [])
            if sl:
                idx = F._add("seg" if p[0] == "seg" else "via", None, net, label)
                for l in ls:
                    if l in D:
                        m = sdf < D[l][sl]
                        D[l][sl][m] = sdf[m]
                        O[l][sl][m] = idx

    def shut(self, D, O, layer, x, y, r, label):
        """close the centre-line cells within r of (x, y) in a view (`layer` None: every layer): where the exact check refused a leg."""
        sl = self.F._sl(x, y, x, y, r + self.step)
        if sl:
            m = np.hypot(self.F.X[sl] - x, self.F.Y[sl] - y) <= r
            idx = self.F._add("seg", None, "", label)
            for l in ([layer] if layer else list(D)):
                if l in D:
                    D[l][sl][m] = -1.0
                    O[l][sl][m] = idx

    def drop_old(self, nets):
        for n in nets:
            self.old.pop(n, None)

    def claim(self, pieces, net):
        """laid copper becomes an obstacle for every later pair."""
        for p in pieces:
            if p[0] == "seg":
                self.F.block_seg(p[2], p[3], p[4], p[1], net)
            else:
                self.F.block_via(p[1], p[2], p[3], net)

    def label(self, idx):
        kind, key, net, lab = self.F.items[idx]
        if kind == "pad":
            return f"pad {lab}" + (f" ({net})" if net else "")
        return lab if kind in ("edge", "keepout") else f"{'track' if kind == 'seg' else kind} {net}" + (f" ({lab})" if lab else "")

    def blockers(self, D, O, layers, x, y, radius, thr, top=5):
        """what closes the cells around (x, y): owner labels by blocked-cell count."""
        j, i = self.cell(x, y)
        k = int(radius / self.step) + 1
        sl = (slice(max(0, j - k), j + k + 1), slice(max(0, i - k), i + k + 1))
        cnt = {}
        for l in layers:
            o = O[l][sl][D[l][sl] < thr]
            for v, c in zip(*np.unique(o[o >= 0], return_counts=True)):
                cnt[int(v)] = cnt.get(int(v), 0) + int(c)
        return [self.label(v) for v, _c in sorted(cnt.items(), key=lambda kv: -kv[1])[:top]]


def via_masks(viaok, kv_s, kv_d):
    """{axis 0..3: mask} cells where a via pair fits at +-k cells ACROSS travel direction d (axis = d % 4)."""
    out = {}
    for ax in range(4):
        di, dj = DIRS[(ax + 2) % 8]
        k = kv_s if (di == 0 or dj == 0) else kv_d
        out[ax] = PK._shift(viaok, dj * k, di * k, False) & PK._shift(viaok, -dj * k, -di * k, False)
    return out


def coarse_dist(free, viaok, goals, f, step, via_cost):
    """distance (mm) to the goal cells on a grid f times coarser (a coarse cell is open when any of its cells is):
    free [nl bool arrays], goals [(li, j, i)] -> float32 [nl, cj, ci].  The search heuristic: it knows the way round walls."""
    nl = len(free)
    cj, ci = free[0].shape[0] // f, free[0].shape[1] // f
    C = np.stack([a[:cj * f, :ci * f].reshape(cj, f, ci, f).any(axis=(1, 3)) for a in free])
    Vc = viaok[:cj * f, :ci * f].reshape(cj, f, ci, f).any(axis=(1, 3)) if viaok is not None and nl > 1 else None
    gl = [(li, j // f, i // f) for li, j, i in goals if j // f < cj and i // f < ci]
    L = PP.lib()
    if L is not None:
        d = PP.coarse(L, C, Vc, gl, np.float32(step * f), np.float32(step * f * math.sqrt(2)), np.float32(via_cost), PK.INF)
        if d is not None:
            return d
    gi = tuple(np.array(x) for x in zip(*gl)) if gl else None
    P = np.full((nl, cj + 2, ci + 2), PK.INF, np.float32)       # the field inside an INF border: the 8 neighbours are plain views
    d = P[:, 1:-1, 1:-1]
    if gi:
        d[gi] = 0.0
    w1, w2 = np.float32(step * f), np.float32(step * f * math.sqrt(2))
    nd, tmp = np.empty_like(d), np.empty_like(d)
    for _ in range(4 * max(cj, ci)):
        np.minimum(P[:, 1:-1, 2:], P[:, 1:-1, :-2], out=nd)         # straight neighbours: min first, one step added (min and + commute exactly)
        np.minimum(P[:, 2:, 1:-1], P[:, :-2, 1:-1], out=tmp)
        np.minimum(nd, tmp, out=nd)
        nd += w1
        np.minimum(P[:, 2:, 2:], P[:, 2:, :-2], out=tmp)
        np.minimum(tmp, P[:, :-2, 2:], out=tmp)
        np.minimum(tmp, P[:, :-2, :-2], out=tmp)
        tmp += w2
        np.minimum(nd, tmp, out=nd)
        np.minimum(nd, d, out=nd)
        if Vc is not None:
            np.minimum(nd, np.where(Vc, d.min(axis=0) + np.float32(via_cost), PK.INF), out=nd)
        nd[~C] = PK.INF
        if gi:
            nd[gi] = 0.0
        if np.array_equal(nd, d):
            break
        d[...] = nd
    return d.copy()


def astar(nx, ny, layers, allowed, vmask, seeds, goals, H, f, K, step, turn_cost, via_cost, budget, lcost=None, ccost=None, cunit=0.1):
    """seeds [(cost, li, j, i, d, pol)], goals {cell * nl + li: {d * 2 + pol: cost}}, H {pol: coarse_dist} -> (states | None, info).
    Moves: one cell straight; a 45 degree turn followed by K cells straight; a via pair followed by K cells straight; the
    first move from a gate is K cells straight.  A state is (li, j, i, d); the path lists them from seed to goal."""
    nl = len(layers)
    L = PP.lib()
    if L is not None and H and all(pol in H for *_s, pol in seeds):
        lc = list(lcost) if lcost else [1.0] * nl
        why, pops, near, cost, keys = PP.search(L, nx, ny, [allowed[l] for l in layers], vmask, seeds, goals, H, f, K, step, turn_cost, via_cost, budget, lc,
                                                ccost, cunit, DIRS, DLEN)
        if why == 0:
            par = {k: (keys[n + 1][0] if n + 1 < len(keys) else None, via) for n, (k, via) in enumerate(keys)}
            return _finish((cost, keys[0][0]), par, nl, nx, pops)
        if why < 3:                                       # 3: out of memory there
            c, li = divmod(near, nl)
            return None, {"reason": "no path" if why == 1 else "search budget", "near": (li, c // nx, c % nx) if near >= 0 else None, "pops": pops}
    A = [allowed[l].tobytes() for l in layers]
    V = {ax: m.tobytes() for ax, m in vmask.items()} if vmask and nl > 1 else None
    w = 1.2
    slack = 2.0 * f * step
    Hl = {pol: [[row.tolist() for row in a] for a in arr] for pol, arr in H.items()}
    cjm, cim = (len(next(iter(Hl.values()))[0]) - 1, len(next(iter(Hl.values()))[0][0]) - 1) if Hl else (0, 0)
    BIG = 1e8

    def h(j, i, li, pol):
        v = Hl[pol][li][min(j // f, cjm)][min(i // f, cim)]
        return BIG if v > BIG else (v - slack if v > slack else 0.0)

    CC = ccost                                           # negotiation: bytes per layer, extra cost (x cunit mm) of entering a cell

    def run(li, j, i, d, n):
        di, dj = DIRS[d]
        a = A[li]
        x = 0
        cc = CC[li] if CC else None
        for _k in range(n):
            i += di
            j += dj
            if i < 0 or j < 0 or i >= nx or j >= ny or not a[j * nx + i]:
                return None
            if cc:
                x += cc[j * nx + i]
        return j, i, x * cunit
    lc = list(lcost) if lcost else [1.0] * nl             # length factor per layer (outer layers preferred when free)
    Gc, par, heap = {}, {}, []
    for c, li, j, i, d, pol in seeds:
        key = ((((j * nx + i) * nl + li) * 8 + d) * 2 + 1) * 2 + pol
        hh = h(j, i, li, pol)
        if hh < BIG and c < Gc.get(key, 1e18):
            Gc[key] = c
            heapq.heappush(heap, (c + w * hh, -c, key))
    pops, near = 0, (1e18, None)

    def push(g, li, j, i, d, pol, parent, via):
        hh = h(j, i, li, pol)
        if hh >= BIG:
            return
        nk = ((((j * nx + i) * nl + li) * 8 + d) * 2) * 2 + pol
        if g < Gc.get(nk, 1e18):
            Gc[nk] = g
            par[nk] = (parent, via)
            heapq.heappush(heap, (g + w * hh, -g, nk))
    best, seen = (1e18, None), None
    while heap:
        _f, g, key = heapq.heappop(heap)             # ties: the deeper state first (heap holds -g)
        g = -g
        if g > Gc.get(key, 1e18):
            continue
        pol = key & 1
        fresh = (key >> 1) & 1
        cl, d = divmod(key >> 2, 8)
        cell, li = divmod(cl, nl)
        j, i = divmod(cell, nx)
        gg = goals.get(cl)
        if gg is not None and (d * 2 + pol) in gg and g + gg[d * 2 + pol] < best[0]:
            best = (g + gg[d * 2 + pol], key)                    # the gate nearest the pads wins, not the first one reached
            if seen is None:
                seen = pops
        if best[1] is not None and (_f >= best[0] or pops > budget or pops > 1.5 * seen + 5000):
            return _finish(best, par, nl, nx, pops)
        pops += 1
        if pops > budget:
            return None, {"reason": "search budget", "near": near[1], "pops": pops}
        hh = h(j, i, li, pol)
        if hh < near[0]:
            near = (hh, (li, j, i))
        if fresh:
            e = run(li, j, i, d, K)
            if e:
                push(g + K * DLEN[d] * step * lc[li] + e[2], li, e[0], e[1], d, pol, key, False)
            continue
        e = run(li, j, i, d, 1)
        if e:
            push(g + DLEN[d] * step * lc[li] + e[2], li, e[0], e[1], d, pol, key, False)
        for nd in ((d + 1) & 7, (d - 1) & 7):
            e = run(li, j, i, nd, K)
            if e:
                push(g + K * DLEN[nd] * step * lc[li] + turn_cost + e[2], li, e[0], e[1], nd, pol, key, False)
        if V is not None and V[d % 4][cell]:
            for l2 in range(nl):
                if l2 != li and A[l2][cell]:
                    e = run(l2, j, i, d, K)
                    if e:
                        push(g + via_cost + K * DLEN[d] * step * lc[l2] + e[2], l2, e[0], e[1], d, pol, key, True)
    if best[1] is not None:
        return _finish(best, par, nl, nx, pops)
    return None, {"reason": "no path", "near": near[1], "pops": pops}


def _finish(best, par, nl, nx, pops):
    out = []
    k = best[1]
    pol = k & 1
    while k is not None:
        c2, d2 = divmod(k >> 2, 8)
        ce, l2 = divmod(c2, nl)
        out.append((l2, ce // nx, ce % nx, d2))
        k, via = par.get(k, (None, False))
        if via:
            c3 = (k >> 2) // 8 // nl
            out.append((l2, c3 // nx, c3 % nx, d2))
    return out[::-1], {"pops": pops, "pol": 1 if pol else -1, "cost": best[0]}


def runs_of(states, layers, xy):
    """states -> [{layer, pts, t0, t1}] per layer run (centre-line corner points) and the via points between runs."""
    runs, vias = [], []
    cur = None
    for k, (li, j, i, d) in enumerate(states):
        p = xy(j, i)
        if cur is None:
            cur = {"layer": layers[li], "pts": [p], "t0": DVEC[d], "t1": DVEC[d], "d": d}
            continue
        pl, pj, pi, pd = states[k - 1]
        if li != pl:                                    # via pair at this cell
            runs.append(cur)
            vias.append({"at": p, "t": DVEC[d], "d": d})
            cur = {"layer": layers[li], "pts": [p], "t0": DVEC[d], "t1": DVEC[d], "d": d}
            continue
        if d != cur["d"]:                               # the turn sits at the previous cell
            cur["d"] = d
        elif len(cur["pts"]) > 1:
            cur["pts"].pop()
        cur["pts"].append(p)
        cur["t1"] = DVEC[d]
    runs.append(cur)
    return runs, vias


def legs(runs, vias, dist, hv, w, via_d, sign):
    """one leg (sign +1 = left of travel) -> pieces [("seg", layer, a, b, w) | ("via", x, y, d)], start point, end point.
    dist / w = {layer: half pitch / track width} (a pair may have another geometry on an inner layer)."""
    out = []
    first = last = None
    for k, r in enumerate(runs):
        dl = dist[r["layer"]]
        pts = G.offset(r["pts"], sign * dl, r["t0"])
        if k > 0:                                       # leaves a via: fan back in to the coupled offset
            v = vias[k - 1]
            n, t = G.left(v["t"]), v["t"]
            a = abs(hv[v["d"]] - dl)
            vp = (v["at"][0] + n[0] * sign * hv[v["d"]], v["at"][1] + n[1] * sign * hv[v["d"]])
            pts = [vp, (v["at"][0] + t[0] * a + n[0] * sign * dl, v["at"][1] + t[1] * a + n[1] * sign * dl)] + pts[1:]
        if k < len(runs) - 1:                           # enters a via: fan out
            v = vias[k]
            n, t = G.left(v["t"]), v["t"]
            a = abs(hv[v["d"]] - dl)
            vp = (v["at"][0] + n[0] * sign * hv[v["d"]], v["at"][1] + n[1] * sign * hv[v["d"]])
            pts = pts[:-1] + [(v["at"][0] - t[0] * a + n[0] * sign * dl, v["at"][1] - t[1] * a + n[1] * sign * dl), vp]
        pts = G.clean(pts)
        if first is None:
            first = pts[0]
        last = pts[-1]
        for a_, b_ in zip(pts, pts[1:]):
            out.append(("seg", r["layer"], a_, b_, w[r["layer"]]))
        if k < len(runs) - 1:
            out.append(("via", pts[-1][0], pts[-1][1], via_d))
    return out, first, last


def piece_len(pieces):
    return sum(math.hypot(p[3][0] - p[2][0], p[3][1] - p[2][1]) for p in pieces if p[0] == "seg")


def check(items, pieces, net, clr, skip_old, mate=None):
    """worst exact gap of the pieces to foreign copper -> (gap, item). `mate`: see Items.gap_seg."""
    worst, who = 1e9, None
    for p in pieces:
        g, it = items.gap_seg(p[2], p[3], p[4], p[1], net, clr, skip_old, mate) if p[0] == "seg" else items.gap_via(p[1], p[2], p[3], net, clr, skip_old)
        if g < worst:
            worst, who = g, it
    return worst, who


def fouls(items, pieces, net, clr, skip_old, step):
    """where the exact check refuses the pieces -> [(layer | None for a via, x, y, item)], sampled every `step` along a track."""
    out = []
    for p in pieces:
        if p[0] == "via":
            g, it = items.gap_via(p[1], p[2], p[3], net, clr, skip_old)
            if g < clr - 1e-6:
                out.append((None, p[1], p[2], it))
            continue
        if items.gap_seg(p[2], p[3], p[4], p[1], net, clr, skip_old)[0] >= clr - 1e-6:
            continue
        n = max(1, int(math.ceil(math.hypot(p[3][0] - p[2][0], p[3][1] - p[2][1]) / step)))
        for k in range(n + 1):
            q = (p[2][0] + (p[3][0] - p[2][0]) * k / n, p[2][1] + (p[3][1] - p[2][1]) * k / n)
            g, it = items.gap_seg(q, q, p[4], p[1], net, clr, skip_old)
            if g < clr - 1e-6:
                out.append((p[1], q[0], q[1], it))
    return out


def pad_axis(pad, toward):
    """unit vector along the pad's long axis, signed towards the point `toward` (None for a round / square pad)."""
    w, h = pad.get("w", 0.0), pad.get("h", 0.0)
    if abs(w - h) < 1e-6:
        return None
    a = math.radians(pad.get("angle") or 0.0)
    u = (math.cos(a), math.sin(a)) if w > h else (-math.sin(a), math.cos(a))
    d = (toward[0] - pad["x"]) * u[0] + (toward[1] - pad["y"]) * u[1]
    return u if d >= 0 else (-u[0], -u[1])


def _octi(d):
    """vector d as a diagonal part then a straight part (both 45/90 aligned)."""
    k = min(abs(d[0]), abs(d[1]))
    dg = (math.copysign(k, d[0]), math.copysign(k, d[1]))
    return dg, (d[0] - dg[0], d[1] - dg[1])


def doglegs(q, e, t, exts=(0.0, 0.15, 0.3, 0.5, 0.8, 1.2), axis=None):
    """candidate polylines pad anchor q -> leg end e; t = the leg's direction AWAY from the terminal at e.
    `axis` (pad_axis): also candidates that leave the pad straight along its long axis first (fine pitch: a first move
    along the pad row would run into the neighbouring pad), then go 45/90 to the leg end."""
    out = []
    for ext in exts:
        e2 = (e[0] - t[0] * ext, e[1] - t[1] * ext)
        dx, dy = e2[0] - q[0], e2[1] - q[1]
        dg, st = _octi((dx, dy))
        firsts = [[dg], [st]]
        if axis is not None:
            proj = dx * axis[0] + dy * axis[1]
            lat = abs(dx * axis[1] - dy * axis[0])
            for L in sorted({round(x, 3) for x in [proj - lat] + [0.05 * i for i in range(6, 26)] if 0.05 < x <= proj + 1e-9}):
                p1 = (axis[0] * L, axis[1] * L)
                for part in _octi((dx - p1[0], dy - p1[1])):
                    firsts.append([p1, (p1[0] + part[0], p1[1] + part[1])])
        for first in firsts:
            pts = G.clean([q] + [(q[0] + f[0], q[1] + f[1]) for f in first] + [e2, e], 1e-4)
            if len(pts) < 2:
                continue
            dirs = [G.unit(a, b) for a, b in zip(pts, pts[1:])] + [t]
            if all(u[0] * v[0] + u[1] * v[1] > -1e-6 for u, v in zip(dirs, dirs[1:])) and pts not in out:
                out.append(pts)
    return out


def stub(B, items, base_n, ignore, pad, e, layer, w, net, clr, skip_old, step=0.05):
    """grid-routed single track from pad to the leg end e (the dog-legs did not fit) -> (pts pad -> e) | None."""
    half = max(abs(e[0] - pad["x"]), abs(e[1] - pad["y"])) / 2 + 1.5
    F = PK.Field(B, ((pad["x"] + e[0]) / 2, (pad["y"] + e[1]) / 2), half, step, own={net}, ignore=ignore, clearance=clr)
    for it in items.it[base_n:]:
        if it["net"] == net:
            continue
        for l in it["layers"]:
            if it["k"] == "seg" and l == layer:
                F.block_seg(it["a"], it["b"], it["w"], l, it["net"] or "")
        if it["k"] == "via":
            F.block_via(it["c"][0], it["c"][1], it["d"], it["net"] or "")
    seeds = F.shape_mask(pad)
    j, i = F.cell(*e)
    goal = np.zeros_like(seeds)                           # the leg end sits one pair gap from its partner leg, which the grid blocks: the cells at the end are open
    r = int(math.ceil(0.15 / step))
    goal[max(0, j - r):max(0, j + r + 1), max(0, i - r):max(0, i + r + 1)] = True
    d = PK.dist(F.free(layer, w + 0.04) | seeds | goal, seeds, step)
    if not (0 <= j < F.ny and 0 <= i < F.nx) or d[j, i] >= PK.INF / 2:
        return None
    pts = [e]
    while d[j, i] > 0:
        v, j2, i2 = min((d[j + a, i + b], j + a, i + b) for a in (-1, 0, 1) for b in (-1, 0, 1)
                        if (a or b) and 0 <= j + a < F.ny and 0 <= i + b < F.nx)
        if v >= d[j, i]:
            return None
        j, i = j2, i2
        pts.append(F.xy(j, i))
    out = [pts[0]]
    for k in range(1, len(pts) - 1):                      # corners only
        a, b, c = out[-1], pts[k], pts[k + 1]
        if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-7 and k > 1:
            out.append(b)
    out.append(pts[-1])
    out = G.clean(out[::-1], 1e-4)
    if len(out) < 2:
        return None
    c0 = (pad["x"], pad["y"])
    heads = [out]
    if math.hypot(out[0][0] - c0[0], out[0][1] - c0[1]) > 1e-6:      # the grid cell it left the pad from is not the pad centre: a via / pad end must sit on its centre
        dg, st = _octi((out[0][0] - c0[0], out[0][1] - c0[1]))
        heads = [[c0, (c0[0] + dg[0], c0[1] + dg[1])] + out, [c0, (c0[0] + st[0], c0[1] + st[1])] + out]
    for out in heads:
        out = G.clean(out, 1e-4)
        if len(out) < 2:
            continue
        c, dx, dy = out[-2], e[0] - out[-2][0], e[1] - out[-2][1]
        k = min(abs(dx), abs(dy))
        dg = (math.copysign(k, dx), math.copysign(k, dy))
        for m in ((c[0] + dg[0], c[1] + dg[1]), (c[0] + dx - dg[0], c[1] + dy - dg[1]), None):      # the last hop off the grid as a 45 degree dog-leg
            pts = G.clean(out[:-1] + ([m] if m else []) + [e], 1e-4)
            pcs = [("seg", layer, a, b, w) for a, b in zip(pts, pts[1:])]
            if pcs and check(items, pcs, net, clr, skip_old)[0] >= clr - 1e-6:
                return pts
    return None


def _eff(pts, pad):
    """length of a break-out as KiCad counts it: a run inside the pad counts straight from the pad centre to the last joint in the pad, the
    rest in full.  (Leaving the part in the pad out made two legs "equal" that differed by all of it: one leg may run 0.8 mm inside its pad.)"""
    inside = [k for k, q in enumerate(pts) if RC._in_pad(pad, q[0], q[1], 0.02)]
    k = max(inside, default=0)
    return math.hypot(pts[k][0] - pts[0][0], pts[k][1] - pts[0][1]) + G.length(pts[k:])


def breakout(items, pads, ends, t, layer, w, nets, clr, skip_old, bias=0.0, fallback=None, gap=None):
    """break-outs of both legs at one terminal -> ([pieces P], [pieces N], length P - length N) | (None, reason, item).
    pads = (pad P, pad N), ends = (leg end P, leg end N).  Dog-legs first (the pair of candidates with the least
    |skew + bias| wins); `fallback(pad, e, net)` grid-routes a leg the dog-legs cannot reach.
    `gap`: the pair's own gap on this layer. A break-out ends on its leg, which runs one gap from the partner leg; when
    the gap is below `clr` every candidate would be refused by its own partner, so the two legs are held to the gap."""
    slack = max(0.0, clr - gap) if gap is not None else 0.0

    def dog(k):
        ok, worst = [], (None, None)
        for pts in doglegs((pads[k]["x"], pads[k]["y"]), ends[k], t, axis=pad_axis(pads[k], ends[k])):
            pcs = [("seg", layer, a, b, w) for a, b in zip(pts, pts[1:])]
            g, it = check(items, pcs, nets[k], clr, skip_old, (nets[1 - k], slack) if slack else None)
            if g >= clr - 1e-6:
                ok.append((pts, pcs, _eff(pts, pads[k])))
            elif worst[0] is None or g > worst[0]:
                worst = (g, it)
        return ok, worst[1]
    cands, why = [], [None, None]
    for k in (0, 1):
        ok, why[k] = dog(k)
        cands.append(ok)
    best = None
    for a in cands[0]:
        for b in cands[1]:
            if min(G.seg_seg(p[2], p[3], q[2], q[3]) for p in a[1] for q in b[1]) < w + clr - slack - 1e-6:
                continue
            key = (round(abs(a[2] - b[2] + bias), 3), a[2] + b[2])
            if best is None or key < best[0]:
                best = (key, a, b)
    if best is not None:
        return best[1][1], best[2][1], best[1][2] - best[2][2]
    if fallback:
        for first in (0, 1):                               # one leg at a time; the second sees the first
            mark = items.mark()
            got = {}
            for k in (first, 1 - first):
                ok, _w = dog(k)
                c = min(ok, key=lambda x: x[2]) if ok else None
                if c is None:
                    pts = fallback(pads[k], ends[k], layer, nets[k])
                    c = (pts, [("seg", layer, a, b, w) for a, b in zip(pts, pts[1:])], _eff(pts, pads[k])) if pts else None
                if c is None:
                    break
                got[k] = c
                for p in c[1]:
                    items.seg(p[2], p[3], p[4], p[1], nets[k])
            items.rollback(mark)
            if len(got) == 2:
                return got[0][1], got[1][1], got[0][2] - got[1][2]
    bad = 0 if not cands[0] else 1
    if not cands[bad]:
        return None, f"no clear break-out for {pads[bad]['ref']}.{pads[bad]['num']}", why[bad]
    return None, f"break-outs at {pads[0]['ref']} foul each other", None


COUPLE = 1.5      # a leg is coupled while its partner is within COUPLE x (width + gap) centre to centre (the review's measure)


def bump(items, pieces, net, extra, side, clr, skip_old, lo, hi, hmax=0.6, flat=0.3, lead=0.15, mate=None, gap=None, low=False):
    """lengthen `pieces[lo:hi]` (the coupled part of the short leg) by `extra` mm with 45 degree trapezoids on the side
    away from the partner (`side` = +1 left of travel), nearest the ends first.  -> (pieces, mm still missing).
    `mate` = the partner net, `gap` = the pair gap ({layer: mm} or mm): a trapezoid starts and ends on the leg, one pair gap
    from the partner, so the partner is judged against the gap, not the routing clearance (as `breakout` does).  With the gap
    under the clearance (0.127 against 0.130) every trapezoid was refused and no skew was ever compensated.
    `low`: trapezoids just under (COUPLE - 1) x (width + gap) high: the partner stays inside the coupling distance, so the
    compensation adds no uncoupled length (more of them; pairs.reshape swaps them in on the settled legs)."""
    def _mate(layer):
        g = gap.get(layer) if isinstance(gap, dict) else gap
        return (mate, clr - g) if mate and g is not None and g < clr else None
    out = list(pieces)
    k2 = 2 * (math.sqrt(2) - 1)
    for k in sorted(range(lo, hi), key=lambda k: min(k - lo, hi - 1 - k)):
        p = out[k]
        if extra <= 0.02:
            break
        if p[0] != "seg":
            continue
        a, b = p[2], p[3]
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        u = G.unit(a, b)
        n = G.left(u)
        o = (n[0] * side, n[1] * side)
        new, s0 = [], lead
        prev = a
        while extra > 0.02:
            hgt = min(hmax, extra / k2)
            g = gap.get(p[1]) if isinstance(gap, dict) else gap
            if low and g:
                hgt = min(hgt, 0.9 * (COUPLE - 1) * (p[4] + g))
            if s0 + 2 * hgt + flat + lead > L:
                break
            p1 = (a[0] + u[0] * s0, a[1] + u[1] * s0)
            p2 = (p1[0] + (u[0] + o[0]) * hgt, p1[1] + (u[1] + o[1]) * hgt)
            p3 = (p2[0] + u[0] * flat, p2[1] + u[1] * flat)
            p4 = (p3[0] + (u[0] - o[0]) * hgt, p3[1] + (u[1] - o[1]) * hgt)
            trap = [("seg", p[1], x, y, p[4]) for x, y in ((p1, p2), (p2, p3), (p3, p4))]
            if check(items, trap, net, clr, skip_old, _mate(p[1]))[0] >= clr - 1e-6:
                new += [("seg", p[1], prev, p1, p[4])] + trap
                prev = p4
                extra -= hgt * k2
                s0 += 2 * hgt + flat + 2 * lead
            else:
                s0 += 0.4
        if new:
            out[k] = new + [("seg", p[1], prev, b, p[4])]
    flat_out = []
    for p in out:
        flat_out += p if isinstance(p, list) else [p]
    return flat_out, max(0.0, extra)
