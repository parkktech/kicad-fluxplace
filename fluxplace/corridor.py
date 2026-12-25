"""Routing corridors during placement: is there room between the parts for the copper their connections need?

A coarse grid over the board.  Demand: every connection between two modules (the edges of ratsnest.Net) asks for its lane width
(track + clearance, the pair's own width and gap, the copper width a high-current net needs) along both L-shaped ways round, half on each.
Horizontal and vertical demand are kept apart, as the layers are.  Supply: the signal layers' width in the cell, half per direction,
less what pads, the outline and track keep-outs take.  Short supply = mm of lane that does not fit; the placer's cost charges it, so
blocks leave the channel open that their own wiring needs instead of closing up and leaving it to the router.

High-current nets that are poured on a signal layer are demand too (their copper shares the layer with the signals); a net with a
plane of its own is not.  `[floorplan] corridor_weight` (default 1.0; 0 = off), `corridor_cell_mm` (2.0).  Layers and utilisation are
those of the pre-route congestion check (`[preroute] signal_layers`, `utilisation`)."""
import numpy as np

from . import nativeplan as NP

CELL = 2.0
UTIL = 0.7


def lane_widths(B, cons, cls, nets, plane, default):
    """{net: mm of board one connection of the net needs} for the given nets."""
    from . import power as PW
    nc = (cons or {}).get("pairs") or {}
    out = {}
    for n in nets:
        w = default
        p = ((cons or {}).get("power") or {}).get(n)
        if isinstance(p, dict):
            w = max(w, (PW.track_width_mm(cons, n, 0.0) or 0.0) + B["clearance"])
        elif (cls.get(n) or {}).get("class") == "pair":
            fam = max((k for k in nc if isinstance(nc[k], dict) and n.startswith(k)), key=len, default=None)
            f = nc.get(fam) or {}
            tw, gap = f.get("width_mm"), f.get("gap_mm")
            if isinstance(tw, (int, float)) and isinstance(gap, (int, float)):
                w = max(w, float(tw) + (float(gap) + B["clearance"]) / 2.0)      # a leg's share of the pair's lane
        out[n] = w
    return out


def power_lanes(B, cons, plane):
    """nets whose wide copper competes with signals for the routing layers: a [power] width, and neither a plane nor a pour of their own."""
    from . import netclass as NC, power as PW
    pads = NC.net_pads(B)
    out = []
    for n, p in sorted(((cons or {}).get("power") or {}).items()):
        if not isinstance(p, dict) or len(pads.get(n, ())) < 2 or NC.is_ground(n) or (plane.get(n) or {}).get("kind") in ("plane", "pour"):      # a pour flows round the tracks: no lane on every branch
            continue
        if (PW.track_width_mm(cons, n, 0.0) or 0.0) > 0:
            out.append(n)
    return out


