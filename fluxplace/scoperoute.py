"""scoperoute: a part of a board laid by the whole-board engine (autoroute.py, native/autoroute.rs).

Why: the commands that route only a part (finish, repair-region, join-gaps, pairs, fanout, lay) each drove their own search, most
of them through files and a Java process, and needed minutes where the engine needs seconds for the whole board.  Here the same
engine gets a narrowed input: the chosen nets are free, all other copper is a fixed obstacle, an area limits where copper may go.

  nets   the nets that may get new copper; every other net is an obstacle with its pads, tracks and vias
  area   (x0, y0, x1, y1) mm: new copper lies inside it; pads outside it ask for nothing
  rip    unlocked copper of the free nets (inside the area) is taken out first and laid again; locked copper never is

The engine's input format is the whole interface: a net without a NET row is an obstacle, a `PAD @lock` row is copper that stays,
LOOP 0 sets the extent of the grid, AREA rows keep copper out.  Nothing of the engine is changed for a scoped run.
Opt-in like the engine itself: `[flow.autoroute] enable`.
"""
import os

from . import autoroute as AR

FAR_MM = 3.0            # an obstacle further than this from the area cannot matter: clearance plus half a track is far below it
HEAD = "~"              # fixed copper of a free net is a start point like a pad: the engine drops `@` rows from the terminals


def _bbox(pts):
    xs, ys = pts[0::2], pts[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def _rowbox(w, at):
    """The box of the outline in a row; its point count stands at w[at]. A PAD row may go on behind its outline (the angle of
    its spokes), and that is no coordinate."""
    return _bbox([float(v) for v in w[at + 1:at + 1 + 2 * int(w[at])]])


def _apart(a, b, by=0.0):
    return a[0] > b[2] + by or b[0] > a[2] + by or a[1] > b[3] + by or b[1] > a[3] + by


def clip(pts, box):
    """The polygon [(x, y)] cut to the box, edge by edge."""
    x0, y0, x1, y1 = box
    for axis, lim, keep_low in ((0, x0, False), (0, x1, True), (1, y0, False), (1, y1, True)):
        ok = (lambda p: p[axis] <= lim) if keep_low else (lambda p: p[axis] >= lim)       # noqa: E731
        out = []
        for a, c in zip(pts, pts[1:] + pts[:1]):
            if ok(a) != ok(c):
                t = (lim - a[axis]) / (c[axis] - a[axis])
                cut = (a[0] + t * (c[0] - a[0]), a[1] + t * (c[1] - a[1]))
                out += [a, cut] if ok(a) else [cut]
            elif ok(a):
                out.append(a)
        pts = out
        if len(pts) < 3:
            return []
    return pts


def _ordered(rows):
    """PAD rows in an order of their own: the engine breaks ties by row number, and a board file without ids is read in another
    order every time."""
    pads = sorted((r for r in rows if r.startswith("PAD ")), key=lambda r: (r.startswith("PAD @"), r))
    return [r for r in rows if not r.startswith("PAD ")] + pads


def _ring(box, grown, mask):
    """AREA rows for the frame between the area and the grid's edge: no track, no via."""
    (x0, y0, x1, y1), (g0, h0, g1, h1) = box, grown
    rects = ((g0, h0, x0, h1), (x1, h0, g1, h1), (x0, h0, x1, y0), (x0, y1, x1, h1))
    return [f"AREA 1 1 {mask} " + AR._poly([(a, b), (c, b), (c, d), (a, d)]) for a, b, c, d in rects if c - a > 1e-6 and d - b > 1e-6]


def _asking(rows, free, box):
    """The free nets with at least two pads or pieces of copper in the box: one alone asks for nothing."""
    n = {}
    for w in (r.split(" ") for r in rows if r.startswith("PAD ")):
        if w[3] in free and not (box and _apart(_rowbox(w, 9), box)):
            n[w[3]] = n.get(w[3], 0) + 1
    return {k for k, v in n.items() if v > 1}


def narrow(rows, free, signal, box=None, leave=()):
    """The engine's input for the whole board -> the input of a scoped run (lists of text rows).
    leave: pins ("REF.PIN") of other nets that must keep a way out: each is laid a short way to any free via place, beside the free nets.
    free: net names as the rows spell them.  signal: layers that may carry new tracks.  -> (rows, why not)."""
    rule = next(r for r in rows if r.startswith("RULE ")).split()
    grid, via, edge = float(rule[1]), float(rule[2]), float(rule[6])
    layers = sum(r.startswith("LAYER ") for r in rows)
    grown = None
    if box:
        m = edge + max(0.5, via / 2) + 2 * grid                         # the grid's own edge must not reach into the area
        grown = (box[0] - m, box[1] - m, box[2] + m, box[3] + m)
    free = _asking(rows, free, box)
    kept = {w[3] for w in (r.split(" ") for r in rows if r.startswith("PAD ")) if f"{w[1]}.{w[2]}" in leave} - free - {"-"}
    out, first = [], True
    for r in _ordered(rows):
        w = r.split(" ")
        if w[0] == "LAYER":
            w[2] = "S" if w[1] in signal else "X"
        elif w[0] == "NET" and w[1] in kept:
            w[2:] = ["E", *w[3:5], "0", "-", "0", "0"]
        elif w[0] == "NET" and w[1] not in free:
            continue
        elif w[0] == "LOOP" and first and box:
            first = False
            pts = [float(v) for v in w[2:]]
            cut = clip(list(zip(pts[0::2], pts[1::2])), grown)
            if not cut:
                return [], "the area lies outside the board"
            w = ["LOOP", AR._poly(cut)]
        elif w[0] == "PAD":
            bb = _rowbox(w, 9)
            if box and (w[3] not in free or _apart(bb, box)):
                w[3] = "-"
                if _apart(bb, grown, FAR_MM):
                    continue
            if w[3] in kept and f"{w[1]}.{w[2]}" not in leave:
                w[3] = "-"
            if w[3] in free and w[1].startswith("@"):
                w[1] = HEAD + w[1][1:]
        elif w[0] == "AREA" and box and _apart(_rowbox(w, 4), grown):
            continue
        out.append(" ".join(w))
    if box:
        out += _ring(box, grown, (1 << layers) - 1)
    return out, None


def _ends(t):
    import pcbnew
    return [t.GetPosition()] if t.Type() == pcbnew.PCB_VIA_T else [t.GetStart(), t.GetEnd()]


def _pts(t):
    import pcbnew
    return [(pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)) for p in _ends(t)]


