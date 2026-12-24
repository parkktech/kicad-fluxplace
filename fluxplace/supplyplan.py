"""Heavy supplies solved before any signal is routed: the copper each one needs, laid by the engine in native/supplyplan.rs.

The engine reads the router's input (autoroute.export) plus the declared sources and loads, and answers with the areas, the
vias, the numbers of every branch (needed / reached, in mm of the heaviest plane) and, where a branch is short, the parts that
have to move or the last resorts.  Nothing here asks a person: the router takes the areas, the placer takes the moves.

    plan(txt, board, cons, work)   the plan for the router input `txt`            -> dict, or None (no compiler, no heavy supply)
    terminals(board, cons)         SRC / LOAD rows from [power] and [[dcdrop]]
    router_rows(plan)              rows for the router's input: SUPPLY, SRECT, SVIA
    links(plan)                    what the placer keeps together, in current order: (from, to, limit_mm, weight)
    lay(board, plan, out)          the plan as filled areas and vias on a board (proof boards and the router's last step)
    judge(board, cons, work)       what the copper on a board carries, measured (native/supplymeasure.rs): the only source of "met"

Two cases per supply.  `current_a` of `[power.NET]` is the current that lasts.  `peak_a` with `peak_s` is a current that is over
after that many seconds: a trip limit, a start-up or a cranking peak.  Every branch is as wide as the larger of the two asks; the
peak is rated as if it lasted or as if the copper kept all its heat for that time, whichever asks less (both overrate its heat, so
the temperature rise of the project holds).  A peak without a time is sized as a current that lasts, and said so.
"""
import hashlib
import os
import shutil
import subprocess

SRC = os.path.join(os.path.dirname(__file__), "native", "supplyplan.rs")
JUDGE = os.path.join(os.path.dirname(__file__), "native", "supplymeasure.rs")
HEAVY_A = 1.5


