"""The voltage and the currents of a supply net, solved on all of its copper at once.

    solve(board, net, sources, loads, oz) -> {"drop": {ref: mV at its worst pad}, "tracks": [...], "vias": [...], "cut": [refs without copper]}
    rails(board, cons)                    -> {net: the answer above plus source, amps, limit}: every supply of [power] with a source and declared loads

`[[dcdrop]]` follows one path from pad to pad and carries one load on it.  That says too much where copper runs side by side (two
tracks, a track beside an area) and too little where loads share a track.  Here every load draws at the same time and the
current divides by the resistance of the copper: areas and pads as a grid of sheet resistance, tracks as resistors, vias and
plated holes as barrels.  What it leaves out: the way back through the ground, the contact in a solder joint, the heat of the
copper itself (`temp_c` is the temperature it is taken at).

A converter that touches the net only to sense it (its coil is on the net as well) is no source: the coil is.
"""
import math
import os

RHO_20 = 1.72e-5                                    # copper, ohm mm
ALPHA = 0.00393
STEP = 0.15                                         # mm, a cell of an area; larger on a net with much area
CELLS = 120000
FINE = 4                                            # picture points a cell side: what part of a cell is copper
PIECE = 0.2                                         # mm, a track is cut into pieces of this length


def _sources(refs):
    coils = {r for r in refs if r[:1] in ("L", "F") and r[1:2].isdigit() or r[:2] == "FB"}
    return coils or set(refs)


def _picture(polys, x0, y0, nx, ny, step):
    """Share of copper of every cell, (ny, nx), for polygons [(outline, [holes])] in mm."""
    import numpy as np
    from PIL import Image, ImageDraw
    s = FINE / step
    img = Image.new("L", (nx * FINE, ny * FINE), 0)
    for ring, holes in polys:
        one = Image.new("L", img.size, 0) if holes else img
        d = ImageDraw.Draw(one)
        at = lambda r: [((x - x0) * s - 0.5, (y - y0) * s - 0.5) for x, y in r]     # noqa: E731
        d.polygon(at(ring), fill=1)
        for h in holes:
            d.polygon(at(h), fill=0)
        if holes:
            img.paste(1, (0, 0), one.point(lambda v: 255 * v))
    a = np.asarray(img, dtype=float).reshape(ny, FINE, nx, FINE)
    return a.mean(axis=(1, 3))


def _volts(n, u, v, g, held, amps):
    """Voltage of every node by native/spdsolve.rs (NaN: no held node reached); None without a compiler."""
    import subprocess
    import tempfile
    import numpy as np
    from . import supplyplan as SP
    exe = SP.binary(src=os.path.join(os.path.dirname(__file__), "native", "spdsolve.rs"))
    if not exe:
        return None
    with tempfile.TemporaryDirectory(prefix="volts-") as d:
        src, dst = os.path.join(d, "in"), os.path.join(d, "out")
        with open(src, "wb") as f:
            np.array([n, len(g), len(held)], "<u8").tofile(f)
            np.column_stack([u, v]).astype("<u4").tofile(f)
            g.astype("<f8").tofile(f)
            np.array(held, "<u4").tofile(f)
            amps.astype("<f8").tofile(f)
        subprocess.run([exe, src, dst], check=True, capture_output=True)
        return np.fromfile(dst, "<f8")


