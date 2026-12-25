"""A pocket full of small parts with hard limits: the exact joint packing, and one large neighbour moved a little when none exists.

One support part has no legal seat because other small parts with limits of their own fill the pocket at that chip corner. Moving one part
at a time never solves it. `solve` takes the whole group out, lists every legal seat of each part (GRID_MM, four angles, the sides the board
allows) and searches the seats of all of them together: the part with the fewest seats left first, every pair checked. The search is
complete, so "no packing exists on this grid" is a proof for this group; a search cut by its time or step limit says that instead.
Then ONE large movable part beside the pocket is moved by STEPS_MM along x or y, smallest step first, and the search is repeated.
No limit is relaxed, a held part never moves, and nothing is random: without a time stop the same board gives the same result.
The caller (`placegaps`, rung `pocket-pack`) judges the result like every other candidate.
"""
import copy
import math
import re
import time

import numpy as np

from . import clusters as CL
from . import geom as GM
from . import intent as IT
from . import legality as LGL
from . import netclass as NC

GRID_MM = 0.25
STEPS_MM = (0.5, 1.0, 1.5, 2.0)      # how far the large neighbour may move
MAX_PADS = 4                         # a small part
GROUPS = (4, 7, 11)                  # parts searched together, nearest the pin first: few parts are disturbed when few are enough; the others stay
MAX_SEATS = 32000                    # seats of the whole group; more are thinned out, and then nothing is proven
CHUNK = 1000000                      # seat pairs compared at once (memory)
MAX_NODES = 200000                   # steps of one search
TIME_S = 90.0                        # one pocket, shifts included
LARGE_X = 4.0                        # a large neighbour has at least this many times the courtyard area of the part without a seat
MAX_LARGE = 4                        # large neighbours tried
EPS = 1e-6
_HELD = re.compile(r"^(J|P|CN|X|SW|BT|MH|MK|FID|TP|H)\d")      # connectors and hardware stay

_POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


class Stop(Exception):
    """The search was cut; args[0] says by what."""


# ---------------------------------------------------------------- the limits of a part
def _size(court):
    return math.hypot(court[2] - court[0], court[3] - court[1])


def _pairs(B, a, b, nets):
    """Pad index pairs the distance of an [[intent.near]] item between `a` and `b` is measured on (the rule of intent.link)."""
    pa, pb = B["parts"][a]["pads"], B["parts"][b]["pads"]
    shared = IT.common_nets(pa, pb, nets)
    return [(i, j) for i, p in enumerate(pa) for j, q in enumerate(pb) if not p.get("np") and not q.get("np")
            and (not shared or (p["net"] == q["net"] and p["net"] in shared))]


