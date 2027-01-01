"""`cut-out` and `put-back`: work by hand on a small piece of a large board.

Every hand command (window, lay, unlay, suggest) asks KiCad for a whole check with the areas filled.  On a board with thousands of parts that takes
minutes per edit.  `cut-out` writes the parts, tracks, vias and areas that touch a rectangle, and the board outline, as a board of its own; the hand
commands work there in seconds.  `put-back` carries the difference - tracks and vias taken out, added, parts moved - onto the large board.

What was added must lie inside the rectangle.  Everything within `margin` round it came along, so the check on the piece saw every neighbour."""
import json
import math
import os
import re
import tempfile
import uuid
from . import boardtext as BT

MARGIN = 2.0                                               # mm round the rectangle that comes along
AREA = 1.0                                                 # mm more that the copper areas keep
_KIND = re.compile(r"\(([a-z_]+)")
_XY = re.compile(r"\((?:at|start|mid|end|center|xy) (-?[\d.]+) (-?[\d.]+)")
COPPER = ("segment", "arc", "via")


def forms(text):
    """[(start, end, kind)] of the forms directly inside (kicad_pcb ...); text[start:end] is the form."""
    out, i, n = [], text.index("(") + 1, len(text)
    lines = "\n\t(" in text                                # as KiCad writes it: a form starts at one tab and ends at one tab
    while True:
        i = text.find("(", i)
        if i < 0:
            return out
        j = None
        if lines and text[i - 2:i] == "\n\t":
            e = text.find("\n", i)
            one = text[i:e]
            if one.count("(") == one.count(")"):
                j = e
            else:
                j = text.find("\n\t)", i) + 3
                j = None if j < 3 else j
        if j is None:
            j = BT.block_end(text, i) + 1
        out.append((i, j, _KIND.match(text, i).group(1)))
        i = j
        if i >= n:
            return out


def _ref(blk):
    m = re.search(r'\(property "Reference" "([^"]*)"', blk)
    return m.group(1) if m else ""


def _box(kind, blk):
    """The rectangle a form takes, never too small."""
    if kind == "footprint":
        m = re.search(r"\(at (-?[\d.]+) (-?[\d.]+)(?: (-?[\d.]+))?\)", blk)
        x, y, a = float(m.group(1)), float(m.group(2)), math.radians(float(m.group(3) or 0))
        pts = [(0.0, 0.0)]
        body = blk[m.end():]
        for p in re.finditer(r"\((?:pad|fp_line|fp_rect|fp_poly|fp_arc|zone) ?", body):      # texts do not count: they carry no copper
            q = body[p.start():BT.block_end(body, p.start()) + 1]
            z = re.search(r"\(size (-?[\d.]+) (-?[\d.]+)\)", q) if p.group(0).startswith("(pad") else None
            r = math.hypot(float(z.group(1)), float(z.group(2))) / 2 if z else 0.0
            for u in _XY.finditer(q):
                px, py = float(u.group(1)), float(u.group(2))
                pts += [(px - r, py - r), (px + r, py + r), (px - r, py + r), (px + r, py - r)]
                if p.group(0).startswith("(pad"):
                    break
        c, s = math.cos(a), math.sin(a)
        pts = [(x + px * c + py * s, y - px * s + py * c) for px, py in pts]
        r = 0.0
    else:
        if kind == "zone":
            blk = re.split(r"\(filled_polygon", blk)[0]
        pts = [(float(u.group(1)), float(u.group(2))) for u in _XY.finditer(blk)]
        w = re.search(r"\((?:width|size) ([\d.]+)", blk) if kind in COPPER else None
        r = float(w.group(1)) / 2 if w else 0.0
    if not pts:
        return None
    return (min(p[0] for p in pts) - r, min(p[1] for p in pts) - r, max(p[0] for p in pts) + r, max(p[1] for p in pts) + r)


def _meets(a, b):
    return a is not None and a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _inside(a, b):
    return a[0] >= b[0] - 1e-6 and a[1] >= b[1] - 1e-6 and a[2] <= b[2] + 1e-6 and a[3] <= b[3] + 1e-6


def _unfilled(blk):
    """A zone without its fill: the piece is filled anew."""
    while True:
        i = blk.find("(filled_polygon")
        if i < 0:
            return blk
        blk = blk[:i].rstrip() + blk[BT.block_end(blk, i) + 1:]


