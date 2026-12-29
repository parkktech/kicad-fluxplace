"""`free-pins --cut N`: a pin that is still shut in gets its stub and via at the place where the fewest nets are in the way, and those
nets are cut there.

The way across the board has room in the layers below; a place for a via beside a pin has none to spare.  So the scarce thing is laid
first, and the tracks that ran there are left to the router: `start` takes their remains as a lead, `keep_ways_out` keeps the new stubs
and vias.  Only free tracks give way: no via, no locked copper, no supply, no pair, and no track by which another pin gets to its via."""
import collections
import heapq
import math
import multiprocessing as mp

from . import coplace as CP, scoperoute as SR

GRID_MM = 0.05
REACH_MM = 2.5             # how far from the pin the via may stand
STEP = 0.02                # what a step of the grid costs, in nets cut
ELSE_MM = 0.3              # a second try of `apart` takes a place at least so far from the first
AGAIN = 0.3                # a net that is cut already
EPS = 1e-3
_JOB = {}                  # what the workers read: set before they are started


def links(ids, items):
    """[{neighbour}] among the pads, tracks and vias of one net: the end or the middle of the one lies in the other."""
    at = [(frozenset(k for k in ids if x.IsOnLayer(k)), SR._ends(x) if hasattr(x, "GetStart") and not hasattr(x, "GetNumber") else [x.GetPosition()], x.GetBoundingBox()) for x in items]
    got = [set() for _ in items]
    for i, (la, ea, a) in enumerate(at):
        for j in range(i):
            lb, eb, b = at[j]
            if la & lb and a.Intersects(b) and (any(items[j].HitTest(p) for p in ea) or any(items[i].HitTest(p) for p in eb)):
                got[i].add(j)
                got[j].add(i)
    return got


def outlets(pcb, ids, pads, tracks, longest=None):
    """{index of a pad: [index of the tracks and the via by which it gets to another layer]}, the shortest way for each pad; {} entry
    for a pad with a hole.  `longest`: ways longer than that many mm are left out."""
    n, near, out = len(pads), links(ids, list(pads) + list(tracks)), {}
    size = [0.0] * n + [pcb.ToMM(t.GetLength()) if t.Type() != pcb.PCB_VIA_T else 0.0 for t in tracks]
    for i, p in enumerate(pads):
        if p.HasHole():
            out[i] = []
            continue
        best, back, todo = {i: 0.0}, {}, [(0.0, i)]
        while todo:
            d, k = heapq.heappop(todo)
            if d > best[k] or (longest and d > longest):
                continue
            if k >= n and tracks[k - n].Type() == pcb.PCB_VIA_T and CP._through(tracks[k - n], pcb):
                way = []
                while k != i:
                    way.append(k - n)
                    k = back[k]
                out[i] = way
                break
            for m in near[k]:
                if m >= n and d + size[m] < best.get(m, math.inf):         # not through another pad: that pin's own way counts there
                    best[m], back[m] = d + size[m], k
                    heapq.heappush(todo, (d + size[m], m))
    return out


def _held(sc):
    """The numbers of the tracks that must not be cut: the way of a pin to its via."""
    pads, out = collections.defaultdict(list), set()
    for f in sc.b.GetFootprints():
        for p in f.Pads():
            if p.GetNetname() in sc.tracks and p.IsOnCopperLayer():
                pads[p.GetNetname()].append(p)
    for net, ps in pads.items():
        if net in sc.kept:
            continue
        ts = sc.tracks[net]
        out |= {ts[k][0] for w in outlets(sc.pcb, sc.ids, ps, [t for _, t in ts]).values() for k in w}
    return out


