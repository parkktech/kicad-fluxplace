"""Chain of custody: which command made this board.  Placement and copper come from the flow, not from a script beside it.

Every fluxplace command that writes a board appends one row to <project>/.fluxplace/custody.jsonl: a digest of the placement, a digest of the
copper, the board it came from and the command.  Rows are chained (each holds the hash of the one before), so a row added or changed by
hand shows.  Before a command that builds on a board (`GATED`) its input is looked up.  When parts stand elsewhere, or copper differs,
from every recorded board, the command stops with exit 3, says what changed and names the fluxplace command that does that job.

A person who edited the board in KiCad says so in the constraints, once per edit:

    [flow.adopt]
    "<digest the message prints>" = "who and why"

An agent relays the message and waits; it never writes that table itself.  The first board of a project is its origin: recorded, not asked.
`[flow] custody = "warn"` prints and goes on, "off" records nothing.  This is a guard against drifting off the flow, not against forgery."""
import datetime
import hashlib
import json
import os

FILE = "custody.jsonl"
EXIT = 3
GATED = ("modules", "floorplan", "fanout", "pairs", "place", "plan-route", "route", "route-ready", "pipeline", "tune", "wl-refine", "relieve",
         "review", "fab", "deliver", "pcbway")
PLACE_WITH = ("parts are placed by `fluxplace floorplan` (blocks), `place --strategy routable`, `relieve`, `clusters --apply`, `anchor-check --apply`; "
              "a position you want goes into `[lock.at]` or `[[intent.near]]` of the constraints and the placer honours it")
ROUTE_WITH = ("copper is laid by `fluxplace pipeline` (pairs, route, close), `route`, `pairs`; single nets by `open-nets`, `window`, `probe`, `lay`, `shove` "
              "(docs/AI-FINISH.md)")


def enabled():
    if os.environ.get("FLUXPLACE_CUSTODY") == "1":
        return True
    return "PYTEST_CURRENT_TEST" not in os.environ and os.environ.get("FLUXPLACE_CUSTODY") != "0"


def mode(cons):
    m = str(((cons or {}).get("flow") or {}).get("custody", "stop")).lower()
    return m if m in ("stop", "warn", "off") else "stop"


def project(board):
    """the folder that holds `.fluxplace`: the nearest one upward that has it, else the git checkout, else the board's folder."""
    d = os.path.dirname(os.path.abspath(board))
    here, top = d, None
    while True:
        if os.path.isfile(os.path.join(d, ".fluxplace", FILE)):
            return d
        if top is None and os.path.exists(os.path.join(d, ".git")):
            top = d
        up = os.path.dirname(d)
        if up == d:
            return top or here
        d = up


def state(board):
    """{"parts": {ref: [x, y, angle, side]}, "copper": {item: count}, "netlist": digest} of a board file.  The netlist tells one board (or
    one version of it) from another: a repository holds several, each has an origin of its own, and a changed schematic is a new one."""
    from . import routediag as RD
    B = RD.load(board)
    parts = {r: [round(p["pos"][0], 3), round(p["pos"][1], 3), round(p["angle"] % 360, 2), p["side"]] for r, p in B["parts"].items()}
    cu = {}
    for s in B["segs"]:
        a, b = sorted(((round(s["a"][0], 3), round(s["a"][1], 3)), (round(s["b"][0], 3), round(s["b"][1], 3))))
        k = f"{s['net']}|{s['layer']}|{a[0]},{a[1]}|{b[0]},{b[1]}|{s['w']:g}" + (f"|arc {s['mid'][0]:.3f},{s['mid'][1]:.3f}" if s.get("mid") else "")
        cu[k] = cu.get(k, 0) + 1
    for v in B["vias"]:
        k = f"{v['net']}|via|{round(v['x'], 3)},{round(v['y'], 3)}|{v['d']:g}|{v['drill']:g}"
        cu[k] = cu.get(k, 0) + 1
    for z in B["zones"]:
        if not z.get("owner"):
            k = f"{z['net']}|zone|{','.join(sorted(z['layers']))}|{_d([[round(x, 3), round(y, 3)] for x, y in z['pts']])}"
            cu[k] = cu.get(k, 0) + 1
    nl = sorted(f"{q['ref']}.{q['num']}={q['net']}" for q in B["pads"])
    return {"parts": parts, "copper": cu, "netlist": _d(nl)}


def _d(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True).encode()).hexdigest()[:16]


def digests(st):
    return _d(st["parts"]), _d(st["copper"])


def _chain(prev, row):
    return _d([prev, {k: v for k, v in row.items() if k != "chain"}])


def rows(root):
    """(rows, first broken row number or None)"""
    out, bad, prev = [], None, ""
    try:
        with open(os.path.join(root, ".fluxplace", FILE)) as fh:
            for n, ln in enumerate(fh, 1):
                try:
                    r = json.loads(ln)
                except ValueError:
                    bad = bad or n
                    continue
                if r.get("chain") != _chain(prev, r):
                    bad = bad or n
                prev = r.get("chain", "")
                out.append(r)
    except OSError:
        pass
    return out, bad


