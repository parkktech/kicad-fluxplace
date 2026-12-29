"""`fluxplace free-pins`: on a routed board the pins that cannot leave their side get a via (docs/commands/free-pins.md).

An open connection is often one pin without a via, shut in by tracks and small parts, while its other end is far away.  The router asks
for the whole way at once and gives the net up.  Here only the first step is asked for: every such pin is a net of its own that has to
reach another layer.  The engine of coplace.py lays that, takes out and lays again what is in the way, and moves small parts where that
is not enough.  The board is cut into tiles that are solved side by side; the next round cuts elsewhere.

What makes the tiles fit together: they stand apart, and each keeps every net it lays again as whole as it was, whatever the net does
outside.  A net may be laid again in several of them: held to one, the copper and most small parts beside a shut-in pin could not give
way.  The whole board is looked at after each round, and what did not fit goes back."""
import collections
import functools
import json
import math
import os
import shutil
import tempfile

from . import coplace as CP, firmways as FW, procs, scoperoute as SR

TILE_MM = 12.0             # small: a tile asks for a few pins at a time and ends by itself, a large one ran into its time limit
APART_MM = 1.2             # between two tiles
CUTS = 4                   # passes of `cut`
BENDS = 4                  # so many nets may pass where `bend` sets a via
ROOM_MM = 2.0              # what `bend` may lay again: this far round the new stub and via
TRIES = 4                  # of `bend` for one group: two places, each with ROOM_MM and with twice that
BEND_SECS = 15
SHIFT = ((0.0, 0.0), (0.5, 0.5), (0.5, 0.0), (0.0, 0.5))          # where a round cuts, in tiles
_JOB = {}                  # what the workers read: set before they are started


def _joined(sc, items):
    """What hangs together among the pads, tracks and vias of one net, as KiCad sees it: an end or the middle of the one lies in the
    other.  Not asked from KiCad's connectivity, which goes through the whole board for every item."""
    import pcbnew
    at = []
    for x in items:
        box = x.GetBoundingBox()
        ends = [x.GetStart(), x.GetEnd()] if x.Type() in (pcbnew.PCB_TRACE_T, pcbnew.PCB_ARC_T) else [x.GetPosition()]
        at.append((sum(1 << k for k, i in enumerate(sc.ids) if x.IsOnLayer(i)), ends, (box.GetLeft(), box.GetTop(), box.GetRight(), box.GetBottom())))
    up = list(range(len(items)))

    def top(i):
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i
    for i, (la, ea, a) in enumerate(at):
        for j in range(i):
            lb, eb, b = at[j]
            if not la & lb or a[0] > b[2] or b[0] > a[2] or a[1] > b[3] or b[1] > a[3] or top(i) == top(j):
                continue
            if any(items[j].HitTest(p) for p in ea) or any(items[i].HitTest(p) for p in eb):
                up[top(i)] = top(j)
    got = collections.defaultdict(list)
    for i in range(len(items)):
        got[top(i)].append(i)
    return [(g, {k for i in g for k in range(len(sc.ids)) if at[i][0] >> k & 1}) for g in got.values()]


def groups(sc):
    """({net: number of its separate groups}, [group that cannot leave its side]) of the nets that may be laid.  A group is what hangs
    together by copper; it is shut in when it has copper on one outer layer only and the net has another group."""
    mm, pads = sc.pcb.ToMM, collections.defaultdict(list)
    for f in sc.b.GetFootprints():
        for p in f.Pads():
            n = p.GetNetname()
            if n in sc.word and n not in sc.kept and p.IsOnCopperLayer():
                pads[n].append((f.GetReference(), p))
    count, shut = {}, []
    for n, ps in sorted(pads.items()):
        if len(ps) < 2:
            continue
        ts = list(sc.tracks.get(n, ()))
        all_ = [(g, on) for g, on in _joined(sc, [p for _, p in ps] + [t for _, t in ts]) if min(g) < len(ps)]
        count[n] = len(all_)
        for g, on in all_ if len(all_) > 1 else ():
            if len(on) != 1 or not on & {0, len(sc.ids) - 1}:
                continue
            own = [ps[i] for i in g if i < len(ps)]
            at = [(mm(p.GetPosition().x), mm(p.GetPosition().y)) for _, p in own]
            shut.append({"net": n, "side": min(on), "pins": sorted(f"{r}.{p.GetNumber()}" for r, p in own), "at": at,
                         "pads": {(r.replace(" ", "_") or "?", (p.GetNumber() or "_").replace(" ", "_"), f"{x:.4f}", f"{y:.4f}") for (r, p), (x, y) in zip(own, at)},
                         "items": {ts[i - len(ps)][0] for i in g if i >= len(ps)}})
    return count, shut


