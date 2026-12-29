"""Escape reservation: a pin that must leave its footprint owns a via site and a track lane BEFORE routing starts.

Which pins (generic; nothing board specific):
  power-pin        an SMD pin of a supply rail (class rail / `[power]`, not ground): a plane inside the board is not UNDER the pad,
                   the pin needs a via site (power-pin-no-plane: the net has no plane or pour at all, `escapeplan.plane_nets`)
  passive-near-pair  a pad of a two-pad passive whose net is not a plane net, within `near_mm` (default 2.0) of a controlled
                   pair's pad or of the straight corridor between the pair's pads (pair / RF / clock nets): the copper that
                   routes first around it walls it in
Per pin: the nearest legal via site (pocket.Field: pad pocket at design clearance, a through via that fits on every layer,
outside every pad, clear of the reservations already made) with the stub lane to it and a one-track EXIT lane of `lane_mm` (1.5)
on some layer from the site.  `plan` returns reservations and the pins that could not be reserved (what crowds them: the walls
of the pocket).  The order of the pins must not decide: a pin that finds no site while a neighbour's reservation is in the way gets
one when that neighbour can take another (`_make_room`).  A pin of a two-pad part with no site at all leaves by the via of a pad of
its net close by, when a free lane on its own layer leads there (`_beside`).  Findings: PLACE_ESCAPE_UNRESERVED (FAIL) in route-ready.  `claim_text` writes each reservation as locked
stub + via copper (the fan-out stage), so no later routing can consume it.  The map keeps them under `escapes`.

    [escape]
    near_mm = 2.0   lane_mm = 1.5   window_mm = 4.0   radius_mm = 2.5   enabled = true   power_pins = true"""
import math
import os
import uuid
from collections import defaultdict

import numpy as np

from . import closure as CL
from . import escapeplan as EP
from . import netclass as NC
from . import pairgeo as G
from . import pocket as PK
from . import routerules as RR

CONTROLLED = ("pair", "rf", "clock")
SHARE_MM = 1.2      # two pins of one net on one part may leave by one via this close (as the fan-out solver links them)


def params(cons):
    e = dict((cons or {}).get("escape") or {})
    return {"enabled": e.get("enabled", True) is not False, "near": float(e.get("near_mm", 2.0)), "power": e.get("power_pins", True) is not False, "lane": float(e.get("lane_mm", 1.5)),
            "window": float(e.get("window_mm", 4.0)), "radius": float(e.get("radius_mm", 2.5)),
            "own_gap": None if e.get("via_pad_gap_mm") is None else float(e["via_pad_gap_mm"])}


def _corridors(B, cls):
    """[(a, b, net)] straight lines between the pads of every controlled pair / RF / clock net (its planned corridor).  A net that is laid already
    (copper at every pad) has its tracks for a corridor: the straight line between its pads crosses parts it never comes near."""
    out = []
    pads = NC.net_pads(B)
    segs, vias = _by_net(B["segs"]), _by_net(B["vias"])
    for n, info in cls.items():
        if info.get("class") in CONTROLLED:
            ps = pads.get(n, [])
            if segs[n] and all(_attached(segs[n], vias[n], p) for p in ps):
                out += [(tuple(s["a"]), tuple(s["b"]), n) for s in segs[n]]
                continue
            for i in range(len(ps) - 1):
                out.append(((ps[i]["x"], ps[i]["y"]), (ps[i + 1]["x"], ps[i + 1]["y"]), n))
    return out


def _by_net(items):
    out = defaultdict(list)
    for x in items:
        out[x["net"]].append(x)
    return out


def _attached(segs, vias, p):
    """`segs`, `vias`: the copper of the pad's net."""
    return any(s["layer"] in p["layers"] and any(CL.RC._in_pad(p, e[0], e[1], 0.02) for e in (s["a"], s["b"])) for s in segs) or any(
        CL.RC._in_pad(p, v["x"], v["y"], 0.02) for v in vias)