def solve(board, net, sources, loads, oz, temp_c=20.0, plating_mm=0.02):
    """`board`: a file or a loaded board. `loads`: {ref: A}. `oz`: {layer name: copper weight}."""
    import numpy as np
    import pcbnew
    b = pcbnew.LoadBoard(board) if isinstance(board, str) else board
    mm, code = pcbnew.ToMM, b.FindNet(net).GetNetCode()
    rho = RHO_20 * (1 + ALPHA * (temp_c - 20))
    ids = list(b.GetEnabledLayers().CuStack())
    gs = {i: 0.035 * float(oz.get(b.GetLayerName(i)) or 1.0) / rho for i in ids}         # siemens a square
    ring = lambda c: [(mm(c.CPoint(k).x), mm(c.CPoint(k).y)) for k in range(c.PointCount())]      # noqa: E731
    polys = {i: [] for i in ids}

    def add(i, poly):
        polys[i] += [(ring(poly.Outline(k)), [ring(poly.Hole(k, h)) for h in range(poly.HoleCount(k))]) for k in range(poly.OutlineCount())]
    for z in b.Zones():
        if z.GetNetCode() == code and not z.GetIsRuleArea():
            for i in ids:
                if z.IsOnLayer(i):
                    add(i, z.GetFilledPolysList(i))
    pads = [(f.GetReference(), p) for f in b.GetFootprints() for p in f.Pads() if p.GetNetCode() == code]
    for _r, p in pads:
        for i in ids:
            if p.IsOnLayer(i):
                add(i, p.GetEffectivePolygon(i, pcbnew.ERROR_INSIDE))
    tracks = [t for t in b.GetTracks() if t.GetNetCode() == code]
    pts = [q for i in ids for r, _h in polys[i] for q in r] + [(mm(q.x), mm(q.y)) for t in tracks for q in (t.GetStart(), t.GetEnd())]
    size = sum(abs(sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(r, r[1:] + r[:1]))) / 2 for i in ids for r, _h in polys[i])
    step = max(STEP, math.sqrt(size / CELLS))
    x0, y0 = min(x for x, _ in pts) - 2 * step, min(y for _, y in pts) - 2 * step
    nx, ny = (int((max(v[k] for v in pts) - o) / step) + 4 for k, o in ((0, x0), (1, y0)))
    U, V, G, n = [], [], [], 0

    def join(u, v, g):
        U.append(np.atleast_1d(u)); V.append(np.atleast_1d(v)); G.append(np.broadcast_to(np.asarray(g, float), np.atleast_1d(u).shape))    # noqa: E702
    cell = {}
    for i in ids:
        if not polys[i]:
            continue
        c = _picture(polys[i], x0, y0, nx, ny, step)
        idx = np.full(c.shape, -1)
        on = c > 0.1
        idx[on] = np.arange(n, n + on.sum())
        n += int(on.sum())
        cell[i] = idx
        for p, q, cp, cq in ((idx[:, :-1], idx[:, 1:], c[:, :-1], c[:, 1:]), (idx[:-1], idx[1:], c[:-1], c[1:])):
            both = (p >= 0) & (q >= 0)
            join(p[both], q[both], gs[i] * 2 * cp[both] * cq[both] / (cp[both] + cq[both]))
    grid = lambda i, x, y: int(cell[i][int((y - y0) / step), int((x - x0) / step)]) if i in cell else -1       # noqa: E731
    spots, lines = {i: [] for i in ids}, []                                   # layer -> (x, y, node, half width, line)
    for t in tracks:
        if t.GetClass() == "PCB_VIA":
            continue
        i, w = t.GetLayer(), mm(t.GetWidth())
        path = [(mm(t.GetStart().x), mm(t.GetStart().y)), (mm(t.GetEnd().x), mm(t.GetEnd().y))]
        if t.GetClass() == "PCB_ARC":
            path.insert(1, (mm(t.GetMid().x), mm(t.GetMid().y)))
        line, own, first = len(lines), [], n
        for (xa, ya), (xb, yb) in zip(path, path[1:]):
            k = max(1, math.ceil(math.hypot(xb - xa, yb - ya) / PIECE))
            own += [(xa + (xb - xa) * j / k, ya + (yb - ya) * j / k) for j in range(0 if not own else 1, k + 1)]
        nodes = list(range(n, n + len(own)))
        n += len(own)
        g = [gs[i] * w / max(1e-4, math.dist(p, q)) for p, q in zip(own, own[1:])]
        join(nodes[:-1], nodes[1:], g)
        for (x, y), u in zip(own, nodes):
            spots[i].append((x, y, u, w / 2, line))
            if (v := grid(i, x, y)) >= 0:
                join(u, v, gs[i] * 4)
        lines.append({"layer": b.GetLayerName(i), "w": w, "mm": sum(math.dist(p, q) for p, q in zip(own, own[1:])), "at": own[len(own) // 2],
                      "first": first, "g": g, "ends": (own[0], own[-1])})
    near = {i: {} for i in ids}
    for i, v in spots.items():
        for s in v:
            near[i].setdefault((int(s[0]), int(s[1])), []).append(s)

    def touch(i, x, y, u, reach, line=None):
        for sx, sy, su, half, sl in (s for p in range(int(x) - 1, int(x) + 2) for q in range(int(y) - 1, int(y) + 2) for s in near[i].get((p, q), ())):
            d = math.hypot(sx - x, sy - y)
            if sl != line and d <= max(reach, half, PIECE / 2) + 0.01:
                join(u, su, gs[i] * 2 * max(half, 0.05) / max(d, 0.02))
    for i, v in spots.items():
        for k, line in ((s, s[4]) for s in v):
            if k[:2] in lines[line]["ends"]:
                touch(i, k[0], k[1], k[2], k[3], line)
    level, depth = {i: k for k, i in enumerate(ids)}, mm(b.GetDesignSettings().GetBoardThickness()) / max(1, len(ids) - 1)
    barrels = [(t.GetPosition(), t.GetDrillValue(), t.GetWidth(ids[0] if t.IsOnLayer(ids[0]) else t.TopLayer()) / 2, t) for t in tracks if t.GetClass() == "PCB_VIA"]
    barrels += [(p.GetPosition(), p.GetDrillSize().x, min(p.GetSize().x, p.GetSize().y) / 2, p) for _r, p in pads if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH]
    holes = []
    for at, drill, half, item in barrels:
        x, y, on = mm(at.x), mm(at.y), [i for i in ids if item.IsOnLayer(i)]
        nodes = list(range(n, n + len(on)))
        n += len(on)
        g = [math.pi * mm(drill) * plating_mm / (rho * depth * (level[q] - level[p])) for p, q in zip(on, on[1:])]
        if g:
            join(nodes[:-1], nodes[1:], g)
        holes.append({"at": (x, y), "drill": mm(drill), "first": nodes[0], "g": g, "pin": item.GetClass() == "PAD"})
        for i, u in zip(on, nodes):
            r = mm(half)
            for dx, dy in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r)):
                if (v := grid(i, x + dx * 0.9, y + dy * 0.9)) >= 0:
                    join(u, v, gs[i] * 2)
            touch(i, x, y, u, r)
    at_pad = {}
    for r, p in pads:
        i = next(i for i in ids if p.IsOnLayer(i))
        u = grid(i, mm(p.GetPosition().x), mm(p.GetPosition().y))
        if u >= 0:
            at_pad.setdefault(r, []).append((p, u))
    u, v, g = (np.concatenate(a) for a in (U, V, G))
    root = [k for r in sources for _p, k in at_pad.get(r, [])]
    if not root:
        return None
    E = _volts(n, u, v, g, root, np.zeros(n))
    if E is None:
        return None
    live = ~np.isnan(E)
    I, cut = np.zeros(n), []                                                                       # noqa: E741
    for r, a in loads.items():
        ps = [k for _p, k in at_pad.get(r, [])]
        good = [k for k in ps if live[k]]
        if len(good) < len(ps) or not ps:
            cut.append(r)
        for k in good:
            I[k] += a / len(good)
    E = _volts(n, u, v, g, root, I)
    if np.isnan(E[root[0]]):
        raise RuntimeError(f"{net}: the voltages did not settle")
    E = np.nan_to_num(E)
    drop = {r: 1000 * max(float(E[k]) for _p, k in at_pad[r]) for r in loads if r in at_pad and r not in cut}

    def amps(o):
        return max([0.0] + [abs(float(E[o["first"] + k] - E[o["first"] + k + 1])) * q for k, q in enumerate(o["g"])])
    return {"drop": drop, "cut": sorted(cut), "nodes": n,
            "tracks": sorted(({"layer": t["layer"], "w": t["w"], "mm": t["mm"], "at": t["at"], "ends": t["ends"], "amps": amps(t)} for t in lines), key=lambda t: -t["amps"] / t["w"]),
            "vias": sorted(({"at": h["at"], "drill": h["drill"], "pin": h["pin"], "amps": amps(h)} for h in holes), key=lambda h: -h["amps"] / h["drill"])}


