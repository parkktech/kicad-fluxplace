"""Incremental placement on a routed board (ticket w74-incplace).

A shipped board gets new footprints (off the outline) while every existing part is locked and every track and via stays.
`detect` decides the case; `place` seats only the new parts in free space near their partners and edits ONLY their
footprint blocks (boardwrite.apply_moves on the board text), so every other byte of the board is unchanged.

Detection: the board has track/via copper, at least one part is not locked ([lock.at], [placement] fixed, footprint lock)
and every such part is off the board (its courtyard lies outside the outline). Anything else is not this case (a normal
floorplan runs). Refusals (IncError): a [lock.at] row that would move a locked part of a board with copper, or a new part
for which no legal seat exists (the message names the locked parts that block the nearest candidates).

Legal seat: courtyard inside the outline (edge margin), clear of every other part's courtyard (both sides for through-hole),
every pad clear of tracks and vias (the board's clearance), clear of keep-out areas that forbid footprints / pads / tracks.
Choice: minimum wire length to the partners ([[intent.near]] rows first, else the other pads of the part's nets), then the
nearest. Board-agnostic: nothing here names a ref or a net."""
import copy
import math
import os
from collections import Counter

from . import boardwrite as BW
from . import geom as GM
from . import preroute as PR

ROT = (0, 90, 180, 270)
STEP = 0.25
BIG_NET = 8               # nets with more pads (planes, rails) carry no placement pull
EDGE_MARGIN = 0.3
COURT_GAP = 0.1
ESCAPE_MM = 1.2            # free copper a multi-pin part needs outside each signal pad (two track rows or a via)
ESCAPE_PINS = 5           # parts with fewer pads (two-terminal parts, small transistors) are reached from any side
SKIP_STAGES = ("modules", "fanout", "pour-tie", "placetour", "lookahead", "pairs", "tune", "critroute")


class IncError(RuntimeError):
    pass


def _rect(q, g=0.0):
    """pad q's copper box grown by g."""
    return (q["x"] - q["ex"] - g, q["y"] - q["ey"] - g, q["x"] + q["ex"] + g, q["y"] + q["ey"] + g)


def _off_board(B, part):
    """the courtyard centre is outside the outline (an edge connector that overhangs stays on the board)."""
    cx, cy = (part["court"][0] + part["court"][2]) / 2, (part["court"][1] + part["court"][3]) / 2
    if B.get("edge"):
        return not GM.edge_has(B["edge"], cx, cy)
    bb = B["bbox"]
    return not (bb[0] <= cx <= bb[2] and bb[1] <= cy <= bb[3])


def lock_drift(B, cons, tol=None):
    """[lock.at] rows whose part is not at the row: [(ref, (x, y), (x_row, y_row))]."""
    lock = (cons or {}).get("lock") or {}
    tol = float(lock.get("tol_mm", 0.01)) if tol is None else tol
    out = []
    for r, v in sorted((lock.get("at") or {}).items()):
        p = B["parts"].get(r)
        if p and (abs(p["pos"][0] - float(v[0])) > tol or abs(p["pos"][1] - float(v[1])) > tol):
            out.append((r, p["pos"], (float(v[0]), float(v[1]))))
    return out


def detect(B, cons):
    """-> {"incremental": bool, "free": [refs to place], "why": str, "drift": [...]}"""
    fixed = PR.explicit_fixed(B, cons)
    free = sorted(r for r in B["parts"] if r not in fixed)
    if not (B["segs"] or B["vias"]):
        return {"incremental": False, "copper": False, "free": free, "why": "the board has no track or via copper", "drift": []}
    if not free:
        return {"incremental": False, "copper": True, "free": [], "why": "every part is locked", "drift": []}
    on = [r for r in free if not _off_board(B, B["parts"][r])]
    if on:
        return {"incremental": False, "copper": True, "free": free, "drift": [],
                "why": f"unlocked part(s) on the board: {', '.join(on[:6])}{' ...' if len(on) > 6 else ''}"}
    return {"incremental": True, "copper": True, "free": free, "drift": lock_drift(B, cons),
            "why": f"{len(free)} new part(s) off the board, {len(fixed & set(B['parts']))} locked, copper kept"}