def needy(B, cons, spec, cls=None):
    """[{ref, pin, net, why, pad}] pins that must own an escape."""
    cls = cls or NC.classify(B, cons, spec)
    pr = EP.plan_params(cons)
    pn = EP.plane_nets(B, cons, cls, pr)
    pw = set((cons or {}).get("power") or {})
    corr = _corridors(B, cls)
    ep = params(cons)
    segs, vias = _by_net(B["segs"]), _by_net(B["vias"])
    out = []
    for ref, part in B["parts"].items():
        if EP.is_mech(ref) or part["tht"] or part["n_pads"] == 0:
            continue
        for p in part["pads"]:
            n = p["net"]
            if not n or p.get("np") or NC.is_ground(n) or _attached(segs[n], vias[n], p):
                continue
            info = cls.get(n) or {}
            why = None
            if (info.get("class") == "rail" or n in pw) and ep["power"]:           # a plane under the board is not UNDER the pad: a via site is needed
                why = "power-pin" + ("" if n in pn else "-no-plane")
            elif n in pn:
                continue
            elif part["n_pads"] == 2 and info.get("class") not in CONTROLLED and corr:
                for a, b, cn in corr:
                    if cn != n and CL.RD._seg_dist(p["x"], p["y"], a[0], a[1], b[0], b[1]) - p["min"] / 2 <= ep["near"]:
                        why = f"passive-near-pair {cn}"
                        break
            if why:
                out.append({"ref": ref, "pin": p["num"], "net": n, "why": why, "pad": p})
    return out


def _rim(p, n=8):
    """points on the edge of a pad (rotated rectangle or circle)."""
    rad = math.radians(p.get("angle") or 0.0)
    c, s, w, h = math.cos(rad), math.sin(rad), p["w"] / 2, p["h"] / 2
    if p.get("shape") == "circle":
        loc = [(w * math.cos(k * math.pi / n), w * math.sin(k * math.pi / n)) for k in range(2 * n)]
    else:
        u = [2 * k / n - 1 for k in range(n + 1)]
        loc = [(w * t, h * e) for t in u for e in (-1, 1)] + [(w * e, h * t) for t in u for e in (-1, 1)]
    return [(p["x"] + x * c - y * s, p["y"] + x * s + y * c) for x, y in loc]


def _touch(a, b):
    return any(CL.RC._in_pad(b, x, y, 0.005) for x, y in _rim(a)) or any(CL.RC._in_pad(a, x, y, 0.005) for x, y in _rim(b))


def _one_copper(part, pad):
    """the pads of `part` that are one piece of copper with `pad`: same net, one layer in common, edges that touch (a tab drawn as several pads)."""
    out, todo = [pad], [pad]
    while todo:
        a = todo.pop()
        for b in part["pads"]:
            if b["net"] == pad["net"] and all(b is not q for q in out) and set(a["layers"]) & set(b["layers"]) and _touch(a, b):
                out.append(b)
                todo.append(b)
    return out


