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
  [flow.autoroute] iters = N                  at most N rounds of the search; what is open or in conflict then goes to the repair
  [flow.autoroute] keep_ways_out = true      with `start`: an open pin that has a way to another layer keeps it, see waysout.py
  [flow.autoroute] share_supply_vias = 2.0       small parts use a neighbour's supply via over a track of that length at most, see sharevias.py
  [flow.autoroute] free_supply_vias = true       the router lays supply pins with one via beside the pad itself, instead of round the locked via
                                              of the fan-out, see sharevias.release
  [flow.autoroute] guard_places = 0.25           a via place kept for a pin is worth this share of the price of an overlap; its pin gets it back when it is open again
  [flow.autoroute] clear_under_balls = 2.0       a net without a pad under a ball package pays this many times the length for its way there; with `start` a
                                              signal that only passes there is laid anew
  [flow.autoroute] trade_open_nets = true        the repair may join a net and leave another open instead, one that was tried in vain less often
  [flow.autoroute] open_ends_out = true          the repair also gives a pin that other tracks shut in a way out to a via, as a step of its own
  [flow.autoroute.thin_branches] nets / parts / width_mm / pad_mm      the pads of up to `pad_mm` (1.3) of these `parts` (C*, R*, RN*) on these `nets`
                                              carry next to no current: only a branch of `width_mm` (0.25) leads to them. The other pads of
                                              the net are joined at its full width, without any thin piece between them. `nets` has no
                                              default: a capacitor that a supply or a switch draws its pulses from needs its wide track
  [flow.autoroute] start = "earlier.kicad_pcb"   begin with the tracks and vias of an earlier result of the same board, as planned ways
  [flow.autoroute] start_layers = {"In4.Cu" = "In3.Cu"}   layers of that earlier board that have another name here, as after more layers were added; others keep theirs
  [flow.autoroute] check_unfinished = true       fill the areas of a large board and run KiCad's check of it also while many connections are open
  [flow.autoroute] supplies = true            the heavy supplies are planned, laid and measured first (supplyplan.py); off by default.
                                              Without supplyplan.py in the tree the route is refused ("not applicable"), not laid plainly
  [flow.autoroute] nice = 19                  how far the engine steps back for other work (0 = not at all): on a busy machine a start
                                              at 19 gets no time and ends unfinished
  [flow.autoroute] share_supply_layers = true      a layer the supply plan uses stays open to tracks round the plan's copper
  [flow.autoroute] starts = 3                 so many searches side by side, each with a seed of its own; the best one is taken
  [flow.autoroute] resume = "FILE.sol"        go on from what an earlier run reached; `route` leaves OUT.best.sol when it ends unclean
  [flow.autoroute] via_in_pad = ["U1.C*"]     pads (REF.PAD) that may hold a via of their net, where no other way is left. The makers must fill
                                              and cap them: only with [fab] filled_vias = true, and they are marked so on the board
  [flow.autoroute] loosen = true              pairs an earlier stage laid lead the search but may move; the pair check judges them again
  [[flow.autoroute.fill]] net / layers / rect / clearance_mm      a supply that fills what the tracks leave free of a signal layer
  [flow.autoroute] supply_from_a = 1.5        a pour supply of this current or more is planned
  [flow.autoroute] supply_cell_mm = 0.25      grid of the supply plan; a finer one reaches between the pins of small packages
  [flow.autoroute] supplies_partial = true    when the plan fails ("supplies failed": nothing is routed) the board with the supplies
                                              as far as they were laid is written beside the result as NAME.supplies.kicad_pcb; off by default
  [flow.autoroute] supplies_short_ok = ["VBAT"]   heavy supplies that may stay below the width or the vias their current needs. Any other
                                              one that does is an unfinished board: "NOT clean", exit code 1
  plating of the via barrel                   from the fab capabilities, as power.rail() reads it: the current one via carries
  least number of spokes of a pad             from the board's rules: a pad an area cannot give that many is kept out of the area

Supplies and grounds with 1.5 A or more in [power] are measured after the last step: the narrowest cut of the copper that really joins their main parts
(areas on every layer by their weight, tracks by their width, vias by their barrel), as `width NET: needs X mm, reaches Y mm`.
The ends are the `from` and `to` of the net's [[dcdrop]] rows, or else the parts with the most pad copper on the net, however many
pads that is.  `width_short` in the result counts the supplies that stay below their need, and those that could not be measured
(`width_unmeasured`); "not possible at these pads" marks those whose pads cannot take more.

`[route] via_in_pad = true` (a board whose vias are filled and capped) lets a via stand in a pad of its own net, its hole wholly
inside the pad; planner and router both use it.  Off by default: an open hole draws the solder off the pad.
`[route] via_over_pad_edge_mm = 0.05` lets that hole reach over the edge of the pad: pins narrower than hole and web together (0.25 mm,
pitch 0.5) then take a via too.  The ring round the hole is copper of the same net and keeps every distance; ask the board house.

Planned ways (repair(..., traces=...), TRACE rows of the input) are a start, never a lock: a net whose plan joins all its pads over
free ground is laid as planned and is from then on a track like any other, searched anew where it lies across another net; a plan
that does not leads the first search of its net.  Ends of a plan that reach no pad are cut off before it is laid; a plan with a
loop, or one narrower than its net's class asks for now, only leads.  `planned N nets: ...` says how many of each.  Without
them nothing changes.
"""
import collections
import concurrent.futures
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
import time

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native", "autoroute.rs")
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


def _thin_nets(cons):
    v = (((cons.get("flow") or {}).get("autoroute") or {}).get("thin_branches") or {}).get("nets") or []
    return [v] if isinstance(v, str) else v


def _branches(cons, pads, word, least):
    """`[flow.autoroute.thin_branches]` as LIGHT rows: the pads of a net that only take a thin branch, and its width."""
    q = ((cons.get("flow") or {}).get("autoroute") or {}).get("thin_branches")
    if not q:
        return []
    odd = sorted(set(q) - {"nets", "parts", "width_mm", "pad_mm"})
    nets, parts = _thin_nets(cons), q.get("parts") or ["C*", "R*", "RN*"]
    parts = [parts] if isinstance(parts, str) else parts
    if odd or not nets:
        raise ValueError("[flow.autoroute.thin_branches] " + (f"does not know {', '.join(odd)}" if odd else "needs nets = [...]: no net has thin branches unasked"))
    width, most, of = max(float(q.get("width_mm", 0.25)), least), float(q.get("pad_mm", 1.3)), {}
    for f, p in pads:
        n, ref = p.GetNetname(), f.GetReference()
        if (n in word and p.GetAttribute() == 1 and max(p.GetSize().x, p.GetSize().y) / 1e6 <= most + 1e-6           # 1: a pad on one side only
                and any(fnmatch.fnmatchcase(n, k) for k in nets) and any(fnmatch.fnmatchcase(ref, k) for k in parts)):
            of.setdefault(n, set()).add(f"{ref.replace(' ', '_') or '?'}.{(p.GetNumber() or '_').replace(' ', '_')}")
    return [f"LIGHT {word[n]} {width:.4f} " + " ".join(sorted(v)) for n, v in sorted(of.items())]


def _ends(cons, word, rails):
    """ENDS rows: from where to where the current of a net flows, one row per load of its [[dcdrop]] rows with `from` and `to`, none for a load of 0 A. The
    engine measures the width between these; without them it takes the parts with the most copper on the net."""
    many = lambda v: [str(x) for x in ([v] if isinstance(v, str) else v or [])]                  # noqa: E731
    out = []
    for d in cons.get("dcdrop") or []:
        n, per = d.get("net"), d.get("to_a") if isinstance(d.get("to_a"), dict) else {}
        for to in many(d.get("to")) if n in word and d.get("from") else []:
            # a stated 0 A is a stated current: a sense tap is not an end the whole current of the rail flows to
            amps = next((a for a in (per.get(to), d.get("current_a"), (rails.get(n) or {}).get("current_a")) if a is not None), 0)
            if amps:
                out.append(f"ENDS {word[n]} {float(amps):.3f} {','.join(many(d['from'])).replace(' ', '_')} {to.replace(' ', '_')}")
    return out


LOCK_ERR = 0.001           # mm a round shape of fixed copper may be drawn too large: the grid may leave a track beside a via 0.003 mm to spare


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


NOT_COPPER = ("silk_clearance", "courtyard_clearance", "text_height", "text_thickness", "length", "skew",
              "diff_pair_uncoupled")   # other stages keep these; a pair is laid together, and KiCad counts what runs apart afterwards
LEAST = {"clearance": "m_MinClearance", "track_width": "m_TrackMinWidth", "hole_clearance": "m_HoleClearance", "hole_to_hole": "m_HoleToHoleMin",
         "edge_clearance": "m_CopperEdgeClearance", "via_diameter": "m_ViasMinSize", "annular_width": "m_ViasMinAnnularWidth"}
UNIT = {"mm": 1.0, "um": 0.001, "mil": 0.0254, "in": 25.4}


WHOSE = re.compile(r"""\s*A\.(?:NetClass\s*==\s*|(has)Netclass\(\s*|(NetName)\s*==\s*)'([^'*?]+)'\s*\)?\s*""")


