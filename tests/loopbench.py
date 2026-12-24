"""loopbench: the repair loop on synthetic boards from small to large; one line per board.

  /usr/bin/python3 tests/loopbench.py FOLDER [SECONDS] [NX,NY ...]

The boards are the supply grids of test_autoroute (NX x NY parts).  The electrical checks are left out when signoff is not
in the tree (the command itself would end NOT_CHECKED and say so); KiCad judges the end."""
import json
import os
import pathlib
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import test_autoroute as TA
from fluxplace import loop as L, looppieces as LP

SIZES = ((5, 4), (10, 6), (15, 10), (20, 15), (30, 20))


def pieces(c, files, origin, budget):
    p = LP.today(c, files, origin, budget)
    return p._replace(checks=[k for k in p.checks if k.name != "signoff"])


def one(folder, nx, ny, seconds):
    d = pathlib.Path(folder) / f"g{nx}x{ny}"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    board = TA.supplies(d, seed=1, nx=nx, ny=ny)
    c = TA.cons(("In1.Cu", "In2.Cu"), seconds=max(20, nx * ny // 4))
    c["flow"]["loop"] = {"enable": True, "seconds": seconds, "threads": 4, "seed": 1}
    log, t = [], time.monotonic()
    code = LP.command(board, str(d / "out.kicad_pcb"), c, pieces=pieces, log=log.append)
    wall = time.monotonic() - t
    (d / "log.txt").write_text("\n".join(log))
    rec = json.load(open(d / "out.route.json"))["loop"]
    kicad = TA.violations(str(d / "out.kicad_pcb"))
    rows = [h for h in rec["history"] if h["target"] != "-"]
    first = rec["history"][0] if rec["history"] else None
    print(f"{nx * ny:4d} parts  {rec['state']:11s} exit {code}  rounds {rec['rounds']:3d} (kept {sum(h['kept'] for h in rows)})  "
          f"wall {wall:6.1f} s  hard at start {first['hard'] if first else '-'}  left {sum(f['hard'] for f in rec['left'])}  "
          f"escapes {len(rec['escapes'])}  kicad {kicad}", flush=True)


if __name__ == "__main__":
    secs = float(sys.argv[2]) if len(sys.argv) > 2 else 120
    sizes = [tuple(int(v) for v in s.split(",")) for s in sys.argv[3:]] or SIZES
    for nx, ny in sizes:
        one(sys.argv[1], nx, ny, secs)
