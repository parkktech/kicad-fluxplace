"""Connector knowledge: entry direction and mating axis of every connector, read from the footprint.

  entry    "card"  a socket for a card that lies ON the board (M.2, SIM): no edge rule; the card area is a rigid group's
                   swept area (`[[intent.group]] swept`), proposed by `intent-draft`;
           "side"  the plug enters in the board plane (horizontal / right-angle / edge-mount): the part belongs on an
                   outline edge with its opening pointing out (intent.py turns this into an implicit `edge` item);
           "top"   the plug enters along z (vertical / straight / board-to-board): it needs open space above, so it may
                   not sit under a height-limited region or the swept area of a rigid group;
           "unknown"  neither the name nor the geometry decides: ASKED (`connector-entry:<footprint>`), never assumed.
  opening  world unit vector of the mating side for a side-entry part (None when the geometry does not show it).
  how      declared (`[intent.connectors] REF = {entry = "side", opening = "+y", edge = false}`, or the older
           `[placement.connectors] REF = {opening = ...}`), name (footprint name pattern), geometry (courtyard reaches
           well beyond the pads on exactly one side), answer (a recorded answer), none.

Table: `fluxplace intent BOARD` prints it (section `connectors`) and writes it to the JSON report.
"""
import fnmatch
import re

from . import geom as GM

CONN_REF = re.compile(r"^(J|P|CN|CON|X|USB)\d")
CONN_LIB = re.compile(r"^(Connector|Conn)[_:]", re.I)
SIDE = re.compile(r"horizontal|right[-_ .]?angle|angled|edge[-_ ]?(mount|launch)|(^|_)RA(_|$)|side[-_ ]?entry|90deg", re.I)
TOP = re.compile(r"vertical|straight|top[-_ ]?entry|(^|_)ST(_|$)|upright|mezzanine|board[-_ ]?to[-_ ]?board|b2b"
                 r"|U\.?FL|MHF\d|IPEX|W\.FL|MMCX", re.I)
CARD = re.compile(r"M\.?2(_|$)|NGFF|mPCIe|mini[-_ ]?PCI|card[-_ ]?edge|SIM|SD[-_ ]?card|microSD", re.I)
EDGE_LAUNCH = re.compile(r"edge[-_ ]?(mount|launch)", re.I)
NOT_CONN = re.compile(r"crystal|oscillator|resonator|xtal|testpoint|test[-_ ]?point|mounting|fiducial", re.I)
DIRS = {"+x": (1.0, 0.0), "-x": (-1.0, 0.0), "+y": (0.0, 1.0), "-y": (0.0, -1.0)}
ASYM_MM, ASYM_RATIO = 2.0, 0.5
TRAVEL_MM = 15.0         # how far a side-entry plug is drawn back to come out


def is_connector(ref, part):
    """a part people plug something into: connector reference or a connector footprint library, two pads or more."""
    if part["n_pads"] < 2 or not any(not q.get("np") for q in part["pads"]) or NOT_CONN.search(str(part.get("fp", ""))):
        return False
    return bool(CONN_REF.match(ref) or CONN_LIB.search(str(part.get("fp", ""))))


def declared(cons, ref):
    c = dict((((cons or {}).get("placement") or {}).get("connectors") or {}).get(ref) or {})
    c.update((((cons or {}).get("intent") or {}).get("connectors") or {}).get(ref) or {}
             if isinstance((((cons or {}).get("intent") or {}).get("connectors") or {}).get(ref), dict) else {})
    return c


def local_slack(part):
    """{dir: mm the courtyard reaches beyond the pad box}, footprint frame."""
    px, py = part["pos"]
    loc = [GM.rot(p["x"] - px, p["y"] - py, -part["angle"]) for p in part["pads"]]
    c = part["court"]
    cs = [GM.rot(x - px, y - py, -part["angle"]) for x, y in ((c[0], c[1]), (c[2], c[1]), (c[2], c[3]), (c[0], c[3]))]
    cb = (min(a for a, _ in cs), min(b for _, b in cs), max(a for a, _ in cs), max(b for _, b in cs))
    pb = (min(a for a, _ in loc), min(b for _, b in loc), max(a for a, _ in loc), max(b for _, b in loc))
    return {"-x": pb[0] - cb[0], "+x": cb[2] - pb[2], "-y": pb[1] - cb[1], "+y": cb[3] - pb[3]}


