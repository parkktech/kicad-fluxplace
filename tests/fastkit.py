"""What the tests of the native placer share: small synthetic boards, the engine run on them, and one engine build for a test session."""
import os
import random
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import fastplace as F, intent as IT, legality as LGL

needs_rust = pytest.mark.skipif(not (shutil.which("rustc") or os.path.exists(os.path.expanduser("~/.cargo/bin/rustc"))), reason="no Rust compiler")
needs_pcbnew = pytest.mark.skipif(not os.path.exists("/usr/bin/python3") or os.system("/usr/bin/python3 -c 'import pcbnew' 2>/dev/null") != 0, reason="no pcbnew")
FAST = {"enable": True, "seconds": 2, "starts": 4, "threads": 4, "seed": 5}


def chip(ref, x, y, n1, n2, **kw):
    return g.fp(ref, x, y, [g.pad("1", -0.5, 0, n1, 0.5, 0.5), g.pad("2", 0.5, 0, n2, 0.5, 0.5)], name="R_0402", court=(-0.95, -0.5, 0.95, 0.5), **kw)


def quad(ref, x, y, nets, **kw):
    n = (len(nets) + 1) // 2
    return g.ic(ref, x, y, nets, pitch=0.8, court=(-2.7, -0.4 * n - 0.3, 2.7, 0.4 * n + 0.3), **kw)


def circuit(chips=36, size=(50, 40), seed=1, locked=True):
    """Four 12-pin parts on a ring of signals, a series resistor in every signal, a capacitor per part, all thrown on a grid in random order."""
    rng = random.Random(seed)
    w, h = size
    pins = {u: ["VDD", "GND"] + [None] * 10 for u in range(4)}
    nets = []
    for k in range(chips - 4):
        a, b = k % 4, (k + 1) % 4
        if None not in pins[a] or None not in pins[b]:
            a, b = (k + 2) % 4, (k + 3) % 4
        if None not in pins[a] or None not in pins[b]:
            break
        pins[a][pins[a].index(None)], pins[b][pins[b].index(None)] = f"A{k}", f"B{k}"
        nets.append(k)
    spots = [(x, y) for y in range(3, h - 2, 4) for x in range(3, w - 2, 5)]
    rng.shuffle(spots)
    at = [(w * 0.25, h * 0.25), (w * 0.75, h * 0.75), (w * 0.75, h * 0.25), (w * 0.25, h * 0.75)]
    body = "".join(quad(f"U{u + 1}", *at[u], [n or "" for n in pins[u]], locked=locked and u == 0) for u in range(4))
    spots = [s for s in spots if all(abs(s[0] - x) > 4 or abs(s[1] - y) > 4 for x, y in at)]
    refs = [(f"C{u + 1}", "VDD", "GND") for u in range(4)] + [(f"R{k + 1}", f"A{k}", f"B{k}") for k in nets]
    extra = chips - len(refs)
    refs += [(f"R{100 + k}", f"A{k % len(nets)}", "GND") for k in range(extra)]
    return body + "".join(chip(r, *spots.pop(), a, b) for r, a, b in refs)


AREA = ('(zone (net "GND") (net_name "GND") (layer "F.Cu") (connect_pads{} (clearance 0.2)) (min_thickness 0.2) '
        '(fill (thermal_gap {}) (thermal_bridge_width 0.3)) (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20))))\n')
ROOM = {"flow": {"fastplace": dict(FAST, seconds=1)}}


def grid(mid, **kw):
    """Nine small parts side by side and courtyard to courtyard; the one in the middle carries the nets `mid`."""
    return "".join(chip(f"C{i}{j}", 10 + 1.9 * i, 5 + 1.0 * j, *(mid if (i, j) == (1, 1) else (f"S{i}{j}", f"T{i}{j}")), **kw) for i in range(3) for j in range(3))


def big(ref, x, y, net):
    return g.fp(ref, x, y, [g.pad("1", 0, 0, net, 2, 2), g.pad("2", 0, 3, "GND", 2, 2)], locked=True, court=(-1.3, -1.3, 1.3, 4.3))


def corridor(locked=False):
    """A supply from J1 to U2 straight across the board, and seven small parts that stand in a column across its way: each joins a pin
    of U3 above to a pin of U4 below, so the wiring alone has no reason to move them."""
    body = big("J1", 5, 15, "VBUS") + big("U2", 35, 15, "VBUS")
    body += quad("U3", 20, 4, [f"A{k}" for k in range(7)] + [""], locked=True) + quad("U4", 20, 26, [f"B{k}" for k in range(7)] + [""], locked=True)
    return body + "".join(chip(f"R{k}", 20, 12 + k, f"A{k}", f"B{k}", locked=locked) for k in range(7))