def plan(B, cons, spec, cls=None, log=lambda m: None, h2h=0.0, snv="hole"):
    """-> {reserved: [...], unreserved: [{ref, pin, net, why, crowd}], needy: n}.  `h2h` = the board's hole-to-hole rule (wall to wall):
    two reserved vias of ONE net are still two drilled holes, so their sites keep drill + h2h centre to centre."""
    from . import forbid as FB
    B = FB.augment(B, FB.windows(cons))                 # B7: a stripped mask window stays forbidden to foreign vias
    cls = cls or NC.classify(B, cons, spec)
    ep = params(cons)
    R = RR.rules(cons, None, B=B)
    R["track"] = float(max(R["track"], B["track"]))
    R["clearance"] = float(max(R["clearance"], B["clearance"]))
    P = dict(CL._params(cons), window=ep["window"], radius=ep["radius"])
    ctx = CL.Ctx(B, cons, spec, R, P)
    tw, vd, step = R["track"], R["via"], P["step"]
    corr = _corridors(B, cls)
    todo = needy(B, cons, spec, cls)
    # most crowded first: fewest free pad-side cells would be ideal; the ratsnest-short ones are rarely stuck, so order by corridor distance
    todo.sort(key=lambda t: (min((CL.RD._seg_dist(t["pad"]["x"], t["pad"]["y"], a[0], a[1], b[0], b[1]) for a, b, _n in corr), default=99), t["ref"], t["pin"]))
    res, bad = [], []
    pack = PK.NP.Pack(B) if todo and PK.NP.lib() else None

    def reserve(t, res):
        """the reservation of pin `t` beside those of `res` -> (reservation | None, the field that was searched)."""
        pad, net = t["pad"], t["net"]
        half = max(pad["ex"], pad["ey"])                    # sites are searched around the pad's edge: the middle of a power tab is all pad
        win = max(ep["window"], half + ep["radius"] + ep["lane"])
        F = PK.Field(B, (pad["x"], pad["y"]), win, step, own={net}, clearance=R["clearance"], pack=pack)
        hpitch = R["drill"] + max(R.get("hole_to_hole", 0.0), h2h)
        if snv == "freerouting":                        # Freerouting keeps its via clearance between same-net vias too
            hpitch = max(hpitch, vd + R["clearance"])
        hole_block = np.zeros((F.ny, F.nx), bool)
        for v in B["vias"]:                             # a via of the net already on the board (a breakout via): same hole pitch, and no site inside its copper
            if v["net"] == net and abs(v["x"] - pad["x"]) < win + 1 and abs(v["y"] - pad["y"]) < win + 1:
                hole_block |= np.hypot(F.X - v["x"], F.Y - v["y"]) < max(hpitch, v["d"] / 2 + 0.01) - 1e-6
        for r in res:
            if r["net"] == net and hpitch > 0 and abs(r["site"][0] - pad["x"]) < win + 1 and abs(r["site"][1] - pad["y"]) < win + 1:
                hole_block |= np.hypot(F.X - r["site"][0], F.Y - r["site"][1]) < hpitch - 1e-6
            if r["net"] != net and abs(r["site"][0] - pad["x"]) < win + 1 and abs(r["site"][1] - pad["y"]) < win + 1:
                F.block_via(r["site"][0], r["site"][1], vd, r["net"])
                pts = [r["pad_xy"]] + r["lane"]
                for a, b in zip(pts, pts[1:]):
                    F.block_seg(a, b, tw, r["layer"], r["net"])
                F.block_seg(r["site"], r["exit"][1], tw, r["exit_layer"], r["net"])
        pl = sorted(pad["layers"], key=F.copper.index)
        seeds = F.shape_mask(pad)
        gap = F.clr if ep["own_gap"] is None else ep["own_gap"]     # the gap to the net's own pads the fan-out stage uses
        ok = F.via_ok(vd) & ~F.shape_mask(pad, vd / 2 + gap) & ~CL._own_pad_zone(ctx, F, net, vd / 2 + gap)
        ok &= F.shape_mask(pad, ep["radius"]) if half > ep["radius"] / 2 else np.hypot(F.X - pad["x"], F.Y - pad["y"]) <= ep["radius"]
        if R.get("via_in_pad"):                             # filled and capped holes: the pin's own pad is a site, as in the fan-out and the router
            ok |= F.via_ok(vd) & F.shape_mask(pad, -(R["drill"] / 2 + R["pad_web"]))
        ok &= ~hole_block
        best = None
        for r in res:                                      # a via already reserved for this net on the same part serves the pin too
            if r["net"] != net or r["ref"] != t["ref"] or r.get("shared"):
                continue
            j, i = int(round((r["site"][1] - F.Y[0, 0]) / step)), int(round((r["site"][0] - F.X[0, 0]) / step))
            if 0 <= j < F.ny and 0 <= i < F.nx and math.hypot(r["site"][0] - pad["x"], r["site"][1] - pad["y"]) <= SHARE_MM and r["layer"] in pl:
                d = PK.dist(F.free(r["layer"], tw) | seeds, seeds, step, limit=SHARE_MM + step)
                if d[j, i] <= SHARE_MM:
                    return {**r, "ref": t["ref"], "pin": t["pin"], "why": t["why"], "shared": r["pin"], "mm": round(float(d[j, i]), 2),
                            "pad_xy": [round(float(pad["x"]), 3), round(float(pad["y"]), 3)],
                            "lane": _backtrack(F, d, j, i, step)[:-1] + [r["site"]]}, F
        for l in pl:
            d = PK.dist(F.free(l, tw) | seeds, seeds, step)
            cand = ok & (d < PK.INF / 2)
            if not cand.any():
                continue
            cost = np.where(cand, d, PK.INF)
            for _ in range(8):                                   # nearest few sites: the first with an exit lane wins
                j, i = np.unravel_index(int(np.argmin(cost)), cost.shape)
                if cost[j, i] >= PK.INF / 2:
                    break
                cost[max(0, j - 4):j + 5, max(0, i - 4):i + 5] = PK.INF
                ex = _exit(F, j, i, l, tw, step, ep["lane"])
                if ex:
                    best = (float(d[j, i]), l, j, i, d, ex)
                    break
            if best:
                break
        if not best:
            return None, F
        dl, l, j, i, d, ex = best
        lane = _backtrack(F, d, j, i, step)
        x, y = F.xy(j, i)
        return {"ref": t["ref"], "pin": t["pin"], "net": net, "why": t["why"], "layer": l, "pad_xy": [round(float(pad["x"]), 3), round(float(pad["y"]), 3)],
                "site": [round(float(x), 3), round(float(y), 3)], "lane": lane, "width": tw, "via": vd, "mm": round(dl, 2),
                "exit_layer": ex[0], "exit": [[round(float(x), 3), round(float(y), 3)], [float(v) for v in ex[1]]]}, F

    owner = {}                                              # id(reservation) -> its pin
    stuck = []
    for t in todo:
        got, _F = reserve(t, res)
        if got:
            owner[id(got)] = t
            res.append(got)
        else:
            stuck.append(t)
    for t in stuck:
        if _make_room(t, res, owner, reserve, ep["radius"]):
            continue
        pad, net = t["pad"], t["net"]
        got, F = reserve(t, res)                            # a neighbour that moved for another pin may have left room here
        if got:
            owner[id(got)] = t
            res.append(got)
            continue
        piece = _one_copper(B["parts"][t["ref"]], pad)      # one piece of copper needs one way out, not one per pad drawn on it
        if len(piece) > 1 and any(owner[id(r)]["pad"] is q for r in res if r["ref"] == t["ref"] for q in piece):
            continue
        got = None
        if B["parts"][t["ref"]]["n_pads"] == 2:
            got = _beside(t, F, [(r, owner[id(r)]["pad"]) for r in res if r["net"] == net and not r.get("shared")] + _laid(B, t, tw, vd, 2 * ep["radius"]), tw, ep["radius"], step)
        if got:                                             # a capacitor or resistor beside another part of its net leaves by the via of that part
            owner[id(got)] = t
            res.append(got)
            continue
        pocket = CL.analyse_pad(ctx, F, pad, net, {l: np.zeros((F.ny, F.nx), bool) for l in F.copper}, ([], [], []))
        crowd = ", ".join(f"{w['net'] or w['kind']}({w['class']}) {w['mm']} mm" for w in pocket["walls"][:4]) or \
            f"no via site within {ep['radius']} mm that fits on every layer"
        bad.append({"ref": t["ref"], "pin": t["pin"], "net": net, "why": t["why"], "crowd": crowd})
    return {"reserved": res, "unreserved": bad, "needy": len(todo)}


