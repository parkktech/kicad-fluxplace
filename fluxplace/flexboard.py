"""flex-board: draw a flex board that has no outline tool: outline with tails, stiffeners, bend areas, cut lines, pours and the first part
positions, all from the constraints; parts and nets from the schematic.  The board then goes through the normal flow (route-ready, pipeline).

    [flexboard]
    origin = [120, 80]            # sheet position of the point the project calls 0,0: aux origin (drill, pos, 3D export); all coordinates below are SHEET mm
    outline = [[x, y], ...]
    thickness = 0.2 / track = 0.11 / clearance = 0.11 / drill = 0.3 / via = 0.55 / edge = 0.25 / net_track = 0.127 / silk_refs = false
    layers = { "User.1" = "Stiffener.B" }     # names for user layers
    [flexboard.at]                # first position of every part: [x, y, angle], then "lock" and/or "back" (on the bottom side; angle as KiCad shows it there)
    U1 = [130, 82, 0]
    [[flexboard.stiffener]]       # drawn on `layer` (User.1)
    rect = [x0, y0, x1, y1]       # or outline = [[x, y], ...] for any other shape
    fill = true                   # a filled area, as some fabs want it; absent = the outline as a line
    openings_of = ["J1"]          # with fill: circles these footprints draw on the same layer are cut out
    [[flexboard.bend]]            # drawn on `layer` (User.2) + a rule area `name`: no vias, no pads, no parts
    name = "bend_1"
    rect = [...]
    [[flexboard.cut]]             # a tail that is cut off later: dashed silkscreen line and a text
    line = [x0, y0, x1, y1]
    text = "CUT"
    text_at = [x, y]
    [[flexboard.pour]]
    net = "GND"
    layers = ["F.Cu", "B.Cu"]
    hatch = [0.2, 0.4]            # line, gap; absent = solid
    [flexboard.copper]            # a family of boards that share a section: take its tracks and vias from the finished member, locked
    from = "../size8/b.kicad_pcb" # beside this constraints file; measured from both boards' `origin`
    skip = ["LED*"]               # nets that differ between the members: the router lays those
"""
import json
import math
import os
import subprocess
import tempfile

KEYS = {"origin", "outline", "thickness", "track", "clearance", "drill", "via", "edge", "net_track", "layers", "at", "stiffener", "bend", "cut", "pour",
        "silk_refs", "spokes", "copper"}


def sexp(text):
    """s-expression text -> nested lists of strings."""
    import re
    out = [[]]
    for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)', text):
        if m.group(2) == "(":
            out.append([])
        elif m.group(2) == ")":
            x = out.pop()
            out[-1].append(x)
        else:
            out[-1].append(re.sub(r"\\(.)", r"\1", m.group(1)) if m.group(1) is not None else m.group(3))
    return out[0][0]


def _kids(node, name):
    return [x for x in node if isinstance(x, list) and x and x[0] == name]


def _val(node, name, d=""):
    k = _kids(node, name)
    return k[0][1] if k and len(k[0]) > 1 and isinstance(k[0][1], str) else d


def parse_netlist(text):
    """kicad netlist -> (parts {ref: {fp, value, path, sheet, file, fields, dnp, no_bom}}, nets {name: [(ref, pin)]})."""
    t = sexp(text)
    parts, nets = {}, {}
    for c in _kids(_kids(t, "components")[0], "comp"):
        sp = (_kids(c, "sheetpath") or [[]])[0]
        prop = {_val(p, "name"): _val(p, "value") for p in _kids(c, "property")}
        fields = {}
        for f in _kids((_kids(c, "fields") or [[]])[0], "field"):
            v = [x for x in f[1:] if isinstance(x, str)]
            fields[_val(f, "name")] = v[0] if v else ""
        parts[_val(c, "ref")] = {"fp": _val(c, "footprint"), "value": _val(c, "value"), "path": _val(sp, "tstamps", "/") + _val(c, "tstamps"),
                                 "sheet": prop.get("Sheetname", ""), "file": prop.get("Sheetfile", ""), "fields": fields,
                                 "dnp": "dnp" in prop, "no_bom": "exclude_from_bom" in prop}
    for n in _kids(_kids(t, "nets")[0], "net"):
        nets[_val(n, "name")] = [(_val(x, "ref"), _val(x, "pin")) for x in _kids(n, "node")]
    return parts, nets