def _to(sc, side):
    """The layer a shut-in group has to reach: an inner plane if there is one (nothing else ends there), else the other side."""
    kinds = [w[2] for w in sc.rows if w[0] == "LAYER"]
    plane = [k for k, kind in enumerate(kinds) if kind != "S"]
    return plane[0] if plane else len(kinds) - 1 - side


def tiles(sc, shut, size, k):
    """[(box, [group])] of round `k`: the tiles that have a group wholly inside."""
    loops = [[float(v) for v in w[2:]] for w in sc.rows if w[0] == "LOOP"]
    xs, ys = [v for lp in loops for v in lp[0::2]], [v for lp in loops for v in lp[1::2]]
    dx, dy = SHIFT[k % len(SHIFT)]
    x0, y0, got = min(xs) - dx * size, min(ys) - dy * size, collections.defaultdict(list)
    for g in shut:
        cell = math.floor((g["at"][0][0] - x0) / size), math.floor((g["at"][0][1] - y0) / size)
        box = (x0 + cell[0] * size + APART_MM / 2, y0 + cell[1] * size + APART_MM / 2, x0 + (cell[0] + 1) * size - APART_MM / 2, y0 + (cell[1] + 1) * size - APART_MM / 2)
        if SR.within(box, g["at"]):
            got[box].append(g)
    return sorted(got.items())


def back(took, bad, more):
    """Which solutions of a round go back: every one that moved a part of `bad` (a rule of the placement), and for a net of `more` (it
    came apart) one of those that laid it again, the one that freed the fewest pins.  Each tile alone keeps a net whole; two that lay
    the same net again can take it apart only where it runs in a loop through both, so nearly always one of them may stay."""
    out = [r for r in took if {r["refs"][m["part"]] for m in r["moved"]} & bad]
    left = [(CP._touched_rows(r["rows"], r), r) for r in took if r not in out]
    for n in sorted(more):
        did = [r for nets, r in left if n in nets and r not in out]
        if did:
            out.append(min(did, key=lambda r: (len(r["out"]), r["i"])))
    return out


def _solve(i):
    j = _JOB
    sc, (box, gs) = j["sc"], j["tiles"][i]
    leave = [dict(g, word=f"@OUT{k}", to=_to(sc, g["side"])) for k, g in enumerate(gs)]
    win = CP.window(sc, box, [], None, j["still"], j["steps"] > 0, sc.rule[0], (), leave)
    if win.get("refuse"):
        return {"i": i, "refuse": win["refuse"]}
    txt, sol = (os.path.join(j["work"], f"tile{i}.{e}") for e in ("txt", "sol"))
    with open(txt, "w") as f:
        f.write(win["text"])
    rep = CP.solve(txt, sol, steps=j["steps"], secs=j["secs"], pops=2_000_000_000, seed=j["seed"], log=txt[:-3] + "log")
    if "skipped" in rep:
        return {"i": i, "skipped": rep["skipped"]}
    with open(sol) as f:
        rows = f.read()
    out = [sorted(g["pins"]) for g, w in zip(gs, leave) if rep["nets"].get(w["word"], {"open": (1, 1)})["open"][1] == 0]
    return {"i": i, "rows": rows, "names": win["names"], "refs": win["refs"], "idx": win["idx"], "moved": rep["moved"], "out": out, "asked": len(gs), "cut": "cut none" not in rep["log"]}


def _work(sc, todo, still, work, steps, secs, seed, threads):
    _JOB.update(sc=sc, tiles=todo, still=still, work=work, steps=steps, secs=secs, seed=seed)
    sc.placing()                                                       # the model is built once, before the workers part
    n = min(threads, len(todo))
    order = sorted(range(len(todo)), key=lambda i: -len(todo[i][1]))
    if n < 2:
        return [_solve(i) for i in order]
    with procs.pool(n) as p:
        return list(p.imap_unordered(_solve, order, 1))


