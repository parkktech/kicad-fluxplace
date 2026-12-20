#!/usr/bin/env python3
"""Old against new placer on the same boards: same input, seed, iterations, router and router settings.

  tools/bench-placement.py --tree NAME=DIR [--tree NAME=DIR] --out DIR [--kinds procio,mixed] [--seeds 1,2,3] [--iters 6000]
                           [--board NAME=BOARD,CONSTRAINTS[,SPEC]] [--no-route] [--jobs 4]

Each tree's own cli.py runs `floorplan`.  Routing (lookahead.lean_krt, one judge for all trees) and every measurement are done by THIS
checkout.  Result: DIR/results.json, a table on stdout, and SVGs of every placement and routed copy.  The synthetic boards are
tests/benchboards.py; a private board is named with --board and stays where --out points."""
import shutil
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def timed(cmd, log, env=None, timeout=3600):
    """-> (return code, seconds, peak MB)"""
    t = time.time()
    with open(log, "w") as f:
        r = subprocess.run(["/usr/bin/time", "-f", "PEAK_KB %M"] + cmd, stdout=f, stderr=subprocess.STDOUT, env=env, timeout=timeout)
    m = re.findall(r"PEAK_KB (\d+)", open(log, errors="replace").read())
    return r.returncode, round(time.time() - t, 1), round(int(m[-1]) / 1024) if m else None


def measure(board, cons, spec):
    from fluxplace import floorplan2 as F, modules as MD, placereport as R, routediag as RD
    B = RD.load(board)
    P = F.Plan(B, cons, spec, MD.build(B, cons, spec, arrange=False), log=lambda *a, **k: None)
    m = R.placement(B, cons, spec, plan=P)
    m.pop("pinches", None)
    m["weighted_wl"] = round(P.cost_parts()["wl"], 1)
    m["twisted_pairs"] = len(m["twisted_pairs"])
    return m, B, P


