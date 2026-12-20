"""How good does a placement look, in numbers and as a picture.  Used by `floorplan` (writes OUT.placement.svg and the "quality" entry
of OUT.floorplan.json) and by tools/bench-placement.py.

placement(B, cons, spec)   crossings and length of the ratsnest, aligned share and orientations of same-footprint parts, lanes
                           that do not fit (corridor.py), pairs that twist
routed(B, cls)             opens, vias, copper length, bends, detour over the spanning tree, nets with a detour over 1.5
svg(B, path, ...)          the board: parts, ratsnest (crossing edges red) or copper, and the cells short of room"""
import math
from collections import defaultdict
from xml.sax.saxutils import escape

import numpy as np

from . import netclass as NC
from . import ratsnest as RN

ALIGN_REACH = 8.0      # mm between the centres of two like parts that a reader sees as neighbours
ALIGN_TOL = 0.01
DETOUR = 1.5


def _centre(p):
    c = p.get("court")
    return ((c[0] + c[2]) / 2, (c[1] + c[3]) / 2) if c else tuple(p["pos"])


def alignment(B):
    """like parts (same footprint, two to eight pads) with a like neighbour within reach: the share that stands in one row or column
    with it, and the share turned the same way (modulo 180)."""
    by = defaultdict(list)
    for r, p in sorted(B["parts"].items()):
        if 2 <= len(p["pads"]) <= 8:
            by[(p.get("fp"), p["side"])].append((r, _centre(p), p["angle"] % 180))
    n = al = same = 0
    for v in by.values():
        for r, c, a in v:
            near = [(math.hypot(c[0] - d[0], c[1] - d[1]), d, b) for q, d, b in v if q != r and math.hypot(c[0] - d[0], c[1] - d[1]) <= ALIGN_REACH]
            if not near:
                continue
            n += 1
            al += any(min(abs(c[0] - d[0]), abs(c[1] - d[1])) <= ALIGN_TOL for _, d, b in near)
            same += min(near, key=lambda t: t[0])[2] == a
    return {"like_parts": n, "aligned_pct": round(100.0 * al / n, 1) if n else 100.0, "same_way_pct": round(100.0 * same / n, 1) if n else 100.0}


def twisted_pairs(edges, cls):
    """pairs whose two legs cross each other in the ratsnest."""
    by = defaultdict(list)
    for e in edges:
        c = cls.get(e[0]) or {}
        if c.get("class") == "pair" and c.get("partner"):
            by[tuple(sorted((e[0], c["partner"])))].append(e)
    return sorted("/".join(k) for k, v in by.items() if RN.crossings(v))


def placement(B, cons=None, spec=None, cls=None, plan=None):
    cls = cls or NC.classify(B, cons, spec)
    ed = RN.board_edges(B, cls)
    out = {"crossings": RN.crossings(ed), "ratsnest_mm": round(sum(math.dist(a, b) for _, a, b in ed), 1), "twisted_pairs": twisted_pairs(ed, cls)}
    out.update(alignment(B))
    if plan is not None and plan.cor is not None:
        plan.cost_parts()
        out["short_lane_mm"] = round(plan.cor.short() * plan.cor.cell / plan.cor_pitch, 1)
        out["pinches"] = plan.cor.pinches()
    return out


