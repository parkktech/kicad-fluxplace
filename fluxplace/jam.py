"""The last few conflicts of a route, for eyes and judgement: `jam show` and `jam try`.

The engine clears hundreds of nets by itself; what it leaves is a handful of spots where somebody has to decide who goes round
whom.  A run that ends unclean leaves OUT.best.sol (every way it had laid) and OUT.best.txt (the board as the engine reads it).

    jam show S.sol [--at X,Y --reach MM] [--png F]    the conflicts; with --at the spot itself: who passes there, on which layer, how
                                                  wide, what is fixed, each way written as it is drawn, and a picture
    jam try S.sol --at X,Y --reach MM --way "NET=F.Cu: 1,2 3,4; via 3,4; B.Cu: 3,4 5,6" [--way ...] --out T.sol
                                                  the pieces `show` listed for NET give way to the drawn ones; the engine puts all
                                                  of it on its grid, goes on for --seconds, and T.sol is written only when fewer
                                                  things are wrong than before

Nothing here writes a board: `route` with `[flow.autoroute] resume = "T.sol"` does, under its own checks.
"""
import collections
import json
import math
import os
import shutil
import tempfile

from . import autoroute as AR

EPS = 0.004                     # mm: the engine's own rounding


def _read(txt, sol):
    """-> {layers, nets {word: (width, clearance)}, items [{kind net mask half a b | poly}], areas {net}}"""
    layers, nets, items, areas = [], {}, [], set()
    for ln in open(txt):
        w = ln.split()
        if not w:
            continue
        if w[0] == "LAYER":
            layers.append(w[1])
        elif w[0] == "NET":
            nets[w[1]] = (float(w[3]), float(w[4]))
        elif w[0] == "PAD":
            c = [float(v) for v in w[10:10 + 2 * int(w[9])]]
            items.append({"kind": "pad", "of": w[1], "pin": w[2], "net": w[3], "mask": int(w[4]), "half": 0.0,
                          "poly": list(zip(c[::2], c[1::2])), "at": (float(w[7]), float(w[8]))})
    for ln in open(sol):
        w = ln.split()
        if w and w[0] == "SEG":
            v = [float(x) for x in w[3:8]]
            items.append({"kind": "track", "net": w[1], "mask": 1 << layers.index(w[2]), "layer": w[2], "half": v[4] / 2,
                          "poly": [(v[0], v[1]), (v[2], v[3])]})
        elif w and w[0] == "VIA":
            p = (float(w[2]), float(w[3]))
            items.append({"kind": "via", "net": w[1], "mask": (1 << len(layers)) - 1, "half": float(w[4]) / 2, "poly": [p, p]})
        elif w and w[0] == "ZONE":
            areas.add(w[1])
    for i in items:
        xs, ys = zip(*i["poly"])
        i["bb"] = (min(xs) - i["half"], min(ys) - i["half"], max(xs) + i["half"], max(ys) + i["half"])
    return {"layers": layers, "nets": nets, "items": items, "areas": areas}


def _pt_seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n)) if n else 0.0
    q = (a[0] + t * dx, a[1] + t * dy)
    return math.dist(p, q), q


def _inside(p, poly):
    on = False
    for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1]):
        if (y0 > p[1]) != (y1 > p[1]) and p[0] < (x1 - x0) * (p[1] - y0) / (y1 - y0) + x0:
            on = not on
    return on


def _gap(i, j):
    """-> (free distance in mm, where) between two items; 0 or less = they touch."""
    A, B = i["poly"], j["poly"]
    if len(A) > 2 and _inside(B[0], A):
        return -1.0, B[0]
    if len(B) > 2 and _inside(A[0], B):
        return -1.0, A[0]
    edges = lambda P: list(zip(P, P[1:] + P[:1])) if len(P) > 2 else [(P[0], P[1])]          # noqa: E731
    best = (1e9, A[0])
    cross = lambda o, a, b: (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])    # noqa: E731
    for a, b in edges(A):
        for c, d in edges(B):
            s, t = cross(a, b, c), cross(a, b, d)
            if s * t < 0 and cross(c, d, a) * cross(c, d, b) < 0:
                f = s / (s - t)
                return -(i["half"] + j["half"]), (c[0] + f * (d[0] - c[0]), c[1] + f * (d[1] - c[1]))
            for p, u, v in ((a, c, d), (b, c, d), (c, a, b), (d, a, b)):
                best = min(best, _pt_seg(p, u, v))
    return best[0] - i["half"] - j["half"], best[1]