def _laid(B, t, tw, vd, reach):
    """[(what a reservation would hold, pad)] of the pads of `t`'s net near by, on other parts, whose via is on the board already."""
    pad, net, out = t["pad"], t["net"], []
    vias, segs = [v for v in B["vias"] if v["net"] == net], [s for s in B["segs"] if s["net"] == net]
    for ref, part in B["parts"].items():
        for p in part["pads"] if vias and ref != t["ref"] and not part["tht"] else ():
            if p["net"] != net or math.hypot(p["x"] - pad["x"], p["y"] - pad["y"]) > reach + max(p["ex"], p["ey"]) + max(pad["ex"], pad["ey"]) or not _attached(segs, vias, p):
                continue
            v = min(vias, key=lambda v: math.hypot(v["x"] - p["x"], v["y"] - p["y"]))
            at = [round(float(v["x"]), 3), round(float(v["y"]), 3)]
            out += [({"ref": ref, "pin": p["num"], "net": net, "layer": l, "pad_xy": [round(float(p["x"]), 3), round(float(p["y"]), 3)], "site": at, "width": tw, "via": vd,
                      "exit_layer": l, "exit": [at, at]}, p) for l in p["layers"]]
    return out


def _beside(t, F, others, tw, radius, step):
    """pin `t` has no via site: the nearest pad of `others` [(reservation, its pad)] that a free lane on one layer reaches within `radius` (edge to
    edge) -> the shared reservation | None.  Copper and the reservations of other nets are in `F` already."""
    pad, best = t["pad"], None
    seeds = F.shape_mask(pad)
    for l in pad["layers"]:
        goals = [(r, F.shape_mask(p)) for r, p in others if l in p["layers"] and r["layer"] == l]
        if not goals:
            continue
        free = F.free(l, tw) | seeds
        for _r, m in goals:
            free |= m
        d = PK.dist(free, seeds, step, limit=radius + step)
        for r, m in goals:
            at = np.where(m, d, PK.INF)
            j, i = np.unravel_index(int(np.argmin(at)), at.shape)
            if at[j, i] <= radius and (best is None or at[j, i] < best[0]):
                best = (float(at[j, i]), r, l, _backtrack(F, d, j, i, step))
    if not best:
        return None
    mm, r, l, lane = best
    return {**r, "ref": t["ref"], "pin": t["pin"], "why": t["why"], "shared": f"{r['ref']}.{r['pin']}", "mm": round(mm, 2), "layer": l,
            "pad_xy": [round(float(pad["x"]), 3), round(float(pad["y"]), 3)], "lane": lane + [r["pad_xy"]]}