class Limits:
    """Every hard distance on the board, by part: `pins[ref]` = [(support, ic)], `near[ref]` = [(other, max mm)], `away[(a, b)]` = mm."""

    def __init__(self, B, cons, clusters):
        self.B, it = B, IT.items(B, cons)
        self.nets = IT._signal_nets(B)
        hard = [n for n in it["near"] if n["hard"]]
        placed = IT.near_refs({"near": hard})
        self.pins, self.near, self.away = {}, {}, {}
        for c in clusters or []:
            for s in c["supports"]:
                graded = s["sure"] or s["how"] == "spread"
                if s["ref"] not in placed and s["ref"] not in it["support"]["waive"] and (graded or s["dist"] <= s["limit"] + EPS):
                    self.pins.setdefault(s["ref"], []).append((s, c["ic"]))
        self.still = {r for n in hard for r in n.get("chain") or ()}                     # a chain is one sum over several parts: it stands
        self.still |= {r for e in it["edge"] for r in e["refs"]} | {c["ref"] for c in it["connectors"]}
        self.still |= {r for g in it["group"] for r in g["refs"]} | {g["under"] for g in it["region"] if g["under"]}
        self.still |= set(((cons or {}).get("lock") or {}).get("at", {}))
        for n in hard:
            for r in n.get("refs") or ():
                if r != n["to"]:
                    self.near.setdefault(r, []).append((n["to"], n["max"]))
                    self.near.setdefault(n["to"], []).append((r, n["max"]))
        for a in it["away"]:
            for x in a["a"] if a["hard"] else ():
                for y in a["b"]:
                    if x != y:
                        k = frozenset((x, y))
                        self.away[k] = max(a["min"], self.away.get(k, 0.0))
        self._halo = {}

    def halo(self, ic):
        if ic not in self._halo:
            self._halo[ic] = CL.HALO_MM if CL._pitch(self.B["parts"][ic]) <= 0.5 else 0.0
        return self._halo[ic]

    def pin(self, s, ic):
        return next(q for q in self.B["parts"][ic]["pads"] if str(q["num"]) == str(s["pad"]))

    def limited(self, ref):
        return ref in self.pins or ref in self.near

    def others(self, ref):
        """The other part of each limit `slack(ref)` lists."""
        return [ic for _s, ic in self.pins.get(ref, ())] + [o for o, _m in self.near.get(ref, ())] + \
               [r for r, ss in sorted(self.pins.items()) for _s, ic in ss if ic == ref]

    def slack(self, ref):
        """[mm beyond the limit] of every limit of `ref` as it stands (<= 0: kept), its own supports' included when it is a chip."""
        P, out = self.B["parts"], []
        for s, ic in self.pins.get(ref, ()):
            sp = next(q for q in P[ref]["pads"] if q["num"] == s["via"])
            out.append(CL.support_dist(s, sp, self.pin(s, ic), self.halo(ic)) - s["limit"])
        for o, mx in self.near.get(ref, ()):
            out.append(IT.link(self.B, ref, o, self.nets)[0] - mx)
        for r, ss in sorted(self.pins.items()):
            for s, ic in ss:
                if ic == ref:
                    sp = next(q for q in P[r]["pads"] if q["num"] == s["via"])
                    out.append(CL.support_dist(s, sp, self.pin(s, ic), self.halo(ic)) - s["limit"])
        return out

    def targets(self, ref, group):
        """[(kind, own pad index, point, half extents of the pin, limit, octilinear)] towards parts outside `group`, one list per limit."""
        P, out = self.B["parts"], []
        for s, ic in self.pins.get(ref, ()):
            i = next(k for k, q in enumerate(P[ref]["pads"]) if q["num"] == s["via"])
            p = self.pin(s, ic)
            out.append([(i, p["x"], p["y"], p["ex"], p["ey"], s["limit"] + (0.0 if s.get("edge") else self.halo(ic)), bool(s.get("edge")))])
        for o, mx in self.near.get(ref, ()):
            if o not in group:
                q = P[o]["pads"]
                out.append([(i, q[j]["x"], q[j]["y"], 0.0, 0.0, mx, False) for i, j in _pairs(self.B, ref, o, self.nets)])
        return [t for t in out if t]