def _one(args):
    """One net in a process of its own (KiCad's board object cannot be shared)."""
    board, net, src, loads, oz, temp_c, plating = args
    return net, solve(board, net, src, loads, oz, temp_c, plating)


def rails(board, cons, temp_c=20.0, nets=None, jobs=4):
    """Every supply of `[power]`, whatever its current, with all its declared loads at once."""
    import copy
    from . import power as PW, supplyplan as SP
    c = copy.deepcopy(cons)
    c.setdefault("flow", {}).setdefault("autoroute", {})["supply_from_a"] = 1e-6
    for r in c.get("power", {}).values():
        r["pour"] = True
    rows, _notes, _said = SP._terminals(board, c)
    word = {w: n for n, w in SP.board_words(board, c.get("power", {})).items()}
    oz = {r.get("name"): r.get("weight_oz") for r in SP._copper_rows(cons)}
    ends = {}
    for w in (r.split() for r in rows if r.split()[0] in ("SRC", "LOAD") and "@" not in r):
        e = ends.setdefault(word.get(w[1], w[1]), {"src": set(), "loads": {}, "unknown": []})
        if w[0] == "SRC":
            e["src"].add(w[2])
        elif w[3] == "?":
            e["unknown"].append(w[2])
        else:
            e["loads"][w[2]] = float(w[3])
    todo = [(board, net, sorted(_sources(e["src"])), {r: a for r, a in e["loads"].items() if r not in e["src"]}, oz, temp_c, PW._plating_um() / 1000.0)
            for net, e in ends.items() if (not nets or net in nets) and e["src"] and any(e["loads"].values())]
    todo.sort(key=lambda t: -sum(t[3].values()))
    if len(todo) > 1 and jobs > 1:
        import multiprocessing as MP
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(min(jobs, len(todo)), MP.get_context("spawn")) as pool:
            got = list(pool.map(_one, todo))
    else:
        got = [_one(t) for t in todo]
    by = {t[1]: t for t in todo}
    return {net: dict(g, source=by[net][2], amps=sum(by[net][3].values()), unknown=ends[net]["unknown"]) for net, g in got if g}