def binary(cache=None, src=SRC):
    """Path of a compiled program of this module (the planner, or the judge with src=JUDGE), built when its source changed;
    None without a Rust compiler."""
    rc = shutil.which("rustc") or next((p for p in [os.path.expanduser("~/.cargo/bin/rustc")] if os.path.exists(p)), None)
    if not rc:
        return None
    with open(src, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()[:12]
    d = cache or os.environ.get("FLUXPLACE_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "fluxplace")
    exe = os.path.join(d, os.path.basename(src)[:-3] + "-" + key)
    if not os.path.exists(exe):
        os.makedirs(d, exist_ok=True)
        tmp = f"{exe}-{os.getpid()}.tmp"                # rustc names its object files by the stem: two builds at once must differ in it
        r = subprocess.run([rc, "--edition", "2021", "-C", "opt-level=3", "-C", "target-cpu=native", "-C", "panic=abort", "-o", tmp, src],
                           capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(os.path.basename(src) + " does not compile: " + r.stderr[-2000:])
        os.replace(tmp, exe)
    return exe


def heavy(cons, layers=None):
    """{net: rail} of the pour supplies of `[power]` the engine plans."""
    from . import power as PW
    rails = {n: PW.rail(cons, n, layers=layers) or {} for n in (cons or {}).get("power") or {}}
    return {n: r for n, r in rails.items() if r.get("pour") and max(r.get("current_a") or 0, peak(cons, n)[0]) >= HEAVY_A}


def peak(cons, net):
    """(amps, seconds) of the declared peak of a supply; (0, 0) without one, seconds 0 when no time is declared."""
    t = ((cons or {}).get("power") or {}).get(net) or {}
    return float(t.get("peak_a") or 0.0), float(t.get("peak_s") or 0.0)


def terminals(board, cons, layers=None):
    """SRC and LOAD rows: the source parts of every heavy supply and what each other part draws (`?` = not declared)."""
    from . import power as PW
    rails = heavy(cons, layers)
    ctx = PW._board_ctx(board, set(rails)) if rails else None
    rows = []
    for net, r in sorted(rails.items()):
        pads = (ctx or {}).get("pads", {}).get(net) or []
        name = net.replace(" ", "_")
        sources, main, drows = PW._rail_sources(cons, net, r["current_a"])
        pins = {}
        for p in pads:
            pins[p[0]] = pins.get(p[0], 0) + 1
        rows += [f"SRC {name} {ref.replace(' ', '_')}" for ref in sorted(sources & set(pins))]
        if peak(cons, net)[0] > 0:
            rows.append("PEAK {} {:.4f} {:.4f}".format(name, *peak(cons, net)))
        draws = {}
        for p in pads:
            if p[0] in sources:
                continue
            a, _how = PW._pad_amps(p, pins, drows, main, r["current_a"], r.get("max_v") or 0.0)
            draws[p[0]] = None if a is None or draws.get(p[0], 0) is None else draws.get(p[0], 0) + a
        for ref, a in sorted(draws.items()):
            if a is None or a > 0:
                rows.append(f"LOAD {name} {ref.replace(' ', '_')} {'?' if a is None else format(a, '.4f')}")
    return rows


def _fields(words):
    return {k: v for k, _, v in (w.partition("=") for w in words)}


def read(path):
    """The engine's answer as a dict."""
    p = {"areas": [], "rows": [], "vias": [], "edges": [], "nets": {}, "moves": [], "last_resort": [], "missing": [], "ground": [], "secs": 0.0}
    num = lambda d, keys: {k: (float(v) if k in keys else v) for k, v in d.items()}      # noqa: E731
    with open(path) as f:
        for line in f:
            w = line.split()
            if not w:
                continue
            if w[0] == "SGRID":
                p["grid"] = {"cell": float(w[1]), "x0": float(w[2]), "y0": float(w[3]), "nx": int(w[4]), "ny": int(w[5])}
            elif w[0] == "SROW":
                p["rows"].append((w[1], w[2], int(w[3]), int(w[4]), int(w[5])))
            elif w[0] == "SUPPLY":
                v = [float(x) for x in w[4:]]
                p["areas"].append((w[1], w[2], list(zip(v[0::2], v[1::2]))))
            elif w[0] == "SVIA":
                p["vias"].append((w[1], float(w[2]), float(w[3])))
            elif w[0] == "EDGE":
                e = num(_fields(w[1:]), ("amps", "need", "got"))
                p["edges"].append(dict(e, short=e["short"] == "1", vias=int(e["vias"])))
            elif w[0] == "SUPPLYNET":
                d = _fields(w[1:])
                p["nets"][d["net"]] = dict(num(d, ("amps", "carried", "drop_mv", "dense", "dense_mm2", "via_max", "via_limit", "mm2", "peak_a", "peak_s")),
                                           vias=int(d["vias"]), via_over=int(d.get("via_over", 0)))
                p["nets"][d["net"]]["short"] = d["short"] == "1"
            elif w[0] == "MOVE":
                p["moves"].append(num(_fields(w[1:]), ("dx", "dy", "limit")))
            elif w[0] == "RESORT":
                d = _fields(w[1:])
                p["last_resort"].append(dict(d, text=d.get("text", "").replace("_", " ")))
            elif w[0] == "MISSING":
                d = _fields(w[1:])
                p["missing"].append((d["net"], d["text"].replace("_", " ")))
            elif w[0] == "GROUND":
                d = _fields(w[1:])
                p["ground"].append({"layer": d["layer"], "taken_mm2": float(d["taken_mm2"]), "pieces": int(d["pieces"])})
            elif w[0] == "TIME":
                p["secs"] = float(_fields(w[1:])["secs"])
    p["short"] = sorted(n for n, d in p["nets"].items() if d["short"])
    p["via_over"] = sorted(n for n, d in p["nets"].items() if d["via_over"])
    p["measured"], p["met"] = None, []                  # the plan's own figures are a plan: "met" is said by judge() alone
    return p


def plan(txt, board, cons, work, log=None, hints=(), **opts):
    """Plan the heavy supplies of the router input `txt` (made from `board`).  `hints`: (net, x, y) places where a check found the
    copper too hot or too narrow; the branch there gets more.  -> the plan (see read), None when there is nothing to plan."""
    exe = binary()
    rows = terminals(board, cons) if exe else []
    if not exe or not heavy(cons):
        return None
    inp, out = os.path.join(work, "supplyplan.txt"), os.path.join(work, "supplyplan.out")
    with open(txt) as f, open(inp, "w") as g:
        g.write(f.read().rstrip("\n") + "\n" + "\n".join(rows + [f"HINT {n.replace(' ', '_')} {x:.3f} {y:.3f}" for n, x, y in hints]) + "\n")
    r = subprocess.run(["nice", exe, inp, out] + [f"{k}={v}" for k, v in sorted(opts.items())], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if log:
            log(line)
    if r.returncode or not os.path.exists(out):
        raise RuntimeError("supplyplan failed: " + (r.stderr or r.stdout)[-800:])
    p = read(out)
    return p if p["nets"] else None


def router_rows(p):
    """Rows the router's engine reads after its own input: the copper that is laid before any signal, and its vias."""
    rows = [f"SUPPLY {net} {layer} {len(pts)} " + " ".join(f"{x:.3f} {y:.3f}" for x, y in pts) for net, layer, pts in p["areas"]]
    rows += [f"SRECT {net} {layer} {x0:.4f} {y0:.4f} {x1:.4f} {y1:.4f}" for net, layer, x0, y0, x1, y1 in rects(p)]
    return rows + [f"SVIA {net} {x:.4f} {y:.4f}" for net, x, y in p["vias"]]


def rects(p):
    """The plan's copper as rectangles in mm, (net, layer, x0, y0, x1, y1): exactly its cells, each run of equal rows one rectangle."""
    g = p.get("grid")
    out, open_ = [], {}
    for net, layer, y, x0, x1 in sorted(p["rows"], key=lambda r: (r[0], r[1], r[3], r[4], r[2])):
        k = (net, layer, x0, x1)
        if k in open_ and open_[k][1] == y - 1:
            open_[k][1] = y
        else:
            open_[k] = [y, y]
            out.append((k, open_[k]))
    h = g["cell"] if g else 0.0
    return [(net, layer, g["x0"] + (x0 - 0.5) * h, g["y0"] + (ya - 0.5) * h, g["x0"] + (x1 + 0.5) * h, g["y0"] + (yb + 0.5) * h)
            for (net, layer, x0, x1), (ya, yb) in out]


def links(p):
    """What the placer keeps together: every branch as (from part, to part, net, limit_mm, weight).  The weight is the current times
    the width it needs, so the heaviest branch pulls hardest; the limit is the length the branch may have at the width it reached."""
    out = []
    for e in p["edges"]:
        out.append((e["from"], e["to"], e["net"], round(max(2.0, 0.5 * e["need"]), 2), round(e["amps"] * e["need"], 2)))
    return sorted(out, key=lambda r: -r[4])


def _sets(plan):
    """SET rows: the loads behind every branch of the plan, which one cut has to feed together."""
    below = {}
    for e in plan["edges"]:
        below.setdefault((e["net"], e["from"]), []).append(e["to"])
    def behind(net, part):                                # noqa: E306
        return [part] + [x for nxt in below.get((net, part), []) for x in behind(net, nxt)]
    return sorted({f"SET {e['net']} {','.join(sorted(behind(e['net'], e['to'])))}" for e in plan["edges"]})


def _rings(poly, mm):
    """Every outline of a KiCad polygon set with its holes -> [[ring, ..]]; a ring is [(x, y) mm]."""
    ring = lambda c: [(mm(c.CPoint(k).x), mm(c.CPoint(k).y)) for k in range(c.PointCount())]      # noqa: E731
    return [[ring(poly.Outline(i))] + [ring(poly.Hole(i, j)) for j in range(poly.HoleCount(i))] for i in range(poly.OutlineCount())]


def _flat(rings):
    return " ".join(f"{len(r)} " + " ".join(f"{x:.4f} {y:.4f}" for x, y in r) for r in rings)


def copper(board, nets):
    """The copper of `nets` as it is on the board file, fills as KiCad filled them: POLY / SEG / VIA / PAD rows, the copper
    layer names in stack order, and "thickness smallest-gap" of the board.  Net and part names carry `_` for a blank."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    mm, ids = pcbnew.ToMM, list(b.GetEnabledLayers().CuStack())
    name = {i: b.GetLayerName(i) for i in ids}
    safe = lambda t: str(t).replace(" ", "_")             # noqa: E731
    want = {b.FindNet(n).GetNetCode(): safe(n) for n in nets if b.FindNet(n)}
    rows = []
    for z in b.Zones():
        if z.GetNetCode() in want and not z.GetIsRuleArea():
            for i in (i for i in ids if z.IsOnLayer(i)):
                rows += [f"POLY {want[z.GetNetCode()]} {name[i]} {_flat(r)}" for r in _rings(z.GetFilledPolysList(i), mm)]
    for t in b.GetTracks():
        if t.GetNetCode() not in want:
            continue
        net, at = want[t.GetNetCode()], t.GetPosition()
        if t.GetClass() == "PCB_VIA":
            on = [i for i in ids if t.IsOnLayer(i)]
            rows.append(f"VIA {net} {mm(at.x):.4f} {mm(at.y):.4f} {mm(t.GetWidth(on[0])):.4f} {mm(t.GetDrillValue()):.4f} {name[on[0]]} {name[on[-1]]}")
        elif t.GetClass() == "PCB_ARC":
            poly = pcbnew.SHAPE_POLY_SET()
            t.TransformShapeToPolygon(poly, t.GetLayer(), 0, pcbnew.FromMM(0.005), pcbnew.ERROR_INSIDE)
            rows += [f"POLY {net} {name[t.GetLayer()]} {_flat(r)}" for r in _rings(poly, mm)]
        else:
            s, e = t.GetStart(), t.GetEnd()
            rows.append(f"SEG {net} {name[t.GetLayer()]} {mm(s.x):.4f} {mm(s.y):.4f} {mm(e.x):.4f} {mm(e.y):.4f} {mm(t.GetWidth()):.4f}")
    for f in b.GetFootprints():
        for k, pad in enumerate(f.Pads()):
            if pad.GetNetCode() not in want:
                continue
            plated = pad.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
            head = f"PAD {want[pad.GetNetCode()]} {safe(f.GetReference())} {safe(pad.GetNumber()) or '-'}.{k}"
            at = pad.GetPosition()
            for i in (i for i in ids if pad.IsOnLayer(i)):
                for r in _rings(pad.GetEffectivePolygon(i, pcbnew.ERROR_INSIDE), mm):
                    rows.append(f"{head} {name[i]} {mm(pad.GetDrillSize().x) if plated else 0:.4f} {mm(at.x):.4f} {mm(at.y):.4f} {_flat(r)}")
    ds = b.GetDesignSettings()
    gap = min(c for c in [ds.m_MinClearance, ds.m_NetSettings.GetDefaultNetclass().GetClearance()] if c > 0)
    return rows, [name[i] for i in ids], f"{mm(ds.GetBoardThickness())} {mm(gap)}"


def judge_rows(board, cons, plan=None):
    """The measurement's input for `board`: the rule, the layers, the heavy supplies with their ends, and their copper.
    -> (rows, {net: reason} of supplies that cannot be measured)."""
    from . import power as PW
    rails = heavy(cons)
    shapes, names, board_rule = copper(board, rails)
    oz = {r.get("name"): r.get("weight_oz") for r in (cons.get("stackup") or {}).get("layers") or [] if r.get("type") == "copper"}
    blank = [n for n in names if not isinstance(oz.get(n), (int, float)) or not oz[n] > 0]
    if blank:
        return [], {n.replace(" ", "_"): "copper_weight_unknown:" + ",".join(blank) for n in rails}
    flow = ((cons.get("flow") or {}).get("autoroute") or {}).get("rise_c", PW.DEFAULT_RISE_C)
    rise = min([float(flow)] + [r["rise_c"] for r in rails.values()])              # one rise for the run: the strictest declared
    rows = [f"RULE {rise} {PW._plating_um() / 1000.0} {board_rule}"]
    rows += [f"LAYER {n} {oz[n]} {int(n not in ('F.Cu', 'B.Cu'))}" for n in names]
    rows += [f"NET {n.replace(' ', '_')} {r['current_a'] or 0:.4f}" for n, r in sorted(rails.items())]
    return rows + terminals(board, cons) + (_sets(plan) if plan else []) + shapes, {}


def judge(board, cons, work, plan=None):
    """What the copper ON the board carries, measured from the source pads to the load pads of every heavy supply by
    native/supplymeasure.rs: the narrowest cross-section for every load and group of loads, and the current of every via barrel.
    -> {net: {met, why, amps, carried, via_max, via_limit, via_over, sets: [{loads, amps, need_mm, reached_mm, at, layer, ..}]}},
    or None without a compiler (then nothing is met).  With `plan`, the answer is also stored in it."""
    exe = binary(src=JUDGE)
    if not exe:
        return None
    rows, blank = judge_rows(board, cons, plan)
    out = {n: {"met": False, "why": why, "sets": []} for n, why in blank.items()}
    if rows:
        src, dst = os.path.join(work, "supplymeasure.in"), os.path.join(work, "supplymeasure.out")
        with open(src, "w") as f:
            f.write("\n".join(rows) + "\n")
        subprocess.run([exe, src, dst], check=True)
        out.update(_measured(dst))
    if plan is not None:
        plan["measured"], plan["met"] = out, sorted(n for n, d in out.items() if d["met"])
    return out


def _measured(path):
    text = ("net", "loads", "why", "layer", "at", "via_at")
    out = {}
    with open(path) as f:
        for w in (line.split() for line in f):
            if w and w[0] in ("MSET", "MNET"):
                d = {k: (v if k in text else float(v)) for k, v in _fields(w[1:]).items()}
                d["met"] = d["met"] == 1
                if w[0] == "MNET":
                    out.setdefault(d["net"], {"sets": []}).update(d)
                else:
                    d["loads"] = d["loads"].split(",")
                    out.setdefault(d["net"], {"sets": []})["sets"].append(d)
    return out


def tightest(m):
    """The set of loads of one measured supply that its copper carries least of; None when no set was measured."""
    return min(m["sets"], key=lambda d: (d["carried"] / d["amps"] if d["amps"] else 1.0, -d["amps"]), default=None)


def _verdict(m):
    if m is None:
        return "NOT MEASURED (planned only)"
    t, why = tightest(m), m["why"].replace("_", " ")
    cut = (f": {'+'.join(t['loads'])} {t['amps']:.1f} A needs {t['need_mm']:.1f} mm, {'at least ' if t.get('more') else ''}{t['reached_mm']:.1f} mm "
           f"measured at {t['at']} on {t['layer']}" + (f" with {t['cut_vias']:.0f} vias in the cut" if t["cut_vias"] else "")) if t else ""
    vias = f", via {m['via_max']:.2f} of {m['via_limit']:.2f} A" + (f", {m['via_over']:.0f} above the limit" if m["via_over"] else "") if m.get("via_limit") else ""
    return ("met" if m["met"] else f"NOT MET ({why})") + cut + vias


def report(p):
    """One line per supply and per branch, for a log.  "met" comes from the measurement of the laid copper (judge), never from
    the plan's own figures."""
    lines = []
    for net, d in sorted(p["nets"].items(), key=lambda kv: -kv[1]["amps"]):
        lines.append(f"supply {net}: {d['amps']:.1f} A, plan carries {d['carried']:.1f} A, drop {d['drop_mv']:.1f} mV, densest place {d['dense']:.2f} of the "
                     f"rule, via {d['via_max']:.2f} of {d['via_limit']:.2f} A, {d['vias']} vias, {d['mm2']:.0f} mm2"
                     + (f", peak {d['peak_a']:.1f} A for {d['peak_s']:g} s" if d.get("peak_a") else "") + (", plan SHORT" if d["short"] else "")
                     + (f", {d['via_over']} vias above their limit" if d["via_over"] else ""))
        lines.append(f"  measured on the copper: {_verdict((p.get('measured') or {}).get(net))}")
        for e in (e for e in p["edges"] if e["net"] == net):
            lines.append(f"  {e['from']} -> {e['to']}: {e['amps']:.1f} A needs {e['need']:.1f} mm, plan reaches {e['got']:.1f} mm on {e['layers']}"
                         + (" SHORT" if e["short"] else ""))
    lines += [f"missing {net}: {text}" for net, text in p["missing"]]
    lines += [f"move {m['ref']} by {m['dx']:.1f}, {m['dy']:.1f} mm ({m['why'].replace('_', ' ')}, {m['net']})" for m in p["moves"]]
    lines += [f"last resort {r['kind']} for {r['net']} {r['from']} -> {r['to']}: {r['text']}" for r in p["last_resort"]]
    return lines


def lay(board, p, out, clearance=0.2, cons=None):
    """Write `board` with the plan on it as filled areas and vias.  Areas of the plan come before every other area.  With the
    constraints, the copper KiCad filled is measured afterwards (judge): only that says which supplies are met."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    names = {n.replace(" ", "_"): n for n in (str(k) for k in b.GetNetsByName().keys())}
    ds = b.GetDesignSettings()
    dc = ds.m_NetSettings.GetDefaultNetclass()
    vd, vh = max(dc.GetViaDiameter(), ds.m_ViasMinSize), max(dc.GetViaDrill(), ds.m_MinThroughDrill)
    top = max([z.GetAssignedPriority() for z in b.Zones()] or [0]) + 1
    for net, layer, pts in p["areas"]:
        z = pcbnew.ZONE(b)
        z.SetLayer(b.GetLayerID(layer))
        z.SetNet(b.FindNet(names[net]))
        z.SetAssignedPriority(top)
        z.SetLocalClearance(pcbnew.FromMM(clearance))
        z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        z.SetMinThickness(pcbnew.FromMM(0.2))
        z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_ALWAYS)
        o = z.Outline()
        o.NewOutline()
        for x, y in pts:
            o.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        b.Add(z)
    for net, x, y in p["vias"]:
        v = pcbnew.PCB_VIA(b)
        v.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
        v.SetWidth(vd)
        v.SetDrill(vh)
        v.SetNet(b.FindNet(names[net]))
        b.Add(v)
    pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    pcbnew.SaveBoard(out, b)
    if cons is not None:
        judge(out, cons, os.path.dirname(os.path.abspath(out)), p)
    return {"areas": len(p["areas"]), "vias": len(p["vias"])}