def _box(q):
    return [(q[0], q[1]), (q[2], q[1]), (q[2], q[3]), (q[0], q[3])]


def _overlap(poly, q, eps=1e-6):
    """does the polygon cover any area of the rectangle q?  (clip it to the rectangle, look at what is left)"""
    for ax, lim, sign in ((0, q[0], 1), (0, q[2], -1), (1, q[1], 1), (1, q[3], -1)):
        out = []
        for a, b in zip(poly, poly[1:] + poly[:1]):
            da, db = sign * (a[ax] - lim), sign * (b[ax] - lim)
            if da >= 0:
                out.append(a)
            if (da > 0 > db) or (da < 0 < db):
                t = da / (da - db)
                out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        poly = out
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2 > eps


def check(fb, parts):
    """problems that stop the drawing, as text."""
    bad = [f"unknown key [flexboard] {k}" for k in sorted(set(fb) - KEYS)]
    if len(fb.get("outline", [])) < 3:
        bad.append("outline needs 3 points or more")
    at = fb.get("at", {})
    bad += [f"no position for {r}" for r in sorted(set(parts) - set(at))] + [f"position for {r}, which the schematic does not have" for r in sorted(set(at) - set(parts))]
    bad += [f"{r} has no footprint" for r, p in sorted(parts.items()) if not p["fp"]]
    bad += [f"{r}: {w!r} is not \"lock\" or \"back\"" for r, a in sorted(at.items()) for w in a[3:] if w not in ("lock", "back")]
    bad += [f"stiffener {i + 1}: openings_of names {r}, which the schematic does not have" for i, a in enumerate(fb.get("stiffener", [])) for r in a.get("openings_of", []) if r not in parts]
    for k in ("stiffener", "bend"):
        for i, a in enumerate(fb.get(k, [])):
            if k == "stiffener" and "outline" in a:
                if len(a["outline"]) < 3 or "rect" in a:
                    bad.append(f"{k} {i + 1}: outline needs 3 points or more, and no rect beside it")
                continue
            q = a.get("rect", [])
            if len(q) != 4 or q[0] >= q[2] or q[1] >= q[3]:
                bad.append(f"{k} {i + 1}: rect must be [x0, y0, x1, y1] with x0 < x1, y0 < y1")
    st = [_box(a["rect"]) if len(a.get("rect", [])) == 4 else a.get("outline", []) for a in fb.get("stiffener", [])]
    for a in fb.get("bend", []):
        q = a.get("rect", [0, 0, 0, 0])
        if len(q) == 4 and any(_overlap(p, q) for p in st):
            bad.append(f"bend {a.get('name', '?')} lies under a stiffener: it cannot bend there")
    cu = fb.get("copper", {})
    if cu and (not cu.get("from") or set(cu) - {"from", "skip"}):
        bad.append("copper needs `from`, and knows only `from` and `skip`")
    return bad