# ---------------------------------------------------------------- the legal seats of each part
class Field:
    """The board without the group (and without the part `lifted`): which seats are legal for a part of the group."""

    def __init__(self, B, cons, group, flips, lifted=None, tick=lambda: None):
        self.B, self.cons = copy.deepcopy(B), cons
        self.out = set(group) | ({lifted} if lifted else set())
        self.L = LGL.Legal(self.B, cons, fixed=set(B["parts"]) - self.out)
        self.form = {}
        for r in group:
            p = self.B["parts"][r]
            self.form[r] = {p["side"]: p}
            if r in flips:
                q = copy.deepcopy(p)
                GM.flip(q)
                self.form[r][q["side"]] = q
        for r in sorted(self.out):
            self.L.lift(r)
        self.known, self.tick = {}, tick

    def shift(self, ref, x, y):
        """Stand the part `ref` (not lifted) at (x, y): the zones that follow it are built again."""
        GM.place(self.B["parts"][ref], x, y, self.B["parts"][ref]["angle"])
        self.L.refresh(ref)
        self.L.M.intent = IT.Zones(self.B, self.cons, held=self.L.M.fixed)

    def use(self, ref, side):
        self.B["parts"][ref] = self.form[ref][side]
        self.L.M.intent._for.pop(ref, None)
        return self.form[ref][side]

    def free(self, ref, side, ang, xy, court):
        """Mask of the seats `xy` (n, 2) of `ref` that add no legality issue; `court` = its courtyard about the origin."""
        part = self.use(ref, side)
        ok = np.ones(len(xy), dtype=bool)
        if not len(xy):
            return ok
        lo, hi = xy.min(0), xy.max(0)
        box = (lo[0] + court[0], lo[1] + court[1], hi[0] + court[2], hi[1] + court[3])
        mine = self.L.M.sides(ref)
        for o in self.L.hash.hits(box, "x", 0.0, ignore=(ref,)):            # the plain overlaps at once, the rest seat by seat
            if (mine & self.L.M.sides(o)) and frozenset((ref, o)) not in self.L.allow:
                c = self.B["parts"][o]["court"]
                ok &= ~((xy[:, 0] + court[0] < c[2] - 0.001) & (c[0] < xy[:, 0] + court[2] - 0.001)
                        & (xy[:, 1] + court[1] < c[3] - 0.001) & (c[1] < xy[:, 1] + court[3] - 0.001))
        for k in np.flatnonzero(ok):
            key = (ref, side, ang, round(float(xy[k, 0]), 4), round(float(xy[k, 1]), 4))
            if key not in self.known:
                self.tick()
                pads, crt = GM.moved(part, float(xy[k, 0]), float(xy[k, 1]), ang)
                self.known[key] = not self.L.part_issues(ref, crt, pads)
            ok[k] = self.known[key]
        return ok


def _angles(part):
    a = part["angle"] % 90.0
    return [a + 90.0 * k for k in range(4)]


def _kept(xy, pads, lim):
    """Mask: at least one of the pad pairs of one limit is within it."""
    ok = np.zeros(len(xy), dtype=bool)
    for i, px, py, ex, ey, mx, octi in lim:
        q = pads[i]
        dx, dy = np.abs(xy[:, 0] + q["x"] - px), np.abs(xy[:, 1] + q["y"] - py)
        if octi:
            dx, dy = np.maximum(0.0, dx - q["ex"] - ex), np.maximum(0.0, dy - q["ey"] - ey)
            d = np.maximum(dx, dy) + (math.sqrt(2.0) - 1.0) * np.minimum(dx, dy)
        else:
            d = np.hypot(dx, dy)
        ok |= d <= mx + EPS
    return ok


def _dist(xy, pads, lim):
    """Share of the limit used, the nearest pad pair of it."""
    best = np.full(len(xy), np.inf)
    for i, px, py, _ex, _ey, mx, _o in lim:
        best = np.minimum(best, np.hypot(xy[:, 0] + pads[i]["x"] - px, xy[:, 1] + pads[i]["y"] - py) / max(mx, 0.1))
    return best


class Seats:
    """The seats of one part: per seat x, y, angle, side, courtyard, pad rectangles and cost; `runs` = [(side, seats, pads, angle, courtyard)],
    the seats of one side and angle, pads and courtyard about the origin."""

    def __init__(self, ref, blocks):
        self.ref = ref
        self.pose = [(float(x), float(y), a, s) for s, a, xy, _c, _p, _w, _o in blocks for x, y in xy]
        self.runs = [(s, len(xy), p, a, o) for s, a, xy, _c, p, _w, o in blocks]
        cat = lambda k, shape: np.concatenate([b[k] for b in blocks]) if blocks else np.zeros(shape)
        self.xy, self.court, self.cost = cat(2, (0, 2)), cat(3, (0, 4)), cat(5, (0,))
        self.pads = np.concatenate([np.stack([np.stack([b[2][:, 0] + q["x"] - q["ex"], b[2][:, 1] + q["y"] - q["ey"], b[2][:, 0] + q["x"] + q["ex"],
                                                        b[2][:, 1] + q["y"] + q["ey"]], 1) for q in b[4]], 1) for b in blocks]) if blocks else np.zeros((0, 1, 4))

    def __len__(self):
        return len(self.pose)

    def cut(self, keep):
        """Only the seats `keep` (sorted indices), as a new object."""
        new, out, at = copy.copy(self), [], 0
        for run in self.runs:
            out.append((run[0], int(((keep >= at) & (keep < at + run[1])).sum())) + run[2:])
            at += run[1]
        new.pose, new.runs = [self.pose[k] for k in keep], out
        new.xy, new.court, new.cost, new.pads = self.xy[keep], self.court[keep], self.cost[keep], self.pads[keep]
        return new

    def thin(self, n):
        return self.cut(np.sort(np.argsort(self.cost, kind="stable")[:n]))

    def beside(self, field, court, mm, lim):
        """Mask of the seats that stay legal in `field`, where the large part stands at `court`, and keep the limits `lim`."""
        ok, at = np.ones(len(self), dtype=bool), 0
        near = ((self.court[:, 0] < court[2] + mm) & (court[0] < self.court[:, 2] + mm) & (self.court[:, 1] < court[3] + mm) & (court[1] < self.court[:, 3] + mm))
        for side, n, pads, ang, own in self.runs:
            m, xy = ok[at:at + n], self.xy[at:at + n]
            for t in lim:
                m &= _kept(xy, pads, t)
            k = np.flatnonzero(m & near[at:at + n])
            m[k] = field.free(self.ref, side, ang, xy[k], own)
            at += n
        return ok