class Ground:
    """The copper, holes and forbidden areas of a scene as shapes with the distance each asks for."""

    def __init__(self, sc):
        import numpy as np
        self.np, self.sc, mm = np, sc, sc.pcb.ToMM
        _, _, self.vh, self.hc, self.hh, self.edge = sc.rule[:6]
        self.outer = 1 | 1 << len(sc.ids) - 1
        inpad = ((sc.cons or {}).get("route") or {})
        self.web = None if not inpad.get("via_in_pad") else 0.05 if inpad.get("via_over_pad_edge_mm") is None else -float(inpad["via_over_pad_edge_mm"])
        d = sc.b.GetDesignSettings()
        none = max(mm(d.m_NetSettings.GetDefaultNetclass().GetClearance()), mm(d.m_MinClearance))
        cl = lambda w: sc.net[w]["cl"] if w in sc.net else none                                     # noqa: E731
        poly = lambda w, k: [float(v) for v in w[k + 1:k + 1 + 2 * int(w[k])]]                      # noqa: E731
        self.items, self.loops = [], []                                     # (kind, net, layers, lines, half width, solid, clearance, hole, number)
        for w in sc.rows:
            if w[0] == "PAD":
                hole, ls = w[5].split(":"), self._ring(poly(w, 9))
                size = float(hole[0])
                key = (w[1], w[2], w[7], w[8])
                bore = None
                if size > 0:
                    x, y, less = float(w[7]), float(w[8]), (size - float(hole[1])) / 2 if len(hole) > 1 else 0.0
                    dx, dy = (less * float(hole[2]), less * float(hole[3])) if less else (0.0, 0.0)
                    bore = (np.array([[x - dx, y - dy, x + dx, y + dy]]), size / 2 - less)
                self.items.append(("pad", w[3], int(w[4]), ls, 0.0, True, max(sc.over.get(key, 0.0), cl(w[3])), bore, key))
            elif w[0] == "AREA":
                self.items.append(("area", (w[1] == "1", w[2] == "1"), int(w[3]), self._ring(poly(w, 4)), 0.0, True, 0.0, None, None))
            elif w[0] == "NOHOLE":
                self.items.append(("bar", "-", 0, self._ring(poly(w, 1)), 0.0, True, 0.0, None, None))
            elif w[0] == "LOOP":
                self.loops.append(self._ring([float(v) for v in w[2:2 + 2 * int(w[1])]]))
        for _, row in CP._windows(sc)[1]:
            w = row.split(" ")
            self.items.append(("mask", w[1], int(w[2]), self._ring(poly(w, 3)), 0.0, True, 0.0, None, None))
        held = _held(sc)
        for net, ts in sc.tracks.items():
            word = sc.word.get(net, "-")
            for i, t in ts:
                if t.Type() == sc.pcb.PCB_VIA_T:
                    (x, y), = SR._pts(t)
                    at = np.array([[x, y, x, y]])
                    self.items.append(("via", word, -1, at, mm(t.GetWidth(sc.ids[0])) / 2, False, cl(word), (at, mm(t.GetDrillValue()) / 2), i))
                    continue
                pts = [(mm(p.x), mm(p.y)) for p in ([t.GetStart(), t.GetMid(), t.GetEnd()] if t.Type() == sc.pcb.PCB_ARC_T else [t.GetStart(), t.GetEnd()])]
                free = word in sc.net and net not in sc.kept and not t.IsLocked() and t.Type() == sc.pcb.PCB_TRACE_T and i not in held
                more = 0.05 if len(pts) > 2 else 0.0                       # an arc as two lines: they stay inside it
                self.items.append(("free" if free else "track", word, 1 << sc.ids.index(t.GetLayer()), np.array([[*a, *b] for a, b in zip(pts, pts[1:])]),
                                   mm(t.GetWidth()) / 2 + more, False, cl(word), None, i))
        self.box = np.array([[g[:, [0, 2]].min() - r, g[:, [1, 3]].min() - r, g[:, [0, 2]].max() + r, g[:, [1, 3]].max() + r] for _, _, _, g, r, *_ in self.items])

    def _ring(self, v):
        p = list(zip(v[0::2], v[1::2]))
        return self.np.array([[*a, *b] for a, b in zip(p, p[1:] + p[:1])])

    def far(self, X, Y, lines, r, solid):
        """Distance of every point from the shape; 0 and less inside."""
        np = self.np
        d, inn = np.full(X.shape, 99.0), np.zeros(X.shape, bool)
        for ax, ay, bx, by in lines:
            dx, dy = bx - ax, by - ay
            q = dx * dx + dy * dy
            k = np.clip(((X - ax) * dx + (Y - ay) * dy) / q, 0, 1) if q else 0.0
            d = np.minimum(d, np.hypot(X - ax - k * dx, Y - ay - k * dy))
            if solid and ay != by:
                inn ^= ((ay > Y) != (by > Y)) & (X < (bx - ax) * (Y - ay) / (by - ay) + ax)
        return np.where(inn, -d, d) - r

    def field(self, g, reach):
        """The ground around a group of pins: where its track and its via may lie, and which nets each cuts there."""
        np, sc = self.np, self.sc
        word = sc.word[g["net"]]
        me = sc.net[word]
        half, ring, hole = me["w"] / 2, me["vd"] / 2, me["vh"] / 2
        side = 1 << g["side"]
        xs, ys = [p[0] for p in g["at"]], [p[1] for p in g["at"]]
        x0, y0, x1, y1 = min(xs) - reach, min(ys) - reach, max(xs) + reach, max(ys) + reach
        X, Y = np.meshgrid(np.arange(x0, x1 + GRID_MM / 2, GRID_MM), np.arange(y0, y1 + GRID_MM / 2, GRID_MM))
        track, via, own = (np.ones(X.shape, bool), np.ones(X.shape, bool), np.zeros(X.shape, bool))
        tcut, vcut = {}, {}
        inside, rim = np.zeros(X.shape, bool), np.full(X.shape, 99.0)
        for lines in self.loops:
            if lines[:, 0].size:
                d = self.far(X, Y, lines, 0.0, True)
                inside ^= d < 0
                rim = np.minimum(rim, abs(d))
        track &= inside & (rim >= half + self.edge - EPS)
        via &= inside & (rim >= ring + self.edge - EPS)
        b, m = self.box, max(ring + max([me["cl"]] + [i[6] for i in self.items]), hole + max(self.hc, self.hh), ring + self.hc) + GRID_MM
        whole = {"track": track, "via": via, "own": own}
        for i in np.nonzero((b[:, 0] < x1 + m) & (b[:, 2] > x0 - m) & (b[:, 1] < y1 + m) & (b[:, 3] > y0 - m))[0]:
            kind, net, on, lines, r, solid, cl, bore, num = self.items[i]
            c0, r0 = max(0, int((b[i, 0] - m - x0) / GRID_MM)), max(0, int((b[i, 1] - m - y0) / GRID_MM))
            part = (slice(r0, max(r0 + 1, int((b[i, 3] + m - y0) / GRID_MM) + 2)), slice(c0, max(c0 + 1, int((b[i, 2] + m - x0) / GRID_MM) + 2)))
            x, y = X[part], Y[part]
            if not x.size:
                continue
            track, via, own = (whole[k][part] for k in ("track", "via", "own"))          # views: what is set here is set in the whole
            d = self.far(x, y, lines, r, solid)
            if bore:
                h = self.far(x, y, bore[0], bore[1], False)
                via &= h >= hole + self.hh - EPS
                if net != word:
                    via &= h >= ring + self.hc - EPS
                    track &= h >= half + self.hc - EPS
            if kind == "area":
                if net[0]:
                    via &= d >= ring - EPS
                if net[1] and on & side:
                    track &= d >= half - EPS
                continue
            if kind == "bar":
                via &= d >= hole + self.hc - EPS
                continue
            if kind == "mask":
                if net != word:
                    if on & self.outer:
                        via &= d >= ring - EPS
                    if on & side:
                        track &= d >= half - EPS
                continue
            if net == word:
                if kind == "pad" and on:
                    via &= (d >= ring - EPS) if self.web is None or bore else ((-d >= hole + self.web - EPS) | (d >= hole + self.web - EPS))
                if on & side and (num in g["pads"] if kind == "pad" else num in g["items"]):
                    own |= d <= min(-0.03, 0.6 * float(d.min()))            # well inside: what only touches is not joined for KiCad
                continue
            gap = max(cl, me["cl"])
            v = (d < ring + gap - EPS) | (d < hole + self.hc - EPS)
            t = d < half + gap - EPS if on & side else None
            if kind == "free":
                for got, on_ in ((vcut, v), (tcut, t)):
                    if on_ is not None and on_.any():
                        got[i] = np.zeros(X.shape, bool)
                        got[i][part] = on_
            else:
                via &= ~v
                if t is not None:
                    track &= ~t
        return {"X": X, "Y": Y, **whole, "tcut": tcut, "vcut": vcut, "half": half, "ring": ring, "hole": hole, "cl": me["cl"], "g": g, "word": word, "side": side}

    def narrow(self, f, way):
        """The outlet `way` of another pin takes its place in the ground of `f`."""
        if way["word"] == f["word"]:
            via = self.far(f["X"], f["Y"], self.np.array([[*way["via"], *way["via"]]]), way["hole"], False)
            f["via"] &= via >= f["hole"] + self.hh - EPS
            return
        gap = max(way["cl"], f["cl"])
        at = self.np.array([[*way["via"], *way["via"]]])
        d, h = self.far(f["X"], f["Y"], at, way["ring"], False), self.far(f["X"], f["Y"], at, way["hole"], False)
        f["via"] &= (d >= f["ring"] + gap - EPS) & (h >= f["hole"] + self.hh - EPS) & (h >= f["ring"] + self.hc - EPS) & (d >= f["hole"] + self.hc - EPS)
        f["track"] &= (d >= f["half"] + gap - EPS) & (h >= f["half"] + self.hc - EPS)
        if way["pts"]:
            d = self.far(f["X"], f["Y"], self.np.array([[*a, *b] for a, b in zip(way["pts"], way["pts"][1:])]), way["half"], False)
            f["via"] &= (d >= f["ring"] + gap - EPS) & (d >= f["hole"] + self.hc - EPS)
            if way["side"] == f["side"]:
                f["track"] &= d >= f["half"] + gap - EPS

    def way(self, f, cut):
        """The outlet that cuts the fewest nets, or None. -> {"pts": [(x, y)], "via": (x, y), "cost", "items": numbers of `items` it cuts}"""
        np = self.np
        price = lambda i: AGAIN if self.items[i][1] in cut else 1.0                                  # noqa: E731
        by = collections.defaultdict(list)
        for i in f["vcut"]:
            by[self.items[i][1]].append(i)
        load = np.zeros(f["X"].shape)
        for ids in by.values():
            load += price(ids[0]) * np.logical_or.reduce([f["vcut"][i] for i in ids])
        track, via, tcut = f["track"], f["via"], f["tcut"]
        rows, cols = track.shape
        walk = [(k, m.ravel(), price(k)) for k, m in tcut.items()]
        T, Vg, W = track.ravel(), via.ravel(), load.ravel()
        if not (Vg & (T | f["own"].ravel())).any():
            return None
        dist, back, todo, best = {}, {}, [], (math.inf, None)
        for c in np.nonzero(f["own"].ravel())[0]:
            dist[int(c)] = 0.0
            todo.append((0.0, int(c)))
        heapq.heapify(todo)
        steps = [(a, b, math.hypot(a, b) * STEP) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]
        cost = sum((m.astype(float) * p for _, m, p in walk), np.zeros(rows * cols))
        while todo:
            d, c = heapq.heappop(todo)
            if d > dist[c] or d >= best[0]:
                continue
            if Vg[c] and d + W[c] < best[0]:
                best = (d + W[c], c)
            y, x = divmod(c, cols)
            for a, b, s in steps:
                if 0 <= y + a < rows and 0 <= x + b < cols:
                    n = c + a * cols + b
                    if T[n]:
                        e = d + s + max(0.0, cost[n] - cost[c])
                        if e < dist.get(n, math.inf):
                            dist[n], back[n] = e, c
                            heapq.heappush(todo, (e, n))
        if best[1] is None:
            return None
        X, Y, cells, c = f["X"].ravel(), f["Y"].ravel(), [best[1]], best[1]
        while c in back:
            c = back[c]
            cells.append(c)
        cells.reverse()
        cut_here = {i for i, m in f["vcut"].items() if m.ravel()[best[1]]} | {i for i, m, _ in walk if len(cells) > 1 and any(m[c] for c in cells)}
        turn = [cells[0]] + [b for a, b, c in zip(cells, cells[1:], cells[2:]) if b - a != c - b] + [cells[-1]]
        pts = [(round(float(X[c]), 4), round(float(Y[c]), 4)) for c in turn] if len(cells) > 1 else []
        return {"pts": pts, "via": (round(float(X[best[1]]), 4), round(float(Y[best[1]]), 4)), "cost": best[0], "items": cut_here,
                **{k: f[k] for k in ("word", "half", "ring", "hole", "cl", "side", "g")}}

    def rest(self, i, ways, box=None):
        """What is left of the track `i` beside the new outlets: [(x, y, x, y)]; with `box` only what lies outside it."""
        np = self.np
        _, net, on, lines, r, _, cl, _, _ = self.items[i]
        ax, ay, bx, by = lines[0]
        n = max(2, int(math.hypot(bx - ax, by - ay) / 0.02) + 1)
        k = np.linspace(0, 1, n)
        x, y, ok = ax + (bx - ax) * k, ay + (by - ay) * k, np.ones(n, bool)
        for w in ways:
            gap, at = max(cl, w["cl"]), np.array([[*w["via"], *w["via"]]])
            ok &= self.far(x, y, at, w["ring"], False) >= r + gap + 0.01
            ok &= self.far(x, y, at, w["hole"], False) >= r + self.hc + 0.01
            if w["pts"] and w["side"] == on:
                ok &= self.far(x, y, np.array([[*a, *b] for a, b in zip(w["pts"], w["pts"][1:])]), w["half"], False) >= r + gap + 0.01
        if box:
            ok &= (x < box[0]) | (x > box[2]) | (y < box[1]) | (y > box[3])
        out, first = [], None
        for j in range(n + 1):
            if j < n and ok[j] and first is None:
                first = j
            elif first is not None and (j == n or not ok[j]):
                if math.hypot(x[j - 1] - x[first], y[j - 1] - y[first]) > 0.2:
                    out.append((x[first], y[first], x[j - 1], y[j - 1]))
                first = None
        return out