# ------------------------------------------------------------------ geometry of a candidate seat
class _World:
    def __init__(self, B, free):
        self.B, self.free = B, set(free)
        self.clr = float(B.get("clearance") or 0.15)
        self.edge = max(EDGE_MARGIN, self.clr)
        self.cop = B["copper"]
        self.segs = [dict(s, box=(min(s["a"][0], s["b"][0]), min(s["a"][1], s["b"][1]), max(s["a"][0], s["b"][0]), max(s["a"][1], s["b"][1])))
                     for s in B["segs"]]
        self.keep = [z for z in B["zones"] if z["keepout"] and (z["no_footprints"] or z["no_pads"] or z["no_tracks"]) and len(z["pts"]) >= 3]
        self.placed = {}                               # ref -> (pads, court, side, tht) of the new parts seated so far
        self.blockers = {}                             # ref -> times a locked part's courtyard rejected a candidate
        self.reserved = {}                             # ref -> escape probes of a new part already seated
        n = Counter(q["net"] for q in B["pads"] if q["net"])
        zoned = {z["net"] for z in B["zones"] if z.get("net") and not z["keepout"]}
        self.signal = {k for k, v in n.items() if v <= BIG_NET and k not in zoned}      # nets that leave a pad as a track (rails and pours do not)

    def escape_probes(self, pads):
        """the copper-free boxes (pad-shaped dicts) outside the signal pads of a multi-pin part; [] for a small part."""
        if len(pads) < ESCAPE_PINS:
            return []
        cx, cy = sum(q["x"] for q in pads) / len(pads), sum(q["y"] for q in pads) / len(pads)
        probes = []
        for q in pads:
            if q["net"] not in self.signal:
                continue
            dx, dy = q["x"] - cx, q["y"] - cy
            h = ESCAPE_MM / 2
            along_x = q["ex"] > 1.2 * q["ey"] or (not q["ey"] > 1.2 * q["ex"] and abs(dx) >= abs(dy))      # a long pad leaves along its length
            if along_x:
                s = 1 if dx >= 0 else -1
                probes.append(dict(q, x=q["x"] + s * (q["ex"] + h), ex=h))
            else:
                s = 1 if dy >= 0 else -1
                probes.append(dict(q, y=q["y"] + s * (q["ey"] + h), ey=h))
        return probes

    def can_escape(self, pads, side):
        """every signal pad of a multi-pin part has ESCAPE_MM of copper-free room on its outer side (away from the part centre, along the
        pad's long axis, else the dominant axis): a seat whose pads are clear but walled in by shipped tracks is legal and unroutable."""
        return self.clear_of_copper(self.escape_probes(pads), side)

    def others(self, ref):
        for r, p in self.B["parts"].items():
            if r == ref:
                continue
            if r in self.placed:
                pads, court, side, tht = self.placed[r]
                yield r, court, side, tht, pads
            elif r not in self.free:
                yield r, p["court"], p["side"], p["tht"], p["pads"]

    def layers_of(self, q, side):
        return set(self.cop) if q.get("tht") else (q["layers"] or {side})

    def clear_of_copper(self, pads, side):
        for q in pads:
            lay = self.layers_of(q, side)
            for s in self.segs:
                if s["layer"] not in lay:
                    continue
                rect = _rect(q, self.clr + s["w"] / 2)
                if not (rect[0] < s["box"][2] and s["box"][0] < rect[2] and rect[1] < s["box"][3] and s["box"][1] < rect[3]):
                    continue
                pl = [s["a"], s["mid"], s["b"]] if s.get("mid") else [s["a"], s["b"]]
                if any(GM.seg_hits_rect(a, b, rect) for a, b in zip(pl, pl[1:])):
                    return False
            for v in self.B["vias"]:
                rect = _rect(q, self.clr + v["d"] / 2)
                if rect[0] < v["x"] < rect[2] and rect[1] < v["y"] < rect[3]:
                    return False
        return True

    def clear_of_keepout(self, court, pads, side):
        for z in self.keep:
            if side not in z["layers"] and not any(self.layers_of(q, side) & z["layers"] for q in pads):
                continue
            xs, ys = [p[0] for p in z["pts"]], [p[1] for p in z["pts"]]
            if not (court[0] < max(xs) and min(xs) < court[2] and court[1] < max(ys) and min(ys) < court[3]):
                continue
            ctr = [(court[0], court[1]), (court[2], court[1]), (court[2], court[3]), (court[0], court[3]), ((court[0] + court[2]) / 2, (court[1] + court[3]) / 2)]
            if any(GM.poly_has(z["pts"], *c) for c in ctr) or any(court[0] <= x <= court[2] and court[1] <= y <= court[3] for x, y in z["pts"]):
                return False
            pts = z["pts"]
            if any(GM.seg_hits_rect(a, b, court) for a, b in zip(pts, pts[1:] + pts[:1])):
                return False
        return True

    def legal(self, ref, pads, court, side, tht):
        if not GM.in_outline(self.B, court, self.edge):
            return False
        grown = (court[0] - COURT_GAP, court[1] - COURT_GAP, court[2] + COURT_GAP, court[3] + COURT_GAP)
        for r, oc, os_, ot, opads in self.others(ref):
            if (tht or ot or os_ == side) and GM.overlap(grown, oc):
                if r not in self.free:
                    self.blockers[r] = self.blockers.get(r, 0) + 1
                return False
            for q in pads:
                for o in opads:
                    if self.layers_of(q, side) & self.layers_of(o, os_) and GM.rect_gap(_rect(q), _rect(o)) < self.clr:
                        return False
        for r, (opads, _c, os_, _t) in self.placed.items():       # the escape room of a new part seated before stays free of later pads
            if r != ref:
                for e in self.reserved.setdefault(r, self.escape_probes(opads)):
                    if any(self.layers_of(q, side) & self.layers_of(e, os_) and GM.rect_gap(_rect(q), _rect(e)) < self.clr for q in pads):
                        return False
        return self.clear_of_copper(pads, side) and self.clear_of_keepout(court, pads, side) and self.can_escape(pads, side)


