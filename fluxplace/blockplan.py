"""Block-first global placement: where every module should stand BEFORE anything has to be legal.

The floorplan's search only accepts legal moves. On a board that is half full a legal move is nearly always a small one, so the
order the constructive pass happened to choose stays. Here modules may overlap while they sort themselves out:

  relocate   one module at a time is taken out and put at the best of ALL positions and turns on a grid: weighted wire length (+ net
             budgets) + overlap with the others x a price that rises every sweep + the pull of its functional block + crossings for the
             best few candidates. Scoring a whole grid at once is array work, so one relocation costs about as much as one random move.
  lanes      courtyards are inflated by an equal margin so the parts fill at most LANE_FILL of the free area: the space that is left
             over becomes lanes between parts instead of one empty corner.

`targets(P)` returns the poses; floorplan2.construct seats the modules there, largest first, at the nearest legal pose. Used when
`[placement] use_blocks` is on. Deterministic for a seed. No board knowledge: blocks come from blocks.py.
"""
import math
import random

import numpy as np

from . import geom as GM
from . import modules as MD

CELL = 0.5                  # mm, occupancy grid
STEP = 1.0                  # mm, candidate grid
SWEEPS = 18
LANE_FILL = 0.80            # share of the free area parts + lanes may take
LANE_MAX = 0.4              # mm, per side of a courtyard
PRICE = (0.15, 30.0)        # cost per mm2 of overlap, first and last sweep
ESCAPE = 0.1                # how much of a full overlap it counts to stand in a fine-pitch part's escape room
WALL = 40.0                 # cost per mm2 over a fixed part, a keep-out or the outline
TIERS = (0.3, 0.55, 0.75, 0.9, 1.0)     # share of the movable area seated after each re-plan
TOP = 10                    # candidates whose crossings are counted
THETA = (0, 90, 180, 270)


class _Grid:
    """occupied area per cell and side, with summed-area lookups."""

    def __init__(self, P):
        x0, y0, x1, y1 = P.B["bbox"]
        self.x0, self.y0 = x0 - 12.0, y0 - 12.0
        self.nx, self.ny = int((x1 - x0 + 24.0) / CELL) + 1, int((y1 - y0 + 24.0) / CELL) + 1
        self.soft = {s: np.zeros((self.ny, self.nx)) for s in "FB"}
        self.wall = {}
        for s in "FB":                                      # outline and keep-outs: the plan's own raster, coarsened
            w = np.ones((self.ny, self.nx))
            cx = self.x0 + (np.arange(self.nx) + 0.5) * CELL
            cy = self.y0 + (np.arange(self.ny) + 0.5) * CELL
            i = ((cx - P.r0[0]) / P.RES).astype(int)
            j = ((cy - P.r0[1]) / P.RES).astype(int)
            oki, okj = (i >= 0) & (i < P.nx), (j >= 0) & (j < P.ny)
            w[np.ix_(okj, oki)] = P.base[s][np.ix_(j[okj], i[oki])]
            self.wall[s] = w

    def add(self, arr, r, v):
        """area-exact: cells on the rim count by the share covered."""
        fx0, fx1 = (r[0] - self.x0) / CELL, (r[2] - self.x0) / CELL
        fy0, fy1 = (r[1] - self.y0) / CELL, (r[3] - self.y0) / CELL
        i0, i1 = max(0, int(fx0)), min(self.nx, int(math.ceil(fx1)))
        j0, j1 = max(0, int(fy0)), min(self.ny, int(math.ceil(fy1)))
        if i1 <= i0 or j1 <= j0:
            return
        ix, jy = np.arange(i0, i1), np.arange(j0, j1)
        cx = np.minimum(ix + 1, fx1) - np.maximum(ix, fx0)
        cy = np.minimum(jy + 1, fy1) - np.maximum(jy, fy0)
        arr[j0:j1, i0:i1] += v * cy[:, None] * cx[None, :]

    @staticmethod
    def integral(arr):
        out = np.zeros((arr.shape[0] + 1, arr.shape[1] + 1))
        out[1:, 1:] = arr.cumsum(0).cumsum(1)
        return out

    def area(self, I, xs, ys, r):
        """mm2 of what I holds under rect r moved to every (x, y) of xs x ys, as rows of y."""
        i0 = np.clip(np.rint((xs + (r[0] - self.x0)) / CELL).astype(int), 0, self.nx)
        i1 = np.clip(np.rint((xs + (r[2] - self.x0)) / CELL).astype(int), 0, self.nx)
        j0 = np.clip(np.rint((ys + (r[1] - self.y0)) / CELL).astype(int), 0, self.ny)
        j1 = np.clip(np.rint((ys + (r[3] - self.y0)) / CELL).astype(int), 0, self.ny)
        d = I[j1] - I[j0]
        return (d[:, i1] - d[:, i0]) * (CELL * CELL)


