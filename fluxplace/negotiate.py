"""negotiate: whole-board repair rung for small dense boards with two signal layers (close ladder, opt-in).

Why: a net-by-net router leaves opens on a board whose parts fill the outline, because the last nets have no room and nothing
moves the first ones.  This rung routes every ordinary net together with negotiated congestion (PathFinder: copper may overlap at
first, overlap gets dearer until none is left) and, when `move` names parts, anneals their positions against the same router.
The search is native/negotiate.cpp, compiled once per source version into the user cache; no compiler = the rung says so.

Opt-in per board, constraints TOML (nothing here runs without `enable`):
  [flow.negotiate]
  enable = true
  move = ["C*", "R7"]              # parts it may move (glob); default none.  KiCad-locked parts and parts with locked copper on a pad never move
  swap = ["TP*"]                   # parts that may only trade places with an equal one
  near = [["C3.1", "U2.5", 1.5, 3.0]]   # pad to pad: free mm, then cost per mm.  Keeps supports at their pin
  stitch = [["GND", 1.5]]          # after a clean result: vias that tie the pours of a net together, at least so many mm apart
  threads = 8 / route_s = 60 / move_s = 0 / polish_s = 0 / seed = 1    # polish: keep a legal result, shorten `near`, drop vias
  [[flow.negotiate.area]]          # what a KiCad rule area cannot say; `name` (glob) of a rule area, or `rect` = [x0, y0, x1, y1]
  name = "bend_*"
  cross = "x"                      # tracks run only along x here (a flex bend is crossed at 90 degrees)
  track_mm = 0.15                  # track width here
  no_vias = true / no_tracks = false / no_parts = true
Every other rule (clearance, width, via, hole and edge distance) comes from the board file; rule areas count as drawn.

Fixed and never re-laid: copper of hard-locked nets (lockpolicy) and locked tracks.  The candidate is judged by the close guard."""
import fnmatch
import hashlib
import math
import os
import shutil
import subprocess

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "negotiate.cpp")
GRID_MM = 0.05              # node pitch; clearances are checked per node pair, so it only limits where a track may run
MAX_NODES = 1_500_000       # grid nodes per layer: above this one thread needs over 100 MB and an iteration takes seconds
VIA_COST_MM = 1.2           # a via costs as much as this length of track
MARGIN_MM = 0.0005          # added to the clearance: rounding to KiCad's nm


def config(cons):
    return ((cons or {}).get("flow") or {}).get("negotiate") or {}


