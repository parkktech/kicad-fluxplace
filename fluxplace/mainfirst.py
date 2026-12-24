"""Main parts first: `[placement] main_first = true` (or a list of refs).

A person places the connectors, the processor and the big parts first and fills in around them. This stage does the same: a copy of the
board with only the held parts and the main parts on it, every main part with room for the small parts that belong to it, is
floorplanned on its own. The result is an arrangement: rows like `[lock.at]` that are applied to the whole board and held there while the
rest is placed.

Main parts (true): every connector, module and big chip `anchors.first` finds, and the largest other parts until half of the courtyard
area is covered. Room: the courtyards of the support parts a main part owns, the other small parts shared by size; the rooms shrink
until everything fits. `[placement.arrangement.NAME] REF = [x, y, "F"|"B", angle]` is an arrangement written by the owner: no search."""
import copy
import math
import os

COVER = 0.5                 # share of the courtyard area the main parts cover
MOST = 60                   # main parts at most
FILL = 0.85                 # share of the free area main parts and rooms may ask for
SHRINK = (1.0, 0.6, 0.3, 0.0)
SETS = 3                    # arrangements the whole-board search gets with --jobs


def _area(p):
    c = p["court"]
    return max(0.0, c[2] - c[0]) * max(0.0, c[3] - c[1])


def want(cons):
    v = ((cons or {}).get("placement") or {}).get("main_first")
    return v if v else None


def declared(cons):
    """{name: {ref: row}} of the arrangements the owner wrote."""
    a = ((cons or {}).get("placement") or {}).get("arrangement") or {}
    return {n: {r: list(v) for r, v in rows.items()} for n, rows in a.items() if isinstance(rows, dict) and rows}


def main_parts(B, cons):
    """refs of the main parts that nothing holds yet."""
    from . import anchors as AN, modules as MD
    w, held = want(cons), MD.fixed_set(B, cons)
    if isinstance(w, (list, tuple)):
        gone = [r for r in w if r not in B["parts"]]
        if gone:
            raise SystemExit("floorplan: [placement] main_first names parts that are not on the board: " + ", ".join(gone))
        return [r for r in w if r not in held]
    out = [r["ref"] for r in AN.first(B, cons)]
    rest = sorted((r for r in B["parts"] if r not in held and r not in out), key=lambda r: (-_area(B["parts"][r]), r))
    total = sum(_area(p) for p in B["parts"].values())
    have, last = sum(_area(B["parts"][r]) for r in set(out) | held), None
    for r in rest:
        if (have >= COVER * total and (last is None or _area(B["parts"][r]) < 0.99 * last)) or len(out) >= MOST:      # parts of one size stay together
            break
        last = _area(B["parts"][r])
        out.append(r)
        have += _area(B["parts"][r])
    return [r for r in out if r not in held]


def rooms(B, cons, spec, main):
    """{ref: mm} the courtyard of a main part grows on every side so that the small parts of its circuit fit round it."""
    from . import clusters as CL, modules as MD
    P, held = B["parts"], MD.fixed_set(B, cons)
    small = {r for r in P if r not in held and r not in main}
    own = {r: 0.0 for r in main}
    cl, _ = CL.build(B, cons, spec)
    for c in cl:
        for s in c["supports"]:
            if s["ref"] in small and c["ic"] in own:
                own[c["ic"]] += _area(P[s["ref"]])
                small.discard(s["ref"])
    left, base = sum(_area(P[r]) for r in small), sum(_area(P[r]) for r in main) or 1.0
    own = {r: v + left * _area(P[r]) / base for r, v in own.items()}
    x0, y0, x1, y1 = B["bbox"]
    free = FILL * (x1 - x0) * (y1 - y0) - base - sum(_area(P[r]) for r in held if P[r]["side"][0] == "F")
    f = min(1.0, max(0.0, free / max(1e-9, sum(own.values()))))
    out = {}
    for r, v in own.items():
        c = P[r]["court"]
        w, h = c[2] - c[0], c[3] - c[1]
        out[r] = round((math.sqrt((w + h) ** 2 + 4.0 * f * v) - (w + h)) / 4.0, 3)          # (w + 2m)(h + 2m) = wh + area
    return out


def drop_parts(text, keep):
    """the board text with only the footprints in `keep`."""
    from . import boardwrite as BW
    end = BW._end(text, text.index("("))
    cut = []
    for s, e in BW._children(text, 0, end, "footprint"):
        m = BW._REF.search(text, s, e)
        if not m or m.group(1) not in keep:
            cut.append((s, e))
    for s, e in reversed(cut):
        text = text[:s] + text[e:]
    return text