def _rects(P, i, th):
    """[(rect relative to the anchor, sides, weight)] of module i turned by th: courtyards and the fan-out copper it claims."""
    parts, out = P.B["parts"], []
    for r, (x, y, a) in MD.pose(P.mods[i], 0.0, 0.0, th).items():
        court = GM.moved(parts[r], x, y, a)[1]
        out.append((tuple(court[:4]), "FB" if parts[r]["tht"] else parts[r]["side"][0], 1.0))
    return out


def _escape(P, i, th):
    """[(box, side, weight)]: the room module i's fan-out copper and breakout lanes take, one box per side. The seating refuses other modules'
    pads there, so the plan keeps it free from the start."""
    out = []
    for s in "FB":
        b = [r for r, sd in list(P.claims_rel.get(i, ())) + list(P.bo_rel.get(i, ())) if s in sd]
        if b:
            x0, y0, x1, y1 = min(r[0] for r in b), min(r[1] for r in b), max(r[2] for r in b), max(r[3] for r in b)
            (ax, ay), (bx, by) = GM.rot(x0, y0, th), GM.rot(x1, y1, th)
            out.append(((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)), s, ESCAPE))
    return out


def lane(rects, free):
    """the margin per courtyard side that makes sum((w + 2g)(h + 2g)) reach LANE_FILL of the free area, 0..LANE_MAX."""
    a = sum((r[2] - r[0]) * (r[3] - r[1]) for r in rects)
    p = sum((r[2] - r[0]) + (r[3] - r[1]) for r in rects)
    n, room = len(rects), LANE_FILL * free - a
    if not n or room <= 0:
        return 0.0
    g = (-2 * p + math.sqrt(4 * p * p + 16 * n * room)) / (8 * n)
    return max(0.0, min(LANE_MAX, g))