def look(txt, sol):
    """-> {conflicts [{nets, layer, at, gap, needs}] worst first, open {net: pieces}}: one entry per two nets, layer and spot.
    Ground and the nets that have an area are not counted as open: their area joins them."""
    m = _read(txt, sol)
    items, cell = m["items"], collections.defaultdict(list)
    far = max([c for _w, c in m["nets"].values()] + [0.2])
    up = list(range(len(items)))

    def root(k):
        while up[k] != k:
            up[k] = up[up[k]]
            k = up[k]
        return k
    near = set()
    for k, i in enumerate(items):
        x0, y0, x1, y1 = i["bb"]
        for x in range(math.floor((x0 - far) / 2), math.floor((x1 + far) / 2) + 1):
            for y in range(math.floor((y0 - far) / 2), math.floor((y1 + far) / 2) + 1):
                for h in cell[x, y]:
                    if items[h]["mask"] & i["mask"] and (i["kind"] != "pad" or items[h]["kind"] != "pad" or i["net"] == items[h]["net"]):
                        near.add((h, k))
                cell[x, y].append(k)
    found = {}
    for h, k in near:
        i, j = items[h], items[k]
        if i["net"] == j["net"]:
            if root(h) != root(k) and _gap(i, j)[0] <= EPS:
                up[root(h)] = root(k)
            continue
        need = max(m["nets"].get(n, (0, 0))[1] for n in (i["net"], j["net"]))
        b, c = i["bb"], j["bb"]
        if max(b[0] - c[2], c[0] - b[2], b[1] - c[3], c[1] - b[3]) >= need:
            continue
        gap, at = _gap(i, j)
        if gap < need - EPS:
            both = i["mask"] & j["mask"]
            layer = next(n for z, n in enumerate(m["layers"]) if both >> z & 1)
            key = (*sorted((i["net"], j["net"])), layer, round(at[0] / 2), round(at[1] / 2))
            if key not in found or gap < found[key]["gap"]:
                found[key] = {"nets": sorted((i["net"], j["net"])), "layer": layer, "at": [round(v, 2) for v in at],
                              "gap": round(gap, 3), "needs": need}
    parts = collections.defaultdict(set)
    for k, i in enumerate(items):
        if i["kind"] == "pad" and not i["of"].startswith("@") and i["net"] in m["nets"]:
            parts[i["net"]].add(root(k))
    return {"conflicts": sorted(found.values(), key=lambda c: c["gap"] - c["needs"]),
            "open": {n: len(p) for n, p in sorted(parts.items()) if len(p) > 1 and n not in m["areas"] and not AR.is_ground(n)}}


def _meets(i, at, r):
    b = i["bb"]
    return b[0] < at[0] + r and b[2] > at[0] - r and b[1] < at[1] + r and b[3] > at[1] - r


def _drawn(items):
    """Tracks and vias of one net in the way they are written on the command line, pieces that follow each other as one line."""
    say = lambda p: f"{p[0]:g},{p[1]:g}"                                                      # noqa: E731
    out = []
    for layer in sorted({i["layer"] for i in items if i["kind"] == "track"}):
        left = [tuple(i["poly"]) for i in items if i.get("layer") == layer]
        while left:
            a, b = left.pop()
            line = [a, b]
            for end in (-1, 0):
                while True:
                    k = next((k for k, s in enumerate(left) if line[end] in s), None)
                    if k is None:
                        break
                    s = left.pop(k)
                    line.insert(len(line) if end else 0, s[1] if s[0] == line[end] else s[0])
            turn = lambda p, q, s: abs((q[0] - p[0]) * (s[1] - q[1]) - (q[1] - p[1]) * (s[0] - q[0])) > 1e-6    # noqa: E731
            line = line[:1] + [q for p, q, s in zip(line, line[1:], line[2:]) if turn(p, q, s)] + line[-1:]
            out.append(f"{layer}: " + " ".join(say(p) for p in line))
    return "; ".join(out + [f"via {say(i['poly'][0])}" for i in items if i["kind"] == "via"])