def seats_of(ref, field, lim, box, now):
    """Every seat of `ref` on the grid that keeps its limits towards the standing parts and is legal in `field`; `now` = (x, y, angle, side) of
    the part today. The cost of a seat: the share of its limits it uses, the way from `now`, a little for any move, more for the other side."""
    blocks = []
    for side in sorted(field.form[ref], reverse=True):                        # F.Cu first
        part = field.form[ref][side]
        for ang in _angles(part):
            pads, court = GM.moved(part, 0.0, 0.0, ang)
            x0, y0, x1, y1 = box
            for t in lim:                                                   # origins from which the own pad can reach the pin
                r = [(px - pads[i]["x"], py - pads[i]["y"], mx + ex + ey + pads[i]["ex"] + pads[i]["ey"]) for i, px, py, ex, ey, mx, _o in t]
                x0, y0 = max(x0, min(a - d for a, _b, d in r)), max(y0, min(b - d for _a, b, d in r))
                x1, y1 = min(x1, max(a + d for a, _b, d in r)), min(y1, max(b + d for _a, b, d in r))
            gx = np.arange(math.ceil(x0 / GRID_MM - EPS), math.floor(x1 / GRID_MM + EPS) + 1) * GRID_MM
            gy = np.arange(math.ceil(y0 / GRID_MM - EPS), math.floor(y1 / GRID_MM + EPS) + 1) * GRID_MM
            xy = np.stack(np.meshgrid(gx, gy, indexing="ij"), -1).reshape(-1, 2)
            if side == now[3] and abs((ang - now[2] + 180.0) % 360.0 - 180.0) < 1e-6:      # where it stands is a seat too, on the grid or not
                xy = np.concatenate([np.array([[now[0], now[1]]]), xy])
            for t in lim:
                xy = xy[_kept(xy, pads, t)]
            xy = xy[field.free(ref, side, ang, xy, court)]
            crt = np.stack([xy[:, 0] + court[0], xy[:, 1] + court[1], xy[:, 0] + court[2], xy[:, 1] + court[3]], 1)
            if not len(xy):
                continue
            cost = sum((_dist(xy, pads, t) for t in lim), np.zeros(len(xy)))
            way = np.hypot(xy[:, 0] - now[0], xy[:, 1] - now[1])
            stays = (way < 1e-6) & (side == now[3]) & (abs((ang - now[2] + 180.0) % 360.0 - 180.0) < 1e-6)
            blocks.append((side, ang, xy, crt, pads, cost + 0.05 * way + np.where(stays, 0.0, 0.5) + (0.5 if side != now[3] else 0.0), court))
    return Seats(ref, blocks)