SUPPLY = dict(ROOM, power={"VBUS": {"current_a": 6, "source": "J1", "pour": True}}, dcdrop=[{"net": "VBUS", "from": "J1", "to": "U2", "current_a": 6}])


def cons_of(**kw):
    return dict({"flow": {"fastplace": dict(FAST, **kw.pop("fast", {}))}}, **kw)


def solved(B, cons, tmp_path, k=0):
    """The board model after the engine's result number `k` (the engine alone, no judge)."""
    text, refs = F.export(B, cons)
    sols, res = F.solve(text, refs, F.config(cons), str(tmp_path))
    return F.moved_board(B, F.poses(B, sols[k]["at"])), sols, res


def broken(B, cons):
    return {k: v for k, v in LGL.Legal(B, cons, ()).issues().items() if v}


def dist(B, a, b):
    return IT.link(B, a, b)[0]


def planned(B, cons, tmp_path, starts, text=None, tag="plan"):
    t, refs = F.export(B, cons, starts=[(k, 1.0, 0.0, 1.0) for k in starts])
    return F.solve(text(t) if text else t, refs, F.config(cons), str(tmp_path), tag=tag)[0]


def faults(s):
    p = s["plan"]
    return p["jammed"] + p["close"] + p["exact"] + 50 * p["open"]


@pytest.fixture(autouse=True)
def one_engine(monkeypatch, tmp_path_factory, _shared_cache_isolated):
    """Every test has a cache of its own (conftest), so the engine was built once per test: 13 s each on a loaded machine, more than
    the tests themselves.  Here it is built once for a session, in the session's own temporary folder; a test that names a cache
    still gets a build of its own (test_the_engine_is_built_where_the_cache_says)."""
    real, home = F.binary, str(tmp_path_factory.getbasetemp() / "engine")
    monkeypatch.setattr(F, "binary", lambda cache=None: real(cache or home))


def sheet(pads, laid, holes=(), bars=(), nets=None, plan=(0.2, 0.2, 0.5, 0.3, 0.25, 0.3), hole_gap=0.25, size=(20, 12)):
    """An engine input written by hand, for the exact check alone: every pad `(x, y, layers, net)` and hole `(x, y, radius)` is a
    locked part of its own, `laid` the traces as `(net, tap, [(layer, x, y), ...])`, `bars` the rule areas as
    `(tracks, vias, layers, [(x, y), ...])`, `nets` = {net: (width with clearance, class clearance)}, `plan` = track, clearance,
    via, drill, hole to hole, copper to edge.  The grid is one track and one clearance wide: cell middles at half a pitch plus whole ones."""
    f = lambda *v: " ".join(f"{x:.4f}" for x in v)                                                # noqa: E731
    part = lambda x, y: f"PART 1 0 {f(x, y, *(-0.5, -0.5, 0.5, 0.5) * 3)} 1 1"                      # noqa: E731
    out = [f"RULE {f(0.2, hole_gap, 0.3, 2, 0.1, 2.0, 0.35)}", f"OUTLINE {f(0, 0, *size)} 1"]
    for k in range(1 + max(q[3] for q in pads)):
        width, gap = (nets or {}).get(k) or (plan[0] + plan[1], 0)
        out.append(f"NET {f(1, width, -1, 1, gap)}")
    for i, (x, y, layers, net) in enumerate(pads):
        out += [part(x, y), f"PAD {i} {f(0, 0, 0.3, 0.3)} {layers} {net}"]
    for i, (x, y, r) in enumerate(holes, len(pads)):
        out += [part(x, y), f"HOLE {i} {f(0, 0, r, r)} 3 -1"]
    out.append(f"PLAN {f(*plan)}")
    out += [f"BAR {tracks} {vias} {layers} " + " ".join(f(*q) for q in pts) for tracks, vias, layers, pts in bars]
    out += [f"LAID {net} {tap} " + " ".join(f"{layer} {f(x, y)}" for layer, x, y in pts) for net, tap, pts in laid]
    return "\n".join(out) + "\n"


def checked(text, tmp_path, tag="check"):
    """What the exact check alone counts on the traces an engine input brings (`check=1`: no search, no plan) -> (faults, [(x, y)])."""
    src, out = tmp_path / f"{tag}.txt", tmp_path / f"{tag}.sol"
    src.write_text(text)
    run = subprocess.run([F.binary(), str(src), str(out), "check=1"], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and "result movable" in run.stdout, run.stdout + run.stderr
    rows = [ln.split() for ln in out.read_text().splitlines()]
    return next(int(r[5]) for r in rows if r[0] == "PLAN"), [(float(r[1]), float(r[2])) for r in rows if r[0] == "HOT"]