def binary(cache=None):
    """Path of the compiled search, built when the source changed; None without a C++ compiler."""
    cxx = shutil.which("g++") or shutil.which("clang++")
    if not cxx:
        return None
    with open(SRC, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()[:12]
    d = cache or os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    exe = os.path.join(d, "negotiate-" + key)
    if not os.path.exists(exe):
        os.makedirs(d, exist_ok=True)
        tmp = f"{exe}.{os.getpid()}"
        r = subprocess.run([cxx, "-O3", "-march=native", "-std=c++17", "-pthread", "-o", tmp, SRC], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("negotiate.cpp does not compile: " + r.stderr[-300:])
        os.replace(tmp, exe)
    return exe


def _poly(pts):
    return f"{len(pts)} " + " ".join(f"{x:.4f} {y:.4f}" for x, y in pts)


def _words(names):
    """Net name -> the one word the search reads it by: two names that differ by a blank only stay two nets ("A B" beside "A_B"
    were one net to the search, and its copper went to one of them)."""
    from .autoroute import words
    return words(names)


def export(board, txt, cons, moves=True):
    """Write the search input for `board`. -> {"nets", "movable", "fixed_nets"} or {"refuse": why}."""
    import pcbnew
    from . import lockpolicy as LP
    cfg, mm = config(cons), pcbnew.ToMM
    b = pcbnew.LoadBoard(board)
    cu = [b.GetLayerName(l) for l in b.GetEnabledLayers().CuStack()]
    if len(cu) != 2:
        return {"refuse": f"{len(cu)} copper layers (2 supported)"}
    ds = b.GetDesignSettings()
    pads = [p for f in b.GetFootprints() for p in f.Pads()]
    names = {str(n) for n in b.GetNetsByName().keys() if str(n)}
    word = _words(names)
    fixed = {n for n, lv in LP.levels(names, cons, names).items() if lv == LP.HARD}
    count = {}
    for p in pads:
        if p.GetNetname():
            count[p.GetNetname()] = count.get(p.GetNetname(), 0) + 1
    nets = sorted(n for n, c in count.items() if c > 1 and n not in fixed)
    if not nets:
        return {"refuse": "no ordinary net to route"}
    cls = {}
    for p in pads:
        if p.GetNetname() in nets:
            c = p.GetNet().GetNetClassSlow()
            cls[(c.GetTrackWidth(), c.GetClearance(), c.GetViaDiameter(), c.GetViaDrill())] = p.GetNetname()
    if len(cls) != 1:
        return {"refuse": "net classes differ in width, clearance or via: " + ", ".join(sorted(cls.values()))[:80]}
    tw, clr, vd, vh = next(iter(cls))
    out = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(out, False)
    if out.OutlineCount() != 1:
        return {"refuse": f"{out.OutlineCount()} board outlines"}
    ring = lambda c: [(mm(c.CPoint(i).x), mm(c.CPoint(i).y)) for i in range(c.PointCount())]      # noqa: E731
    loops = [ring(out.Outline(0))] + [ring(out.Hole(0, k)) for k in range(out.HoleCount(0))]
    xs, ys = [p[0] for p in loops[0]], [p[1] for p in loops[0]]
    nodes = (max(xs) - min(xs)) * (max(ys) - min(ys)) / GRID_MM ** 2
    if nodes > MAX_NODES:
        return {"refuse": f"board too large for this search ({nodes / 1e6:.1f} M nodes, limit {MAX_NODES / 1e6:.1f} M)"}
    lines = [f"RULE {GRID_MM} {mm(max(clr, ds.m_MinClearance)) + MARGIN_MM:.4f} {mm(max(tw, ds.m_TrackMinWidth)) / 2:.4f} "
             f"{mm(max(vd, ds.m_ViasMinSize)) / 2:.4f} {mm(max(vh, ds.m_MinThroughDrill)) / 2:.4f} "
             f"{mm(max(ds.m_HoleClearance, ds.m_HoleToHoleMin)) + MARGIN_MM:.4f} {mm(ds.m_CopperEdgeClearance):.4f} {cfg.get('via_cost', VIA_COST_MM)}"]
    lines += ["LOOP " + _poly(p) for p in loops]
    extra, used = [dict(a) for a in cfg.get("area") or []], set()

    def area(novia, notrack, nopart, layers, pts, rows=()):
        cross = next((a["cross"] for a in rows if a.get("cross")), "-")
        width = max([float(a.get("track_mm", 0)) for a in rows] or [0.0])
        fl = [int(bool(v or any(a.get(k) for a in rows))) for v, k in ((novia, "no_vias"), (notrack, "no_tracks"), (nopart, "no_parts"))]
        lines.append(f"AREA {fl[0]} {fl[1]} {fl[2]} {cross} {width / 2:.4f} {layers} " + _poly(pts))
    for z in list(b.Zones()) + [z for f in b.GetFootprints() for z in f.Zones()]:
        if not z.GetIsRuleArea():
            continue
        rows = [a for a in extra if a.get("name") and fnmatch.fnmatchcase(z.GetZoneName(), a["name"])]
        used |= {a["name"] for a in rows}
        ly = int(z.IsOnLayer(pcbnew.F_Cu)) + 2 * int(z.IsOnLayer(pcbnew.B_Cu))
        for k in range(z.Outline().OutlineCount()):
            area(z.GetDoNotAllowVias(), z.GetDoNotAllowTracks(), z.GetDoNotAllowFootprints(), ly, ring(z.Outline().Outline(k)), rows)
    for a in extra:
        if a.get("rect"):
            x0, y0, x1, y1 = map(float, a["rect"])
            area(0, 0, 0, 3, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], [a])
        elif a.get("name") not in used:
            return {"refuse": f"[[flow.negotiate.area]] {a.get('name')}: no rule area of that name"}

    def shape(item, layer):
        ps = pcbnew.SHAPE_POLY_SET()
        item.TransformShapeToPolygon(ps, layer, 0, 2000, pcbnew.ERROR_OUTSIDE)
        return ring(ps.Outline(0)) if ps.OutlineCount() else None
    movable, refs = [], set()
    ends = {}                                           # net -> where copper that is never re-laid ends: a part standing on it stays
    for t in b.GetTracks():
        if t.IsLocked() or t.GetNetname() in fixed:
            ends.setdefault(t.GetNetname(), []).extend((q, t) for q in (t.GetStart(), t.GetEnd()))
    held_by = lambda p: any(p.HitTest(q) and any(p.IsOnLayer(y) and t.IsOnLayer(y) for y in (pcbnew.F_Cu, pcbnew.B_Cu)) for q, t in ends.get(p.GetNetname(), ()))     # noqa: E731
    for f in sorted(b.GetFootprints(), key=lambda f: (f.GetReference(), f.GetPosition().x, f.GetPosition().y)):     # KiCad's order follows the ids
        ref = f.GetReference().replace(" ", "_") or "?"
        if ref in refs:
            ref = f"{ref}~{len(refs)}"                  # duplicate or empty references (logos, holes) stay fixed parts
        refs.add(ref)
        px, py, rot = mm(f.GetPosition().x), mm(f.GetPosition().y), f.GetOrientationDegrees()
        c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
        loc = lambda q: ((q[0] - px) * c - (q[1] - py) * s, (q[0] - px) * s + (q[1] - py) * c)     # noqa: E731
        front, back = f.GetCourtyard(pcbnew.F_CrtYd), f.GetCourtyard(pcbnew.B_CrtYd)
        cy = front if front.OutlineCount() else back
        pts = [loc(q) for k in range(cy.OutlineCount()) for q in ring(cy.Outline(k))]
        box = [min(q[0] for q in pts), min(q[1] for q in pts), max(q[0] for q in pts), max(q[1] for q in pts)] if pts else [0, 0, 0, 0]
        ok = moves and bool(pts) and bool(front.OutlineCount()) and not f.IsLocked() and not f.IsFlipped() and abs(rot / 90 - round(rot / 90)) < 1e-6 \
            and any(fnmatch.fnmatchcase(ref, g) for g in (cfg.get("move") or []) + (cfg.get("swap") or [])) \
            and not any(held_by(p) for p in f.Pads())
        if ok:
            movable.append(ref)
        swap = ok and any(fnmatch.fnmatchcase(ref, g) for g in cfg.get("swap") or [])
        mov = (2 if swap else 1) if ok else (0 if front.OutlineCount() else -1)
        rows = []
        for p in f.Pads():
            ly = int(p.IsOnLayer(pcbnew.F_Cu)) + 2 * int(p.IsOnLayer(pcbnew.B_Cu))
            hole = mm(max(p.GetDrillSize().x, p.GetDrillSize().y))
            q = shape(p, pcbnew.F_Cu if ly != 2 else pcbnew.B_Cu)
            big = min(p.GetSize(pcbnew.F_Cu if ly != 2 else pcbnew.B_Cu)) >= 2 * vd and not hole and f.GetPadCount() >= 5    # the exposed pad of an IC may hold vias of its own net
            if (ly or hole) and q:
                rows.append(f"PAD {(p.GetNumber() or '_').replace(' ', '_')} {word.get(p.GetNetname(), '-')} "
                            f"{ly} {hole:.3f} {int(big)} " + _poly([loc(v) for v in q]))
        if abs(rot / 90 - round(rot / 90)) > 1e-6:
            return {"refuse": f"{ref} stands at {rot:g} degrees"}
        lines.append(f"FP {ref} {px:.4f} {py:.4f} {rot:.0f} {mov} " + " ".join(f"{v:.4f}" for v in box) + f" {len(rows)}")
        lines += rows
    held = []
    for t in b.GetTracks():
        if not (t.IsLocked() or t.GetNetname() in fixed):
            continue
        via = t.Type() == pcbnew.PCB_VIA_T
        q = shape(t, pcbnew.F_Cu if via else t.GetLayer())
        if q:
            ly = 3 if via else (1 if t.GetLayer() == pcbnew.F_Cu else 2)
            held.append(f"COPPER {word.get(t.GetNetname(), '-')} {ly} {mm(t.GetDrillValue()) if via else 0:.3f} " + _poly(q))
    lines += sorted(held)
    for a, c, free, w in cfg.get("near") or []:
        (ra, pa), (rc, pc) = a.rsplit(".", 1), c.rsplit(".", 1)
        lines.append(f"KEEP {ra} {pa} {rc} {pc} {free} {w}")
    lines += [f"STITCH {word.get(n, n.replace(' ', '_'))} {float(d)}" for n, d in cfg.get("stitch") or []]
    with open(txt, "w") as f:
        f.write("\n".join(lines) + "\n")
    return {"nets": len(nets), "movable": movable, "fixed_nets": len(fixed)}


def apply(board, sol, out):
    """Write `board` with the solution's part positions and copper to `out`; unlocked copper of the solved nets is replaced."""
    import pcbnew
    V = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))             # noqa: E731
    b = pcbnew.LoadBoard(board)
    word = _words(str(k) for k in b.GetNetsByName().keys() if str(k))
    nets = {word[str(k)]: v for k, v in b.GetNetsByName().items() if str(k)}
    fps = {f.GetReference().replace(" ", "_"): f for f in b.GetFootprints()}
    with open(sol) as f:
        rows = [ln.split() for ln in f if ln.strip()]
    laid = {w[1] for w in rows if w[0] in ("SEG", "VIA", "PATH")}
    for t in [t for t in b.GetTracks() if word.get(t.GetNetname()) in laid and not t.IsLocked()]:
        b.Delete(t)
    n, tied = {"moved": [], "tracks": 0, "vias": 0, "stitched": 0}, []
    for w in rows:
        if w[0] == "PLACE":
            f, p = fps[w[1]], V(w[2], w[3])
            if f.GetPosition() != p or round(f.GetOrientationDegrees()) % 360 != int(w[4]) % 360:
                f.SetPosition(p)
                f.SetOrientationDegrees(float(w[4]))
                n["moved"].append(w[1])
        elif w[0] == "SEG":
            t = pcbnew.PCB_TRACK(b)
            t.SetStart(V(w[3], w[4])); t.SetEnd(V(w[5], w[6])); t.SetWidth(pcbnew.FromMM(float(w[7])))      # noqa: E702
            t.SetLayer(pcbnew.B_Cu if w[2] == "1" else pcbnew.F_Cu); t.SetNet(nets[w[1]])                     # noqa: E702
            b.Add(t)
            n["tracks"] += 1
        elif w[0] in ("VIA", "STITCH"):
            v, c = pcbnew.PCB_VIA(b), nets[w[1]].GetNetClassSlow()
            ds = b.GetDesignSettings()
            v.SetPosition(V(w[2], w[3])); v.SetWidth(max(c.GetViaDiameter(), ds.m_ViasMinSize)); v.SetDrill(max(c.GetViaDrill(), ds.m_MinThroughDrill))   # noqa: E702
            v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu); v.SetNet(nets[w[1]])                                    # noqa: E702
            b.Add(v)
            if w[0] == "STITCH":
                tied.append(v)
            else:
                n["vias"] += 1
    zones = b.Zones()
    pcbnew.ZONE_FILLER(b).Fill(zones)
    if tied:                                            # a stitching via stays only where the pours of its net reach it on both layers
        def held(v, layer):
            return any(z.GetNetCode() == v.GetNetCode() and z.IsOnLayer(layer) and z.HitTestFilledArea(layer, v.GetPosition(), v.GetWidth(layer) // 2)
                       for z in zones if not z.GetIsRuleArea())
        off = [v for v in tied if not (held(v, pcbnew.F_Cu) and held(v, pcbnew.B_Cu))]
        for v in off:
            b.Delete(v)
        n["stitched"] = len(tied) - len(off)
        if off:
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.Save(out)
    return n


def saved(txt, cfg):
    """Cache path of the legal result of this very problem (parts, start places, copper, rules, `near`, seed and move settings)."""
    with open(txt, "rb") as f, open(SRC, "rb") as src:
        key = hashlib.sha1(f.read() + src.read() + repr([cfg.get(k) for k in ("seed", "move_s", "polish_s")]).encode()).hexdigest()[:16]
    d = os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    return os.path.join(d, "negotiate-" + key + ".sol")


def solve(txt, sol, cfg, budget_s=None, log=None):
    """Run the search. -> conflicts left (0 = legal copper), or None when there is no compiler."""
    exe = binary()
    if not exe:
        return None
    secs = [float(cfg.get("route_s", 60)), float(cfg.get("move_s", 0)), float(cfg.get("polish_s", 0))]
    if budget_s and sum(secs) > budget_s:
        secs = [t * budget_s / sum(secs) for t in secs]
    th = int(cfg.get("threads", 0)) or max(1, min(8, (os.cpu_count() or 4) // 4))
    p = subprocess.Popen([exe, txt, sol, str(th), f"{secs[0]:.0f}", f"{secs[1]:.0f}", str(cfg.get("seed", 1)), f"{secs[2]:.0f}"], stdout=subprocess.PIPE, text=True,
                         preexec_fn=lambda: os.nice(19))
    left = None
    for ln in p.stdout:
        if log:
            log("negotiate: " + ln.strip())
        if ln.startswith("result conflicts "):
            left = int(ln.split()[2])
    if p.wait() not in (0, 1) or left is None:
        raise RuntimeError(f"negotiate search failed (exit {p.returncode})")
    return left


def repair(base, out, cons, work, budget_s=None, log=None):
    """The rung: `out` is written only when the search ends without a conflict."""
    from . import gaps as GP
    cfg = config(cons)
    if not cfg.get("enable"):
        return {"status": "off"}
    txt, sol = os.path.join(work, "negotiate.txt"), os.path.join(work, "negotiate.sol")
    r = export(base, txt, cons)
    if r.get("refuse"):
        return {"status": "not applicable", "why": r["refuse"]}
    keep = saved(txt, cfg)
    reused = os.path.exists(keep)                        # the search is timed and not repeatable: a silkscreen edit must not cost the result
    if reused:
        shutil.copy(keep, sol)
    left = 0 if reused else solve(txt, sol, cfg, budget_s, log)
    if left is None:
        return {"status": "no C++ compiler"}
    if left:
        return {"status": "conflicts left", "conflicts": left, "nets": r["nets"]}
    GP._sidecars(base, out)
    n = apply(base, sol, out)
    if not reused:
        os.makedirs(os.path.dirname(keep), exist_ok=True)
        shutil.copy(sol, keep + f".{os.getpid()}")
        os.replace(keep + f".{os.getpid()}", keep)
    return {"status": "ran", "reused": reused, "nets": r["nets"], "moved": len(n["moved"]), "tracks": n["tracks"], "vias": n["vias"], "stitched": n["stitched"]}