def _make_room(t, res, owner, reserve, radius):
    """pin `t` found no site beside the reservations `res`: let one neighbour, then the nearest two, three, ... of them, give way and
    take the next best site (a neighbour's next site may be held by its own neighbour; taking all out at once can end in a worse order).
    `res` changes only when every pin concerned owns a reservation afterwards."""
    pad = t["pad"]
    reach = 2 * radius + max(pad["ex"], pad["ey"])          # a site further away cannot touch a site or a lane of this pin
    away = lambda r: math.hypot(r["site"][0] - pad["x"], r["site"][1] - pad["y"])
    near = sorted((r for r in res if away(r) <= reach), key=away)
    if not near or not reserve(t, [r for r in res if all(r is not q for q in near)])[0]:
        return False                                        # copper is in the way, not a reservation
    via = lambda r: (r["net"], tuple(r["site"]))            # pins that share a via give way together, its owner first
    group = {via(r): sorted((q for q in res if via(q) == via(r)), key=lambda q: bool(q.get("shared"))) for r in near}
    outs = list(group.values())
    for out in outs + [[r for g in outs[:k] for r in g] for k in range(2, len(outs) + 1)]:
        rest = [r for r in res if all(r is not q for q in out)]
        new = []
        for who in [t] + [owner[id(r)] for r in out]:
            got, _F = reserve(who, rest + [g for g, _w in new])
            if not got:
                break
            new.append((got, who))
        else:
            for got, who in new:
                owner[id(got)] = who
            res[:] = rest + [g for g, _w in new]
            return True
    return False


def _exit(F, j, i, via_layer, tw, step, lane):
    """a one-track lane of `lane` mm leaving the via site on some layer -> (layer, end point) | None."""
    seed = np.zeros((F.ny, F.nx), bool)
    seed[j, i] = True
    best = None
    for M in F.copper:
        d = PK.dist(F.free(M, tw) | seed, seed, step, limit=lane + 2 * step)
        far = np.where((d < PK.INF / 2) & (d <= lane + step), d, -1)
        jj, ii = np.unravel_index(int(np.argmax(far)), far.shape)
        if far[jj, ii] >= lane - 2 * step:
            x, y = F.xy(jj, ii)
            # a straight lane: the end point must be visible along the segment (free cells all the way)
            n = max(2, int(math.hypot(jj - j, ii - i)))
            if all(F.free(M, tw)[int(round(j + (jj - j) * k / n)), int(round(i + (ii - i) * k / n))] for k in range(n + 1)):
                return (M, [round(float(x), 3), round(float(y), 3)])
        if far[jj, ii] > 0 and (best is None or far[jj, ii] > best[0]):
            best = (far[jj, ii], M)
    return None


