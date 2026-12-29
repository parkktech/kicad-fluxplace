"""`fluxplace move-part BOARD --part REF=X,Y[,ANGLE[,F|B]]`: single parts to a named place, by hand (docs/commands/move-part.md).

The place is asked before anything is written: legality (outline, courtyards, holes, keep-outs), the distance rules of the constraints and the
copper of other nets under the new pads. What was wrong before may stay so, nothing new may be. Tracks do not follow: take them off first with
`unlay`, or lay the ends anew after the move.

`--places-of START` brings the input of a route to the places of the board the route goes on from: every part that stands elsewhere there moves,
and is judged against the copper of START. Copper of the input that START no longer has goes where it lies under a moved pad."""
import math
import os
import re
import shutil


def _wish(text):
    m = re.fullmatch(r"([^=]+)=(-?[\d.]+),(-?[\d.]+)(?:,(-?[\d.]+)(?:,([FB]))?)?", text.strip())
    if not m:
        raise SystemExit(f"move-part: --part {text!r}: write REF=X,Y or REF=X,Y,ANGLE or REF=X,Y,ANGLE,SIDE in mm and degrees, SIDE F or B")
    return m[1], float(m[2]), float(m[3]), None if m[4] is None else float(m[4]), m[5]


def _hits(B, refs, clr):
    """{(part.pad, net of the track or via, layer): {(kind, index in file order)}}: tracks and vias of other nets nearer than `clr` to a pad of `refs`."""
    from . import geom as GM
    out = {}
    ways = [(s["net"], [tuple(p) for p in (s["a"], s["mid"], s["b"]) if p], s["w"] / 2, {s["layer"]}, ("track", i)) for i, s in enumerate(B["segs"])]
    ways += [(v["net"], [(v["x"], v["y"])], v["d"] / 2, None, ("via", i)) for i, v in enumerate(B["vias"])]          # None: all layers
    for q in (q for ref in refs for q in B["parts"][ref]["pads"] if not q.get("np")):
        pad = GM.pad_shape(q)
        for net, pts, r, on, what in ways:
            f = r + clr
            if net == q["net"] or on and not on & q["layers"] or min(p[0] for p in pts) > q["x"] + q["ex"] + f or max(p[0] for p in pts) < q["x"] - q["ex"] - f \
                    or min(p[1] for p in pts) > q["y"] + q["ey"] + f or max(p[1] for p in pts) < q["y"] - q["ey"] - f:
                continue
            if GM.shape_gap((pts, r), pad) < clr - 1e-3:
                out.setdefault((f"{q['ref']}.{q['num']}", net, next(iter(on & q["layers"])) if on else "all layers"), set()).add(what)
    return out


def places_of(board, start):
    """Wishes for every part that is free to move on `board` and stands elsewhere on `start`."""
    from . import routediag as RD
    P, W = RD.load(board)["parts"], RD.load(start)["parts"]
    at = lambda p: (round(p["pos"][0], 3), round(p["pos"][1], 3), round(p["angle"] % 360, 2) % 360, p["side"])
    return [(r, *W[r]["pos"], W[r]["angle"], W[r]["side"][0]) for r in sorted(P) if r in W and not P[r].get("locked") and at(P[r]) != at(W[r])]


