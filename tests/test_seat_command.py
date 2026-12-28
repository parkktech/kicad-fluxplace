"""`seat`: named parts to exact positions on a routed board; nothing else moves, loose copper goes, a new overlap is refused."""
import os
import subprocess
import sys

import pcbgen as g
from fluxplace import routediag as RD

CLI = os.path.join(os.path.dirname(__file__), "..", "cli.py")
CRT = (-1, -1, 1, 1)


def _seg(x0, y0, x1, y1, net):
    return f'(segment (start {x0} {y0}) (end {x1} {y1}) (width 0.2) (layer "F.Cu") (net "{net}"))\n'


def _board(tmp_path):
    b = "".join(g.fp(r, x, 40, [g.pad("1", 0, 0, n)], court=CRT) for r, x, n in (("U1", 20, "A"), ("U2", 40, "A"), ("U3", 60, "B")))
    b += _seg(20, 40, 40, 40, "A") + _seg(60, 40, 60, 60, "B") + _seg(5, 70, 15, 70, "C")
    return g.board(tmp_path, b)


def _run(board, out, *args):
    return subprocess.run([sys.executable, CLI, "seat", "--board", board, "--out", str(out), *args], capture_output=True, text=True)


def test_moves_only_the_named_part_and_drops_loose_copper(tmp_path):
    out = tmp_path / "o.kicad_pcb"
    r = _run(_board(tmp_path), out, "--at", "U2=40,20,90", "--strip-stale")
    assert r.returncode == 0, r.stdout + r.stderr
    P = RD.load(str(out))["parts"]
    assert P["U2"]["pos"] == (40, 20) and P["U2"]["angle"] == 90 and P["U1"]["pos"] == (20, 40) and P["U3"]["pos"] == (60, 40)
    left = "".join(l for l in out.read_text().splitlines() if "(segment" in l)
    assert '"A"' not in left and '"C"' in left                   # C was loose before: not this move's business


def test_overlap_and_unknown_part_are_refused(tmp_path):
    out = tmp_path / "o.kicad_pcb"
    r = _run(_board(tmp_path), out, "--at", "U2=60.5,40")
    assert r.returncode and "overlap" in r.stdout and not out.exists()
    assert _run(_board(tmp_path), out, "--at", "U2=60.5,40", "--force").returncode == 0
    assert "no such part" in _run(_board(tmp_path), out, "--at", "U9=1,1").stderr