def bundles(B, reach=1.0, min_len=1.5, tol=0.02):
    """how much of the copper runs in bundles: the share of straight track (over min_len) beside a parallel track of another net within
    reach, and of those the share whose gap is even (the two gaps of a track with neighbours on both sides are equal)."""
    from . import geom as GM
    segs = [s for s in B["segs"] if not s.get("mid") and math.dist(s["a"], s["b"]) >= min_len]
    h = {}
    for i, s in enumerate(segs):
        h.setdefault(s["layer"], GM.Hash(3.0)).add(i, (min(s["a"][0], s["b"][0]), min(s["a"][1], s["b"][1]), max(s["a"][0], s["b"][0]), max(s["a"][1], s["b"][1])), "x")
    tot = run = both = even = 0.0
    for i, s in enumerate(segs):
        (ax, ay), (bx, by) = s["a"], s["b"]
        L = math.dist(s["a"], s["b"])
        ux, uy = (bx - ax) / L, (by - ay) / L
        tot += L
        side = {}
        for j in h[s["layer"]].hits((min(ax, bx) - reach, min(ay, by) - reach, max(ax, bx) + reach, max(ay, by) + reach), "x"):
            o = segs[j]
            if j == i or o["net"] == s["net"]:
                continue
            c, d = o["a"], o["b"]
            if abs((d[0] - c[0]) * uy - (d[1] - c[1]) * ux) > 1e-3 * math.dist(c, d):
                continue
            t = sorted(((c[0] - ax) * ux + (c[1] - ay) * uy, (d[0] - ax) * ux + (d[1] - ay) * uy))
            if min(t[1], L) - max(t[0], 0.0) < 0.4 * L:
                continue
            off = (c[0] - ax) * -uy + (c[1] - ay) * ux
            g = abs(off) - (s["w"] + o["w"]) / 2
            if 0 < g <= reach:
                side[off > 0] = min(side.get(off > 0, 9.0), g)
        run += L if side else 0.0
        if len(side) == 2:
            both += L
            even += L if abs(side[True] - side[False]) <= tol else 0.0
    return {"bundle_pct": round(100 * run / tot, 1) if tot else 0.0, "even_pct": round(100 * even / both, 1) if both else 0.0}


def routed(B, cls=None, open_nets=None):
    from . import routeconn as RC, tfmeasure as TM
    cls = cls or NC.classify(B)
    if open_nets is None:
        open_nets = RC.text_open(B)
    ln = defaultdict(float)
    for s in B["segs"]:
        ln[s["net"]] += TM._arc_len(s) if s.get("mid") else math.dist(s["a"], s["b"])
    tot = det = base = 0.0
    long_ = []
    for n, ps in RN.signal_pads(B, cls).items():
        m = NC.mst_length([NC.pad_xy(p) for p in ps])
        if n in open_nets or m < 2.0:
            continue
        base += m
        det += ln.get(n, 0.0)
        if ln.get(n, 0.0) > DETOUR * m:
            long_.append((round(ln[n] / m, 2), n))
    tot = sum(ln.values())
    v = lambda n: len(open_nets[n]) if hasattr(open_nets[n], "__len__") else int(open_nets[n])     # noqa: E731
    return {"open": sum(v(n) for n in open_nets), "open_nets": len(open_nets), "vias": len(B["vias"]), "copper_mm": round(tot, 1),
            "bends": sum(1 for c in TM.corners(B) if c.get("theta", 0) > TM.TOL), "detour": round(det / base, 3) if base else 1.0,
            "long_detours": sorted(long_, reverse=True)[:10], "n_long_detours": len(long_), **bundles(B)}


COL = {"F.Cu": "#c83434", "B.Cu": "#3465c8"}


