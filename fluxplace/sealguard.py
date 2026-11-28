"""Seal guard: a via a step just placed may not close the way out of a neighbour pin's stub.

ledger 2026-11-28 (W16 HUB_RBIAS, HPL_PRI_N): fan-out put a via one pitch from the next pin's stub end and critroute laid a hop via
the same way; the stub had no way out left, the router reported "boxed in" and close needed the `unseal` rung (33 min for one net).
The same way-out test that rung uses (`gaps._escapes`) runs here right after the vias are placed: a new via that seals a pocket is
shifted (the unseal moves, each probed legal, none may seal another pocket); what no move opens is reported to the caller, which
refuses the copper (critroute) or lists the pin (fan-out).  Board-agnostic: pockets come from the copper model, not from names."""
import math
import shutil
import time

SEAL_GUARD_S = 300.0                             # wall clock for one guard call; pockets not reached are reported, never dropped
SEAL_GUARD_MOVES = 50                            # via moves per call
SEAL_GUARD_ROOM = 0.1                            # room each side of the way out (mm).  Twice what the unseal rung accepts (UNSEAL_KRT_ROOM): later
#                                                  copper narrows a way out; W16 HPL_PRI_N measured on the fan-out board: open at 0.05, shut at 0.1


def _ctr(o):
    return (o.bb[0] + o.bb[2]) / 2, (o.bb[1] + o.bb[3]) / 2


def pockets(M, marks, r):
    """[(net, pt, layer)]: one per surface island (pads and tracks of one layer, no via, no pour) of a net that is still open and
    has copper within `r` mm of a mark of another net; `marks` = [(net, x, y)], the new copper (via centres, track ends).
    pt = the island's track end farthest from its pad, the pad centre when it has no track: where the way-out flood starts (own
    copper is free, so any point of it serves)."""
    import numpy as np
    if not marks:
        return []
    mn, mx, my = np.array([m[0] for m in marks]), np.array([m[1] for m in marks], float), np.array([m[2] for m in marks], float)
    out, seen = [], set()
    for o in M.obs:
        if o.kind not in ("pad", "track") or not o.net or len(o.layers) != 1:
            continue
        d = np.hypot(np.maximum.reduce([o.bb[0] - mx, np.zeros(len(mx)), mx - o.bb[2]]), np.maximum.reduce([o.bb[1] - my, np.zeros(len(my)), my - o.bb[3]]))
        if not ((d <= r) & (mn != o.net)).any():
            continue
        isl, om = M.islands(o.net)
        i = om.get(o.id)
        if len(isl) < 2 or i is None or (o.net, i) in seen:
            continue
        seen.add((o.net, i))
        items = isl[i]["items"]
        pad = next((q for q in items if q.kind == "pad"), None)
        if pad is None or isl[i]["zones"] or any(q.kind == "via" or len(q.layers) != 1 for q in items):
            continue                             # it already leaves the layer (or is poured, or is loose copper): not a pin's surface pocket
        x, y = _ctr(pad)
        ends = [p for q in items if q.kind == "track" and q.g[0] == "seg" for p in (q.g[1], q.g[2])]
        pt = max(ends, key=lambda p: math.hypot(p[0] - x, p[1] - y)) if ends else (x, y)
        out.append((o.net, (round(pt[0], 4), round(pt[1], 4)), next(iter(pad.layers))))
    return out