def _search(P, seed, lanes, hold=()):
    """(movable modules, areas, relocate): the shared relocation step. `lanes`: courtyards inflated to leave routing room."""
    rng = random.Random(seed)
    still = np.array(P.fixed, bool)                          # `hold`: modules already seated count as fixed
    still[list(hold)] = True
    mov = [i for i in range(P.n) if not still[i]]
    G = _Grid(P)
    R = {i: {th: _rects(P, i, th) for th in ((int(P.T[i]),) if still[i] else THETA)} for i in range(P.n)}
    hard = {s: G.wall[s].copy() for s in "FB"}
    for i in range(P.n):
        if still[i]:
            for r, sides, _w in R[i][int(P.T[i])]:
                for s in sides:
                    G.add(hard[s], (r[0] + P.X[i], r[1] + P.Y[i], r[2] + P.X[i], r[3] + P.Y[i]), 1.0)
    margin = {}
    for s in "FB":
        margin[s] = lane([r for i in mov for r, sd, _w in R[i][0] if s in sd], float((hard[s] < 0.5).sum()) * CELL * CELL) if lanes else 0.0
    for i in mov:
        for th in THETA:
            R[i][th] = [((r[0] - m, r[1] - m, r[2] + m, r[3] + m), sd, w) for r, sd, w in R[i][th] for m in (min(margin[s] for s in sd),)]
    for i in range(P.n):                                    # escape room is claimed as it is, without a lane margin
        if still[i]:
            for r, s, w in _escape(P, i, int(P.T[i])):
                G.add(G.soft[s], (r[0] + P.X[i], r[1] + P.Y[i], r[2] + P.X[i], r[3] + P.Y[i]), w)
        else:
            for th in THETA:
                R[i][th] = R[i][th] + _escape(P, i, th)
    IW = {s: G.integral(np.minimum(hard[s], 1.0)) for s in "FB"}

    def put(i, v):
        for r, sides, w in R[i][int(P.T[i])]:
            for s in sides:
                G.add(G.soft[s], (r[0] + P.X[i], r[1] + P.Y[i], r[2] + P.X[i], r[3] + P.Y[i]), v * w)

    for i in mov:
        put(i, 1.0)
    nets_of = {i: sorted(set(P.pn[np.where(P.pm == i)[0]])) for i in mov}
    pins = {(i, ni): np.where((P.pn == ni) & (P.pm == i))[0] for i in mov for ni in nets_of[i]}
    others = {(i, ni): np.where((P.pn == ni) & (P.pm != i))[0] for i in mov for ni in nets_of[i]}
    mates = {i: idx[idx != i] for idx in P.blk.values() for i in idx}
    area = {i: sum((r[2] - r[0]) * (r[3] - r[1]) for r, _s, w in R[i][0] if w == 1.0) for i in mov}
    x0, y0, x1, y1 = P.B["bbox"]
    XS, YS = np.arange(x0 + 0.5, x1, STEP), np.arange(y0 + 0.5, y1, STEP)

    def relocate(i, price, noise, w_cross, legal=False):
        put(i, -1.0)
        IS = {s: price * G.integral(G.soft[s]) + WALL * IW[s] for s in {s for _r, sd, _w in R[i][0] for s in sd}}
        boxes = []
        for ni in nets_of[i]:
            k = others[i, ni]
            if len(k):
                ox, oy = P.world(P.pm[k], P.px[k], P.py[k])
                boxes.append((ni, ox.min(), ox.max(), oy.min(), oy.max()))
        jx, jy = rng.uniform(-0.5, 0.5) * STEP, rng.uniform(-0.5, 0.5) * STEP
        xs, ys = XS + jx, YS + jy
        hx, hy = P.X[i:i + 1].copy(), P.Y[i:i + 1].copy()                     # the pose it holds is always a candidate
        xs1, ys1 = np.append(xs, hx), np.append(ys, hy)
        gx, gy = np.append(np.tile(xs, len(ys)), hx), np.append(np.repeat(ys, len(xs)), hy)
        cand = []
        for th in THETA:
            c, s_ = math.cos(math.radians(th)), math.sin(math.radians(th))
            cost = np.zeros(len(gx))
            for r, sides, w in R[i][th]:
                for s in sides:
                    a = G.area(IS[s], xs1, ys1, r)
                    cost[:-1] += w * a[:-1, :-1].ravel()
                    cost[-1] += w * a[-1, -1]
            for ni, bx0, bx1, by0, by1 in boxes:
                k = pins[i, ni]
                rx, ry = P.px[k] * c + P.py[k] * s_, -P.px[k] * s_ + P.py[k] * c
                hp = (np.maximum(bx1, gx + rx.max()) - np.minimum(bx0, gx + rx.min())
                      + np.maximum(by1, gy + ry.max()) - np.minimum(by0, gy + ry.min()))
                cost += P.net_w[ni] * (hp + 4.0 * np.maximum(0.0, hp - P.net_budget[ni]))
            m = mates.get(i)
            if m is not None and len(m):                    # the block: towards its middle, by area, not only inside its box
                w = np.sqrt([area.get(j, 25.0) for j in m])
                cost += P.blk_w * 2.0 * np.hypot(gx - (w * P.X[m]).sum() / w.sum(), gy - (w * P.Y[m]).sum() / w.sum())
            for k in np.argpartition(cost, min(TOP, len(cost) - 1))[:TOP]:
                cand.append((float(cost[k]), th, float(gx[k]), float(gy[k])))
        cand.sort()
        was = (P.X[i], P.Y[i], int(P.T[i]))
        scored = []
        for c, th, X, Y in cand[:TOP if not legal and not P.intent.items else 3 * TOP]:
            P.X[i], P.Y[i], P.T[i] = X, Y, th
            scored.append((c + (w_cross * P.crossings(nets_of[i]) + P.pair_cost(nets_of[i]) if w_cross else 0.0)
                           + (P.intent.penalty() if P.intent.items else 0.0) + noise * rng.random(), X, Y, th))
        P.X[i], P.Y[i], P.T[i] = was
        if legal:                                           # the board model moves too: the best pose that is legal and better by the plan's own cost
            c0 = P.total(P.cost_parts())
            for _v, X, Y, th in sorted(scored):
                if (X, Y, th) == was:
                    continue
                P.X[i], P.Y[i], P.T[i] = X, Y, th
                if P.total(P.cost_parts()) < c0 - 1e-6 and P.try_pose(i, X, Y, th)[0]:
                    break
                P.X[i], P.Y[i], P.T[i] = was
        else:
            P.X[i], P.Y[i], P.T[i] = min(scored)[1:]
        put(i, 1.0)
        return (P.X[i], P.Y[i], int(P.T[i])) != was

    return rng, mov, area, margin, G, relocate