def unread_rules(board, least, floors=None):
    """Custom rules beside the board (.kicad_dru) that the engine would break. It knows the board's own least values (`least`, mm by
    kind) and the net classes, nothing else: a rule that only lowers a minimum is kept anyway, every other rule on copper is named.
    `floors`: a list that takes the least track widths asked of a net class or a net, (is it a net, its name, mm), which the engine keeps.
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

    def floor(rest, part):
        """A least track width for one class, one net or every net."""
        vals = re.fullmatch(r"\s*\(\s*min\s+([0-9.]+)\s*(mm|um|mil|in)\s*\)\s*", rest)
        cond = re.findall(r'\(\s*condition\s+"((?:[^"\\]|\\.)*)"', part)
        who = WHOSE.fullmatch(cond[0]) if len(cond) == 1 else None
        if floors is None or not vals or re.search(r"\(\s*layer\b", part) or "condition" in part and (not who or bool(who[1]) != cond[0].rstrip().endswith(")")):
            return False
        floors.append((bool(who and who[2]), who[3] if who else None, float(vals[1]) * UNIT[vals[2]]))
        return True

    names = []
    for part in re.split(r"\(\s*rule\b", text)[1:]:
        name = re.match(r'\s*("(?:[^"\\]|\\.)*"|[^\s()]+)', part)
        found = re.findall(r"\(\s*constraint\s+([a-z_]+)((?:[^()]|\([^()]*\))*)\)", part)
        if not name or not found or not all(kept(k, rest) or k == "track_width" and floor(rest, part) for k, rest in found):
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


def own_layers(cons, std):
    """The constraints with the layers of [preroute] and [[stackup.layers]] by their standard names; they may be written with the names the board shows."""
    rows = (cons.get("stackup") or {}).get("layers")
    if isinstance(rows, list):
        cons = dict(cons, stackup=dict(cons["stackup"], layers=[dict(r, name=std[r["name"]]) if isinstance(r, dict) and r.get("name") in std and
                                                                r["name"] not in std.values() else r for r in rows]))
    pre = {k: [v if v in std.values() else std.get(v, v) for v in w] if isinstance(w, list) else w for k, w in (cons.get("preroute") or {}).items()}
    return dict(cons, preroute=pre) if pre else cons


def heights(board, names):
    """{copper layer: (top, bottom) in mm from the top} by the stackup in the board file; {} when it has none for every layer."""
    try:
        with open(board, encoding="utf-8", errors="replace") as fh:
            head = fh.read(200000)
    except OSError:
        return {}
    i = head.find("(stackup")
    rows = re.findall(r'\(layer "([^"]+)"[^\n]*?\n?\s*\(type "([^"]+)"\)(?:(?!\(layer ).)*?\(thickness ([\d.]+)', head[i:i + 8000], re.S) if i > 0 else []
    z, at = 0.0, {}
    for nm, ty, th in rows:
        if ty == "copper":
            at[nm] = (z, z + float(th))
        if ty in ("copper", "core", "prepreg"):
            z += float(th)
    return at if all(n in at for n in names) else {}


def layer_table(names, signal, planes, oz, at, by):
    """What the engine takes each copper layer for -> (one text per layer, what had to be assumed or looks wrong)."""
    rows, notes = [], []
    for i, n in enumerate(names):
        role = "plane" if n in planes else "signal" if n in signal else "not used"
        why = by or ("one area covers it" if role == "plane" else "outer" if i in (0, len(names) - 1) else "no area covers 90 % of the board")
        beside = [m for m in names[max(0, i - 1):i + 2] if m != n and m in planes]
        rows.append(f"{n}: {role} ({why}), {oz.get(n, 1):g} oz" + (f", {at[n][0]:.3f} mm down" if at else "")
                    + (f", refers to {' and '.join(beside)}" if role == "signal" and beside else ""))
        if role == "signal" and not beside and planes:
            notes.append(f"{n} carries signals and has no plane beside it: keep pairs, clocks and RF off it")
    if len(names) > 2 and not planes:
        notes.append(f"{len(names)} copper layers and none is a plane: supplies are laid as tracks; name the planes in [preroute] plane_layers")
    if not at:
        notes.append("the board file has no stackup: heights are not known" + ("" if all(n in oz for n in names) else " and copper is taken as 1 oz"))
    return rows, notes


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


def _lost(held, rails, planes):
    """Of the nets `held` with a filled area those whose area the engine does not lay again: it stays as drawn on a signal layer
    (`areas_kept`), and the board is refused where it lies on a plane layer."""
    return sorted(n for n in held if not planes or not (is_ground(n) or (rails.get(n) or {}).get("pour")))


def area_findings(B, cons):
    """[(net, what is missing)]: the nets whose filled areas make export() refuse the board, known before routing starts; [] while
    the engine is off.  B = routediag.load(board)."""
    from . import power as PW, preroute as PR
    if not config(cons).get("enable"):
        return []
    cu, pre = list(B["copper"]), cons.get("preroute") or {}
    planes = [n for n in cu if n in pre["plane_layers"]] if isinstance(pre.get("plane_layers"), list) else PR.layer_split(B, cons)[1]
    held = {z["net"] for z in B["zones"] if z["net"] and not z["keepout"] and not z.get("teardrop") and not z.get("owner") and set(z["layers"]) & set(planes)}
    rails = {n: PW.rail(cons, n, layers=len(cu)) or {} for n in cons.get("power") or {}}
    return [(n, f'set pour = true in [power."{n}"]') for n in _lost(held, rails, planes)]


def export(board, txt, cons, traces=None):
    """Write the engine's input for `board` (read only). -> counts, or {"refuse": why}.  `traces`: planned ways to start from,
    [(net, width mm, [(layer, x mm, y mm), ...]), ...] in the board's own coordinates."""
    import pcbnew
    cfg, mm = config(cons), pcbnew.ToMM
    b = pcbnew.LoadBoard(board)
    ids = list(b.GetEnabledLayers().CuStack())
    names = [str(b.GetStandardLayerName(i)) for i in ids]              # as the file has them: the designer may have given a layer another name
    cons = own_layers(cons, {str(b.GetLayerName(i)): str(b.GetStandardLayerName(i)) for i in ids})
    from . import constraints as C, dealbreaker as DB, graph as G, lockpolicy as LP, power as PW, preroute as PR, returnpath as RP, routediag as RD
    signal, planes = PR.layer_split(RD.load(board), cons)
    pre = cons.get("preroute") or {}
    if isinstance(pre.get("plane_layers"), list):                    # a layer in neither list carries nothing of ours
        planes = [n for n in names if n in pre["plane_layers"]]
    at = heights(board, names)
    oz = {n: round((b_ - a) / 0.035, 2) or 1 for n, (a, b_) in at.items()}           # the board's own stackup; the constraints' goes first
    said, unused = PW.stated_oz(cons, names)
    oz.update(said)
    table = layer_table(names, signal, planes, oz, at, "constraints" if pre.get("signal_layers") or pre.get("plane_layers") else "")
    table[1].extend(why for _, why in unused)
    ds = b.GetDesignSettings()
    dc = ds.m_NetSettings.GetDefaultNetclass()
    vd, vh = max(dc.GetViaDiameter(), ds.m_ViasMinSize), max(dc.GetViaDrill(), ds.m_MinThroughDrill)
    lines = [f"RULE {cfg.get('grid_mm', 0.1)} {mm(vd):.4f} {mm(vh):.4f} {mm(ds.m_HoleClearance):.4f} {mm(ds.m_HoleToHoleMin):.4f} "
             f"{mm(ds.m_CopperEdgeClearance):.4f} {cfg.get('plane_gap_mm', 0.2)} {cfg.get('rise_c', 10)} {PW._plating_um() / 1000:g} "
             f"{ds.m_MinResolvedSpokes}"]
    if ((cons or {}).get("route") or {}).get("via_in_pad"):
        over = cons["route"].get("via_over_pad_edge_mm")      # filled and capped: a via may stand in a pad of its own net
        lines.append("INPAD" if over is None else f"INPAD {-float(over):g}")
    for i, n in enumerate(names):
        lines.append(f"LAYER {n} {'P' if n in planes else 'S' if n in signal else 'X'} {oz.get(n, 1)}")
    out = pcbnew.SHAPE_POLY_SET()
    b.GetBoardPolygonOutlines(out, False)
    if out.OutlineCount() != 1:
        return {"refuse": f"{out.OutlineCount()} board outlines"}
    floors = []
    unread = unread_rules(board, {k: mm(getattr(ds, a)) for k, a in LEAST.items()}, floors)
    if unread is None or unread:
        dru = os.path.basename(os.path.splitext(board)[0] + ".kicad_dru")
        return {"refuse": f"{dru} cannot be read" if unread is None else f"rules in {dru} the engine does not keep: " + ", ".join(unread)[:120]}
    if any(z.IsLocked() and not z.GetIsRuleArea() and not z.IsTeardropArea() for z in b.Zones()):
        return {"refuse": "locked copper areas: the engine lays all areas itself"}
    rails = {n: PW.rail(cons, n, layers=len(names)) or {} for n in cons.get("power") or {}}
    drawn_areas = [z for z in b.Zones() if not z.GetIsRuleArea() and not z.IsTeardropArea() and z.GetNetname()]
    lost = _lost({z.GetNetname() for z in drawn_areas}, rails, planes)
    on_plane = {z.GetNetname() for z in drawn_areas if any(b.GetStandardLayerName(i) in planes for i in z.GetLayerSet().CuStack())}
    if set(lost) & on_plane:
        return {"refuse": "copper areas on a plane layer that the engine would not lay again (not a pour in [power]): "
                + ", ".join(sorted(set(lost) & on_plane))[:120]}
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
    hard = {n for n, lv in LP.levels(every, cons, every).items() if lv == LP.HARD}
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
    usual = {n: round(v["usual"], 4) for n, v in widths(b).items()}
    for n in nets:
        c = b.FindNet(n).GetNetClassSlow()
        w, cl = mm(max(c.GetTrackWidth(), ds.m_TrackMinWidth)), mm(max(c.GetClearance(), ds.m_MinClearance))
        if n not in pairs:                                         # what the designer drew wider than the class asks for stays that wide
            w = max(w, usual.get(n, 0))
        q = rails.get(n) or {}
        amps = q.get("current_a") or 0
        if q.get("width_source") == "[power] width_mm":
            w = max(w, q["track_mm"])
        kind = "G" if n in grounds else "P" if q.get("pour") else "S"
        gap = 0
        if n in pairs and c.HasDiffPairWidth() and c.HasDiffPairGap():
            w, gap = mm(max(c.GetDiffPairWidth(), ds.m_TrackMinWidth)), mm(c.GetDiffPairGap())
        of = {n} | {x.strip() for x in str(c.GetName()).split(",")}
        floor = max([v for net, who, v in floors if who is None or (who == n if net else who in of - {n})] or [0])
        w = max(w, floor)
        # the via of the net's own class, where it is another than the board's: two more words at the end of the row
        own = max(c.GetViaDiameter(), ds.m_ViasMinSize), max(c.GetViaDrill(), ds.m_MinThroughDrill)
        via = f" {mm(own[0]):.4f} {mm(own[1]):.4f}" if own != (vd, vh) else ""
        if n in rf and kind == "S":                                  # an RF net without copper: its width, its vias, its layers
            w = max(rf[n][0] or w, mm(ds.m_TrackMinWidth))
            via = f"{via or ' 0 0'} {rf[n][1]} {sum(1 << names.index(k) for k in rf[n][2])}"
        lines.append(f"NET {word[n]} {kind} {w:.4f} {cl:.4f} {amps:.3f} {word[pairs[n]] if n in pairs else '-'} {gap:.4f} "
                     f"{RP.return_via_limit(cons) if kind == 'S' and n in back else 0:g}" + via)
        if floor > mm(ds.m_TrackMinWidth) + 1e-6:
            lines.append(f"LEAST {word[n]} {floor:.4f}")
    # where each copper layer lies in the board: KiCad counts a via by the layers it joins
    zs = "zs=" + ",".join(f"{at[n][0]:.4f}:{at[n][1]:.4f}" for n in names) + " " if at else ""
    if cons.get("match"):
        from . import lengthmatch
        for group in lengthmatch.groups(cons):
            members = lengthmatch.members(group, nets)
            if len(members) > 1:
                # the tolerance and what KiCad adds per through via let the engine tune the short members itself
                tol = group["tol"] if group.get("unit") == "mm" and group.get("target") is None and not group.get("reference") else None
                head = (f"tol={float(tol):.3f} " if tol else "") + f"via={mm(ds.GetBoardThickness()):.4f} " + zs
                lines.append("MATCH " + head + " ".join(word[n] for n in members))
    # a pair with a skew limit (in mm or ps, its own or its interface's) is a matched group of two: the engine lengthens the shorter member itself
    for n in sorted(n for n in pairs if n < pairs[n] and n in word and pairs[n] in word):
        own = next((float(pc["skew_mm"]) for k, pc in sorted((cons.get("pairs") or {}).items()) if n.startswith(k) and isinstance(pc, dict) and pc.get("skew_mm")), None)
        skew = own or _uneven_mm(cons, n)
        if skew:
            lines.append(f"MATCH tol={skew:.3f} via={mm(ds.GetBoardThickness()):.4f} {zs}{word[n]} {word[pairs[n]]}")
    lines += _ends(cons, word, rails)
    lines += _branches(cons, pads, word, mm(ds.m_TrackMinWidth))
    lines += [f"MORE {word[n]} {la}" for n, q in sorted((cons.get("power") or {}).items()) if n in word and isinstance(q, dict)
              for la in ([q["area_layers"]] if isinstance(q.get("area_layers"), str) else q.get("area_layers") or [])]
    big_min, first = 2 * vd, len(lines)
    inpad = (((cons or {}).get("flow") or {}).get("autoroute") or {}).get("via_in_pad") or []
    if inpad and not DB.filled(cons):
        raise ValueError("[flow.autoroute] via_in_pad needs [fab] filled_vias = true: a hole in a solder pad has to be filled and capped by the maker")
    for f, p in pads:
        ps, rows = pcbnew.SHAPE_POLY_SET(), []
        hole = [mm(v) for v in (p.GetDrillSize().x, p.GetDrillSize().y)]
        npth = p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH
        mask = sum(1 << i for i, l in enumerate(ids) if p.IsOnLayer(l)) if not npth else 0
        if not mask and not max(hole):
            continue
        if npth:
            r, q = max(hole) / 2 / math.cos(math.pi / 24), p.GetPosition()                  # its sides touch the hole, no corner of it is cut off
            pts = [(mm(q.x) + r * math.cos(a * math.pi / 12), mm(q.y) + r * math.sin(a * math.pi / 12)) for a in range(24)]
            on = sum(1 << i for i, l in enumerate(ids) if p.IsOnLayer(l))
            if on and max(mm(v) for v in (p.GetSize().x - p.GetDrillSize().x, p.GetSize().y - p.GetDrillSize().y)) > 0.001:      # copper round a hole that is not plated
                p.TransformShapeToPolygon(ps, next(l for i, l in enumerate(ids) if on >> i & 1), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
                lines.append(f"PAD @copper _ - {on} 0 0 {mm(q.x):.4f} {mm(q.y):.4f} " + _poly(ring(ps.Outline(0))))
        else:
            l = next(l for i, l in enumerate(ids) if mask >> i & 1)
            p.TransformShapeToPolygon(ps, l, 0, pcbnew.FromMM(0.005), pcbnew.ERROR_OUTSIDE)
            pts = ring(ps.Outline(0))
        turn = math.radians(p.GetOrientation().AsDegrees() + (0 if hole[0] >= hole[1] else 90))      # an oval hole: its width and which way it lies
        oval = f":{min(hole):.3f}:{math.cos(turn):.4f}:{-math.sin(turn):.4f}" if max(hole) - min(hole) > 0.001 else ""
        big = not max(hole) and f.GetPadCount() >= 5 and min(p.GetSize(ids[0] if mask & 1 else ids[-1])) >= big_min
        big |= not max(hole) and any(fnmatch.fnmatch(f"{f.GetReference()}.{p.GetNumber()}", q) for q in inpad)
        lines.append(f"PAD {f.GetReference().replace(' ', '_') or '?'} {(p.GetNumber() or '_').replace(' ', '_')} {name(p.GetNetname())} {mask} "
                     f"{max(hole):.3f}{oval} {int(big)} {mm(p.GetPosition().x):.4f} {mm(p.GetPosition().y):.4f} " + _poly(pts) + _spoke(pcbnew, f, p, npth))
    for z in list(b.Zones()) + [z for f in b.GetFootprints() for z in f.Zones()]:
        if z.GetIsRuleArea() and z.GetZoneName() != NOFILL:
            m = sum(1 << i for i, l in enumerate(ids) if z.IsOnLayer(l))
            for k in range(z.Outline().OutlineCount()):
                lines.append(f"AREA {int(z.GetDoNotAllowVias())} {int(z.GetDoNotAllowTracks())} {m} " + _poly(ring(z.Outline().Outline(k))))
    for t in b.GetTracks():
        if t.IsLocked() or t.GetNetname() in fixed:
            via = t.Type() == pcbnew.PCB_VIA_T
            ps = pcbnew.SHAPE_POLY_SET()
            t.TransformShapeToPolygon(ps, ids[0] if via else t.GetLayer(), 0, pcbnew.FromMM(LOCK_ERR), pcbnew.ERROR_OUTSIDE)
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
    # a via of the earlier result that no track needs: the place where such a via of its net has room
    lines += [f"STOOD {word[n]} {x:.4f} {y:.4f}" for n, w, pts in traces or () if not w and len(pts) == 1 and n in word and n not in fixed for _, x, y in pts]
    with open(txt, "w") as f:
        f.write("\n".join(lines) + "\n")
    return {"areas_kept": lost, "layers": table[0], "layer_notes": table[1], "nets": len(nets), "pads": len(pads), "signal": signal, "planes": planes, "grounds": grounds, "pairs": len(pairs) // 2,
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


TRIES = 3
LARGE = 4000                  # pads from which one try gets all processors: side by side none of them would come to an end


def measure(rows):
    """{"mm", "vias", "corners", "short"} of the SEG and VIA rows of a result; short: pieces under half a mm between two corners."""
    ends, mm, vias = {}, 0.0, 0
    for w in rows:
        if w and w[0] == "VIA":
            vias += 1
        elif w and w[0] == "SEG":
            a, b = (round(float(w[3]), 3), round(float(w[4]), 3)), (round(float(w[5]), 3), round(float(w[6]), 3))
            d = math.dist(a, b)
            mm += d
            for p, q in ((a, b), (b, a)):
                ends.setdefault((w[1], w[2], p), []).append((q, d))
    turn, short = 0, {}
    for k, v in ends.items():
        if len(v) == 2:
            (p, d), (q, e) = v
            if d > 0 and e > 0 and ((p[0] - k[2][0]) * (q[0] - k[2][0]) + (p[1] - k[2][1]) * (q[1] - k[2][1])) / d / e > -0.999:
                turn += 1
                for other, n in v:
                    if n < 0.5:
                        s = k[:2] + (frozenset((k[2], other)),)
                        short[s] = short.get(s, 0) + 1
    return {"mm": round(mm, 3), "vias": vias, "corners": turn, "short": sum(n == 2 for n in short.values())}


def effort(m):
    """What tracks cost, in mm: their length, 3 for a via, 1 for a corner and 1 more for a short piece.  Compares results of one board."""
    return m["mm"] + 3 * m["vias"] + m["corners"] + m["short"]


def _rows(sol):
    with open(sol) as f:
        return [ln.split() for ln in f]


def drawn_on(board):
    """`measure` of the tracks and vias a board file has."""
    import pcbnew
    mm, rows = pcbnew.ToMM, []
    for t in pcbnew.LoadBoard(board).GetTracks():
        if t.Type() == pcbnew.PCB_VIA_T:
            rows.append(["VIA"])
        else:
            rows.append(["SEG", t.GetNetname(), t.GetLayer(), mm(t.GetStart().x), mm(t.GetStart().y), mm(t.GetEnd().x), mm(t.GetEnd().y)])
    return measure(rows)


def solve(txt, sol, cfg, budget_s=None, log=None):
    """Run the engine. -> the numbers of its result line as a dict, or None without a compiler.
    The order in which nets start is drawn by lot, and the lot decides much of how neat a board gets: without a `seed` of its own several
    tries run side by side, one per processor that is free (TRIES at most, one is left to the machine), and the best stays.  A LARGE board gets one try with all of them.
    Pins that fall between the grid points (`blind`) ask for a finer grid: half the step is tried and the better result stays."""
    exe = binary()
    if not exe:
        return None
    bad = lambda r: (r["conflicts"] + r["rule_errors"] + max(r["sealed"] + r["blind"], r["open"]), r["open"])     # noqa: E731
    cpus = max(1, (len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 2) - 1)
    with open(txt) as f:
        large = sum(ln.startswith("PAD ") and ln[4] != "@" for ln in f) >= LARGE
    if large:
        cfg = dict(cfg, threads=cfg.get("threads") or cpus)
    n = int(cfg.get("starts") or 0) or (1 if cfg.get("seed") or large else min(TRIES, cpus))
    first = int(cfg.get("seed") or 1)
    if n == 1:
        best = _run(exe, txt, sol, cfg, budget_s, log)
    else:
        with concurrent.futures.ThreadPoolExecutor(n) as ex:               # the first one is the one that is heard
            runs = [ex.submit(_run, exe, txt, f"{sol}.{i}", dict(cfg, seed=first + i), budget_s, None if i else log) for i in range(n)]
            runs = [f.result() for f in runs]
        costs = [(bad(x), effort(measure(_rows(f"{sol}.{i}")))) for i, x in enumerate(runs)]
        i = costs.index(min(costs))
        best = dict(runs[i], seed=first + i, tries=[round(c, 1) for _, c in costs])
        _take(f"{sol}.{i}", sol)
        if log:
            log(f"autoroute: try {i + 1} of {n} stays: " + ", ".join(f"{c:.0f} mm" + (f" and {b[0]:.0f} faults" if b[0] else "") for b, c in costs))
        cfg = dict(cfg, seed=first + i)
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
            _take(fine[sol], sol)
    return best


def _take(a, b):
    """A solution and the full report beside it take the place of another."""
    for end in ("", ".report.txt", ".state"):
        if os.path.exists(a + end):
            os.replace(a + end, b + end)


def walled(board, cons, out=(), work=None):
    """walled_nets() without the nets -> {"NET" or "NET REF.PIN"}."""
    return set(walled_nets(board, cons, out, work))


def walled_nets(board, cons, out=(), work=None):
    """The connections the FIXED copper of `board` (locked tracks and vias, pads, keep-outs) leaves no way at all, however the rest
    is laid: what no router can make -> {"NET" or "NET REF.PIN": the net} (a name may hold a blank: it is not to be cut out of the text).  The nets `out` are not asked."""
    import tempfile
    exe = binary()
    with tempfile.TemporaryDirectory(prefix="walled-", dir=work) as wd:
        txt = os.path.join(wd, "in.txt")
        r = export(board, txt, cons)
        if r.get("refuse") or not exe:
            return {}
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
    return {real.get(n, n) if at == n else f"{real.get(n, n)} {at}": real.get(n, n) for n, at in found}


def _run(exe, txt, sol, cfg, budget_s, log):
    args = [f"{k}={v}" for k, v in (("secs", min(float(cfg.get("seconds", 120)), budget_s or 1e9)), ("threads", cfg.get("threads") or max(1, min(8, (os.cpu_count() or 4) // 4))), ("seed", cfg.get("seed")), ("iters", cfg.get("iters")), ("guard", cfg.get("guard_places")), ("yard", cfg.get("clear_under_balls")), ("trade", int(bool(cfg.get("trade_open_nets"))) or None), ("outs", int(bool(cfg.get("open_ends_out"))) or None),
                                    ("probe", cfg.get("probe") or None), ("resume", int(bool(cfg.get("resume"))) or None)) if v is not None]
    p = subprocess.Popen(["nice", "-n", str(int(cfg.get("nice", 19))), exe, txt, sol] + args, stdout=subprocess.PIPE, text=True)
    stop = threading.Timer(1.5 * float(args[0][5:]) + 300, p.kill)         # the engine watches its own time; this is for one that hangs
    stop.daemon = True
    stop.start()
    res, notes, refused, units = None, [], "", 0
    for ln in p.stdout:
        if log:
            log("autoroute: " + ln.rstrip())
        w = ln.split()
        if w and w[0] == "refused:":
            refused = ln.strip()
        if w and w[0] == "units":
            units = int(w[1])
        if w and (w[0] in ("open", "sealed", "conflict", "width", "pair", "return", "stopped", "planned", "state:", "jam") or w[0] == "check" and "/" in w):
            notes.append(ln.strip())
        if w and w[0] == "result":
            res = {k: float(v) for k, v in re.findall(r"([a-z_]+) (-?[0-9.]+)", ln[7:])}
    code = p.wait()
    stop.cancel()
    if code or res is None:
        raise RuntimeError(refused or f"autoroute engine failed (exit {p.returncode})")
    return dict(res, notes=notes, units=units)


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


FITS = {"track_width", "skew_out_of_range", "starved_thermal"}      # KiCad's errors that the fit pass is there for


def give_up(notes):
    """The fewest nets whose tracks have to go so that no conflict in `notes` is left (the net in most conflicts first), as words of the
    engine's files."""
    left, out = {frozenset(ln.split()[1:3]) for ln in notes if ln.startswith("conflict ")}, []
    for w in (ln.split() for ln in notes if ln.startswith("check ")):               # "check KIND NET / NET ...": what its last check found
        left |= {frozenset({w[2], w[4]} - {"-"})} - {frozenset()} if len(w) > 4 and w[3] == "/" else set()
    while left:
        names = sorted(n for c in left for n in c)
        out.append(max(sorted(set(names)), key=names.count))
        left = {c for c in left if out[-1] not in c}
    return out


def _stitches(b, areas):
    """The vias that do nothing but join the drawn areas of a net in `areas` on two layers or more: no track ends on them."""
    import pcbnew
    zones = [z for z in b.Zones() if z.GetNetname() in areas and not z.GetIsRuleArea() and not z.IsTeardropArea()]
    vias = [t for t in b.GetTracks() if t.GetNetname() in areas]
    used = {(t.GetNetname(), q.x, q.y) for t in vias if t.Type() != pcbnew.PCB_VIA_T for q in (t.GetStart(), t.GetEnd())}
    out = []
    for v in (t for t in vias if t.Type() == pcbnew.PCB_VIA_T):
        q = v.GetPosition()
        on = {i for z in zones if z.GetNetname() == v.GetNetname() and z.Outline().Contains(q) for i in z.GetLayerSet().CuStack() if v.IsOnLayer(i)}
        if len(on) > 1 and (v.GetNetname(), q.x, q.y) not in used:
            out.append(v)
    return out


def _in_the_way(b, vias, laid):
    """Those of `vias` that stand too near to the tracks and vias in `laid`: copper to copper, copper to hole and hole to hole."""
    import pcbnew
    ds, out = b.GetDesignSettings(), []
    for v in vias:
        q, r, h = v.GetPosition(), v.GetWidth(pcbnew.F_Cu) // 2, v.GetDrillValue() // 2
        for t in laid:
            same, hole = t.GetNetCode() == v.GetNetCode(), t.Type() == pcbnew.PCB_VIA_T
            need = 0 if same else max(r + max(v.GetOwnClearance(pcbnew.F_Cu), t.GetOwnClearance(t.GetLayer())), h + ds.m_HoleClearance)
            if hole:
                far, w, d = math.hypot(t.GetPosition().x - q.x, t.GetPosition().y - q.y), t.GetWidth(pcbnew.F_Cu) // 2, t.GetDrillValue() // 2
                near = far < max(need + w if need else 0, 0 if same else r + d + ds.m_HoleClearance, h + d + ds.m_HoleToHoleMin)
            else:
                near = not same and t.HitTest(q, int(need))
            if near:
                out.append(v)
                break
    return out


def ways(board):
    """The tracks and vias of a routed board as planned ways (`traces` of export): one per track, and one per via through the layers
    on which its net has a track or a pad there (a via in a pad has no track on the pad's own layer).  A via that joins less than two
    layers this way has one point only: it stands between areas, and is no way but a place where such a via has room."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    mm, at, rows, holes = pcbnew.ToMM, collections.defaultdict(set), [], []
    order = {str(b.GetStandardLayerName(i)): k for k, i in enumerate(b.GetEnabledLayers().CuStack())}
    for t in b.GetTracks():
        n = str(t.GetNetname())
        if t.Type() == pcbnew.PCB_VIA_T:
            holes.append((n, t.GetPosition().x, t.GetPosition().y, mm(t.GetDrillValue())))
        elif n:
            la, ends = str(b.GetStandardLayerName(t.GetLayer())), [(p.x, p.y) for p in (t.GetStart(), t.GetEnd())]
            for e in ends:
                at[(n, *e)].add(la)
            rows.append((n, mm(t.GetWidth()), [(la, mm(x), mm(y)) for x, y in ends]))
    pads, stack = collections.defaultdict(list), list(b.GetEnabledLayers().CuStack())
    for p in b.GetPads():
        pads[str(p.GetNetname())].append(p)
    lines = collections.defaultdict(set)  # the tracks that come through a square of 1 mm or a neighbour of it, per net
    for n, w, ((la, ax, ay), (_, bx, by)) in rows:
        steps = int(math.hypot(bx - ax, by - ay)) + 1
        for k in range(steps + 1):
            lines[(n, round(ax + (bx - ax) * k / steps), round(ay + (by - ay) * k / steps))].add((w, la, ax, ay, bx, by))
    for n, x, y, w in holes:
        for p in pads[n]:
            if p.GetBoundingBox().Contains(pcbnew.VECTOR2I(x, y)) and p.HitTest(pcbnew.VECTOR2I(x, y)):
                at[(n, x, y)] |= {str(b.GetStandardLayerName(k)) for k in stack if p.IsOnLayer(k)}
        X, Y = mm(x), mm(y)
        near = [lines.get((n, round(X) + i, round(Y) + j), ()) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        for wide, la, ax, ay, bx, by in set().union(*near):  # a straight track that runs on past the via has no end there
            dx, dy = bx - ax, by - ay
            k = min(1.0, max(0.0, ((X - ax) * dx + (Y - ay) * dy) / ((dx * dx + dy * dy) or 1.0)))
            if math.hypot(ax + k * dx - X, ay + k * dy - Y) < wide / 2:
                at[(n, x, y)].add(la)
        las = sorted(at.get((n, x, y), ()), key=order.get)
        if len(las) > 1:
            rows.append((n, 0.0, [(la, mm(x), mm(y)) for la in las]))
        elif n and rows:                                               # no track needs it: it joins the areas of its net
            rows.append((n, 0.0, [(las[0] if las else rows[0][2][0][0], mm(x), mm(y))]))
    return sorted(rows)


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


def apply(board, sol, out, keep=(), drop=(), areas=(), done=lambda what: None, filled=False, fill=True):
    """Write `board` with the engine's tracks, vias and copper areas to `out`.  All copper is replaced but locked tracks, the nets in
    `keep` and rule areas.  drop: nets (words of the engine's files) whose tracks and vias are left out.  areas: nets whose areas on signal
    layers stay as they are drawn and are filled again round the new tracks, which join these nets without them. The vias that only stitch
    such areas together stay as well, but for those in the way of the new copper.  The board is written before its areas are filled: that can
    take long on a large one, and the tracks are there to look at.  done: told after each part, for the log.  fill=False leaves them unfilled."""
    import pcbnew
    V = lambda x, y: pcbnew.VECTOR2I(pcbnew.FromMM(float(x)), pcbnew.FromMM(float(y)))             # noqa: E731
    b = pcbnew.LoadBoard(board)
    word = words(str(k) for k in b.GetNetsByName().keys() if str(k))
    nets = {word[str(k)]: v for k, v in b.GetNetsByName().items() if str(k)}
    layer = {str(b.GetStandardLayerName(i)): i for i in b.GetEnabledLayers().CuStack()}
    stitch = [v for v in _stitches(b, areas) if not v.IsLocked() and v.GetNetname() not in keep]
    stays, laid = {v.m_Uuid.AsString() for v in stitch}, []
    for t in [t for t in b.GetTracks() if not t.IsLocked() and t.GetNetname() not in keep and t.m_Uuid.AsString() not in stays]:
        b.Delete(t)
    for z in [z for z in b.Zones() if not z.GetIsRuleArea() or z.GetZoneName() == NOFILL]:
        if not (z.IsTeardropArea() and _stays(b, z, keep)) and (z.GetNetname() not in areas or z.IsTeardropArea()):
            b.Delete(z)
    n, laid = {"tracks": 0, "vias": 0, "areas": 0}, []
    with open(sol) as f:
        rows = [ln.split() for ln in f if ln.strip()]
    for w in rows:
        if w[0] in ("SEG", "VIA") and w[1] in drop:
            continue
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
            laid.append(v)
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
            # an area that ends on the very edge of a mask window counts as bare in it
            z.Outline().Inflate(pcbnew.FromMM(0.005), pcbnew.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, pcbnew.FromMM(0.001))
            b.Add(z)
    gone = _in_the_way(b, stitch, laid)
    for v in gone:
        b.Delete(v)
    if stitch:
        n["stitches"] = len(stitch) - len(gone)
    b.Save(out)
    done("tracks, vias and areas put on the board, which is written; its areas are not filled yet")
    if fill:
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    n["seated"] = _seat(b, laid)
    if fill and _scraps(b):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    if filled:
        from . import dealbreaker as DB
        n["filled"] = DB.mark_filled(b)
    b.Save(out)
    if fill:
        done("areas filled")
    return n


def written(base, sol, out, keep, drop, areas, filled, held):
    """`apply` without the filling, and the ways out that were held are free again: all that is done to a board with its areas not
    filled, for a process of its own.  -> (counts, tracks and vias no net used)"""
    from . import waysout as WO
    n = apply(base, sol, out, keep, drop, areas, filled=filled, fill=False)
    return n, WO.free(out, [tuple(k) for k in held]) if held else 0


def _fill(out):
    """Fill the areas of a board that `repair` wrote without: the part of `apply` that was put off."""
    import pcbnew
    b = pcbnew.LoadBoard(out)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    if _scraps(b):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.Save(out)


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
    r["supply_why"] = [f"{d['net']}: {d['text']}" for d in plan.get("why") or []]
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
    """The ways of an engine solution as planned ways to start from.  The tracks of ground are left out: the engine lays them anew.  A
    via that joins less than two layers of tracks has one point only, as in ways()."""
    on, out, vias = {}, [], []
    with open(sol) as f:
        for w in (ln.split() for ln in f):
            if not w or w[0] not in ("SEG", "VIA"):
                continue
            n = real.get(w[1], w[1])
            if w[0] == "VIA":
                vias.append((n, w[2], w[3]))
            elif not is_ground(n):
                ends = [(w[2], float(w[3]), float(w[4])), (w[2], float(w[5]), float(w[6]))]
                out.append((n, float(w[7]), ends))
                for x, y in ((w[3], w[4]), (w[5], w[6])):
                    on.setdefault((n, x, y), {})[w[2]] = float(w[7])
    some = out[0][2][0][0] if out else None
    for n, x, y in vias:
        la = sorted(on.get((n, x, y), {}).items())
        if len(la) < 2 and some:
            out.append((n, 0.0, [(la[0][0] if la else some, float(x), float(y))]))
        out += [(n, wd, [(a, float(x), float(y)), (z, float(x), float(y))]) for (a, wd), (z, _) in zip(la, la[1:])]
    return out


def repair(base, out, cons, work, budget_s=None, log=None, traces=None, only=None, caps=None, put_off=False):
    """The method.  `out` is written only when the engine's own check finds no rule error: "ran" = every connection made, "partial" =
    some are left (the numbers say how many) for the rungs that follow.  `traces`: planned ways to start from, as export() takes
    them; without them every net is searched from nothing.  `only`: every net is laid, so that all make room for each other, but
    `out` gets the copper of these nets alone, locked; the others may be in conflict ("part"; the caller judges what was written).
    `caps`: {net: the most vias it may have}.  put_off: a board that is `far_from_done` is written with its areas not filled, and
    "unchecked" in the record says why."""
    from . import dealbreaker as DB, freshproc as FP, gaps as GP, waysout as WO
    cfg = config(cons)
    if not cfg.get("enable"):
        return {"status": "off"}
    if cfg.get("start") and traces is None:
        if not os.path.exists(cfg["start"]):
            return {"status": "not applicable", "why": f"[flow.autoroute] start: there is no file {cfg['start']}", "setting": True}
        traces, names = ways(cfg["start"]), cfg.get("start_layers") or {}
        used = {la for _, _, pts in traces for la, _, _ in pts}
        if set(names) - used or len({names.get(la, la) for la in used}) < len(used):
            return {"status": "not applicable", "why": f"[flow.autoroute] start_layers {names}: {cfg['start']} has tracks on {', '.join(sorted(used))}, and each needs a name of its own", "setting": True}
        traces = [(n, w, [(names.get(la, la), x, y) for la, x, y in pts]) for n, w, pts in traces]
    if float(cfg.get("share_supply_vias") or 0) > 0:
        from . import sharevias as SV
        few = os.path.join(work, "shared.kicad_pcb")
        GP._sidecars(base, few)
        gone = SV.share(base, few, cons, float(cfg["share_supply_vias"]), traces, log)["gone"]
        at = {(n, round(x, 3), round(y, 3)) for n, x, y in gone}
        traces = traces and [t for t in traces if t[1] or (t[0], round(t[2][0][1], 3), round(t[2][0][2], 3)) not in at]
        base = few
    if cfg.get("free_supply_vias"):
        from . import sharevias as SV
        free = os.path.join(work, "free.kicad_pcb")
        GP._sidecars(base, free)
        SV.release(base, free, cons, log)
        base = free
    held = None
    if traces and WO.used(cfg):
        if log:
            log("ways out: looked for on the board to go on from")
        base, was = os.path.join(work, "waysout.kicad_pcb"), base
        held = WO.hold(was, cfg["start"], base)
        if log:
            log(f"ways out: {sum(k[0] == 'via' for k in held)} vias of open pins are kept with their stubs")
    txt, sol = os.path.join(work, "autoroute.txt"), os.path.join(work, "autoroute.sol")
    if cfg.get("loosen") and traces is None:                           # laid pairs lead, and make room where another net needs it
        base, traces = _loosened(base, cons, work)
    if cfg.get("resume") and not os.path.exists(cfg["resume"]):
        return {"status": "not applicable", "why": f"[flow.autoroute] resume: there is no file {cfg['resume']}", "setting": True}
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
    part = os.path.splitext(out)[0] + ".supplies.kicad_pcb" if plan and cfg.get("supplies_partial") else ""
    if part and os.path.exists(part):                                 # an older one must not pass for this run's
        os.remove(part)
    if plan and plan["fail"]:                                         # copper that harms the ground is not routed around
        from . import supplyplan as SP
        r = {"status": "supplies failed", "supplies": SP.verdicts(plan), "supply_fail": [d["text"] for d in plan["fail"]],
             "supply_why": [f"{d['net']}: {d['text']}" for d in plan.get("why") or []]}
        if part:                                                      # under a name of its own: nobody may take it for a routed board
            shutil.copyfile(os.path.join(work, "supplies.kicad_pcb"), part)
            GP._sidecars(base, part)
            r["supplies_board"] = part
            if log:
                log(f"supplies, partial board: {part} holds what was planned of the supplies, no signal is routed and it is not clean")
        return r
    if plan:
        _supply_input(txt, plan, bool(cfg.get("share_supply_layers")))
    if log:
        for ln in r["layers"] + ["CHECK: " + n for n in r["layer_notes"]]:
            log("layer " + ln)
    s, t0 = solve(txt, sol, cfg, budget_s, log), time.monotonic()

    def done(what):
        nonlocal t0
        now = time.monotonic()
        if log:
            log(f"autoroute: {what}, {now - t0:.0f} s")
        t0 = now
    if s is None:
        return {"status": "no Rust compiler"}
    full = os.path.splitext(out)[0] + ".autoroute.txt"               # every open pin, conflict and error; the log has the first ones only
    if os.path.exists(sol + ".report.txt"):
        shutil.copyfile(sol + ".report.txt", full)
        s["report"] = full
    s.update({k: r[k] for k in ("kept", "hard_laid", "areas_kept", "layers", "layer_notes") if r[k]})
    if renamed := {w: n for n, w in r["word"].items() if n != w}:      # the lines of the engine name these nets by another word
        s["renamed"] = renamed
    if s.get("stopped"):                                               # out of time is not the engine's answer: say it with the result
        s["why"] = next(ln for ln in s["notes"] if ln.startswith("stopped "))
    if only:
        from . import scoperoute as SR
        names = {w: n for n, w in r["word"].items()}
        SR.write(base, out, [i for i in SR.items(sol, names) if i["net"] in only], (), lock=True)
        return dict(s, status="part")
    drop = give_up(s["notes"] + (open(full).read().splitlines() if s.get("report") else []))
    if (s["conflicts"] or s["rule_errors"]) and not drop:
        return dict(s, status="not clean")
    GP._sidecars(base, out)
    _fill_output(txt, sol, cons, r["word"])
    if plan:
        _supply_output(txt, sol, plan)
    if put_off and not plan and not drop and far_from_done(s) and not cfg.get("check_unfinished"):
        s["unchecked"] = (f"{s['open']:.0f} connections are open; on a board of this size KiCad needs an hour or more for both, "
                          "spent when it is nearly done ([flow.autoroute] check_unfinished = true: always)")
    if "unchecked" in s:                                               # hours of search end here: a KiCad that hangs must not keep them
        with open(sol) as f:
            limit = 300 + 0.005 * sum(1 for _ in f)
        got = FP.in_time("fluxplace.autoroute", "written", base, sol, out, sorted(r["kept"]), sorted(drop), sorted(r["areas_kept"]), DB.filled(cons), held or [], limit=limit, say=done)
        if got is None:
            if os.path.exists(out):                                    # what a try has left may be half a board
                os.remove(out)
            done("no board is written, what the engine reached is kept")
            return dict(s, status="not clean")
        n, unused = got
        done("tracks, vias and areas put on the board, which is written; its areas are not filled")
    else:
        n = apply(base, sol, out, r["kept"], drop, r["areas_kept"], done, DB.filled(cons))
        unused = WO.free(out, held) if held else 0
    s.update(n, status="partial" if drop or s["sealed"] or s["blind"] or s["open"] else "ran")
    if held:
        s["ways_out"] = {"kept": len(held), "unused": unused}
        done(f"ways out: {s['ways_out']['unused']} of {len(held)} tracks and vias kept for open pins were not used and are gone")
    if drop:                                                           # a few nets short beats no board, when KiCad agrees that it is clean
        from . import drcguard as DG
        s["given_up"] = drop
        s["notes"] = [f"open {n}: left out, it was in conflict with its neighbours" for n in drop] + s["notes"]
        checked = DG.drc_json(out)
        s["open"] = float(len(checked.get("unconnected_items") or []))     # the engine made these connections: they are open now
        had, got = (DG.keys_from_report(x, keep=lambda v: v.get("severity") == "error", unconnected=False)[0] for x in (DG.drc_json(base), checked))
        if not {kind for kind, _ in DG.new_keys(had, got)} <= FITS:
            os.remove(out)
            return dict(s, status="not clean")
    # a board with this much left to do is routed again: what fitting costs, several checks of the whole board, is spent on that
    if many_open(s):
        s["fit"] = {"kept": False, "nets": [], "why": f"{s['open']:.0f} connections are open; the board is fitted when it is nearly done"}
    else:
        if cons.get("power") and cfg.get("carry", True):               # a supply that loses too much on its way gets more copper
            s["carry"] = _carry(out, cons, work, log)
            done("supplies measured from source to load")
        s["fit"] = _fit(out, cons, work)
        done("lengths, widths and spokes fitted to KiCad's check")
    return _supply_verdict(s, out, cons, work, plan) if plan else s


def many_open(r):
    from . import trackfit as TW
    return (r.get("open") or 0) > TW.MANY_OPEN


SLOW_FILL = 20000             # tracks and vias from which KiCad's filling and check of the areas take longer than the next route should wait


def far_from_done(r):
    """A large board that is routed again anyway."""
    return many_open(r) and (r.get("tracks") or 0) + (r.get("vias") or 0) > SLOW_FILL


def _carry(out, cons, work, log):
    """More copper where a supply loses too much (raildrop.cure).  The routed board stands without it: numpy, Pillow and the solver
    are optional, and a failure is said, never the end of the route."""
    from . import raildrop as RL
    keep = os.path.join(work, "before-carry.kicad_pcb")
    shutil.copyfile(out, keep)
    try:
        return RL.cure(out, cons, out, work, log=log)
    except Exception as e:                                             # noqa: BLE001
        shutil.copyfile(keep, out)
        why = f"supplies not solved: {type(e).__name__}: {e}"[:240]
        if log:
            log(why)
        return {"not_solved": why}


def _fit(out, cons, work):
    """Lengths, widths and spokes KiCad's check still asks for, before anyone else sees the board (trackfit, guarded)."""
    from . import gaps as GP, netclass as NC, routediag as RD, trackfit as TW
    tmp = os.path.join(work, "fit.kicad_pcb")
    try:
        r = TW.fit(out, tmp, NC.classify(RD.load(out, project=None), cons, None), cons)
        if r["kept"] and r["nets"]:
            shutil.copyfile(tmp, out)
            GP._sidecars(tmp, out)
        return r
    except Exception as e:                                             # the routed board stands without it
        return {"kept": False, "nets": [], "why": f"{type(e).__name__}: {e}"[:200]}


def widths(b):
    """{net: {"usual": the width half of its track length has at least, "mean": the mean over its length}} of a loaded board, mm."""
    import pcbnew
    d = {}
    for t in b.GetTracks():
        if t.Type() != pcbnew.PCB_VIA_T and t.GetNetname() and t.GetLength():
            d.setdefault(t.GetNetname(), []).append((pcbnew.ToMM(t.GetWidth()), pcbnew.ToMM(t.GetLength())))
    out = {}
    for n, v in d.items():
        total, run = sum(k for _, k in v), 0.0
        for w, k in sorted(v, reverse=True):
            run += k
            if run >= total / 2 - 1e-9:
                break
        out[n] = {"usual": w, "mean": sum(a * k for a, k in v) / total}
    return out


THIN = 0.8                    # a net may lose this much of its mean width at new necks and narrow places, no more


def no_better(old, new, was, d0=None, d1=None, branched=()):
    """Why the routing of `new` is not taken for that of `old` -> text, "" when it is better: no more open connections, no error that was
    not there, no net on thinner tracks, and fewer open or less effort (`effort`; was: `measure` of `old`).  Less than a quarter of the
    connections still open is better in any case.
    d0, d1: KiCad's checks of the two where they were made already.
    branched: name patterns of the nets that have thin branches now: their mean says nothing, the engine measures their wide way."""
    from . import drcguard as DG
    d0, d1 = d0 or DG.drc_json(old), d1 or DG.drc_json(new)
    n0, n1 = (len(d.get("unconnected_items") or []) for d in (d0, d1))
    if n1 > n0:
        return f"it would leave {n1} connections open instead of {n0}"
    if 4 * n1 < n0:                                                    # the old copper was a start (a fan-out), not a routing: new errors are
        return ""                                                      # reported and repaired, they do not take thousands of connections back
    had, got = (DG.keys_from_report(d, keep=lambda v: v.get("severity") == "error", unconnected=False)[0] for d in (d0, d1))
    worse = DG.new_keys(had, got)
    if worse and sum(got.values()) >= sum(had.values()):
        return "it would bring errors that are not there now: " + ", ".join(sorted({k[0] for k in worse}))
    import pcbnew
    w0, w1 = (widths(pcbnew.LoadBoard(x)) for x in (old, new))
    thin = sorted((w1[n]["mean"] / v["mean"], n) for n, v in w0.items() if n in w1 and w1[n]["mean"] < THIN * v["mean"]
                  and not any(fnmatch.fnmatchcase(n, k) for k in branched))
    if thin:
        return f"tracks would get thinner on {len(thin)} nets: " + ", ".join(f"{n} {w0[n]['mean']:.2f} to {w1[n]['mean']:.2f} mm" for _, n in thin[:4])
    a, b = effort(was), effort(drawn_on(new))
    return "" if n1 < n0 or sum(got.values()) < sum(had.values()) or b < a else f"it is no shorter or simpler ({b:.0f} against {a:.0f})"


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


def supplies_short(r, cons):
    """The heavy supplies of a result that stay below their need, or could not be measured, and that `supplies_short_ok` does not accept."""
    may = set(((cons.get("flow") or {}).get("autoroute") or {}).get("supplies_short_ok") or [])
    said = [ln for ln in r.get("notes") or [] if ln.startswith("width ") and ("SHORT" in ln or "not measured" in ln)]
    # one supply may have several lines, one for each part it feeds: nets are counted, not lines
    real = r.get("renamed") or {}
    nets = {real.get(m.group(1), m.group(1)) for m in (re.match(r"width (.+?) [\d.]+ A: ", ln) for ln in said) if m}
    return len(nets - may) if nets else int(r.get("width_short") or 0)


def _unchecked(r, out, stem):
    """The end of `command` for a board that is far from done: the next run, or a hand, can take it at once.  Never a pass."""
    import json
    with open(stem + ".route.json", "w") as f:
        json.dump({"engine": r, "kicad": None, "unchecked": r["unchecked"]}, f, indent=1, default=str)
    if r.get("width_short"):
        print(f"route: {r['width_short']:.0f} supplies are narrower than their current needs:")
        for ln in r.get("notes") or []:
            if ln.startswith("width ") and "SHORT" in ln:
                print("  " + ln)
    if r.get("stopped"):
        print("route: the engine " + r["why"] + ("" if "had settled" in r["why"] else "; raise [flow.autoroute] seconds"))
    print(f"route: engine {json.dumps(r, default=str)}")
    if r.get("report"):
        print(f"route: every shut-in pin, conflict and error, counted per net: {r['report']}")
    print(f"route: areas NOT filled, KiCad's check NOT run: {r['unchecked']}")
    print(f"route: to go on from this board: [flow.autoroute] start = \"{out}\"")
    print(f"route: NOT finished, NOT checked -> {out}")
    return 1


def command(board, out, cons):
    """`route --board B --out O` with the engine switched on: lays the board, then KiCad's own check judges the file written.
    A board that is routed already is routed anew, and the new routing is taken only when it is better.
    -> exit code: 0 = every connection made and no error, 1 = anything else.  The record goes to <out>.route.json."""
    import collections
    import json
    import tempfile
    from . import aifinish as AF, critique as CQ, drcguard as DG
    stem = os.path.splitext(out)[0]
    if os.path.abspath(out) == os.path.abspath(board):
        print("route: --out must be another file than --board")
        return 1
    for key in ("start", "resume"):                                    # said before the older result goes
        name = config(cons).get(key)
        if name and (not os.path.exists(name) or os.path.realpath(name) == os.path.realpath(out)):
            print(f"route: [flow.autoroute] {key} = {name}: " + ("--out would overwrite it, name another file" if os.path.exists(name) else "there is no such file") + "; nothing was changed")
            return 1
    if os.path.exists(out):                                            # an older result must not pass for this one
        os.remove(out)
    if not os.path.exists(os.path.splitext(board)[0] + ".kicad_pro"):
        print(f"route: {os.path.basename(board)} has no project file (.kicad_pro) beside it. The widths, clearances and vias of a board are in that file; "
              "without it KiCad's own defaults would be used. Copy it, and the .kicad_dru, beside the board")
        return 1
    with tempfile.TemporaryDirectory(prefix="autoroute-") as wd, concurrent.futures.ThreadPoolExecutor(1) as ex:
        before = ex.submit(DG.drc_json, board)                         # what the input already had is not the router's doing
        r = repair(board, out, cons, wd, log=lambda m: print("  " + m.rstrip(), flush=True), put_off=True)
        if r.get("setting"):                                           # nothing was tried: said now, not behind the hand-over of a whole board
            print(f"route: {r['status']}: {r['why']}; no board written", flush=True)
            with open(stem + ".route.json", "w") as f:
                json.dump({"engine": r, "kicad": None}, f, indent=1, default=str)
            return 1
        if os.path.exists(out) and not many_open(r) and config(cons).get("close", True):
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
        d_in = before.result()
    if r.get("unchecked"):
        if not drawn_on(board)["mm"] or 4 * r["open"] < len(d_in.get("unconnected_items") or []):     # nothing to compare with, or better in any
            return _unchecked(r, out, stem)                                                           # case (`no_better`)
        _fill(out)                                                     # which of two routings stays is for KiCad's check to say
        del r["unchecked"]
    rec, d = {"engine": r, "kicad": None}, None
    if os.path.exists(out):                                            # one check serves the comparison and the record: on a large board each takes long
        t0 = time.monotonic()
        d = DG.drc_json(out, refill=not many_open(r))                  # apply() has just filled it
        print(f"  KiCad's check of the finished board, {time.monotonic() - t0:.0f} s", flush=True)
    was = drawn_on(board)
    if was["mm"]:                                                      # routed already: the new routing has to be the better one
        rec["was"] = dict(was, unconnected=len(d_in.get("unconnected_items") or []))
        if os.path.exists(out):
            rec["now"], why = drawn_on(out), no_better(board, out, was, d_in, d, _thin_nets(cons))
        else:
            why = "the engine wrote no board"
        rec["taken"] = "old" if why else "new"
        if why:
            from . import gaps as GP
            rec["why"], d = why, d_in
            if os.path.exists(out):                                    # hours of work: never thrown away, it stands beside the result
                rec["routed"] = stem + ".routed.kicad_pcb"
                os.replace(out, rec["routed"])
                GP._sidecars(board, rec["routed"])
            shutil.copyfile(board, out)
            GP._sidecars(board, out)
    if os.path.exists(out):
        kinds = collections.Counter((v.get("severity"), v.get("type")) for v in d.get("violations") or [])
        rec["kicad"] = {"unconnected": len(d.get("unconnected_items") or []),
                        **{sev: {t: n for (s, t), n in sorted(kinds.items()) if s == sev} for sev in ("error", "warning")}}
        errs = lambda x: DG.keys_from_report(x, keep=lambda v: v.get("severity") == "error", unconnected=False)[0]      # noqa: E731
        rec["kicad"]["router_errors"] = sum(DG.new_keys(errs(d_in), errs(d)).values())
    ok = bool(rec["kicad"]) and (r["status"] == "ran" or rec.get("taken") == "old") and not rec["kicad"]["unconnected"] and not rec["kicad"]["error"]
    # every connection made is not enough: a supply too thin for its current burns.  An old routing that stays was not measured here
    short = supplies_short(r, cons) if rec.get("taken") != "old" else 0
    rec["supplies_short"], ok = short, ok and not short
    with open(stem + ".route.json", "w") as f:
        json.dump(rec, f, indent=1, default=str)
    if ok:
        CQ.request(out, stem + ".review-request.md", beside=board)
    routed = rec["kicad"] is not None
    todo = AF.request(out if routed else board, AF.path_for(out), d if routed else d_in, engine=r, d_in=d_in, routed=routed)
    if r.get("width_short"):
        blank = r.get("width_unmeasured") or 0
        print(f"route: {r['width_short']:.0f} supplies are narrower than their current needs" + (f" or not measured ({blank:.0f})" if blank else "") + ":")
        for ln in r.get("notes") or []:
            if ln.startswith("width ") and "SHORT" in ln:
                print("  " + ln)
    for net, said in (r.get("supplies") or {}).items():
        print(f"route: supply {net}: {said}")
    for said in r.get("supply_fail") or []:
        print("route: supplies FAILED: " + said)
    if r.get("stopped"):
        print("route: the engine " + r["why"] + ("" if "had settled" in r["why"] else "; raise [flow.autoroute] seconds"))
    print(f"route: engine {json.dumps(r, default=str)}")
    print(f"route: KiCad {json.dumps(rec['kicad'])}")
    left = [n for n in r.get("notes") or [] if n.startswith(("conflict ", "sealed ", "open "))]
    if left:
        print("route: IT WILL NOT WORK AS DRAWN: these connections touch another one, or have no way (`jam show` draws the place):")
        for ln in left[:20]:
            print("  " + ln)
    if was["mm"]:
        say = lambda m: f"{m['mm']:.0f} mm, {m['vias']} vias, {m['corners']} corners, {m['short']} short pieces"             # noqa: E731
        print(f"route: the board was routed: {say(was)}" + (f"; the engine: {say(rec['now'])}" if "now" in rec else ""))
        print("route: the new routing is better and is taken" if rec["taken"] == "new" else f"route: the old routing stays: {rec['why']}"
              + (f" (the new one: {rec['routed']})" if rec.get("routed") else ""))
    if routed and rec["kicad"]["error"] and not rec["kicad"]["router_errors"]:
        print("route: every error KiCad reports was in the input already; the router added none")
    if r.get("report"):
        print(f"route: every shut-in pin, conflict and error, counted per net: {r['report']}")
    print(f"route: last step, the AI finish: {todo}")
    left_open = rec["kicad"]["unconnected"] if rec["kicad"] else int(r.get("open") or 0)
    print("route: " + ("clean by KiCad's check; review request written" if ok else "NOT clean" + (f", {left_open} connections are open" if left_open else "") + (f", {short} supplies are too narrow or lack vias for their current" if short else "")) + f" -> {out if rec['kicad'] else 'no board written'}")
    return 0 if ok else 1