_SOLVED = {}


def tried(board, cons):
    """-> (rails() of a board file, why it could not be solved: "" when it was).  Kept for as long as the file and the supply rows
    stay the same.  numpy, scipy, Pillow and a Rust compiler are optional: without them the caller goes on with what it has."""
    if not (isinstance(board, str) and os.path.exists(board) and (cons or {}).get("power")):
        return {}, ""
    key = (os.path.abspath(board), os.stat(board).st_mtime_ns, repr(cons.get("power")), repr(cons.get("dcdrop")), repr(cons.get("stackup")))
    if key not in _SOLVED:
        _SOLVED.clear()
        try:
            _SOLVED[key] = rails(board, cons), ""
        except Exception as e:                                         # noqa: BLE001 - whatever it is, it is said and not taken for a pass
            _SOLVED[key] = {}, f"{type(e).__name__}: {e}"[:200]
    return _SOLVED[key]


def solved(board, cons):
    """rails() of a board file; {} when it cannot be solved."""
    return tried(board, cons)[0]


def settle(findings, board, cons):
    """The review's POWER_WIDTH and POWER_VIAS rows of every net that could be solved, judged by the solved currents: gone when no
    track and no via is over (one INFO row says so), else the places that are.  Other rows stay.
    A net with a load whose current nobody declared keeps its rows: what it draws is not in the solved currents.  Both ways judge
    tracks and vias; neither judges a neck of a filled area by its width, the row says so."""
    from . import power as PW, supplyplan as SP
    mine = lambda f, nets: f["code"] in ("POWER_WIDTH", "POWER_VIAS") and f["level"] == "FAIL" and f.get("refs") and f["refs"][0] in nets       # noqa: E731
    ask = {f["refs"][0] for f in findings if f["code"] in ("POWER_WIDTH", "POWER_VIAS") and f["level"] == "FAIL" and f.get("refs")}
    res, why = tried(board, cons) if ask else ({}, "")
    if why:
        return [dict(f, msg=f"{f['msg']}; not solved: {why}") if mine(f, ask) else f for f in findings]
    got = {n: r for n, r in res.items() if n in ask and not r["cut"]}
    if not got:
        return findings
    oz = {r.get("name"): r.get("weight_oz") for r in SP._copper_rows(cons)}
    out = [f for f in findings if not mine(f, got)]
    for net, r in sorted(got.items()):
        hard = PW.hard_rise_c(cons)
        ts, vs = overloads(r, oz, hard[0]) if hard and hard[0] > PW.DEFAULT_RISE_C else overloads(r, oz, PW.DEFAULT_RISE_C)
        said = f"{net}: {r['amps']:.2f} A solved on all of its copper, worst drop {max(r['drop'].values(), default=0.0):.0f} mV"
        rows = []
        if ts:
            where = "; ".join(f"{t['layer']} {t['w']:.2f} mm at {t['at'][0]:.1f}, {t['at'][1]:.1f} carries {t['amps']:.2f} A, needs {t['need']:.2f}" for t in ts[:4])
            rows.append({"level": "FAIL", "code": "POWER_WIDTH", "refs": [net], "value": round(sum(t["mm"] * (1 - t["w"] / t["need"]) for t in ts), 3),
                         "msg": f"{said}; {len(ts)} track(s) too narrow: {where}"})
        if vs:
            where = "; ".join(f"{v['at'][0]:.1f}, {v['at'][1]:.1f} {v['amps']:.2f} of {v['limit']:.2f} A" for v in vs[:4])
            rows.append({"level": "FAIL", "code": "POWER_VIAS", "refs": [net], "value": len(vs), "msg": f"{said}; {len(vs)} via(s) over: {where}"})
        if r["unknown"]:
            blank = f"the current of {', '.join(r['unknown'])} is not declared: state it in [[dcdrop]] (current_a) or [power], then the solved currents judge this net"
            stay = [f for f in findings if mine(f, {net})]
            out += [dict(f, msg=f"{f['msg']}; {blank}") for f in stay]
            out += [dict(x, msg=f"{x['msg']}; {blank}") for x in rows if x["code"] not in {f["code"] for f in stay}]
            if not stay and not rows:
                out.append({"level": "INFO", "code": "POWER_SOLVED", "refs": [net], "msg": f"{said}; {blank}"})
            continue
        out += rows
        if not rows:
            out.append({"level": "INFO", "code": "POWER_SOLVED", "refs": [net],
                        "msg": f"{said}; every track and via within its current (a neck of a filled area counts in the drop, its width is not judged)"})
            warm = overloads(r, oz, PW.DEFAULT_RISE_C)
            if any(warm):
                out.append({"level": "WARN", "code": "POWER_WIDTH_TARGET", "refs": [net], "value": sum(map(len, warm)),
                            "msg": f"{net}: {len(warm[0])} track(s) and {len(warm[1])} via(s) run warmer than the {PW.DEFAULT_RISE_C:g} C target, all below the limit of {hard[0]:g} C ({hard[1]})"})
    return out