class Corridor:
    """net: ratsnest.Net; width: mm per net number; blocks: (body, dx, dy, mm2, layers) of every pad."""

    def __init__(self, B, net, width, blocks, layers, cell=CELL, util=UTIL):
        from . import fluxmap as FM, geom as GM
        self.net, self.width, self.cell, self.nl = net, np.asarray(width, float), float(cell), max(1, int(layers))
        x0, y0, x1, y1 = B["bbox"]
        self.x0, self.y0 = x0, y0
        self.nx, self.ny = int((x1 - x0) / cell) + 1, int((y1 - y0) / cell) + 1
        poly = FM._outline(B)
        keep = [z for z in B["zones"] if z["keepout"] and z["no_tracks"] and z["pts"]]
        free = np.zeros((self.ny, self.nx))
        for j in range(self.ny):
            for i in range(self.nx):
                for fx in (1 / 6, .5, 5 / 6):
                    for fy in (1 / 6, .5, 5 / 6):
                        x, y = x0 + (i + fx) * cell, y0 + (j + fy) * cell
                        if GM.poly_has(poly, x, y):
                            blocked = sum(1 for z in keep if GM.poly_has(z["pts"], x, y))
                            free[j, i] += max(0.0, 1.0 - min(1.0, blocked)) / 9.0
        self.free = free
        self.full = cell * self.nl * util / 2.0                       # mm of lane width per cell and direction, nothing in the way
        # a lane wider than that fills neighbouring rows; what is over one row is spread over the signal layers
        xe, xo, xw = [], [], []
        for e, k in enumerate(net.en):
            w = self.width[k]
            if w > self.full:
                w = self.full + (w - self.full) / self.nl
            r = max(1, int(np.ceil(w / self.full - 1e-9)))
            for q in range(r):
                xe.append(e)
                xo.append(q - (r - 1) // 2)
                xw.append(w / r)
        self.xe, self.xo, self.xw = np.array(xe, int), np.array(xo, int), np.array(xw, float)
        self.bb, self.bx, self.by, self.ba = (np.array(v, t) for v, t in zip(blocks, (int, float, float, float)))
        self.of = [np.where(self.bb == k)[0] for k in range(net.nbody)]
        self.of0, self.of_all = np.concatenate([[0], np.cumsum([len(v) for v in self.of], dtype=int)]).astype(int), np.concatenate(self.of + [np.zeros(0, int)])
        self.restart()

    def restart(self):
        self.dh = np.zeros((self.ny, self.nx + 1))                    # difference arrays: demand = cumulative sum
        self.dv = np.zeros((self.ny + 1, self.nx))
        self.block = np.zeros((self.ny, self.nx))
        self.cells = None
        self.lanes = None
        self.val = None

    def _block_idx(self, v, pose):
        k = self.bb[v]
        q = (pose[k, 2].astype(int) // 90) % 4
        c, s = np.array([1., 0., -1., 0.])[q], np.array([0., 1., 0., -1.])[q]
        X, Y = pose[k, 0], pose[k, 1]
        i = ((X + self.bx[v] * c + self.by[v] * s - self.x0) // self.cell)
        j = ((Y - self.bx[v] * s + self.by[v] * c - self.y0) // self.cell)
        ok = (i >= 0) & (i < self.nx) & (j >= 0) & (j < self.ny) & (pose[k, 3] > 0)
        return np.where(ok, j * self.nx + i, -1).astype(int)

    def _lay(self, rows, sign):
        """rows: (ia, ja, ib, jb, w, row offset)"""
        if not len(rows):
            return
        ia, ja, ib, jb = (rows[:, k].astype(int) for k in range(4))
        w = sign * rows[:, 4] / 2.0
        i0, i1, j0, j1 = np.minimum(ia, ib), np.maximum(ia, ib) + 1, np.minimum(ja, jb), np.maximum(ja, jb) + 1
        hz, vt = i1 - i0 > 1, j1 - j0 > 1                             # a run inside one column needs no horizontal lane
        off = rows[:, 5].astype(int)
        for j in (ja + off, jb + off):
            m = hz & (j >= 0) & (j < self.ny)
            np.add.at(self.dh, (j[m], i0[m]), w[m])
            np.add.at(self.dh, (j[m], i1[m]), -w[m])
        for i in (ia + off, ib + off):
            m = vt & (i >= 0) & (i < self.nx)
            np.add.at(self.dv, (j0[m], i[m]), w[m])
            np.add.at(self.dv, (j1[m], i[m]), -w[m])

    def _rows(self):
        N = self.net
        ok = (N.ia >= 0) & (N.body[N.ia] != N.body[N.ib])
        r = np.zeros((len(ok), 4))
        e = np.where(ok)[0]
        for c, (arr, ax, o, n) in enumerate(((N.a, 0, self.x0, self.nx), (N.a, 1, self.y0, self.ny), (N.b, 0, self.x0, self.nx), (N.b, 1, self.y0, self.ny))):
            r[e, c] = np.clip((arr[e, ax] - o) // self.cell, 0, n - 1)
        x = np.empty((len(self.xe), 6))
        x[:, :4], x[:, 4], x[:, 5] = r[self.xe], self.xw * ok[self.xe], self.xo
        return x

    def short(self):
        """mm of lane width x cells that does not fit, for the state `net` stands at."""
        L = NP.lib()
        if L:
            self.val = round(NP.corridor(L, self), 6)
            return self.val
        N = self.net
        rows = self._rows()
        if self.cells is None:
            self.cells = self._block_idx(np.arange(len(self.bb)), N.pose)
            ok = self.cells >= 0
            np.add.at(self.block.ravel(), self.cells[ok], self.ba[ok])
            self._lay(rows, 1.0)
            self.lanes, self.pose = rows, N.pose.copy()
        else:
            ch = np.where((rows != self.lanes).any(1))[0]
            bo = np.where((N.pose != self.pose).any(1))[0]
            if not len(ch) and not len(bo):
                return self.val
            self._lay(self.lanes[ch], -1.0)
            self._lay(rows[ch], 1.0)
            self.lanes = rows
            v = np.concatenate([self.of[k] for k in bo]) if len(bo) else bo
            if len(v):
                new = self._block_idx(v, N.pose)
                flat = self.block.ravel()
                old = self.cells[v]
                np.add.at(flat, old[old >= 0], -self.ba[v][old >= 0])
                np.add.at(flat, new[new >= 0], self.ba[v][new >= 0])
                self.cells[v] = new
            self.pose = N.pose.copy()
        H, V, cap = self.fields()
        self.val = round(float(np.maximum(0.0, H - cap).sum() + np.maximum(0.0, V - cap).sum()), 6)
        return self.val

    def fields(self):
        """(horizontal demand, vertical demand, supply per direction) in mm of lane width per cell."""
        H = np.cumsum(self.dh, 1)[:, :-1]
        V = np.cumsum(self.dv, 0)[:-1, :]
        cap = self.full * np.maximum(0.0, self.free - self.block / (self.cell * self.cell * self.nl))
        return H, V, cap

    def pinches(self, n=5):
        """[(mm short, x, y, direction)] the narrowest places, worst first."""
        H, V, cap = self.fields()
        out = []
        for d, F in (("horizontal", H), ("vertical", V)):
            sh = F - cap
            for k in np.argsort(-sh, axis=None)[:n]:
                j, i = divmod(int(k), self.nx)
                if sh[j, i] > 1e-6:
                    out.append((round(float(sh[j, i]), 2), round(self.x0 + (i + .5) * self.cell, 1), round(self.y0 + (j + .5) * self.cell, 1), d))
        return sorted(out, reverse=True)[:n]


def pad_blocks(B, of, mods, idx, nl, cell):
    """(body, dx, dy, mm2 x layers) of every pad, a pad wider than a cell cut into pieces no wider than half a cell."""
    out = ([], [], [], [])
    for p in B["pads"]:
        if p["ref"] not in of:
            continue
        m = idx[of[p["ref"]]]
        ox, oy = mods[m]["pos"]
        w, h = 2 * p["ex"], 2 * p["ey"]
        a, b = max(1, int(np.ceil(w / cell - 1e-9)) * 2 if w > cell else 1), max(1, int(np.ceil(h / cell - 1e-9)) * 2 if h > cell else 1)
        for i in range(a):
            for j in range(b):
                out[0].append(m)
                out[1].append(p["x"] - ox + ((i + .5) / a - .5) * w)
                out[2].append(p["y"] - oy + ((j + .5) / b - .5) * h)
                out[3].append(w * h / (a * b) * (nl if p["tht"] else 1.0))
    return out