# ------------------------------------------------------------------ what a part wants to be near
def _support_pins(cons):
    """{support part: (ic ref, pad number)} from the `[power.<net>] support = { C1 = "U1.3" }` rows: the pin a decoupling / bulk part serves."""
    out = {}
    for row in ((cons or {}).get("power") or {}).values():
        for r, pin in ((row.get("support") if isinstance(row, dict) else None) or {}).items():
            ic, _, num = str(pin).partition(".")
            if ic and num:
                out[r] = (ic, num)
    return out


def _pull_points(B, cons, ref, world):
    """-> (net targets [(net, [pad points])], near partners [(weight, [points], max_mm)]) from the seated parts."""
    def seated(r):
        return r in B["parts"] and (r not in world.free or r in world.placed)

    def pads_of(r):
        return world.placed[r][0] if r in world.placed else B["parts"][r]["pads"]

    mine = {q["net"] for q in B["parts"][ref]["pads"] if q["net"]}
    by_net = {}
    for r in B["parts"]:
        if r != ref and seated(r):
            for q in pads_of(r):
                if q["net"] in mine:
                    by_net.setdefault(q["net"], []).append((q["x"], q["y"]))
    size = Counter(q["net"] for q in B["pads"])
    tg = [(n, pts) for n, pts in sorted(by_net.items()) if size[n] <= BIG_NET]
    near = []
    sp = _support_pins(cons).get(ref)                    # a support part goes to the pin it serves (rail nets alone carry no pull)
    if sp and seated(sp[0]):
        pts = [(q["x"], q["y"]) for q in pads_of(sp[0]) if q["num"] == sp[1]]
        if pts:
            near.append((20.0, pts, 0.0))
    try:
        from . import intent as IT
        for n in IT.items(B, cons)["near"]:
            chain = n.get("chain")
            if chain and ref in chain:
                i = chain.index(ref)
                near += [(n["weight"], [(q["x"], q["y"]) for q in pads_of(r)], n["max"])
                         for r in chain[max(0, i - 1):i + 2] if r != ref and seated(r)]
            elif not chain and ref in (n.get("refs") or ()) and seated(n["to"]):
                near.append((n["weight"], [(q["x"], q["y"]) for q in pads_of(n["to"])], n["max"]))
            elif not chain and ref == n.get("to"):
                near += [(n["weight"], [(q["x"], q["y"]) for q in pads_of(r)], n["max"]) for r in n.get("refs") or () if seated(r)]
    except Exception:                                    # noqa: BLE001 - no usable intent table: the net pull alone decides
        pass
    return tg, near


def _cost(pads, tg, near):
    c = 0.0
    targets = dict(tg)
    for q in pads:
        pts = targets.get(q["net"])
        if pts:
            c += min(math.hypot(q["x"] - x, q["y"] - y) for x, y in pts)
    if near:
        cx, cy = sum(q["x"] for q in pads) / len(pads), sum(q["y"] for q in pads) / len(pads)
        for w, pts, _mx in near:
            c += w * min(math.hypot(cx - x, cy - y) for x, y in pts)
    return c