def guard(prev, cand, cons_path=None, fix=True, M_prev=None, budget_s=SEAL_GUARD_S):
    """Judge the copper `cand` has and `prev` has not, where it added a via.  A pocket (see `pockets`) next to that copper that had
    a way out on `prev` and has none on `cand` is sealed by it; with `fix` the nearest new vias are moved (gaps.unseal_moves,
    first legal move that opens the pocket and seals no other) and `cand` is rewritten in place.
    -> {"new_vias", "checked", "sealed": [...], "moved": [...], "left": [...]}:
    `left` = pockets still sealed (the caller refuses or reports them); every row names net, point, layer."""
    from . import gaps as GP, handroute as HR, routediag as RD
    t0, R, room = time.monotonic(), GP.UNSEAL_R_MM, SEAL_GUARD_ROOM
    key = lambda v: (v["net"], round(v["x"], 3), round(v["y"], 3))
    row = lambda p: {"net": p[0], "at": list(p[1]), "layer": p[2]}
    skey = lambda t: (t["net"], t["layer"], *sorted((tuple(round(c, 3) for c in t["a"]), tuple(round(c, 3) for c in t["b"]))))
    Bp = RD.load(prev)
    old, old_s = {key(v) for v in Bp["vias"]}, {skey(t) for t in Bp["segs"]}
    res = {"new_vias": 0, "checked": 0, "sealed": [], "moved": [], "left": []}
    lays, was, given_up = None, {}, []
    for rnd in range(SEAL_GUARD_MOVES + 1):
        B = RD.load(cand)
        new = [v for v in B["vias"] if key(v) not in old]
        if not new:
            break
        res["new_vias"] = len(new)
        lays = lays or GP.signal_layers(cand)
        M = HR._model(cand, cons_path)
        esc = lambda p, moved=(): GP._escapes(M, p[0], p[1], p[2], lays, extra=room, moved=moved)
        pk = pockets(M, [(v["net"], v["x"], v["y"]) for v in new] +      # the new tracks seal too (a hop's surface run round a stub end)
                     [(t["net"], *e) for t in B["segs"] if skey(t) not in old_s for e in (t["a"], t["b"])], R)
        ok = {p: esc(p) for p in pk}
        bad = [p for p in pk if not ok[p]]
        if bad and M_prev is None:
            M_prev = HR._model(prev, cons_path)
        for p in bad:                            # sealed before these vias existed: not theirs to open
            if p not in was:
                was[p] = GP._escapes(M_prev, p[0], p[1], p[2], lays, extra=room)
        bad = [p for p in bad if was[p]]
        if not rnd:
            res["checked"], res["sealed"] = len(pk), [row(p) for p in bad]
        todo = [p for p in bad if p not in given_up]
        if not fix or not todo or rnd == SEAL_GUARD_MOVES:
            res["left"] = [row(p) for p in bad]
            break
        move = None
        for p in todo:
            if time.monotonic() - t0 > budget_s:
                res["stopped"] = f"time ({budget_s:g} s)"
                break
            d = lambda v: math.hypot(v["x"] - p[1][0], v["y"] - p[1][1])
            cands = sorted(((d(v), v, p[1]) for v in new if v["net"] != p[0] and d(v) < R), key=lambda t: t[0])[:GP.UNSEAL_VIAS]
            near = lambda q, v: math.hypot(q[1][0] - v["x"], q[1][1] - v["y"]) < 2 * R
            move = next(((v, nx, ny) for v, nx, ny in GP.unseal_moves(cands, B["segs"])
                         if GP._via_probe(M, v, nx, ny) and esc(p, [(v, nx, ny)])
                         and all(esc(q, [(v, nx, ny)]) for q in pk if ok[q] and near(q, v))), None)
            if move:
                v, nx, ny = move
                tmp = cand + ".sealguard.kicad_pcb"
                try:
                    GP._sidecars(cand, tmp)
                    GP._move_via(cand, tmp, v["x"], v["y"], nx, ny)
                    shutil.copyfile(tmp, cand)
                finally:
                    GP._clean_board(tmp)
                res["moved"].append({"net": v["net"], "from": [v["x"], v["y"]], "to": [nx, ny], "for": p[0]})
                break
            given_up.append(p)
        if not move:
            res["left"] = [row(p) for p in bad]
            break
    return res


def line(res):
    """One clause for a stage line; '' when the guard had nothing to say."""
    if not (res.get("sealed") or res.get("error")):
        return ""
    if res.get("error"):
        return f"seal guard error: {res['error']}"
    left = ", ".join(f"{x['net']} ({x['at'][0]:g},{x['at'][1]:g})" for x in res["left"][:4])
    return (f"seal guard: {len(res['sealed'])} neighbour stub(s) sealed by new copper, {len(res['moved'])} via(s) shifted"
            + (f", {len(res['left'])} left sealed: {left}" if res["left"] else ""))