def _backtrack(F, d, j, i, step):
    pts = [F.xy(j, i)]
    while d[j, i] > step * 0.5:
        nb = [(d[j + dj, i + di], j + dj, i + di) for dj in (-1, 0, 1) for di in (-1, 0, 1) if (dj or di)
              and 0 <= j + dj < d.shape[0] and 0 <= i + di < d.shape[1]]
        v, j2, i2 = min(nb)
        if v >= d[j, i]:
            break
        j, i = j2, i2
        pts.append(F.xy(j, i))
    pts = pts[::-1]
    out = [pts[0]]
    for k in range(1, len(pts) - 1):                      # keep corners only
        a, b, c = out[-1], pts[k], pts[k + 1]
        if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-6:
            out.append(b)
    out.append(pts[-1])
    return [[round(float(x), 3), round(float(y), 3)] for x, y in out[1:]]


def _start_board(cons):
    """the finished board the run goes on from (`[flow.autoroute] start`) | None.  With `start_layers` its layers carry other names: not used."""
    cfg = ((cons or {}).get("flow") or {}).get("autoroute") or {}
    if not isinstance(cfg, dict) or not cfg.get("start") or cfg.get("start_layers") or not os.path.isfile(cfg["start"]):
        return None
    return CL.RD.load(cfg["start"])


def _way_out(B, items, S, part, pad, net, clr):
    """True when the copper the earlier board `S` has at `pad` still leads out: from the pad along tracks to a via of the net or a pad of
    another part, every piece clear of the foreign copper of `B` (`items` = the copper of B, of S), or no closer to it than it was on `S`:
    the gap here is taken to the square corner of a pad with round corners."""
    def free(gap, *a):
        g = gap(items[0])(*a, net, clr)[0]
        return g >= clr - 1e-3 or g >= gap(items[1])(*a, net, clr)[0] - 1e-3
    segs = [s for s in S["segs"] if s["net"] == net and free(lambda i: i.gap_seg, s["a"], s["b"], s["w"], s["layer"])]
    vias = [v for v in S["vias"] if v["net"] == net and free(lambda i: i.gap_via, v["x"], v["y"], v["d"])]
    others = [q for ref, p in B["parts"].items() if p is not part for q in p["pads"] if q["net"] == net]
    if any(CL.RC._in_pad(pad, v["x"], v["y"], 0.02) for v in vias):
        return True
    todo = [(e, s) for s in segs if s["layer"] in pad["layers"] for e, o in ((s["b"], s["a"]), (s["a"], s["b"])) if CL.RC._in_pad(pad, o[0], o[1], 0.02)]
    seen = set()
    while todo:
        e, s = todo.pop()
        if id(s) in seen:
            continue
        seen.add(id(s))
        if any(math.hypot(e[0] - v["x"], e[1] - v["y"]) <= v["d"] / 2 for v in vias) or any(
                s["layer"] in q["layers"] and CL.RC._in_pad(q, e[0], e[1], 0.02) for q in others):
            return True
        for t in segs:
            if t["layer"] == s["layer"] and id(t) not in seen:
                todo += [(o, t) for c, o in ((t["a"], t["b"]), (t["b"], t["a"])) if math.hypot(c[0] - e[0], c[1] - e[1]) < 0.01]
    return False