def drc(board):
    out = board + ".drc.json"
    subprocess.run(["kicad-cli", "pcb", "drc", "--refill-zones", "--severity-error", "--format", "json", "-o", out, board], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    d = json.load(open(out))
    return len(d.get("violations", [])), len(d.get("unconnected_items", []))


def leave_rows(board, wd, cons_path):
    """`board` with its connector exits laid, as the route stage does."""
    from fluxplace.freshproc import in_fresh_process
    out = os.path.join(wd, "exits.kicad_pcb")
    pro = os.path.splitext(board)[0] + ".kicad_pro"
    if os.path.exists(pro):
        shutil.copyfile(pro, os.path.splitext(out)[0] + ".kicad_pro")
    return out if in_fresh_process("fluxplace.exits", "lay", board, out, cons_path)["laid"] else board


def finish(board, cons, spec):
    """`board` after trace-finish's redraw pass."""
    from fluxplace import netclass as NC, routediag as RD, tracesmooth as TS
    out = os.path.splitext(board)[0] + ".smooth.kicad_pcb"
    TS.smooth(board, out, NC.classify(RD.load(board), cons, spec), cons)
    return out


def one(a, job):
    from fluxplace import blockdef as BD, constraints as C, lookahead as LA, placereport as R, routediag as RD
    name, board, cons_path, spec_path, seed, tree, d = job
    wd = os.path.join(a.out, f"{name}.{tree}")
    os.makedirs(wd, exist_ok=True)
    cons, spec = C.load(cons_path), BD.load_spec(spec_path) if spec_path else None
    row = {"board": name, "tree": tree, "seed": seed}
    out = board
    if d != "-":                                                      # NAME=- : the input itself, unplaced baseline
        out = os.path.join(wd, "placed.kicad_pcb")
        env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        cmd = ["/usr/bin/python3", os.path.join(d, "cli.py"), "floorplan", board, "--constraints", cons_path, "--out", out, "--iters", str(a.iters), "--seed", str(seed)]
        rc, row["place_s"], row["peak_mb"] = timed(cmd + (["--spec", spec_path] if spec_path else []), os.path.join(wd, "place.log"), env)
        row["place_rc"] = rc
    if not os.path.exists(out):
        return dict(row, error="no placement")
    m, B, P = measure(out, cons, spec)
    row.update(m)
    R.svg(B, os.path.join(wd, "placed.svg"), cons, spec, plan=P, title=f"{name}: {tree}", copper=False)
    if a.route:
        rd = os.path.join(wd, "route")
        os.makedirs(rd, exist_ok=True)
        ns = SimpleNamespace(constraints=cons_path, spec=spec_path, track=None, clearance=None, router_py=a.router_py, router_dir=a.router_dir)
        t = time.time()
        steps = os.path.exists(os.path.join(d, "fluxplace", "exits.py"))         # what the tree's own route stage and trace-finish do round the router
        res = LA.lean_krt(ns, leave_rows(out, rd, cons_path) if steps and (cons.get("route") or {}).get("exits") is True else out, rd, a.route_min, extra=("--quick", str(a.quick)))
        if res and steps:
            res = finish(res, cons, spec)
        row["route_s"] = round(time.time() - t, 1)
        if res:
            Br = RD.load(res)
            from fluxplace import netclass as NC
            cls = NC.classify(Br, cons, spec)
            sig = {n for n in cls if cls[n]["class"] != "rail"}
            from fluxplace import routeconn as RC
            op = {n: v for n, v in RC.text_open(Br).items() if n in sig}
            q = R.routed(Br, cls, op)
            tot = sum(len(ps) - 1 for n, ps in NC.net_pads(Br).items() if n in sig)
            row.update({k: q[k] for k in ("open", "vias", "copper_mm", "bends", "detour", "n_long_detours")}, complete_pct=round(100 * (1 - q["open"] / max(1, tot)), 2))
            row["drc"], row["unconnected"] = drc(res)          # unconnected: KiCad's count, supplies included (this quick router call lays none)
            R.svg(Br, os.path.join(wd, "routed.svg"), cons, spec, cls, title=f"{name}: {tree}, routed")
        else:
            row["error"] = "router gave no board"
    json.dump(row, open(os.path.join(wd, "row.json"), "w"), indent=1)
    print(json.dumps(row), flush=True)
    return row


COLS = ("crossings", "ratsnest_mm", "weighted_wl", "aligned_pct", "short_lane_mm", "twisted_pairs", "place_s", "peak_mb", "open", "complete_pct", "drc", "unconnected", "vias", "copper_mm",
        "bends", "detour", "n_long_detours", "route_s")


def table(rows, trees):
    """mean per board kind and tree"""
    out = ["| board | tree | n | " + " | ".join(COLS) + " |", "|" + "---|" * (len(COLS) + 3)]
    kinds = sorted({re.sub(r"-\d+$", "", r["board"]) for r in rows})
    for k in kinds:
        for t in trees:
            v = [r for r in rows if re.sub(r"-\d+$", "", r["board"]) == k and r["tree"] == t]
            cell = []
            for c in COLS:
                x = [r[c] for r in v if r.get(c) is not None]
                cell.append(f"{sum(x) / len(x):.4g}" if x else "-")
            out.append(f"| {k} | {t} | {len(v)} | " + " | ".join(cell) + " |")
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tree", action="append", required=True)
    p.add_argument("--board", action="append", default=[])
    p.add_argument("--out", required=True)
    p.add_argument("--kinds", default="procio,powerbank,mixed,mech")
    p.add_argument("--seeds", default="1,2,3,4,5")
    p.add_argument("--iters", type=int, default=6000)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--no-route", dest="route", action="store_false")
    p.add_argument("--route-min", type=float, default=4.0)
    p.add_argument("--quick", type=int, default=0, help="the router's --quick level; 0 = the full router, as the route stage runs it")
    p.add_argument("--router-dir", default=os.environ.get("KRT_DIR"))
    p.add_argument("--router-py", default=os.environ.get("KRT_PY", sys.executable))
    a = p.parse_args()
    if a.route and not a.router_dir:
        sys.exit("bench-placement: --router-dir (or KRT_DIR) names the KiCadRoutingTools checkout; --no-route skips routing")
    import benchboards as BB
    a.out = os.path.abspath(a.out)
    trees = [t.split("=", 1) for t in a.tree]
    seeds = [int(s) for s in a.seeds.split(",")]
    jobs = []
    for k in [k for k in a.kinds.split(",") if k]:
        for s in seeds:
            b, c = BB.write(pathlib.Path(a.out) / "boards", k, s)
            jobs += [(f"{k}-{s}", b, c, None, s, n, d) for n, d in trees]
    for spec in a.board:
        n, v = spec.split("=", 1)
        v = [os.path.abspath(x) for x in v.split(",")] + [None]
        jobs += [(f"{n}-{s}", v[0], v[1], v[2], s, t, d) for s in seeds for t, d in trees]
    with ThreadPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(lambda j: one(a, j), jobs))
    json.dump(rows, open(os.path.join(a.out, "results.json"), "w"), indent=1)
    print(table(rows, [n for n, _ in trees]))


if __name__ == "__main__":
    main()