def _anchor(B, tg, near):
    pts = [p for _n, ps in tg for p in ps] + [p for _w, ps, _m in near for p in ps]
    if pts:
        return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    bb = B["bbox"]
    return (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2


def _order(B, free, cons=None):
    """Parts with the most pulls toward seated copper first; parts tied only to other new parts after their partners; a support part whose
    IC is new too after every part that is not one (its IC must be seated before it has a pin to go to)."""
    seated = {r for r in B["parts"] if r not in free}
    sup = _support_pins(cons)
    rank = {}
    for r in free:
        nets = {q["net"] for q in B["parts"][r]["pads"] if q["net"]}
        rank[r] = -sum(1 for q in B["pads"] if q["net"] in nets and q["ref"] in seated and q["ref"] != r)
    return sorted(free, key=lambda r: (r in sup and sup[r][0] in free, rank[r], r))


def _seat_on(world, B, cons, ref, part, closed=None, radius=40.0):
    """best legal pose of `part` (the board's part, or its flipped copy) -> (key, pose, pads, court) or None."""
    tg, near = _pull_points(B, cons, ref, world)
    ax, ay = _anchor(B, tg, near)
    n = int(radius / STEP)
    best, first_d = None, None
    cells = sorted(((dx * STEP) ** 2 + (dy * STEP) ** 2, dx, dy) for dx in range(-n, n + 1) for dy in range(-n, n + 1))
    angs = [(part["angle"] + a) % 360 for a in ROT]
    for d2, dx, dy in cells:
        d = math.sqrt(d2)
        if first_d is not None and d > first_d + 2.0:
            break
        x, y = round(ax + dx * STEP, 3), round(ay + dy * STEP, 3)
        for ang in angs:
            pads, court = GM.moved(part, x, y, ang)
            if not world.legal(ref, pads, court, part["side"], part["tht"]) or (closed and closed(court)):
                continue
            key = (_cost(pads, tg, near) + 0.01 * d, d, ang)
            if best is None or key < best[0]:
                best = (key, (x, y, ang), pads, court)
            if first_d is None:
                first_d = d
    return best, (ax, ay)


def _seat(world, B, cons, ref, radius=40.0):
    """-> (pose, pads, court, part model, flipped). Own side first; the other side only when the [placement] sides policy lets this part
    stand on the back (backside.back_ok: not through-hole, height, heavy class) and no front seat exists."""
    part = B["parts"][ref]
    best, (ax, ay) = _seat_on(world, B, cons, ref, part, radius=radius)
    flipped, why_back = False, ""
    if best is None:
        from . import backside as BS
        ctx = BS.Ctx(B, cons)
        ok, why_back = BS.back_ok(B, cons, ref, ctx=ctx, at_pose=False)
        if ok:
            part = copy.deepcopy(part)
            GM.flip(part)
            best, _ = _seat_on(world, B, cons, ref, part, closed=lambda c: BS.in_closed(ctx, ref, c), radius=radius)
            flipped = best is not None
    if best is None:
        why = ", ".join(sorted(world.blockers, key=lambda r: -world.blockers[r])[:5])
        raise IncError(f"no legal seat for {ref} within {radius:g} mm of ({ax:.1f},{ay:.1f}) without moving a locked part"
                       + (f"; locked parts in the way: {why}" if why else "; copper, keep-out or the outline blocks every candidate")
                       + (f"; back side not allowed: {why_back}" if why_back and why_back != "ok" else "; back side tried, no seat"))
    return best[1], best[2], best[3], part, flipped


def place(board_in, board_out, cons):
    """Seat every free part. -> ({ref: (x, y, angle)}, [refs flipped to the back]). Writes board_out (board_in with only those footprints edited)."""
    from . import routediag as RD
    B = RD.load(board_in)
    d = detect(B, cons)
    if not d["incremental"]:
        raise IncError("not an incremental case: " + d["why"])
    if d["drift"]:
        raise IncError("[lock.at] would move locked part(s) of a board with copper: "
                       + ", ".join(f"{r} ({a[0]:.2f},{a[1]:.2f}) -> ({b[0]:.2f},{b[1]:.2f})" for r, a, b in d["drift"][:6])
                       + "; fix the rows or the board, nothing was written")
    world = _World(B, d["free"])
    moves, back = {}, []
    for ref in _order(B, d["free"], cons):
        world.blockers.clear()
        pose, pads, court, part, flipped = _seat(world, B, cons, ref)
        world.placed[ref] = (pads, court, part["side"], part["tht"])
        moves[ref] = pose
        if flipped:
            back.append(ref)
    src = board_in
    if back:                                             # the text writer cannot mirror: pcbnew flips them, only their nodes are spliced in
        from . import flip as FL
        src = board_out + ".flip.tmp"
        FL.flip_file(board_in, src, back)
    with open(src, errors="surrogateescape") as fh:
        text = fh.read()
    if back:
        os.remove(src)
    text, done = BW.apply_moves(text, moves)
    if set(done) != set(moves):
        raise IncError("footprint(s) not found in the board text: " + ", ".join(sorted(set(moves) - set(done))))
    with open(board_out, "w", errors="surrogateescape") as fh:
        fh.write(text)
    return moves, back