def _field(k):
    return _JOB["f"](k)


def _fields(ground, shut, reach, threads):
    _JOB["f"] = lambda k: ground.field(shut[k], reach)
    if len(shut) > 20:                                                         # the workers are forked: they see the ground as it stands
        with mp.get_context("fork").Pool(min(threads or 4, len(shut))) as pool:
            fields = pool.map(_field, range(len(shut)), chunksize=4)
    else:
        fields = [_field(k) for k in range(len(shut))]
    return [f for f in fields if f["own"].any()]


def _rows(sc, ground, ways, boxes=None):
    """-> (rows for coplace.apply, its `win`): the outlets, and what they leave of the tracks they cut."""
    names = {sc.word[n]: n for n in sc.word}
    layer = [str(sc.b.GetLayerName(i)) for i in sc.ids]
    rows, idx = [], {}
    of = collections.defaultdict(list)
    for k, w in enumerate(ways):
        for i in w["items"]:
            of[i].append(k)
    for i, ks in sorted(of.items()):
        _, net, on, _, r, *_, num = ground.items[i]
        idx[num] = SR._key(next(t for k, t in sc.tracks[names[net]] if k == num))
        rows.append(f"GONE {num}")
        rows += [f"SEG {net} {layer[on.bit_length() - 1]} " + " ".join(f"{v:.4f}" for v in q) + f" {2 * r:.4f}" for q in ground.rest(i, [ways[k] for k in ks], boxes and boxes[ks[0]])]
    for w in ways:
        la = layer[w["side"].bit_length() - 1]
        rows += [f"SEG {w['word']} {la} {a[0]:.4f} {a[1]:.4f} {b[0]:.4f} {b[1]:.4f} {2 * w['half']:.4f}" for a, b in zip(w["pts"], w["pts"][1:])]
        rows.append(f"VIA {w['word']} {w['via'][0]:.4f} {w['via'][1]:.4f} {2 * w['ring']:.4f} {2 * w['hole']:.4f}")
    return rows, {"names": names, "refs": {}, "idx": idx}