def record(board, cmd, parent=None, root=None, note=None):
    """append the row of a board a command wrote; never raises (a board must not be lost over its record)."""
    import fcntl
    try:
        if not enabled() or not os.path.isfile(board):
            return None
        root = root or project(board)
        st = state(board)
        os.makedirs(os.path.join(root, ".fluxplace"), exist_ok=True)
        with open(os.path.join(root, ".fluxplace", FILE + ".lock"), "w") as lk:       # read and append are one step: parallel stages keep one chain
            fcntl.flock(lk, fcntl.LOCK_EX)
            return _append(board, cmd, parent, root, note, st)
    except Exception:                                        # noqa: BLE001
        return None


def _append(board, cmd, parent, root, note, st):
    p, c = digests(st)
    old, _ = rows(root)
    if old and (old[-1]["placement"], old[-1]["copper"], old[-1]["cmd"]) == (p, c, cmd):
        return old[-1]
    row = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "cmd": cmd, "board": os.path.relpath(os.path.abspath(board), root),
           "netlist": st["netlist"], "placement": p, "copper": c, "parent": parent, "segments": sum(st["copper"].values())}
    if note:
        row["note"] = note
    row["chain"] = _chain(old[-1].get("chain", "") if old else "", row)
    with open(os.path.join(root, ".fluxplace", FILE), "a") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def _last(old, root):
    """the newest board of these rows that still exists as recorded: (row, state) or None."""
    for r in reversed(old[-40:]):
        p = os.path.join(root, r["board"])
        if os.path.isfile(p):
            st = state(p)
            if digests(st) == (r["placement"], r["copper"]):
                return r, st
    return None


def check(board, cons, cmd):
    """None when the board is accounted for, else the message (str).  An unknown first board becomes the origin."""
    if not enabled() or mode(cons) == "off" or not (isinstance(board, str) and os.path.isfile(board)):
        return None
    root = project(board)
    old, broken = rows(root)
    st = state(board)
    p, c = digests(st)
    old = [r for r in old if r.get("netlist") == st["netlist"]]
    head = f"custody: row {broken} of .fluxplace/{FILE} was changed by hand.\n" if broken else ""
    if not old:
        record(board, "origin", root=root, note=f"first seen by {cmd}")
        return None
    adopted = ((cons or {}).get("flow") or {}).get("adopt") or {}
    key = _d([p, c])
    if key in adopted:
        record(board, "adopted", root=root, note=str(adopted[key]))
        return head or None
    ps, cs = {r["placement"] for r in old}, {r["copper"] for r in old}
    if (p, c) in {(r["placement"], r["copper"]) for r in old} or (p in ps and not st["copper"]):
        return head or None
    ref = _last(old, root)
    L = [f"custody: {os.path.basename(board)} was changed outside fluxplace; {cmd} will not build on it."]
    moved, cu = p not in ps, bool(st["copper"]) and c not in cs
    if ref:
        a, b = ref[1], st
        mv = sorted(r for r in b["parts"] if a["parts"].get(r) != b["parts"][r])
        add = sum(max(0, n - a["copper"].get(k, 0)) for k, n in b["copper"].items())
        gone = sum(max(0, n - b["copper"].get(k, 0)) for k, n in a["copper"].items())
        L.append(f"  against {ref[0]['board']} (made by {ref[0]['cmd']}): {len(mv)} part(s) stand elsewhere" + (f" ({', '.join(mv[:8])}{' ...' if len(mv) > 8 else ''})" if mv else "")
                 + f", copper {add} item(s) added, {gone} removed")
        moved, cu = bool(mv), bool(add or gone)
    if moved:
        L.append("  " + PLACE_WITH)
    if cu:
        L.append("  " + ROUTE_WITH)
    if ref:
        L.append(f"  go on from the recorded board: {os.path.join(root, ref[0]['board'])}")
    L.append("  agent: relay this and wait. A person who made the edit in KiCad accepts it in the constraints:\n"
             f"    [flow.adopt]\n    \"{key}\" = \"who and why\"")
    return head + "\n".join(L)


def gate(a):
    """called by the CLI before a command runs; stops it with exit 3 on a board nobody accounts for."""
    board = getattr(a, "board", None)
    if a.cmd not in GATED or not (isinstance(board, str) and board.endswith(".kicad_pcb")):
        return
    from . import constraints as C
    try:
        cons = C.load(a.constraints) if getattr(a, "constraints", None) else {}
    except Exception:                                        # noqa: BLE001 - the command itself reports a bad constraints file
        return
    msg = check(board, cons, a.cmd)
    if msg:
        print(msg, flush=True)
        if mode(cons) == "stop" and "was changed outside" in msg:
            raise SystemExit(EXIT)


def after(a):
    """called by the CLI after a command: the board it wrote, on record."""
    out, src = getattr(a, "out", None), getattr(a, "board", None)
    if a.cmd == "pipeline":
        return                                               # records every stage itself
    if isinstance(out, str) and out.endswith(".kicad_pcb") and os.path.isfile(out):
        record(out, a.cmd, parent=os.path.basename(src) if isinstance(src, str) else None)
    elif isinstance(src, str) and src.endswith(".kicad_pcb") and getattr(a, "_board_stat", None) and _stat(src) != a._board_stat:
        record(src, a.cmd, parent=os.path.basename(src))


def _stat(p):
    try:
        s = os.stat(p)
        return s.st_mtime_ns, s.st_size
    except OSError:
        return None


def before(a):
    b = getattr(a, "board", None)
    a._board_stat = _stat(b) if isinstance(b, str) else None
