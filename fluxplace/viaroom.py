"""`fluxplace via-room`: small parts step aside for the pins that cannot take a via (docs/commands/via-room.md).

A through via needs its place on both sides of the board. A part behind a ball grid, or a row of small parts back to back, can take the last
place a pin has, and no router brings that pin to an inner layer. The step counts the via places within reach of every pin from the pads of
both sides alone, and moves the small parts that take them: a little if that is enough, else to the nearest free seat.

A move is kept only if it is legal, the pins it helps weigh more than those it harms and its nets get no longer than the gain is worth. At the
end the rules of the constraints are measured on the written board; a part whose move broke one goes back to where it was."""
import collections
import fnmatch
import json
import math
import os
import re

CELL = 0.1                 # mm, grid of the via places
FEW = 12                   # places (cells) that count as enough
FAR = 12.0                 # mm a part may go when a small step does not help
LONG = 0.03                # what 1 mm of longer nets costs, in pins without a place
GRID = 100                 # pads: such a part is one the pins of which cannot all leave on their own side
BIG = 40.0                 # mm2 of courtyard: larger parts keep their place
MANY = 16                  # pads: so do parts with more of them


class Room:
    """Via places over the board: `cov` counts the pads (grown by half a via and the clearance) over each cell."""

    def __init__(self, B, cons, via, clr, edge, in_pad=False):
        import numpy as np
        self.np, self.P, self.r, self.in_pad = np, B["parts"], via / 2 + clr - 0.002, in_pad
        x0, y0, x1, y1 = B["bbox"]
        self.x0, self.y0 = x0 - 2, y0 - 2
        self.w, self.h = int((x1 - x0 + 4) / CELL) + 1, int((y1 - y0 + 4) / CELL) + 1
        self.cov = np.zeros((self.h, self.w), np.int16)
        m = int(math.ceil((2 + edge + via / 2) / CELL))
        for a in (self.cov[:m], self.cov[-m:], self.cov[:, :m], self.cov[:, -m:]):
            a += 1000
        for z in B.get("zones", ()):
            if z.get("no_vias") and z["pts"]:
                self._area(z["pts"])
        n = collections.Counter(q["net"] for p in self.P.values() for q in p["pads"] if q["net"])
        self.live = {k for k, v in n.items() if v > 1}
        self.near = collections.defaultdict(lambda: collections.defaultdict(set))      # square of 2 mm -> part -> pads
        for r in self.P:
            self._stamp(r, 1)

    def _area(self, pts):
        np = self.np
        xs, ys = np.meshgrid(self.x0 + CELL * np.arange(self.w), self.y0 + CELL * np.arange(self.h))
        ins = np.zeros(xs.shape, bool)
        for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
            if ay != by:
                ins ^= ((ay > ys) != (by > ys)) & (xs < (bx - ax) * (ys - ay) / (by - ay) + ax)
        self.cov[ins] += 1000

    def mask(self, q):
        """(row, column, cells): where no via of another net may stand because of pad `q`."""
        np = self.np
        w, h = q["w"], q["h"]
        k = min(w, h) / 2 if q.get("shape") in ("circle", "oval") else 0.0
        a, b, r = w / 2 - k, h / 2 - k, self.r + k
        t = math.radians(q.get("angle", 0.0))
        c, s = math.cos(t), math.sin(t)
        ex, ey = abs(a * c) + abs(b * s) + r, abs(a * s) + abs(b * c) + r
        i0, i1 = int(math.ceil((q["x"] - ex - self.x0) / CELL)), int((q["x"] + ex - self.x0) / CELL) + 1
        j0, j1 = int(math.ceil((q["y"] - ey - self.y0) / CELL)), int((q["y"] + ey - self.y0) / CELL) + 1
        i0, j0, i1, j1 = max(i0, 0), max(j0, 0), min(i1, self.w), min(j1, self.h)
        dx = self.x0 + CELL * np.arange(i0, max(i0, i1)) - q["x"]
        dy = (self.y0 + CELL * np.arange(j0, max(j0, j1)) - q["y"])[:, None]
        u, v = np.abs(dx * c - dy * s), np.abs(dx * s + dy * c)
        return j0, i0, np.maximum(u - a, 0) ** 2 + np.maximum(v - b, 0) ** 2 < r * r

    def _squares(self, q):
        d = max(q["ex"], q["ey"]) + 2.0
        for i in range(int((q["x"] - d) // 2), int((q["x"] + d) // 2) + 1):
            for j in range(int((q["y"] - d) // 2), int((q["y"] + d) // 2) + 1):
                yield i, j

    def _stamp(self, ref, sign):
        for k, q in enumerate(self.P[ref]["pads"]):
            j, i, m = self.mask(q)
            self.cov[j:j + m.shape[0], i:i + m.shape[1]] += (sign * m).astype(self.np.int16)
            for s in self._squares(q):
                (self.near[s][ref].add if sign > 0 else self.near[s][ref].discard)(k)

    def pins(self, pads):
        """The (ref, index) of the pads beside `pads`, those the places of which may change with them."""
        out = set()
        for q in pads:
            for r, ks in self.near[(int(q["x"] // 2), int(q["y"] // 2))].items():
                P = self.P[r]["pads"]
                for k in ks:
                    o = P[k]
                    d = self.reach(o) + self.r + CELL
                    if (r, k) not in out and abs(o["x"] - q["x"]) < q["ex"] + d and abs(o["y"] - q["y"]) < q["ey"] + d and self.pin(o):
                        out.add((r, k))
        return out

    def pin(self, q):
        return q["net"] in self.live and not q["tht"] and not q.get("np")

    @staticmethod
    def reach(q):
        return min(max(0.6, max(q["ex"], q["ey"]) + 0.3), 1.5)

    def places(self, ref, k):
        """Cells within reach of pad `k` of `ref` where a via of its net may stand; None: the pin needs none."""
        np, q = self.np, self.P[ref]["pads"][k]
        if not self.pin(q):
            return None
        n = int(self.reach(q) / CELL)
        i, j = int(round((q["x"] - self.x0) / CELL)), int(round((q["y"] - self.y0) / CELL))
        i0, j0 = max(i - n, 0), max(j - n, 0)
        c = self.cov[j0:j + n + 1, i0:i + n + 1].copy()
        for r, ks in self.near[(int(q["x"] // 2), int(q["y"] // 2))].items() if self.in_pad else ():        # vias in pads allowed: a pad of its own net is no wall
            for m in ks:
                o = self.P[r]["pads"][m]
                if o["net"] == q["net"] and abs(o["x"] - q["x"]) < 3 and abs(o["y"] - q["y"]) < 3:
                    b, a, s = self.mask(o)
                    t, l = max(b, j0), max(a, i0)
                    d, e = min(b + s.shape[0], j0 + c.shape[0]), min(a + s.shape[1], i0 + c.shape[1])
                    if d > t and e > l:
                        c[t - j0:d - j0, l - i0:e - i0] -= s[t - b:d - b, l - a:e - a]
        return int((c <= 0).sum())

    def cost(self, ref, k):
        n = self.places(ref, k)
        if n is None:
            return 0.0
        return (2.0 if len(self.P[ref]["pads"]) >= GRID else 1.0) * (1.0 if n == 0 else 0.3 * max(0.0, 1 - n / FEW))


def _spread(P, nets, of):
    """Half the way round the box of each net, summed."""
    t = 0.0
    for n in nets:
        xs, ys = zip(*((P[r]["pads"][k]["x"], P[r]["pads"][k]["y"]) for r, k in of[n]))
        t += max(xs) - min(xs) + max(ys) - min(ys)
    return t


def _ties(B, cons):
    """{part: [(limit, [(part, part, pairs of pads the distance is measured between)])]}: the `near` rules, measured as intent.link does."""
    from . import intent as IT
    out, P = collections.defaultdict(list), B["parts"]
    if not IT.enabled(cons):
        return out
    nets = IT._signal_nets(B)

    def pairs(a, b):
        pa, pb = P[a]["pads"], P[b]["pads"]
        shared = {q["net"] for q in pa if q["net"] in nets} & {q["net"] for q in pb if q["net"] in nets}
        return [(i, k) for i, p in enumerate(pa) for k, q in enumerate(pb)
                if not (p.get("np") or q.get("np")) and (not shared or p["net"] == q["net"] and p["net"] in shared)]

    for n in IT.items(B, cons)["near"]:
        for ch in [n["chain"]] if n.get("chain") else [[r, n["to"]] for r in n["refs"] if r != n["to"]]:
            links = [(a, b, pairs(a, b)) for a, b in zip(ch, ch[1:])]
            if all(x[2] for x in links):
                for r in set(ch):
                    out[r].append((n["max"], links))
    return out


class Lanes:
    """The way out in front of every fine-pitch pin (preroute.pin_escape_blocked): no other part's courtyard may come to stand in it."""

    def __init__(self, B):
        from . import clusters as CL, netclass as NC, preroute as PR
        self.B, self.P, self.lane = B, B["parts"], PR._lane
        self.size = (B["track"] + B["clearance"], B["track"])
        self.fine = {r for r, p in self.P.items() if NC.is_ic(r, p, 3) and p["n_pads"] >= 5 and CL._pitch(p) <= 0.5}
        self.of, self.at = {}, collections.defaultdict(set)
        for r in self.fine:
            self.put(r)

    def boxes(self, r, pads):
        p = dict(self.P[r], pads=pads)
        return [self.lane(q, p, *self.size) for q in pads if q["net"] and q["w"] * q["h"] <= 1.5]

    @staticmethod
    def squares(b):
        return [(i, j) for i in range(int(b[0] // 4), int(b[2] // 4) + 1) for j in range(int(b[1] // 4), int(b[3] // 4) + 1)]

    def put(self, r):
        """Part `r` stands somewhere else now."""
        if r not in self.fine:
            return
        for b in self.of.get(r, ()):
            for s in self.squares(b):
                self.at[s].discard(r)
        self.of[r] = self.boxes(r, self.P[r]["pads"])
        for b in self.of[r]:
            for s in self.squares(b):
                self.at[s].add(r)

    def shut(self, r, court, pads, near):
        """Pins without their way out because of `r` standing there, and pins of `r` itself; `near`: the parts round it."""
        over = lambda a, b: a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
        side = self.P[r]["side"]
        n = sum(over(b, court) for o in {o for s in self.squares(court) for o in self.at[s]} if o != r and self.P[o]["side"] == side for b in self.of[o])
        if r in self.fine:
            walls = [self.P[o]["court"] for o in near if o != r and self.P[o]["side"] == side]
            n += sum(any(over(b, c) for c in walls) for b in self.boxes(r, pads))
        return n


def _refused(B, cons, spec):
    """{(code, what): the parts it names}: what the check before the route (route-ready) refuses on this placement."""
    from . import preroute as PR
    out = {}
    for x in PR.run(B, cons, spec)[0]:
        if x["level"] != "FAIL":
            continue
        words = re.findall(r"[A-Za-z]+\d+(?:\.\w+)?", x["msg"])
        key = next((w for w in words if w.split(".")[0] in B["parts"]), x["msg"][:40])      # the part or pin, not the distance: that one changes
        out[(x["code"], key)] = {w.split(".")[0] for w in words} | set(x["refs"] or ())
    return out


def _beside(P, what, moved, mm=3.0):
    """The moved part nearest to the part or pin `what`, at most `mm` away: it took the room of one that stood still."""
    ref, _, pin = what.partition(".")
    at = [q for q in P[ref]["pads"] if not pin or q["num"] == pin] if ref in P else []
    near = [(math.dist((q["x"], q["y"]), (z["x"], z["y"])), r) for q in at for r in moved if r != ref for z in P[r]["pads"]]
    return {min(near)[1]} if near and min(near)[0] <= mm else set()


def via_rules(B, cons, via=None, clearance=None):
    """(diameter, clearance) of the smallest via the constraints allow, mm."""
    cfg, fab, rt = ((cons or {}).get(k) or {} for k in ("via_room", "fab", "route"))
    return via or cfg.get("via_mm") or fab.get("min_via_dia_mm") or 0.45, clearance or rt.get("min_clearance_mm") or B.get("clearance") or 0.13


def _room(B, cons, via, clr):
    from . import legality as LGL
    return Room(B, cons, via, clr, LGL.copper_edge_mm(B, cons), bool(((cons or {}).get("route") or {}).get("via_in_pad")))


def shut_pins(B, cons):
    """(pins that need a way out, [(ref, pin)] of those without a place for a via): the count of `via-room` without moving anything."""
    room = _room(B, cons, *via_rules(B, cons))
    n = {(r, q["num"]): room.places(r, k) for r, p in B["parts"].items() for k, q in enumerate(p["pads"])}
    return sum(v is not None for v in n.values()), sorted(x for x, v in n.items() if v == 0)


def run(board, cons, spec, out, rounds=3, far=FAR, via=None, clearance=None, log=lambda t: print(t, flush=True)):
    """Writes `out`; -> {"before", "after", "moves", "back"}."""
    from . import boardwrite as BW, clusters as CL, escapeplan as EP, geom as GM, intent as IT, legality as LGL, lockat as LA, routediag as RD, stretch as ST
    text = open(board, errors="surrogateescape").read()
    if re.search(r"^\s*\((segment|via|arc)\s", text, re.M):
        raise SystemExit("via-room: the board has tracks or vias; run it on the placement, before the fanout")
    LA.carry(board, out)                             # its rules go with it: the checks below read them beside `out`
    B = RD.load(board)
    P, cfg = B["parts"], (cons or {}).get("via_room") or {}
    via, clr = via_rules(B, cons, via, clearance)
    L = LGL.Legal(B, cons)
    room = _room(B, cons, via, clr)
    rigid = set()
    if IT.enabled(cons):
        rigid = {x for g in IT.items(B, cons)["group"] if g["rigid"] for x in g["refs"]}
    owned = ST._owned(B, cons, spec)
    serves = collections.defaultdict(list)
    for ic, x in owned:
        serves[x["ref"]].append((ic, x))
        serves[ic].append((ic, x))
    ties, lanes = _ties(B, cons), Lanes(B)
    area = lambda r: (P[r]["court"][2] - P[r]["court"][0]) * (P[r]["court"][3] - P[r]["court"][1])
    movable = {r for r, p in P.items() if not p.get("locked") and r not in rigid and r not in L.edge and not EP.is_mech(r) and not r.startswith("J")
               and area(r) <= float(cfg.get("big_mm2", BIG)) and len(p["pads"]) <= MANY and not any(q["tht"] or q.get("np") for q in p["pads"])
               and not any(fnmatch.fnmatch(r, g) for g in cfg.get("hold", []))}
    of = collections.defaultdict(list)
    for r, p in P.items():
        for k, q in enumerate(p["pads"]):
            of[q["net"]].append((r, k))
    signal = {n for n, v in of.items() if n and 1 < len(v) <= 12}
    all_pins = [(r, k) for r in sorted(P) for k in range(len(P[r]["pads"]))]
    none = lambda: [x for x in all_pins if room.places(*x) == 0]
    pose = lambda r: (P[r]["pos"][0], P[r]["pos"][1], P[r]["angle"])
    start = {r: pose(r) for r in P}
    first = none()
    was, refused = ST._broken(B, cons, spec, owned), _refused(B, cons, spec)
    log(f"via-room: vias of {via:g} mm, {clr:g} mm clear; {len(first)} pins without a place for one, {len(movable)} of {len(P)} parts may move, {len(was)} rule(s) broken before")

    def seat(r, to, stays=True):
        room._stamp(r, -1)
        GM.place(P[r], *to)
        if stays:
            L.refresh(r)
            lanes.put(r)
        room._stamp(r, 1)

    def beyond(r, pads):
        """How far each distance rule that names `r` is past its limit with `r` standing on `pads`."""
        of_ = lambda x: pads if x == r else P[x]["pads"]
        out = []
        for ic, x in serves.get(r, ()):
            a = next(q for q in of_(x["ref"]) if q["num"] == x["via"])
            z = next(q for q in of_(ic) if q["num"] == x["pad"])
            d = max(CL.support_dist(x, a, z, CL.HALO_MM if CL._pitch(P[ic]) <= 0.5 else 0.0), math.hypot(a["x"] - z["x"], a["y"] - z["y"]) if x["how"] == "near" else 0.0)
            out.append(max(d - x["limit"], 0.0))
        for limit, links in ties.get(r, ()):
            out.append(max(sum(min(math.hypot(of_(a)[i]["x"] - of_(b)[k]["x"], of_(a)[i]["y"] - of_(b)[k]["y"]) for i, k in ps) for a, b, ps in links) - limit, 0.0))
        return out

    held = set()
    for turn in range(1, rounds + 1):
        blame = collections.Counter()
        for r, k in none():
            q = P[r]["pads"][k]
            for o, ks in room.near[(int(q["x"] // 2), int(q["y"] // 2))].items():
                if o == r or o not in movable or o in held:
                    continue
                d = min((math.hypot(max(abs(P[o]["pads"][m]["x"] - q["x"]) - P[o]["pads"][m]["ex"], 0), max(abs(P[o]["pads"][m]["y"] - q["y"]) - P[o]["pads"][m]["ey"], 0)) for m in ks), default=9)
                if d < 0.6 + room.r:
                    blame[o] += room.cost(r, k)
            if r in movable and r not in held:
                blame[r] += room.cost(r, k)
        n = 0
        for r, _b in sorted(blame.items(), key=lambda x: (-x[1], x[0])):
            p, at = P[r], pose(r)
            nets = sorted({q["net"] for q in p["pads"]} & signal)
            long0, bad0, far0 = _spread(P, nets, of), set(L.part_issues(r)), beyond(r, p["pads"])
            here, now = room.pins(p["pads"]), {}
            around = lambda pads: {o for q in pads for o, ks in room.near[(int(q["x"] // 2), int(q["y"] // 2))].items() if ks}
            shut0 = lanes.shut(r, p["court"], p["pads"], around(p["pads"]))

            def before(x):
                if x not in now:
                    now[x] = room.cost(*x)
                return now[x]

            best = (0.2, None)

            def worth(to):
                pads, court = GM.moved(p, *to)
                if any(d > e + 1e-6 for d, e in zip(beyond(r, pads), far0)) or set(L.part_issues(r, court, pads)) - bad0:
                    return None
                if lanes.shut(r, court, pads, around(pads)) > shut0:
                    return None
                pins = here | room.pins(pads)
                a = sum(before(x) for x in pins)
                if a + LONG * long0 <= best[0]:                 # not even with all of them helped
                    return None
                seat(r, to, False)
                b = sum(room.cost(*x) for x in pins)
                grown = _spread(P, nets, of) - long0
                seat(r, at, False)
                return a - b - LONG * grown - 0.004 * math.hypot(to[0] - at[0], to[1] - at[1])

            step = [(round(at[0] + dx * 0.25, 4), round(at[1] + dy * 0.25, 4), at[2] + t) for dx in range(-4, 5) for dy in range(-4, 5) for t in (0, 90)
                    if (dx or dy or t) and (dx == 0 or dy == 0 or abs(dx) == abs(dy))]
            for to in step:
                g = worth(to)
                if g is not None and g > best[0] + 1e-9:
                    best = (g, to)
            if best[0] < 0.7 * blame[r] and blame[r] >= 1.5:          # a small step leaves most of them shut in: the nearest free seats further off
                seen = 0
                for ring in range(3, int(far / 0.5) + 1):
                    for e in range(8 * ring):
                        side, k = divmod(e, 2 * ring)
                        u, v = ((-ring + k, -ring), (ring, -ring + k), (ring - k, ring), (-ring, ring - k))[side]
                        for t in (0, 90):
                            to = (round(at[0] + u * 0.5, 4), round(at[1] + v * 0.5, 4), at[2] + t)
                            g = worth(to)
                            if g is not None:
                                seen += 1
                                if g > best[0] + 1e-9:
                                    best = (g, to)
                    if seen > 60:
                        break
            if best[1]:
                seat(r, best[1])
                n += 1
        left = none()
        log(f"  turn {turn}: {len(blame)} parts looked at, {n} moved, {len(left)} pins without a place")
        if not n:
            break
    # the rules of the constraints, on the written board: what broke one goes back, with whatever took its seat meanwhile
    back = set()
    while True:
        moves = {r: pose(r) for r in P if pose(r) != start[r]}
        new, _ = BW.apply_moves(text, moves)
        with open(out, "w", errors="surrogateescape") as fh:
            fh.write(new)
        now = RD.load(out)
        bad = {k: v for k, v in ST._broken(now, cons, spec, owned).items() if k not in was or v[0] > was[k][0] + 0.02}
        if not bad:                              # then everything else the check before the route asks
            for k, refs in _refused(now, cons, spec).items():
                blame = set() if k in refused else (refs & set(moves) or _beside(P, k[1], moves))
                if blame:
                    bad[k] = (0.0, blame, False)
                elif k not in refused:
                    log(f"  {k[0]} {k[1]}: new, and no part that moved stands near it")
        if not bad:
            break
        go = {r for v in bad.values() for r in v[1] if r in moves}
        if not go:
            os.remove(out)
            raise SystemExit("via-room: a rule breaks although the parts it names have not moved: " + "; ".join(f"{k[0]} {k[1]}" for k in sorted(bad)[:12]))
        log(f"  {len(bad)} rule(s) newly broken, {len(go)} parts go back: " + ", ".join(f"{k[0]} {k[1]}" for k in sorted(bad)[:6]))
        while go:
            r = go.pop()
            if pose(r) == start[r]:
                continue
            seat(r, start[r])
            back.add(r)
            go |= {d for kind, d in L.part_issues(r) if kind == "overlap" and pose(d) != start[d]}
    last = none()
    return {"via_mm": via, "clearance_mm": clr, "before": len(first), "after": len(last), "back": sorted(back),
            "moves": {r: {"from": [round(v, 3) for v in start[r]], "to": [round(v, 3) for v in m]} for r, m in sorted(moves.items())},
            "left": sorted(f"{r}.{P[r]['pads'][k]['num']}" for r, k in last)}


def before_fanout(board, cons, spec, out, log=lambda t: None):
    """The step the flow takes by itself between placement and fanout: `run` when pins are shut, kept only when fewer are shut after it.
    -> (board to go on with, line or None). `[via_room] auto = false` switches it off."""
    from . import routediag as RD
    if ((cons or {}).get("via_room") or {}).get("auto", True) is False:
        return board, None
    B = RD.load(board)
    if B["vias"] or B["segs"] or len(B.get("copper") or ()) < 3 or not shut_pins(B, cons)[1]:
        return board, None
    r = run(board, cons, spec, out, log=log)
    with open(os.path.splitext(out)[0] + ".via-room.json", "w") as fh:
        json.dump(r, fh, indent=1)
    better = r["after"] < r["before"] and os.path.exists(out)
    return out if better else board, f"room for vias: pins without a place for one {r['before']} -> {r['after']}, " + (f"{len(r['moves'])} parts moved" if better else "placement kept")


def cmd_via_room(a):
    from . import plancli as PC
    cons, spec = PC._ctx(a)
    if os.path.abspath(a.out) == os.path.abspath(a.board):
        raise SystemExit("via-room never overwrites its input: give another --out")
    r = run(a.board, cons, spec, a.out, rounds=a.rounds, far=a.far, via=a.via)
    with open(os.path.splitext(a.out)[0] + ".via-room.json", "w") as fh:
        json.dump(r, fh, indent=1)
    d = [math.dist(m["from"][:2], m["to"][:2]) for m in r["moves"].values()]
    print(f"via-room: OK (exit 0) - pins without a place for a via {r['before']} -> {r['after']}, {len(d)} parts moved"
          + (f", {sum(d) / len(d):.2f} mm on average, {max(d):.1f} mm at most" if d else "") + (f", {len(r['back'])} went back for a rule" if r["back"] else ""))


def add_parser(sub):
    p = sub.add_parser("via-room", help="room for vias")
    p.add_argument("board")
    p.add_argument("--constraints", default=None)
    p.add_argument("--spec", default=None)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--far", type=float, default=FAR, help="mm a part may go when a small step does not help (12)")
    p.add_argument("--via", type=float, default=None, help="diameter of the via, mm (default: the smallest the constraints allow)")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_via_room)