def world(part, key):
    dx, dy = GM.rot(*DIRS[key], part["angle"])
    return (round(dx, 6), round(dy, 6))


def local_key(part, vec):
    """footprint-frame direction name of a world vector."""
    lx, ly = GM.rot(vec[0], vec[1], -part["angle"])
    return max(DIRS, key=lambda k: DIRS[k][0] * lx + DIRS[k][1] * ly)


def classify(B, ref, cons=None, answers=None):
    """-> {ref, fp, entry, opening, key, how}; `key` is the opening in the footprint frame (+x, -x, +y, -y) or None."""
    part = B["parts"][ref]
    name = str(part.get("fp", ""))
    short = name.split(":")[-1]
    d = declared(cons, ref)
    out = {"ref": ref, "fp": short, "entry": "unknown", "opening": None, "key": None, "how": "none"}
    sl = local_slack(part)
    k, v = max(sorted(sl.items()), key=lambda kv: kv[1])
    second = sorted(sl.values())[-2]
    geo = k if v >= 1.0 and second <= 0.6 * v else None
    strong = k if v >= ASYM_MM and second <= ASYM_RATIO * v else None
    op = d.get("opening")
    ent = str(d.get("entry", "")).lower()
    if op == "z" or ent == "top":
        out.update(entry="top", how="declared")
    elif op in DIRS or ent == "side":
        key = _library_to_file(part, None, op)[1] if op in DIRS else geo      # written as drawn in the library, like [intent.mate]
        out.update(entry="side", key=key, how="declared")
    elif (answers or {}).get(short) in ("side", "top"):
        out.update(entry=answers[short], key=geo if answers[short] == "side" else None, how="answer")
    else:
        side, top = bool(SIDE.search(short)), bool(TOP.search(short))
        rows = _rows(part)
        if side and not top:
            out.update(entry="side", key=geo, how="name")
        elif top and not side:
            out.update(entry="top", how="name")
        elif CARD.search(short):
            out.update(entry="card", how="name")
        elif strong:
            out.update(entry="side", key=strong, how="geometry")
        elif rows >= 2 and not part["tht"] and v - second < 0.3:
            out.update(entry="top", how="geometry")         # an SMD pad grid in a symmetric courtyard: mates along z
    if out["key"]:
        out["opening"] = world(part, out["key"])
    return out


def _rows(part):
    """number of distinct pad rows along the shorter pad-box axis (a grid of pins is a vertical header or a socket)."""
    px, py = part["pos"]
    loc = [GM.rot(p["x"] - px, p["y"] - py, -part["angle"]) for p in part["pads"] if not p.get("np")]
    xs, ys = sorted({round(a, 1) for a, _ in loc}), sorted({round(b, 1) for _, b in loc})
    return min(len(xs), len(ys))


def table(B, cons=None, answers=None):
    """[classify(...)] for every connector on the board, by reference."""
    return [classify(B, r, cons, answers) for r in sorted(B["parts"]) if is_connector(r, B["parts"][r])]


def answers_of(cons):
    """{footprint: side|top} from recorded answers (`[answers] "connector-entry:<footprint>" = "side"`)."""
    out = {}
    for k, v in ((cons or {}).get("answers") or {}).items():
        if str(k).startswith("connector-entry:"):
            out[str(k).split(":", 1)[1]] = str(v)
    return out


def ask(S, B, cons, **_):
    """question topic `connector-entry`: one question per footprint whose direction cannot be derived."""
    ans = dict(answers_of(cons))
    groups = {}
    for row in table(B, cons, ans):
        if row["entry"] == "unknown":
            groups.setdefault(row["fp"], []).append(row["ref"])
    for fp in sorted(groups):
        refs = groups[fp]

        def apply(box, ch, refs=tuple(refs)):
            con = box["cons"].setdefault("intent", {}).setdefault("connectors", {})
            for r in refs:
                con.setdefault(r, {})["entry"] = ch
        S.ask(f"connector-entry:{fp}", "connector-entry",
              f"{', '.join(refs[:6])}{'...' if len(refs) > 6 else ''} (footprint {fp}): the name and the courtyard do not "
              f"say whether the plug enters from the side or from above",
              {"side": "plug enters in the board plane: the part must sit on an outline edge, opening outward",
               "top": "plug enters from above: it may sit anywhere with open space above it"},
              "top", "[intent.connectors] REF = {entry = \"side\"|\"top\", opening = \"+x\"|\"-x\"|\"+y\"|\"-y\"}", apply=apply)