def tiers(P):
    """the movable modules, largest first, cut where the running area passes TIERS of the total: each tier is seated before the next is planned."""
    order = sorted((i for i in range(P.n) if not P.fixed[i]), key=lambda i: (-P.mods[i]["area"], P.mods[i]["name"]))
    tot, run, out = sum(P.mods[i]["area"] for i in order) or 1.0, 0.0, [[] for _ in TIERS]
    for i in order:
        k = next((n for n, f in enumerate(TIERS) if run < f * tot - 1e-9), len(TIERS) - 1)
        out[k].append(i)
        run += P.mods[i]["area"]
    return [q for q in out if q]


def targets(P, seed=1, sweeps=None, log=print, hold=(), start=0.0):
    """-> (X, Y, T): the pose every module should take. P is not changed. `hold`: modules that stay where they are; `start`: how far
    along the price schedule to begin (a re-plan of what is left keeps most of the order the first plan found)."""
    keep = (P.X.copy(), P.Y.copy(), P.T.copy())
    sweeps = sweeps or SWEEPS
    rng, mov, area, margin, G, relocate = _search(P, seed, True, hold)
    for sweep in range(sweeps):
        f = start + (1.0 - start) * sweep / max(1, sweeps - 1)
        price = PRICE[0] * (PRICE[1] / PRICE[0]) ** f
        order = sorted(mov, key=lambda i: -area[i]) if sweep % 2 == 0 else rng.sample(mov, len(mov))
        for i in order:
            relocate(i, price, 20.0 * (1 - f) ** 2, 4.0 if sweep >= 3 or start else 0.0)
    over = sum(float(np.maximum(0.0, G.soft[s] - 1.0).sum()) * CELL * CELL for s in "FB")
    c = P.cost_parts()
    log(f"  block-first: {len(mov)} modules, {len(P.blk)} blocks, lanes F {margin['F']:.2f} B {margin['B']:.2f} mm; "
        f"crossings {c['cross']}, wl {c['wl']:.0f}, block spread {c['block']:.0f}, overlap left {over:.0f} mm2")
    out = (P.X.copy(), P.Y.copy(), P.T.copy())
    P.X[:], P.Y[:], P.T[:] = keep
    return out