def svg(B, path, cons=None, spec=None, cls=None, plan=None, title="", copper=True, scale=8.0):
    """the board as one picture; copper when it is routed, else the ratsnest."""
    cls = cls or NC.classify(B, cons, spec)
    from . import fluxmap as FM
    x0, y0, x1, y1 = B["bbox"]
    W, H = (x1 - x0 + 4), (y1 - y0 + 10)
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0 - 2:.2f} {y0 - 8:.2f} {W:.2f} {H:.2f}" width="{W * scale:.0f}" height="{H * scale:.0f}" font-family="sans-serif">',
         f'<rect x="{x0 - 2:.2f}" y="{y0 - 8:.2f}" width="{W:.2f}" height="{H:.2f}" fill="#fff"/>',
         '<polygon points="' + " ".join(f"{a:.2f},{b:.2f}" for a, b in FM._outline(B)) + '" fill="#f6f5ee" stroke="#333" stroke-width="0.25"/>']
    if plan is not None and plan.cor is not None:
        plan.cost_parts()
        Hd, V, cap = plan.cor.fields()
        c = plan.cor.cell
        for j, i in zip(*np.where((Hd > cap + 1e-6) | (V > cap + 1e-6))):
            if plan.cor.free[j, i] > 0:
                q = min(1.0, float(max(Hd[j, i], V[j, i]) - cap[j, i]) / plan.cor.full)
                o.append(f'<rect x="{plan.cor.x0 + i * c:.2f}" y="{plan.cor.y0 + j * c:.2f}" width="{c}" height="{c}" fill="#ff9d00" opacity="{.15 + .5 * q:.2f}"/>')
    for r, p in sorted(B["parts"].items()):
        c = p.get("court")
        if c:
            o.append(f'<rect x="{c[0]:.2f}" y="{c[1]:.2f}" width="{c[2] - c[0]:.2f}" height="{c[3] - c[1]:.2f}" fill="{"#e3ebe0" if p["side"] == "F.Cu" else "#e0e3f1"}" stroke="#777" stroke-width="0.08"/>')
    for q in B["pads"]:
        o.append(f'<rect x="{q["x"] - q["ex"]:.2f}" y="{q["y"] - q["ey"]:.2f}" width="{2 * q["ex"]:.2f}" height="{2 * q["ey"]:.2f}" fill="#b9a14a"/>')
    ed = RN.board_edges(B, cls)
    sub = ""
    if copper and B["segs"]:
        for s in sorted(B["segs"], key=lambda s: s["layer"] == "F.Cu"):
            v = [s["a"], s["b"]]
            if s.get("mid"):
                from . import hrgeom as G
                v = G._arc_pts(s["a"], s["mid"], s["b"])
            o.append(f'<polyline fill="none" stroke-linejoin="round" points="{" ".join(f"{x:.3f},{y:.3f}" for x, y in v)}" stroke="{COL.get(s["layer"], "#3a9a4a")}" stroke-width="{s["w"]}" stroke-linecap="round" opacity="0.8"/>')
        for v in B["vias"]:
            o.append(f'<circle cx="{v["x"]:.2f}" cy="{v["y"]:.2f}" r="{v["d"] / 2:.2f}" fill="#222"/>')
        m = routed(B, cls)
        sub = f'{m["open"]} open, {m["vias"]} vias, {m["copper_mm"]:g} mm, {m["bends"]} bends, detour {m["detour"]:g}'
    elif ed:
        a, b = np.array([e[1] for e in ed]), np.array([e[2] for e in ed])
        num = {}
        n = np.array([num.setdefault(e[0], len(num)) for e in ed])
        hit = (RN.cross_matrix(a, b, a, b) & (n[:, None] != n[None, :])).any(1)
        for k in np.argsort(hit, kind="stable"):
            o.append(f'<line x1="{a[k, 0]:.2f}" y1="{a[k, 1]:.2f}" x2="{b[k, 0]:.2f}" y2="{b[k, 1]:.2f}" stroke="{"#d22" if hit[k] else "#2a7"}" stroke-width="0.12" opacity="0.75"/>')
        m = placement(B, cons, spec, cls)
        sub = f'{m["crossings"]} crossings, ratsnest {m["ratsnest_mm"]:g} mm, {m["aligned_pct"]:g} % of like parts aligned'
    for r, p in sorted(B["parts"].items()):
        c = p.get("court")
        if c and min(c[2] - c[0], c[3] - c[1]) > 1.2:
            o.append(f'<text x="{(c[0] + c[2]) / 2:.2f}" y="{(c[1] + c[3]) / 2 + .3:.2f}" font-size="0.9" text-anchor="middle" fill="#222">{escape(r)}</text>')
    o.append(f'<text x="{x0:.2f}" y="{y0 - 4.6:.2f}" font-size="2.4" fill="#111">{escape(title)}</text><text x="{x0:.2f}" y="{y0 - 1.6:.2f}" font-size="2" fill="#444">{escape(sub)}</text></svg>')
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(o))
    return path