# ---------------------------------------------------------------- the search
def _fits(B, a, b, lim, allow, clr):
    """Matrix: seat i of `a` and seat j of `b` can both be taken."""
    ok, clr2 = np.ones((len(a), len(b)), dtype=bool), max(0.0, clr - 1e-9) ** 2
    k = frozenset((a.ref, b.ref))
    gap = lambda A, C: (np.maximum(0.0, np.maximum(A[:, None, 0] - C[None, :, 2], C[None, :, 0] - A[:, None, 2])),
                        np.maximum(0.0, np.maximum(A[:, None, 1] - C[None, :, 3], C[None, :, 1] - A[:, None, 3])))
    ia = 0
    for sa, na, pa, *_ in a.runs:
        ib = 0
        for sb, nb, pb, *_ in b.runs:
            m = ok[ia:ia + na, ib:ib + nb]
            A, C = a.court[ia:ia + na], b.court[ib:ib + nb]
            if sa == sb and k not in allow:
                m &= ~((A[:, None, 0] < C[None, :, 2] - 0.001) & (C[None, :, 0] < A[:, None, 2] - 0.001)
                       & (A[:, None, 1] < C[None, :, 3] - 0.001) & (C[None, :, 1] < A[:, None, 3] - 0.001))
            for i, p in enumerate(pa):
                for j, q in enumerate(pb):
                    if not (p["net"] and p["net"] == q["net"]) and set(p["layers"]) & set(q["layers"]):
                        dx, dy = gap(a.pads[ia:ia + na, i], b.pads[ib:ib + nb, j])
                        m &= dx * dx + dy * dy >= clr2
            ib += nb
        ia += na
    if k in lim.away:
        dx, dy = gap(a.court, b.court)
        ok &= np.hypot(dx, dy) >= lim.away[k] - EPS
    for o, mx in lim.near.get(a.ref, ()):
        if o == b.ref:
            hit = np.zeros_like(ok)
            mid = lambda s, i: (s.pads[:, i, :2] + s.pads[:, i, 2:]) / 2.0
            for i, j in _pairs(B, a.ref, b.ref, lim.nets):
                u, v = mid(a, i), mid(b, j)
                hit |= np.hypot(u[:, None, 0] - v[None, :, 0], u[:, None, 1] - v[None, :, 1]) <= mx + EPS
            ok &= hit
    return ok