def _key(t):
    """What a track or via is, without its id: a board file may carry none, and then every load gives new ones."""
    import pcbnew
    size = t.GetDrillValue() if t.Type() == pcbnew.PCB_VIA_T else t.GetWidth()
    return (t.Type(), t.GetNetname(), t.GetLayer(), size, tuple(sorted((p.x, p.y) for p in _ends(t))))


def within(area, pts):
    return area is None or all(area[0] <= x <= area[2] and area[1] <= y <= area[3] for x, y in pts)


def prepare(board, cons, work, free=None, area=None, rip=False, log=None, traces=None):
    """Export `board` (read only) for a scoped run: the copper to lay again is left out, every other track and via is copper that
    stays.  -> {"rows", "free", "ripped": keys, "signal", "skipped": {net: why}, "word": {net: its word in the rows}} or
    {"refuse": why}."""
    import pcbnew
    from . import gaps as GP, preroute as PR, routediag as RD
    b = pcbnew.LoadBoard(board)
    signal, _ = PR.layer_split(RD.load(board), cons)
    zoned = {z.GetNetname() for z in b.Zones() if not z.GetIsRuleArea() and z.GetNetname()}
    count = {}
    for p in b.GetPads():
        count[p.GetNetname()] = count.get(p.GetNetname(), 0) + 1
    want = {n for n in count if n} if free is None else set(free)
    skipped = {n: "has a copper area" for n in want & zoned}
    skipped.update({n: "not on the board" for n in want if n not in count})
    want -= set(skipped)
    ripped = []
    for t in list(b.GetTracks()):
        if rip and not t.IsLocked() and t.GetNetname() in want and within(area, _pts(t)):
            ripped.append(_key(t))
            b.Delete(t)
        else:
            t.SetLocked(True)
    for z in [z for z in b.Zones() if not z.GetIsRuleArea()]:           # areas stay on the real board; KiCad fills them again
        b.Delete(z)
    tmp, txt = os.path.join(work, "scope.kicad_pcb"), os.path.join(work, "scope.txt")
    GP._sidecars(board, tmp)
    b.Save(tmp)
    r = AR.export(tmp, txt, cons, traces=traces)
    if r.get("refuse"):
        return r
    skipped.update({n: "hard-locked copper" for n in want & set(r["kept"])})
    with open(txt) as f:
        rows = f.read().splitlines()
    return {"rows": rows, "free": want - set(skipped), "ripped": ripped, "signal": signal, "skipped": skipped, "word": r["word"]}