def row(p):
    return [round(p["pos"][0], 4), round(p["pos"][1], 4), p["side"][0], round((p["angle"] + 180.0) % 360.0 - 180.0, 4)]


def search(a, board, cons, spec, workdir, log=print):
    """the main parts placed on the board without the small ones -> [(name, {ref: row})], best first; [] when there is nothing to place."""
    from . import floorplan2 as F, intent as IT, legalgate as LG, lockat as LA, modules as MD, routediag as RD
    B = RD.load(board)
    main = main_parts(B, cons)
    if not main:
        log("floorplan: main parts first: every main part is already held")
        return []
    keep = set(main) | MD.fixed_set(B, cons)
    room = rooms(B, cons, spec, main)
    log(f"floorplan: main parts first: {len(main)} part(s) placed before the other {len(B['parts']) - len(keep)}: {', '.join(main[:12])}" + (f" and {len(main) - 12} more" if len(main) > 12 else ""))
    wd = os.path.join(workdir, "main")
    os.makedirs(wd, exist_ok=True)
    small = os.path.join(wd, "main.kicad_pcb")
    with open(small, "w", errors="surrogateescape") as fh:
        fh.write(drop_parts(open(board, errors="surrogateescape").read(), keep))
    LA.carry(board, small, (".kicad_pro",))
    c = copy.deepcopy(cons)
    c.setdefault("floorplan", {})["never_worse"] = False
    base = LG.baseline(RD.load(small), c)
    small, c, _s = IT.prepare(small, c, spec, wd, log=None)
    text = open(small, errors="surrogateescape").read()
    for f in SHRINK:
        b = copy.copy(a)
        b.legal_base, b.bases, b.room = base, None, {r: m * f for r, m in room.items()}
        got = F.floorplan_all(small, c, spec, (0, 0, 0, 0), b, text, wd, f"m{int(f * 100)}", log)
        ok = [r for r in got if F.passes(r[0])]
        if ok:
            break
        log(f"floorplan: main parts first: no arrangement at {f * 100:.0f} % of the rooms ({F.first_failure(got[0][0])})")
    else:
        raise SystemExit("floorplan: FAIL - the main parts do not fit on the board by themselves: " + F.first_failure(got[0][0]))
    out, seen = [], []
    for res, _P, _Bn in sorted(ok, key=lambda r: F.Plan.total(r[0]["annealed"])):
        Q = RD.load(res["board"])["parts"]
        rows = {r: row(Q[r]) for r in main}
        if any(all(math.hypot(rows[r][0] - o[r][0], rows[r][1] - o[r][1]) < 2.0 for r in main) for o in seen):
            continue                             # the same arrangement again
        seen.append(rows)
        out.append((f"main{len(out) + 1}", rows))
        if len(out) >= (SETS if getattr(a, "jobs", None) else 1):
            break
    log(f"floorplan: main parts first: {len(out)} arrangement(s) at {f * 100:.0f} % of the rooms")
    return out


def bases(a, board, cons, spec, workdir, log=print):
    """[{name, board, cons, text, seated}]: one per arrangement, main parts at their rows and held, the hard intent seated round them. The board
    as it is when neither `main_first` nor an arrangement is asked for."""
    from . import intent as IT, lockat as LA
    sets = sorted(declared(cons).items())
    if not sets and want(cons) is not None:
        sets = search(a, board, cons, spec, workdir, log)
    if len(sets) > 1 and not getattr(a, "jobs", None):
        raise SystemExit(f"floorplan: {len(sets)} arrangements ({', '.join(n for n, _ in sets)}): --jobs N compares them")
    out = []
    for name, rows in sets or [("as is", None)]:
        b, c, wd = board, cons, workdir
        if rows:
            wd = os.path.join(workdir, "arr-" + name)
            c = copy.deepcopy(cons)
            lock = c.setdefault("lock", {})
            twice = sorted(set(rows) & set(lock.get("at") or {}))
            if twice:
                raise SystemExit(f"floorplan: arrangement {name} and [lock.at] both place {', '.join(twice)}")
            lock["at"] = dict(lock.get("at") or {}, **rows)
            b = LA.stage(board, c, wd, "floorplan", log=log, what=f"arrangement {name}")
        b, c, seated = IT.prepare(b, c, spec, wd)
        out.append({"name": name, "board": b, "cons": c, "text": open(b, errors="surrogateescape").read(), "seated": seated})
    return out