def take_copper(b, origin, src, skip=()):
    """Copy the tracks and vias of the finished board `src` onto `b`, locked, moved by the difference of the two origins.  Every pad of a copied
    net must stand at the same place on both boards, else ValueError: copper that misses its pad must never be laid.  Parts that `src` does not
    have may join a copied net: the router ties them to the locked copper.  -> number of items"""
    import fnmatch
    import pcbnew
    s = pcbnew.LoadBoard(src)
    o, mm = s.GetDesignSettings().GetAuxOrigin(), pcbnew.FromMM
    d = pcbnew.VECTOR2I(mm(float(origin[0])) - o.x, mm(float(origin[1])) - o.y)
    left = lambda n: not n or any(fnmatch.fnmatchcase(n, g) for g in skip)                         # noqa: E731
    known = {f.GetReference() for f in s.GetFootprints()}

    def pads(board, x=0, y=0):
        out = {}
        for f in board.GetFootprints():
            if f.GetReference() not in known:               # a part this board has in addition
                continue
            for p in f.Pads():
                if not left(p.GetNetname()):
                    q = p.GetPosition()
                    out.setdefault(p.GetNetname(), []).append((f.GetReference(), p.GetNumber(), q.x + x, q.y + y, p.IsOnLayer(pcbnew.F_Cu), p.IsOnLayer(pcbnew.B_Cu)))
        return {n: sorted(v) for n, v in out.items()}
    here, there = pads(b), pads(s, d.x, d.y)
    name = os.path.basename(src)
    bad = [f"net {n} is not on both boards" for n in sorted(set(here) ^ set(there))]
    for n in sorted(set(here) & set(there)):
        off = {p[0] for p, q in zip(here[n], there[n]) if p[:2] != q[:2] or p[4:] != q[4:] or abs(p[2] - q[2]) > 1000 or abs(p[3] - q[3]) > 1000}
        if off or len(here[n]) != len(there[n]):
            bad.append(f"net {n}: {', '.join(sorted(off)) or 'its pads'} not at the same place as on {name}")
    if bad:
        raise ValueError("; ".join(bad))
    n = 0
    for t in s.GetTracks():
        if left(t.GetNetname()):
            continue
        if t.Type() == pcbnew.PCB_VIA_T:
            k = pcbnew.PCB_VIA(b)
            k.SetPosition(t.GetPosition() + d), k.SetWidth(t.GetWidth(pcbnew.F_Cu)), k.SetDrill(t.GetDrillValue()), k.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        else:
            k = pcbnew.PCB_TRACK(b)
            k.SetStart(t.GetStart() + d), k.SetEnd(t.GetEnd() + d), k.SetWidth(t.GetWidth()), k.SetLayer(t.GetLayer())
        k.SetNet(b.FindNet(t.GetNetname())), k.SetLocked(True)
        b.Add(k)
        n += 1
    return n


def netlist(sch):
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "n.net")
        r = subprocess.run(["kicad-cli", "sch", "export", "netlist", "--format", "kicadsexpr", "-o", out, sch], capture_output=True, text=True)
        if not os.path.isfile(out):
            raise RuntimeError("netlist export failed: " + (r.stderr or r.stdout).strip()[-300:])
        with open(out, encoding="utf-8") as f:
            return parse_netlist(f.read())


def fp_dirs(folder):
    """library name -> .pretty folder: the project's fp-lib-table, then the KiCad libraries."""
    lib = {}
    p = os.path.join(folder, "fp-lib-table")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            for r in _kids(sexp(f.read()), "lib"):
                lib[_val(r, "name")] = _val(r, "uri").replace("${KIPRJMOD}", folder)
    std = os.environ.get("KICAD10_FOOTPRINT_DIR", "/usr/share/kicad/footprints")
    return lambda n: lib.get(n) or os.path.join(std, n + ".pretty")