def polish(P, seed=1, passes=10, log=print):
    """the same relocation on a LEGAL placement: a module jumps to the best legal pose anywhere on the board when the plan's cost drops."""
    skip = set(P.parked) | {i for i in range(P.n) if P.unplaced(i)}
    _rng, mov, area, _m, _G, relocate = _search(P, seed, False)
    n = []
    for _ in range(passes):
        n.append(sum(relocate(i, WALL, 0.0, 4.0, legal=True) for i in sorted(mov, key=lambda i: -area[i]) if i not in skip))
        if n[-1] <= len(mov) // 50:
            break
    c = P.cost_parts()
    log(f"  block-first: legal polish moved {n}; crossings {c['cross']}, wl {c['wl']:.0f}, block spread {c['block']:.0f}")


REFINE = 2                  # take-out-and-seat-again rounds per movable module
GROUP = (2, 10)             # modules taken out together
NOSEAT = 5000.0             # cost of a module without a legal pose (plan cost units): seating one beats any wire it costs


def refine(P, seat, seed=1, rounds=None, log=print):
    """ruin and recreate on a LEGAL placement: a module, the modules round it and the modules round the place its nets pull it to are taken
    out together, planned again with overlaps allowed and seated; kept when the plan's cost drops. One part at a time cannot swap two
    blocks, this can. `seat(order, aim, seated)` is floorplan2's seating pass. Rounds, not seconds: the same result on every machine."""
    rng = random.Random(seed * 7919)
    mov = [i for i in range(P.n) if not P.fixed[i] and i not in P.parked]
    rounds = REFINE * len(mov) if rounds is None else rounds
    if len(mov) < GROUP[0] + 2:
        return 0
    nets_of = {i: np.unique(P.pn[P.pm == i]) for i in mov}
    homeless = lambda: [j for j in mov if P.unplaced(j)]
    total = lambda: P.total(P.cost_parts()) + NOSEAT * len(homeless())
    cost, kept = total(), 0
    first = cost
    for k in range(rounds):
        wx, wy = P.world(P.pm, P.px, P.py)
        hp = (np.maximum.reduceat(wx, P.starts) - np.minimum.reduceat(wx, P.starts)
              + np.maximum.reduceat(wy, P.starts) - np.minimum.reduceat(wy, P.starts))
        load = P.net_w * (hp + 4.0 * np.maximum(0.0, hp - P.net_budget))
        i = rng.choice(homeless() or rng.choices(mov, [float(load[nets_of[j]].sum()) + 1.0 for j in mov]))      # no seat first, then long and costly nets
        on = np.isin(P.pn, nets_of[i]) & (P.pm != i)
        spot = (float(np.median(wx[on])), float(np.median(wy[on]))) if on.any() else (float(P.X[i]), float(P.Y[i]))
        n = rng.randint(*GROUP)
        near = lambda x, y: sorted((j for j in mov if j != i), key=lambda j: (math.hypot(P.X[j] - x, P.Y[j] - y), j))
        out = [i] + near(float(P.X[i]), float(P.Y[i]))[:n // 2]
        out += [j for j in near(*spot) if j not in out][:n - len(out) + 1]
        was = {j: (float(P.X[j]), float(P.Y[j]), int(P.T[j]), P.unplaced(j)) for j in out}
        rest = {j for j in range(P.n) if j not in was and not P.unplaced(j)}
        for j in out:
            P.unplace(j)
        aim = targets(P, seed=rng.randrange(10 ** 6), sweeps=6, log=lambda t: None, hold=rest, start=0.4)
        for j in out:
            P.X[j], P.Y[j], P.T[j] = aim[0][j], aim[1][j], aim[2][j]
        bad = seat(sorted(out, key=lambda j: (-P.mods[j]["area"], P.mods[j]["name"])), aim, rest)
        if len(bad) <= sum(q[3] for q in was.values()):
            _r, _m, _a, _g, _G, jump = _search(P, rng.randrange(10 ** 6), False, set(range(P.n)) - set(out))      # the seats first come, first served: let the group settle
            for _ in range(2):
                if not any([jump(j, WALL, 0.0, 4.0, legal=True) for j in out if j not in bad]):
                    break
        new = total()
        if len(bad) <= sum(q[3] for q in was.values()) and new < cost - 1e-6:
            cost, kept = new, kept + 1
            continue
        for j in out:
            P.unplace(j)
        for j, q in was.items():
            P.X[j], P.Y[j], P.T[j] = q[:3]
            if not q[3]:
                P.apply(j, *q[:3])
    c = P.cost_parts()
    log(f"  block-first: refine kept {kept} of {rounds} rounds, cost {first:.0f} -> {cost:.0f}; crossings {c['cross']}, wl {c['wl']:.0f}, block spread {c['block']:.0f}")
    return kept


ALIGN_MM = 1.5              # how far a part may slide to stand in line with a neighbour of its block
ALIGN_COST = 1.5            # what that may cost (plan cost units, about mm of wire)
ALIGN_REACH = 8.0           # neighbours considered


def tidy(P, passes=3, log=print):
    """rows and columns: a one-part module slides (and turns to the neighbour's direction) onto the centre line of the nearest parts of its
    block on the same side, when that is legal and nearly free. Trace lanes between parts come out straight. -> parts moved"""
    skip = set(P.parked) | {i for i in range(P.n) if P.unplaced(i)}
    parts = P.B["parts"]
    block = {i: k for k, idx in P.blk.items() for i in idx}

    def centre(i):
        c = parts[P.mods[i]["anchor"]]["court"]
        return (c[0] + c[2]) / 2, (c[1] + c[3]) / 2, c[2] - c[0] >= c[3] - c[1]

    def one(i):
        return len(P.mods[i]["members"]) == 1 and i not in skip
    n = 0
    for _ in range(passes):
        moved = 0
        for i in sorted(block):
            if P.fixed[i] or not one(i):
                continue
            x, y, flat = centre(i)
            side = parts[P.mods[i]["anchor"]]["side"]
            near = sorted((math.hypot(q[0] - x, q[1] - y), j, q) for j in P.blk[block[i]] if j != i and j not in skip
                          and parts[P.mods[j]["anchor"]]["side"] == side for q in (centre(j),))
            near = [q for q in near if q[0] <= ALIGN_REACH][:4]
            if not near or any(abs(q[0] - x) < 0.01 or abs(q[1] - y) < 0.01 for _d, _j, q in near):
                continue                                    # already in line with one of them
            c0, was = P.total(P.cost_parts()), (P.X[i], P.Y[i], int(P.T[i]))
            cand = []
            for _d, _j, (qx, qy, qflat) in near:
                for dx, dy in ((qx - x, 0.0), (0.0, qy - y)):
                    if abs(dx) + abs(dy) <= ALIGN_MM:
                        for turn in ((0,) if qflat == flat else (0, 90, 270)):
                            th = (was[2] + turn) % 360
                            # the centre of a part is not its origin: turn about the centre
                            ox, oy = x - was[0], y - was[1]
                            rx, ry = GM.rot(ox, oy, turn)
                            X, Y = x + dx - rx, y + dy - ry
                            P.X[i], P.Y[i], P.T[i] = X, Y, th
                            cand.append((P.total(P.cost_parts()) + abs(dx) + abs(dy) + (1.0 if turn == 0 and qflat != flat else 0.0), X, Y, th))
            P.X[i], P.Y[i], P.T[i] = was
            for c, X, Y, th in sorted(cand):
                if c > c0 + ALIGN_COST + ALIGN_MM:
                    break
                if P.try_pose(i, X, Y, th)[0]:
                    P.X[i], P.Y[i], P.T[i] = X, Y, th
                    moved += 1
                    break
        n += moved
        if not moved:
            break
    c = P.cost_parts()
    log(f"  block-first: {n} part(s) slid into line with their block; crossings {c['cross']}, wl {c['wl']:.0f}")
    return n
