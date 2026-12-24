"""Work orders: several agents or people place different areas of ONE board at the same time, and no two ever write the same file.

`fluxplace work plan` cuts the board into areas and writes one folder per area: a copy of the base board, constraints that hold every
other part, and order.json (parts, ports, rules, commands, finish test).  One worker claims an order, works in its folder and submits a
board.  Only the POSES of the parts the order owns are taken from it.  `work merge` puts the poses of all orders on a copy of the base,
checks the whole board and writes the output only when that check passes.  The base board is never written.

Files (W = the workdir): W/work.json (written last by `plan`), W/.lock, W/orders/NAME/{order.json, board.kicad_pcb, constraints.toml,
claim.json, submission.json, refused.json, merged.json, result.kicad_pcb}.  State changes happen under a lock on W/.lock; every JSON file
is written to a temporary name and renamed.  Open questions of the orders are collected by `work status`, never answered here."""
import contextlib
import copy
import datetime
import fcntl
import fnmatch
import glob
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import tomllib
from collections import Counter

EPS = 1e-3
BALANCE = 0.15                      # an automatic cut may miss the even split by this share of the courtyard area
TOP = 10                            # rows printed without --full
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$")
_BARE = re.compile(r"^[A-Za-z0-9_-]+$")
ROLE = ("arrangement: a strong model or an experienced person; part data, heights and 3D models: a fast model. "
        "Choose among the options the commands compute; move parts only with the commands listed here")


class WorkError(RuntimeError):
    """an explicit failure: the message, extra lines and the exit code."""

    def __init__(self, msg, lines=(), code=1):
        super().__init__(msg)
        self.lines, self.code = list(lines), code


# ---------------------------------------------------------------- files
def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _dumps(o):
    """JSON with one line per key and per row of a list of tables: short to read, short to load."""
    if not isinstance(o, dict):
        return json.dumps(o)
    rows = []
    for k, v in o.items():
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            t = "[\n  " + ",\n  ".join(json.dumps(x) for x in v) + "\n ]"
        elif isinstance(v, dict) and v and all(isinstance(x, dict) for x in v.values()):
            t = "{\n  " + ",\n  ".join(f"{json.dumps(a)}: {json.dumps(x)}" for a, x in v.items()) + "\n }"
        else:
            t = json.dumps(v)
        rows.append(f" {json.dumps(k)}: {t}")
    return "{\n" + ",\n".join(rows) + "\n}\n"


def write_json(path, o):
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        fh.write(_dumps(o))
    os.replace(tmp, path)


def read_json(path):
    """the document, or None when the file is not there. A file that cannot be read is an error, not an absence."""
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise WorkError(f"{path} cannot be read ({type(e).__name__}); nothing was changed") from None