def overhang(part, key, edge_clearance=0.3):
    """mm an edge-launch footprint is drawn to pass the outline: the courtyard beyond the pads on the opening side, less the
    edge clearance the pads keep. 0 for anything whose name does not say edge mount / edge launch."""
    if not key or not EDGE_LAUNCH.search(str(part.get("fp", ""))):
        return 0.0
    return max(0.0, local_slack(part)[key] - edge_clearance)


def overhang_max(part, key, edge_clearance=0.3):
    """the most a side-entry footprint can pass the outline with its pads still on the board: the courtyard beyond the
    pads on the opening side, less the edge clearance."""
    return max(0.0, local_slack(part)[key] - edge_clearance) if key else 0.0


# ---------------------------------------------------------------- room to plug and unplug
def mate_spec(cons, ref, part):
    """the `[intent.mate]` entry of a connector (key = ref glob or footprint-name glob, first match wins), or None."""
    fp = str(part.get("fp", "")).split(":")[-1]
    for g, v in (((cons or {}).get("intent") or {}).get("mate") or {}).items():
        if isinstance(v, dict) and (fnmatch.fnmatch(ref, g) or fnmatch.fnmatch(fp, g)):
            return v
    return None


MATE_KEYS = {"housing", "above_mm", "grip_mm", "grip_above_mm", "travel_mm", "allow", "none"}


def _mate_check(name, m):
    """an entry that cannot be read as written stops the run: a misspelt key would otherwise reserve nothing."""
    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    bad = sorted(set(m) - MATE_KEYS)
    if bad:
        raise SystemExit(f"[intent.mate] {name}: unknown key {', '.join(bad)} (known: {', '.join(sorted(MATE_KEYS))})")
    h = m.get("housing")
    if h is not None and not (isinstance(h, (list, tuple)) and len(h) == 4 and all(num(v) for v in h) and h[0] < h[2] and h[1] < h[3]):
        raise SystemExit(f"[intent.mate] {name}: housing = [x0, y0, x1, y1] in the footprint frame, x0 < x1 and y0 < y1")
    g = m.get("grip_mm")
    if g is not None and not (isinstance(g, dict) and not set(g) - set(DIRS) and all(num(v) and v >= 0 for v in g.values())):
        raise SystemExit(f"[intent.mate] {name}: grip_mm = {{\"+x\" = mm, ...}} takes the sides +x, -x, +y, -y of the footprint, mm >= 0")
    for k in ("above_mm", "grip_above_mm", "travel_mm"):
        if k in m and not (num(m[k]) and m[k] >= 0):
            raise SystemExit(f"[intent.mate] {name}: {k} is a number of mm, 0 or more")


def mate_unused(B, cons):
    """entries of `[intent.mate]` that fit no connector of the board: a wrong ref would otherwise pass in silence."""
    tab = ((cons or {}).get("intent") or {}).get("mate") or {}
    con = [(r, str(p.get("fp", "")).split(":")[-1]) for r, p in B["parts"].items() if is_connector(r, p)]
    return [g for g in tab if not any(fnmatch.fnmatch(r, g) or fnmatch.fnmatch(fp, g) for r, fp in con)]


TURNED = {"+y": "-y", "-y": "+y"}


def _library_to_file(part, box, side=None):
    """an entry is written as the footprint is drawn in the library; KiCad mirrors y when the part is turned over, before it rotates."""
    if part["side"][0] != "B":
        return box, side
    return (box and (box[0], -box[3], box[2], -box[1])), TURNED.get(side, side)