# ------------------------------------------------------------------ the cure
PATCH, PATCH_CLEAR, TWIN_REACH = "fluxplace-carry", 0.2, 3.5             # mm


def overloads(res, oz, rise_c, outer=("F.Cu", "B.Cu")):
    """-> ([track], [via]) of one answer of rails() that carry more than their copper may at `rise_c`.  The
    hole of a part is left out: the pin soldered into it carries the current."""
    from . import power as PW
    need = lambda t: PW.ipc2221_width_mm(t["amps"], rise_c, float(oz.get(t["layer"]) or 1.0), t["layer"] not in outer)      # noqa: E731
    return ([dict(t, need=need(t)) for t in res["tracks"] if t["amps"] > 0.05 and need(t) > t["w"] + 0.005],
            [dict(v, limit=PW.via_current_a(v["drill"], rise_c=rise_c)) for v in res["vias"] if not v["pin"] and v["amps"] > 1.02 * PW.via_current_a(v["drill"], rise_c=rise_c)])


def _boxes(spots, grow):
    """Rectangles round the spots (x0, y0, x1, y1), those that meet made one."""
    out = []
    for x0, y0, x1, y1 in spots:
        q = [x0 - grow, y0 - grow, x1 + grow, y1 + grow]
        while hit := next((r for r in out if r[0] < q[2] and q[0] < r[2] and r[1] < q[3] and q[1] < r[3]), None):
            out.remove(hit)
            q = [min(q[0], hit[0]), min(q[1], hit[1]), max(q[2], hit[2]), max(q[3], hit[3])]
        out.append(q)
    return out


