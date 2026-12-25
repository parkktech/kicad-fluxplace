"""The inner loops of the checks and planners before routing, in Rust (native/plan), called on numpy arrays.

`lib()` compiles the library once into the cache directory and loads it.  No rustc, a source it does not take, no cache directory, or FLUXPLACE_NATIVE=0:
`lib()` is None and the caller runs its numpy version, which stays the reference (tests/test_nativeplan.py).  numpy is imported where arrays are used: boardfile.py loads this without it."""
import ctypes as C
import gc
import glob
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from array import array
from itertools import chain

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "plan")
_LIB = None


class Window(C.Structure):
    _fields_ = [(n, C.c_double) for n in ("x0", "y0", "step", "edge_grow")] + [("mask_margin", C.c_float)] + [(n, C.c_size_t) for n in ("nx", "ny", "layers")]


class Items(C.Structure):
    _fields_ = ([(n, C.c_size_t) for n in ("pads", "segs", "vias", "keepouts", "openings", "edges", "points")]
                + [(n, C.c_void_p) for n in ("pad", "seg", "via", "edge", "point", "first_point", "layers", "skip", "pad_net")])


class Cells(C.Structure):
    _fields_ = [(n, C.c_size_t) for n in ("nx", "ny", "layers", "nets", "terms")] + [(n, C.c_double) for n in ("cell", "wrong", "outer", "via_units", "pres")]


class Ratsnest(C.Structure):
    _fields_ = ([(n, C.c_size_t) for n in ("edges", "pads", "nets")]
                + [(n, C.c_void_p) for n in ("a", "b", "ia", "ib", "en", "mute", "wx", "wy", "body", "ranks", "p0", "e0", "still")])


class Corridor(C.Structure):
    _fields_ = [(n, C.c_size_t) for n in ("nx", "ny", "edges", "lanes", "blocks", "bodies")] + [(n, C.c_double) for n in ("x0", "y0", "cell", "full", "layers")]


class Costs(C.Structure):
    _fields_ = [(n, C.c_size_t) for n in ("layers", "ny", "nx", "most")] + [(n, C.c_double) for n in ("pitch", "via", "shove", "shove_via")]


def _rustc():
    return shutil.which("rustc") or next((p for p in [os.path.expanduser("~/.cargo/bin/rustc")] if os.path.exists(p)), None)


def _key(rustc):
    """One key for the sources, the compiler and this processor: the library is compiled for the instructions of the machine it was
    built on, and one from another machine (a shared home directory, a moved container) would end Python with an illegal instruction."""
    h = hashlib.sha1()
    for p in sorted(glob.glob(os.path.join(SRC, "*.rs"))):
        with open(p, "rb") as f:
            h.update(os.path.basename(p).encode() + b"\0" + f.read() + b"\0")
    real = os.path.realpath(rustc)
    st = os.stat(real)
    h.update(f"{real} {st.st_size} {st.st_mtime_ns} {platform.machine()} ".encode())
    try:
        with open("/proc/cpuinfo", "rb") as f:
            h.update(next((line for line in f if line.startswith((b"flags", b"Features"))), b""))
    except OSError:
        pass
    return h.hexdigest()[:12]