def _trimmed(blk, box):
    """The zone without fill, its outline cut to `box`: one zone for each part that is left, none when nothing is.  Filling a small piece
    otherwise takes as long as the areas of the whole board.  Keep-outs, teardrops and outlines with arcs stay whole."""
    blk = _unfilled(blk)
    if _inside(_box("zone", blk), box) or re.search(r"\((?:keepout|teardrop|arc)\b", blk):
        return [blk]
    import pcbnew
    at, rings = [], []
    for m in re.finditer(r"\(polygon\b", blk):
        e = BT.block_end(blk, m.start()) + 1
        at.append((m.start(), e))
        rings.append([(float(u.group(1)), float(u.group(2))) for u in _XY.finditer(blk[m.start():e])])
    if not rings:
        return [blk]

    def chain(pts):
        c = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in pts:
            c.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        c.SetClosed(True)
        return c
    ps, lim = pcbnew.SHAPE_POLY_SET(), pcbnew.SHAPE_POLY_SET()
    ps.AddOutline(chain(rings[0]))
    for r in rings[1:]:                                    # KiCad reads every further polygon of a zone as a hole
        ps.AddHole(chain(r))
    lim.AddOutline(chain([(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]))
    ps.BooleanIntersection(lim)

    def ring(c):
        pts = (c.CPoint(i) for i in range(c.PointCount()))
        return "(polygon (pts " + " ".join(f"(xy {pcbnew.ToMM(p.x):.6f} {pcbnew.ToMM(p.y):.6f})" for p in pts) + "))"
    out = []
    for k in range(ps.OutlineCount()):
        new = [ring(ps.Outline(k))] + [ring(ps.Hole(k, h)) for h in range(ps.HoleCount(k))]
        z = blk[:at[0][0]] + "\n\t\t".join(new) + blk[at[-1][1]:]
        if k:                                              # the parts need ids of their own
            z = re.sub(r'\(uuid "([^"]*)"\)', lambda m: f'(uuid "{uuid.uuid5(uuid.NAMESPACE_OID, m.group(1) + str(k))}")', z, count=1)
        out.append(z)
    return out


def _place(blk):
    """Where a part is: position, angle, side."""
    m = re.search(r"\(at (-?[\d.]+) (-?[\d.]+)(?: (-?[\d.]+))?\)", blk)
    return (round(float(m.group(1)), 4), round(float(m.group(2)), 4), round(float(m.group(3) or 0) % 360, 3), re.search(r'\(layer "([^"]*)"\)', blk).group(1))


def _read(path):
    with open(path, errors="surrogateescape") as fh:
        return fh.read()


def _write(path, text):
    with open(path + ".tmp", "w", errors="surrogateescape") as fh:
        fh.write(text)
    os.replace(path + ".tmp", path)


def cut(board, out, box, margin=MARGIN):
    """Writes the piece `out`, its project files and `out`.cutout.json."""
    if os.path.abspath(board) == os.path.abspath(out):
        raise SystemExit("cut-out never overwrites its input: give another --out")
    text = _read(board)
    if re.search(r"^\s*\(net \d+ ", text, re.M):
        raise SystemExit("cut-out: this board numbers its nets (KiCad 9 or older); save it with KiCad 10 first")
    wide = (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)
    keep, copper, parts, n, last = [], [], {}, {}, 0
    for i, j, kind in forms(text):
        blk, lead = text[i:j], text[last:i]
        last = j
        if kind == "group":                                # its members are not all here
            continue
        if kind in COPPER + ("footprint", "zone"):
            if not _meets(_box(kind, blk), wide):
                continue
            n[kind] = n.get(kind, 0) + 1
            if kind == "footprint":
                if _ref(blk) in parts:
                    raise SystemExit(f"cut-out: two parts are called {_ref(blk)!r}")
                parts[_ref(blk)] = _place(blk)
            elif kind == "zone":
                new = _trimmed(blk, tuple(v + d * AREA for v, d in zip(wide, (-1, -1, 1, 1))))
                if not new:
                    n[kind] -= 1
                    continue
                blk = lead.join(new)
            else:
                copper.append(BT.key_of(kind, blk))
        keep.append(lead + blk)
    _write(out, "".join(keep) + text[last:])
    s, d = os.path.splitext(board)[0], os.path.splitext(out)[0]
    for ext in (".kicad_pro", ".kicad_dru"):
        if os.path.exists(s + ext):
            _write(d + ext, _read(s + ext))
    _write(out + ".cutout.json", json.dumps({"box": list(box), "margin": margin, "copper": copper, "parts": parts}))
    return n


def piece_box(board):
    """The rectangle new copper must stay in, when `board` is a cut-out piece or an edit of one; None for any other board."""
    try:
        with open(board + ".cutout.json") as fh:
            return tuple(json.load(fh)["box"])
    except FileNotFoundError:
        return None


def carry(src, dst):
    """`dst` was written from `src`: it is the same piece, or none."""
    a, b = (os.path.abspath(p) + ".cutout.json" for p in (src, dst))
    if a == b:
        return
    if os.path.exists(a):
        _write(b, _read(a))
    elif os.path.exists(b):                                # left by an older board of that name
        os.unlink(b)


def _tup(k):
    return tuple(_tup(v) if isinstance(v, (list, tuple)) else v for v in k)


def back(board, piece, out):
    """The changes of `piece` on `board`, written to `out`.  Refuses (ValueError) what the check on the piece could not have seen."""
    if os.path.abspath(board) == os.path.abspath(out):
        raise SystemExit("put-back never overwrites its input: give another --out")
    with open(piece + ".cutout.json") as fh:
        was = json.load(fh)
    box, had = was["box"], {_tup(k) for k in was["copper"]}
    small, big = _read(piece), _read(board)
    now, seat = {}, {}
    for i, j, kind in forms(small):
        blk = small[i:j]
        if kind in COPPER:
            now[BT.key_of(kind, blk)] = (kind, blk)
        elif kind == "footprint":
            seat[_ref(blk)] = blk
    gone, new = had - set(now), [now[k] for k in now if k not in had]
    moved = {r: seat[r] for r, p in was["parts"].items() if r in seat and list(_place(seat[r])) != list(p)}
    if set(seat) != set(was["parts"]):
        raise ValueError("the piece has other parts than were cut out: " + ", ".join(sorted(set(seat) ^ set(was["parts"]))[:8]))
    for kind, blk in new:
        b = _box(kind, blk)
        if not _inside(b, box):
            raise ValueError(f"new {kind} at {b[0]:.2f}, {b[1]:.2f} to {b[2]:.2f}, {b[3]:.2f} leaves the rectangle: cut out a larger one")
    for r, blk in moved.items():
        if not _inside(_box("footprint", blk), box):
            raise ValueError(f"{r} moved out of the rectangle: cut out a larger one")
    keep, last, seen, placed = [], 0, set(), set()
    for i, j, kind in forms(big):
        blk, lead = big[i:j], big[last:i]
        last = j
        if kind in COPPER:
            k = BT.key_of(kind, blk)
            seen.add(k)
            if k in gone:
                continue
        elif kind == "footprint" and _ref(blk) in was["parts"]:
            r = _ref(blk)
            if list(_place(blk)) != list(was["parts"][r]):
                raise ValueError(f"{r} has moved on the large board since the piece was cut out")
            placed.add(r)
            blk = moved.get(r, blk)
        keep.append(lead + blk)
    if had - seen or set(was["parts"]) - placed:
        raise ValueError(f"the large board has changed since the piece was cut out: {len(had - seen)} tracks or vias and {len(set(was['parts']) - placed)} parts are missing")
    text = "".join(keep) + big[last:]
    _write(out, BT.append_blocks(text, ["\t" + blk for _k, blk in new]))
    s, d = os.path.splitext(board)[0], os.path.splitext(out)[0]
    for ext in (".kicad_pro", ".kicad_dru"):
        if os.path.exists(s + ext) and s != d:
            _write(d + ext, _read(s + ext))
    carry(board, out)
    return {"removed": len(gone), "added": len(new), "moved": sorted(moved)}


def opens(board):
    """Open connections by KiCad's own count, with the areas filled anew (the file keeps its fill)."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    if len(b.Zones()):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.BuildConnectivity()
    return b.GetConnectivity().GetUnconnectedCount(False)


def _joined(board):
    """{pad, track or via: the number of its joined group}, with the areas filled anew.  A pad is named by part and number, a track by its
    ends: a loaded board can give new ids."""
    import pcbnew
    b = pcbnew.LoadBoard(board)
    if len(b.Zones()):
        pcbnew.ZONE_FILLER(b).Fill(b.Zones())
    b.BuildConnectivity()
    c, name, nth = b.GetConnectivity(), {}, {}
    at = lambda p: (p.x, p.y)                              # noqa: E731
    for f in b.GetFootprints():
        for p in f.Pads():
            k = (f.GetReference(), p.GetNumber())
            nth[k] = nth.get(k, 0) + 1
            name[p.m_Uuid.AsString()] = (p, (*k, nth[k]))
    for t in b.GetTracks():
        name[t.m_Uuid.AsString()] = (t, (t.GetNetname(), t.GetClass(), t.GetLayer(), *sorted((at(t.GetStart()), at(t.GetEnd())))))
    out, n = {}, 0
    for u, (item, key) in name.items():
        if key in out or not item.GetNetCode():
            continue
        n += 1
        out[key] = n
        for q in c.GetConnectedItems(item):
            k = name.get(q.m_Uuid.AsString())
            if k:
                out[k[1]] = n
    return out


def parted(before, after):
    """How many groups of `before` are in more than one piece in `after`; what was taken out does not count."""
    at = {}
    for k, g in before.items():
        if k in after:
            at.setdefault(g, set()).add(after[k])
    return sum(len(v) > 1 for v in at.values())


def apart(board, out, piece):
    """`parted` of the two large boards, looked at in the rectangle of `piece` only: seconds, where filling the whole board takes minutes."""
    with open(piece + ".cutout.json") as fh:
        was = json.load(fh)
    with tempfile.TemporaryDirectory() as d:
        two = [os.path.join(d, n + ".kicad_pcb") for n in ("before", "after")]
        for b, t in zip((board, out), two):
            cut(b, t, was["box"], was["margin"])
        return parted(*map(_joined, two))


def _rect(at, size):
    try:
        (x, y), (w, h) = ([float(v) for v in s.replace("x", ",").split(",")] for s in (at, size))
    except ValueError:
        raise SystemExit("--at X,Y (the middle) and --size W,H in mm")
    if w <= 0 or h <= 0:
        raise SystemExit("--size needs two lengths above 0")
    return (x - w / 2, y - h / 2, x + w / 2, y + h / 2)


def cmd_cut_out(a):
    box = _rect(a.at, a.size)
    n = cut(a.board, a.out, box, a.margin)
    print(f"cut-out: OK (exit 0) - {box[0]:.2f}, {box[1]:.2f} to {box[2]:.2f}, {box[3]:.2f} and {a.margin:g} mm round it: "
          + ", ".join(f"{n.get(k, 0)} {w}" for k, w in (("footprint", "parts"), ("segment", "tracks"), ("via", "vias"), ("zone", "areas"))) + f"; {a.out}")


def cmd_put_back(a):
    try:
        r = back(a.board, a.piece, a.out)
    except ValueError as e:
        print(f"put-back: REFUSED (exit 1) - {e}")
        raise SystemExit(1)
    n = apart(a.board, a.out, a.piece)
    if n and a.partial:
        said = f"groups joined in the piece before and apart now: {n}"
    elif n:                                                # they may still be joined round the outside: the whole board tells
        was, now = opens(a.board), opens(a.out)
        said = f"open connections {was} -> {now}"
    else:
        was = now = 0
        said = "all that was joined in the piece still is"
    if n and not a.partial and now > was:
        os.remove(a.out)
        print(f"put-back: REFUSED (exit 1) - {now - was} more open connections ({was} -> {now}); --partial writes it all the same")
        raise SystemExit(1)
    print(f"put-back: OK (exit 0) - {r['added']} tracks and vias added, {r['removed']} removed, {len(r['moved'])} parts moved, {said} "
          f"(looked at with the areas filled anew; the file keeps the old fill); {a.out}")


def add_parser(sub):
    p = sub.add_parser("cut-out", help="a piece of a board")
    p.add_argument("board")
    p.add_argument("--at", required=True, help="X,Y of the middle, mm")
    p.add_argument("--size", required=True, help="W,H in mm; later changes must stay inside")
    p.add_argument("--margin", type=float, default=MARGIN, help="mm round it that comes along (2)")
    p.add_argument("--constraints", default=None, help="accepted as by every board command; not read")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_cut_out)
    p = sub.add_parser("put-back", help="the piece back")
    p.add_argument("board", help="the large board the piece was cut from")
    p.add_argument("piece")
    p.add_argument("--partial", action="store_true", help="write even when more connections are open than before")
    p.add_argument("--constraints", default=None, help="accepted as by every board command; not read")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_put_back)