def spot(txt, sol, at, r):
    """Who is in the square of 2r round `at` -> {net: {width, clearance, way, pads}}; `way` holds whole pieces, those that only
    pass through included: exactly what `attempt` takes out for a net that is drawn anew."""
    m = _read(txt, sol)
    out = {}
    for i in m["items"]:
        if not _meets(i, at, r):
            continue
        d = out.setdefault(i["net"], {"width": m["nets"].get(i["net"], (0, 0))[0], "clearance": m["nets"].get(i["net"], (0, 0))[1],
                                      "way": [], "pads": []})
        if i["kind"] == "pad":
            on = [n for z, n in enumerate(m["layers"]) if i["mask"] >> z & 1]
            d["pads"].append({"pad": f"{i['of']}.{i['pin']}", "layers": "all" if len(on) == len(m["layers"]) else on,
                              "box": [round(v, 2) for v in i["bb"]]})
        else:
            d["way"].append(i)
    for d in out.values():
        d["way"] = _drawn(d["way"])
    return out


def picture(txt, sol, at, r, png):
    """The spot, one panel per layer that carries tracks there: pads grey, ways by net, conflicts ringed."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    m = _read(txt, sol)
    here = [i for i in m["items"] if _meets(i, at, r)]
    used = [n for n in m["layers"] if any(i.get("layer") == n for i in here)] or m["layers"][:1]
    names = sorted({i["net"] for i in here if i["kind"] != "pad"})
    hue = {n: plt.get_cmap("tab20")(k % 20) for k, n in enumerate(names)}
    fig, axes = plt.subplots(1, len(used), figsize=(9 * len(used), 9), squeeze=False)
    pt = 9 * 72 * 0.88 / (2 * r)
    bad = [c for c in look(txt, sol)["conflicts"] if abs(c["at"][0] - at[0]) < r and abs(c["at"][1] - at[1]) < r]
    for ax, layer in zip(axes[0], used):
        bit = 1 << m["layers"].index(layer)
        for i in here:
            if not i["mask"] & bit:
                continue
            p = i["poly"]
            if i["kind"] == "pad":
                ax.add_patch(plt.Polygon(p, fc="#cccccc", ec="#555555", lw=0.6))
                if not i["of"].startswith("@") and abs(i["at"][0] - at[0]) < r and abs(i["at"][1] - at[1]) < r:
                    ax.text(*i["at"], f"{i['of']}.{i['pin']}\n{i['net']}", fontsize=6, ha="center", va="center", clip_on=True)
            elif i["kind"] == "via":
                ax.add_patch(plt.Circle(p[0], i["half"], fc=hue[i["net"]], ec="black", lw=0.8))
            else:
                ax.plot(*zip(*p), color=hue[i["net"]], lw=2 * i["half"] * pt, solid_capstyle="round", alpha=0.75)
        for c in bad:
            if c["layer"] == layer:
                ax.add_patch(plt.Circle(c["at"], 0.35, fc="none", ec="red", lw=2))
        ax.set(xlim=(at[0] - r, at[0] + r), ylim=(at[1] + r, at[1] - r), aspect="equal", title=layer)
        ax.grid(alpha=0.3)
    axes[0][0].legend(handles=[plt.Line2D([], [], color=hue[n], lw=5, label=n) for n in names], fontsize=7, loc="upper left")
    fig.tight_layout()
    fig.savefig(png, dpi=75)
    plt.close(fig)


def _plan(m, sol, at, r, ways):
    """The solution as planned ways, with the pieces in the square exchanged for the drawn ones of the nets in `ways`."""
    from . import hrgeom as G
    with tempfile.TemporaryDirectory() as wd:
        part = os.path.join(wd, "part.sol")
        with open(sol) as f, open(part, "w") as g:
            for ln in f:
                w = ln.split()
                if w and w[0] in ("SEG", "VIA") and w[1] in ways:
                    v = [float(x) for x in (w[3:8] if w[0] == "SEG" else w[2:5])]
                    p = [(v[0], v[1]), (v[2], v[3])] if w[0] == "SEG" else [(v[0], v[1])] * 2
                    h = v[-1] / 2
                    xs, ys = zip(*p)
                    if _meets({"bb": (min(xs) - h, min(ys) - h, max(xs) + h, max(ys) + h)}, at, r):
                        continue
                g.write(ln)
            for net, text in ways.items():
                half = m["nets"][net][0]
                via = next((2 * i["half"] for i in m["items"] if i["kind"] == "via" and i["net"] == net), 0.46)
                for p in G.parse_path(text, m["layers"]):
                    g.write(f"SEG {net} {p[1]} {p[2][0]} {p[2][1]} {p[3][0]} {p[3][1]} {half}\n" if p[0] == "seg"
                            else f"VIA {net} {p[1][0]} {p[1][1]} {via} 0.2\n")
        return AR._resumed(part, {})


def wrong(found):
    return len(found["conflicts"]) + sum(n - 1 for n in found["open"].values())


def attempt(txt, sol, at, r, ways, out, cfg=None, log=None):
    """-> {before, after, kept, said, left}.  `out` is written only when fewer things are wrong than in `sol`."""
    m = _read(txt, sol)
    strange = [n for n in ways if n not in m["nets"]]
    if strange:
        raise ValueError(f"no such net: {', '.join(strange)}")
    before = wrong(look(txt, sol))
    with tempfile.TemporaryDirectory(prefix="jam-") as wd:
        t, s = os.path.join(wd, "in.txt"), os.path.join(wd, "out.sol")
        with open(txt) as f, open(t, "w") as g:
            g.writelines(ln for ln in f if not ln.startswith("TRACE "))
            for net, w, pts in _plan(m, sol, at, r, ways):
                g.write(f"TRACE {net} {w:.4f} " + " ".join(f"{a} {x:.4f} {y:.4f}" for a, x, y in pts) + "\n")
        if os.path.exists(sol + ".state"):                             # all but the drawn nets lie exactly as they did
            with open(sol + ".state") as f, open(t + ".state", "w") as g:
                g.writelines(ln for ln in f if not (ln.startswith("U ") and ln.split()[1] in ways))
        res = AR._run(AR.binary(), t, s, dict(cfg or {}, resume=1), None, log)
        found = look(txt, s)
        better = wrong(found) < before
        if better:
            shutil.copy(s, out)
            if os.path.exists(s + ".state"):
                shutil.copy(s + ".state", out + ".state")
    return {"before": before, "after": wrong(found), "kept": better, "left": found,
            "said": [n for n in res["notes"] if n.startswith(("planned", "sealed", "conflict"))]}


def add_parser(sub):
    p = sub.add_parser("jam", help="a stuck route; its last conflicts: see who is in the way, draw another way, let the engine lay it")
    p.add_argument("action", choices=("show", "try"))
    p.add_argument("sol", help="OUT.best.sol of an unclean route (OUT.best.txt beside it)")
    p.add_argument("--input", help="the engine's input, when it is not beside the solution")
    p.add_argument("--at", help="X,Y of the spot")
    p.add_argument("--reach", type=float, default=3.0, help="half the side of the square, mm")
    p.add_argument("--png", help="write a picture of the spot")
    p.add_argument("--way", action="append", default=[], metavar="NET=PATH", help='"NET=F.Cu: x,y x,y; via x,y; B.Cu: x,y x,y"')
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--threads", type=int)
    p.add_argument("--out", help="try: the better solution")
    p.set_defaults(fn=command)


def command(a):
    txt = a.input or os.path.splitext(a.sol)[0] + ".txt"
    if not os.path.exists(txt):
        raise SystemExit(f"jam: {txt} is missing (the engine input the solution belongs to; --input)")
    at = tuple(float(v) for v in a.at.split(",")) if a.at else None
    if a.action == "show":
        res = look(txt, a.sol)
        if at:
            res = {"conflicts": [c for c in res["conflicts"] if max(abs(c["at"][0] - at[0]), abs(c["at"][1] - at[1])) < a.reach],
                   "nets": spot(txt, a.sol, at, a.reach)}
            if a.png:
                picture(txt, a.sol, at, a.reach, a.png)
        print(json.dumps(res, indent=1))
        return
    if not (at and a.way and a.out):
        raise SystemExit("jam try needs --at, --way and --out")
    ways = dict(w.split("=", 1) for w in a.way)
    cfg = {"seconds": a.seconds, **({"threads": a.threads} if a.threads else {})}
    r = attempt(txt, a.sol, at, a.reach, ways, a.out, cfg)
    if r["kept"] and os.path.abspath(os.path.splitext(a.out)[0] + ".txt") != os.path.abspath(txt):
        shutil.copy(txt, os.path.splitext(a.out)[0] + ".txt")
    print(json.dumps(r, indent=1))
    raise SystemExit(0 if r["kept"] else 1)