def _twin(b, net, v, clear, filled=False):
    """One more via of `net` beside the overloaded one `v`, where copper of the net lies on two of its layers or more and nothing
    foreign is near; in a solder pad of the net only where the board is ordered with filled vias.  -> whether one was placed"""
    import pcbnew
    mm = pcbnew.FromMM
    at = pcbnew.VECTOR2I(mm(v["at"][0]), mm(v["at"][1]))
    old = next((t for t in b.GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == net and (t.GetPosition() - at).EuclideanNorm() < 2000), None)
    if old is None:
        return False
    ids = list(b.GetEnabledLayers().CuStack())
    apart = max(b.GetDesignSettings().m_HoleToHoleMin, mm(0.25)) + 1000
    wide, code, reach = old.GetWidth(ids[0]), old.GetNetCode(), mm(TWIN_REACH + 1.5)
    near = lambda o: abs(o.GetPosition().x - at.x) < reach + o.GetBoundingBox().GetWidth() and abs(o.GetPosition().y - at.y) < reach + o.GetBoundingBox().GetHeight()    # noqa: E731
    items = [t for t in b.GetTracks() if near(t)] + [p for p in b.GetPads() if near(p)]
    areas = [z for z in b.Zones() if not z.GetIsRuleArea() and z.GetNetCode() == code]
    barred = [z for z in b.Zones() if z.GetIsRuleArea() and z.GetDoNotAllowVias()]
    barred += [z for f in b.GetFootprints() for z in f.Zones() if z.GetIsRuleArea() and z.GetDoNotAllowVias()]
    edge = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(edge, False)
    rim = [at + pcbnew.VECTOR2I(int(wide * 0.45 * c), int(wide * 0.45 * s)) for c, s in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1))]
    same = {i: [o for z in areas if z.IsOnLayer(i) for f in [z.GetFilledPolysList(i)] for o in (f.Outline(k) for k in range(f.OutlineCount()))
                if any(o.PointInside(p) for p in rim)] for i in ids}                        # the pieces of area the old via stands in
    spots = [(r, pcbnew.VECTOR2I(int(at.x + r * math.cos(k * math.pi / 12)), int(at.y + r * math.sin(k * math.pi / 12))))
             for r in range(old.GetDrillValue() + apart, mm(TWIN_REACH) + 1, mm(0.1)) for k in range(24)]
    for _r, q in spots:
        if sum(any(o.PointInside(q) for o in same[i]) for i in ids) < 2:       # beside the old one, not into a piece that leads nowhere
            continue
        if any(z.Outline().Contains(q) for z in barred) or not edge.Contains(q) or edge.Outline(0).Distance(q, True) < wide // 2 + mm(0.3):
            continue
        disc = pcbnew.SHAPE_CIRCLE(q, wide // 2)
        gap = lambda o: max(clear, o.GetOwnClearance(ids[0]))                                             # noqa: E731
        if any(o.GetNetCode() != code and o.GetEffectiveShape(i).Collide(disc, gap(o)) for o in items for i in ids if o.IsOnLayer(i)):
            continue
        if any(o.HasHole() and (o.GetPosition() - q).EuclideanNorm() < (max(o.GetDrillSize().x, o.GetDrillSize().y) if o.GetClass() == "PAD" else o.GetDrillValue()) // 2
               + old.GetDrillValue() // 2 + apart for o in items if o.GetClass() in ("PAD", "PCB_VIA")):
            continue
        if not filled and any(o.GetClass() == "PAD" and not o.HasHole() and o.GetEffectiveShape(i).Collide(disc, 0) for o in items for i in (ids[0], ids[-1]) if o.IsOnLayer(i)):
            continue                                                     # not into a solder pad: that would have to be filled
        n = pcbnew.PCB_VIA(b)
        n.SetPosition(q); n.SetWidth(wide); n.SetDrill(old.GetDrillValue()); n.SetLayerPair(ids[0], ids[-1]); n.SetNet(old.GetNet())      # noqa: E702
        b.Add(n)
        return True
    return False


def _thicker(b, net, v, clear):
    """The overloaded via `v` drilled wider where it stands (0.05 mm steps, 0.4 mm at most, the ring stays), as far as its current
    asks and the copper round it allows.  -> whether it grew"""
    import pcbnew
    from . import power as PW
    mm = pcbnew.FromMM
    at = pcbnew.VECTOR2I(mm(v["at"][0]), mm(v["at"][1]))
    old = next((t for t in b.GetTracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == net and (t.GetPosition() - at).EuclideanNorm() < 2000), None)
    if old is None:
        return False
    ids = list(b.GetEnabledLayers().CuStack())
    ring, was, best = (old.GetWidth(ids[0]) - old.GetDrillValue()) // 2, old.GetDrillValue(), None
    apart = max(b.GetDesignSettings().m_HoleToHoleMin, mm(0.25)) + 1000
    near = [o for o in [*b.GetTracks(), *b.GetPads()] if o is not old and o.GetNetCode() != old.GetNetCode() and o.GetBoundingBox().Intersects(
        pcbnew.BOX2I(at - pcbnew.VECTOR2I(mm(2), mm(2)), pcbnew.VECTOR2I(mm(4), mm(4))))]
    holes = [(o.GetPosition(), max(o.GetDrillSize().x, o.GetDrillSize().y) if o.GetClass() == "PAD" else o.GetDrillValue())
             for o in [*b.GetTracks(), *b.GetPads()] if o.GetClass() in ("PAD", "PCB_VIA") and o.HasHole() and 2000 < (o.GetPosition() - at).EuclideanNorm() < mm(3)]
    for drill in range(was + mm(0.05), mm(0.4) + 1, mm(0.05)):
        disc = pcbnew.SHAPE_CIRCLE(at, drill // 2 + ring)
        if (any(o.GetEffectiveShape(i).Collide(disc, max(clear, o.GetOwnClearance(ids[0]))) for o in near for i in ids if o.IsOnLayer(i))
                or any((p - at).EuclideanNorm() < (d + drill) // 2 + apart for p, d in holes)):
            break
        best = drill
        if PW.via_current_a(pcbnew.ToMM(drill)) >= v["amps"]:
            break
    if best is None:
        return False
    old.SetDrill(best)
    old.SetWidth(best + 2 * ring)
    return True


def cure(board, cons, out, work, rounds=4, log=print, temp_c=20.0):
    """Give the supplies of a routed board the copper their currents need: an area of the net round every track that carries too
    much, on its own layer, and vias beside every via that does; filled by KiCad and solved again, until nothing is over or a
    round gains nothing.  Tracks and vias of the board stay as they are; the ground planes get no area.
    -> {"before", "after": {net: {"drop", "tracks", "vias"}}, "areas", "vias"}; `out` is written when it is better."""
    import shutil
    import pcbnew
    from . import autoroute as AR, dealbreaker as DB, power as PW, supplyplan as SP
    log = log or (lambda *_a: None)
    filled = DB.filled(cons)
    oz = {r.get("name"): r.get("weight_oz") for r in SP._copper_rows(cons)}
    planes = {n for n, r in (((cons.get("stackup") or {}).get("planes")) or {}).items()} if isinstance((cons.get("stackup") or {}).get("planes"), dict) else set()
    rise = float((((cons.get("flow") or {}).get("autoroute")) or {}).get("rise_c", PW.DEFAULT_RISE_C))
    rec, best, cur, nets = {"areas": 0, "vias": 0}, None, board, None
    state = {}
    for k in range(rounds + 1):
        res = rails(cur, cons, temp_c, nets)
        state.update({n: (r, *overloads(r, oz, rise)) for n, r in res.items()})
        lack = sum(t["mm"] * (t["need"] - t["w"]) for _r, ts, _v in state.values() for t in ts) + sum(v["amps"] / v["limit"] - 1 for _r, _t, vs in state.values() for v in vs)
        said = {n: {"drop": max(r["drop"].values(), default=0.0), "tracks": len(ts), "vias": len(vs)} for n, (r, ts, vs) in state.items()}
        rec.setdefault("before", said)
        log(f"  supplies {k}: " + ", ".join(f"{n} {d['drop']:.0f} mV, {d['tracks']} tracks and {d['vias']} vias over" for n, d in said.items() if d["tracks"] or d["vias"]))
        if best is not None and lack >= best - 1e-6:
            break
        best, rec["after"] = lack, said
        if cur != board:
            shutil.copyfile(cur, out)
        if lack <= 0 or k == rounds:
            break
        b = pcbnew.LoadBoard(cur)
        ground = planes | {b.GetLayerName(z.GetLayer()) for z in b.Zones() if not z.GetIsRuleArea() and z.GetNetname() in ("GND", "GNDD", "AGND")
                           and b.GetLayerName(z.GetLayer()) not in ("F.Cu", "B.Cu")}
        ids = list(b.GetEnabledLayers().CuStack())
        top = max((z.GetAssignedPriority() for z in b.Zones() if not z.GetIsRuleArea()), default=0)
        clear = max(pcbnew.FromMM(0.115), b.GetDesignSettings().m_MinClearance)
        new = 0
        for net, (_r, ts, vs) in sorted(state.items(), key=lambda s: -s[1][0]["amps"]):
            spots = {}
            for t in ts:
                xs, ys = ([p[i] for p in t["ends"]] for i in (0, 1))
                spots.setdefault(t["layer"], []).append((min(xs), min(ys), max(xs), max(ys)))
            for v in vs:
                for i in ids:
                    q = pcbnew.VECTOR2I(pcbnew.FromMM(v["at"][0]), pcbnew.FromMM(v["at"][1]))
                    if any(t.GetNetname() == net and t.GetClass() != "PCB_VIA" and t.IsOnLayer(i) and t.HitTest(q, pcbnew.FromMM(0.2)) for t in b.GetTracks()):
                        spots.setdefault(b.GetLayerName(i), []).append((*v["at"], *v["at"]))
                if _twin(b, net, v, clear, filled) or _thicker(b, net, v, clear):
                    new += 1
                    rec["vias"] += 1
            for layer, s in spots.items():
                if layer in ground:
                    continue
                for x0, y0, x1, y1 in _boxes(s, 1.5 + 0.75 * k):
                    z = next((z for z in b.Zones() if z.GetZoneName() == PATCH and z.GetNetname() == net and b.GetLayerName(z.GetLayer()) == layer
                              and z.Outline().Contains(pcbnew.VECTOR2I(pcbnew.FromMM((x0 + x1) / 2), pcbnew.FromMM((y0 + y1) / 2)))), None)
                    if z is not None:
                        bb = z.Outline().BBox()
                        x0, y0 = min(x0, pcbnew.ToMM(bb.GetLeft())), min(y0, pcbnew.ToMM(bb.GetTop()))
                        x1, y1 = max(x1, pcbnew.ToMM(bb.GetRight())), max(y1, pcbnew.ToMM(bb.GetBottom()))
                        b.Delete(z)
                    else:
                        rec["areas"] += 1
                    top += 1
                    z = pcbnew.ZONE(b)
                    z.SetZoneName(PATCH); z.SetLayer(b.GetLayerID(layer)); z.SetNet(b.FindNet(net)); z.SetAssignedPriority(top)       # noqa: E702
                    z.SetLocalClearance(pcbnew.FromMM(PATCH_CLEAR)); z.SetMinThickness(pcbnew.FromMM(0.2))                             # noqa: E702
                    z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL); z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)          # noqa: E702
                    z.Outline().NewOutline()
                    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
                        z.Outline().Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
                    b.Add(z)
                    new += 1
        if not new:
            break
        nets = {n for n, (_r, ts, vs) in state.items() if ts or vs}                    # the others are solved again at the end
        AR._seat(b, [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetname() in nets])
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
        if AR._scraps(b):
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
        if filled:
            DB.mark_filled(b)
        cur = os.path.join(work, f"carry{k}.kicad_pcb")
        if os.path.exists(os.path.splitext(board)[0] + ".kicad_pro"):
            shutil.copyfile(os.path.splitext(board)[0] + ".kicad_pro", os.path.splitext(cur)[0] + ".kicad_pro")
        b.Save(cur)
    return rec