def table(B, seats, lim, allow, clr, tick=lambda: None):
    """(M, at): M[i][k] = the packed bits of every seat of every other part that goes with seat k of part i; at[j] = where part j starts in a row."""
    n, at = len(seats), [0]
    for s in seats:
        at.append(at[-1] + (len(s) + 7) // 8)
    M = [np.zeros((len(s), at[-1]), dtype=np.uint8) for s in seats]
    for i in range(n):
        for j in range(i + 1, n):
            rows = max(8, CHUNK // max(1, len(seats[j])) // 8 * 8)
            for lo in range(0, len(seats[i]), rows):                         # whole bytes of the other side's rows
                tick()
                m = _fits(B, seats[i].cut(np.arange(lo, min(lo + rows, len(seats[i])))), seats[j], lim, allow, clr)
                M[i][lo:lo + len(m), at[j]:at[j + 1]] = np.packbits(m, axis=1)
                M[j][:, at[i] + lo // 8:at[i] + lo // 8 + (len(m) + 7) // 8] = np.packbits(m.T, axis=1)
    return M, at


def search(seats, M, at, may=None, tick=lambda: None, max_nodes=MAX_NODES):
    """One seat for every part so that every pair fits: [index into each Seats], or None when there is none (complete). `may` = masks of the
    seats that can be used. Raises Stop when it is cut. Depth first, the part with the fewest seats left first; a seat that leaves the others
    no more than a failed one did is not tried."""
    n = len(seats)
    may = may or [np.ones(len(s), dtype=bool) for s in seats]
    if not all(m.any() for m in may):
        return None
    steps, dead = [0], set()

    def go(alive, todo):
        steps[0] += 1
        if steps[0] > max_nodes:
            raise Stop("steps")
        tick()
        key = (todo, alive.tobytes())
        if key in dead:
            return None
        left = [(int(_POP[alive[at[j]:at[j + 1]]].sum()), j) for j in todo]
        i = min(left)[1]
        idx = np.flatnonzero(np.unpackbits(alive[at[i]:at[i + 1]], count=len(seats[i])))
        rest = tuple(j for j in todo if j != i)
        if not rest:
            return {i: int(idx[np.argmin(seats[i].cost[idx])])} if len(idx) else None
        R = M[i][idx] & alive
        cnt = np.stack([_POP[R[:, at[j]:at[j + 1]]].sum(1, dtype=np.int64) for j in rest], 1)
        good = cnt.min(1) > 0
        idx, R, cnt = idx[good], R[good], cnt[good]
        order = np.lexsort((idx, seats[i].cost[idx], -np.log(cnt).sum(1).round(9))) if len(idx) else ()
        no = np.zeros(len(idx), dtype=bool)
        for k in order:
            if no[k]:
                continue
            got = go(R[k], rest)
            if got is not None:
                return {**got, i: int(idx[k])}
            no |= ~(R & ~R[k]).any(1)
        dead.add(key)
        return None

    full = np.concatenate([np.packbits(m) for m in may])
    got = go(full, tuple(range(n)))
    if got is None:
        return None
    for _ in range(4):                                                      # every part to its best seat that fits the others
        moved = False
        for i in range(n):
            row = full[at[i]:at[i + 1]].copy()
            for j in range(n):
                if j != i:
                    row &= M[j][got[j], at[i]:at[i + 1]]
            idx = np.flatnonzero(np.unpackbits(row, count=len(seats[i])))
            k = int(idx[np.argmin(seats[i].cost[idx])])
            if seats[i].cost[k] < seats[i].cost[got[i]] - 1e-9:
                got[i], moved = k, True
        if not moved:
            break
    return [got[i] for i in range(n)]


# ---------------------------------------------------------------- the pocket
def _middle(points):
    return (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))


def _small(p):
    return p["n_pads"] <= MAX_PADS and not p["tht"] and not p.get("locked") and not GM.holes_of(p) and p["pads"]


def pocket(B, lim, ref, movable):
    """(centre, box the courtyard of `ref` can stand in, group, large movable parts, large held parts, other parts in the box)."""
    P = B["parts"]
    pts = lim.targets(ref, {ref})
    reach = [(px, py, mx + ex + ey + _size(P[ref]["court"])) for t in pts for _i, px, py, ex, ey, mx, _o in t]
    mid = _middle([(x, y) for x, y, _m in reach])
    box = (min(x - m for x, _y, m in reach), min(y - m for _x, y, m in reach), max(x + m for x, _y, m in reach), max(y + m for _x, y, m in reach))
    at = lambda r: GM.rect_gap(P[r]["court"], (mid[0], mid[1], mid[0], mid[1]))
    owners = {ic for ss in lim.pins.values() for _s, ic in ss}
    area = lambda r: (P[r]["court"][2] - P[r]["court"][0]) * (P[r]["court"][3] - P[r]["court"][1])
    group, large, held, others = [], [], [], []
    for r in sorted(P):
        if r == ref:
            continue
        inside = GM.overlap(P[r]["court"], box)
        big = area(r) >= LARGE_X * area(ref)
        may = r in movable and r not in lim.still and not P[r].get("locked")
        if may and not big and _small(P[r]) and lim.limited(r):
            to = [(px, py) for t in lim.targets(r, {r}) for _i, px, py, *_ in t]
            pin = min((math.hypot(x - mid[0], y - mid[1]) for x, y in to), default=1e9)
            if inside or any(box[0] <= x <= box[2] and box[1] <= y <= box[3] for x, y in to):
                group.append((min(at(r), pin), r))
                continue
        if inside and big and r not in owners and not _HELD.match(r) and not NC.is_ic(r, P[r]):
            (large if may else held).append((round(at(r), 6), r))
        elif inside and r not in owners:
            others.append(r)
    group = [ref] + [r for _d, r in sorted(group)][:GROUPS[-1] - 1]
    return mid, box, group, [r for _d, r in sorted(large)][:MAX_LARGE], [r for _d, r in sorted(held)], others


def _seats(B, lim, group, box, field, big=None):
    """([Seats of each part of `group`], nothing was thinned out). A limit towards `big` is taken wider by the largest step: `big` will move."""
    out, inside, wide = [], set(group), 2.0 ** 0.5 * STEPS_MM[-1]
    for r in group:
        p, t = B["parts"][r], lim.targets(r, inside)
        if big and any(o == big for o, _m in lim.near.get(r, ())):
            t = [[v[:5] + (v[5] + wide, v[6]) for v in x] for x in t]
        out.append(seats_of(r, field, t, box if not t else (-1e9, -1e9, 1e9, 1e9), (p["pos"][0], p["pos"][1], p["angle"], p["side"])))
    if sum(map(len, out)) <= MAX_SEATS:
        return out, True
    return [s.thin(MAX_SEATS // len(out)) for s in out], False


def solve(B, cons, clusters, ref, movable, back=None, accept=None, clock=time.monotonic, seconds=TIME_S, max_nodes=MAX_NODES):
    """Seat `ref` together with the small parts of its pocket.
    -> {"status": "fits" | "none" | "time" | "steps" | "thinned" | "refused", "moves": {ref: (x, y, angle)}, "flips": [refs whose side changes],
    "shifted": (large part, dx, dy) | None, "why": text, "group": [...], "tried": [...]}. `movable` = the parts that may move at all, `back(ref)`
    = the part may stand on the back, `accept(moves, flips)` -> a reason to refuse a packing, or None."""
    lim, P = Limits(B, cons, clusters), B["parts"]
    out = {"status": "none", "moves": {}, "flips": [], "shifted": None, "group": [ref], "tried": [], "why": ""}
    if not _small(P[ref]) or ref in lim.still or ref not in movable or not lim.targets(ref, {ref}):
        return dict(out, status="refused", why=f"{ref} is held, not a small surface-mount part, or has no limit of its own")
    until = clock() + seconds
    mid, box, group, large, held, others = pocket(B, lim, ref, set(movable))
    may_flip = {r for r in group if back is not None and back(r)}
    left, no, tried = [], [], []
    cut = {"time": f"stopped by time after {seconds:g} s", "steps": f"stopped by the limit of {max_nodes} steps in one search",
           "thinned": f"more than {MAX_SEATS} seats, so not every one was tried"}

    def tick():
        if clock() > until:
            raise Stop("time")

    def run(seats, tab, may=None):
        """[pose of each part] | None, and what cut the search ("" = complete)."""
        try:
            got = search(seats, *tab, may, tick, max_nodes)
        except Stop as e:
            if e.args[0] == "time":
                raise
            return None, e.args[0]
        return got and {s.ref: s.pose[k] for s, k in zip(seats, got)}, ""

    def done(moves, shift=None):
        mv = {r: v for r, v in moves.items() if v[3] != P[r]["side"] or math.hypot(v[0] - P[r]["pos"][0], v[1] - P[r]["pos"][1]) > 1e-4
              or abs((v[2] - P[r]["angle"] + 180.0) % 360.0 - 180.0) > 1e-6}
        flips = sorted(r for r, v in mv.items() if v[3] != P[r]["side"])
        mv = {r: (round(v[0], 4), round(v[1], 4), v[2] % 360.0) for r, v in mv.items()}
        if shift:
            mv[shift[0]] = (round(P[shift[0]]["pos"][0] + shift[1], 4), round(P[shift[0]]["pos"][1] + shift[2], 4), P[shift[0]]["angle"])
        why = accept(mv, flips) if accept else None
        if why:
            no.append(why)
            return None
        return dict(out, status="fits", moves=mv, flips=flips, shifted=shift, group=sorted(moves), tried=tried, why="")

    def stand():
        """The large neighbours as they stand: (result | None, "none" when the search of the whole group is complete, else what cut it)."""
        nonlocal group, left
        size, state = 0, "none"
        while size < len(group):
            size = min(len(group), next((n for n in GROUPS if n > size), len(group)))
            g = group[:size]
            while True:
                field = Field(B, cons, g, may_flip, tick=tick)
                seats, whole = _seats(B, lim, g, box, field)
                drop = [s.ref for s in seats if not len(s) and s.ref != ref]
                if not drop:
                    break
                g = [r for r in g if r not in drop]                         # no seat even alone: it stays where it is, for this size
                if size == len(group):                                      # with the whole group out: for good
                    left, group, size = left + drop, g, len(g)
            got, cut_by = run(seats, table(B, seats, lim, field.L.allow, field.L.pclr, tick))
            state = cut_by or ("none" if whole else "thinned")
            res = done(got) if got else None
            if res:
                return res, ""
        return None, state

    def shift():
        """No packing exists with the large neighbours as they stand: one of them moves, smallest step first."""
        state = "none"
        for size in sorted({min(len(group), n) for n in GROUPS}):
            g, ready, state = group[:size], {}, "none"
            for step in STEPS_MM:
                for big in large:
                    if big not in ready:                                    # the seats and pairs with it lifted hold for every step of it
                        f0, f1 = Field(B, cons, g, may_flip, lifted=big, tick=tick), Field(B, cons, g, may_flip, tick=tick)
                        if big not in tried:
                            tried.append(big)
                        seats, whole = _seats(B, lim, g, box, f0, big)
                        ready[big] = (f1, set(f1.L.part_issues(big)), seats, whole, table(B, seats, lim, f0.L.allow, f0.L.pclr, tick))
                    f1, was, seats, whole, tab = ready[big]
                    (bx, by), c = P[big]["pos"], P[big]["court"]
                    off = ((c[0] + c[2]) / 2.0 - mid[0], (c[1] + c[3]) / 2.0 - mid[1])
                    for ux, uy in sorted(((1, 0), (-1, 0), (0, 1), (0, -1)), key=lambda u: -(u[0] * off[0] + u[1] * off[1])):      # away from the pin first
                        tick()
                        f1.shift(big, bx + ux * step, by + uy * step)
                        if set(f1.L.part_issues(big)) - was:
                            continue
                        moved = copy.copy(lim)
                        moved.B = dict(B, parts=dict(P, **{big: f1.B["parts"][big]}))
                        if any(v > max(EPS, u) for r, u, v in zip(lim.others(big), lim.slack(big), moved.slack(big)) if r not in g) or _too_close(moved.B, lim, big, g):
                            continue
                        f1.known.clear()
                        mm = 1e9 if any(big in k for k in lim.away) else max(1.0, f1.L.hclr, f1.L.pclr)
                        may = [s.beside(f1, f1.B["parts"][big]["court"], mm, moved.targets(s.ref, set(g))) for s in seats]
                        got, cut_by = run(seats, tab, may)
                        if cut_by or not whole:
                            state = cut_by or "thinned"
                        res = done(got, (big, ux * step, uy * step)) if got else None
                        if res:
                            return res, ""
        return None, state

    try:
        res, status = stand()
        if status == "none" and not no and large:                           # proven: only then a large part moves
            res, status = shift()
        if res:
            return res
    except Stop as e:
        status = e.args[0]
    fits_not = status == "none" and not no
    what = f"{GRID_MM:g} mm grid, {'both sides' if may_flip else 'one side'}, four angles"
    fill = [r for r in group if r != ref] + left + others
    txt = f"no packing exists on this grid ({what})" if fits_not else \
          f"a packing was found but refused: {no[0]}" if no else f"{cut[status]}, a packing may exist ({what})"
    txt += f"; the pocket is filled by {', '.join(fill)}" if fill else "; no small part stands in the pocket"
    if tried:
        txt += f"; moving {' or '.join(tried)} by up to {STEPS_MM[-1]:g} mm was tried" + (" and does not help" if fits_not else "")
    elif not large:
        txt += "; no large part beside it may move"
    if held:
        txt += f" ({', '.join(held)} {'is' if len(held) == 1 else 'are'} held)"
    return dict(out, status="refused" if no else status, group=group, tried=tried, why=txt)


def _too_close(B, lim, big, group):
    """A hard least distance from the large part to a part outside the group is broken."""
    P = B["parts"]
    return any(GM.rect_gap(P[big]["court"], P[o]["court"]) < mn - EPS for k, mn in lim.away.items() if big in k for o in k - {big} if o not in group)