def _set_free(B, cons):
    """`B` without the supply vias the router may move (`[flow.autoroute] free_supply_vias`), or None when the option is off or none is there."""
    cfg = ((cons or {}).get("flow") or {}).get("autoroute") or {}
    if not isinstance(cfg, dict) or not cfg.get("free_supply_vias") or not os.path.isfile(B.get("file") or ""):
        return None
    import pcbnew
    from . import sharevias as SV
    b = pcbnew.LoadBoard(B["file"])
    if b is None:                                                                                  # KiCad cannot read it: every via counts
        return None
    at = lambda p: (round(pcbnew.ToMM(p.x), 3), round(pcbnew.ToMM(p.y), 3))                         # noqa: E731
    near = lambda x, y: (round(x, 3), round(y, 3))                                                  # noqa: E731
    vias, stubs = set(), set()
    for v, ts in SV.loose(b, cons):
        vias.add((v.GetNetname(), at(v.GetPosition())))
        stubs |= {(t.GetNetname(), b.GetLayerName(t.GetLayer()), frozenset((at(t.GetStart()), at(t.GetEnd())))) for t in ts}
    if not vias:
        return None
    return dict(B, vias=[v for v in B["vias"] if (v["net"], near(v["x"], v["y"])) not in vias],
                segs=[s for s in B["segs"] if (s["net"], s["layer"], frozenset((near(*s["a"]), near(*s["b"])))) not in stubs])


def findings(B, cons, spec, cls=None):
    """route-ready findings: PLACE_ESCAPE_UNRESERVED (FAIL) per pin that cannot own an escape.  A run that goes on from an earlier board takes its
    ways over: a pin whose way out there is still free needs no second one.  Where the router may move the supply vias of the fan-out, a pin is
    stuck only when it has no way out without them either."""
    if not params(cons)["enabled"]:
        return []
    r = plan(B, cons, spec, cls)
    S = _start_board(cons) if r["unreserved"] else None
    if S:
        items, clr = (G.Items.of_board(B), G.Items.of_board(S)), float(B["clearance"])
        pad = lambda x: next((q for q in B["parts"][x["ref"]]["pads"] if str(q["num"]) == str(x["pin"]) and q["net"] == x["net"]), None)
        r["unreserved"] = [x for x in r["unreserved"] if not (pad(x) and _way_out(B, items, S, B["parts"][x["ref"]], pad(x), x["net"], clr))]
    F = _set_free(B, cons) if r["unreserved"] else None
    if F:
        still = {(x["ref"], str(x["pin"])) for x in plan(F, cons, spec, cls)["unreserved"]}
        r["unreserved"] = [x for x in r["unreserved"] if (x["ref"], str(x["pin"])) in still]
    return [{"level": "FAIL", "code": "PLACE_ESCAPE_UNRESERVED", "refs": [x["ref"]], "value": None, "limit": None, "cls": None,
             "msg": f"{x['ref']}.{x['pin']} ({x['net']}, {x['why']}) has no reservable via site + lane; crowded by {x['crowd']}"}
            for x in r["unreserved"]]


def claim_text(text, reserved):
    """board text with every reservation as locked stub + via copper -> (text, n). The stub is on the pad layer."""
    from . import boardtext as BT
    blks = []
    u = lambda: str(uuid.uuid4())
    for r in reserved:
        pts = [r["pad_xy"]] + r["lane"]
        for a, b in zip(pts, pts[1:]):
            if math.hypot(a[0] - b[0], a[1] - b[1]) > 1e-4:
                blks.append(f'\t(segment\n\t\t(start {a[0]} {a[1]})\n\t\t(end {b[0]} {b[1]})\n\t\t(width {r["width"]})\n'
                            f'\t\t(layer "{r["layer"]}")\n\t\t(net "{r["net"]}")\n\t\t(locked yes)\n\t\t(uuid "{u()}")\n\t)')
        if r.get("shared"):                                # its via is the one of the pin it shares
            continue
        blks.append(f'\t(via\n\t\t(at {r["site"][0]} {r["site"][1]})\n\t\t(size {r["via"]})\n\t\t(drill 0.2)\n\t\t(layers "F.Cu" "B.Cu")\n'
                    f'\t\t(net "{r["net"]}")\n\t\t(locked yes)\n\t\t(uuid "{u()}")\n\t)')
    return BT.append_blocks(text, blks), len(reserved)
