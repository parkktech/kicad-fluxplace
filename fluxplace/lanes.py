"""Lane pass of the floorplan: the small parts in line with a signal (series resistors, link filters, protection parts) face where
the signal goes.

The floorplan moves a chip and its support parts as one rigid block, so a row of series parts keeps the order it was seated in and its
wires cross on the way out.  Once the blocks stand, this pass lets go of the in-line parts alone: both pads on a signal net, and the two
nets lead to different blocks.  Everything else is held.  Moves: two like parts trade places (with the better of the turns), a part
turns, slides, steps into the row of a like neighbour, or goes to the straight line between its two ends.  Cost: the floorplan's own
(length, crossings, lanes that fit) plus a small charge for like neighbours out of line.  A part stays inside the limit of the pin
it serves, and every pose is legal by the same rules as the floorplan's.  The result is kept only when the board it is written on is
no worse on every gate and better by the cost (`floorplan_once`).  `[floorplan] lane_iters` (per part, 120 is a good value; default 0 = off)."""
import math
import random

import numpy as np

from . import netclass as NC

ITERS = 120              # per part, when a caller names none
REACH = 8.0
ALIGN_W = 2.0         # cost per mm out of line, at most 1 mm counts
MOAT_W = 4.0          # cost per mm an in-line part stands inside the escape ring of a dense part
DENSE_PADS, DENSE_PITCH = 24, 0.66


def in_line(B, M, cls, fixed=(), hold=()):
    """refs of the two-pad parts in line between two blocks."""
    from . import modules as MD
    parts, of, pads = B["parts"], M["of"], NC.net_pads(B)
    anchor = {m["anchor"] for m in M["modules"]}
    plain = {n for n, c in cls.items() if c["class"] in ("signal", "slow")}
    out = []
    for r in sorted(parts):
        p = parts[r]
        if r in fixed or r in hold or not MD._small(r, p) or len(p["pads"]) != 2:
            continue
        a, b = (q["net"] for q in p["pads"])
        if a == b or a not in plain or b not in plain:
            continue
        ends = [{q["ref"] for q in pads[n] if q["ref"] != r} for n in (a, b)]
        far = [{of[x] for x in e if x in anchor or not MD._small(x, parts[x])} for e in ends]
        if far[0] and far[1] and not far[0] & far[1]:
            out.append(r)
    return out


def release(M, B, refs):
    """the module list with every ref of `refs` a module of its own."""
    from . import modules as MD
    take = {r for r in refs if M["of"][r] != r}
    mods, of = [], dict(M["of"])
    for m in M["modules"]:
        if take & set(m["members"]):
            m = dict(m, members={r: v for r, v in m["members"].items() if r not in take})
            MD._geometry(B, m)
        mods.append(m)
    for r in sorted(take):
        p = B["parts"][r]
        m = {"name": r, "anchor": r, "members": {r: {"dx": 0.0, "dy": 0.0, "ang": round(p["angle"], 4), "side": p["side"]}}, "fixed": False,
             "pos": [round(p["pos"][0], 4), round(p["pos"][1], 4)], "angle": round(p["angle"], 4), "side": p["side"], "fixed_members": []}
        MD._geometry(B, m)
        mods.append(m)
        of[r] = r
    return dict(M, modules=mods, of=of)


def moats(B, refs, cons=None):
    """[(x0, y0, x1, y1, width)] the escape ring of every dense part: room for two rows of vias between its pads and the first foreign
    part, so every second pin can change layer before the wall of series parts starts."""
    from . import clusters as CL, routerules as RR
    via = RR.rules(cons or {}, B=B).get("via") or 0.45
    out = []
    for r, p in sorted(B["parts"].items()):
        if r in refs or len(p["pads"]) < DENSE_PADS:
            continue
        pt = CL._pitch(p)
        if pt and pt <= DENSE_PITCH:
            q = p["pads"]
            out.append((min(a["x"] - a["ex"] for a in q), min(a["y"] - a["ey"] for a in q), max(a["x"] + a["ex"] for a in q), max(a["y"] + a["ey"] for a in q),
                        2 * (float(via) + B["clearance"]) + B["clearance"]))
    return out


