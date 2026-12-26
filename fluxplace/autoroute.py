"""autoroute: whole-board router in memory (native/autoroute.rs).  KiCad only reads the board at the start and judges the end.

Why: net-by-net routers driven through files or a Java process need hours on a dense multi-layer board and stop with opens.  This
engine lays every net at once with negotiated congestion on all signal layers, plans the copper areas of the supplies on the plane
layers with the same method, and takes every pin of a supply down to its area.  One compiled binary without dependencies, all cores.

Every number comes from the board file and the constraints:
  [preroute] signal_layers / plane_layers     which copper layers carry tracks and which carry areas
  [stackup]  layers[].weight_oz               copper weight, for the width a current needs
  [power."NET"]                               current, width and pour as power.rail() reads them; a pour gets an area
  not_pairs, [route] controlled, [rf], ...     pairs and hard-locked nets as the rest of the flow reads them
  [rf] nets / max_vias / target_z, [nets."NET"] max_vias   an RF net that comes without copper is laid first and stays: on the outer
                                              layers, at the width of its impedance, with at most that many vias, or it is left open
  [review] return_path_nets / return_via_mm   with the pairs and RF nets: a ground via stands this near to each of their layer changes
  [flow.autoroute] threads / seconds / grid_mm / rise_c / plane_gap_mm / seed   optional
  [flow.autoroute] supplies = true            the heavy supplies are planned, laid and measured first (supplyplan.py); off by default.
                                              Without supplyplan.py in the tree the route is refused ("not applicable"), not laid plainly
  [flow.autoroute] nice = 19                  how far the engine steps back for other work (0 = not at all): on a busy machine a start
                                              at 19 gets no time and ends unfinished
  [flow.autoroute] share_supply_layers = true      a layer the supply plan uses stays open to tracks round the plan's copper
  [flow.autoroute] starts = 3                 so many searches side by side, each with a seed of its own; the first clean one is taken
  [flow.autoroute] resume = "FILE.sol"        go on from what an earlier run reached; `route` leaves OUT.best.sol when it ends unclean
  [flow.autoroute] via_in_pad = ["U1.C*"]     pads (REF.PAD) that may hold a via of their net, where no other way is left. The makers must fill
                                              and cap them: only with [fab] filled_vias = true, and they are marked so on the board
  [flow.autoroute] loosen = true              pairs an earlier stage laid lead the search but may move; the pair check judges them again
  [[flow.autoroute.fill]] net / layers / rect / clearance_mm      a supply that fills what the tracks leave free of a signal layer
  [flow.autoroute] supply_from_a = 1.5        a pour supply of this current or more is planned
  [flow.autoroute] supply_cell_mm = 0.25      grid of the supply plan; a finer one reaches between the pins of small packages
  plating of the via barrel                   from the fab capabilities, as power.rail() reads it: the current one via carries
  least number of spokes of a pad             from the board's rules: a pad an area cannot give that many is kept out of the area

Supplies from 1.5 A on are measured after the last step: the narrowest cut of the copper that really joins their main parts
(areas on every layer by their weight, vias by their barrel), as `width NET: needs X mm, reaches Y mm`.  `width_short` in the
result counts the supplies that stay below their need; "not possible at these pads" marks those whose pads cannot take more.

Planned ways (repair(..., traces=...), TRACE rows of the input) are a start, never a lock: a net whose plan joins all its pads over
free ground is laid as planned and is from then on a track like any other, searched anew where it lies across another net; a plan
that does not leads the first search of its net.  Ends of a plan that reach no pad are cut off before it is laid; a plan with a
loop, or one narrower than its net's class asks for now, only leads.  `planned N nets: ...` says how many of each.  Without
them nothing changes.
"""
import collections
import fnmatch
import hashlib
import math
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading

SRC =os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "autoroute.rs")
GROUND = re.compile(r"^((GND|AGND|PGND|DGND|VSS|EARTH)\w*|0V(_\w*)?)$", re.I)         # leaf name; 0V9 is a supply


def is_ground(net):
    return bool(GROUND.match(net.rsplit("/", 1)[-1]))


def nets_plus(count, *out):
    """Nets X+ whose partner X- is there too, both with a connection to make; not supplies, laid nets or declared single nets."""
    ok = lambda n: count.get(n, 0) > 1 and not is_ground(n) and not any(n in o for o in out)       # noqa: E731
    return sorted(n for n in count if n.endswith("+") and ok(n) and ok(n[:-1] + "-"))


def _tie_parts(f, ps, k, ring):
    """[(net, points)] of a net-tie bar: the half beside the pads of each of its two nets belongs to that net, as KiCad's check sees it
    for copper. For holes it sees the whole bar without a net (the `NOHOLE` row). Anything else that is drawn in copper has no net."""
    import pcbnew
    whole, mm = [("", ring(ps.Outline(k)))], pcbnew.ToMM
    at = {}
    for p in f.Pads() if f is not None and f.IsNetTie() else []:
        at.setdefault(p.GetNetname(), []).append((p.GetPosition().x, p.GetPosition().y))
    if len(at) != 2 or not all(any(ps.Collide(pcbnew.VECTOR2I(*xy)) for xy in v) for v in at.values()):
        return whole
    (na, a), (nc, c) = ((n, tuple(sum(q[i] for q in v) / len(v) for i in (0, 1))) for n, v in at.items())
    m, far = ((a[0] + c[0]) / 2, (a[1] + c[1]) / 2), pcbnew.FromMM(100)
    ln = math.hypot(a[0] - c[0], a[1] - c[1])
    if mm(int(ln)) < 0.2:
        return whole
    out = []
    for net, p, q in ((na, a, c), (nc, c, a)):
        u = ((p[0] - q[0]) / ln, (p[1] - q[1]) / ln)
        s = (m[0] + u[0] * pcbnew.FromMM(0.1), m[1] + u[1] * pcbnew.FromMM(0.1))
        half = pcbnew.SHAPE_POLY_SET()
        half.NewOutline()
        for i, j in ((0, -1), (1, -1), (1, 1), (0, 1)):
            half.Append(int(s[0] + far * (i * u[0] - j * u[1])), int(s[1] + far * (i * u[1] + j * u[0])))
        half.BooleanIntersection(ps)
        out += [(net, ring(half.Outline(i))) for i in range(half.OutlineCount())]
    return out


def config(cons):
    return ((cons or {}).get("flow") or {}).get("autoroute") or {}


def _cpu():
    """A short word for the processor the engine is compiled for (target-cpu=native): a cache folder shared by two machines must
    not hand one the binary of the other."""
    try:
        with open("/proc/cpuinfo") as f:
            what = next((ln.split(":", 1)[1] for ln in f if ln.split(":")[0].strip() in ("flags", "Features")), "")
    except OSError:
        what = ""
    return hashlib.sha1((what or platform.machine() + platform.processor()).encode()).hexdigest()[:6]