def _join(got, path):
    """One solution of all tiles -> (the `win` of coplace.apply)."""
    win = {"names": {}, "refs": {}, "idx": {}}
    with open(path, "w") as f:
        for r in got:
            for ln in r["rows"].splitlines():
                w = ln.split(" ")
                if w[0] in ("SEG", "VIA") and w[1][:1] == "@":
                    w[1] = f"{w[1]}.{r['i']}"
                f.write(" ".join(w) + "\n")
            win["names"].update({(f"{k}.{r['i']}" if k[:1] == "@" else k): v for k, v in r["names"].items()})
            win["refs"].update(r["refs"])
            win["idx"].update(r["idx"])
    return win


def _bend(i):
    """One outlet of `FW.apart` on the board that has all of them: the nets it cut are laid round it. -> a solution for _join, or None."""
    j = _JOB
    sc, o = j["sc"], j["tiles"][i]
    if not o["cut"]:
        return {"i": i, "rows": "", "names": {}, "refs": {}, "idx": {}, "moved": [], "out": [o["g"]["pins"]]}
    win = CP.window(sc, o["box"], o["cut"], None, (), False, sc.rule[0], (o["g"]["net"],))
    if win.get("refuse"):
        return None
    txt, sol = (os.path.join(j["work"], f"bend{i}.{e}") for e in ("txt", "sol"))
    with open(txt, "w") as f:
        f.write(win["text"])
    rep = CP.solve(txt, sol, steps=0, secs=j["secs"], seed=j["seed"], log=txt[:-3] + "log")
    if "skipped" in rep:
        return None
    if any(rep["result"][k] > rep["start"][k] for k in ("clash", "short")) or any(rep["nets"].get(sc.word[n], {"open": (0, 99)})["open"][1] >= j["count"][n] for n in o["cut"]):
        return None
    with open(sol) as f:
        return {"i": i, "rows": f.read(), "names": win["names"], "refs": win["refs"], "idx": win["idx"], "moved": [], "out": [o["g"]["pins"]]}


def worn_out(passes):
    """The last two passes of `bend`, each (groups shut in, tried, freed), freed one pin at most and had a place to try for few of the groups: on a
    large board each pass costs a minute, however few it tries."""
    return len(passes) > 1 and all(freed < 2 and tried * 10 < shut for shut, tried, freed in passes[-2:])