def local_court(part):
    px, py = part["pos"]
    c = part["court"]
    cs = [GM.rot(x - px, y - py, -part["angle"]) for x, y in ((c[0], c[1]), (c[2], c[1]), (c[2], c[3]), (c[0], c[3]))]
    return (min(a for a, _ in cs), min(b for _, b in cs), max(a for a, _ in cs), max(b for _, b in cs))


def world_box(part, box):
    """board-frame bounding rectangle of a footprint-frame box."""
    px, py = part["pos"]
    cs = [GM.rot(x, y, part["angle"]) for x, y in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    return (px + min(a for a, _ in cs), py + min(b for _, b in cs), px + max(a for a, _ in cs), py + max(b for _, b in cs))


def _grow(box, key, mm):
    x0, y0, x1, y1 = box
    return {"-x": (x0 - mm, y0, x0, y1), "+x": (x1, y0, x1 + mm, y1), "-y": (x0, y0 - mm, x1, y0), "+y": (x0, y1, x1, y1 + mm)}[key]


def mate_rooms(B, cons, rows=None):
    """Room every plug needs, from `[intent.mate]` (see intent.py) -> ([region], [ref without an entry]). A region is an
    `[[intent.region]]` keep-out tied to its connector (`under` + a footprint-frame `box`), so it moves and turns with it."""
    if not ((cons or {}).get("intent") or {}).get("mate"):
        return [], []
    out, missing = [], []
    for row in table(B, cons, answers_of(cons)) if rows is None else rows:
        ref = row["ref"]
        part, m = B["parts"][ref], None
        m = mate_spec(cons, ref, part)
        if m is None:
            if row["entry"] != "card":
                missing.append(ref)
            continue
        _mate_check(ref, m)
        if m.get("none"):
            continue
        box = tuple(float(v) for v in m["housing"]) if m.get("housing") else None
        box = _library_to_file(part, box)[0] or local_court(part)
        grip = {k: float(v) for k, v in (m.get("grip_mm") or {}).items()}
        above = m.get("above_mm")
        base = {"under": ref, "rect": None, "margin": 0.0, "sides": {part["side"][0]}, "keep": "out", "refs": None,
                "allow": {r for r in B["parts"] if any(fnmatch.fnmatch(r, g) for g in m.get("allow") or [])}, "hard": True}
        way = float(m.get("travel_mm", TRAVEL_MM))
        if row["entry"] == "side" and row["key"] and way > 0:
            out.append(dict(base, name=f"way out of {ref}", box=_grow(box, row["key"], way), max_h=above, mate="housing"))
        elif row["entry"] == "unknown" or (row["entry"] == "side" and not row["key"]):
            missing.append(ref)                          # the housing is reserved below, the way out cannot be
        out.append(dict(base, name=f"plug room of {ref}", box=box, max_h=above, mate="housing"))
        for k, mm in sorted(grip.items()):
            if mm > 0:
                out.append(dict(base, name=f"hand room of {ref} {k}", box=_grow(box, _library_to_file(part, None, k)[1], mm), max_h=m.get("grip_above_mm", above),
                                mate="grip"))
    return out, missing


def mate_clashes(B, regions):
    """[(region name, region name, refs)] of plugs that cannot be in (or be gripped) at the same time as another plug."""
    out = []
    for i, a in enumerate(regions):
        for b in regions[i + 1:]:
            if a["under"] == b["under"] or not (a["sides"] & b["sides"]) or "housing" not in (a["mate"], b["mate"]) \
                    or b["under"] in a["allow"] or a["under"] in b["allow"]:
                continue
            if GM.overlap(world_box(B["parts"][a["under"]], a["box"]), world_box(B["parts"][b["under"]], b["box"]), -0.02):
                out.append((a["name"], b["name"], [a["under"], b["under"]]))
    return out


def format_table(rows):
    out = [f"{'ref':8s}{'entry':9s}{'opening':10s}{'how':10s}footprint"]
    for r in rows:
        op = "-" if not r["opening"] else f"({r['opening'][0]:+.0f},{r['opening'][1]:+.0f})"
        out.append(f"{r['ref']:8s}{r['entry']:9s}{op:10s}{r['how']:10s}{r['fp'][:60]}")
    return "\n".join(out)