def draw(sch, cons, out, base="."):
    """-> {"parts": n, "nets": n}, and "copper": n with [flexboard.copper] (`from` counts from `base`); raises ValueError with every problem at once."""
    import pcbnew
    fb = cons.get("flexboard") or {}
    parts, nets = netlist(sch)
    bad = check(fb, parts)
    if bad:
        raise ValueError("; ".join(bad))
    mm = pcbnew.FromMM
    V = lambda x, y: pcbnew.VECTOR2I(mm(float(x)), mm(float(y)))                                   # noqa: E731
    b = pcbnew.BOARD()
    b.SetCopperLayerCount(2)
    ds = b.GetDesignSettings()
    g = lambda k, d: mm(float(fb.get(k, d)))                                                       # noqa: E731
    ds.SetBoardThickness(g("thickness", 0.2))
    ds.m_TrackMinWidth, ds.m_MinClearance, ds.m_MinThroughDrill = g("track", 0.11), g("clearance", 0.11), g("drill", 0.3)
    ds.m_ViasMinSize, ds.m_CopperEdgeClearance = g("via", 0.55), g("edge", 0.25)
    ds.m_ViasMinAnnularWidth = (ds.m_ViasMinSize - ds.m_MinThroughDrill) // 2
    ds.m_MinResolvedSpokes = int(fb.get("spokes", 1))
    nc = ds.m_NetSettings.GetDefaultNetclass()
    nc.SetClearance(g("clearance", 0.11)), nc.SetTrackWidth(g("net_track", 0.127)), nc.SetViaDiameter(g("via", 0.55)), nc.SetViaDrill(g("drill", 0.3))
    lid = lambda n: {"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu}.get(n) if n.endswith(".Cu") else getattr(pcbnew, n.replace(".", "_"))   # noqa: E731
    ls = b.GetEnabledLayers()
    names = {"User.1": "Stiffener", "User.2": "Bend", **fb.get("layers", {})}
    for n in names:
        ls.addLayer(lid(n))
    b.SetEnabledLayers(ls)
    for n, t in names.items():
        b.SetLayerName(lid(n), t)

    def lines(layer, pts, w, close=True):
        for p, q in zip(pts, pts[1:] + pts[:1] if close else pts[1:]):
            s = pcbnew.PCB_SHAPE(b)
            s.SetShape(pcbnew.SHAPE_T_SEGMENT), s.SetStart(V(*p)), s.SetEnd(V(*q)), s.SetLayer(layer), s.SetWidth(mm(w))
            b.Add(s)

    def area(pts):
        z = pcbnew.ZONE(b)
        ol = z.Outline()
        ol.NewOutline()
        for x, y in pts:
            ol.Append(mm(float(x)), mm(float(y)))
        return z

    lines(pcbnew.Edge_Cuts, fb["outline"], 0.05)
    for a in fb.get("stiffener", []):
        if not a.get("fill"):
            lines(lid(a.get("layer", "User.1")), a["outline"] if "outline" in a else _box(a["rect"]), 0.05)
    for a in fb.get("bend", []):
        lines(lid(a.get("layer", "User.2")), _box(a["rect"]), 0.05)
        z = area(_box(a["rect"]))
        z.SetIsRuleArea(True), z.SetZoneName(a["name"]), z.SetLayerSet(pcbnew.LSET.AllCuMask())
        z.SetDoNotAllowVias(True), z.SetDoNotAllowPads(True), z.SetDoNotAllowFootprints(True), z.SetDoNotAllowTracks(False), z.SetDoNotAllowZoneFills(False)
        b.Add(z)
    for a in fb.get("cut", []):
        x0, y0, x1, y1 = map(float, a["line"])
        n = max(3, int(((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 / 0.5) | 1)                          # dash 0.5, gap 0.5, a dash at both ends
        for i in range(0, n, 2):
            lines(pcbnew.F_SilkS, [(x0 + (x1 - x0) * t / n, y0 + (y1 - y0) * t / n) for t in (i, i + 1)], 0.15, False)
        if a.get("text"):
            t = pcbnew.PCB_TEXT(b)
            h = float(a.get("height", 0.8))
            t.SetText(a["text"]), t.SetPosition(V(*a["text_at"])), t.SetLayer(pcbnew.F_SilkS), t.SetTextSize(V(h, h)), t.SetTextThickness(mm(h * 0.15))
            b.Add(t)
    net = {}
    for n in nets:
        net[n] = pcbnew.NETINFO_ITEM(b, n)
        b.Add(net[n])
    pin = {(r, p): n for n, rows in nets.items() for r, p in rows}
    where = fp_dirs(os.path.dirname(os.path.abspath(sch)))
    for ref, p in parts.items():
        lib, name = p["fp"].split(":", 1)
        f = pcbnew.FootprintLoad(where(lib), name)
        if f is None:
            raise ValueError(f"footprint not found: {p['fp']} for {ref}")
        f.SetReference(ref), f.SetValue(p["value"]), f.SetFPIDAsString(p["fp"]), f.SetPath(pcbnew.KIID_PATH(p["path"]))
        f.SetSheetname(p["sheet"]), f.SetSheetfile(p["file"])
        for k, v in p["fields"].items():
            if k not in ("Footprint", "Reference", "Value", "Datasheet", "Description") or v:
                f.SetField(k, v)
        f.SetDNP(p["dnp"])
        f.SetExcludedFromBOM(p["no_bom"])
        b.Add(f)
        x, y, rot = fb["at"][ref][:3]
        if "back" in fb["at"][ref][3:]:
            f.Flip(f.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)
        f.SetPosition(V(x, y)), f.SetOrientationDegrees(float(rot)), f.SetLocked("lock" in fb["at"][ref][3:])
        for pad in f.Pads():
            n = net.get(pin.get((ref, pad.GetNumber())))
            if n:
                pad.SetNet(n)
        for t in f.GetFields():
            if not t.IsReference() or not fb.get("silk_refs", False):
                t.SetVisible(False)
    for a in [a for a in fb.get("stiffener", []) if a.get("fill")]:
        layer, ps = lid(a.get("layer", "User.1")), pcbnew.SHAPE_POLY_SET()
        ps.NewOutline()
        for x, y in a["outline"] if "outline" in a else _box(a["rect"]):
            ps.Append(V(x, y))
        for ref in a.get("openings_of", []):
            for s in b.FindFootprintByReference(ref).GraphicalItems():
                if s.GetLayer() == layer and s.GetClass() == "PCB_SHAPE" and s.GetShape() == pcbnew.SHAPE_T_CIRCLE:
                    c, o, r = pcbnew.SHAPE_POLY_SET(), s.GetCenter(), s.GetRadius()
                    c.NewOutline()
                    for k in range(72):
                        c.Append(pcbnew.VECTOR2I(int(o.x + r * math.cos(k * math.pi / 36)), int(o.y + r * math.sin(k * math.pi / 36))))
                    ps.BooleanSubtract(c)
        ps.Fracture()
        s = pcbnew.PCB_SHAPE(b)
        s.SetShape(pcbnew.SHAPE_T_POLY), s.SetPolyShape(ps), s.SetFilled(True), s.SetLayer(layer), s.SetWidth(0)
        b.Add(s)
    for a in fb.get("pour", []):
        for layer in a.get("layers", ["F.Cu", "B.Cu"]):
            z = area(a.get("outline") or fb["outline"])
            c = float(a.get("clearance", 0.15))
            z.SetLayer(lid(layer)), z.SetNet(net[a["net"]]), z.SetZoneName(f"{a['net']}_{layer[0]}"), z.SetLocalClearance(mm(c)), z.SetMinThickness(mm(0.15))
            z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL), z.SetThermalReliefGap(mm(0.15)), z.SetThermalReliefSpokeWidth(mm(0.2))
            if a.get("hatch"):
                z.SetFillMode(pcbnew.ZONE_FILL_MODE_HATCH_PATTERN), z.SetHatchThickness(mm(a["hatch"][0])), z.SetHatchGap(mm(a["hatch"][1]))
                z.SetHatchOrientation(pcbnew.EDA_ANGLE(45, pcbnew.DEGREES_T))
            b.Add(z)
    if fb.get("origin"):
        ds.SetAuxOrigin(V(*fb["origin"]))
    r = {"parts": len(parts), "nets": len(net)}
    if fb.get("copper"):
        src = os.path.join(base, fb["copper"]["from"])
        if not os.path.isfile(src):
            raise ValueError(f"copper: no board {src}")
        r["copper"] = take_copper(b, fb.get("origin", [0, 0]), src, fb["copper"].get("skip", []))
    b.Save(out)
    return r


def main(sch, cons_path, out):
    import tomllib
    with open(cons_path, "rb") as f:
        cons = tomllib.load(f)
    try:
        r = draw(sch, cons, out, os.path.dirname(os.path.abspath(cons_path)))
    except (ValueError, RuntimeError) as e:
        raise SystemExit(f"flex-board: NOTHING WRITTEN: {e}")
    print(f"flex-board: {r['parts']} parts, {r['nets']} nets" + (f", {r['copper']} tracks and vias taken over, locked" if "copper" in r else "") + f" -> {out}")
    return json.dumps(r)