def solve(scene, work, cfg, area=None, layers=None, budget_s=None, log=None, tag="scope", leave=()):
    """One engine run on the prepared scene. -> the engine's numbers with "items" (the new copper), {"refuse": why}, or None without
    a compiler."""
    txt, sol = os.path.join(work, tag + ".txt"), os.path.join(work, tag + ".sol")
    signal = [n for n in scene["signal"] if layers is None or n in layers]
    names = {scene["word"][n]: n for n in scene["free"]}                # the export's own words: "A B" beside "A_B" are two nets
    rows, why = narrow(scene["rows"], set(names), signal, area, leave)
    if why:
        return {"refuse": why}
    with open(txt, "w") as f:
        f.write("\n".join(rows) + "\n")
    s = AR.solve(txt, sol, cfg, budget_s, log)
    return s and dict(s, items=items(sol, names))


def items(sol, names):
    """The engine's result as copper items: {"kind": "seg", net, layer, pts, w} and {"kind": "via", net, pts, d, drill}."""
    out = []
    with open(sol) as f:
        for w in (ln.split() for ln in f):
            if len(w) > 1 and w[1] not in names:                          # the way out of a pin is a question, no copper to write
                continue
            if w[:1] == ["SEG"]:
                x0, y0, x1, y1, wd = (float(v) for v in w[3:8])
                out.append({"kind": "seg", "net": names[w[1]], "layer": w[2], "pts": [(x0, y0), (x1, y1)], "w": wd})
            elif w[:1] == ["VIA"]:
                x, y, d, drill = (float(v) for v in w[2:6])
                out.append({"kind": "via", "net": names[w[1]], "pts": [(x, y)], "d": d, "drill": drill})
    return out


def lay(board, cons, nets=None, area=None, rip=False, layers=None, work=None, budget_s=None, log=None, keep=False, leave=(), traces=None):
    """The scope of `board` (read only) laid by the engine.
    traces: planned ways of free nets, [(net, width, [(layer, x, y), ...])]: a start, never a lock.
    -> {"status": "ran" (every connection of the scope made) | "partial" | "not clean" (the engine's own check found a rule error:
        no items; with `keep` they are given all the same, for a caller that uses a part of them and checks it itself) | "off" | "not applicable" | "no Rust compiler", the engine's numbers, items, ripped, free, skipped}."""
    import tempfile
    cfg = AR.config(cons)
    if not cfg.get("enable"):
        return {"status": "off"}
    if not AR.binary():
        return {"status": "no Rust compiler"}
    with tempfile.TemporaryDirectory(prefix="scoperoute-", dir=work) as wd:
        sc = prepare(board, cons, wd, nets, area, rip, log, traces)
        s = sc if sc.get("refuse") else solve(sc, wd, cfg, area, layers, budget_s, log, leave=leave)
    if s is None:
        return {"status": "no Rust compiler"}
    if s.get("refuse"):
        return {"status": "not applicable", "why": s["refuse"]}
    s.update(free=sorted(sc["free"]), skipped=sc["skipped"], ripped=sc["ripped"])
    if s["conflicts"] or s["rule_errors"]:
        return dict(s, items=s["items"] if keep else [], status="not clean")
    return dict(s, status="partial" if s["sealed"] or s["blind"] or s["open"] else "ran")


def _track(b, i):
    import pcbnew
    at = lambda p: pcbnew.VECTOR2I(pcbnew.FromMM(p[0]), pcbnew.FromMM(p[1]))                       # noqa: E731
    if i["kind"] == "via":
        t = pcbnew.PCB_VIA(b)
        t.SetPosition(at(i["pts"][0]))
        t.SetWidth(pcbnew.FromMM(i["d"]))
        t.SetDrill(pcbnew.FromMM(i["drill"]))
        t.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    else:
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(at(i["pts"][0]))
        t.SetEnd(at(i["pts"][1]))
        t.SetWidth(pcbnew.FromMM(i["w"]))
        t.SetLayer(b.GetLayerID(i["layer"]))
    t.SetNet(b.FindNet(i["net"]))
    return t


def write(board, out, new, ripped=(), lock=False):
    """`board` with the items of `new` added and the ripped copper gone -> `out`.  Nothing else changes; the copper areas are
    filled again around the new copper."""
    import pcbnew
    from . import gaps as GP
    b = pcbnew.LoadBoard(board)
    gone = set(ripped)
    for t in [t for t in b.GetTracks() if not t.IsLocked() and _key(t) in gone]:
        b.Delete(t)
    for i in new:
        t = _track(b, i)
        t.SetLocked(bool(lock))
        b.Add(t)
    if len(b.Zones()):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    GP._sidecars(board, out)
    b.Save(out)


def run(board, out, cons, lock=False, **scope):
    """lay() and, unless the engine's check found a rule error, write() to `out`. -> the record of lay()."""
    r = lay(board, cons, **scope)
    if r["status"] in ("ran", "partial"):
        write(board, out, r["items"], r["ripped"], lock)
    return r