def _built():
    """Path of the compiled library, made when it is not there; None without a compiler."""
    rustc = _rustc()
    if not rustc:
        return None
    d = os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    so = os.path.join(d, f"plan-{_key(rustc)}.so")
    if os.path.exists(so):
        return so
    os.makedirs(d, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=d) as own:         # two builds at once, or one that is killed, leave nothing half written behind
        new = os.path.join(own, "plan.so")
        r = subprocess.run([rustc, "--edition", "2021", "--crate-name", "plan", "--crate-type", "cdylib", "-C", "opt-level=3", "-C", "target-cpu=native", "-o", new,
                            os.path.join(SRC, "lib.rs")], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("native/plan does not compile: " + r.stderr[-2000:])
        os.replace(new, so)
    return so


def _load():
    so = _built()
    if not so:
        return None
    L = C.CDLL(so)
    p, n, x = C.c_void_p, C.c_size_t, C.c_double
    for name, args in (("plan_dist", [n, n, p, p, x, x, p]), ("plan_field", [p] * 6), ("plan_net_pads", [p, p, C.c_int64, x, p]),
                       ("plan_block", [p, p, n, C.c_int32, p, p]), ("plan_sexpr", [C.c_char_p, n, C.POINTER(p)]), ("plan_free", [p, n]), ("plan_cells", [p] * 8),
                       ("plan_rats_span", [p, p, n, p, n]), ("plan_rats_count", [p, p, n]),
                       ("plan_corridor", [p, n, p, C.c_int64, p]),
                       ("plan_gap", [n, n, n, p, p, p, n, C.c_int64, x, p]), ("plan_path", [p] * 4)):
        f = getattr(L, name)
        f.argtypes, f.restype = args, C.c_int64
    return L


def lib():
    """the compiled library, or None (the Python versions run then)."""
    global _LIB
    if os.environ.get("FLUXPLACE_NATIVE") == "0":
        return None
    if _LIB is None:
        try:
            _LIB = _load() or False
        except (OSError, RuntimeError, AttributeError, subprocess.SubprocessError) as e:     # AttributeError: a library without one of the functions
            print(f"fluxplace: the Rust planners are not used, the slower Python ones are: {e}", file=sys.stderr)
            _LIB = False
    return _LIB or None


def _ptr(a):
    return a.ctypes.data


def _done(r):
    if r < 0:
        raise RuntimeError("native/plan failed (see the message above)")
    return r


def _taken(L, p, n):
    """The n bytes a native function left at p."""
    try:
        return C.string_at(p, n)
    finally:
        L.plan_free(p, n)


def sexpr(L, text):
    """boardfile.parse, or None when the Python parser has to look at the text (unbalanced, several roots, odd characters)."""
    try:
        raw = text.encode()
    except UnicodeEncodeError:
        return None
    p = C.c_void_p()
    n = _done(L.plan_sexpr(raw, len(raw), C.byref(p)))
    if not n:
        return None
    got = _taken(L, p, n)
    on = gc.isenabled()
    gc.disable()                                     # millions of new lists and nothing to free: each collection would walk them all
    try:
        return json.loads(got)
    finally:
        if on:
            gc.enable()


def dist(L, mask, seeds, step, limit=math.inf):
    """pocket.dist; with `limit` only the values up to it are final, the rest is some value above it."""
    import numpy as np
    m, s = np.ascontiguousarray(mask, np.uint8), np.ascontiguousarray(seeds, np.uint8)
    out = np.empty(mask.shape, np.float32)
    _done(L.plan_dist(*mask.shape, _ptr(m), _ptr(s), step, limit, _ptr(out)))
    return out


class Pack:
    """The items of a parsed board (routediag.load) as arrays, for many fields on the same board state."""

    def __init__(self, B):
        import numpy as np
        from . import routeaudit as RA
        bit = {l: 1 << k for k, l in enumerate(B["copper"])}
        every = (1 << len(B["copper"])) - 1
        on = lambda ls: sum(bit[l] for l in set(ls) if l in bit)
        pads, segs, vias, edges = B["pads"], B["segs"], B["vias"], B.get("edge", [])
        zones = [z for z in B["zones"] if z["keepout"] and z["no_tracks"] and len(z["pts"]) >= 3]
        opens = [z for z in B.get("mask_open", []) if len(z["pts"]) >= 3]
        turn = [math.radians(-(p.get("angle") or 0.0)) for p in pads]
        self.pad = np.array([(p["x"], p["y"], p["ex"], p["ey"], p["w"] / 2, p["h"] / 2, math.cos(r), math.sin(r), p.get("shape") in ("oval", "circle"))
                             for p, r in zip(pads, turn)], float).reshape(-1, 9)
        self.seg = np.array([(*s["a"], *s["b"], s["w"]) for s in segs], float).reshape(-1, 5)
        self.via = np.array([(v["x"], v["y"], v["d"]) for v in vias], float).reshape(-1, 3)
        self.edge = np.array([(*a, *b, 0.0) for a, b in edges], float).reshape(-1, 5)
        self.point = np.array([q[:2] for z in zones + opens for q in z["pts"]], float).reshape(-1, 2)
        self.first_point = np.cumsum([0] + [len(z["pts"]) for z in zones + opens], dtype=np.int64)
        self.layers = np.array([every if p.get("np") else on(p["layers"]) for p in pads] + [on([s["layer"]]) for s in segs]
                               + [on(RA._expand_layers(v, B["copper"])) for v in vias] + [on(z["layers"] or B["copper"]) for z in zones]
                               + [on(z["layers"]) for z in opens] + [every] * len(edges), np.uint32)
        # the nets that may leave an item out: a pad or opening without a net never counts as anyone's own
        nets = [p["net"] or None for p in pads] + [s["net"] for s in segs] + [v["net"] for v in vias] + [None] * len(zones) + [z["owner"] or None for z in opens] + [None] * len(edges)
        self.net_id = {n: k for k, n in enumerate(dict.fromkeys(nets))}
        self.net = np.array([self.net_id[n] for n in nets], np.int64)
        self.pad_net = np.array([self.net_id[p["net"] or None] for p in pads], np.int64)
        self.first = {"seg": len(pads), "via": len(pads) + len(segs)}
        self.counts = (len(pads), len(segs), len(vias), len(zones), len(opens), len(edges), len(self.point))
        self.label = ([("pad", (p["ref"], p["num"]), p["net"], f"{p['ref']}.{p['num']}") for p in pads] + [("seg", k, s["net"], "") for k, s in enumerate(segs)]
                      + [("via", k, v["net"], "") for k, v in enumerate(vias)]
                      + [("keepout", z.get("name") or z.get("owner") or "keep-out", "", "keep-out") for z in zones]
                      + [("keepout", z["name"], "", "mask opening") for z in opens] + [("edge", None, "", "board edge")] * len(edges))

    def _items(self, skip):
        return Items(*self.counts, *map(_ptr, (self.pad, self.seg, self.via, self.edge, self.point, self.first_point, self.layers, skip, self.pad_net)))


def field(L, F, pack, edge_clearance, margin):
    """Fill F (pocket.Field) from `pack`: dist, owner, maskd and items as pocket.Field._build leaves them."""
    import numpy as np
    skip = np.zeros(len(pack.net), np.uint8)
    for n in F.own:
        if n is not None and n in pack.net_id:
            skip |= pack.net == pack.net_id[n]
    for kind, k in F.ignore:
        if 0 <= k < {"seg": pack.counts[1], "via": pack.counts[2]}.get(kind, 0):
            skip[pack.first[kind] + k] = 1
    F.window = Window(F.x0, F.y0, F.step, edge_clearance - F.clr, margin, F.nx, F.ny, len(F.copper))
    shape = (len(F.copper), F.ny, F.nx)
    d, o = np.full(shape, F.maskd[0, 0], np.float32), np.full(shape, -1, np.int32)
    used = np.empty(len(pack.net), np.int64)
    n = _done(L.plan_field(C.byref(F.window), C.byref(pack._items(skip)), _ptr(d), _ptr(o), _ptr(F.maskd), _ptr(used)))
    F.dist, F.owner = dict(zip(F.copper, d)), dict(zip(F.copper, o))
    F.items = [pack.label[k] for k in used[:n]]


def block(L, F, item, layers, idx):
    """One more track (ax, ay, bx, by, w) or via (x, y, d) in F, as pocket.Field._put lays it."""
    v = (C.c_double * len(item))(*item)
    one = Window(F.x0, F.y0, F.step, 0.0, 0.0, F.nx, F.ny, 1)
    for l in layers:
        if l in F.dist:
            _done(L.plan_block(C.byref(one), v, len(item), idx, _ptr(F.dist[l]), _ptr(F.owner[l])))


def net_pads(L, F, net, grow):
    """bool array: the cells of F within `grow` of a pad of `net`."""
    import numpy as np
    out = np.zeros((F.ny, F.nx), np.uint8)
    skip = np.zeros(len(F.pack.net), np.uint8)
    _done(L.plan_net_pads(C.byref(F.window), C.byref(F.pack._items(skip)), F.pack.net_id.get(net or None, -1), grow, _ptr(out)))
    return out.view(bool)


def cells(L, g, names, pres):
    """globalroute's search for the nets `names` one after the other on the cells of g (GlobalRoute), each net's demand added before the
    next: per net [(terminal, path or None)].  g itself is not changed."""
    nets = [g.nets[n] for n in names]
    at = lambda a: a.buffer_info()[0]
    grid = [array("d", chain.from_iterable(a)) for a in (g.capH, g.capV, g.uH, g.uV, g.hH, g.hV)] + [array("d", a) for a in (g.vcap, g.vu, g.hv, g.mult)]
    sides = array("q", [-1 if p is None else p for p in g.pref] + [l in g.outer_ids for l in range(g.nl)])
    every = (1 << g.nl) - 1
    terms = array("q", chain.from_iterable(
        (t["cell"], every if t["layers"] is None else sum(1 << l for l in set(t["layers"])), sum(1 << d for d in t["free"]), t["fine"]) for nt in nets for t in nt["terms"]))
    figures = array("d", chain.from_iterable((nt["units"], g.via_cost(nt), g.via_demand(nt)) for nt in nets))
    fixed, first = array("q", [bool(nt.get("fixedw")) for nt in nets]), array("q", [0])
    for nt in nets:
        first.append(first[-1] + len(nt["terms"]))
    shape = Cells(g.nx, g.ny, g.nl, len(nets), first[-1], g.cell, g.wrong, g.pr["outer_cost"], g.pr["via_units"], pres)
    p = C.c_void_p()
    n = _done(L.plan_cells(C.byref(shape), (C.c_void_p * len(grid))(*map(at, grid)), at(sides), at(figures), at(fixed), at(first), at(terms), C.byref(p)))
    flat = array("q")
    flat.frombytes(_taken(L, p, n))
    out, i = [], 0
    for nt in nets:
        conns = []
        for _ in nt["terms"][1:]:
            k, size = flat[i], flat[i + 1]
            conns.append((k, flat[i + 2:i + 2 + size].tolist() or None))
            i += 2 + size
        out.append(conns)
    return out


def _ratsnest(r):
    """the arrays of ratsnest.Net `r`, which writes to them but never replaces them."""
    if r.native is None:
        r.native = Ratsnest(len(r.en), len(r.net), len(r.e0) - 1, *(_ptr(getattr(r, n)) for n, _ in Ratsnest._fields_[3:]))
    return r.native


def rats_span(L, r, nets, active):
    """ratsnest.Net._span for each of `nets` (int64 array)."""
    _done(L.plan_rats_span(C.byref(_ratsnest(r)), _ptr(nets), len(nets), None if active is None else _ptr(active), r.nbody))


def rats_count(L, r, slots=None):
    """ratsnest.Net._against(slots), or every crossing of the ratsnest."""
    return _done(L.plan_rats_count(C.byref(_ratsnest(r)), None if slots is None else _ptr(slots), 0 if slots is None else len(slots)))


def corridor(L, c):
    """corridor.Corridor.short before rounding; the arrays of `c` follow the state of its ratsnest."""
    import numpy as np
    N, fresh = c.net, c.cells is None
    if fresh:
        c.cells, c.lanes, c.pose = np.empty(len(c.bb), np.int64), np.empty((len(c.xe), 6)), np.empty_like(N.pose)
    shape = Corridor(c.nx, c.ny, len(N.en), len(c.xe), len(c.bb), N.nbody, c.x0, c.y0, c.cell, c.full, c.nl)
    at = [_ptr(a) for a in (N.a, N.b, N.ia, N.ib, N.body, N.pose, c.xe, c.xo, c.xw, c.bb, c.bx, c.by, c.ba, c.of0, c.of_all, c.free, c.dh, c.dv, c.block, c.cells, c.lanes, c.pose)]
    out = C.c_double()
    _done(L.plan_corridor(C.byref(shape), len(N.net), (C.c_void_p * len(at))(*at), fresh, C.byref(out)))
    return out.value


def gap(L, X, Y, corners, r=None):
    """hrgeom.ob_dist_np: distances of the points (X, Y) to the line between two `corners` less `r`, or without `r` to the outline;
    None when the arrays are not two grids of one layout."""
    import numpy as np
    if X.ndim != 2 or any(a.dtype != np.float64 or a.strides[1] != 8 or a.strides[0] % 8 or a.strides[0] < 8 * a.shape[1] or a.shape != X.shape or a.strides != X.strides for a in (X, Y)):
        return None
    at = np.array(corners, float).reshape(-1, 2)
    out = np.empty(X.shape)
    _done(L.plan_gap(*X.shape, X.strides[0] // 8, _ptr(X), _ptr(Y), _ptr(at), len(at), r is None, 0.0 if r is None else float(r), _ptr(out)))
    return out


def path(L, costs, free, start, goal, via, soft, via_soft, ahead):
    """handroute._search on cells: (states expanded, the path as states, every state reached in order)."""
    import numpy as np
    maps = [None if m is None else np.ascontiguousarray(m, np.uint8) for m in (free, start, goal, via, soft, via_soft)]
    p = C.c_void_p()
    n = _done(L.plan_path(C.byref(Costs(*free.shape, *costs)), (C.c_void_p * 6)(*[None if m is None else _ptr(m) for m in maps]), _ptr(ahead), C.byref(p)))
    got = np.frombuffer(_taken(L, p, n), np.uint32)
    return int(got[0]), got[2:2 + got[1]], got[2 + got[1]:]