class Pass:
    def __init__(self, P, refs, limits, seed=1, rings=()):
        self.P, self.rng = P, random.Random(seed)
        self.mv = [P.idx[r] for r in refs]
        self.ref = {P.idx[r]: r for r in refs}
        self.rings = list(rings)
        self.limits = limits                                  # {ref: (ic ref, pad number, own pad number, mm)}
        parts = P.B["parts"]
        kind = {}
        for i in self.mv:
            p = parts[self.ref[i]]
            kind.setdefault((p.get("fp"), p["side"]), []).append(i)
        self.like = {i: [j for j in v if j != i] for v in kind.values() for i in v}
        pads = NC.net_pads(P.B)
        self.ends = {}
        for i in self.mv:
            r = self.ref[i]
            self.ends[i] = [[q for q in pads[n["net"]] if q["ref"] != r] for n in parts[r]["pads"]]

    def within(self, i):
        lim = self.limits.get(self.ref[i])
        if not lim:
            return True
        ic, pad, own, mm = lim
        parts = self.P.B["parts"]
        a = next((q for q in parts[self.ref[i]]["pads"] if str(q["num"]) == str(own)), None)
        return a is None or any(math.hypot(a["x"] - q["x"], a["y"] - q["y"]) <= mm for q in parts[ic]["pads"] if str(q["num"]) == str(pad))

    def crooked(self, idx=None):
        """mm the like neighbours stand out of line (nearest neighbour within reach, at most 1 mm each)."""
        P, t = self.P, 0.0
        for i in self.mv if idx is None else idx:
            v = self.like[i]
            if not v:
                continue
            dx, dy = np.abs(P.X[v] - P.X[i]), np.abs(P.Y[v] - P.Y[i])
            near = np.hypot(dx, dy) <= REACH
            if near.any():
                t += min(1.0, float(np.minimum(dx, dy)[near].min()))
        return ALIGN_W * t

    def crowding(self):
        """mm the in-line parts stand inside an escape ring."""
        t, parts = 0.0, self.P.B["parts"]
        for x0, y0, x1, y1, w in self.rings:
            for i in self.mv:
                for q in parts[self.ref[i]]["pads"]:
                    d = math.hypot(max(x0 - q["x"] - q["ex"], q["x"] - q["ex"] - x1, 0.0), max(y0 - q["y"] - q["ey"], q["y"] - q["ey"] - y1, 0.0))
                    t += max(0.0, w - d)
        return MOAT_W * t

    def cost(self):
        return self.P.total(self.P.cost_parts()) + self.crooked() + self.crowding()

    def straighten(self):
        """every part into the row or column of a like neighbour when that costs nothing."""
        P, n = self.P, 0
        cur = self.cost()
        for _ in range(3):
            hit = False
            for i in self.mv:
                x, y, t = float(P.X[i]), float(P.Y[i]), int(P.T[i])
                near = sorted((j for j in self.like[i] if math.hypot(P.X[j] - x, P.Y[j] - y) <= REACH), key=lambda j: (math.hypot(P.X[j] - x, P.Y[j] - y), j))[:4]
                for new in sorted({(float(P.X[j]), y) for j in near} | {(x, float(P.Y[j])) for j in near}, key=lambda v: (math.dist(v, (x, y)), v)):
                    if new == (x, y) or math.dist(new, (x, y)) > 1.0:
                        continue
                    old = self._try({i: (new[0], new[1], t)})
                    if old is None:
                        continue
                    c = self.cost()
                    if c < cur - 1e-6:
                        cur, hit, n = c, True, n + 1
                        break
                    self.P.undo_many(old)
            if not hit:
                break
        return n

    def _try(self, new):
        """poses {i: (X, Y, th)} when all are legal and inside their limits -> undo state, else None."""
        old = self.P.try_many(new)
        if old is not None and not all(self.within(i) for i in new):
            self.P.undo_many(old)
            return None
        return old

    def propose(self, i, sig):
        P, rng = self.P, self.rng
        x, y, t = float(P.X[i]), float(P.Y[i]), int(P.T[i])
        k = rng.random()
        like = self.like[i]
        if k < .35 and like:
            near = sorted(like, key=lambda j: (abs(P.X[j] - x) + abs(P.Y[j] - y), j))[:12]
            j = near[rng.randrange(len(near))] if rng.random() < .8 else like[rng.randrange(len(like))]
            ang = P.mods[i]["angle"] - P.mods[j]["angle"]
            if ang % 90:
                return None
            d = int(ang) % 360                                 # the pose of the place, whatever angle each part came in with
            ti, tj = (int(P.T[j]) - d) % 360, (t + d) % 360
            if rng.random() < .4:
                ti = (ti + 180) % 360
            if rng.random() < .4:
                tj = (tj + 180) % 360
            return {i: (float(P.X[j]), float(P.Y[j]), ti), j: (x, y, tj)}
        if k < .5:
            return {i: (x, y, (t + rng.choice((90, 180, 180, 270))) % 360)}
        if k < .65 and like:
            j = min(like, key=lambda j: (abs(P.X[j] - x) + abs(P.Y[j] - y), j))
            if abs(P.X[j] - x) < abs(P.Y[j] - y):
                return {i: (float(P.X[j]), y, t)}
            return {i: (x, float(P.Y[j]), t)}
        if k < .8 and all(self.ends[i]):
            a, b = (min(e, key=lambda q: abs(q["x"] - x) + abs(q["y"] - y)) for e in self.ends[i])
            f = rng.random()
            return {i: (round(a["x"] + f * (b["x"] - a["x"]), 2), round(a["y"] + f * (b["y"] - a["y"]), 2), rng.choice((0, 90, 180, 270)))}
        return {i: (round(x + rng.gauss(0, sig), 2), round(y + rng.gauss(0, sig), 2), t)}

    def run(self, per_part=ITERS):
        P, rng = self.P, self.rng
        if not self.mv or per_part <= 0:
            return 0
        cur = self.cost()
        best, keep = cur, self.state()
        T0, n, acc = max(1.0, .001 * cur), per_part * len(self.mv), 0
        for it in range(n):
            f = it / n
            new = self.propose(self.mv[rng.randrange(len(self.mv))], max(.3, 3 * (1 - f)))
            if not new:
                continue
            old = self._try(new)
            if old is None:
                continue
            c = self.cost()
            if c <= cur or rng.random() < math.exp(-(c - cur) / (T0 * .02 ** f)):
                cur = c
                acc += 1
                if c < best - 1e-9:
                    best, keep = c, self.state()
            else:
                self.P.undo_many(old)
        for i, x, y, t in keep:
            if (P.X[i], P.Y[i], P.T[i]) != (x, y, t):
                P.apply(i, x, y, t)
                P.X[i], P.Y[i], P.T[i] = x, y, t
        self.straighten()
        return acc

    def state(self):
        P = self.P
        return [(i, float(P.X[i]), float(P.Y[i]), int(P.T[i])) for i in self.mv]


def limits_of(B, cons, spec):
    """{ref: (ic, pad, own pad, mm)}: the distance a support part may stand from the pin it serves; never tighter than it already is."""
    from . import clusters as CL
    cl, _ = CL.build(B, cons, spec)
    out = {}
    for c in cl:
        for s in c["supports"]:
            p = B["parts"][s["ref"]]
            net = {q["net"] for q in B["parts"][c["ic"]]["pads"] if str(q["num"]) == str(s["pad"])}
            own = next((q for q in p["pads"] if q["net"] in net), None)
            pins = [q for q in B["parts"][c["ic"]]["pads"] if str(q["num"]) == str(s["pad"])]
            if own is None or not pins:
                continue
            now = min(math.hypot(own["x"] - q["x"], own["y"] - q["y"]) for q in pins)
            out[s["ref"]] = (c["ic"], s["pad"], own["num"], max(float(s["limit"]), now))
    return out