@contextlib.contextmanager
def locked(W):
    if not os.path.isdir(W):
        raise WorkError(f"{W} is not a workdir (`work plan BOARD --workdir W` makes one)")
    with open(os.path.join(W, ".lock"), "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        yield


def order_dir(W, name):
    return os.path.join(W, "orders", name)


def _f(W, name, what):
    return os.path.join(order_dir(W, name), what)


def load_work(W):
    w = read_json(os.path.join(W, "work.json"))
    if w is None:
        raise WorkError(f"no work.json in {W} (`work plan BOARD --workdir W` makes it)")
    return w


def _project(board):
    p = os.path.splitext(board)[0] + ".kicad_pro"
    return p if os.path.isfile(p) else None


def _same(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def _unlink(p):
    with contextlib.suppress(FileNotFoundError):
        os.remove(p)


# ---------------------------------------------------------------- TOML writer
def _tstr(s):
    return json.dumps(s, ensure_ascii=False).replace("\x7f", "\\u007f")


def _tkey(k):
    return k if _BARE.match(k) else _tstr(k)


def _tval(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return _tstr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return "nan" if math.isnan(v) else ("inf" if v > 0 else "-inf") if math.isinf(v) else repr(v)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        if v and all(isinstance(x, dict) for x in v):
            return "[\n  " + ",\n  ".join(_tval(x) for x in v) + "\n]"
        return "[" + ", ".join(_tval(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_tkey(k)} = {_tval(x)}" for k, x in v.items()) + "}"
    raise WorkError(f"constraints: a value of type {type(v).__name__} cannot be written as TOML")


def toml_text(d):
    """TOML of a dict as tomllib reads it: tables as [a.b], lists of tables as inline tables. Comments of the original are not kept."""
    out = []

    def table(t, path):
        plain = [(k, v) for k, v in t.items() if not isinstance(v, dict)]
        if path and (plain or not t):
            out.append(("\n" if out else "") + "[" + ".".join(_tkey(k) for k in path) + "]")
        out.extend(f"{_tkey(k)} = {_tval(v)}" for k, v in plain)
        for k, v in t.items():
            if isinstance(v, dict):
                table(v, path + (k,))
    table(d, ())
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- inputs
def _load_cons(path):
    from . import constraints as C
    return C.load(path) if path else {}


def _load_spec(path):
    from . import blockdef as BD
    return BD.load_spec(path) if path else None


def _raw_cons(path, loaded):
    """the constraints as written, its relative paths made absolute: the copy lies in another folder."""
    if not path:
        return {}
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    for a, b in (("docs", "datasheets"), ("ai", "knowledge"), ("parts", "prior"), ("happy", "schematic")):
        if isinstance(raw.get(a), dict) and raw[a].get(b):
            raw[a][b] = loaded[a][b]
    base = os.path.dirname(os.path.abspath(path))

    def files(o):
        for k, v in (o.items() if isinstance(o, dict) else ()):
            if k == "file" and isinstance(v, str) and not os.path.isabs(v):
                o[k] = os.path.normpath(os.path.join(base, v))
            else:
                files(v)
        for v in (o if isinstance(o, list) else ()):
            files(v)
    files(raw.get("enclosure"))
    return raw


def areas_of(cons):
    """{name: {"rect", "side", "refs"}} of `[work.area.NAME]`, checked."""
    out = {}
    for name, a in (((cons or {}).get("work") or {}).get("area") or {}).items():
        where = f"[work.area.{name}]"
        if not _NAME.match(name):
            raise WorkError(f"{where}: the name becomes a folder; use letters, digits, _ and - (60 at most)")
        if not isinstance(a, dict) or set(a) - {"rect", "side", "refs"}:
            raise WorkError(f"{where}: the keys are rect, side and refs" + (f", not {', '.join(sorted(set(a) - {'rect', 'side', 'refs'}))}" if isinstance(a, dict) else ""))
        r = a.get("rect")
        if not (isinstance(r, list) and len(r) == 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in r) and r[0] < r[2] and r[1] < r[3]):
            raise WorkError(f"{where}: rect = [x0, y0, x1, y1] in mm with x0 < x1 and y0 < y1")
        if a.get("side", "both") not in ("F", "B", "both"):
            raise WorkError(f"{where}: side = {a['side']!r}: use \"F\", \"B\" or \"both\"")
        refs = a.get("refs")
        if refs is not None and not (isinstance(refs, list) and refs and all(isinstance(g, str) for g in refs)):
            raise WorkError(f"{where}: refs is a list of reference globs")
        out[name] = {"rect": [float(v) for v in r], "side": a.get("side", "both"), "refs": refs}
    names = sorted(out)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            p, q = out[a]["rect"], out[b]["rect"]
            if sides(out[a]) & sides(out[b]) and min(p[2], q[2]) - max(p[0], q[0]) > EPS and min(p[3], q[3]) - max(p[1], q[1]) > EPS:
                raise WorkError(f"areas {a} and {b} overlap on side {'/'.join(sorted(sides(out[a]) & sides(out[b])))}")
    return out


def sides(area):
    return {"F", "B"} if area["side"] == "both" else {area["side"]}


def _inside(c, r):
    return c[0] >= r[0] - EPS and c[1] >= r[1] - EPS and c[2] <= r[2] + EPS and c[3] <= r[3] + EPS


def _hits(c, r):
    return c[0] < r[2] - EPS and c[2] > r[0] + EPS and c[1] < r[3] - EPS and c[3] > r[1] + EPS


def feet(text):
    """[(reference, footprint name, x, y, angle)] of every footprint node, those that share a reference included."""
    from . import boardwrite as BW
    out = []
    for fs, fe in BW._children(text, 0, BW._end(text, text.index("(")), "footprint"):
        m, nm = BW._REF.search(text, fs, fe), re.compile(r'\(footprint\s+"((?:[^"\\]|\\.)*)"').match(text, fs)
        at = next((BW._AT.match(text, cs) for cs, _ce in BW._children(text, fs, fe, "at")), None)
        out.append((m.group(1) if m else "", nm.group(1) if nm else "", *([round(float(v or 0), 3) for v in at.groups()] if at else (0.0, 0.0, 0.0))))
    return out


def _read(path):
    with open(path, errors="surrogateescape") as fh:
        return fh.read()


def lock_parts(text, own):
    """the board text with every footprint outside `own` locked: some commands hold a locked part but not one that is only named in
    `[placement] fixed`. The lock is never taken back: merge reads poses only."""
    from . import boardwrite as BW
    for fs, fe in reversed(list(BW._children(text, 0, BW._end(text, text.index("(")), "footprint"))):
        m = BW._REF.search(text, fs, fe)
        if m and m.group(1) in own:
            continue
        body = text[fs:fe]
        for a, b in reversed(list(BW._children(text, fs, fe, "locked"))):
            body = body[:a - fs] + body[b - fs:]
        head = re.match(r'\(footprint\s+"(?:[^"\\]|\\.)*"', body)
        if head:
            text = text[:fs] + body[:head.end()] + " (locked yes)" + body[head.end():] + text[fe:]
    return text


def _off_lock(B, cons):
    """[ref] whose `[lock.at]` row is not where the board has the part."""
    from . import lockat as LA
    tol, out = float(((cons or {}).get("lock") or {}).get("tol_mm", 0.01)), []
    for r, v in sorted(LA.rows(cons).items()):
        p = B["parts"].get(r)
        side = next((str(s).upper()[:1] for s in v[2:] if isinstance(s, str)), None)
        ang = next((float(a) for a in v[2:] if not isinstance(a, str)), None)
        if (p is None or abs(p["pos"][0] - v[0]) > tol + 1e-6 or abs(p["pos"][1] - v[1]) > tol + 1e-6 or (side and side != p["side"][0])
                or (ang is not None and abs((p["angle"] - ang + 180) % 360 - 180) > EPS)):
            out.append(r)
    return out


# ---------------------------------------------------------------- who owns what
def cut(B, movable, k):
    """`k` rectangles from recursive bisection of the outline box: courtyard area split evenly (within BALANCE), then the fewest nets
    crossing plus courtyards straddling. Fewer when a piece cannot be cut with a part on each side. Same board, same cuts."""
    court = {r: B["parts"][r]["court"] for r in movable}
    area = {r: max((c[2] - c[0]) * (c[3] - c[1]), 1e-6) for r, c in court.items()}

    def split(rect, refs, n):
        if n == 1:
            return [rect]
        n1 = n // 2
        total, cands = sum(area[r] for r in refs), []
        for ax in (0, 1):
            lo, hi = rect[ax], rect[ax + 2]
            nets = {}
            for q in B["pads"]:
                if q["net"] and rect[0] <= q["x"] <= rect[2] and rect[1] <= q["y"] <= rect[3]:
                    v = q["x"] if ax == 0 else q["y"]
                    a, b = nets.get(q["net"], (v, v))
                    nets[q["net"]] = (min(a, v), max(b, v))
            edges = sorted({round(court[r][i], 2) for r in refs for i in (ax, ax + 2)})
            for p, on in sorted([(e, 1) for e in edges] + [(round((a + b) / 2, 2), 0) for a, b in zip(edges, edges[1:])]):
                left = [r for r in refs if court[r][ax + 2] <= p + EPS]
                right = [r for r in refs if court[r][ax] >= p - EPS and r not in left]
                if not lo < p < hi or len(left) < n1 or len(right) < n - n1:
                    continue
                strad = len(refs) - len(left) - len(right)
                al, ar = sum(area[r] for r in left), sum(area[r] for r in right)
                err = abs(al + (total - al - ar) / 2 - total * n1 / n) / total
                cands.append((err, sum(1 for a, b in nets.values() if a < p < b), strad, on, ax, p, left, right))
        if not cands:
            return [rect]
        best = min(c[0] for c in cands)
        c = min((c for c in cands if c[0] <= max(BALANCE, best) + 1e-9), key=lambda c: (c[1] + c[2], c[2], c[3], round(c[0], 6), c[4], c[5]))
        ax, p = c[4], c[5]
        one, two = list(rect), list(rect)
        one[ax + 2] = two[ax] = p
        return split(one, c[6], n1) + split(two, c[7], n - n1)
    return split([round(v, 2) for v in B["bbox"]], sorted(movable), k)


def assign(B, cons, areas, names):
    """({area: [refs owned]}, {ref: why it is held}). `names` = Counter of the references on the board."""
    from . import intent as IT, modules as MD
    parts, fixed = B["parts"], MD.fixed_set(B, cons)
    owner, held, named = {}, {}, {}
    for a in sorted(areas):
        for g in areas[a]["refs"] or ():
            hit = [r for r in parts if fnmatch.fnmatch(r, g)]
            if not hit:
                raise WorkError(f"[work.area.{a}] refs: {g!r} matches no part of the board")
            for r in hit:
                if named.setdefault(r, a) != a:
                    raise WorkError(f"part {r} is named by areas {named[r]} and {a}")
    for r in sorted(parts):
        c, side = parts[r]["court"], parts[r]["side"][0]
        here = [a for a in sorted(areas) if side in sides(areas[a])]
        cross = [a for a in here if _hits(c, areas[a]["rect"]) and not _inside(c, areas[a]["rect"])]
        mid = ((c[0] + c[2]) / 2, (c[1] + c[3]) / 2)
        if r in fixed:
            held[r] = "fixed by the constraints or locked"
        elif not r or names[r] != 1:
            held[r] = "no reference of its own"
        elif cross:
            held[r] = f"crosses the border of {', '.join(cross)}"
        elif r in named:
            owner[r] = named[r]
        else:
            a = next((a for a in here if areas[a]["refs"] is None and _inside((*mid, *mid), areas[a]["rect"])), None)
            if a:
                owner[r] = a
            else:
                held[r] = "in no area"
    for g in IT.items(B, cons)["group"]:                    # a rigid group moves as one body: in one hand or in none
        if g["rigid"] and len({owner.get(r) for r in g["refs"]}) > 1:
            for r in g["refs"]:
                if owner.pop(r, None):
                    held[r] = f"rigid group {g['name']} is not inside one area"
    own = {a: sorted(r for r, x in owner.items() if x == a) for a in areas}
    empty = [a for a in sorted(own) if not own[a]]
    if empty:
        raise WorkError(f"area {', '.join(empty)} has no part that may move", [f"{r}: {why}" for r, why in sorted(held.items()) if any(_hits(parts[r]["court"], areas[a]["rect"]) for a in empty)])
    return own, held


def _border(a, b, r):
    """(point, border) where the straight line from `a` (inside `r`) to `b` leaves the rectangle; "through" when it does not (other side)."""
    best = None
    for i, side, lim in ((0, "left", r[0]), (0, "right", r[2]), (1, "top", r[1]), (1, "bottom", r[3])):
        d = b[i] - a[i]
        if (d < 0) == (side in ("left", "top")) and abs(d) > 1e-9:
            t = (lim - a[i]) / d
            if 0 <= t <= 1 and (best is None or t < best[0]):
                best = (t, side)
    if best is None:
        return [round(a[0], 3), round(a[1], 3)], "through"
    return [round(a[i] + best[0] * (b[i] - a[i]), 3) for i in (0, 1)], best[1]


def ports(B, area, owned):
    """one row per net of an owned part that leaves the area: where the shortest straight connection crosses the border."""
    r, sd, own = area["rect"], sides(area), set(owned)
    nets = {}
    for q in B["pads"]:
        if q["net"]:
            into = q["ref"] in own or (_inside((q["x"], q["y"], q["x"], q["y"]), r) and B["parts"][q["ref"]]["side"][0] in sd)
            nets.setdefault(q["net"], ([], []))[0 if into else 1].append(q)
    out = []
    pin = lambda q: f"{q['ref']}.{q['num']}"
    for n in sorted(nets):
        a, b = nets[n]
        if not a or not b or not any(q["ref"] in own for q in a):
            continue
        _d, _p, _q, p, q = min(((math.hypot(p["x"] - q["x"], p["y"] - q["y"]), pin(p), pin(q), p, q) for p in a for q in b), key=lambda t: t[:3])
        at = (p["x"], p["y"])
        if not _inside((*at, *at), r):                       # a part named by the area that still stands outside it
            at = ((r[0] + r[2]) / 2, (r[1] + r[3]) / 2)
        pt, side = _border(at, (q["x"], q["y"]), r)
        out.append({"net": n, "at": pt, "border": side, "pads": sorted({pin(x) for x in a}), "to": pin(q)})
    return out


def rules(B, cons, spec, area, name, own):
    """the `intent.check` rows that touch the parts of this order, with the other orders whose parts the same row binds."""
    from . import clusters as CL, intent as IT
    it, Z, mine = IT.items(B, cons), IT.Zones(B, cons), set(own[name])
    cl, _ = CL.build(B, cons, spec)
    gr = CL.graded_supports(cl, it["support"]["waive"], IT.near_refs(it))
    of = {r: a for a, v in own.items() for r in v}
    out = []
    for w in IT.check(B, cons, spec):
        refs = set(w["refs"])
        if w["kind"] == "away":
            refs |= {r for a in it["away"] if a["name"] == w["name"] for r in (*a["a"], *a["b"])}
        elif w["kind"] == "support":
            kind = "decap" if w["name"].startswith("decoupling") else "other"
            refs = {r for f in gr if f["kind"] == kind and (f["ref"] in mine or f["ic"] in mine) for r in (f["ref"], f["ic"])}
        elif w["kind"] == "region" or w["name"].startswith("swept area of"):
            zs = [z for z in Z.z if z["name"] == w["name"] and (z["kind"] == "keepin" or _hits(z["rect"], area["rect"]))]
            refs |= {r for z in zs for r in B["parts"] if Z.applies(z, r)}
        if refs & mine:
            row = {"kind": w["kind"], "name": w["name"], "hard": w["hard"], "met": w["met"], "value": w["value"], "limit": w["limit"]}
            shared = sorted({of[r] for r in refs if r in of} - {name})
            out.append(dict(row, shared_with=shared) if shared else row)
    return out


def order_constraints(raw, B, name, area, owned):
    """the original constraints with every other part fixed, and keep-outs around the area so that the placers stay inside it."""
    d, own = copy.deepcopy(raw), set(owned)
    pl = d.setdefault("placement", {})
    others = sorted(r for r in B["parts"] if r and r not in own)
    pl["fixed"] = sorted((set(pl.get("fixed") or []) | set(others)) - own)
    pl.pop("main_first", None)                                # the main parts and arrangements of the whole board were settled on the base
    pl.pop("arrangement", None)
    if (d.get("floorplan") or {}).get("movable"):             # `movable` frees a part again: only the owned ones may stay there
        d["floorplan"]["movable"] = [r for r in d["floorplan"]["movable"] if r in own]
    x0, y0, x1, y1 = area["rect"]
    far = 1000.0
    X0, Y0, X1, Y1 = min(x0, B["bbox"][0]) - far, min(y0, B["bbox"][1]) - far, max(x1, B["bbox"][2]) + far, max(y1, B["bbox"][3]) + far
    rows = {"west": [X0, Y0, x0, Y1], "east": [x1, Y0, X1, Y1], "north": [X0, Y0, X1, y0], "south": [X0, y1, X1, Y1]}
    ko = pl.setdefault("keepout", {})
    allow = [glob.escape(r) for r in others]
    for k, r in rows.items():
        ko[f"work.{name}.{k}"] = {"rect": r, "side": "both", "allow": allow, "reason": f"outside {name}"}
    if area["side"] != "both":
        ko[f"work.{name}.side"] = {"rect": list(area["rect"]), "side": "B" if area["side"] == "F" else "F", "allow": allow, "reason": f"{name} is on side {area['side']}"}
    return d


def commands(folder, spec):
    q, f = shlex.quote, lambda n: os.path.join(folder, n)
    tail = f" --constraints {q(f('constraints.toml'))}" + (f" --spec {q(spec)}" if spec else "")
    b0, b1, b2, b3 = (f(n) for n in ("board.kicad_pcb", "1-intent.kicad_pcb", "2-clusters.kicad_pcb", "3-floorplan.kicad_pcb"))
    return [f"fluxplace intent {q(b0)}{tail} --apply --out {q(b1)}", f"fluxplace clusters {q(b1)}{tail} --apply --out {q(b2)}",
            f"fluxplace floorplan {q(b2)}{tail} --out {q(b3)}"]


# ---------------------------------------------------------------- judging a board against the base
def _legal(B, cons):
    from . import legality as LGL, modules as MD
    c = copy.deepcopy(cons)                                 # the module outlines are expanded into it, from the board it is judged on
    return LGL.Legal(B, c, MD.fixed_set(B, c))


def hard_items(B, cons, spec):
    """{key: {"refs", "met", "value", "kind"}} of the hard intent, one entry per part where `intent.check` sums a whole board in one row
    (support distances, regions). A region entry exists only for a part that is in the wrong place."""
    from . import clusters as CL, geom as GM, intent as IT
    cons = copy.deepcopy(cons)
    if "intent" in cons and not IT.enabled(cons):           # `[intent] enabled = false`: the owner switched the gate off
        return {}
    it, out = IT.items(B, cons), {}

    def put(kind, name, refs, met, value):
        key, n = f"{kind} {name}", 2
        while key in out:
            key, n = f"{kind} {name} #{n}", n + 1
        out[key] = {"kind": kind, "refs": sorted(set(refs)), "met": met, "value": value}
    for w in IT.check(B, cons, spec, only_kinds=("edge", "near", "away", "group", "connectors")):
        if w["hard"] and not w["name"].startswith("swept area of"):
            put(w["kind"], w["name"], w["refs"], w["met"], w["value"])
    hard = {r["name"]: r["hard"] for r in it["region"]}
    hard.update({f"swept area of {g['name']}": g["hard"] for g in it["group"]})
    body = {f"swept area of {g['name']}": g["refs"] for g in it["group"]}
    Z, seen = IT.Zones(B, cons), set()
    for z in Z.z:
        if z["kind"] in ("region", "keepin", "swept") and hard.get(z["name"], True):
            for r in sorted(B["parts"]):
                if (z["name"], r) not in seen and Z.applies(z, r) and GM.overlap(B["parts"][r]["court"], z["rect"], -0.02):
                    seen.add((z["name"], r))
                    put("region", f"{z['name']}: {r}", [r, *body.get(z["name"], ())], False, 1)
    cl, _ = CL.build(B, cons, spec)
    for f in CL.graded_supports(cl, it["support"]["waive"], IT.near_refs(it)):
        if it["support"]["decap_hard" if f["kind"] == "decap" else "hard"]:
            put("support", f"{f['ref']} to its pin", [f["ref"], f["ic"]], f["dist"] <= f["limit"] + 1e-6, round(f["dist"], 2))
    return out


def _unmet(items):
    return sorted(k for k, v in items.items() if v["met"] is False)


def worse(before, after):
    """[text] hard intent that was met and is not, or is farther from its limit than it was."""
    out = []
    for k in _unmet(after):
        a, b = after[k], before.get(k)
        if b is None or b["met"] is not False:
            out.append((k, f"hard intent {k}: {a['value']}, met on the base"))
        else:
            with contextlib.suppress(TypeError):
                d = a["value"] - b["value"]
                if (-d if a["kind"] == "away" else d) > 0.01:
                    out.append((k, f"hard intent {k}: {b['value']} on the base, now {a['value']}"))
    return out


def _wire(B, refs):
    """mm: half perimeter of every net that touches `refs`."""
    want, box = {q["net"] for q in B["pads"] if q["ref"] in refs and q["net"]}, {}
    for q in B["pads"]:
        if q["net"] in want:
            b = box.get(q["net"], (q["x"], q["y"], q["x"], q["y"]))
            box[q["net"]] = (min(b[0], q["x"]), min(b[1], q["y"]), max(b[2], q["x"]), max(b[3], q["y"]))
    return round(sum(b[2] - b[0] + b[3] - b[1] for b in box.values()), 1)


def _pose_text(p, q):
    d = f"by {q['pos'][0] - p['pos'][0]:+.3f}, {q['pos'][1] - p['pos'][1]:+.3f} mm"
    return d + (f", angle {p['angle']:g} -> {q['angle']:g}" if abs((q["angle"] - p["angle"] + 180) % 360 - 180) > EPS else "") + (
        f", side {p['side'][0]} -> {q['side'][0]}" if p["side"] != q["side"] else "")


def foreign_moves(B, R, tb, tr, owned):
    """[text] parts outside `owned` that do not stand where the base has them."""
    from . import legalgate as LG
    out, own, lone = [], set(owned), Counter(f[0] for f in tb)
    for r in sorted(B["parts"]):
        if r in own or r not in R["parts"] or lone[r] != 1:
            continue
        p, q = B["parts"][r], R["parts"][r]
        if LG.displaced(q, (*p["pos"], p["angle"], p["side"])) > EPS:
            out.append(f"part not owned moved: {r} {_pose_text(p, q)}")
    many = lambda t: Counter(f for f in t if lone[f[0]] > 1)
    for r in sorted({f[0] for f in (many(tb) - many(tr))}):
        out.append(f"part not owned moved: one of the {lone[r]} footprints with the reference {r!r}")
    return out


def _copper(B, text):
    """{what: Counter} of the board-level content that placement never changes."""
    from . import boardfile as BF, boardwrite as BW
    rd = lambda p: (round(p[0], 3), round(p[1], 3))
    own = lambda z: z.get("owner") or ""
    flags = ("keepout", "no_tracks", "no_vias", "no_pads", "no_pours", "no_footprints")
    tr = Counter((s["net"], s["layer"], *sorted((rd(s["a"]), rd(s["b"]))), round(s["w"], 4), rd(s["mid"]) if s.get("mid") else None) for s in B["segs"])
    tr.update((v["net"], "via", rd((v["x"], v["y"])), round(v["d"], 4), round(v["drill"], 4), tuple(sorted(v["layers"]))) for v in B["vias"])
    zo = Counter((z["net"], own(z), tuple(sorted(z["layers"])), z["name"], tuple(z[f] for f in flags), tuple(rd(p) for p in z["pts"])) for z in B["zones"] if not z.get("owner"))
    zo.update((z["net"], own(z), tuple(z[f] for f in flags)) for z in B["zones"] if z.get("owner"))
    gr = Counter()

    def plain(n):
        return tuple(plain(x) if isinstance(x, list) else x for x in n if not (isinstance(x, list) and x and x[0] in ("uuid", "tstamp")))
    for s, e in BW._children(text, 0, BW._end(text, text.index("("))):
        if text.startswith("(gr_", s) and re.search(r'\(layers?\s[^()]*\.Cu"?', text[s:e]):
            gr[plain(BF.parse(text[s:e]))] += 1
    return {"tracks and vias": tr, "zones": zo, "copper graphics": gr, "outline": Counter(tuple(sorted((rd(a), rd(b)))) for a, b in B["edge"]),
            "copper layers": Counter(B["copper"])}


def content(C, R, tc, tr, skip=()):
    """[text] what `R` holds that differs from `C`, the base with the poses of `R`: footprints, pads, nets, outline and copper.
    `tc`, `tr` = the texts of the two files; `skip` = parts already reported as moved."""
    out = []
    fc, fr = (Counter(f[:2] for f in feet(t)) for t in (tc, tr))
    out += [f"footprint missing or changed: {r or '(no reference)'} ({n})" for r, n in sorted((fc - fr).keys())]
    out += [f"footprint added or changed: {r or '(no reference)'} ({n})" for r, n in sorted((fr - fc).keys())]
    bad = {f[0] for f in (fc - fr) + (fr - fc)} | set(skip)
    group = lambda B: {r: [q for q in B["pads"] if q["ref"] == r] + p["holes"] for r, p in B["parts"].items()}
    pc, pr = group(C), group(R)
    for r in sorted(set(C["parts"]) & set(R["parts"]) - bad):
        a, b = C["parts"][r], R["parts"][r]
        if a["value"] != b["value"]:
            out.append(f"value changed: {r} {a['value']!r} -> {b['value']!r}")
        if max(abs(u - v) for u, v in zip(a["court"], b["court"])) > 0.06:
            out.append(f"courtyard changed: {r}")
        left = list(pr[r])
        for q in pc[r]:
            near = min((x for x in left if x["num"] == q["num"]), key=lambda x: (math.hypot(x["x"] - q["x"], x["y"] - q["y"]), x["net"] != q["net"]), default=None)
            pin = f"{r}.{q['num'] or 'hole'}"
            if near is None:
                out.append(f"pad missing: {pin}")
                continue
            left.remove(near)
            if near["net"] != q["net"]:
                out.append(f"net changed: {pin} {q['net'] or '(none)'} -> {near['net'] or '(none)'}")
            if any(abs(near.get(k, 0) - q.get(k, 0)) > 0.01 for k in ("x", "y", "ex", "ey", "drill")) or near["layers"] != q["layers"] or near.get("shape") != q.get("shape"):
                out.append(f"pad changed: {pin}")
        out += [f"pad added: {r}.{x['num'] or 'hole'}" for x in left]
    return out + board_level(C, R, tc, tr)


def board_level(A, R, ta, tr):
    """[text] tracks, vias, zones, copper graphics, outline and layers of `R` (file text `tr`) that differ from `A` (`ta`)."""
    a, b, out = _copper(A, ta), _copper(R, tr), []
    for k in a:
        add, gone = sum((b[k] - a[k]).values()), sum((a[k] - b[k]).values())
        if add or gone:
            out.append(f"{k} changed: {add} item(s) added, {gone} removed")
    return out


def with_poses(base, dst, B, R, refs):
    """write `dst` = the base file with the poses the model `R` has for `refs`. -> refs that moved."""
    from . import legalgate as LG
    shutil.copyfile(base, dst)
    was = {r: B["parts"][r]["side"] for r in refs}
    mv = sorted(r for r in refs if LG.displaced(R["parts"][r], (*B["parts"][r]["pos"], B["parts"][r]["angle"], was[r])) > 1e-6)
    LG.write_poses(dst, R, mv, was)
    return mv


class Base:
    """the base board of a work.json, refused when a file is not the one `plan` read."""

    def __init__(self, w):
        for k in ("board", "constraints", "spec"):
            p = w[k]
            if p and (not os.path.isfile(p) or sha(p) != w[k + "_sha256"]):
                raise WorkError(f"base sha changed: {p} is {'not the file' if os.path.isfile(p) else 'missing; it was there when'} `work plan` read"
                                + ("; plan again in a new workdir" if os.path.isfile(p) else " it"))
        from . import constraints as C, routediag as RD
        C.set_project(w["board"])
        self.path, self.pro = w["board"], _project(w["board"])
        self.cons, self.spec = _load_cons(w["constraints"]), _load_spec(w["spec"])
        self.text, self.B = _read(self.path), RD.load(self.path)
        self._known = self._hard = None

    def load(self, path):
        from . import routediag as RD
        return RD.load(path, project=self.pro)               # judged with the rules of the base, whatever lies beside the file

    @property
    def known(self):
        from . import legalgate as LG
        if self._known is None:
            self._known = LG.known(_legal(self.B, self.cons).issues())
        return self._known

    @property
    def hard(self):
        if self._hard is None:
            self._hard = hard_items(self.B, self.cons, self.spec)
        return self._hard

    def new_issues(self, B, refs):
        """[(ref, kind, detail)] legality issues of `refs` the base does not have, a pair once."""
        from . import legalgate as LG
        L, out, seen = _legal(B, self.cons), [], set()
        for r in sorted(refs):
            for k, d in LG.part_new(L, r, self.known):
                key = (k, frozenset(d.split("/")) if k == "pad_short" else frozenset((r, d)))
                if key not in seen:
                    seen.add(key)
                    out.append((r, k, d))
        return out


def judge(base, w, name, path, tmp):
    """(reasons it is refused, figures) of the board `path` as the result of order `name`; `tmp` = a scratch board name."""
    from . import legalgate as LG
    area, B = w["areas"][name], base.B
    owned = area["parts"]
    try:
        R, tr = base.load(path), _read(path)
        fr = feet(tr)
    except Exception as e:                                    # noqa: BLE001 - whatever is wrong with the file, it is not accepted
        return [f"the board cannot be read: {type(e).__name__}: {e}"], {}
    gone = [r for r in owned if r not in R["parts"]]
    if gone:
        return [f"footprint missing: {r}" for r in gone], {}
    bad = foreign_moves(B, R, feet(base.text), fr, owned)
    moved = with_poses(base.path, tmp, B, R, owned)
    C = base.load(tmp)
    bad += content(C, R, _read(tmp), tr, skip={b.split(": ", 1)[1].split(" ")[0] for b in bad})
    for r in owned:
        p = C["parts"][r]
        if p["side"][0] not in sides(area):
            bad.append(f"outside the area: {r} is on side {p['side'][0]}, the area covers {area['side']}")
        if not _inside(p["court"], area["rect"]):
            bad.append(f"outside the area: the courtyard of {r} is {', '.join(f'{v:.2f}' for v in p['court'])}, the area {', '.join(f'{v:g}' for v in area['rect'])}")
    new = base.new_issues(C, owned)
    bad += [f"finish test: new legality issue: {r} {k} {d}".rstrip() for r, k, d in new]
    after = hard_items(C, base.cons, base.spec)
    other = {r for a, v in w["areas"].items() if a != name for r in v["parts"]}
    late = 0
    for k, text in worse(base.hard, after):
        if other & set(after[k]["refs"]):
            late += 1                                        # it also binds a part of another order, which may still move: judged by merge
        else:
            bad.append("finish test: " + text)
    dist = [math.hypot(C["parts"][r]["pos"][0] - B["parts"][r]["pos"][0], C["parts"][r]["pos"][1] - B["parts"][r]["pos"][1]) for r in moved]
    fig = {"parts": len(owned), "moved": len(moved), "max_move_mm": round(max(dist, default=0.0), 2), "legality_new": len(new),
           "hard_unmet": [len(_unmet(base.hard)), len(_unmet(after))], "left_to_merge": late, "wire_mm": [_wire(B, set(owned)), _wire(C, set(owned))]}
    return bad, fig


def _custody_stop(msg, cons):
    from . import custody as CST
    return bool(msg) and CST.mode(cons) == "stop" and "was changed outside" in msg


# ---------------------------------------------------------------- actions
def plan(board, constraints, spec, W, k=None):
    """write W/work.json and the order folders. -> (work, {name: order})"""
    from . import constraints as C, custody as CST, questions as QS, routediag as RD
    board, W = os.path.abspath(board), os.path.abspath(W)
    constraints, spec = (os.path.abspath(p) if p else None for p in (constraints, spec))
    for p in (board, constraints, spec):
        if p and not os.path.isfile(p):
            raise WorkError(f"{p} is not a file")
    C.set_project(board)
    cons, sp = _load_cons(constraints), _load_spec(spec)
    raw = _raw_cons(constraints, cons)
    areas = areas_of(cons)
    if areas and k is not None:
        raise WorkError("the constraints declare [work.area.*]; --areas is for a board without declared areas")
    if not areas and (k is None or k < 1):
        raise WorkError("no areas: declare [work.area.NAME] in the constraints, or give --areas K (K >= 1)")
    os.makedirs(W, exist_ok=True)
    with locked(W):
        if os.path.exists(os.path.join(W, "work.json")):
            raise WorkError(f"{W} already holds a plan; use a new workdir (claims and results are not overwritten)")
        msg = CST.check(board, cons, "work plan")            # an unknown first board becomes the origin; every order starts from it
        if msg:
            print(msg)
        if _custody_stop(msg, cons):
            raise WorkError("the base board is not accounted for (see above); nothing written", code=CST.EXIT)
        shas = {"board": sha(board), "constraints": sha(constraints) if constraints else None, "spec": sha(spec) if spec else None}
        B, names = RD.load(board), Counter(f[0] for f in feet(_read(board)))
        notes, off = [], _off_lock(B, cons)
        if off:                                              # an order's commands would apply the rows: every order would move parts it does not own
            raise WorkError("the base board does not have [lock.at] applied; apply it first (`fluxplace intent BOARD --constraints C --apply --out NEW`), then plan from NEW", [f"not at its row: {', '.join(off)}"])
        if not areas:
            from . import modules as MD
            fixed = MD.fixed_set(B, cons)
            movable = [r for r in B["parts"] if r and r not in fixed and names[r] == 1 and _hits(B["parts"][r]["court"], B["bbox"])]
            if not movable:
                raise WorkError("no part of the board may move: nothing to cut into areas")
            rects = cut(B, movable, k)
            if len(rects) < k:
                notes.append(f"{k} areas asked, {len(rects)} made: no further cut leaves parts on both sides")
            areas = {f"area{i + 1}": {"rect": r, "side": "both", "refs": None} for i, r in enumerate(rects)}
        own, held = assign(B, cons, areas, names)
        w = {"work": 1, "at": _now(), "board": board, "board_sha256": shas["board"], "constraints": constraints, "constraints_sha256": shas["constraints"],
             "spec": spec, "spec_sha256": shas["spec"], "settings": {"areas": k, "balance": BALANCE},
             "areas": {a: {"rect": areas[a]["rect"], "side": areas[a]["side"], "parts": own[a]} for a in sorted(areas)}, "held": held}
        orders = {}
        for a in sorted(areas):
            d, area = order_dir(W, a), w["areas"][a]
            os.makedirs(d, exist_ok=True)
            b = os.path.join(d, "board.kicad_pcb")
            shutil.copyfile(board, b)
            if sha(b) != shas["board"]:
                raise WorkError(f"{board} changed while it was being copied; run plan again")
            with open(b, "r+", errors="surrogateescape") as fh:
                text = lock_parts(fh.read(), set(own[a]))
                fh.seek(0)
                fh.write(text)
                fh.truncate()
            for ext in (".kicad_pro", ".kicad_dru", ".fluxmap.json"):       # its rules, and the answers the owner already gave
                if os.path.exists(os.path.splitext(board)[0] + ext):
                    shutil.copyfile(os.path.splitext(board)[0] + ext, os.path.splitext(b)[0] + ext)
            QS.inherit(board, b)
            CST.record(b, "work", parent=os.path.basename(board))
            with open(os.path.join(d, "constraints.toml"), "w") as fh:
                fh.write(f"# written by `fluxplace work plan` for order {a}: the constraints of the board, every other part fixed\n"
                         + toml_text(order_constraints(raw, B, a, area, own[a])))
            near = {r: why for r, why in held.items() if _hits(B["parts"][r]["court"], area["rect"]) and (B["parts"][r]["side"][0] in sides(area) or B["parts"][r]["tht"])}
            near.update({r: f"order {o}" for o, v in own.items() if o != a for r in v if B["parts"][r]["tht"] and _hits(B["parts"][r]["court"], area["rect"])})
            cmds = commands(d, spec)
            orders[a] = {"order": a, "base_sha256": shas["board"], "area": {"rect": area["rect"], "side": area["side"]}, "parts": own[a], "held_inside": dict(sorted(near.items())),
                         "ports": ports(B, area, own[a]), "rules": rules(B, cons, sp, area, a, own), "commands": cmds,
                         "finish": {"test": ["only the parts of this order moved, each courtyard inside the area and on its side", "nothing but poses differs from the base board",
                                             "no legality issue the base does not have", "no hard rule of these parts worse than on the base"],
                                    "submit": f"fluxplace work submit {shlex.quote(W)} {a} --by WHO --board {cmds[-1].rsplit(' --out ', 1)[1]}"},
                         "questions": "exit 3 = open questions: relay them to the owner, do not answer them", "role": ROLE}
            write_json(os.path.join(d, "order.json"), orders[a])
        write_json(os.path.join(W, "work.json"), w)
    return w, orders, notes


def state_of(W, name):
    """{"state", "by", "claim", "submission", "refused", "merged"}"""
    d = {k: read_json(_f(W, name, k + ".json")) for k in ("claim", "submission", "refused", "merged")}
    d["state"] = ("merged" if d["merged"] else "submitted" if d["submission"] else "open" if not d["claim"] else "refused" if d["refused"] else "claimed")
    d["by"] = (d["claim"] or {}).get("by")
    return d


def _order(w, name):
    if name not in w["areas"]:
        raise WorkError(f"no order {name!r}; the orders are {', '.join(w['areas'])}")


def claim(W, name, by, nxt=False):
    """take an order: claim.json is created exclusively, so one of two callers gets it. -> name"""
    with locked(W):
        w = load_work(W)
        if nxt:
            name = next((a for a in w["areas"] if state_of(W, a)["state"] == "open"), None)
            if name is None:
                raise WorkError("no open order", [f"{a}: {s['state']}" + (f" by {s['by']}" if s["by"] else "") for a, s in ((a, state_of(W, a)) for a in w["areas"])])
        _order(w, name)
        if state_of(W, name)["merged"]:
            raise WorkError(f"order {name} is merged")
        p = _f(W, name, "claim.json")
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            c = read_json(p)
            raise WorkError(f"order {name} is held by {c.get('by')} since {c.get('at')}") from None
        with os.fdopen(fd, "w") as fh:
            json.dump({"by": by, "at": _now()}, fh)
        _unlink(_f(W, name, "refused.json"))
    return name


def _holder(W, name, by):
    c = read_json(_f(W, name, "claim.json"))
    if c is None:
        raise WorkError(f"order {name} is not claimed (`work claim W {name} --by {by}`)")
    if c.get("by") != by:
        raise WorkError(f"order {name} is held by {c.get('by')}, not by {by}")


def release(W, name, by, force=False):
    """give an order back. An accepted submission stays."""
    with locked(W):
        _order(load_work(W), name)
        if not force:
            _holder(W, name, by)
        elif not os.path.exists(_f(W, name, "claim.json")):
            raise WorkError(f"order {name} is not claimed")
        _unlink(_f(W, name, "claim.json"))
        _unlink(_f(W, name, "refused.json"))


def _may_submit(W, w, name, by):
    _order(w, name)
    if read_json(_f(W, name, "merged.json")):
        raise WorkError(f"order {name} is merged; a change needs a new plan")
    _holder(W, name, by)


def submit(W, name, by, result):
    """check a result board and keep a copy in the order folder. -> submission. Refused: WorkError with every reason."""
    from . import custody as CST, questions as QS
    W = os.path.abspath(W)
    with locked(W):
        w = load_work(W)
        _may_submit(W, w, name, by)
    if not os.path.isfile(result):
        raise WorkError(f"{result} is not a file")
    d = order_dir(W, name)
    cand, tmp = (os.path.join(d, f".{k}-{os.getpid()}.kicad_pcb") for k in ("cand", "poses"))
    code, fig = 1, {}
    try:
        shutil.copyfile(result, cand)                         # the copy is judged and kept: the file outside may change meanwhile
        try:
            base = Base(w)
            bad, fig = judge(base, w, name, cand, tmp)
        except WorkError as e:
            bad = [str(e)]
        if not bad:
            msg, cons = _made_by_flow(result, cand, base.cons, _f(W, name, "constraints.toml"))
            if _custody_stop(msg, cons):
                bad, code = msg.splitlines(), CST.EXIT
            elif msg:
                print(msg)
        with locked(W):
            _may_submit(W, w, name, by)                       # released or merged while the board was being checked
            if bad:
                write_json(_f(W, name, "refused.json"), {"by": by, "at": _now(), "board": os.path.abspath(result), "reasons": bad, "figures": fig})
                raise WorkError(f"{name} refused, {len(bad)} reason(s)", bad, code)
            keep = _f(W, name, "result.kicad_pcb")
            _unlink(_f(W, name, "submission.json"))
            for p in (QS.assumed_path(keep), QS.notready_path(keep)):
                if not _same(result, keep):
                    _unlink(p)
            os.replace(cand, keep)
            if base.pro:
                shutil.copyfile(base.pro, _f(W, name, "result.kicad_pro"))
            QS.inherit(result, keep)
            sub = {"by": by, "at": _now(), "board": os.path.abspath(result), "sha256": sha(keep), "figures": fig}
            write_json(_f(W, name, "submission.json"), sub)
            _unlink(_f(W, name, "refused.json"))
        return sub
    finally:
        _unlink(cand)
        _unlink(tmp)


def _made_by_flow(result, cand, cons, order_cons):
    """(custody message or None, constraints it was judged with): a merge must not turn a board nobody accounts for into a recorded one.
    The result is looked up in its own project, or in the workdir's when its own knows nothing of this netlist. An edit the owner adopted may be
    named in the order's constraints (`[flow.adopt]`): the base constraints are pinned by the plan."""
    from . import custody as CST
    if not CST.enabled():
        return None, cons
    with open(order_cons, "rb") as fh:
        extra = ((tomllib.load(fh).get("flow") or {}).get("adopt")) or {}
    flow = (cons or {}).get("flow") or {}
    cons = {**cons, "flow": {**flow, "adopt": {**(flow.get("adopt") or {}), **extra}}}
    nl = CST.state(result)["netlist"]
    here = any(r.get("netlist") == nl for r in CST.rows(CST.project(result))[0])
    return CST.check(result if here else cand, cons, "work submit"), cons


def merge(W, out, partial=False):
    """the poses of all submitted orders on a copy of the base, checked as one board. -> {"orders", "moved", "unmet", "left"}"""
    from . import audit as AU, custody as CST, legalgate as LG, questions as QS
    W, out = os.path.abspath(W), os.path.abspath(out)
    if not out.endswith(".kicad_pcb"):
        raise WorkError("--out must name a .kicad_pcb file")
    with locked(W):
        w = load_work(W)
        if _same(out, w["board"]):
            raise WorkError("--out is the base board; it is never written")
        if os.path.realpath(out).startswith(os.path.realpath(os.path.join(W, "orders")) + os.sep):
            raise WorkError("--out is inside an order folder; name a file outside W/orders")
        st = {a: state_of(W, a) for a in w["areas"]}
        ready = [a for a in st if st[a]["submission"]]
        left = [a for a in st if a not in ready]
        if left and not partial:
            raise WorkError(f"{len(left)} order(s) not submitted (--partial leaves them at the base)", [f"{a}: {st[a]['state']}" + (f" by {st[a]['by']}" if st[a]["by"] else "") for a in left])
        if not ready:
            raise WorkError("no order is submitted")
        base = Base(w)
        B, of, pose = base.B, {r: a for a in ready for r in w["areas"][a]["parts"]}, {}
        for a in ready:
            p = _f(W, a, "result.kicad_pcb")
            if not os.path.isfile(p) or sha(p) != st[a]["submission"]["sha256"]:
                raise WorkError(f"order {a}: result.kicad_pcb is not the board that was accepted; submit it again")
            R = base.load(p)
            pose.update({r: R["parts"][r] for r in w["areas"][a]["parts"]})
        tmp = os.path.join(W, f".merge-{os.getpid()}.kicad_pcb")
        try:
            moved = with_poses(base.path, tmp, B, {"parts": pose}, sorted(of))
            M = base.load(tmp)
            bad = [f"footprint lost in writing: {r}" for r in B["parts"] if r not in M["parts"]]
            for r, p in B["parts"].items():                   # what was written is what was asked for
                t = pose.get(r, p)
                if r in M["parts"] and LG.displaced(M["parts"][r], (*t["pos"], t["angle"], t["side"])) > EPS:
                    bad.append(f"{r} was not written where order {of.get(r, '-')} has it")
            diff = AU.connectivity_diff(AU.snapshot(base.path, checks=False, project=base.pro), AU.snapshot(tmp, checks=False, project=base.pro))
            bad += [f"connectivity: {v}" for v in diff["violations"]] + board_level(B, M, base.text, _read(tmp))
            pairs = {}
            tag = lambda r: f"{r} ({of.get(r, 'held' if r in w['held'] else 'at the base')})"
            for r, k, d in base.new_issues(M, B["parts"]):
                o = LG._other(r, k, d)
                if o and of.get(o) and of.get(r) and of[o] != of[r]:
                    pairs.setdefault(tuple(sorted((of[r], of[o]))), []).append(f"{k} {tag(r)} / {tag(o)}")
                else:
                    bad.append(f"new legality issue: {k} {tag(r)}" + (f" / {tag(o)}" if o else f" {d}"))
            bad = [f"orders {a} and {b} collide: " + "; ".join(v[:6]) + (f"; {len(v) - 6} more" if len(v) > 6 else "") for (a, b), v in sorted(pairs.items())] + bad
            after = hard_items(M, base.cons, base.spec)
            n0, n1 = len(_unmet(base.hard)), len(_unmet(after))
            if n1 > n0:
                bad.append(f"hard intent not met: {n0} on the base, {n1} now")
                bad += [f"{t} (parts of {', '.join(sorted({of.get(r, 'held') for r in after[k]['refs']}))})" for k, t in worse(base.hard, after)]
            if bad:
                raise WorkError("the merged board does not pass, nothing written", bad)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            part = f"{out}.{os.getpid()}.tmp"
            shutil.copyfile(tmp, part)
            os.replace(part, out)
        finally:
            _unlink(tmp)
        if base.pro and not _project(out):
            shutil.copyfile(base.pro, os.path.splitext(out)[0] + ".kicad_pro")
        for src in [_f(W, a, "result.kicad_pcb") for a in ready] + [base.path]:
            QS.inherit(src, out)                              # assumed answers of any order mark the merged board
        CST.record(out, "work", parent=os.path.basename(base.path))
        for a in ready:
            write_json(_f(W, a, "merged.json"), {"at": _now(), "out": out, "sha256": sha(out)})
    return {"orders": ready, "left": left, "moved": len(moved), "unmet": [n0, n1], "wire_mm": [_wire(B, set(of)), _wire(M, set(of))]}


def questions(W, w):
    """[{"id", "found", "options", "orders"}] of every `*.questions.json` in the order folders without a recorded answer, each id once."""
    out = {}
    for a in w["areas"]:
        d = order_dir(W, a)
        try:
            with open(os.path.join(d, "constraints.toml"), "rb") as fh:
                given = set(tomllib.load(fh).get("answers") or {})
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise WorkError(f"{os.path.join(d, 'constraints.toml')} cannot be read: {e}") from None
        for p in sorted(glob.glob(os.path.join(glob.escape(d), "**", "*.questions.json"), recursive=True)):
            told = given | set((read_json(p[:-len(".questions.json")] + ".fluxmap.json") or {}).get("answers") or {})
            for q in (read_json(p) or {}).get("questions") or []:
                if q["id"] not in told:
                    r = out.setdefault(q["id"], {"id": q["id"], "found": q.get("found", ""), "options": [o["choice"] for o in q.get("options") or []], "orders": []})
                    if a not in r["orders"]:
                        r["orders"].append(a)
    return list(out.values())


def status(W):
    """(work, {name: state}, questions)"""
    with locked(W):
        w = load_work(W)
        return w, {a: state_of(W, a) for a in w["areas"]}, questions(W, w)


# ---------------------------------------------------------------- command
def _figures(f):
    return (f"{f['moved']} moved (max {f['max_move_mm']:g} mm), hard intent not met {f['hard_unmet'][0]} -> {f['hard_unmet'][1]}, wire {f['wire_mm'][0]:g} -> {f['wire_mm'][1]:g} mm"
            + (f", {f['left_to_merge']} rule(s) left to merge" if f["left_to_merge"] else ""))


def _show(rows, full, out=print):
    n = len(rows) if full else TOP
    for r in rows[:n]:
        out("  " + r)
    if len(rows) > n:
        out(f"  ... {len(rows) - n} more (--full)")


def cmd_work(a):
    act, full = a.action, bool(getattr(a, "full_output", False))
    try:
        if act == "plan":
            w, orders, notes = plan(a.board, a.constraints, a.spec, a.workdir, a.areas)
            print(f"work plan: OK - {len(orders)} order(s), {sum(len(o['parts']) for o in orders.values())} part(s) to place, {len(w['held'])} held; {os.path.join(os.path.abspath(a.workdir), 'work.json')}")
            for n in notes:
                print("  note: " + n)
            _show([f"{n}: {len(o['parts'])} part(s), side {o['area']['side']}, {', '.join(f'{v:g}' for v in o['area']['rect'])}; {len(o['held_inside'])} held inside, "
                   f"{len(o['ports'])} port(s), {len(o['rules'])} rule(s)" for n, o in orders.items()], full)
            why = Counter(w["held"].values())
            _show([f"held: {n} {t}" + ("" if not full else ": " + ", ".join(r for r, x in w["held"].items() if x == t)) for t, n in why.most_common()], full)
        elif act == "claim":
            if bool(a.name) == bool(a.next):
                raise WorkError("give an order name or --next")
            n = claim(a.workdir, a.name, a.by, a.next)
            print(f"work claim: OK - {n} is held by {a.by}; read {os.path.join(os.path.abspath(order_dir(a.workdir, n)), 'order.json')}")
        elif act == "release":
            release(a.workdir, a.name, a.by, a.force)
            print(f"work release: OK - {a.name} is free" + (" (its accepted result stays)" if os.path.exists(_f(a.workdir, a.name, "submission.json")) else ""))
        elif act == "submit":
            s = submit(a.workdir, a.name, a.by, a.result)
            print(f"work submit: OK - {a.name}: {_figures(s['figures'])}")
        elif act == "merge":
            m = merge(a.workdir, a.out, a.partial)
            print(f"work merge: OK - {len(m['orders'])} order(s), {m['moved']} part(s) moved, hard intent not met {m['unmet'][0]} -> {m['unmet'][1]}, "
                  f"wire {m['wire_mm'][0]:g} -> {m['wire_mm'][1]:g} mm; wrote {a.out}")
            if m["left"]:
                print("  left at the base: " + ", ".join(m["left"]))
        else:
            w, st, qs = status(a.workdir)
            n = Counter(s["state"] for s in st.values())
            print(f"work status: {', '.join(f'{v} {k}' for k, v in n.items())}; {len(qs)} open question(s)")
            rows = []
            for name, s in st.items():
                fig = (s["submission"] or {}).get("figures")
                t = f"{name}: {s['state']}, {s['by'] or '-'}, {len(w['areas'][name]['parts'])} part(s)" + (f"; {_figures(fig)}" if fig else "")
                rows.append(t + (f"; last try refused: {s['refused']['reasons'][0]}" if s["refused"] else ""))
            _show(rows, full)
            if qs:
                print("questions for the owner (give each answer to every order named, with --answer ID=CHOICE):")
                _show([f"? {q['id']} [{', '.join(q['orders'])}] {q['found']} ({' | '.join(q['options'])})" for q in qs], full)
    except WorkError as e:
        print(f"work {act}: FAIL - {e}")
        _show(e.lines, full)
        raise SystemExit(e.code) from None


def add_parser(sub):
    p = sub.add_parser("work", help="work orders: several agents or people place different areas of one board, one writer per copy; plan, claim, submit, "
                                    "merge with a whole-board check (docs/commands/work.md)")
    act = p.add_subparsers(dest="action", required=True, metavar="ACTION")

    def add(name, text):
        q = act.add_parser(name, help=text, description=text)
        q.add_argument("--full", dest="full_output", action="store_true", help="print every row")
        q.set_defaults(fn=cmd_work)
        return q
    q = add("plan", "cut the board into areas and write one order folder per area")
    q.add_argument("board")
    q.add_argument("--constraints", default=None, help="constraints TOML; [work.area.NAME] rect, side, refs declare the areas")
    q.add_argument("--spec", default=None)
    q.add_argument("--workdir", required=True, help="a new folder for work.json and orders/")
    q.add_argument("--areas", type=int, default=None, metavar="K", help="no declared areas: cut the placed board into K")
    q = add("claim", "take an order; one holder at a time")
    q.add_argument("workdir")
    q.add_argument("name", nargs="?")
    q.add_argument("--next", action="store_true", help="the first open order")
    q.add_argument("--by", required=True, metavar="WHO")
    q = add("release", "give an order back")
    q.add_argument("workdir")
    q.add_argument("name")
    q.add_argument("--by", required=True, metavar="WHO")
    q.add_argument("--force", action="store_true", help="release an order somebody else holds")
    q = add("submit", "hand in a board; refused with the reasons when it breaks the order")
    q.add_argument("workdir")
    q.add_argument("name")
    q.add_argument("--by", required=True, metavar="WHO")
    q.add_argument("--board", dest="result", required=True, metavar="RESULT")
    q = add("merge", "all submitted orders on one copy of the base, written when the whole board passes")
    q.add_argument("workdir")
    q.add_argument("--out", required=True)
    q.add_argument("--partial", action="store_true", help="merge the submitted orders, leave the others at the base")
    q = add("status", "one line per order and the open questions of all orders")
    q.add_argument("workdir")