def bend(cur, sc, work, most, secs, seed, threads, log):
    """A via for each pin that is still shut in, and the tracks that pass there (at most `most` nets) laid round it at once; where they do
    not all find a way, everything stays as it was. -> (board, scene, {nets laid again}).  A pass takes outlets that do not touch each other."""
    tried, nets, k, passes = {}, set(), 0, []
    write = lambda src, sols, name: (CP.apply(src, os.path.join(work, "all.sol"), os.path.join(work, name), _join(sols, os.path.join(work, "all.sol")), False), os.path.join(work, name))[1]      # noqa: E731
    while not sc.refuse:
        count, shut = groups(sc)
        for g in shut:                                                     # a place that failed is asked once more with twice the room
            was = tried.get(tuple(g["pins"]), [])
            g.update(tries=len(was), room=ROOM_MM * (1 + len(was) % 2), **{"not": was[:len(was) // 2 * 2]})
        todo = FW.apart(sc, [g for g in shut if g["tries"] < TRIES], most, threads)
        if not todo:
            break
        k += 1
        first = lambda ks: [dict(o["win"], i=i, rows=o["rows"]) for i, o in enumerate(todo) if i in ks]                          # noqa: E731
        base = write(cur, first(range(len(todo))), f"bend{k}a.kicad_pcb")
        _JOB.update(sc=sc.again(base), tiles=todo, work=work, secs=secs, seed=seed, count=count)
        n = min(threads, len(todo))
        if n < 2:
            got = [_bend(i) for i in range(len(todo))]
        else:
            with procs.pool(n) as p:
                got = p.map(_bend, range(len(todo)), 1)
        got = {r["i"]: r for r in got if r}
        while got:
            nxt = write(write(cur, first(got), f"bend{k}b.kicad_pcb"), list(got.values()), f"bend{k}.kicad_pcb")
            new = sc.again(nxt)
            now, _ = groups(new)
            more = {n for n, c in now.items() if c > count.get(n, c)}
            wrong = [i for i, r in got.items() if more & (set(todo[i]["cut"]) | CP._touched_rows(r["rows"], r) | {todo[i]["g"]["net"]})]
            if not more:
                break
            for i in wrong or list(got):
                del got[i]
        for i, o in enumerate(todo):
            tried.setdefault(tuple(o["g"]["pins"]), []).append(o["via"])
            if i in got:
                nets |= set(o["cut"])
        log(f"free-pins: bend {k}: {len(shut)} groups shut in, {len(todo)} tried, {len(got)} got a via with the tracks laid round it")
        if got:
            cur, sc = nxt, new
        passes.append((len(shut), len(todo), len(got)))
        if worn_out(passes):
            break
    return cur, sc, nets


def run(board, cons, out, spec=None, rounds=3, tile=TILE_MM, steps=200, secs=60, threads=None, seed=1, work=None, log=functools.partial(print, flush=True), cut=0, bends=BENDS):
    """-> {"before", "after": shut-in groups, "moved": {part: (from, to)}, "open": (before, after) without the nets that have areas, "left": [pins],
    "cut": [nets that lost a piece to `cut`: firmways.py], "bent": [nets laid round a new via by `bend`]}."""
    cons, keep = cons or {}, work is not None
    work = work or tempfile.mkdtemp(prefix="free-pins-")
    threads = threads or max(1, (os.cpu_count() or 2) - 4)
    cur, moved, still, idle = board, {}, set(), 0
    try:
        sc = CP.Scene(cur, cons, work, spec)
        if sc.refuse:
            raise SystemExit("free-pins: REFUSED - " + sc.refuse)
        count, shut = groups(sc)
        first = (len(shut), sum(c - 1 for c in count.values()))
        full = any(z.IsFilled() for z in sc.b.Zones())                     # the router writes its areas unfilled: then they stay so
        origins = {r: (sc.pcb.ToMM(f.GetPosition().x), sc.pcb.ToMM(f.GetPosition().y)) for r, f in sc.parts.items()}
        log(f"free-pins: {len(shut)} groups of pins cannot leave their side, {first[1]} connections open without the nets that have areas")
        for k in range(rounds):
            if sc.refuse:
                raise SystemExit("free-pins: REFUSED - " + sc.refuse)
            count, shut = groups(sc)
            sc.origins = origins
            todo = tiles(sc, shut, tile, k)
            if not todo:
                idle += 1
                if not shut or idle >= len(SHIFT):
                    break
                continue
            got = _work(sc, todo, still, work, steps, secs, seed + k, threads)
            if any("skipped" in r for r in got):
                raise SystemExit("free-pins: " + next(r["skipped"] for r in got if "skipped" in r))
            took = sorted((r for r in got if r.get("out")), key=lambda r: r["i"])
            while took:
                nxt = os.path.join(work, f"round{k}.kicad_pcb")
                CP.apply(cur, os.path.join(work, "all.sol"), nxt, _join(took, os.path.join(work, "all.sol")), False)
                refs = {r["refs"][m["part"]] for r in took for m in r["moved"]}
                bad = set().union(*(b for _, b in CP.guard(sc, nxt, refs))) if refs else set()
                new = CP.Scene(nxt, cons, work, spec)
                now, _ = groups(new)
                more = {n for n, c in now.items() if c > count.get(n, c)}
                wrong = back(took, bad, more)
                if not wrong:
                    break
                still |= bad
                log(f"free-pins: round {k + 1}: {len(wrong)} tiles go back ({len(bad)} parts broke a rule of the placement, {len(more)} nets lost a joint)")
                took = [r for r in took if r not in wrong]
            n = sum(len(r["out"]) for r in took)
            log(f"free-pins: round {k + 1}: {len(todo)} tiles, {sum(len(g) for _, g in todo)} groups asked, {n} freed, "
                f"{sum(len(r['moved']) for r in took)} parts moved, {sum(bool(r.get('cut')) for r in got)} tiles at the time limit")
            if took:
                for r in took:
                    for m in r["moved"]:
                        moved[r["refs"][m["part"]]] = True
                cur, sc, idle = nxt, new, 0
        bent = set()
        if bends and not sc.refuse:
            cur, sc, bent = bend(cur, sc, work, bends, min(secs, BEND_SECS), seed, threads, log)
        count, shut = groups(sc)
        best, at, lost = (len(shut), cur, sc, count, shut, set()), cur, set()
        for k in range(CUTS if cut else 0):                                # a pin that was joined by a cut track alone asks in the next pass
            if sc.refuse or not shut:
                break
            rows, win, got, nets = FW.plan(sc, shut, cut, threads=threads)
            if not got:
                break
            sol, nxt, asked, lost = os.path.join(work, "cut.sol"), os.path.join(work, f"cut{k}.kicad_pcb"), len(shut), lost | nets
            with open(sol, "w") as f:
                f.write("\n".join(rows) + "\n")
            CP.apply(at, sol, nxt, win, False)
            at, sc = nxt, CP.Scene(nxt, cons, work, spec)
            count, shut = groups(sc)
            log(f"free-pins: cut {k + 1}: {asked} groups asked, {len(got)} get a via, {len(nets)} nets are cut; {len(shut)} groups shut in now")
            if len(shut) < best[0]:
                best = (len(shut), at, sc, count, shut, lost)
        _, cur, sc, count, shut, gone = best
        if cur != board:
            from . import gaps as GP
            if full:
                none = os.path.join(work, "none.sol")
                open(none, "w").close()
                CP.apply(cur, none, out, _join([], none))
            else:
                shutil.copy(cur, out)
            GP._sidecars(board, out)
        mm = sc.pcb.ToMM
        at = {r: (round(mm(sc.parts[r].GetPosition().x), 3), round(mm(sc.parts[r].GetPosition().y), 3)) for r in moved}
        return {"before": first[0], "after": len(shut), "moved": {r: (origins[r], at[r]) for r in sorted(at)}, "open": (first[1], sum(c - 1 for c in count.values())),
                "left": sorted(p for g in shut for p in g["pins"]), "cut": sorted(gone), "bent": sorted(bent), "written": cur != board}
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)


def cmd_free_pins(a):
    from . import plancli as PC
    if os.path.abspath(a.out) == os.path.abspath(a.board):
        raise SystemExit("free-pins never overwrites its input: give another --out")
    cons, spec = PC._ctx(a)
    r = run(a.board, cons, a.out, spec, a.rounds, a.tile, a.steps, a.secs, a.threads, a.seed, cut=a.cut, bends=a.bend)
    if not r["written"]:
        print(f"free-pins: NOTHING (exit 1) - none of {r['before']} groups of pins could be freed; nothing written")
        raise SystemExit(1)
    with open(os.path.splitext(a.out)[0] + ".free-pins.json", "w") as f:
        json.dump(r, f, indent=1)
    print(f"free-pins: OK (exit 0) - groups of pins that cannot leave their side {r['before']} -> {r['after']}, {len(r['moved'])} parts moved, "
          f"open connections {r['open'][0]} -> {r['open'][1]}; go on with the router from {a.out}")


def add_parser(sub):
    p = sub.add_parser("free-pins", help="free pins")
    p.add_argument("board")
    p.add_argument("--constraints", default=None)
    p.add_argument("--spec", default=None)
    p.add_argument("--out", required=True)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--tile", type=float, default=TILE_MM, help="side of a tile, mm (12)")
    p.add_argument("--steps", type=int, default=200, help="part moves tried per tile; 0 = no part moves (200)")
    p.add_argument("--secs", type=float, default=60, help="time limit per tile (60)")
    p.add_argument("--threads", type=int, default=None)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--cut", type=int, default=0, metavar="N", help="then cut up to N nets for each pin that is still shut in; the router lays them again (0 = no)")
    p.add_argument("--bend", type=int, default=BENDS, metavar="N", help="set a via where up to N nets pass and lay those round it at once, or leave all as it was (4; 0 = no)")
    p.set_defaults(fn=cmd_free_pins)