def move(board, wishes, out, cons=None, spec=None, start=None):
    """`wishes`: [(ref, x, y, angle or None, side or None)]. `start`: the routed board whose copper counts instead of the input's. Writes `out`; -> (moves, [what is wrong now and was not before]); with faults nothing is written."""
    from . import boardwrite as BW, flip as FL, legality as LGL, routediag as RD, stretch as ST
    if os.path.abspath(board) == os.path.abspath(out):
        raise SystemExit("move-part never overwrites its input: give another --out")
    with open(board, errors="surrogateescape") as fh:
        text = fh.read()
    B = RD.load(board)
    P, moves, over = B["parts"], {}, []
    for ref, x, y, a, side in wishes:
        if ref not in P:
            raise SystemExit(f"move-part: no part {ref} on this board")
        if P[ref].get("locked"):
            raise SystemExit(f"move-part: {ref} is locked")
        moves[ref] = (x, y, P[ref]["angle"] if a is None else a)
        if side and P[ref]["side"] != side + ".Cu":
            over.append(ref)
    owned = ST._owned(B, cons, spec)
    was = ST._broken(B, cons, spec, owned)
    issues = {r: set(LGL.Legal(B, cons).part_issues(r)) for r in moves}
    tmp = os.path.splitext(out)[0] + ".tmp.kicad_pcb"
    try:
        if over:                                                            # turned over where it stands, then moved
            wrong = FL.verify(B, tmp, over, FL.flip_file(board, tmp, over))
            if wrong:
                raise SystemExit("move-part: the part did not turn over cleanly: " + "; ".join(wrong[:4]))
            with open(tmp, errors="surrogateescape") as fh:
                text = fh.read()
        new, done = BW.apply_moves(text, moves)
        with open(tmp, "w", errors="surrogateescape") as fh:
            fh.write(new)
        N = RD.load(tmp)
        legal = LGL.Legal(N, cons)
        bad = [f"{r}: {k} {d}" for r in moves for k, d in sorted(set(legal.part_issues(r)) - issues[r])]
        bad += [f"{k[0]} {k[1]}: {v[0]:.2f} mm" for k, v in sorted(ST._broken(N, cons, spec, owned).items())
                if (k not in was or v[0] > was[k][0] + 1e-3) and v[1] & set(moves) and not any(k[1] in b for b in bad)]
        clr = float(B.get("clearance") or 0.0)
        old, now = _hits(B, moves, clr), _hits(N, moves, clr)
        new_hits = set(now) - set(old)
        if start:                                                           # what is under the pads there counts; the rest is an earlier state
            real = set(_hits(dict(RD.load(start), parts=N["parts"]), moves, clr))
            stale = [w for k in new_hits - real for w in now[k]]
            new_hits = real - set(old)
            if stale and not bad and not new_hits:
                with open(tmp, errors="surrogateescape") as fh:
                    text = fh.read()
                with open(tmp, "w", errors="surrogateescape") as fh:
                    fh.write(BW.strip_indexed(text, {i for k, i in stale if k == "track"}, {i for k, i in stale if k == "via"}))
        bad += [f"{p} on copper of {n or 'no net'} on {l}" for p, n, l in sorted(new_hits)]
        if not bad:
            os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {r: {"from": P[r]["pos"], "to": moves[r][:2], "mm": math.dist(P[r]["pos"], moves[r][:2])} for r in done}, bad


def cmd_move_part(a):
    from . import plancli as PC
    cons, spec = PC._ctx(a)
    if bool(a.part) == bool(a.places_of):
        raise SystemExit("move-part: give --part or --places-of, one of them")
    wishes = places_of(a.board, a.places_of) if a.places_of else [_wish(w) for w in a.part]
    r, bad = move(a.board, wishes, a.out, cons, spec, a.places_of)
    if bad:
        print(f"move-part: REFUSED (exit 1) - {len(bad)} new fault(s): " + "; ".join(bad[:12]))
        raise SystemExit(1)
    s, d = os.path.splitext(a.board)[0], os.path.splitext(a.out)[0]
    for ext in (".kicad_pro", ".kicad_dru"):
        if os.path.exists(s + ext) and s != d:
            shutil.copy(s + ext, d + ext)
    print("move-part: OK (exit 0) - " + (", ".join(f"{k} {v['mm']:.2f} mm" for k, v in r.items()) or "every part stands there already") + f"; {a.out}")


def add_parser(sub):
    p = sub.add_parser("move-part", help="move parts by hand")
    p.add_argument("board")
    p.add_argument("--part", action="append", metavar="REF=X,Y[,ANGLE[,F|B]]", help="repeat for parts that trade places")
    p.add_argument("--places-of", metavar="START", help="move every part to its place on START, the routed board the next route goes on from")
    p.add_argument("--constraints", default=None)
    p.add_argument("--spec", default=None)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_move_part)