def binary(cache=None):
    """Path of the compiled engine, built when the source changed; None without a Rust compiler."""
    rc = shutil.which("rustc") or next((p for p in [os.path.expanduser("~/.cargo/bin/rustc")] if os.path.exists(p)), None)
    if not rc:
        return None
    with open(SRC, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()[:12]
    d = cache or os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    exe = os.path.join(d, f"autoroute-{key}-{_cpu()}")
    if not os.path.exists(exe):
        os.makedirs(d, exist_ok=True)
        # a folder of its own: rustc names its object files after the output, and two first builds at once (same process number in
        # two containers on one cache) wrote into each other's files
        with tempfile.TemporaryDirectory(dir=d) as own:
            tmp = os.path.join(own, "autoroute")
            r = subprocess.run([rc, "--edition", "2021", "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "panic=abort", "-o", tmp, SRC], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("autoroute.rs does not compile: " + r.stderr[-2000:])
            os.replace(tmp, exe)
    return exe


def _poly(pts):
    return f"{len(pts)} " + " ".join(f"{x:.4f} {y:.4f}" for x, y in pts)


def _windows(pcbnew, b, ids, drawn, name, ring, least, cons=None):
    """OPEN rows: the windows in the solder mask. KiCad refuses copper of two nets bare in one window, so a window is shut for
    every net but the one of its pad; a window without copper of its own (a drawn one, a pad on the mask only) has `*` and takes
    the net of what lies under it. A pad's window that reaches no further than the smallest clearance needs no row.
    A window that `[thermal.NAME] mask_open` makes again round the finished copper (thermal.recut) shuts nothing."""
    from . import thermal as TH
    later = [sp for sp in TH.blocks(cons or {}, pre=False) if sp["mask"]]
    rows, more = [], pcbnew.ToMM(b.GetDesignSettings().m_SolderMaskToCopperClearance)
    sides = [(pcbnew.F_Mask, 0), (pcbnew.B_Mask, len(ids) - 1)]
    for f in b.GetFootprints():
        if f.AllowSolderMaskBridges():
            continue
        for p in f.Pads():
            for m, i in sides:
                copper = p.IsOnLayer(ids[i]) and p.GetAttribute() != pcbnew.PAD_ATTRIB_NPTH
                grow = pcbnew.ToMM(p.GetSolderMaskExpansion(ids[i])) + more
                if not p.IsOnLayer(m) or copper and grow <= least:
                    continue
                ps = pcbnew.SHAPE_POLY_SET()
                p.TransformShapeToPolygon(ps, ids[i] if copper else m, pcbnew.FromMM(max(grow, 0)), pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
                if ps.OutlineCount():
                    rows.append(f"OPEN {name(p.GetNetname()) if copper else '*'} {1 << i} " + _poly(ring(ps.Outline(0))))
    for d, f, _ in drawn:
        for m, i in sides:
            if isinstance(d, pcbnew.ZONE) or not d.IsOnLayer(m) or f is not None and f.AllowSolderMaskBridges():
                continue
            if f is None and any(TH._covered(pcbnew, d, sp) for sp in later):
                continue
            ps = pcbnew.SHAPE_POLY_SET()
            d.TransformShapeToPolygon(ps, m, pcbnew.FromMM(more), pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
            ps.Simplify()                                    # a filled shape and its line are one window
            rows += [f"OPEN * {1 << i} " + _poly(ring(ps.Outline(k))) for k in range(ps.OutlineCount())]
    return rows


NOT_COPPER = ("silk_clearance", "courtyard_clearance", "text_height", "text_thickness", "length", "skew")   # other stages keep these
LEAST = {"clearance": "m_MinClearance", "track_width": "m_TrackMinWidth", "hole_clearance": "m_HoleClearance", "hole_to_hole": "m_HoleToHoleMin",
         "edge_clearance": "m_CopperEdgeClearance", "via_diameter": "m_ViasMinSize", "annular_width": "m_ViasMinAnnularWidth"}
UNIT = {"mm": 1.0, "um": 0.001, "mil": 0.0254, "in": 25.4}


def unread_rules(board, least):
    """Custom rules beside the board (.kicad_dru) that the engine would break. It knows the board's own least values (`least`, mm by
    kind) and the net classes, nothing else: a rule that only lowers a minimum is kept anyway, every other rule on copper is named.
    -> names, or None when the file cannot be read."""
    path = os.path.splitext(board)[0] + ".kicad_dru"
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            text = "".join(ln for ln in f if not ln.lstrip().startswith("#"))
    except (OSError, UnicodeDecodeError):
        return None
    bare = re.sub(r'"(?:[^"\\]|\\.)*"', '""', text)
    if bare.count("(") != bare.count(")") or bare.count('"') % 2:
        return None

    def kept(kind, rest):
        if kind in NOT_COPPER:
            return True
        vals = re.findall(r"\(\s*(\w+)\s+([^()]*)\)", rest)
        nums = [re.fullmatch(r"\s*([0-9.]+)\s*(mm|um|mil|in)\s*", v) for _, v in vals]
        return (kind in least and bool(vals) and all(k == "min" for k, _ in vals) and all(nums)
                and all(float(m.group(1)) * UNIT[m.group(2)] <= least[kind] + 1e-6 for m in nums))

    names = []
    for part in re.split(r"\(\s*rule\b", text)[1:]:
        name = re.match(r'\s*("(?:[^"\\]|\\.)*"|[^\s()]+)', part)
        found = re.findall(r"\(\s*constraint\s+([a-z_]+)((?:[^()]|\([^()]*\))*)\)", part)
        if not name or not found or not all(kept(k, rest) for k, rest in found):
            names.append(name.group(1).strip('"') if name else "?")
    return names


def rf_rules(board, cons, nets, outer, home):
    """{net: (width mm or None, most vias, layers)} for the RF nets among `nets`, which the engine lays itself: outer layers only, the
    width that gives the impedance there (rfroute.widths), the via limit of the constraints. The engine lays a net at one width: a
    layer whose width differs from that of the layer with most of the net's pads (`home`) is left out."""
    from . import qualaudit as QA, review as RV, rfroute as RFR
    listed = set((cons.get("rf") or {}).get("nets") or [])
    nets = [n for n in nets if n in listed or RV.is_rf(n)]
    if not nets or not outer:
        return {}
    tol = float((cons.get("rf") or {}).get("width_tol_mm", 0.02))
    out = {}
    for n, r in RFR.widths(board, cons, nets, outer).items():
        per = {k: v["w"] for k, v in r["layers"].items()}
        w = per.get(home.get(n), next(iter(per.values()), None))
        out[n] = (w, QA.via_limit(cons, n)[0], [k for k in outer if not per or abs(per.get(k, 1e9) - w) <= tol])
    return out


UNEVEN_MOST = 10.0                      # mm, also where the limit allows more
PS_PER_MM = 7.0                          # a slow inner layer: a limit in ps is never taken for too much length


def _uneven_mm(cons, net):
    """How much the legs of a pair may differ in length on the board (mm), a tenth below its hard limit; None without one."""
    from . import constraints as C, pairaudit as PA
    ps = PA.ps_budget(cons, net)
    try:
        most = ps[1] / PS_PER_MM if ps else C.skew_max_source(cons or {}, net)[0]
    except ValueError:
        return None
    return None if most is None else min(UNEVEN_MOST, 0.9 * most)


def declared_pairs(names, cons):
    """[(P net, N net)] of the nets under a `[pairs.PREFIX]` table whose names differ in the last P / N only."""
    from . import constraints as C
    pre, no = tuple(k for k, v in (cons.get("pairs") or {}).items() if isinstance(v, dict)), C.not_pairs(cons)
    return [(n, n[:-1] + "N") for n in sorted(names) if n and pre and n.startswith(pre) and n[-1] == "P" and n[:-1] + "N" in names
            and not {n, n[:-1] + "N"} & set(no)]


def export(board, txt, cons, traces=None):
    """Write the engine's input for `board` (read only). -> counts, or {"refuse": why}.  `traces`: planned ways to start from,
    [(net, width mm, [(layer, x mm, y mm), ...]), ...] in the board's own coordinates."""
    import pcbnew
    cfg, mm = config(cons), pcbnew.ToMM
    b = pcbnew.LoadBoard(board)
    ids = list(b.GetEnabledLayers().CuStack())
    names = [b.GetLayerName(i) for i in ids]
    from . import constraints as C, graph as G, lockpolicy as LP, power as PW, preroute as PR, returnpath as RP, routediag as RD
    signal, planes = PR.layer_split(RD.load(board), cons)
    pre = cons.get("preroute") or {}
    if isinstance(pre.get("plane_layers"), list):                    # a layer in neither list carries nothing of ours
        planes = [n for n in names if n in pre["plane_layers"]]
    oz = {r.get("name"): r.get("weight_oz", 1) for r in (cons.get("stackup") or {}).get("layers") or [] if r.get("type") == "copper"}
    ds = b.GetDesignSettings()
    dc = ds.m_NetSettings.GetDefaultNetclass()
    vd, vh = max(dc.GetViaDiameter(), ds.m_ViasMinSize), max(dc.GetViaDrill(), ds.m_MinThroughDrill)
    lines = [f"RULE {cfg.get('grid_mm', 0.1)} {mm(vd):.4f} {mm(vh):.4f} {mm(ds.m_HoleClearance):.4f} {mm(ds.m_HoleToHoleMin):.4f} "
             f"{mm(ds.m_CopperEdgeClearance):.4f} {cfg.get('plane_gap_mm', 0.2)} {cfg.get('rise_c', 10)} {PW._plating_um() / 1000:g} "
             f"{ds.m_MinResolvedSpokes}"]
    for i, n in enumerate(names):
        lines.append(f"LAYER {n} {'P' if n in planes else 'S' if n in signal else 'X'} {oz.get(n, 1)}")
    out = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(out, False)
    if out.OutlineCount() != 1:
        return {"refuse": f"{out.OutlineCount()} board outlines"}
    unread = unread_rules(board, {k: mm(getattr(ds, a)) for k, a in LEAST.items()})
    if unread is None or unread:
        dru = os.path.basename(os.path.splitext(board)[0] + ".kicad_dru")
        return {"refuse": f"{dru} cannot be read" if unread is None else f"rules in {dru} the engine does not keep: " + ", ".join(unread)[:120]}
    if any(z.IsLocked() and not z.GetIsRuleArea() and not z.IsTeardropArea() for z in b.Zones()):
        return {"refuse": "locked copper areas: the engine lays all areas itself"}
    held = {z.GetNetname() for z in b.Zones() if not z.GetIsRuleArea() and not z.IsTeardropArea() and z.GetNetname()}
    rails = {n: PW.rail(cons, n, layers=len(names)) or {} for n in cons.get("power") or {}}
    lost = sorted(n for n in held if not planes or not (is_ground(n) or (rails.get(n) or {}).get("pour")))
    if lost:
        return {"refuse": "copper areas the engine would not lay again (no plane layer, or not a pour in [power]): " + ", ".join(lost)[:120]}
    ring = lambda c: [(mm(c.CPoint(i).x), mm(c.CPoint(i).y)) for i in range(c.PointCount())]      # noqa: E731
    lines += ["LOOP " + _poly(ring(out.Outline(0)))] + sorted("LOOP " + _poly(ring(out.Hole(0, k))) for k in range(out.HoleCount(0)))
    pads = [(f, p) for f in b.GetFootprints() for p in f.Pads()]
    count = {}
    for _, p in pads:
        count[p.GetNetname()] = count.get(p.GetNetname(), 0) + 1
    size = lambda n: count.get(n, 0)                                                              # noqa: E731
    grounds = sorted((n for n in count if n and is_ground(n) and size(n) > 3), key=size, reverse=True)
    every = {str(n) for n in b.GetNetsByName().keys() if str(n)}
    laid = {t.GetNetname() for t in b.GetTracks()}
    hard = {n for n in every if LP.level(n, cons, every) == LP.HARD}
    fixed = hard & laid                                              # RF, gated pairs, controlled nets: copper that is there stays
    word = words(every)
    name = lambda n: "-" if not n or n in fixed else word[n]                                      # noqa: E731
    pairs = {}
    for a, c in G.diff_pairs(sorted(n for n in count if n and size(n) > 1 and n not in fixed), exclude=C.not_pairs(cons)).items():
        pairs[a], pairs[c] = c, a
    for a, c in declared_pairs(count, cons):                          # "RXP" / "RXN": no name rule finds them, the constraints say it
        if not {a, c} & (set(pairs) | fixed) and min(size(a), size(c)) > 1:
            pairs[a], pairs[c] = c, a
    for a in nets_plus(count, fixed, rails, C.not_pairs(cons)):       # X+ / X- as KiCad pairs them
        pairs[a], pairs[a[:-1] + "-"] = a[:-1] + "-", a
    nets = sorted(n for n in count if n and n not in fixed)
    least = min([mm(max(b.FindNet(n).GetNetClassSlow().GetClearance(), ds.m_MinClearance)) for n in nets] or [0])
    back = RP.controlled_nets({"net_pads": dict.fromkeys(nets)}, cons)   # these want a ground via beside every change of reference plane
    outer = [n for n in names if n in signal and n in ("F.Cu", "B.Cu")]
    on = {n: collections.Counter() for n in nets if n in hard}
    for _, p in pads:
        if p.GetNetname() in on:
            on[p.GetNetname()].update(k for k, i in zip(names, ids) if k in outer and p.IsOnLayer(i))
    rf = rf_rules(board, cons, sorted(on), outer, {n: c.most_common(1)[0][0] for n, c in on.items() if c})
    for n in nets:
        c = b.FindNet(n).GetNetClassSlow()
        w, cl = mm(max(c.GetTrackWidth(), ds.m_TrackMinWidth)), mm(max(c.GetClearance(), ds.m_MinClearance))
        q = rails.get(n) or {}
        amps = q.get("current_a") or 0
        if q.get("width_source") == "[power] width_mm":
            w = max(w, q["track_mm"])
        kind = "G" if n in grounds else "P" if q.get("pour") else "S"
        gap = 0
        if n in pairs and c.HasDiffPairWidth() and c.HasDiffPairGap():
            w, gap = mm(max(c.GetDiffPairWidth(), ds.m_TrackMinWidth)), mm(c.GetDiffPairGap())
        # the via of the net's own class, where it is another than the board's: two more words at the end of the row
        own = max(c.GetViaDiameter(), ds.m_ViasMinSize), max(c.GetViaDrill(), ds.m_MinThroughDrill)
        via = f" {mm(own[0]):.4f} {mm(own[1]):.4f}" if own != (vd, vh) else ""
        if n in rf and kind == "S":                                  # an RF net without copper: its width, its vias, its layers
            w = max(rf[n][0] or w, mm(ds.m_TrackMinWidth))
            via = f"{via or ' 0 0'} {rf[n][1]} {sum(1 << names.index(k) for k in rf[n][2])}"
        lines.append(f"NET {word[n]} {kind} {w:.4f} {cl:.4f} {amps:.3f} {word[pairs[n]] if n in pairs else '-'} {gap:.4f} "
                     f"{RP.return_via_limit(cons) if kind == 'S' and n in back else 0:g}" + via)
    for n in sorted(set(pairs) & set(word)):
        if (mm_even := _uneven_mm(cons, n)) is not None:
            lines.append(f"EVEN {word[n]} {mm_even:.3f}")
    big_min, first = 2 * vd, len(lines)
    inpad = (((cons or {}).get("flow") or {}).get("autoroute") or {}).get("via_in_pad") or []
    if inpad and not ((cons or {}).get("fab") or {}).get("filled_vias"):
        raise ValueError("[flow.autoroute] via_in_pad needs [fab] filled_vias = true: a hole in a solder pad has to be filled and capped by the maker")
    for f, p in pads:
        ps, rows = pcbnew.SHAPE_POLY_SET(), []
        hole = [mm(v) for v in (p.GetDrillSize().x, p.GetDrillSize().y)]
        npth = p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH
        mask = sum(1 << i for i, l in enumerate(ids) if p.IsOnLayer(l)) if not npth else 0
        if not mask and not max(hole):
            continue
        if npth:
            r, q = max(hole) / 2, p.GetPosition()
            pts = [(mm(q.x) + r * math.cos(a * math.pi / 12), mm(q.y) + r * math.sin(a * math.pi / 12)) for a in range(24)]
        else:
            l = next(l for i, l in enumerate(ids) if mask >> i & 1)
            p.TransformShapeToPolygon(ps, l, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
            pts = ring(ps.Outline(0))
        big = not max(hole) and f.GetPadCount() >= 5 and min(p.GetSize(ids[0] if mask & 1 else ids[-1])) >= big_min
        big |= not max(hole) and any(fnmatch.fnmatch(f"{f.GetReference()}.{p.GetNumber()}", q) for q in inpad)
        lines.append(f"PAD {f.GetReference().replace(' ', '_') or '?'} {(p.GetNumber() or '_').replace(' ', '_')} {name(p.GetNetname())} {mask} "
                     f"{max(hole):.3f} {int(big)} {mm(p.GetPosition().x):.4f} {mm(p.GetPosition().y):.4f} " + _poly(pts) + _spoke(pcbnew, f, p, npth))
    for z in list(b.Zones()) + [z for f in b.GetFootprints() for z in f.Zones()]:
        if z.GetIsRuleArea() and z.GetZoneName() != NOFILL:
            m = sum(1 << i for i, l in enumerate(ids) if z.IsOnLayer(l))
            for k in range(z.Outline().OutlineCount()):
                lines.append(f"AREA {int(z.GetDoNotAllowVias())} {int(z.GetDoNotAllowTracks())} {m} " + _poly(ring(z.Outline().Outline(k))))
    for t in b.GetTracks():
        if t.IsLocked() or t.GetNetname() in fixed:
            via = t.Type() == pcbnew.PCB_VIA_T
            ps = pcbnew.SHAPE_POLY_SET()
            t.TransformShapeToPolygon(ps, ids[0] if via else t.GetLayer(), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
            m = (1 << len(ids)) - 1 if via else 1 << ids.index(t.GetLayer())
            c = t.GetPosition() if via else t.GetCenter()
            lines.append(f"PAD @lock _ {name(t.GetNetname())} {m} {mm(t.GetDrillValue()) if via else 0:.3f} 0 {mm(c.x):.4f} {mm(c.y):.4f} " + _poly(ring(ps.Outline(0))))
    for z in b.Zones():                                    # a teardrop is copper of the track it widens, no area to lay again
        if z.IsTeardropArea() and _stays(b, z, fixed):
            c = z.GetBoundingBox().GetCenter()
            for i in [i for i, l in enumerate(ids) if z.IsOnLayer(l)]:
                for k in range(z.Outline().OutlineCount()):
                    o = _poly(ring(z.Outline().Outline(k)))
                    lines.append(f"PAD @lock _ {name(z.GetNetname())} {1 << i} 0 0 {mm(c.x):.4f} {mm(c.y):.4f} " + o)
    drawn = [(d, None, "") for d in b.GetDrawings()] + [(d, f, "") for f in b.GetFootprints() for d in f.GraphicalItems()]
    drawn += [(z, None, z.GetNetname()) for f in b.GetFootprints() for z in f.Zones() if not z.GetIsRuleArea()]
    for d, f, net in drawn:                                             # copper that is no pad: antennas, net-tie shapes, logos, text
        for i, l in enumerate(ids):
            if not d.IsOnLayer(l):
                continue
            ps = pcbnew.SHAPE_POLY_SET()
            if isinstance(d, pcbnew.ZONE):
                ps = pcbnew.SHAPE_POLY_SET(d.Outline())
            else:
                d.TransformShapeToPolygon(ps, l, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
            for k in range(ps.OutlineCount()):
                c = d.GetPosition()
                parts = _tie_parts(f, ps, k, ring)
                for n, o in parts:
                    lines.append(f"PAD @copper _ {name(n or net)} {1 << i} 0 0 {mm(c.x):.4f} {mm(c.y):.4f} " + _poly(o))
                if any(n for n, _ in parts):                         # for KiCad's hole check the bar has no net: no drill beside it
                    lines.append("NOHOLE " + _poly(ring(ps.Outline(k))))
    lines += _windows(pcbnew, b, ids, drawn, name, ring, least, cons)
    # the same board gives the same input: KiCad hands out parts, tracks and shapes in an order that a mere save can change, and
    # the engine's result follows the order of its rows
    lines[first:] = sorted(lines[first:])
    # a planned way of a net that is laid here, in the order given; a net that keeps its copper or is not on the board has none
    lines += [f"TRACE {word[n]} {w:.4f} " + " ".join(f"{layer} {x:.4f} {y:.4f}" for layer, x, y in pts)
              for n, w, pts in traces or () if n in word and n not in fixed and len(pts) > 1]
    with open(txt, "w") as f:
        f.write("\n".join(lines) + "\n")
    return {"nets": len(nets), "pads": len(pads), "signal": signal, "planes": planes, "grounds": grounds, "pairs": len(pairs) // 2,
            "kept": sorted(fixed), "hard_laid": sorted(n for n in hard - laid if size(n) > 1), "word": word}


def _stays(b, z, kept):
    """A teardrop stays where the track it widens stays: on a kept net, and where a locked track or via of its net lies in it or
    crosses its outline. Else it goes with its track, as every area goes."""
    import pcbnew
    if z.GetNetname() in kept:
        return True
    o = z.Outline()
    rims = [[(c.CPoint(i).x, c.CPoint(i).y) for i in range(c.PointCount())] for c in (o.Outline(k) for k in range(o.OutlineCount()))]
    side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])           # noqa: E731

    def meets(p, q):
        for rim in rims:
            for c, d in zip(rim, rim[1:] + rim[:1]):
                s = side(p, q, c), side(p, q, d), side(c, d, p), side(c, d, q)
                if any(s) and s[0] * s[1] <= 0 and s[2] * s[3] <= 0:
                    return True
        return False
    for t in b.GetTracks():
        if t.IsLocked() and t.GetNetCode() == z.GetNetCode() and (t.Type() == pcbnew.PCB_VIA_T or z.IsOnLayer(t.GetLayer())):
            p, q = t.GetStart(), t.GetEnd()
            if o.Contains(p) or o.Contains(q) or meets((p.x, p.y), (q.x, q.y)):
                return True
    return False


def words(names):
    """Net name -> the one word the engine reads it by. Blanks become '_'; a name that would then read like another net, or like the
    '-' of no net, gets '~' behind it until it stands alone ("A B" beside "A_B" were one net to the engine, and so shorted)."""
    out, used = {}, {"-"}
    for n in sorted(set(names), key=lambda n: (re.sub(r"\s", "_", n) != n, n)):          # a name that is a word already keeps it
        w = re.sub(r"\s", "_", n)
        while w in used:
            w += "~"
        used.add(w)
        out[n] = w
    return out


FINEST_MM = 0.05


def solve(txt, sol, cfg, budget_s=None, log=None):
    """Run the engine. -> the numbers of its result line as a dict, or None without a compiler.
    Pins that fall between the grid points (`blind`) ask for a finer grid: half the step is tried and the better result stays."""
    exe = binary()
    if not exe:
        return None
    bad = lambda r: (r["conflicts"] + r["sealed"] + r["rule_errors"] + r["blind"], r["open"])     # noqa: E731
    best = _starts(exe, txt, sol, cfg, budget_s, log)
    left = (budget_s or 1e9) - best["time"]
    with open(txt) as f:
        rule, rest = f.read().split("\n", 1)
    step = float(rule.split()[1])
    while best["blind"] and step / 2 >= FINEST_MM - 1e-9 and left > 4 * best["time"]:
        step /= 2
        fine = {k: f"{k}.fine" for k in (txt, sol)}
        with open(fine[txt], "w") as f:
            f.write(" ".join(["RULE", f"{step:g}"] + rule.split()[2:]) + "\n" + rest)
        r = _run(exe, fine[txt], fine[sol], cfg, left, log)
        left -= r["time"]
        if bad(r) < bad(best):
            best = dict(r, grid_mm=step)
            os.replace(fine[sol], sol)
    return best


def _starts(exe, txt, sol, cfg, budget_s, log):
    """`[flow.autoroute] starts = N`: the engine N times side by side, each with a seed of its own.  The first clean one ends the
    others; without one the best stays."""
    n = int(cfg.get("starts") or 1)
    if n < 2:
        return _run(exe, txt, sol, cfg, budget_s, log)
    from concurrent.futures import ThreadPoolExecutor, as_completed
    clean = lambda r: not (r["conflicts"] or r["sealed"] or r["rule_errors"] or r["blind"])         # noqa: E731
    seed, end, best = int(cfg.get("seed") or 1), threading.Event(), None

    def one(k):
        say = log and (lambda m: log(m.replace("autoroute: ", f"autoroute {seed + k}: ", 1)))
        return k, _run(exe, txt, f"{sol}.{k}", dict(cfg, seed=seed + k), budget_s, say, end)
    with ThreadPoolExecutor(n) as pool:
        for f in as_completed([pool.submit(one, k) for k in range(n)]):
            k, r = f.result()
            if r is None:                                              # ended, since another start was clean
                continue
            rank = (r["conflicts"] + r["sealed"] + r["blind"], r["rule_errors"], r["open"])
            if best is None or rank < best[0]:
                best = (rank, k, dict(r, seed=seed + k))
            if clean(r):
                end.set()
    os.replace(f"{sol}.{best[1]}", sol)
    if os.path.exists(f"{sol}.{best[1]}.state"):
        os.replace(f"{sol}.{best[1]}.state", sol + ".state")
    return best[2]


def walled(board, cons, out=(), work=None):
    """The connections the FIXED copper of `board` (locked tracks and vias, pads, keep-outs) leaves no way at all, however the rest
    is laid: what no router can make -> {"NET" or "NET REF.PIN"}.  The nets `out` are not asked."""
    import tempfile
    exe = binary()
    with tempfile.TemporaryDirectory(prefix="walled-", dir=work) as wd:
        txt = os.path.join(wd, "in.txt")
        r = export(board, txt, cons)
        if r.get("refuse") or not exe:
            return set()
        off = {r["word"].get(n, n) for n in out}
        with open(txt) as f:
            rows = [ln.split() for ln in f if ln.strip()]
        for w in rows:
            if w[0] == "NET" and w[1] in off:
                w[2] = "F"
        with open(txt, "w") as f:
            f.write("\n".join(" ".join(w) for w in rows) + "\n")
        s = _run(exe, txt, os.path.join(wd, "out.sol"), dict(config(cons), probe=1, iters=8), 60, None)
    real = {w: n for n, w in r["word"].items()}
    found = [ln.split()[1:3] for ln in s["notes"] if ln.startswith("sealed ")]
    return {real.get(n, n) if at == n else f"{real.get(n, n)} {at}" for n, at in found}


def _run(exe, txt, sol, cfg, budget_s, log, end=None):
    """One start of the engine -> its result; None when `end` (an Event) was set before it was done."""
    args = [f"{k}={v}" for k, v in (("secs", min(float(cfg.get("seconds", 120)), budget_s or 1e9)), ("threads", cfg.get("threads") or max(1, min(8, (os.cpu_count() or 4) // 4))), ("seed", cfg.get("seed"))) if v is not None]
    args += [f"{k}={cfg[k]}" for k in ("probe", "iters") if cfg.get(k)] + (["resume=1"] if cfg.get("resume") else [])
    p = subprocess.Popen([exe, txt, sol] + args, stdout=subprocess.PIPE, text=True, preexec_fn=lambda: os.nice(int(cfg.get("nice", 19))))
    stop = threading.Timer(float(args[0][5:]) + 120, p.kill)         # the engine watches its own time; this is for one that hangs
    stop.daemon = True
    stop.start()
    if end:
        threading.Thread(target=lambda: end.wait() and p.poll() is None and p.kill(), daemon=True).start()
    res, notes = None, []
    for ln in p.stdout:
        if log:
            log("autoroute: " + ln.rstrip())
        w = ln.split()
        if w and w[0] in ("open", "sealed", "conflict", "width", "pair", "return", "stopped", "planned", "state:"):
            notes.append(ln.strip())
        if w and w[0] == "result":
            res = {k: float(v) for k, v in re.findall(r"([a-z_]+) (-?[0-9.]+)", ln[7:])}
    code = p.wait()
    stop.cancel()
    if end and end.is_set() and (code or res is None):
        return None
    if code or res is None:
        raise RuntimeError(f"autoroute engine failed (exit {p.returncode})")
    return dict(res, notes=notes)


# The areas apply() draws, in mm: the gap of a thermal relief round a pad, the width of one spoke, the narrowest copper an area
# keeps; and how the ground joins its pads. The engine counts spokes with the same numbers (RELIEF, SPOKE, THIN in autoroute.rs).
# A placer reads them here to keep sides of a pad free for its spokes.
POUR = {"gap": 0.2, "spoke": 0.3, "min": 0.2, "connect": "thermal"}
NOFILL = "fluxplace-no-area"      # the rule areas apply() draws round pads that would get too few spokes; each apply() makes them anew


def _spoke(pcbnew, f, p, npth):
    """The last word of a PAD row: the angle of the pad's first spoke on the board (0 to 90 degrees, y down), -1 for a pad that areas
    join solid whatever the area says, -2 for one they do not join.  Nothing for a hole without copper."""
    if npth:
        return ""
    how = p.GetLocalZoneConnection()
    if how == pcbnew.ZONE_CONNECTION_INHERITED:
        how = f.GetLocalZoneConnection()
    if how == pcbnew.ZONE_CONNECTION_NONE:
        return " -2"
    if how == pcbnew.ZONE_CONNECTION_FULL or (how == pcbnew.ZONE_CONNECTION_THT_THERMAL and not p.HasHole()):
        return " -1"
    return f" {-(p.GetOrientation().AsDegrees() + p.GetThermalSpokeAngleDegrees()) % 90:.2f}"


def _seat(b, tracks):
    """A track that ends on the rim of a pad is led on until its whole end lies in the pad, and one that ends in a via beside the
    centre is led to the centre: all of it copper that lies in the pad or the via already.  KiCad does not count every end on a rim
    as joined.  -> how many ends"""
    import pcbnew
    mm, cell, on = pcbnew.ToMM, lambda q: (int(pcbnew.ToMM(q.x)), int(pcbnew.ToMM(q.y))), collections.defaultdict(list)
    for p in b.GetPads():
        if p.GetNetname() and not p.HasHole():
            bb = p.GetBoundingBox()
            for x in range(int(mm(bb.GetLeft())) - 1, int(mm(bb.GetRight())) + 2):
                for y in range(int(mm(bb.GetTop())) - 1, int(mm(bb.GetBottom())) + 2):
                    on[x, y].append(p)
    vias, n = collections.defaultdict(list), 0
    for v in b.GetTracks():
        if v.GetClass() == "PCB_VIA":
            vias[cell(v.GetPosition())].append(v)

    def lead(t, a, c):
        s = pcbnew.PCB_TRACK(b)
        s.SetStart(a); s.SetEnd(c); s.SetWidth(t.GetWidth()); s.SetLayer(t.GetLayer()); s.SetNet(t.GetNet())      # noqa: E702
        b.Add(s)
    done, far = set(), collections.defaultdict(list)                   # far: where the tracks that meet at a point lead to
    for t in tracks:
        for e, o in ((t.GetStart(), t.GetEnd()), (t.GetEnd(), t.GetStart())):
            far[e.x, e.y, t.GetLayer(), t.GetNetCode()].append(o)
    for t in tracks:
        for e in (t.GetStart(), t.GetEnd()):
            key = (e.x, e.y, t.GetLayer(), t.GetNetCode())
            if key in done:
                continue
            done.add(key)
            cx, cy = cell(e)
            near = [v for x in (-1, 0, 1) for y in (-1, 0, 1) for v in vias.get((cx + x, cy + y), ()) if v.GetNetCode() == t.GetNetCode()]
            near = [v for v in near if (v.GetPosition() - e).EuclideanNorm() < v.GetWidth(t.GetLayer()) / 2]
            if near:
                if all(v.GetPosition() not in (e, *far[key]) for v in near) and t.GetWidth() <= near[0].GetWidth(t.GetLayer()):
                    lead(t, e, near[0].GetPosition())
                    n += 1
                continue
            for p in on.get((cx, cy), ()):
                if p.GetNetCode() != t.GetNetCode() or not p.IsOnLayer(t.GetLayer()):
                    continue
                shape = p.GetEffectiveShape(t.GetLayer())              # what KiCad joins by; a ring drawn as a polygon is not its whole area
                joined = lambda q: p.HitTest(q) and shape.Collide(q, t.GetWidth() // 2)                                       # noqa: E731, B023
                if any(joined(o) for o in (e, *far[key])):
                    break
                if not p.HitTest(e, t.GetWidth() // 2):
                    continue
                s = pcbnew.SHAPE_POLY_SET()
                p.TransformShapeToPolygon(s, t.GetLayer(), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
                for k in range(1, 13):                                 # as little deeper as makes it count
                    d = pcbnew.SHAPE_POLY_SET(s)
                    d.Deflate(k * t.GetWidth() // 6, pcbnew.CORNER_STRATEGY_ROUND_ALL_CORNERS, pcbnew.FromMM(0.005))
                    if not d.OutlineCount():
                        break
                    q = min((d.Outline(i).NearestPoint(e, False) for i in range(d.OutlineCount())), key=lambda q: (q - e).EuclideanNorm())
                    q = pcbnew.VECTOR2I(q.x, q.y)
                    if joined(q):
                        lead(t, e, q)
                        n += 1
                        break
                break
    return n


def _scraps(b):
    """A piece of an area that touches one pad of its net and nothing else joins nothing, and KiCad may count it as open: the area is
    kept out of that pad on that layer (the pad has its tracks).  -> how many"""
    import pcbnew
    n, pads = 0, [p for p in b.GetPads() if p.GetNetname() and not p.HasHole()]
    for z in [z for z in b.Zones() if not z.GetIsRuleArea() and z.GetNetname()]:
        for layer in z.GetLayerSet().CuStack():
            f = z.GetFilledPolysList(layer)
            for i in range(f.OutlineCount()):
                o = f.Outline(i)
                box = o.BBox()
                if o.Area() > pcbnew.FromMM(1.5) ** 2 or any(q.GetNetCode() == z.GetNetCode() and q.IsOnLayer(layer) and box.Contains(e) and f.Contains(e, i)
                                                             for q in b.GetTracks() for e in (q.GetStart(), q.GetEnd())):
                    continue
                for p in pads:
                    if (p.GetNetCode() == z.GetNetCode() and p.IsOnLayer(layer) and p.GetBoundingBox().Intersects(box)
                            and any(p.HitTest(o.CPoint(k)) for k in range(o.PointCount()))):
                        a = pcbnew.ZONE(b)
                        a.SetLayer(layer); a.SetIsRuleArea(True); a.SetZoneName(NOFILL); a.SetDoNotAllowZoneFills(True)      # noqa: E702
                        for allow in (a.SetDoNotAllowTracks, a.SetDoNotAllowVias, a.SetDoNotAllowPads, a.SetDoNotAllowFootprints):
                            allow(False)
                        s = pcbnew.SHAPE_POLY_SET()
                        p.TransformShapeToPolygon(s, layer, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
                        a.Outline().Append(s)
                        b.Add(a)
                        n += 1
                        break
    return n


def apply(board, sol, out, keep=(), filled=False):
    """Write `board` with the engine's tracks, vias and copper areas to `out`.  All copper is replaced but locked tracks, the nets in
    `keep` and rule areas."""
    import pcbnew
    V = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))             # noqa: E731
    b = pcbnew.LoadBoard(board)
    word = words(str(k) for k in b.GetNetsByName().keys() if str(k))
    nets = {word[str(k)]: v for k, v in b.GetNetsByName().items() if str(k)}
    layer = {b.GetLayerName(i): i for i in b.GetEnabledLayers().CuStack()}
    for t in [t for t in b.GetTracks() if not t.IsLocked() and t.GetNetname() not in keep]:
        b.Delete(t)
    for z in [z for z in b.Zones() if not z.GetIsRuleArea() or z.GetZoneName() == NOFILL]:
        if not (z.IsTeardropArea() and _stays(b, z, keep)):
            b.Delete(z)
    n, laid = {"tracks": 0, "vias": 0, "areas": 0}, []
    with open(sol) as f:
        rows = [ln.split() for ln in f if ln.strip()]
    for w in rows:
        if w[0] == "SEG":
            t = pcbnew.PCB_TRACK(b)
            t.SetStart(V(w[3], w[4])); t.SetEnd(V(w[5], w[6])); t.SetWidth(pcbnew.FromMM(float(w[7])))      # noqa: E702
            t.SetLayer(layer[w[2]]); t.SetNet(nets[w[1]])                                                    # noqa: E702
            b.Add(t)
            laid.append(t)
            n["tracks"] += 1
        elif w[0] == "VIA":
            v = pcbnew.PCB_VIA(b)
            v.SetPosition(V(w[2], w[3])); v.SetWidth(pcbnew.FromMM(float(w[4]))); v.SetDrill(pcbnew.FromMM(float(w[5])))       # noqa: E702
            v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu); v.SetNet(nets[w[1]])                                   # noqa: E702
            b.Add(v)
            n["vias"] += 1
        elif w[0] == "ZONE":
            z = pcbnew.ZONE(b)
            z.SetLayer(layer[w[2]]); z.SetNet(nets[w[1]]); z.SetAssignedPriority(int(w[3]))                  # noqa: E702
            z.SetLocalClearance(pcbnew.FromMM(float(w[4]))); z.SetMinThickness(pcbnew.FromMM(POUR["min"]))   # noqa: E702
            z.SetPadConnection({"1": pcbnew.ZONE_CONNECTION_FULL, "2": pcbnew.ZONE_CONNECTION_THT_THERMAL}.get(w[5], pcbnew.ZONE_CONNECTION_THERMAL))
            z.SetThermalReliefGap(pcbnew.FromMM(POUR["gap"])); z.SetThermalReliefSpokeWidth(pcbnew.FromMM(POUR["spoke"]))      # noqa: E702
            z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
            z.Outline().NewOutline()
            for x, y in zip(w[7::2], w[8::2]):
                z.Outline().Append(V(x, y))
            b.Add(z)
            n["areas"] += 1
        elif w[0] == "NOFILL":
            # a pad that would get fewer spokes than KiCad asks for is left out of the area on that layer
            z = pcbnew.ZONE(b)
            z.SetLayer(layer[w[1]]); z.SetIsRuleArea(True); z.SetZoneName(NOFILL)                            # noqa: E702
            z.SetDoNotAllowZoneFills(True)
            for allow in (z.SetDoNotAllowTracks, z.SetDoNotAllowVias, z.SetDoNotAllowPads, z.SetDoNotAllowFootprints):
                allow(False)
            z.Outline().NewOutline()
            for x, y in zip(w[3::2], w[4::2]):
                z.Outline().Append(V(x, y))
            b.Add(z)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    n["seated"] = _seat(b, laid)
    if _scraps(b):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    if filled:
        from . import dealbreaker as DB
        n["filled"] = DB.mark_filled(b)
    b.Save(out)
    return n


def _supplies(base, txt, cons, work, log):
    """`[flow.autoroute] supplies = true`: the heavy supplies of `[power]` planned from the engine's input `txt`, laid on a copy of
    `base` and measured there, before any signal is routed.  -> the plan (supplyplan.fit); None when switched off and when there
    is nothing heavy or no compiler; {"refuse": why} in a tree without the planner: an option that is asked for is never dropped."""
    if not config(cons).get("supplies"):
        return None
    try:
        from . import supplyplan as SP
    except ImportError:
        return {"refuse": "[flow.autoroute] supplies = true, but this FluxPlace has no supply planner (fluxplace/supplyplan.py): "
                          "nothing was laid; switch the option off to lay the supplies without a plan"}
    return SP.fit(txt, base, cons, work, os.path.join(work, "supplies.kicad_pcb"), log,
                  **({"cell": float(config(cons)["supply_cell_mm"])} if config(cons).get("supply_cell_mm") else {}))


def _capped(txt, caps):
    """The most vias of a net, written into its NET row; a net that has a limit already keeps it."""
    with open(txt) as f:
        rows = [ln.split() for ln in f if ln.strip()]
    for w in rows:
        if w[0] == "NET" and w[1] in caps and len(w) < 12:
            w[9:] = ["0", "0", str(caps[w[1]]), "0"]
    with open(txt, "w") as f:
        f.write("\n".join(" ".join(w) for w in rows) + "\n")


def _supply_input(txt, plan, share=False):
    """Put the plan into the engine's input `txt` as rows it knows.  The plan's copper is fixed copper of its net, as a locked track
    is (`PAD @supply`): every other net keeps its clearance to it, pads of the net that touch it are joined.  A supply the plan
    laid is a net of tracks without a current from here on: the plan's copper carries the current, the pads it left get a
    track.  A ground the plan gave barrels stays the ground the engine lays on its planes."""
    from . import supplyplan as SP
    with open(txt) as f:
        rows = [ln.split() for ln in f if ln.strip()]
    rule = next(w for w in rows if w[0] == "RULE")
    laid = {net for net, _, _ in plan["areas"]} & set(plan["nets"])
    for w in rows:
        if w[0] == "NET" and w[1] in laid:
            w[2], w[5] = "S", "0"
    layers = [w[1] for w in rows if w[0] == "LAYER"]
    if share:                                                          # a supply layer is open to tracks round the plan's copper
        for w in rows:
            if w[0] == "LAYER" and w[2] == "P" and plan["roles"].get(w[1], "G") not in ("G", "R"):
                w[2] = "S"
    lines = [" ".join(w) for w in rows]
    box = lambda x0, y0, x1, y1: _poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])                   # noqa: E731
    for net, layer, x0, y0, x1, y1 in SP.rects(plan):
        lines.append(f"PAD @supply _ {net} {1 << layers.index(layer)} 0 0 {(x0 + x1) / 2:.4f} {(y0 + y1) / 2:.4f} {box(x0, y0, x1, y1)}")
    r = float(rule[2]) / 2
    for net, x, y in plan["vias"]:
        ring = [(x + r * math.cos(a * math.pi / 12), y + r * math.sin(a * math.pi / 12)) for a in range(24)]
        lines.append(f"PAD @supply _ {net} {(1 << len(layers)) - 1} {rule[3]} 0 {x:.4f} {y:.4f} {_poly(ring)}")
    with open(txt, "w") as f:
        f.write("\n".join(lines) + "\n")


def _fill_output(txt, sol, cons, word):
    """`[[flow.autoroute.fill]] net = "+3V3", layers = ["In3.Cu"]`: what the tracks leave free of a layer is filled with this supply,
    so every via of it that goes through the layer joins it.  With `rect = [x0, y0, x1, y1]` (mm) only there, over a fill of the
    whole layer; `clearance_mm` (0.25) keeps it off the pairs, whose impedance it would lower.  Below the ground's and the supply
    plan's areas on the same layer."""
    fills = config(cons).get("fill") or []
    if not fills:
        return
    with open(txt) as f:
        rows = [ln.split() for ln in f if ln.startswith(("LOOP ", "LAYER "))]
    edge = next(w[2:] for w in rows if w[0] == "LOOP")
    layers = [w[1] for w in rows if w[0] == "LAYER"]
    lines = []
    for i, c in enumerate(sorted(fills, key=lambda c: "rect" in c)):
        if c["net"] not in word or set(c["layers"]) - set(layers):
            raise ValueError(f"[[flow.autoroute.fill]] {c['net']} on {c['layers']}: the board has no such net or layer")
        ring = edge
        if "rect" in c:
            x0, y0, x1, y1 = (f"{float(v):.4f}" for v in c["rect"])
            ring = [x0, y0, x1, y0, x1, y1, x0, y1]
        lines += [f"ZONE {word[c['net']]} {la} {i} {float(c.get('clearance_mm', 0.25)):g} 0 {len(ring) // 2} {' '.join(ring)}" for la in c["layers"]]
    with open(sol) as f:
        old = [ln.split() for ln in f if ln.strip()]
    for w in old:                                                      # what the engine laid stays above
        if w[0] == "ZONE":
            w[3] = str(int(w[3]) + len(fills))
    with open(sol, "w") as f:
        f.write("\n".join([" ".join(w) for w in old] + lines) + "\n")


def _supply_output(txt, sol, plan):
    """Put the plan into the engine's solution `sol`: its areas, filled before every area of the engine and joined solid to the
    pads, and its vias."""
    from . import supplyplan as SP
    with open(txt) as f:
        rows = [ln.split() for ln in f if ln.startswith(("RULE ", "NET "))]
    rule = next(w for w in rows if w[0] == "RULE")
    clear = {w[1]: w[4] for w in rows if w[0] == "NET"}
    with open(sol) as f:
        top = max((int(ln.split()[3]) for ln in f if ln.startswith("ZONE ")), default=0) + 1
    rank = SP.ranks(plan["areas"])
    lines = [f"ZONE {net} {layer} {top + rank[i]} {clear[net]} 1 {_poly(pts)}" for i, (net, layer, pts) in enumerate(plan["areas"])]
    lines += [f"VIA {net} {x:.4f} {y:.4f} {rule[2]} {rule[3]}" for net, x, y in plan["vias"]]
    with open(sol, "a") as f:
        f.write("\n".join(lines) + "\n")


def _supply_verdict(r, out, cons, work, plan):
    """The result `r` of a board laid with the plan, judged on the copper of `out`: only a supply that measures as wide as its
    current needs is met, whatever the plan reached.  A plan that fails (ground cut, a pair without its reference) fails the
    route; a supply that measures short leaves it "supplies short".  Both carry the numbers."""
    from . import supplyplan as SP
    SP.final(out, cons, work, plan)
    r["supplies"], r["supply_fail"] = SP.verdicts(plan), [d["text"] for d in plan["fail"]]
    if r["supply_fail"]:
        r["status"] = "supplies failed"
    elif r["status"] == "ran" and not all(m["met"] for m in plan["measured"].values()):
        r["status"] = "supplies short"
    return r


def _loosened(base, cons, work):
    """`[flow.autoroute] loosen = true`: the pairs an earlier stage laid are planned ways to start from, no longer fixed copper.
    -> (`base` without them, their ways)."""
    from . import gaps as GP, netclass as NC, pairaudit as PA, pairgroups as PG, routediag as RD
    own = {n for q in PA.pair_list(NC.classify(RD.load(base), cons=cons)) for n in q}
    bare = os.path.join(work, "loosened.kicad_pcb")
    PG._without(base, bare, own)
    GP._sidecars(base, bare)
    return bare, PG.ways(base, own)


def _resumed(sol, real):
    """The ways of an engine solution as planned ways to start from.  Ground is left out: the engine lays it anew."""
    on, out, vias = {}, [], []
    with open(sol) as f:
        for w in (ln.split() for ln in f):
            if w and w[0] in ("SEG", "VIA") and not is_ground(real.get(w[1], w[1])):
                n = real.get(w[1], w[1])
                if w[0] == "VIA":
                    vias.append((n, w[2], w[3]))
                    continue
                ends = [(w[2], float(w[3]), float(w[4])), (w[2], float(w[5]), float(w[6]))]
                out.append((n, float(w[7]), ends))
                for x, y in ((w[3], w[4]), (w[5], w[6])):
                    on.setdefault((n, x, y), {})[w[2]] = float(w[7])
    for n, x, y in vias:
        la = sorted(on.get((n, x, y), {}).items())
        out += [(n, wd, [(a, float(x), float(y)), (z, float(x), float(y))]) for (a, wd), (z, _) in zip(la, la[1:])]
    return out


def repair(base, out, cons, work, budget_s=None, log=None, traces=None, only=None, caps=None):
    """The method.  `out` is written only when the engine's own check finds no rule error: "ran" = every connection made, "partial" =
    some are left (the numbers say how many) for the rungs that follow.  `traces`: planned ways to start from, as export() takes
    them; without them every net is searched from nothing.  `only`: every net is laid, so that all make room for each other, but
    `out` gets the copper of these nets alone, locked; the others may be in conflict ("part"; the caller judges what was written).
    `caps`: {net: the most vias it may have}."""
    from . import gaps as GP
    cfg = config(cons)
    if not cfg.get("enable"):
        return {"status": "off"}
    txt, sol = os.path.join(work, "autoroute.txt"), os.path.join(work, "autoroute.sol")
    if cfg.get("loosen") and traces is None:                           # laid pairs lead, and make room where another net needs it
        base, traces = _loosened(base, cons, work)
    if cfg.get("resume"):                                              # not finished last time: on from what it reached
        import pcbnew
        real = {w: n for n, w in words(str(k) for k in pcbnew.LoadBoard(base).GetNetsByName().keys() if str(k)).items()}
        traces = _resumed(cfg["resume"], real)
        if os.path.exists(cfg["resume"] + ".state"):                   # every net exactly as it lay; the drawn ways serve where it does not fit
            shutil.copy(cfg["resume"] + ".state", txt + ".state")
    r = export(base, txt, cons, traces)
    if r.get("refuse"):
        return {"status": "not applicable", "why": r["refuse"]}
    if caps:
        _capped(txt, {r["word"][n]: v for n, v in caps.items() if n in r["word"]})
    plan = _supplies(base, txt, cons, work, log)
    if plan and plan.get("refuse"):
        return {"status": "not applicable", "why": plan["refuse"]}
    if plan and plan["fail"]:                                         # copper that harms the ground is not routed around
        from . import supplyplan as SP
        return {"status": "supplies failed", "supplies": SP.verdicts(plan), "supply_fail": [d["text"] for d in plan["fail"]]}
    if plan:
        _supply_input(txt, plan, bool(cfg.get("share_supply_layers")))
    s = solve(txt, sol, cfg, budget_s, log)
    if s is None:
        return {"status": "no Rust compiler"}
    s.update({k: r[k] for k in ("kept", "hard_laid") if r[k]})
    if s.get("stopped"):                                               # out of time is not the engine's answer: say it with the result
        s["why"] = next(ln for ln in s["notes"] if ln.startswith("stopped "))
    if only:
        from . import scoperoute as SR
        names = {w: n for n, w in r["word"].items()}
        SR.write(base, out, [i for i in SR.items(sol, names) if i["net"] in only], (), lock=True)
        return dict(s, status="part")
    if s["conflicts"] or s["rule_errors"]:
        return dict(s, status="not clean")
    GP._sidecars(base, out)
    _fill_output(txt, sol, cons, r["word"])
    if plan:
        _supply_output(txt, sol, plan)
    done = dict(s, **apply(base, sol, out, r["kept"], bool((cons.get("fab") or {}).get("filled_vias"))), status="partial" if s["sealed"] or s["blind"] or s["open"] else "ran")
    if cons.get("power") and config(cons).get("carry", True):
        from . import raildrop as RD
        done["carry"] = RD.cure(out, cons, out, work, log=log)
    return _supply_verdict(done, out, cons, work, plan) if plan else done


def _close(out, cons, work, log):
    """What a routed board needs before it is checked: copper that connects nothing goes, and the openings in the solder mask are
    cut again round the tracks that are there now.  -> {"pruned", "recut"}"""
    from . import gaps as GP, launder as LA, thermal as TH
    res, nxt = {}, os.path.join(work, "closed.kicad_pcb")
    for key, step in (("pruned", lambda: LA.prune_board(out, nxt, set())["removed"]), ("recut", lambda: TH.recut(out, cons, nxt)["log"])):
        if os.path.exists(nxt):
            os.remove(nxt)
        GP._sidecars(out, nxt)
        res[key] = step()
        if os.path.exists(nxt):
            shutil.copyfile(nxt, out)
        log(f"{key}: {res[key]}")
    return res


def command(board, out, cons):
    """`route --board B --out O` with the engine switched on: lays the board, then KiCad's own check judges the file written.
    -> exit code: 0 = every connection made and no error, 1 = anything else.  The record goes to <out>.route.json."""
    import collections
    import json
    import tempfile
    from . import critique as CQ, drcguard as DG
    stem = os.path.splitext(out)[0]
    if os.path.abspath(out) == os.path.abspath(board):
        print("route: --out must be another file than --board")
        return 1
    if os.path.exists(out):                                            # an older result must not pass for this one
        os.remove(out)
    with tempfile.TemporaryDirectory(prefix="autoroute-") as wd:
        r = repair(board, out, cons, wd, log=lambda m: print("  " + m.rstrip(), flush=True))
        if os.path.exists(out) and config(cons).get("close", True):
            r["closed"] = _close(out, cons, wd, lambda m: print("  " + m.rstrip()[:400], flush=True))
        best = os.path.join(wd, "autoroute.sol")
        if r["status"] != "not clean" and os.path.exists(best + ".state"):     # a later change goes on from here (`resume`)
            shutil.copy(best, stem + ".sol")
            shutil.copy(best + ".state", stem + ".sol.state")
        if r["status"] == "not clean" and os.path.exists(best):
            shutil.copy(best, stem + ".best.sol")
            if os.path.exists(best + ".state"):
                shutil.copy(best + ".state", stem + ".best.sol.state")
            shutil.copy(os.path.join(wd, "autoroute.txt"), stem + ".best.txt")      # the pair `jam` works on
            print(f"route: not clean yet; what it reached is in {stem}.best.sol, [flow.autoroute] resume = goes on from there")
    rec = {"engine": r, "kicad": None}
    if os.path.exists(out):
        d = DG.drc_json(out)
        kinds = collections.Counter((v.get("severity"), v.get("type")) for v in d.get("violations") or [])
        rec["kicad"] = {"unconnected": len(d.get("unconnected_items") or []),
                        **{sev: {t: n for (s, t), n in sorted(kinds.items()) if s == sev} for sev in ("error", "warning")}}
    ok = bool(rec["kicad"]) and r["status"] == "ran" and not rec["kicad"]["unconnected"] and not rec["kicad"]["error"]
    with open(stem + ".route.json", "w") as f:
        json.dump(rec, f, indent=1, default=str)
    if ok:
        CQ.request(out, stem + ".review-request.md", beside=board)
    if r.get("width_short"):
        print(f"route: {r['width_short']:.0f} supplies are narrower than their current needs:")
        for ln in r.get("notes") or []:
            if ln.startswith("width ") and "SHORT" in ln:
                print("  " + ln)
    for net, said in (r.get("supplies") or {}).items():
        print(f"route: supply {net}: {said}")
    for said in r.get("supply_fail") or []:
        print("route: supplies FAILED: " + said)
    if r.get("stopped"):
        print("route: the engine " + r["why"] + "; raise [flow.autoroute] seconds")
    print(f"route: engine {json.dumps(r, default=str)}")
    print(f"route: KiCad {json.dumps(rec['kicad'])}")
    left = [n for n in r.get("notes") or [] if n.startswith(("conflict ", "sealed ", "open "))]
    if left:
        print("route: IT WILL NOT WORK AS DRAWN: these connections touch another one, or have no way (`jam show` draws the place):")
        for ln in left[:20]:
            print("  " + ln)
    print("route: " + ("clean by KiCad's check; review request written" if ok else "NOT clean") + f" -> {out if rec['kicad'] else 'no board written'}")
    return 0 if ok else 1