def plan(sc, shut, most, reach=REACH_MM, threads=None):
    """An outlet for each group of `shut` that needs no more than `most` nets cut. -> (rows for coplace.apply, its `win`, [groups that got one], nets cut)"""
    ground = Ground(sc)
    fields = _fields(ground, shut, reach, threads)
    fields.sort(key=lambda f: int((f["via"] & f["track"]).sum()))              # the one with the least choice first
    ways, cut = [], set()
    for f in fields:
        for w in ways:
            if abs(w["via"][0] - f["g"]["at"][0][0]) < 3 * reach and abs(w["via"][1] - f["g"]["at"][0][1]) < 3 * reach:
                ground.narrow(f, w)
        w = ground.way(f, cut)
        if w and len({ground.items[i][1] for i in w["items"]}) <= most:
            ways.append(w)
            cut |= {ground.items[i][1] for i in w["items"]}
    rows, win = _rows(sc, ground, ways)
    return rows, win, [w["g"] for w in ways], {win["names"][n] for n in cut}


def apart(sc, shut, most, threads=None, reach=REACH_MM):
    """Outlets that do not touch each other: the box of each, g["room"] mm round it, holds no other, and no net is cut by two of them.
    -> [{"g", "via", "box", "cut": [nets], "rows", "win"}], the ones that cut the fewest nets first.  A place named in g["not"] is not taken again."""
    ground, got, nets = Ground(sc), [], set()
    ways = []
    for f in _fields(ground, shut, reach, threads):
        for x, y in f["g"].get("not", ()):
            f["via"] &= ground.np.hypot(f["X"] - x, f["Y"] - y) > ELSE_MM
        w = ground.way(f, ())
        if w:
            cut = {ground.items[i][1] for i in w["items"]}
            if len(cut) <= most:
                ways.append((w["cost"], w["g"]["pins"], w, cut))
    for _, _, w, cut in sorted(ways, key=lambda q: q[:2]):
        pts, room = w["pts"] + [w["via"]], w["g"]["room"]
        box = (min(p[0] for p in pts) - room, min(p[1] for p in pts) - room, max(p[0] for p in pts) + room, max(p[1] for p in pts) + room)
        if (cut | {w["word"]}) & nets or any(box[0] < o["box"][2] and o["box"][0] < box[2] and box[1] < o["box"][3] and o["box"][1] < box[3] for o in got):
            continue
        nets |= cut | {w["word"]}
        rows, win = _rows(sc, ground, [w], [box])
        got.append({"g": w["g"], "via": w["via"], "box": box, "cut": sorted(win["names"][n] for n in cut), "rows": "\n".join(rows), "win": win})
    return got
