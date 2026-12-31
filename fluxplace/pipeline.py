"""Staged pipeline with small file handoffs.

    fluxplace pipeline BOARD --constraints C --spec S --workdir W [--from STAGE] [--to STAGE] [--status]

Stages, in order:  floorplan-check -> anchor-check -> place -> route-ready ->
route (fanout + time-boxed route + stall loop) -> tune -> silk -> review.

Each stage reads ONLY the previous stage's board file and ``W/state.json`` (a
handoff under 2 KB: stage, verdict, scorecard numbers, paths, what to fix
next), writes its own outputs under ``W/<n>-<stage>/`` (board.kicad_pcb,
stage.log, result.json) and never needs conversation history, so each stage
can run in its own agent context.  A stage whose command does not exist in
this build reports ``na`` ("not available") and passes the board through; the
pipeline definition never fails because of it.
"""
import contextlib
import io
import json
from . import blockdef as BD, custody as CST, provenance as PV, stopgate as SG
import os
import re
import shutil
import sys
import time

from . import routeconn as RC
from . import kickoff as KO_

from . import blockdef as _BD
STAGES = ["ready", "floorplan-check", "anchor-check", "place", "route-ready", "critroute", "route", "close", "tune", "trace-finish", "silk", "review"]
# the constructive flow (docs/FLOW.md): modules -> floorplan -> fan-out (gate FANOUT_OK) -> plan-route (channels, WARN) -> route -> audit -> silk -> review
CONSTRUCTIVE = ["ready", "modules", "floorplan", "fanout", "pour-tie", "placetour", "lookahead", "pairs", "tune", "critroute", "plan-route", "route", "close", "trace-finish", "silk", "review"]
FLOWS = {"classic": STAGES, "constructive": CONSTRUCTIVE}
ALL_STAGES = list(dict.fromkeys(STAGES + CONSTRUCTIVE + ["relieve"]))
STATE_MAX = 2700   # router + engine records joined the stage entries
VERDICTS = ("pass", "warn", "fail", "blocked", "na", "skipped", "packets")   # warn: ran, its own gate line says FAIL, does not block


# ------------------------------------------------------------------ state
def state_path(work):
    return os.path.join(work, "state.json")


def load_state(work):
    try:
        with open(state_path(work)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _clip(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "~"


def save_state(work, st):
    """Write state.json, shrinking free text until it is under STATE_MAX bytes."""
    st["updated"] = int(time.time())
    for width in (110, 80, 60, 40):
        for k, v in st.get("stages", {}).items():
            v["line"] = _clip(v.get("line", ""), width)
        st["next"] = [_clip(x, width) for x in st.get("next", [])][:5]
        txt = json.dumps(st, separators=(",", ":"))
        if len(txt) <= STATE_MAX:
            break
    else:                                   # pathological paths: keep only what handoff needs
        for k, v in st.get("stages", {}).items():
            v.pop("board", None)
            (v.get("fr") or {}).pop("curve", None)
            v["line"] = _clip(v.get("line", ""), 24)
        st["next"] = st["next"][:2]
        txt = json.dumps(st, separators=(",", ":"))
    with open(state_path(work), "w") as fh:
        fh.write(txt)
    return txt


def format_status(st):
    """<= 15 lines."""
    if not st:
        return "pipeline: no state.json (run `fluxplace pipeline BOARD --workdir W ...`)"
    out = [f"pipeline {st.get('verdict', '?')} at {st.get('stage', '?')}  board {st.get('board', '?')}"]
    if st.get("not_ready"):
        out.append("  NOT READY: " + _clip(st["not_ready"], 120))
    for i, name in enumerate(FLOWS.get(st.get("flow", "classic"), STAGES), 1):
        s = st.get("stages", {}).get(name)
        out.append(f"  {i} {name:16s} {s['verdict'] if s else '-':8s} {s['line'] if s else ''}".rstrip())
    sc = st.get("scorecard")
    if sc:
        out.append("  scorecard " + " ".join(f"{k}={v}" for k, v in sc.items()))
    nx = st.get("next") or []
    if nx:
        out.append("  next: " + _clip(nx[0], 100) + (f"  (+{len(nx) - 1} more in state.json)" if len(nx) > 1 else ""))
    return "\n".join(out[:15])


# ------------------------------------------------------------------ helpers
def _unc_nets(path, conn=None):
    """Per-net open connections of `path`: kicad-cli after refill (opengate.unconnected_nets); in-process `conn` only when
    kicad-cli cannot read the file (synthetic fixtures)."""
    from . import opengate as OG
    try:
        return OG.unconnected_nets(path)
    except (RuntimeError, OSError, ValueError):
        return conn(path) if conn else {}


def _open_count(board, B, exact=None):
    """The open-connection count of a scorecard: kicad-cli after refill; when kicad-cli has no report (a board it cannot read,
    e.g. a synthetic test fixture) the in-process count, labelled approximate by the caller's `open_approx`."""
    from . import opengate as OG
    try:
        return OG.unconnected(board)
    except (RuntimeError, OSError, ValueError):
        if exact is not None:                   # B3a: the caller's flag; an approx count cannot pass a gated stage
            exact.append(False)
        return sum(RC.text_open(B).values())


def _scorecard(board, cons, spec, waivers=()):
    from . import routediag as RD, preroute as PR, opengate as OG
    B = RD.load(board)
    f, card = PR.run(B, cons, spec, waivers=list(waivers), plan=PR.use_plan(cons), collide=True, surface=PR.surface_pins(board), board_path=board)
    approx = []
    codes = {}
    for x in f:
        if x["level"] == "FAIL":
            codes[x["code"]] = codes.get(x["code"], 0) + 1
    sc = {"score": card.get("score"), "crossings": card.get("crossings"),
          "ratsnest_mm": card.get("weighted_ratsnest_mm"),
          "overflow": (card.get("congestion") or {}).get("overflow"),
          "fail": card.get("fail"),
          "open": _open_count(board, B, approx)}
    if approx:
        sc["open_approx"] = True
    sc = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in sc.items() if v is not None}
    return sc, f, codes


def _run_cli(argv, logpath):
    """Run a fluxplace command in-process; full output -> logpath. -> (rc, text)."""
    import cli
    buf = io.StringIO()
    rc = 0
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            cli.main(argv)
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        except Exception as e:                              # report, never crash the pipeline
            buf.write(f"\n{type(e).__name__}: {e}\n")
            rc = 99
    from . import quietlog
    text = quietlog.filter_text(buf.getvalue())
    with open(logpath, "a") as fh:
        fh.write("$ fluxplace " + " ".join(map(str, argv)) + "\n" + text + "\n")
    return rc, text


def _questions_result(rc, text, board):
    """exit code 3 from a stage = open questions: the pipeline stops, the agent relays them to the user."""
    if rc != 3:
        return None
    lines = [l for l in text.splitlines() if l.strip()]
    return {"verdict": "questions", "line": next((l for l in lines if "question" in l), lines[0] if lines else "questions open")[:160],
            "board": board, "next": lines[:40]}


def _copy(src, dst):
    """shutil.copy that tolerates src == dst (a stage re-run on its own output)."""
    if os.path.exists(dst) and os.path.samefile(src, dst):
        return
    shutil.copy(src, dst)


def _sidecar(src, dst):
    from . import routerules as _RR_
    if os.path.exists(dst) and os.path.exists(src) and os.path.samefile(src, dst):
        return
    s = os.path.splitext(src)[0] + ".kicad_pro"
    if os.path.exists(s):
        shutil.copy(s, os.path.splitext(dst)[0] + ".kicad_pro")
        _RR_.enforce_project(os.path.splitext(dst)[0] + ".kicad_pro")      # D71dz: hole_to_hole is an error on every stage board
    s = os.path.splitext(src)[0] + ".kicad_dru"            # the project's own DRC rules
    if os.path.exists(s):
        shutil.copy(s, os.path.splitext(dst)[0] + ".kicad_dru")
    pn = os.path.splitext(src)[0] + ".pins.json"           # pin-conflict decisions (pins.py) travel with the board: review reports them
    if os.path.exists(pn):
        shutil.copy(pn, os.path.splitext(dst)[0] + ".pins.json")
    m = os.path.splitext(src)[0] + ".fluxmap.json"        # the map (answers, pours, fan-out record) travels with the board
    if os.path.exists(m) and not os.path.exists(os.path.splitext(dst)[0] + ".fluxmap.json"):
        shutil.copy(m, os.path.splitext(dst)[0] + ".fluxmap.json")


def _stage_link(work, name, board):
    """Stable W/<stage>.kicad_pcb (relative symlink, copy if symlinks fail) to a stage's board, and the same for its
    .kicad_pro if present. Scripts read W/<stage>.kicad_pcb, never <n>-<stage>/, because stage numbers shift when stages
    are inserted."""
    pairs = [(board, os.path.join(work, f"{name}.kicad_pcb"))]
    pro = os.path.splitext(board)[0] + ".kicad_pro"
    if os.path.exists(pro):
        pairs.append((pro, os.path.join(work, f"{name}.kicad_pro")))
    for src, dst in pairs:
        src, dst = os.path.abspath(src), os.path.abspath(dst)
        if os.path.realpath(src) == os.path.realpath(dst):      # a stage re-run on its own stable link
            continue
        if os.path.lexists(dst):
            os.remove(dst)
        try:
            os.symlink(os.path.relpath(src, os.path.dirname(dst)), dst)
        except OSError:
            shutil.copy(src, dst)


def _last_line(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return lines[0] if lines else ""


def _subcommands():
    import cli
    ap = cli.build_parser()
    for a in ap._actions:
        if hasattr(a, "choices") and isinstance(a.choices, dict) and "analyze" in a.choices:
            return a.choices
    return {}


class Ctx:
    def __init__(self, a, work, board_in, state):
        self.a, self.work, self.board_in, self.state = a, work, board_in, state
        from . import constraints as C
        self.cons_path, self.spec_path = (os.path.abspath(x) if x else x for x in (a.constraints, a.spec))   # w84: close's rung children run in the work dir: a relative path is gone there
        from . import questions as QS
        self.answers = dict((state or {}).get("answers") or {})
        self.answers.update(QS.parse_answers(getattr(a, "answer", None)))
        self.assume = bool(getattr(a, "assume_defaults", False))
        if state is not None:
            state["answers"] = self.answers
        self.cons = C.load(a.constraints, getattr(a, "board", None))
        self.spec = BD.load_spec(a.spec) if a.spec else None

    def dir(self, n, name):
        d = os.path.join(self.work, f"{n}-{name}")
        os.makedirs(d, exist_ok=True)
        return d

    def cs(self):
        v = []
        if self.cons_path:
            v += ["--constraints", self.cons_path]
        if self.spec_path:
            v += ["--spec", self.spec_path]
        return v

    def qs(self):
        """question flags for the stages that can raise questions (fanout, modules, floorplan)."""
        v = []
        for k, x in sorted(self.answers.items()):
            v += ["--answer", f"{k}={x}"]
        return v + (["--assume-defaults"] if self.assume else [])


# ------------------------------------------------------------------ stages
def ready_line(text):
    """The verdict line of a `ready` report: the NOT READY / verdict line first (R077), never the placement-gap table title."""
    lines = text.splitlines()
    return (next((l for l in lines if l.startswith(("ready: NOT READY", "NOT READY", "ready: READY"))), None)
            or next((l for l in lines if l.startswith("ready:")), None) or _last_line(text))


def st_ready(c, n, board):
    """readiness gate (docs/commands/ready.md): parts, stackup-computed impedance geometry, rails, anchors, outline, floors."""
    if not c.spec_path:
        return {"verdict": "na", "line": "no --spec: readiness (parts, impedance geometry) not checked", "board": board}
    d = c.dir(n, "ready")
    argv = ["ready", c.spec_path, "--board", board] + (["--constraints", c.cons_path] if c.cons_path else []) + c.qs()
    argv += [] if getattr(c.a, "api", None) is not False else ["--no-api"]     # the parts gate checks stock: live unless --no-api
    argv += ["--allow-incomplete"] if getattr(c.a, "allow_incomplete", False) else []
    argv += ["--allow-undocumented"] if getattr(c.a, "allow_undocumented", False) else []
    rc, text = _run_cli(argv, os.path.join(d, "stage.log"))
    q = _questions_result(rc, text, board)
    if q:
        return q
    line = ready_line(text)
    if rc:
        return {"verdict": "blocked", "line": line, "board": board,
                "next": [l.strip()[2:] for l in text.splitlines() if l.startswith("  - ")][:5] + [os.path.join(d, "stage.log")]}
    und = next((l for l in text.splitlines() if "UNDOCUMENTED PARTS ALLOWED" in l), None)
    out = {"verdict": "pass", "line": next((l for l in text.splitlines() if l.startswith("NOT READY")), line), "board": board}
    try:                                    # the stage's own copy of the board + project carries the managed netclasses (never the user's file)
        from . import ready as RY_
        cp = os.path.join(d, "board.kicad_pcb")
        _copy(board, cp)
        _sidecar(board, cp)
        RY_.sync_netclasses(cp, c.cons, write=True)
        out["board"] = cp
    except Exception as e:                  # noqa: BLE001 - the report at ready stands; the board is the input
        out["line"] += f" (netclass write skipped: {type(e).__name__})"
    if und:
        out["undocumented"] = und.strip()
    try:                                    # T5: the stamp ready wrote beside the board travels with the run
        from . import kickoff as KO
        from . import reportdir as RD_
        sp = KO.stamp_path(RD_.redirect(c.a, os.path.splitext(board)[0]))
        if os.path.isfile(sp):
            shutil.copy2(sp, os.path.join(c.work, "kickoff.json"))
    except OSError:
        pass
    return out


def st_floorplan_check(c, n, board):
    d = c.dir(n, "floorplan-check")
    rc, text = _run_cli(["floorplan-check", board] + c.cs(), os.path.join(d, "stage.log"))
    return {"verdict": "pass" if rc == 0 else "fail", "line": _last_line(text), "board": board,
            "next": [] if rc == 0 else ["floorplan-check failed: see " + os.path.join(d, "stage.log")]}


def st_anchor_check(c, n, board):
    d = c.dir(n, "anchor-check")
    out = os.path.join(d, "board.kicad_pcb")
    rc, text = _run_cli(["anchor-check", board] + c.cs() + ["--apply", "--out", out],
                        os.path.join(d, "stage.log"))
    if rc != 0 or not os.path.exists(out):
        return {"verdict": "fail", "line": _last_line(text) or f"exit {rc}", "board": board,
                "next": ["anchor-check --apply failed: " + os.path.join(d, "stage.log")]}
    _sidecar(board, out)
    line = next((l.strip() for l in text.splitlines() if "--apply" in l), _last_line(text))
    return {"verdict": "pass", "line": line, "board": out}


def st_place(c, n, board):
    d = c.dir(n, "place")
    log = os.path.join(d, "stage.log")
    mid, out = os.path.join(d, "clusters.kicad_pcb"), os.path.join(d, "board.kicad_pcb")
    rc, text = _run_cli(["clusters", board] + c.cs() + ["--apply", "--out", mid], log)
    if rc != 0 or not os.path.exists(mid):
        return {"verdict": "fail", "line": "clusters --apply: " + (_last_line(text) or f"exit {rc}"),
                "board": board, "next": ["clusters failed: " + log]}
    _sidecar(board, mid)
    rc, text = _run_cli(["place", "--board", mid, "--strategy", "routable", "--out", out] + _engine(c) + c.cs(), log)
    if rc != 0 or not os.path.exists(out):
        return {"verdict": "fail", "line": "place routable: " + (_last_line(text) or f"exit {rc}"),
                "board": mid, "next": ["routable place refused/failed: " + log]}
    _sidecar(board, out)
    moved = next((l.strip() for l in text.splitlines() if l.startswith(("routable:", "cypress:"))), "placed")
    return dict({"verdict": "pass", "line": moved, "board": out, "engine": _engine_record(out)}, **_wl_record(out))


def _wl_record(board):
    """{"wl": before>after numbers} when the wire-length pass ran on the stage board (wlrefine.py; full record beside it)."""
    from . import wlrefine as WL
    p = os.path.splitext(board)[0] + ".wl-refine.json"
    try:
        return {"wl": WL.short(json.load(open(p)))} if os.path.exists(p) else {}
    except Exception:
        return {}


def _engine(c):
    """Placement engine hook (docs/CYPRESS.md): --engine, else `[placement] engine`; [] = the built-in placer."""
    from . import placer_cypress as PC
    e = PC.engine_of(c.cons, getattr(c.a, "engine", None))
    return ["--engine", e] if e != "builtin" else []


def _engine_record(board):
    from . import placer_cypress as PC
    r = PC.read_record(board)
    return f"{r.get('engine', 'builtin')} {r.get('version', '')}".strip() + (f"; {r['summary']}" if r.get("summary") else "")


def _engine_floorplan(c, d, board, out):
    """Constructive flow with an external engine: it places the board instead of `floorplan`. -> result or None
    (engine not selected, not installed, or it refused: the floorplan stage runs as usual)."""
    if not _engine(c):
        return None
    rc, text = _run_cli(["place", "--board", board, "--strategy", "routable", "--out", out] + _engine(c) + c.cs(),
                        os.path.join(d, "stage.log"))
    line = next((l.strip() for l in text.splitlines() if l.startswith("cypress:")), None)
    if rc != 0 or not line or not os.path.exists(out):
        return None
    _sidecar(board, out)
    return {"verdict": "pass", "line": line, "board": out, "engine": _engine_record(out)}


def _unmask(c, n, board):
    """the first copper stage of a run (fanout runs its own copy of this in fanout.run): the mask openings a [thermal.*] block re-cuts after
    routing leave the working board (thermal.strip_covered), so no router lays copper round a window that is made later; stages after the
    first find nothing to strip. -> the board to use."""
    from . import fanout as FO
    if c is None or not (c.cons or {}).get("thermal"):
        return board
    out = FO.strip_thermal_openings(board, c.cons, lambda m: print("pipeline: " + m.replace("fanout: ", "", 1), flush=True), wd=lambda: c.dir(n, "unmask"))
    return out


def st_route_ready(c, n, board):
    board = _unmask(c, n, board)
    d = c.dir(n, "route-ready")
    waive = []
    for w in c.a.waive or []:
        waive += ["--waive", w]
    rj = os.path.join(d, "route-ready.json")
    rc, text = _run_cli(["route-ready", board] + c.cs() + waive + ["--json", rj],
                        os.path.join(d, "stage.log"))
    sc, f, codes = _scorecard(board, c.cons, c.spec, c.a.waive or [])
    _collision_report(c, d, board)
    if rc == 0 and sc.get("open_approx"):                  # B3a: an approx measure cannot pass a gated stage
        return {"verdict": "pass" if c.a.force else "blocked", "board": board, "scorecard": sc,
                "line": "open count approximate (kicad-cli gave no report): gate cannot pass",
                "next": ["install/repair kicad-cli, or --force to pass on the in-process count"]}
    if rc == 0:
        return {"verdict": "pass", "line": f"gate passed, {sc.get('fail', 0)} FAIL", "board": board,
                "scorecard": sc}
    worst = [x for x in f if x["level"] == "FAIL"][:5]
    nxt = [f"{x['code']}: {x['msg']}" for x in worst]
    verdict = "pass" if c.a.force else "blocked"
    return {"verdict": verdict, "scorecard": sc, "board": board,
            "line": ("forced past " if c.a.force else "route-ready FAIL ") +
                    ", ".join(f"{k} {v}" for k, v in sorted(codes.items(), key=lambda kv: -kv[1])[:4]),
            "next": nxt + [f"full list: {rj}"]}


def route_layers(board, asked=None, cons=None):
    """The layers a router call may lay copper on, from the BOARD's own copper stack (ledger 2026-11-27: the pipeline default was
    one project's 6-layer signal set, so on a 4-layer board KRT laid a segment on In3.Cu, a layer the board does not have, whenever
    a net needed a layer change -- its own grade said routed, the net was open).  `asked` (--layers): kept, every name must be a
    copper layer of the board; None: preroute.layer_split's signal layers (`[preroute]`, the stackup's planes, else the pour test)."""
    from . import routediag as RD, preroute as PR
    B = RD.load(board)
    cu = list(B["copper"])
    if asked:
        bad = [l for l in asked if l not in cu]
        if bad:
            raise SystemExit(f"pipeline: --layers {' '.join(bad)}: not a copper layer of {os.path.basename(board)} "
                             f"(it has {' '.join(cu)}); omit --layers to route on the board's own signal layers")
        return [l for l in cu if l in asked]
    return list(PR.layer_split(B, cons)[0]) or cu


def _route_cmd(a, src, dst, only, power_nets=None, limited=False, max_ripup=3, R=None, rflags=(), pair=False, gap=None,
               dflags=()):
    """One py_router call. `R` (routerules.rules) and `rflags` (routerules.flags) carry the project's rules:
    fab-overrides floors, --same-net-pad-clearance (no vias in pads), grid step.  `pair`: the two nets are the legs of a
    differential pair and go to route_diff.py (coupled P and N); `dflags` = the rule flags that script accepts."""
    from . import adaptive
    from . import routerules as RR
    R = R or RR.rules_for(None, src, a)
    script = "route_diff.py" if pair else "route.py"
    cmd = [a.router_py, os.path.join(a.router_dir, "py_router", script), src,
           "--output", dst, "--keep-input-copper", "--layers", *a.layers,
           *RR.size_args(R), *adaptive.krt_extra(a.router_dir, script), *(dflags if pair else rflags)]
    if pair and gap:
        cmd += ["--diff-pair-gap", f"{gap:g}"]
    if limited:
        cmd += ["--max-ripup", str(max_ripup)]       # batches: limited rip-up; the leftovers pass uses the default
    from . import batchroute as BR
    if BR.has_fanout(src):
        cmd += ["--no-stub-layer-swap"]              # the router may not re-layer the locked fan-out stubs
    if power_nets and not pair:                      # D71cj: [power] rails route at their width (power.route_widths)
        from . import krtchain as KC
        pn = [n for n in only if n in power_nets]
        if pn:
            cmd += ["--power-nets", *[KC.glob_escape(n) for n in pn], "--power-nets-widths", *[f"{power_nets[n]:g}" for n in pn]]
    return cmd + ["--nets", *only]


def diff_named(p, n):
    """route_diff.py finds pairs by suffix only: _P/_N, -P/-N, P/N, +/-."""
    for a, b in (("_P", "_N"), ("-P", "-N"), ("P", "N"), ("+", "-")):
        for x, y in ((p, n), (n, p)):
            if x.endswith(a) and y == x[:-len(a)] + b:
                return True
    return False


def pair_gap(cons, p, board=None):
    """Gap P-N the constraints imply for pair `p` ([pairs.FAMILY] impedance_diff via PAIR_GEOM_BY_Z); None = the router's own default."""
    from . import constraints as C, zgeom as ZG
    best = None
    for fam, v in ((cons or {}).get("pairs") or {}).items():
        if p.startswith(fam) and "impedance_diff" in v and (best is None or len(fam) > best[0]):
            og = ZG.outer_geometry(cons, fam, board=board)             # from the actual stackup (pairs.geometry); constant = fallback
            best = (len(fam), og[1] if og else C.PAIR_GEOM_BY_Z.get(int(v["impedance_diff"]), C.PAIR_GEOM_BY_Z[100])[1])
    return best[1] if best else None


def _collision_report(c, d, board):
    """legality.collisions on `board` -> d/collisions.{txt,json}; waivers as the gate's. -> summary dict."""
    from . import routediag as RD, legality as LGL, review as R
    f = LGL.collisions(RD.load(board), c.cons)
    waivers = list(c.a.waive or []) + list(((c.cons or {}).get("review") or {}).get("waive", []))
    f = [x for x in f if not R._waived(x, waivers)]
    txt, js = os.path.join(d, "collisions.txt"), os.path.join(d, "collisions.json")
    with open(txt, "w") as fh:
        fh.write(LGL.format_collisions(f, board) + "\n")
    with open(js, "w") as fh:
        json.dump(f, fh, indent=1)
    bad = [x for x in f if x["level"] == "FAIL"]
    kinds = {}
    for x in bad:
        for k, v in x["kinds"].items():
            kinds[k] = kinds.get(k, 0) + v
    return {"fail": len(bad), "kinds": ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())), "txt": txt,
            "lines": [f"COLLISION {x['msg'][:150]}" for x in bad]}


def mask_openings(board_path):
    """Count of board-level polygon shapes on F.Mask/B.Mask (a mask opening drawn on the board) in a .kicad_pcb, read
    with pcbnew. 0 if the board cannot be read: the warning built from it is advisory, never a gate."""
    try:
        import pcbnew
        b = pcbnew.LoadBoard(board_path)
    except Exception:                                    # noqa: BLE001
        return 0
    if b is None:                                        # pcbnew returns None for a missing or unparsable file
        return 0
    layers = (pcbnew.F_Mask, pcbnew.B_Mask)
    return sum(1 for d in b.GetDrawings() if d.GetClass() == "PCB_SHAPE" and d.GetLayer() in layers
               and d.GetShape() == pcbnew.SHAPE_T_POLY)


MASK_WARN = ("WARN mask opening present before routing: re-cut it after route "
             "(copper routed through it bridges the mask)")


def mask_warning(n_masks):
    """The advisory 'next' line for mask openings present before routing ([] if none)."""
    return [MASK_WARN] if n_masks else []


def st_route(c, n, board):
    """Routing stage (see _st_route): a board-level mask opening present before routing adds a WARN line; never blocks."""
    board = _unmask(c, n, board)
    warn = mask_warning(mask_openings(board))            # read before any routing (an opening a [thermal.*] block re-cuts is already off the board)
    res = _st_route(c, n, board)
    if warn and isinstance(res, dict):
        res["next"] = list(res.get("next") or []) + warn
    return res


WHOLE_SHARE = 0.6                # of --route-budget for the whole-board call; the batch rounds and the ladder have the rest


def route_first(cons):
    """`[route] first = "batch"` goes straight to the batch rounds; default: the whole-board chain (krtchain.py) first."""
    return str(((cons or {}).get("route") or {}).get("first", "whole")).lower() != "batch"


def _all_joined(board):
    """KiCad's own answer (fills renewed): no connection of `board` is open.  No answer = no."""
    from . import drcguard as DG
    try:
        n = len(DG.drc_json(board).get("unconnected_items") or [])
    except Exception as e:                               # noqa: BLE001
        print(f"route: whole-board result not verified ({type(e).__name__}: {str(e)[:100]})", flush=True)
        return False
    if n:
        print(f"route: KiCad finds {n} open connection(s) on the whole-board result: the batch rounds go on from it", flush=True)
    return not n


COPPER_DRC = ("clearance", "hole_clearance", "shorting_items", "tracks_crossing", "hole_to_hole", "copper_edge_clearance")


def _violation_nets(board):
    from . import drcguard as DG
    return {n for v in DG.drc_json(board).get("violations") or [] if v.get("type") in COPPER_DRC
            for i in v.get("items") or [] for n in re.findall(r"\[([^\]]+)\]", i.get("description", ""))}


def _more_violations(old, new, closed=0):
    """a try that joins a net by squeezing it through is no gain: a new copper violation (KiCad, errors) counts as much as an open
    connection.  closed: connections the try joined (then only a board that was clean is defended: it stays clean).  No answer from KiCad = not refused here; the stage gate measures again."""
    from . import drcguard as DG
    try:
        a, b = (sum(v.get("type") in COPPER_DRC for v in DG.drc_json(p).get("violations") or []) for p in (old, new))
    except Exception:                                    # noqa: BLE001
        return False
    bad = b > a and (not closed or a == 0 and b >= closed)
    if bad:
        print(f"route: a step refused: {b} copper violation(s) against {a}" + (f" for {closed} connection(s)" if closed else ""), flush=True)
    return bad


def _exits(c, d, board):
    """the way out of every pin of a fixed pad row, laid before any router runs (exits.py); kept only when the DRC is not worse."""
    if ((c.cons or {}).get("route") or {}).get("exits") is not True:          # off: the router spends more vias elsewhere than the exits save
        return board
    from . import drcguard as DG, exits as EX, tracefinish as TF
    from .freshproc import in_fresh_process
    out = os.path.join(d, "exits.kicad_pcb")
    try:
        _sidecar(board, out)
        rec = in_fresh_process("fluxplace.exits", "lay", board, out, getattr(c, "cons_path", None))
        if not rec["laid"]:
            return board
        if not TF._guard_ok(DG.drc_json(board), DG.drc_json(out), ignore=TF.DANGLING_TYPES):
            print("route: connector exits not kept (DRC)", flush=True)
            return board
        print(f"route: connector exits: {rec['laid']} pin(s) led round their row, crossings {rec['before']} -> {rec['after']}", flush=True)
        return out
    except Exception as e:                               # noqa: BLE001 - the router finds its own way out
        print(f"route: connector exits not laid ({type(e).__name__}: {str(e)[:100]})", flush=True)
        return board


def _st_route(c, n, board):
    """Batch routing with checkpoints (batchroute.py): fan-out first, then power, critical, rest, local nets
    first; one time-boxed router call per batch, a checkpoint board after each, a leftovers pass, then the
    stall loop. Time-boxed by --route-budget; the result is never less routed than the input."""
    from . import routediag as RD, routestatus as RS, stall as ST, netclass as NC, batchroute as BR
    from . import routerules as RR, routepar as RP, opengate as OG
    a = c.a
    if not getattr(a, "layers", None):                 # a caller that did not come through _run (which resolves them once)
        a.layers = route_layers(board, None, c.cons)
    col = _collision_report(c, c.dir(n, "route"), board)  # fast copper-collision gate: seconds, before any router hour
    if col["fail"] and not a.force:
        return {"verdict": "blocked", "board": board,
                "line": f"collision gate: {col['fail']} FAIL footprint pair(s) ({col['kinds']})",
                "next": col["lines"][:4] + [col["txt"], "fix the placement, waive (COLLISION:REGEX) or --force"]}
    rname = getattr(a, "router_name", None) or "krt"
    fr_loc = getattr(a, "fr_loc", None)
    have_krt = bool(a.router_py and a.router_dir and os.path.exists(a.router_py)
                    and os.path.exists(os.path.join(a.router_dir, "py_router", "route.py")))
    if rname == "freerouting" and not fr_loc:
        return {"verdict": "fail", "line": "Freerouting not located; pass --freerouting-jar/--java", "board": board}
    if not have_krt and rname != "freerouting":
        return {"verdict": "fail", "line": f"router not found ({a.router_dir}); pass --router-py/--router-dir",
                "board": board}
    d = c.dir(n, "route")
    from . import questions as QS
    import types
    qa = types.SimpleNamespace(answer=[f"{k}={v}" for k, v in c.answers.items()], assume_defaults=c.assume, qjson=False)
    try:
        qsess, c_cons, c_spec = QS.guard(qa, "route", board, c.cons, c.spec)
    except SystemExit as e:
        if e.code == QS.EXIT:
            return {"verdict": "questions", "line": f"questions open: {QS.questions_path(board)}", "board": board,
                    "next": [QS.questions_path(board)]}
        raise
    c.cons, c.spec = c_cons, c_spec
    given = board                                        # the stage's input: what a later `--from route` is compared with
    if have_krt and not getattr(a, "renet", None):
        board = _exits(c, d, board)
    if getattr(a, "route_mode", None) == "krt-whole":        # the four-call KiCadRoutingTools chain (krtchain.py)
        from . import krtchain as KC, routetour as RT
        if RT.params(c.cons)["enabled"]:                     # D71ct: final-routing tournament of KRT variants
            return RT.run(c, n, board)
        return KC.run(c, n, board)
    best = os.path.join(d, "board.kicad_pcb")
    _copy(board, best)
    _sidecar(board, best)
    t0 = time.time()
    budget = float(a.route_budget)
    whole = None
    from . import autoroute as AR, negotiate as NG
    if rname == "krt" and not AR.config(c.cons).get("enable") and route_first(c.cons) and set(a.layers) == set(route_layers(board, None, c.cons)) and not getattr(a, "renet", None) and not _resume_finish(a, d, given, best):
        # the whole board in one call sees every net at once: faster and more complete than batches, which finish what it leaves
        from . import krtchain as KC
        try:
            a.route_budget = WHOLE_SHARE * budget
            whole = KC.run(c, n, board)
        except Exception as e:                           # noqa: BLE001 - the batch rounds route the board as before
            whole = {"verdict": "fail", "line": f"{type(e).__name__}: {str(e)[:120]}", "board": None}
        finally:
            a.route_budget = budget
        if whole.get("verdict") == "pass" and _all_joined(whole["board"]):
            return whole
    spath = os.path.join(d, "routed.kicad_pcb.status.json")
    S = BR.settings(c.cons)
    R = RR.rules_for(c.cons, board, a)
    rflags = RR.flags(R, a.router_dir, d) if have_krt else []
    conn = BR.default_conn(S)
    extra = {}
    dflags = RR.flags(R, a.router_dir, d, script="route_diff.py") if have_krt else []

    def build(s, o, only, lim, pair=False):
        pair = pair and len(only) == 2 and diff_named(*only)       # other pair naming (DP/DM...): route_diff.py cannot see the pair
        return _route_cmd(a, s, o, only, power_nets=PW, limited=lim, max_ripup=S["max_ripup"], R=R, rflags=rflags, pair=pair,
                          gap=pair_gap(c.cons, only[0], getattr(a, 'board', None)) if pair else None, dflags=dflags)
    run = BR.make_runner(build, a.router_dir, extra, spath, S)

    def left():
        return max(1.0, budget - (time.time() - t0))
    # the rounds and the stall loop stop at (1 - frac) of the budget so the escalation ladder always gets its share;
    # `[route] ladder_reserve_frac = 0` hands everything to the rounds (the ladder then only runs when they end early)
    rc_ = (c.cons or {}).get("route") or {}
    reserve = budget * min(0.9, max(0.0, float(rc_.get("ladder_reserve_frac", 0.25))))
    rounds_budget = budget - reserve
    # the ladder's guaranteed slice: whatever the rounds, their audits and post-steps overran, it still gets this long
    ladder_min = float(rc_.get("ladder_min_s", min(reserve, max(60.0, 0.1 * budget))))

    def nfail(path):                               # THE open-connection count (kicad-cli after refill); in-process only when kicad-cli
        try:                                       # cannot read the file (synthetic fixtures)
            return OG.unconnected(path)
        except (RuntimeError, OSError, ValueError):
            return sum(conn(path).values())

    if whole is not None:                                # its board stays only when it has fewer opens than the input
        wb = whole.get("board")
        if not (wb and os.path.exists(wb) and nfail(wb) < nfail(board)):
            whole, wb = None, board
        if os.path.abspath(wb) != os.path.abspath(best):
            _copy(wb, best)
        _sidecar(board, best)
    tm = time.time()
    state = {"best": nfail(best), "timeouts": 0, "halvings": 0, "ckpts": 0}
    state["start"] = nfail(board) if whole else state["best"]
    # what one audit of this board costs: a round is followed by a merge, a post-step and a connectivity count that
    # no router timeout covers, so the rounds stop that much earlier (charged to their budget, not to the ladder's)
    overhead = min(0.25 * rounds_budget, 3.0 * (time.time() - tm))

    def left_rounds():
        return max(1.0, rounds_budget - overhead - (time.time() - t0))

    def keep(path, squeeze=True):
        """keep-best: only a board with fewer unrouted nets replaces the best-so-far; with squeeze=False (the ladder: one net pressed in
        at a time) new copper violations count against it."""
        if path and os.path.exists(path):
            k = nfail(path)
            if k < state["best"] and (squeeze or not _more_violations(best, path, state["best"] - k)):
                state["best"] = k
                shutil.copy(path, best)
                _sidecar(board, best)
        return state["best"]

    for name, engine in (("autoroute", AR), ("negotiate", NG)):     # opt-in: all nets together first; the rounds get what they leave (0 opens = nothing)
        if not (state["best"] and engine.config(c.cons).get("enable")):
            continue
        cand = os.path.join(d, name + ".kicad_pcb")
        if os.path.exists(cand):                         # of an earlier run in this folder
            os.remove(cand)
        try:
            if name == "autoroute":                    # the board KiCad passed in the placement tournament, when this is the board it judged
                from . import placejudge as PJ
                r_ng = PJ.route_stage(engine, best, cand, c.cons, d, budget_s=0.7 * budget, log=print, near=[os.path.dirname(os.path.abspath(d))])
            else:
                r_ng = engine.repair(best, cand, c.cons, d, budget_s=0.7 * budget, log=print)
        except Exception as e:                           # noqa: BLE001 - the rounds route the board as before
            r_ng = {"status": f"error {type(e).__name__}: {e}"}
        k_was, k_ng = state["best"], keep(cand, squeeze=False)
        if k_ng < k_was:
            board = cand                               # the rounds, audits and the todo list start from it
        print(f"  route: {name} {json.dumps(r_ng)}, {k_was} -> {k_ng} open connection(s)", flush=True)
        if name == "autoroute":
            from . import layerplan as LY
            if LY.after_route(given, c.cons, r_ng, c.spec, c.answers, c.assume) == QS.EXIT:      # stalled: the person says how to go on
                return {"verdict": "questions", "line": f"questions open: {QS.questions_path(given)}", "board": given, "next": [QS.questions_path(given)]}

    from . import routepost as RPO
    jgap = float(((c.cons or {}).get("route") or {}).get("join_gap_mm", 0.3))
    post_info = {"snapped": 0, "joined": 0, "off_centre": []}

    def post_round(path):
        """after every round: snap track ends into via centres, join small same-net gaps (never worse than before)."""
        was = path + ".was.kicad_pcb"
        shutil.copy(path, was)
        _sidecar(path, was)
        bad = set()
        for k in range(4):                               # an end that would move into a clearance stays where the router put it
            r = RPO.post_round(path, conn, jgap, join=k < 3, leave=bad)
            if not (r["snapped"] or r["joined"]) or not _more_violations(was, path):
                bad = None
                break
            bad |= _violation_nets(path)
            shutil.copy(was, path)
        for x in (".kicad_pcb", ".kicad_pro", ".kicad_dru", ".kicad_prl"):
            if os.path.exists(path + ".was" + x):
                os.remove(path + ".was" + x)
        if bad is not None:
            return dict(r, snapped=0, joined=0)
        post_info["snapped"] += r["snapped"]
        post_info["joined"] += r["joined"]
        post_info["off_centre"] = r["off_centre"]
        return r
    B = RD.load(board)
    todo = sorted(conn(board))
    cls = NC.classify(B, c.cons, c.spec)
    from . import power as PWR
    from . import gaps as GP
    try:                                                 # D71cj: rail widths; a net with a zone on the board is not a rail
        PW = PWR.route_widths(c.cons, layers=len(B["copper"]), track_mm=R["track"], exclude=GP._zone_nets(board))
    except Exception as e:                               # noqa: BLE001 - A6: no widths would route rails at the default width: the stage fails
        return {"verdict": "fail", "board": board, "line": f"route: rail width table failed ({type(e).__name__}: {str(e)[:80]}); "
                "not routing rails at the default width", "next": []}
    first, _rest = ST.escape_first(B, cls)
    first = [x for x in first if x in todo]
    frrec = None
    resume = _resume_finish(a, d, given, best) if have_krt else None    # --from route: continue the finish step on the leftovers
    if resume:
        todo = sorted(conn(best))
        state["best"] = state["start"] = sum(conn(best).values())
    if rname == "freerouting" and todo and not resume:
        # the finish step (per-net rounds + ladder) is guaranteed `[route] finish_share` of the budget: the router segment is cut to fit
        frrec = _freerouting(c, d, board, B, cls, todo, R, conn, post_round, extra, spath,
                             lambda: BR.router_cap(budget, ladder_min, S["finish_share"], time.time() - t0), budget, claimer_runs=have_krt)
        if frrec.get("unowned"):                       # FAIL before any router hour: a skipped net nobody will route
            return {"verdict": "fail", "board": board, "line": frrec["error"],
                    "next": ["route-owners: fix the net exclusion or enable the per-net router (--router-dir)"]}
        if frrec.get("ok"):
            b0 = state["best"]
            frrec["adopted"] = keep(frrec["out"]) < b0  # every later board is built on it, sub-floor copper included
    from . import pairfb as PFB
    hybrid = bool(frrec or resume or whole)
    start_board = best if hybrid else board            # hybrid finish: what Freerouting left goes to the per-net router
    if hybrid:
        B = RD.load(start_board)                       # the audit baseline is the board the router starts from, not the pre-Freerouting one:
        #                                                else every Freerouting track/via is "new copper" the batch audit rejects (CLEARANCE)
    rtodo = sorted(conn(best)) if hybrid else todo
    res = {"timeouts": 0, "halvings": 0, "checkpoints": [], "board": None, "leftovers": rtodo}
    if not have_krt or not rtodo:
        pass
    elif R["mode"] == "parallel":
        res = RP.route_parallel(start_board, d, rtodo, build, run, cons=c.cons, spec=c.spec, B=B, cls=cls, first=first,
                                rules=R, total_budget=left_rounds(), status_path=spath, extra=extra,
                                log=lambda m: None, conn=conn, cwd=a.router_dir, post=post_round)
    else:
        res = BR.route_batches(start_board, d, rtodo, run, cons=c.cons, spec=c.spec, B=B, cls=cls, first=first,
                               total_budget=left_rounds(), status_path=spath, extra=extra, log=lambda m: None,
                               rules=R, conn=conn, hybrid=hybrid, retry_last=(resume or {}).get("tried_failed", ()), widths=PW)
    for k in ("timeouts", "halvings"):
        state[k] += res[k]
    state["ckpts"] += len(res["checkpoints"])
    keep(res["board"])
    left_nets = sorted(conn(best))
    timed = bool(res["timeouts"]) and bool(left_nets)
    stall = None
    if have_krt and (left_nets or timed) and a.stall_rounds > 0 and left_rounds() > 5:
        k = [0]

        def again(b_in, b_out, only, timeout):
            k[0] += 1
            r = BR.route_batches(b_in, os.path.join(d, f"stall-batches-{k[0]}"), only, run, cons=c.cons,
                                 spec=c.spec, total_budget=min(timeout, left_rounds()), status_path=spath,
                                 extra=extra, log=lambda m: None, rules=R, conn=conn, widths=PW)
            shutil.copy(r["board"], b_out)
            _sidecar(b_in, b_out)
            state["timeouts"] += r["timeouts"]
            state["halvings"] += r["halvings"]
            state["ckpts"] += len(r["checkpoints"])
            keep(b_out)
            return bool(r["timeouts"]) and bool(r["leftovers"])
        stall = ST.stall_loop(best, d, again, c.cons, c.spec, rounds=a.stall_rounds,
                              replace=a.replace_on_stall, timeout=min(a.route_timeout, left_rounds()),
                              failed0=left_nets, timed_out0=timed, log=lambda m: None)
        keep(stall["board"])
    ladder = None
    from . import routeladder as RLD
    lleft = RLD.clock(budget, t0, ladder_min)         # budget left, never less than the guaranteed slice from now
    times = {"budget": round(budget), "reserve": round(reserve), "ladder_min": round(ladder_min), "overhead": round(overhead, 1),
             "rounds_end": round(time.time() - t0), "ladder_left": round(lleft())}
    if have_krt and conn(best) and lleft() > 15:      # a flat round is not the end: escalate (docs/commands/route.md)
        import copy

        def run_for(layers):
            a2 = copy.copy(a)
            a2.layers = list(layers)

            def build2(s_, o_, only, lim, pair=False):
                pair = pair and len(only) == 2 and diff_named(*only)
                return _route_cmd(a2, s_, o_, only, power_nets=PW, limited=lim, max_ripup=S["max_ripup"], R=R, rflags=rflags, pair=pair,
                                  gap=pair_gap(c.cons, only[0], getattr(a, 'board', None)) if pair else None, dflags=dflags)
            return BR.make_runner(build2, a.router_dir, extra, spath, S)
        lad = RLD.Ladder(best, os.path.join(d, "ladder"), run, run_for, conn, lambda p: keep(p, squeeze=False), lleft, B, c.cons, c.spec, cls, a.layers,
                         trial_s=min(a.route_timeout, 180), post=post_round, log=lambda m: None)
        ladder = lad.climb()
        ladder["line"] = RLD.summary(ladder)
    from . import routefr as FR_
    times["ladder_end"] = round(time.time() - t0)
    post_round(best)                                   # the board as it ends: snapped, gaps joined
    # plane nets: one explicit owner (planetie) ties floating fragments to their pour, after the router and after the
    # last copper change; what it cannot close is listed with a reason and owned by "plane-tie"
    from . import planetie as PT
    from . import escapeplan as EP
    plane_nets = sorted(EP.plane_nets(B, c.cons, cls, EP.plan_params(c.cons)))      # the nets that connect through a plane/pour
    ptr = PT.run_guarded(best, os.path.join(d, "planetie.kicad_pcb"), plane_nets, conn, log=lambda m: None, workdir=d,
                         plane_layers=[l for l in B["copper"] if l not in a.layers],
                         rules={"track": R["track"], "clearance": RR.request_clearance(R), "via": R["via"], "drill": R["drill"]})
    if ptr["placed"]:
        shutil.copy(ptr["board"], best)
        _sidecar(board, best)
    # pour-first ties: re-check the verified ties after routing and planetie; a tie routing cut off is re-tied
    from . import pourtie as PTI
    ptd = _pour_tie_dir(c)
    pour_rec = None
    if ptd:
        pour_rec = PTI.repair(best, os.path.join(d, "pour_repaired.kicad_pcb"), ptd, workdir=d)
        shutil.copy(pour_rec["board"], best)
        _sidecar(board, best)
        pour_only = [f for f in pour_rec.get("fragile", []) if f.get("state") == "pour"]
        if pour_only:                                  # no via site of their own: a track to the nearest via of the net (guarded)
            from . import pourisland as PIL
            linked = os.path.join(d, "pour_linked.kicad_pcb")
            pour_rec["links"] = PIL.link_pads(best, linked, pour_only, c.cons_path)
            if os.path.exists(linked):
                shutil.copy(linked, best)
                _sidecar(board, best)
    with open(os.path.join(d, "planetie.txt"), "w") as fh:
        fh.write("\n".join(PT.lines(ptr)) + "\n")
    # D71cj D: rail corridor pours before the final measurement, so opens / verdict / owners describe the poured board
    pour = {"added": [], "dropped": False, "skipped": {}}
    try:
        pour = PWR.pour_rails(best, c.cons, os.path.join(d, "poured.kicad_pcb"), layers=len(B["copper"]))
        if pour["added"]:
            shutil.copy(os.path.join(d, "poured.kicad_pcb"), best)
            _sidecar(board, best)
    except Exception as e:                               # noqa: BLE001 - the routed board stands without the pour
        pour["error"] = f"{type(e).__name__}: {str(e)[:120]}"
    final_open = _unc_nets(best, conn)               # per net, kicad-cli after refill: the one open-connection definition
    final = sorted(final_open)
    diag = None
    if final:
        from . import routestatus as RS2
        diag, _ = RS2.diagnose_result({"out": best}, c.cons or None, c.spec)
    from . import routeowners as RO
    # every open net at the end is owned by the step that was handed it: the router (the hybrid finish or the batch
    # rounds) when it ran; anything else is unowned
    claims = {n: ("router" if have_krt else None) for n in rtodo if n in final_open}
    claims = {k: v for k, v in claims.items() if v}
    # plane nets: "pour" when the net also has a signal-layer pour (the pour step closes its pads), else "plane-tie"
    claims.update({n: ("pour" if ptr["per_net"].get(n, {}).get("signal_pour") else "plane-tie")
                   for n in plane_nets if n in final_open})
    if ptd:                                            # pads tied through a pour before routing are owned by the pour
        claims.update({n: "pour" for n in pt_rec_nets(ptd) if n in final_open})
    try:
        dj = json.load(open(best + ".diagnose.json")) if final else None
    except (OSError, ValueError):
        dj = None
    owner_rows, unowned = RO.table(final_open, cls, claims, dj)
    owner_line = RO.write(d, owner_rows, unowned)
    el = round(time.time() - t0)
    line = ((FR_.summary(frrec) + "; " if frrec else "") + f"{len(todo)} open net(s), open connections {state['start']} -> {sum(final_open.values())} "
            f"({len(final)} net(s)) in {el}s, "
            f"{state['ckpts']} checkpoint(s)"
            + (f", {state['halvings']} batch halving(s)" if state["halvings"] else "")
            + (f", {state['timeouts']} batch timeout(s)" if state["timeouts"] else "")
            + (f", {res['violations']} RULE_VIOLATION discarded" if res.get("violations") else ""))
    if ladder:
        line += ", " + ladder["line"]
    if post_info["joined"] or post_info["snapped"]:
        line += f", post-step: {post_info['joined']} gap(s) joined, {post_info['snapped']} via end(s) snapped"
    if res.get("dropped"):
        line += ", dropped " + ", ".join(f"{k} {v}" for k, v in res["dropped"].items())
    if res.get("rails"):
        line += f", rails {res['rails']['complete']}/{res['rails']['total']} complete"
    if res.get("pairs"):
        line += ", pairs " + " ".join(f"{k} {len(v)}" for k, v in res["pairs"].items() if v)
    tuned = None
    try:
        from . import qualaudit as QA
        tuned = QA.autotune(best, c.cons, conn)        # pairs failing ONLY on skew: bounded tune, re-audit
    except Exception as e:
        tuned = {"error": str(e)[:80]}
    from . import opengate as OG
    OG.refill(best)                                    # a routed board is saved with fresh zone fills
    try:
        from . import qualaudit as QA2
        Bq = RD.load(best)
        qf = QA2.status_fields(Bq, cls, c.cons, set(conn(best)), set(conn(board)), board=best)
        extra.update(qf, tuned=tuned)
        BR._status_write(spath, extra, "done")
        if qf["not_done"]["count"]:
            line += f", NOT DONE {qf['not_done']['count']} pair/RF net(s) out of tolerance (routed {qf['nets_routed']}/{qf['nets_open0']})"
    except Exception:
        pass
    qsess.mark(best)
    from . import routepost as RPO2
    warn = RPO2.gate_line(post_info)
    if warn:
        line += "; " + warn.split(" (")[0]
    fin = None
    if res.get("untried") is not None:
        fin = {"untried": len(res["untried"]), "tried_failed": len(res["tried_failed"]), "untried_nets": res["untried"][:40],
               "tried_failed_nets": res["tried_failed"][:40], "resumed": bool(resume)}
        line += f", finish: {fin['untried']} net(s) untried (budget), {fin['tried_failed']} tried and failed" + (" [resumed]" if resume else "")
    _save_resume(a, d, given, best, res)
    unc = []
    try:                                                # pairs handed to the router (state c): connected-but-flagged with the numbers
        from . import pairuncoupled as PU
        hand_nets = PFB.handoff_nets(getattr(c, "state", None), getattr(c, "work", ""))
        if hand_nets:
            unc = PU.rows(RD.load(best), c.cons, c.spec, best, only=hand_nets)
            with open(os.path.join(d, "pairs_uncoupled.json"), "w") as fh:
                json.dump({"handoff_nets": sorted(hand_nets), "connected": unc, "flagged": PU.flagged(unc)}, fh, indent=1)
            line += f", handed-over pairs: {len(unc)} connected, {len(PU.flagged(unc))} PAIR_ROUTED_UNCOUPLED of {len(hand_nets) // 2}"
    except Exception as e:                              # noqa: BLE001 - numbers are advice
        line += f", pairs_uncoupled not measured ({type(e).__name__})"
    out = {"verdict": "pass" if not final else "fail", "line": line, "board": best, "times": times}
    if pour["added"]:
        line += f"; poured {len(pour['added'])} rail zone(s): {', '.join(pour['added'])}"
        out["line"] = line
    elif pour["dropped"]:
        line += f"; rail pour dropped ({pour['dropped_reason']})"
        out["line"] = line
    out["pour_rails"] = pour
    if fin:
        out["finish"] = fin
    with open(os.path.join(d, "result.json"), "w") as fh:
        json.dump({"line": line, "router": rname, "times": times, "open_start": state["start"], "open_end": sum(final_open.values()),
                   "freerouting": {k: v for k, v in (frrec or {}).items() if k != "passes"} or None,
                   "finish": fin, "ladder": ladder["rungs"] if ladder else None}, fh, indent=1)
    if not have_krt:
        out.setdefault("next", []).append("per-net router (KiCadRoutingTools) not found: no hybrid finish, no ladder; pass --router-dir")
    if frrec:
        out["fr"] = FR_.state_record(frrec)
        if not frrec.get("ok"):
            out.setdefault("next", []).append("Freerouting: " + frrec.get("error", "?"))
        sf = (frrec.get("subfloor") or {}).get("failed") or []
        if sf and frrec.get("adopted"):
            out["verdict"] = "fail"                     # never deliver copper below the floor
            out.setdefault("next", []).insert(0, f"SUB-FLOOR COPPER: {len(sf)} track(s) below {R['min_track']:g} mm could not be widened: " +
                                               "; ".join(f"{x['net']} {x['layer']} {x['at'][0]:g},{x['at'][1]:g} w {x['from']:g} ({x['blocked_by']})"
                                                         for x in sf[:6]) + f" (all: {os.path.join(d, 'freerouting.json')})")
        if frrec.get("adopted") and (not frrec.get("locked_same", True) or frrec.get("plane_tracks_added")):
            out["verdict"] = "fail"
            out.setdefault("next", []).insert(0, "Freerouting changed locked copper or routed on a plane layer; see freerouting.json")
    if ladder:
        out["ladder"] = ladder["rungs"]
        with open(os.path.join(d, "ladder.json"), "w") as fh:
            json.dump(ladder, fh, indent=1)
    out["owners"] = {"rows": owner_rows, "unowned": unowned, "file": os.path.join(d, "route_owners.txt")}
    if ptd:
        pt_rec = json.load(open(os.path.join(ptd, "pourtie.json")))
        out["pour"] = {"tied_before_routing": len(pt_rec["tied"]) + sum(v["tied_before"] for v in pt_rec["nets"].values()),
                       "untied_before_routing": len(pt_rec["untied"]), "lost_after_routing": pour_rec["lost"],
                       "repaired": pour_rec["repaired"], "unrepaired": len(pour_rec["unrepaired"]),
                       "owner": "pour"}
    if unowned:
        out["verdict"] = "fail"
        out.setdefault("next", []).insert(0, f"ROUTE_NET_UNOWNED {len(unowned)} net(s): {', '.join(unowned[:8])}")
    if final:
        out["next"] = [f"{sum(final_open.values())} open connection(s) in {len(final)} net(s); first: {', '.join(final[:6])}",
                       f"diagnosis (what to move): {diag}",
                       f"leftovers list: {os.path.join(d, 'leftovers.json')}"]
    # SURFACE_ONLY pins the fan-out left for the router: every one is listed with whether its net reached the pad (review FAILs
    # FANOUT_PIN_UNROUTED for any that did not); the list is written beside the routed board for review
    from . import preroute as PR
    pins, _routed = PR.surface_pins(board)
    if pins:
        st = PR.surface_status(RD.load(best), pins)
        unrouted = [s for s in st if not s["connected"]]
        out["surface"] = st
        with open(os.path.splitext(best)[0] + ".surface.json", "w") as fh:
            json.dump({"pins": [{"ref": s["ref"], "pin": s["pin"], "net": s["net"]} for s in pins], "status": st}, fh, indent=1)
        out.setdefault("next", []).extend(
            [f"FANOUT_PIN_SURFACE_ONLY {s['ref']}.{s['pin']} {s['net']} {'connected' if s['connected'] else 'FANOUT_PIN_UNROUTED'}"
             for s in st])
        if unrouted:
            out["surface_unrouted"] = len(unrouted)
    if warn:
        out.setdefault("next", []).append(warn)
    if ladder:
        out.setdefault("next", []).append(f"ladder record (which rung closed what): {os.path.join(d, 'ladder.json')}")
    return out


def _sha(path):
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _save_resume(a, d, board, best, res):
    """what `pipeline --from route` needs to continue the finish step: the stage input's hash, a copy of the board as the
    step ends and the nets it tried and failed on (`finish_resume.json`); never fatal."""
    try:
        keep = os.path.join(d, "resume.kicad_pcb")
        shutil.copy(best, keep)
        _sidecar(board, keep)
        with open(os.path.join(d, "finish_resume.json"), "w") as fh:
            json.dump({"input": _sha(board), "output": _sha(best), "board": keep, "untried": res.get("untried", []), "tried_failed": res.get("tried_failed", [])}, fh, indent=1)
    except OSError:
        pass


def _resume_finish(a, d, board, best):
    """`pipeline --from route` with a finish record of the same input (the stage's input board, or the board the stage ended with:
    `--from route` starts from the last stage's output): the router is not run again; the finish step continues on the
    board it ended with (`best` is overwritten with it).  -> the record, or None."""
    if getattr(a, "from_stage", None) != "route" or getattr(a, "no_resume", False):
        return None
    try:
        rec = json.load(open(os.path.join(d, "finish_resume.json")))
        if _sha(board) not in (rec["input"], rec.get("output")) or not os.path.exists(rec["board"]) or not (rec.get("untried") or rec.get("tried_failed")):
            return None
        shutil.copy(rec["board"], best)
        _sidecar(rec["board"], best)
        return rec
    except (OSError, ValueError, KeyError):
        return None


def _freerouting(c, d, board, B, cls, todo, R, conn, post_round, extra, spath, cap, budget, claimer_runs=True):
    """The Freerouting phase of the route stage -> its record (routefr.route_board) + `out`; full record in freerouting.json."""
    from . import routefr as FR, ripolicy as RIP, batchroute as BR, pairaudit as PA, routediag as RD
    from . import routerules as RR, opengate as OG
    a = c.a
    try:
        FS = FR.settings(c.cons, threads=getattr(a, "freerouting_threads", None))
    except ValueError as e:
        return {"ok": False, "error": str(e), "version": a.fr_loc["version"]}
    # planes = the copper layers the route stage may not use: `--layers` lists the signal layers for BOTH routers of
    # the stage (the per-net finish routes on exactly these).  A pour on a signal layer is no plane: it is stripped
    # from the DSN copy and refilled around the new copper.
    planes = [l for l in B["copper"] if l not in a.layers]
    ctl = RIP.controlled_nets(cls, c.cons, names=todo)
    from . import pairfb as PFB
    hand = PFB.handoff_nets(getattr(c, "state", None), getattr(c, "work", ""))             # pairs the pairs stage handed over (state c): still never plain nets for the router (PHASE3C)
    hs_hand = PFB.gated_open_legs(c.cons, todo, set(conn(board)), hand)   # PHASE3I F1/B1: a gated pair leg still open is never a plain net
    skip = sorted(set(PFB.router_skip(todo, ctl, hand, FS["pairs"])) | (set(todo) & hs_hand))
    from . import routeowners as RO
    bad = RO.unclaimed_skips(skip, conn(board), claimer_runs)
    if bad:
        return {"ok": False, "unowned": bad, "error": f"ROUTE_NET_UNOWNED {len(bad)} net(s) excluded from Freerouting and not "
                f"claimed by a later step: {', '.join(bad[:8])}"}
    want = getattr(a, "freerouting_budget", None) or FS["budget_s"]
    fb = max(10.0, min(float(want) if want else budget * FS["budget_frac"], cap() - 30.0))

    def tick(log, el):
        ps = log["passes"]
        extra.update(router="freerouting", fr_min=round(el / 60, 1), fr_pass=ps[-1]["pass"] if ps else 0,
                     fr_unrouted=ps[-1]["unrouted"] if ps else log["start_unrouted"])
        BR._status_write(spath, extra, "running")
    out = os.path.join(d, "freerouting.kicad_pcb")
    fdir = os.path.join(d, "freerouting")
    # pre-route gate: the pre-placed copper must already clear the rules the router is given (zero load-time violations);
    # unlocked stubs that do not are removed here so the router redoes them, locked copper is reported
    gated = os.path.join(d, "gated.kicad_pcb")
    gate = FR.preroute_gate(board, os.path.join(fdir, "gate"), loc=a.fr_loc, S=FS, classes=FR.net_classes(c.cons, R, R["clearance_class"], board=board), out=gated,
                            planes=planes)
    gate["log"] = FR.gate_summary(gate)
    board = gated
    rec = FR.route_board(board, out, fdir, loc=a.fr_loc, planes=planes, floor_track=R["min_track"],
                         floor_clearance=RR.request_clearance(R) if R["min_clearance"] else 0.0, budget_s=fb, S=FS, cons=c.cons,
                         skip_nets=skip, has_fanout=BR.has_fanout(board), conn=conn, post=post_round, tick=tick,
                         classes=FR.net_classes(c.cons, R, R["clearance_class"], board=board),
                         plane_nets=FR.plane_nets(board, os.path.join(d, "freerouting"), planes),
                         pour=_pour_json(c))
    rec["out"] = out
    rec["gate"] = gate
    rec["open_before"] = sum(_unc_nets(board, conn).values())
    if rec.get("ok") and FS["pairs"] == "route":         # pairs Freerouting routed itself are never reported good unaudited
        try:
            now = set(conn(out))
            pairs = [p for p in PA.pair_list(cls) if (p[0] in todo or p[1] in todo)]
            au = PA.summary(PA.audit(RD.load(out), pairs, c.cons, now))
            rec["pairs_audit"] = {k: (v if k != "complete" else len(v)) for k, v in au.items() if v}
        except Exception as e:                           # noqa: BLE001
            rec["pairs_audit"] = {"error": str(e)[:100]}
    with open(os.path.join(d, "freerouting.json"), "w") as fh:
        json.dump(rec, fh, indent=1)
    return rec


from .freshproc import in_fresh_process  # noqa: E402,F401 - re-exported (st_close, tests)


def _close_unclosed(res):
    """The stop a close result has to answer for, or None: a close that ended flat / stalled with only rows a later stage owns (dangling
    and off-centre copper: trace-finish; silk items: silk) did its work (D71gr); with no row list the stop stands."""
    if res.get("stop") in ("clean", "packets"):
        return None
    from . import gaps as GP
    if "left" in res and res["left"] and not GP.close_owned_rows(res["left"]):
        return None
    return res.get("stop")


def st_close(c, n, board):
    """Gap loop (gaps.py): classify, dispatch, guard; W/best.kicad_pcb, W/gaps.json, W/stop.json.  Runs in a fresh process (see
    in_fresh_process); a crash keeps its traceback in the stage log."""
    from . import calllog as CL
    att = CL.attempts_path(c.board_in) if CL.enabled() else None
    post = None
    try:                                                  # post-route clean-up first: off-centre track ends (postroute.py)
        os.makedirs(c.dir(n, "close"), exist_ok=True)
        cleaned = os.path.join(c.dir(n, "close"), "postroute.kicad_pcb")
        post = in_fresh_process("fluxplace.postroute", "clean", board, cleaned)
        from . import boardwrite as BW
        v = BW.commit(board, cleaned, cleaned, reason="postroute snap")       # carry the manifest: close protects the same copper the flow does
        if v["written"]:
            board = cleaned
        else:
            post = dict(post or {}, refused=v["why"])                          # the snap broke a protected item: close the board as it came
    except (Exception, SystemExit):                       # noqa: BLE001 - never blocks the close loop
        post = None
    base = _input_baseline(c, None, c.dir(n, "close"))      # re-net / incremental run: the input board's gaps are reported, not worked
    try:
        res = in_fresh_process("fluxplace.gaps", "close", board, c.dir(n, "close"), c.cons_path, c.cons, attempts=att, baseline=base,
                               project_ref=c.board_in, input_board=((getattr(c, "state", None) or {}).get("route_scope") or {}).get("input"))
    except (Exception, SystemExit) as e:
        try:
            open(os.path.join(c.dir(n, "close"), "crash.log"), "w").write(str(e))
        except OSError:
            pass
        last = (str(e).strip().splitlines() or [""])[-1][:100]
        return {"verdict": "warn", "line": "close: crashed " + (last if re.match(r"\w*(Error|Exception|Exit)\b", last) else f"{type(e).__name__}: {last}"),
                "board": board, "crashed": True}
    line = (f"close: opens {res['start']['opens']}->{res['end']['opens']}, errors {res['start']['errors']}->"
            f"{res['end']['errors']}, {res['attempts']} attempts, stop {res['stop']}")
    if post:
        line += (f"; post-route: snapped {(post.get('snap') or {}).get('moved', 0)}" if not post.get("refused")
                 else f"; post-route refused ({post['refused'][:60]})")
    if res.get("protection_broken_by"):
        line += f"; protection broken by {res['protection_broken_by']}: fell back to the last verified state"
    out = {"verdict": "pass" if res["stop"] == "clean" else "warn", "line": line, "board": res["best"],
           "released": sorted(res.get("released") or {}), "authorized": res.get("authorized") or None}     # D71gn: items the unseal rung moved
    un = _close_unclosed(res)
    if un:
        out["unclosed"] = un
    elif res["stop"] not in ("clean", "packets"):
        out["line"] += f"; {len(res.get('left') or [])} row(s) left to trace-finish / silk"
    if res["stop"] == "packets":
        from . import gaps as GP
        pk = [p.get("packet") for p in res.get("packets") or [] if p.get("packet")]
        if GP.ai_answer_required(c.cons):
            out.update(verdict="packets", next=[f"close: answer the AI packets ({len(pk)}) in {os.path.join(c.dir(n, 'close'), 'ai')} and re-run from close"])
        else:
            out["ai_unanswered"] = _packet_ua(c, pk, [p.get("gap_id") or os.path.basename(p["packet"]) for p in res["packets"] if p.get("packet")],
                                              os.path.join(c.dir(n, "close"), "ai"), "the close ai rung")
            out["line"] += "; " + out["ai_unanswered"]["line"]
    return out


def _packet_ua(c, paths, keys, ai_dir, carried):
    """B12: classify packets the stage's defaults left unanswered (packets.py): -> the `ai_unanswered` record with classes."""
    from . import packets as PK, questions as QS
    ans = {**{str(k): str(v) for k, v in ((c.cons or {}).get("answers") or {}).items()}, **QS.parse_answers(getattr(getattr(c, "a", None), "answer", None))}
    return PK.resolve(list(zip(paths, keys)), set(keys), ans, carried=carried, ai_dir=ai_dir)


def _relay_and_retune(c, d, out, targs, text):
    """A pair whose legs differ in layers/vias (`needs_reroute`: laid by two routers, or re-laid by a re-net run) cannot be length-tuned as is:
    its copper is re-laid whole (`pairs --only ... --unlock`, other copper untouched, kept unless the new pair is in tolerance and
    DRC/open-clean) and tuned.  A pair the re-lay could not improve is length-tuned as it stands (`tune --allow-layer-mismatch`, last resort,
    reported).  -> (rc, text) of the tune steps."""
    rep = out + ".tune.json"

    def rows():
        try:
            return json.load(open(rep)).get("pairs", [])
        except (OSError, ValueError):
            return []

    def need_of(rs):                                     # only pairs over their limit: a mismatched pair inside it is not churned
        return [r["pair"] for r in rs if r.get("status") == "needs_reroute" and "/" in str(r.get("pair"))
                and (r.get("skew") is None or r.get("limit") is None or abs(r["skew"]) > r["limit"])]

    need = need_of(rows())
    if not need:
        return 0, text
    only = ",".join(x for p in need for x in p.split("/", 1))
    src, tmp = os.path.join(d, "relay-in.kicad_pcb"), os.path.join(d, "relay.kicad_pcb")      # pairs refuses --out == the input board
    _copy(out, src)
    _sidecar(out, src)
    if os.path.exists(tmp):
        os.remove(tmp)
    rc, _ = _run_cli(["pairs", src, "--only", only, "--unlock", "--out", tmp, "--budget", str(150 * len(need))] + c.cs(),
                     os.path.join(d, "relay.log"))
    done = rc != 99 and os.path.isfile(tmp)              # exit 1 = some pair kept as it was: the file still carries the pairs that were re-laid
    note = f"relay: pairs --only {only}: " + ("done" if done else f"failed (exit {rc})") + f" ({os.path.join(d, 'relay.log')})"
    if done:
        _copy(tmp, out)
    rc2, text2 = _run_cli(targs, os.path.join(d, "stage2.log"))
    text += f"\n{note}\n" + text2
    left = need_of(rows())
    if rc2 == 0 and left:                                 # the re-lay kept the original: tune the legs as they stand, only these pairs
        keep = [r for r in rows() if r["pair"] not in left]
        masters = [p.split("/", 1)[0] for p in left]
        rc3, text3 = _run_cli(targs + ["--allow-layer-mismatch", "--prefix"] + masters + ["--report", os.path.join(d, "mismatch.tune.json")],
                              os.path.join(d, "stage3.log"))
        try:
            sub = json.load(open(os.path.join(d, "mismatch.tune.json")))
            sub["pairs"] = keep + [r for r in sub.get("pairs", []) if r["pair"] in left]
            json.dump(sub, open(rep, "w"), indent=1)
        except (OSError, ValueError):
            pass
        text += f"\nrelay: {', '.join(left)} could not be re-laid; length-tuned as they stand (legs stay on different layers)\n" + text3
        rc2 = rc3
    return rc2, text


def st_tune(c, n, board):
    d = c.dir(n, "tune")
    out = os.path.join(d, "board.kicad_pcb")
    _copy(board, out)
    _sidecar(board, out)
    only = [x for x in os.environ.get("FLUXPLACE_TUNE_ONLY", "").split(",") if x]       # a re-net / incremental run tunes only the pairs it re-laid
    targs = ["tune", "--board", out, "--out", out] + (["--constraints", c.cons_path] if c.cons_path else []) + (["--prefix"] + only if only else [])
    rc, text = _run_cli(targs, os.path.join(d, "stage.log"))
    if rc == 0:
        rc, text = _relay_and_retune(c, d, out, targs, text)
    over = [l for l in text.splitlines() if "still over" in l]
    if rc != 0:
        return {"verdict": "fail", "line": _last_line(text) or f"exit {rc}", "board": board,
                "next": ["tune failed: " + os.path.join(d, "stage.log")]}
    from . import boardtext as BT, graph as G, tune as TU
    src = open(out, errors="surrogateescape").read()
    names = {BT.net_name(b) for _i, _j, _k, b in BT.scan(src)} - {None}
    TU.lock_tuned(out, G.diff_pairs(names))                       # tuned pair copper is locked: later stages route around it
    released, complete = [], []
    try:                                                          # the pairs tune worked on (not the skipped ones) are the only ones it may change
        for r in json.load(open(out + ".tune.json")).get("pairs", []):
            if r.get("status") in ("ok", "over") and "/" in str(r.get("pair")):
                pm, ps_ = r["pair"].split("/", 1)
                released += [pm, ps_]
                if r["status"] == "ok":
                    complete.append((pm, ps_))
    except (OSError, ValueError):
        pass
    return {"verdict": "pass", "board": out, "released": released, "complete_pairs": complete,                      # A5: the pairs gate decides on gated pairs; tune only reports
            "line": f"{len(over)} pair(s) still over skew (reported, not a stage failure)" if over else "pairs within skew",
            "next": [_clip(l.strip(), 100) for l in over[:3]]}


def st_trace_finish(c, n, board):
    """Trace finishing (TRACE-FINISH-SPEC): one flow, switched by [finish] enabled; absent = board handed on unchanged."""
    from . import netisland as NI, tracefinish as TF
    res = TF.stage(c, n, board)
    if not NI.wanted(c.cons) or res.get("verdict") == "fail":
        return res
    out = os.path.join(c.dir(n, "trace-finish"), "islands.kicad_pcb")
    try:
        rec = NI.run(res["board"], out, c.cons)
    except Exception as e:                                     # noqa: BLE001 - the routed board stands without them
        return dict(res, verdict="warn", line=f"{res['line']}; islands not laid: {type(e).__name__}: {str(e)[:100]}")
    say = f"{res['line']}; copper islands: {len(rec['laid'])} laid" + (f", {len(rec['refused'])} refused by DRC" if rec["refused"] else "")
    if not rec["laid"]:
        return dict(res, line=say, verdict="warn")
    _sidecar(res["board"], out)
    return dict(res, board=out, line=say)


def st_silk(c, n, board):
    """Silkscreen check + reference-text fit after routing (copper is never touched), before review/fab."""
    d = c.dir(n, "silk")
    out = os.path.join(d, "board.kicad_pcb")
    rc, text = _run_cli(["silk", board, "--fix", "--out", out] + (["--constraints", c.cons_path] if c.cons_path else [])
                        + (["--spec", c.spec_path] if c.spec_path else []),
                        os.path.join(d, "stage.log"))
    if not os.path.exists(out):
        return {"verdict": "fail", "line": _last_line(text) or f"exit {rc}", "board": board,
                "next": ["silk failed: " + os.path.join(d, "stage.log")]}
    _sidecar(board, out)
    summ = next((l.strip() for l in text.splitlines() if l.strip().startswith("silk:")), _last_line(text))
    # Silk never copper-touches the board and review runs check_silk itself: what --fix could not fix stays a review finding at its own
    # severity, so a silk FAIL is a WARN here and the flow reaches review (one flow: silk fixes, review judges).
    left = {}
    if rc != 0:                                                # B8: what the fit could not fix, by gap kind (gapmap), for the ledger and the review
        try:
            from . import gapmap as GM, silk as SK
            _sc, _cfg, fnd = SK.run_check(out, c.cons, spec=_BD.load_spec(c.spec_path) if c.spec_path else None)
            for f in fnd:
                if f["level"] == "FAIL":
                    left.setdefault(GM.kind(f["code"]) or "other", {}).setdefault(f["code"], 0)
                    left[GM.kind(f["code"]) or "other"][f["code"]] += 1
        except Exception as e:                                 # noqa: BLE001 - the verdict does not depend on this listing
            left = {"unlisted": {type(e).__name__: 1}}
    drc_silk = _silk_drc_left(out)                             # kicad-cli's own silk items (over copper / overlap / edge) on the fitted board: silk's check may not see them
    if drc_silk:
        left["drc"] = drc_silk
    ok = rc == 0 and not drc_silk
    return {"verdict": "pass" if ok else "warn", "line": summ + ("" if not drc_silk else f"; DRC silk items left {json.dumps(drc_silk)}"), "board": out, "silk_left": left,
            "next": [] if ok else ["silk findings left by gap kind " + json.dumps(left) + " (review reports them with their severity): " + os.path.join(d, "stage.log")]}


def _silk_drc_left(board):
    """{DRC type: n} of the silk_* violations kicad-cli reports on `board` ({} when none or DRC cannot run: the verdict then rests on silk's own check)."""
    from . import drcguard as DG_
    try:
        rep = DG_.drc_json(board, only_rules=["silk_overlap", "silk_over_copper", "silk_edge_clearance"], complete=False, refill=False)
    except Exception:                                          # noqa: BLE001 - advisory
        return {}
    out = {}
    for v in rep.get("violations", []):
        if str(v.get("type", "")).startswith("silk_"):
            out[v["type"]] = out.get(v["type"], 0) + 1
    return out


def st_review(c, n, board):
    d = c.dir(n, "review")
    argv = ["review", "--board", board] + c.cs() + ["--json", os.path.join(d, "review.json")]
    if not c.a.api:
        argv += ["--no-api"]
    argv += ["--allow-incomplete"] if getattr(c.a, "allow_incomplete", False) else []
    rc, text = _run_cli(["--no-sourcing"] + argv, os.path.join(d, "stage.log"))
    summ = next((l.strip() for l in text.splitlines() if l.strip().startswith("review: INCOMPLETE")),
                next((l.strip() for l in text.splitlines() if l.strip().startswith("review:")), _last_line(text)))
    res = {"verdict": "pass" if rc == 0 else "fail", "line": summ, "board": board}
    try:
        items = json.load(open(os.path.join(d, "review.json")))
        codes = {}
        for f in items:
            if f["level"] == "FAIL":
                codes[f["code"]] = codes.get(f["code"], 0) + 1
        res["next"] = [f"{k} x{v}" for k, v in sorted(codes.items(), key=lambda kv: -kv[1])[:5]]
        res["metrics"] = {"fail": sum(codes.values()),
                          "placement_data_fail": sum(v for k, v in codes.items() if _placement_or_data(k))}
    except (OSError, ValueError):
        pass
    return res


def st_modules(c, n, board):
    d = c.dir(n, "modules")
    rc, text = _run_cli(["modules", board] + c.cs() + c.qs(), os.path.join(d, "stage.log"))
    q = _questions_result(rc, text, board)
    if q:
        return q
    return {"verdict": "pass" if rc == 0 else "fail", "line": _last_line(text) if rc else next(
        (l for l in text.splitlines() if l.startswith("modules:")), _last_line(text))[:160], "board": board}


def _residual_fail(res, c, d):
    """Attach and log every residual placement finding on a failed floorplan/fanout output."""
    if res.get("verdict") != "fail" or not os.path.exists(res.get("board", "")):
        return res
    from . import placementcheck as PC
    try:
        report = PC.residual(res["board"], c.cons)
    except Exception as e:
        res["residual_error"] = f"{type(e).__name__}: {e}"
        with open(os.path.join(d, "stage.log"), "a") as fh:
            fh.write(f"\nresidual placement audit unavailable: {res['residual_error']}\n")
        return res
    rp = os.path.join(d, "placement-residual.json")
    json.dump(report, open(rp, "w"), indent=1)
    lines = PC.residual_lines(report)
    with open(os.path.join(d, "stage.log"), "a") as fh:
        fh.write("\n" + "\n".join(lines) + "\n")
    res["residual_violations"] = report["violations"]
    res["residual_report"] = rp
    res["line"] += f"; residual placement findings: {sum(len(v) for v in report['violations'].values())} group(s), full list {rp}"
    return res


def _placement_or_data(code):
    """A review FAIL owned (gapmap) by a part-seating stage or by the data owner (spec, part choice): D71es go limit 0."""
    from . import gapmap as GM
    o = GM.owner(code)
    return o == GM.OWNER_DATA or o in PLACEMENT_STAGES + ("modules", "fanout", "lookahead")


PLACEMENT_STAGES = ("floorplan", "placetour", "place", "relieve")      # stages that seat parts: they must not hand on a collision FAIL


def _placement_collision_gate(c, n, name, res):
    """A placement stage never ends with a collision-gate FAIL (the gate the route stage runs, same waivers). Offending parts that
    are movable (not fixed, not locked) are legalised in place; a FAIL that remains fails the stage naming the pair(s).
    A board that already carries copper is not legalised (the copper would no longer match): it fails instead."""
    from . import routediag as RD, legalise as LG, boardwrite as BW, routable as RB
    board = res.get("board")
    if name not in PLACEMENT_STAGES or res.get("verdict") not in ("pass", "warn") or not board or not os.path.isfile(board):
        return res
    d = c.dir(n, name)
    col = _collision_report(c, d, board)
    if not col["fail"]:
        return res
    B = RD.load(board)
    parts = B["parts"]
    bad = {r for x in json.load(open(col["txt"][:-4] + ".json")) if x["level"] == "FAIL" for r in x.get("refs", [])}
    fixed = set(RB._fixed_set(B, c.cons)) | {r for r, p in parts.items() if p.get("locked")}
    tg = {r: (parts[r]["pos"][0], parts[r]["pos"][1], parts[r]["angle"]) for r in sorted(bad - fixed) if r in parts}
    if tg and not (B["segs"] or B["vias"]):
        try:
            pos, _rep = LG.legalise(B, tg, fixed=sorted(set(parts) - set(tg)), cons=c.cons, strict=False,
                                  ko_margin=float(((c.cons or {}).get("placement") or {}).get("edge_clearance_mm", 0.3)))
            moves = {r: tuple(v) for r, v in pos.items() if r in tg and tuple(v) != tg[r]}
            if moves:
                out = os.path.join(d, "legal.kicad_pcb")
                BW.move_file(board, out, moves, post=False)
                pro = board[:-len(".kicad_pcb")] + ".kicad_pro"
                if os.path.exists(pro):
                    shutil.copy2(pro, out[:-len(".kicad_pcb")] + ".kicad_pro")
                col2 = _collision_report(c, d, out)
                if not col2["fail"]:
                    return dict(res, board=out, line=f"{res.get('line', '')}; collision gate: legalised {', '.join(sorted(moves))}".lstrip("; "))
                col = col2
        except Exception as e:                           # noqa: BLE001 - a legaliser that cannot seat the part leaves the FAIL to report
            col["lines"].append(f"legaliser: {type(e).__name__}: {e}")
    return dict(res, verdict="fail", line=f"{name}: collision gate: {col['fail']} FAIL footprint pair(s) ({col['kinds']})",
                next=col["lines"][:4] + [col["txt"], "fix the placement or waive (COLLISION:REGEX)"])


def _placement_class_report(c, n, name, res):
    """readychecks T2: after every placement stage the placement classes (preroute FAILs + collision gate) are counted into the stage line.
    Report only: the collision gate above and the stage gates decide; a check that cannot run says so."""
    board = res.get("board")
    if name not in PLACEMENT_STAGES or res.get("verdict") not in ("pass", "warn") or not board or not os.path.isfile(board):
        return res
    from . import routediag as RD, readychecks as KO
    try:
        fs = KO.placement_findings(RD.load(board), c.cons, c.spec)
    except Exception as e:                               # noqa: BLE001 - reported, never silent
        return dict(res, line=f"{res.get('line', '')}; placement classes NOT CHECKED ({type(e).__name__})".lstrip("; "))
    by = KO.summarise(fs)
    txt = ", ".join(f"{k} {len(v)}" for k, v in sorted(by.items())) if fs else "0 FAIL"
    return dict(res, line=f"{res.get('line', '')}; placement classes: {txt}".lstrip("; "))


def _incremental_floorplan(c, board, out):
    """A routed board whose only unlocked parts are new and off the outline (incplace.detect): seat those parts in free space and
    touch nothing else; the stages that would re-place or re-lay copper are skipped for the rest of the run. -> result or None."""
    from . import incplace as IP, routediag as RD
    if not os.path.isfile(board):                           # nothing to detect on (stubbed stage tests): the normal floorplan decides
        return None
    try:
        det = IP.detect(RD.load(board), c.cons)
    except Exception as e:                                  # noqa: BLE001 - detection is advisory: a board it cannot read runs the normal floorplan
        print(f"floorplan: incremental check skipped ({type(e).__name__}: {e})", flush=True)
        return None
    if not det["incremental"]:
        if det["copper"] and det["free"]:
            print(f"floorplan: not incremental ({det['why']}): the normal floorplan runs", flush=True)
        return None
    try:
        moves, back = IP.place(board, out, c.cons)
    except IP.IncError as e:
        return {"verdict": "fail", "line": f"floorplan: incremental placement refused: {e}", "board": board, "incremental": True}
    _sidecar(board, out)
    return {"verdict": "pass", "board": out, "incremental": True, "placed": {r: [round(v, 3) for v in m] for r, m in moves.items()},
            "line": f"floorplan: incremental: {len(moves)} new part(s) seated ({', '.join(sorted(moves))}{'; back: ' + ', '.join(sorted(back)) if back else ''}); {det['why']}; "
                    f"stages skipped: {', '.join(IP.SKIP_STAGES)}"}


def st_floorplan(c, n, board):
    d = c.dir(n, "floorplan")
    out = os.path.join(d, "board.kicad_pcb")
    inc = _incremental_floorplan(c, board, out)
    if inc:
        return inc
    res = _engine_floorplan(c, d, board, out)
    if res:
        return _residual_fail(res, c, d)
    argv = ["floorplan", board, "--out", out] + c.cs() + (["--size"] if getattr(c.a, "size", False) else [])
    rc, text = _run_cli(argv + c.qs(), os.path.join(d, "stage.log"))
    q = _questions_result(rc, text, board)
    if q:
        return q
    line = next((l for l in reversed(text.splitlines()) if l.startswith("floorplan:")), _last_line(text))
    # a floorplan / fan-out / INTENT FAIL fails the stage; `[floorplan] waive_fail = "reason"` is the only (recorded) way past it
    bad = rc != 0 or not os.path.exists(out) or line.startswith("floorplan: FAIL") or any(
        l.startswith("INTENT: FAIL") for l in text.splitlines())
    res = dict({"verdict": "fail" if bad else "pass", "line": line, "board": out if os.path.exists(out) else board}, **_wl_record(out))
    ill = next((l for l in text.splitlines() if l.startswith("floorplan: ILLEGAL")), None)
    if ill and os.path.exists(out):             # an illegal placement is not a stage board: kept beside, never handed on or resumed from
        bad_out = out[:-len(".kicad_pcb")] + ".illegal.kicad_pcb"
        os.replace(out, bad_out)
        pro = out[:-len(".kicad_pcb")] + ".kicad_pro"
        if os.path.exists(pro):
            os.replace(pro, bad_out[:-len(".kicad_pcb")] + ".kicad_pro")
        return {"verdict": "fail", "line": ill, "board": board, "illegal_board": bad_out, "next": [bad_out]}
    return _residual_fail(res, c, d)


def st_fanout(c, n, board):
    from . import routerules as RR
    d = c.dir(n, "fanout")
    out = os.path.join(d, "board.kicad_pcb")
    try:
        from . import viaroom as VR
        board, room = VR.before_fanout(board, c.cons, c.spec, os.path.join(d, "placed.kicad_pcb"))
    except (Exception, SystemExit) as e:                # noqa: BLE001 - the placement stands as it was
        room = f"room for vias: not made ({type(e).__name__}: {str(e)[:120]})"
    try:
        from . import marks as MK
        board, spots = MK.before_fanout(board, c.cons, os.path.join(d, "marked.kicad_pcb"))
    except (Exception, SystemExit) as e:                # noqa: BLE001 - the board goes on without them and `route-ready` says so
        spots = f"alignment marks: not set ({type(e).__name__}: {str(e)[:120]})"
    room = "; ".join(x for x in (room, spots) if x) or None
    pours = bool(((c.cons or {}).get("plan") or {}).get("pour"))          # declared pours become real zones; only their pads are fanned out
    snv = ["--same-net-via-spacing", RR.same_net_via_spacing(c.cons, getattr(c.a, "router_name", None))]     # [route] same_net_via_spacing, else by the router
    # the copper must clear the clearance the router is given (routerules.request_clearance: the floor)
    R = RR.rules_for(c.cons, board, c.a)
    clr = ["--clearance", f"{RR.request_clearance(R):g}"] if R["min_clearance"] else []
    rc, text = _run_cli(["fanout", board, "--out", out] + (["--add-zones"] if pours else []) + snv + clr + c.cs() + c.qs(),
                        os.path.join(d, "stage.log"))
    q = _questions_result(rc, text, board)
    if q:
        return q
    line = next((l for l in text.splitlines() if l.startswith("fanout:")), _last_line(text))
    if os.path.exists(out):
        from . import boardwrite as BW
        BW.drop_new_duplicates(board, out)          # twin pads of one net get the same escape twice; before the copper is sealed
    # the gate line decides too: `fanout` returns its verdict code without exiting, so rc alone reads 0 on FANOUT_FAIL
    bad = rc != 0 or any(l.startswith(("fanout: FANOUT_FAIL", "fanout: FANOUT_DRC")) for l in text.splitlines())
    warn = any(l.startswith("fanout: FANOUT_WARN") for l in text.splitlines())      # waived / surface-only pins: left for the router
    if room:
        line = f"{line}; {room}"
    res = {"verdict": "fail" if bad else "warn" if warn else "pass", "line": line, "board": out if os.path.exists(out) else board}
    from . import fanout as FO
    if bad and FO.is_blocked_only(text) and rc == 1 and os.path.exists(out):
        res["blocked_only"] = True                # a sealed pin only: --allow-incomplete may continue past it (pipeline)
    if bad:
        res["next"] = [l for l in text.splitlines() if l.startswith("FANOUT_PIN_BLOCKED")][:5]
    if warn:
        res["waived"] = [l for l in text.splitlines() if l.startswith("FANOUT_PIN_WAIVED")][:20]
    if not bad and res["board"] == out:
        _seal_guard(res, board, out, c.cons_path)
    return _residual_fail(res, c, d)


def _seal_guard(res, prev, out, cons_path):
    """ledger 2026-11-28: a fan-out via may not close the way out of the next pin's stub (sealguard): the via is shifted here; a
    stub no shift opens is listed in the result.  Never fails the stage: a guard error is recorded and the board stands."""
    from . import sealguard as SG
    try:
        sg = SG.guard(prev, out, cons_path)
    except Exception as e:                              # noqa: BLE001
        sg = {"error": f"{type(e).__name__}: {str(e)[:160]}"}
    res["seal_guard"] = sg
    txt = SG.line(sg)
    if txt:
        res["line"] = f"{res['line']}; {txt}"


def st_pour_tie(c, n, board):
    """pour-first: every pad of a net with a copper pour is tied through that copper before the pairs and the router run
    (pourtie.py); each tie is verified on the filled zone. Untied pads are listed with the measured reason; they stay with
    the router as ordinary connections."""
    from . import pourtie as PTI
    d = c.dir(n, "pour-tie")
    out = os.path.join(d, "board.kicad_pcb")
    rec = PTI.run(board, out, d, cons=c.cons)
    _sidecar(board, out)
    before = sum(v["tied_before"] for v in rec["nets"].values())
    new = sum(v["tied_by_via"] for v in rec["nets"].values())
    pads = sum(v["pads"] for v in rec["nets"].values())
    untied = rec["untied"]
    if rec.get("skipped"):
        return {"verdict": "pass", "line": f"pour-tie: skipped ({rec['skipped']})", "board": out}
    fragile = rec.get("fragile") or []
    line = (f"pour-tie: {len(rec['nets'])} pour net(s), {pads} pad(s): {before} tied already by pour, {new} tied by new via, "
            f"{len(untied)} not tied" + (f", {len(fragile)} on a surface pour only (no via site into the plane)" if fragile else ""))
    return {"verdict": "warn" if untied or fragile else "pass", "line": line, "board": out,
            "next": [f"untied {u['net']} pad {u['pad']} at {u['at']}: {u['reason']}" for u in untied[:6]]
            + [f"fragile {u['net']} {u.get('ref')}.{u['pad']} at {u['at']}: {u['reason']}" for u in fragile[:6]]}


def pt_rec_nets(ptd):
    try:
        return set(json.load(open(os.path.join(ptd, "pourtie.json")))["nets"])
    except (OSError, ValueError, KeyError):
        return set()


def _pour_json(c):
    """the pour-tie record the router's job is cut by (None when the flow ran without the pour-tie stage)."""
    d = _pour_tie_dir(c)
    return os.path.join(d, "pourtie.json") if d else None


def _pour_tie_dir(c):
    import glob
    hits = sorted(glob.glob(os.path.join(c.work, "*-pour-tie", "pourtie.json")))
    return os.path.dirname(hits[-1]) if hits else None


def st_plan_route(c, n, board):
    """channels only: sealed pins cannot exist (the fan-out gate passed), so overflow is a WARN and never blocks."""
    d = c.dir(n, "plan-route")
    rc, text = _run_cli(["plan-route", board] + c.cs(), os.path.join(d, "stage.log"))
    last = _last_line(text)
    bad = bool(rc) or "FAIL" in last
    return {"verdict": "warn" if bad else "pass", "line": ("WARN " if bad and not last.startswith("WARN") else "") + last, "board": board}


def st_relieve(c, n, board):
    """`[relieve] enable = true` only (the stage is inserted before fan-out, or after plan-route when there is none): moves parts
    against the predictor, never worse; parts with copper on their pads stay put.
    Its output board feeds the next stage; a still-failing prediction is WARN and the options table is written to the stage dir."""
    d = c.dir(n, "relieve")
    out = os.path.join(d, "board.kicad_pcb")
    rc, text = _run_cli(["relieve", board, "--out", out, "--json", os.path.join(d, "relieve.json")] + c.cs(), os.path.join(d, "stage.log"))
    last = _last_line(text)
    if "GUARD FAILED" in text or "relieve: guard diff" in text:      # the move was refused by the connectivity guard: the stage fails
        return {"verdict": "fail", "line": "relieve: connectivity guard refused the moves (output is a copy of the input)",
                "board": out if os.path.exists(out) else board}
    bad = bool(rc) or "FAIL" in last
    if os.path.exists(out) and not bad:
        return {"verdict": "pass", "line": last, "board": out}
    return {"verdict": "warn" if bad else "pass", "line": ("WARN " if bad and not last.startswith("WARN") else "") + last,
            "board": out if os.path.exists(out) else board}


def st_critroute(c, n, board):
    """AI pre-route of critical nets (critroute.py): verdict "packets" stops the pipeline with exit 5 until actions exist."""
    from . import critroute as CR
    return CR.stage(c, n, _unmask(c, n, board))


def _file_sha1(path):
    """PHASE3M-review H1: content fingerprint of a board (the stage input a gate verdict belongs to)."""
    import hashlib
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def _gate_reusable(gate_dir, stage_input):
    """H1: a packets gate's best board is reused only when its stop.json was written for this stage input."""
    try:
        with open(os.path.join(gate_dir, "stop.json")) as fh:
            s = json.load(fh)
    except (OSError, ValueError):
        return False
    return (s.get("stop") == "packets" and os.path.exists(os.path.join(gate_dir, "best.kicad_pcb"))
            and s.get("input_sha1") == _file_sha1(stage_input))


def _stamp_gate(gate_dir, stage_input):
    """H1: record the stage input's fingerprint in the gate's stop.json."""
    p = os.path.join(gate_dir, "stop.json")
    try:
        with open(p) as fh:
            s = json.load(fh)
        s["input_sha1"] = _file_sha1(stage_input)
        with open(p, "w") as fh:
            json.dump(s, fh, indent=1)
    except (OSError, ValueError):
        pass


def _gate_stop(gate_dir):
    """stop reason of a gate's stop.json, None when there is none (PHASE3I F2)."""
    try:
        with open(os.path.join(gate_dir, "stop.json")) as fh:
            return json.load(fh).get("stop")
    except (OSError, ValueError):
        return None


def _defer_gate(res, d, later):
    """A gate that ends with only findings a later stage owns (gaps.GATE_DEFER) does not stop the flow: verdict warn, stop
    "deferred", the rows kept in state and in stop.json. `res`: gate record with res["left"] rows. -> deferred rows or None."""
    from . import gaps as GP
    if res.get("review_failed") or res.get("stop") == "clean":
        return None
    rows = GP.deferred_left(res.get("left"), later)
    if rows:
        _stamp_stop(d, {"deferred": rows})
    return rows


def _stamp_stop(d, extra):
    p = os.path.join(d, "stop.json")
    try:
        with open(p) as fh:
            s = json.load(fh)
        s.update(extra)
        with open(p, "w") as fh:
            json.dump(s, fh, indent=1)
    except (OSError, ValueError):
        pass


def _deferred_line(rows):
    from collections import Counter
    return ", ".join(f"{k} {v}" for k, v in sorted(Counter(g["kind"] for g in rows).items()))


def _input_baseline(c, kinds, d):
    """Re-net / incremental run (state `route_scope`): the gap rows of the input board in `kinds` (None = all), measured once per kinds;
    None on a whole-board run or when the measure fails (the gate / close stay strict)."""
    sc = (getattr(c, "state", None) or {}).get("route_scope")
    if not (sc and sc.get("input")):
        return None
    cache = c.state.setdefault("_gate_baseline", {})
    k = ",".join(kinds) if kinds else "*"
    if k not in cache:
        from . import gaps as GP
        try:
            cache[k] = GP.baseline_outside_scope(GP.gate_measure(sc["input"], d + "-input", c.cons_path, c.cons, kinds=kinds)["left"], sc.get("nets"))
        except (Exception, SystemExit):                     # noqa: BLE001
            return None
    return cache[k]


def _preexisting_only(c, r, d, kinds):
    """Re-net / incremental run (state `route_scope`): a gate that ended on gaps only (stop flat/no-gain/rounds) and where every left gap
    is also on the input board (same id, not worse) does not stop the flow. -> the pre-existing rows or None. Stamps stop.json."""
    left = r.get("left") or []
    if not left or r["stop"] in ("clean", "packets", "protection", "crashed", "manifest_stale"):
        return None
    base = _input_baseline(c, kinds, d)
    if base is None:
        return None
    from . import gaps as GP
    new, pre = GP.split_preexisting(left, base)
    if new or not pre:
        return None
    _stamp_stop(d, {"preexisting": pre})
    return pre


GATE_POLL_S = 5.0


def _gate_state(d):
    """what the stage gate's gap loop is doing, read from its own files: the newest attempt and that attempt's last phase."""
    import glob
    fs = glob.glob(os.path.join(d, "**", "attempt-*.phases.jsonl"), recursive=True)
    if not fs:
        return ""
    try:
        f = max(fs, key=os.path.getmtime)
        rows = [x for x in open(f).read().splitlines() if x.strip()]
        return f"{os.path.basename(f).split('.')[0]} {json.loads(rows[-1]).get('p', '?')} (phase {len(rows)})" if rows else ""
    except (OSError, ValueError):
        return ""


def _gate_watched(d, name, fn, poll=None):
    """fn() (the gate's gap loop, which logs nothing) with one progress event per CHANGE of _gate_state: real progress only, so a
    loop that stops moving still goes silent and the stall watcher sees it (W16: 18 min without an event in the pairs gate)."""
    import threading
    from . import events as EV
    stop = threading.Event()

    def watch():
        last = ""
        while True:
            # Sample once on shutdown too. A short final attempt can end between polls.
            finished = stop.wait(GATE_POLL_S if poll is None else poll)
            s = _gate_state(d)
            if s and s != last:
                last = s
                EV.emit("progress", name, step=f"gate {name}: gap loop {s}", state="running")
            if finished:
                return
    EV.emit("progress", name, step=f"gate {name}: gap loop start", state="running")
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        return fn()
    finally:
        stop.set()
        t.join(timeout=2)
        final = _gate_state(d)
        EV.emit("progress", name, step=f"gate {name}: gap loop end" + (f", last {final}" if final else ""), state="running")


def _gate_check(c, n, name, board, kinds, src=None, later=()):
    """PHASE3I B1: stage gate. The gap loop (gaps.close) scoped to `kinds` must end clean before the next stage runs.
    -> {"verdict": pass|packets|fail, "board": best board, "line", "next", "gate"}; the gate dir holds gaps.json and stop.json."""
    from . import gaps as GP, calllog as CL
    d = c.dir(n, "gate")
    att = CL.attempts_path(c.board_in) if CL.enabled() else None
    try:
        r = _gate_watched(d, name, lambda: GP.close(board, d, c.cons_path, c.cons, attempts=att, log=lambda m: None, kinds=kinds,
                                                    budget_min=float((c.cons.get("flow") or {}).get("gate_budget_min", 20))))   # PHASE3I F2
    except (Exception, SystemExit) as e:                    # noqa: BLE001 - an unmeasured gate must not pass
        return {"verdict": "fail", "board": board, "line": f"gate {name}: crashed {type(e).__name__}: {str(e)[:80]}", "next": [],
                "gate": {"kinds": kinds, "stop": "crashed", "dir": d}}      # M2: the caller reads res["gate"] on every path
    stop = r["stop"]
    if stop == "manifest_stale":                            # B1: refused input; the incumbent board stays
        return {"verdict": "fail", "board": board, "line": f"gate {name}: {r['reason']}"[:200], "next": r.get("diff", [])[:10],
                "gate": {"kinds": kinds, "stop": stop, "dir": d}}
    if src:
        _stamp_gate(d, src)                                 # H1: this verdict belongs to the stage input `src`
    verdict = "pass" if stop == "clean" else ("packets" if stop == "packets" else "fail")
    line = f"gate {name} ({', '.join(kinds)}): {stop}, opens {r['start']['opens']}->{r['end']['opens']}"
    pk = [p.get("packet") for p in r.get("packets") or [] if p.get("packet")]
    unans = verdict == "packets" and not GP.ai_answer_required(c.cons)          # [ai] answer = optional: defaults used, the flow goes on
    ua = {"ai_unanswered": _packet_ua(c, pk, [p.get("gap_id") or os.path.basename(p["packet"]) for p in r.get("packets") or [] if p.get("packet")],
                                      os.path.join(d, "ai"), "the next stage's gap loop")} if unans else {}
    pre = _preexisting_only(c, r, d, kinds)
    if pre:                                                 # re-net / incremental run: only gaps the input board already had
        return {"verdict": "warn", "board": r["best"], "gate": {"kinds": kinds, "stop": "preexisting", "dir": d, "preexisting": pre},
                "line": line.replace(f": {stop},", ": pre-existing,", 1) + f"; WARN {len(pre)} gap(s) already on the input board: {_deferred_line(pre)}", "next": []}
    rows = _defer_gate(r, d, later)
    if rows:                                                # only findings a later stage owns: the flow goes on
        return {"verdict": "warn", "board": r["best"], "line": line.replace(f": {stop},", ": deferred,", 1) + f"; carried to {', '.join(sorted({o for g in rows for o in GP.GATE_DEFER[g['kind']] if o in later}))}: {_deferred_line(rows)}",
                "next": [], "gate": {"kinds": kinds, "stop": "deferred", "dir": d, "deferred": rows}, **ua}
    if unans:
        return {"verdict": "warn", "board": r["best"], "line": line + "; " + ua["ai_unanswered"]["line"], "next": [],
                "gate": {"kinds": kinds, "stop": stop, "dir": d}, **ua}
    ok = None if (r.get("review_failed") or stop in SG.NO_ALLOW_STOPS) else SG.gate_allowed(c.cons, name, r.get("left"), later)
    if ok:                                                  # every row left is inside the owner's [go.<stage>] limit: the flow goes on
        _stamp_stop(d, {"allowed": ok[0], **({"deferred": ok[1]} if ok[1] else {})})
        return {"verdict": "warn", "board": r["best"], "next": [],
                "line": line.replace(f": {stop},", ": within the go limit,", 1) + f"; WARN left inside [go.{name}]: {_deferred_line(ok[0])}"
                        + (f"; carried: {_deferred_line(ok[1])}" if ok[1] else ""),
                "gate": {"kinds": kinds, "stop": "allowed", "dir": d, "allowed": ok[0], **({"deferred": ok[1]} if ok[1] else {})}}
    return {"verdict": verdict, "board": r["best"], "line": line, "gate": {"kinds": kinds, "stop": stop, "dir": d},
            "next": [] if verdict == "pass" else [f"gate {name}: the hs pairs above are not closed; the next stage does not run: {os.path.join(d, 'stop.json')}"]
            + [f"gate {name}: AI brief (agent lays copper in the session, then writes its done file): {p['brief']}"
               for p in r.get("packets") or [] if p.get("kind") == "session"]}


def _gate_measure(c, n, name, board, kinds, src=None, later=()):
    """A5: the gate verdict of `board` for `kinds` by measurement only (gaps.gate_measure). Same record shape as _gate_check."""
    from . import gaps as GP
    d = c.dir(n, "gate")
    try:
        r = GP.gate_measure(board, d, c.cons_path, c.cons, kinds=kinds)
    except (Exception, SystemExit) as e:                    # noqa: BLE001 - an unmeasured gate must not pass
        return {"verdict": "fail", "board": board, "line": f"gate {name}: crashed {type(e).__name__}: {str(e)[:80]}", "next": [],
                "gate": {"kinds": kinds, "stop": "crashed", "dir": d, "left": []}}
    if src:
        _stamp_gate(d, src)
    ok = r["stop"] == "clean"
    rows = _defer_gate(r, d, later)
    if rows:
        return {"verdict": "warn", "board": board, "line": f"gate {name} ({', '.join(kinds)}): deferred, {_deferred_line(rows)}", "next": [],
                "gate": {"kinds": kinds, "stop": "deferred", "dir": d, "left": [], "deferred": rows}}
    return {"verdict": "pass" if ok else "fail", "board": board,
            "line": f"gate {name} ({', '.join(kinds)}): {r['stop']}, {len(r['left'])} gap(s) in scope"
                    + (f", review source(s) failed: {', '.join(r['review_failed'])}" if r.get("review_failed") else "") + f", opens {r['start']['opens']}",
            "next": [] if ok else [f"gate {name}: {len(r['left'])} gap(s): {os.path.join(d, 'stop.json')}"],
            "gate": {"kinds": kinds, "stop": r["stop"], "dir": d, "left": r["left"], "review_failed": r.get("review_failed") or []}}


def _earlier_gate_defers(g):
    """--from run: an earlier stage's gate whose only findings are not connectivity (short / open-* / pair-open) does not stop a later
    stage: those gaps belong to the stage that was skipped, so they are reported and deferred. -> rows or None."""
    gt = g["gate"]
    left = gt.get("left") or []
    if g["verdict"] != "fail" or gt.get("stop") != "open" or gt.get("review_failed") or not left:
        return None
    from . import gaps as GP
    if any(r["kind"] in ("short", "pair-open") or str(r["kind"]).startswith("open-") or r["kind"] not in GP.ORDER for r in left):
        return None
    return list(left)


# A3: the one commit point. After `pairs` (which locks what it lays) a board carries a manifest of protected copper (boardwrite):
# every later stage output is verified against it before the next stage starts.  `tune` is the one sanctioned editor of pair legs (under
# its own DRC guard); it releases them and the locked scan after it protects the re-tuned copper again.
SEED_STAGES = ("pairs", "tune")
RELEASING_STAGES = ("tune", "close", "route", "critroute")   # critroute: crystal nets it re-laid from a clean start


def _pcbnew_state_guard(name, res):
    """After a stage that returned a board: one LoadBoard must still give a BOARD.  A board.Remove() of a discarded item leaves every later
    LoadBoard in the process a raw SwigPyObject (use Delete, or run the code in freshproc); without pcbnew nothing is checked."""
    p = res.get("board")
    if not p or not os.path.isfile(p) or res.get("verdict") not in ("pass", "warn"):
        return res
    try:
        import pcbnew
    except ImportError:
        return res
    try:
        lb = pcbnew.LoadBoard(p)
    except Exception:
        return res                                         # an unreadable board is the stage gates' business, not this check's
    kind = type(lb).__name__
    if lb is None or kind == "BOARD":                      # None: a stub / unparsable file (tests)
        return res
    return dict(res, verdict="fail", line=f"pcbnew in-process state broken after {name}: LoadBoard gave {kind}, not BOARD "
                f"(a Remove() of a discarded item? use Delete or fresh process); stage line was: {res.get('line', '')}")


def _call_stage(name, c, n, board):
    """B4: run one stage in a fresh interpreter (freshproc.run_stage); the pipeline process never touches pcbnew state a stage dirtied."""
    from . import freshproc
    return freshproc.run_stage(name, c, n, board, FUNCS)


def _commit_point(name, prev, res, cons=None):
    """-> res, refused (verdict fail, board = the last good one) when the stage output changes protected copper, adds duplicate copper or
    colliding item ids, or the input's manifest is stale; else the manifest follows the new board (boardwrite.commit).  The output may be
    the input path (a stage that edited its board in place): the sealed manifest is the baseline then."""
    from . import boardwrite as BW
    new = res.get("board")
    if not new or not os.path.isfile(new) or not os.path.isfile(prev):
        return res
    try:                                                                # copper on a layer the board does not have: in no fab output
        off = BW.offstack_copper(new)
        if off:                                                         # what the input already carried is not this stage's
            had = off if os.path.abspath(new) == os.path.abspath(prev) else BW.offstack_copper(prev)
            off = [x for x in off if x not in had]
    except Exception:                                                   # noqa: BLE001 - a board pcbnew cannot read is judged by the checks below
        off = []
    if off:
        what = ", ".join(sorted({f"{net or '(no net)'} on {lay}" for _k, net, lay in off})[:6])
        return dict(res, verdict="fail", board=prev, line=f"{name}: commit refused: {len(off)} copper item(s) on a layer this board does not have: {what}"[:200],
                    next=[f"{name}: output not adopted; give the stage only layers of the board's copper stack (pipeline.route_layers)"])
    if cons is not None and os.path.abspath(new) != os.path.abspath(prev):          # B1: new copper off its net contract (RF, rails, pairs)
        try:
            ct = BW.contract_check(prev, new, cons)
        except Exception as e:                                          # noqa: BLE001 - an unchecked commit must not pass
            ct = {"ok": False, "why": f"contract check crashed: {type(e).__name__}: {str(e)[:100]}"}
        if not ct["ok"] and ct.get("changed"):                          # w84: strip only the offending new items; the stage is not lost for a few nets
            try:
                st = BW.strip_contract(prev, new, cons)
                ct2 = BW.contract_check(prev, new, cons)
            except Exception:                                           # noqa: BLE001 - the refusal stands
                st, ct2 = None, ct
            if ct2["ok"] and st["removed"]:
                res = dict(res, line=(res.get("line") or "") + f"; contract: stripped {st['removed']} off-contract item(s) on {', '.join(sorted(st['nets']))} (left open)")
                ct = ct2
        if not ct["ok"]:
            return dict(res, verdict="fail", board=prev, line=f"{name}: commit refused: {ct['why']}"[:200],
                        next=[f"{name}: output not adopted ({ct['why'][:150]}); the net stays open with its gap, never off its contract"])
    man = BW.load_manifest(prev)
    if not man["nets"] and name not in SEED_STAGES:
        return res                                                      # nothing protected yet
    if not man["nets"]:
        try:                                                            # first seeding point: a board pcbnew cannot read has nothing to protect
            import pcbnew
            if pcbnew.LoadBoard(new) is None:
                return res
        except Exception:                                               # noqa: BLE001
            return res
    rel = set(res.get("released") or ()) if name in RELEASING_STAGES else set()      # these stages release the pairs they re-laid, not the manifest
    complete = {x: f"pair {p}/{q}" for p, q in res.get("complete_pairs") or [] for x in (p, q)}
    for x in rel & set(man["nets"]):                                    # a released pair is protected again at its new copper
        if man["nets"][x].get("why") != "locked":
            complete.setdefault(x, man["nets"][x].get("why", "kept"))
    try:
        v = BW.commit(prev, new, new, release=rel, complete=complete, reason=name, manifest=man,
                      allow=res.get("authorized") if name in ("trace-finish", "close") else None)      # B8: trace-finish writes only the items it names; close: the via items its unseal rung moved (D71gn)      # the stage ran: items decide, not the sha
    except Exception as e:                                              # noqa: BLE001 - an unchecked commit must not pass
        return dict(res, verdict="fail", board=prev, line=f"commit check crashed: {type(e).__name__}: {str(e)[:100]}",
                    next=[f"{name}: output not adopted"])
    if not v["ok"]:
        return dict(res, verdict="fail", board=prev, line=f"{name}: commit refused: {v['why']}"[:200],
                    next=[f"{name}: output not adopted ({v['why'][:150]}); release the pair explicitly (boardwrite.release) to re-lay it"])
    return res


def _set_aside_evidence(c, stages, i0, board):
    """B1: an allowed manifest re-seed changed the input: the gate directories of every stage from `i0` on are set aside (`.stale-<sha>`),
    never reused as evidence for the new input."""
    sha = _file_sha1(board)[:10]
    for k in range(i0, len(stages)):
        gd = os.path.join(c.work, f"{k + 1}-gate")
        if os.path.isdir(gd):
            os.rename(gd, gd + ".stale-" + sha)
            print(f"pipeline: gate evidence of {stages[k]} set aside ({os.path.basename(gd)}.stale-{sha})", flush=True)


def st_pairs(c, n, board):
    """differential pairs laid by construction and locked (pairs.py); never blocks: an unlaid pair stays with the router."""
    from . import pairs as PR, critroute as CR, calllog
    rf = None
    # A standalone pair stage can have no RF context. Keep it independent of
    # the whole-board prepass and its open-net scan in that case.
    if PR.params(c.cons)["enabled"] and (c.cons or c.spec or getattr(c, "cons_path", None)):
        rf = CR.rf_first(board, os.path.join(c.dir(n, "pairs"), "rf-first.kicad_pcb"), getattr(c, "cons_path", None), c.cons, c.spec,
                         calllog.attempts_path(board))
    res = PR.stage(c, n, rf["board"] if rf else board)
    if rf and rf["kept"]:
        res.setdefault("board", rf["board"])
        res["line"] = f"rf first: {', '.join(sorted({k['net'] for k in rf['kept']}))} on one layer; " + str(res.get("line") or "")
    return res


def st_placetour(c, n, board):
    """placement tournament judged by KRT (placetour.py); skipped unless [placetour] enabled = true."""
    from . import placetour as PT
    return PT.stage(c, n, board)


def st_lookahead(c, n, board):
    """ghost-route demand, reserved channels and the lock tournament (lookahead.py); skipped unless [lookahead] enabled."""
    from . import lookahead as LA
    return LA.stage(c, n, board)


FUNCS = {"pour-tie": st_pour_tie, "pairs": st_pairs, "lookahead": st_lookahead, "placetour": st_placetour, "critroute": st_critroute, "ready": st_ready, "modules": st_modules, "floorplan": st_floorplan, "fanout": st_fanout, "plan-route": st_plan_route, "relieve": st_relieve,
         "floorplan-check": st_floorplan_check, "anchor-check": st_anchor_check, "place": st_place,
         "route-ready": st_route_ready, "route": st_route, "close": st_close, "tune": st_tune, "trace-finish": st_trace_finish, "silk": st_silk, "review": st_review}


# ------------------------------------------------------------------ connectivity invariant + ledger
STAGE_EXPECT = {"fanout": ("marks",)}   # stage -> declared connectivity changes (audit.connectivity_diff); no pipeline stage re-nets


class _Ledger:
    """Per stage: pad -> net / footprint identity invariant on the stage's board (FAIL on an undeclared change), and a
    ledger W/<n>-<stage>/ledger.{json,txt} + one line per stage in W/LEDGER.txt. A run that ends before the last stage of
    its flow gets an explicit INCOMPLETE marker with the remaining stages."""

    def __init__(self, work, stages, i0):
        self.work, self.stages, self.i0 = work, stages, i0
        self.path = os.path.join(work, "LEDGER.txt")
        self.cache = {}
        with open(self.path, "a") as fh:
            fh.write(f"--- run {time.strftime('%Y-%m-%d %H:%M:%S')} from {stages[i0]}\n")

    def _snap(self, board):
        from . import audit as AU
        key = (os.path.abspath(board), os.stat(board).st_mtime_ns, os.stat(board).st_size)
        if key not in self.cache:
            self.cache = {key: AU.snapshot(board)}          # keep one: the next stage's "before"
        return self.cache[key]

    def before(self, board):
        try:
            self.b, self.bpath, self.err = self._snap(board), board, None
        except Exception as e:                               # noqa: BLE001 - unreadable input: the stage cannot pass
            self.b, self.bpath, self.err = None, board, f"{type(e).__name__}: {e}"
            print(f"guard: UNCHECKED - input board unreadable ({board}): {self.err}", file=sys.stderr)

    def after(self, name, n, res):
        from . import audit as AU
        out = res.get("board") or self.bpath
        d = os.path.join(self.work, f"{n}-{name}")
        os.makedirs(d, exist_ok=True)
        if not out or not os.path.exists(out):
            rec, line = {"step": name, "ok": None, "note": "no board output"}, f"{name}: no board output"
        else:
            # an unreadable input or output means the invariant was NOT checked: recorded, and the stage fails
            reason = None
            if self.b is None:
                reason = f"input board unreadable: {self.err}"
            else:
                try:
                    a = self._snap(out)
                except Exception as e:                       # noqa: BLE001
                    reason = f"output board unreadable ({out}): {type(e).__name__}: {e}"
            if reason:
                rec, line = {"step": name, "ok": False, "unchecked": reason}, f"{name}: guard: UNCHECKED - {reason}"
                res["verdict"] = "fail"
                res["line"] = f"guard UNCHECKED: {reason}"
                res["next"] = [reason, os.path.join(d, "ledger.json")]
                print(f"guard: UNCHECKED - {reason}", file=sys.stderr)
            else:
                diff = AU.connectivity_diff(self.b, a, STAGE_EXPECT.get(name, ()))
                rec, line = AU.ledger(name, self.b, a, diff, {"verdict": res["verdict"]})
                if not diff["ok"] and res["verdict"] not in ("fail", "blocked"):
                    res["verdict"] = "fail"
                    res["line"] = f"connectivity changed ({len(diff['violations'])}): " + "; ".join(diff["violations"][:2])
                    res["next"] = diff["violations"][:5] + [os.path.join(d, "ledger.json")]
            line = f"{line}  verdict {res['verdict']}"
        with open(os.path.join(d, "ledger.json"), "w") as fh:
            json.dump(rec, fh, indent=1)
        with open(os.path.join(d, "ledger.txt"), "w") as fh:
            fh.write(line + "\n")
        with open(self.path, "a") as fh:
            fh.write(f"[{n}] {line}\n")

    def finish(self, done):
        """`done` = index of the last stage that completed. -> INCOMPLETE text or ''."""
        rest = self.stages[done + 1:]
        if not rest:
            msg = "COMPLETE: every stage of the flow ran"
        else:
            msg = "INCOMPLETE - do not treat as done; remaining: " + ", ".join(rest)
        with open(self.path, "a") as fh:
            fh.write(msg + "\n")
        return "" if not rest else msg


# ------------------------------------------------------------------ driver
def _silk_version_line(c, board):
    """A revision copy still carrying the old version on its silkscreen: say so before any stage runs."""
    try:
        from . import silk as SK
        from . import constraints as C
        cons = C.load(c.cons_path) if c.cons_path else {}
        if not SK.settings(cons)["enabled"]:
            return
        sc, cfg, f = SK.run_check(board, cons, spec=c.spec)
        for x in f:
            if x["code"] in ("SILK_VERSION_STALE", "SILK_TITLE_MISSING"):
                print(f"silk: {x['level']} {x['code']} {x['msg']}", flush=True)
    except Exception:                                    # noqa: BLE001 - advisory
        pass


def _stamp_not_ready(stage_dir, reasons):
    """every status file of a stage run on a NOT READY board says so."""
    import glob
    for p in glob.glob(os.path.join(stage_dir, "*.status.json")):
        try:
            d = json.load(open(p))
            d["not_ready"] = reasons
            json.dump(d, open(p, "w"))
        except (OSError, ValueError):
            pass


def _apply_lock_at(a, work, board):
    from . import lockat as LA, constraints as C_
    return LA.stage(board, C_.load(a.constraints), os.path.join(work, "0-lock"), "pipeline", name="board", copy=_sidecar)


_EV_ENV = ("FLUXPLACE_EVENTS", "FLUXPLACE_RUN", "FLUXPLACE_STAGE", "FLUXPLACE_NESTED", "FLUXPLACE_ROUTER_DIR", "FLUXPLACE_ROUTER_PY")


def _ev_call(fn, *args, **kw):
    """Event-stream hook: never raises (docs/EVENTS-CONTRACT.md)."""
    try:
        return fn(*args, **kw)
    except Exception:
        return None


def _ev_begin(a, work):
    from . import events as EV, snapshot as SN
    parent = os.environ.get(EV.ENV_FILE)
    nested = bool(parent)            # a pipeline started by a parent run (lookahead ghosts / candidates)
    if nested:
        os.environ["FLUXPLACE_NESTED"] = "1"
        EV.emit_to(parent, "log", level="info", text=f"nested run {work}", src="nested")
    EV.init(work)
    SN.set_active(SN.Snapper(work))
    try:
        st = load_state(work) or {}
        board = os.path.abspath(a.board) if getattr(a, "board", None) else st.get("board0") or st.get("board")
        flow = getattr(a, "flow", None) or st.get("flow") or "classic"
        feats = {}
        if board and os.path.exists(board):
            from . import routediag as RD
            B = RD.load(board)
            area = max(1e-9, (B["bbox"][2] - B["bbox"][0]) * (B["bbox"][3] - B["bbox"][1]))
            feats = {"components": len(B["parts"]), "nets": len({p["net"] for p in B["pads"] if p["net"]}),
                     "pads": len(B["pads"]), "layers": len(B["copper"]), "area_mm2": round(area, 1),
                     "density": round(len(B["pads"]) / area, 4)}
        stages = list(FLOWS.get(flow, STAGES))
        fr, to = getattr(a, "from_stage", None), getattr(a, "to_stage", None)     # EV1: which stages this run skips
        i0 = stages.index(fr) if fr in stages else 0
        i1 = stages.index(to) if to in stages else len(stages) - 1
        skipped = stages[:i0] + stages[i1 + 1:]
        EV.emit("run_start", board=board, flow=flow, stages=stages, features=feats, nested=nested,
                from_stage=stages[i0] if stages else None, to_stage=stages[i1] if stages else None, skipped=skipped)
        from . import eta as ETA
        ETA.set_run(feats, stages)
        board_in = st.get("board0") or board             # the input board: may live outside W
        if getattr(a, "board", None):
            board_in = os.path.abspath(a.board)
        _ev_write_run(work, {"run": os.environ.get("FLUXPLACE_RUN"), "board": board, "board_in": board_in,
                             "flow": flow,
                             "stages": stages, "from_stage": stages[i0] if stages else None,
                             "to_stage": stages[i1] if stages else None, "skipped": skipped,
                             "features": feats, "nested": nested, "started": time.time(),
                             "ended": None, "verdict": None})
    except Exception:
        pass


def _ev_write_run(work, obj):
    tmp = os.path.join(work, "run.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.replace(tmp, os.path.join(work, "run.json"))


def _ev_end(work, rc, t0, board):
    from . import events as EV, snapshot as SN
    verdict = {0: "pass", 1: "fail", 3: "questions", 5: "packets"}.get(rc, "error" if rc else "pass")
    EV.emit("run_end", verdict=verdict, secs=round(time.time() - t0, 1), board=board)
    try:
        with open(os.path.join(work, "run.json"), encoding="utf-8") as fh:
            obj = json.load(fh)
        obj.update(ended=time.time(), verdict=verdict)
        _ev_write_run(work, obj)
    except Exception:
        pass
    SN.set_active(None)


def _ev_stage(kind, i, name, **kw):
    from . import events as EV
    EV.emit(kind, stage=name, n=i, name=name, **kw)
    if kind == "stage_start":
        from . import eta as ETA, liveview as LV
        ETA.stage_start(name)
        LV.narrate(name, LV.START_TEXT.get(name) or f"Running the {name} stage. Done when it reports pass or fail.", "start")


def _ev_stage_end(i, name, res, board, secs):
    from . import events as EV, snapshot as SN
    metrics = None
    if board and os.path.exists(board) and SN.active_take(board, "stage_end", force=True):
        metrics = SN.active_metrics()       # the forced stage-end snapshot's board metrics
    EV.emit("stage_end", stage=name, n=i, name=name, verdict=res.get("verdict"),
            line=str(res.get("line", ""))[:400], secs=round(secs, 1), board=board, metrics=metrics)
    from . import eta as ETA, liveview as LV
    ETA.stage_end(name, secs, res.get("verdict"))
    line_part = f" {str(res.get('line', ''))[:200]}." if res.get("line") else ""
    LV.narrate(name, f"{name} finished: {res.get('verdict')}.{line_part} Took {secs:.1f} s.", "end")


def _link_lib(workdir, board):
    """Symlink workdir/lib to the project lib (nearest ancestor of board holding lib/3dmodels).

    Stage boards sit at <workdir>/<stage>/board.kicad_pcb, so ${KIPRJMOD}/../lib resolves to <workdir>/lib.
    -> link path, or None when no project lib is found or the link cannot be made.
    """
    d = os.path.dirname(os.path.abspath(board))
    found = None
    for _ in range(8):
        if os.path.isdir(os.path.join(d, "lib", "3dmodels")):
            found = d
            break
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    if found is None:
        return None
    target = os.path.realpath(os.path.join(found, "lib"))
    link = os.path.join(workdir, "lib")
    if os.path.lexists(link):
        return link
    try:
        os.symlink(target, link)
    except OSError as e:
        print(f"pipeline: lib link not made ({e})", flush=True)
        return None
    return link


RENET_FROM = ("route-ready", "critroute", "route")        # a run that starts here meets a board routed before a netlist change


def _scope_add(c, nets):
    """Nets the route stage may touch on a routed board (state `route_scope`): released re-net nets and the nets of new parts.  Valid for this
    run's lineage only (`input` = the BOARD argument it started from); krtchain.renet_scope reads it."""
    sc = c.state.setdefault("route_scope", {"input": os.path.abspath(c.a.board) if getattr(c.a, "board", None) else None, "nets": []})
    sc["nets"] = sorted(set(sc["nets"]) | set(nets))


def _decide_packets(c, work, name, qs):
    """Owner packets (packets.question rows) through the AI decider.  The stage already ran with accept-open; a decided
    "change" cannot be applied by the flow (it edits board size / stackup / a fixed constraint), so it is logged as a
    proposal and the run goes on.  -> the questions still open ([] whenever the decider is on)."""
    from . import decider as DC_
    for q in qs:
        d = DC_.decide(q, [q["found"]], c.cons, work)
        c.answers[q["id"]] = "accept-open"
        print(f"pipeline: {name}: DECIDED {q['id']} = {d['choice']} ({d['by']}{'' if d['reasoned'] else ', default, not reasoned'})"
              + (" - proposal only, the flow continues accept-open: " + d["rationale"][:160] if d["choice"] != "accept-open" else ""), flush=True)
    return []


def _pinswap_entry(c, work, board, st):
    """[pinswap] at pipeline entry: a sealed group pad is settled (answers, else the AI decider, else left open for the stages'
    own question) and each decided move re-nets the pads into `0-pinswap/`; the route entry's re-net strip handles old copper."""
    from . import boardwrite as BW_, pinswap as PS_, questions as QS_, routediag as RD_
    S = QS_.Session(board, c.cons, c.answers, False, "pinswap")
    S.log_dir = work                                                      # the decision log stays in the run folder
    try:
        PS_.ask(S, RD_.load(board), c.cons, c.spec)
    except Exception as e:                                                # noqa: BLE001 - the stages ask the question themselves
        print(f"pipeline: pinswap check skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
        return board
    for d in S.decided:
        print(f"pipeline: DECIDED {d['id']} = {d['choice']} ({d['by']}{'' if d['reasoned'] else ', default, not reasoned'})", flush=True)
    c.answers.update(S.used)
    mv = PS_.moves(S.used)
    out = os.path.join(work, "0-pinswap", "board.kicad_pcb")
    nets = PS_.apply_board(board, out, mv)
    if not nets:
        return board
    _sidecar(board, out)
    v = BW_.commit(board, out, out, release=nets, reason="pinswap", log=print)
    if not v["written"]:
        print(f"pipeline: pinswap re-net refused: {v['why']}", flush=True)
        return board
    st["pinswap"] = mv
    if c.spec is not None and c.spec_path:                               # the spec follows the board; the schematic gets a change list
        from . import partsgate as PG_
        rows = PS_.change_list(c.spec, mv)
        _c, spec2 = S.apply(c.cons, c.spec)
        shutil.copy(c.spec_path, c.spec_path + ".bak-pinswap")
        PG_._write_json(c.spec_path, spec2)
        c.spec = spec2
        with open(os.path.join(work, "0-pinswap", "schematic-changes.json"), "w") as fh:
            json.dump({"spec": os.path.abspath(c.spec_path), "moves": rows}, fh, indent=1)
        print("pipeline: pinswap: spec updated (" + ", ".join(f"{r['ref']}.{r['from_pin']}->{r['to_pin']} {r['net']}" for r in rows)
              + "); schematic change list 0-pinswap/schematic-changes.json", flush=True)
    _scope_add(c, nets)
    st["board"] = out
    return out


def _specsync_entry(c, work, board, st):
    """`[specsync] sch = "x.kicad_sch"` (path relative to the constraints file): the spec follows the schematic and the board
    before any stage judges against it.  A schematic/board net disagreement is a real defect: exit 2, nothing written."""
    from . import specsync as SY_
    cfg = c.cons["specsync"]
    sch = cfg.get("sch") if isinstance(cfg, dict) else None
    if not sch:
        print("pipeline: specsync: [specsync] sch is not set (exit 2)", flush=True)
        return 2
    if not os.path.isabs(sch) and c.cons_path:
        sch = os.path.join(os.path.dirname(c.cons_path), sch)
    d, rc = SY_.sync(board, sch, c.spec_path, write=True, log=lambda m: print("pipeline: specsync: " + m, flush=True),
                      ds_dir=((c.cons.get("docs") or {}).get("datasheets")))
    st["specsync"] = {"errors": d["errors"], "fails": d["fails"], "changes": {k: len(v) for g in ("parts", "nets") for k, v in d[g].items()}}
    if rc == 2:
        print("pipeline: specsync: schematic and board disagree (exit 2, no stage started)", flush=True)
        return rc
    c.spec = _BD.load_spec(c.spec_path)
    return 0


def _lock_joined(work, board, st, placed):
    """Incremental entry: the shipped track/via copper of the nets the new parts (`placed`) join is locked into `0-join/` (boardtext.lock_nets).
    Those nets enter the route scope whole, and a rail among them was re-laid by the rail steps far from the change; locked copper is what
    those steps and the manifest keep (it may grow, not move or vanish).  -> the board to go on with (the input when nothing was locked)."""
    from . import boardtext as BT_, boardwrite as BW_, routediag as RD_
    try:
        B = RD_.load(board)
        nets = {q["net"] for q in B["pads"] if q["ref"] in placed and q["net"]}
        join = sorted(nets & ({s["net"] for s in B["segs"]} | {v["net"] for v in B["vias"]}))
        if not join:
            return board
        with open(board, errors="surrogateescape") as fh:
            text, n = BT_.lock_nets(fh.read(), set(join))
    except Exception as e:                                                # noqa: BLE001 - a board that cannot be read is the stages' business
        print(f"pipeline: join lock skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
        return board
    if not n:
        return board
    out = os.path.join(work, "0-join", "board.kicad_pcb")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", errors="surrogateescape") as fh:
        fh.write(text)
    _sidecar(board, out)
    v = BW_.commit(board, out, out, reason="join lock", log=print)
    if not v["written"]:
        print(f"pipeline: join lock refused: {v['why']}", flush=True)
        return board
    st["joined"] = {"nets": join, "locked": n}
    print(f"pipeline: incremental: {n} shipped item(s) of {len(join)} net(s) the new parts join are locked "
          f"({', '.join(join[:6])}{' ...' if len(join) > 6 else ''}): they may grow, not move ({out})", flush=True)
    return out


def _renet_entry(c, work, board, st, near=(), open_pads=False):
    """Route-entry check: copper that touches a pad of another net (a re-net after routing) is stripped with its dangling strands into
    `0-renet/`, the affected nets (and the partner leg of a stripped pair leg) lose their protection and are routed like any open net.  No mismatch: the board is returned untouched."""
    from . import boardwrite as BW_, renet as RN_
    out = os.path.join(work, "0-renet", "board.kicad_pcb")
    try:
        rep = RN_.apply(board, out, c.cons, near, open_pads)
    except Exception as e:                                                # noqa: BLE001 - a board pcbnew cannot read is the stages' business
        print(f"pipeline: re-net check skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
        return board
    if not rep:
        return board
    _sidecar(board, out)
    v = BW_.commit(board, out, out, release=rep["release"], reason="re-net", log=print)
    if not v["written"]:
        raise SystemExit(f"pipeline: re-net strip refused: {v['why']}")
    BW_.release(out, rep["release"], "re-net")                 # commit() re-protects every net's locked items; a released net's leftovers are re-laid with it
    c.answers.setdefault("rip-existing", "never")             # the kept copper stays: routing only adds (an owner --answer wins)
    if near or open_pads:
        from . import opengate as OG_
        try:
            OG_.refill(out)                                   # the stripped via/track leaves its old clearance cut-out in the zone fill
        except Exception as e:                                # noqa: BLE001 - the zones stay as they were; DRC says so later
            print(f"pipeline: zone refill after the re-net strip skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
    st["renet"] = dict(rep, pads=rep["pads"][:12], removed=dict(list(rep["removed"].items())[:12]))
    st["renet"].pop("release")
    _scope_add(c, rep["release"])
    st["board"] = out
    print(f"pipeline: re-net: {rep['items']} item(s) stripped from {len(rep['nets'])} net(s) at pad(s) {', '.join(rep['pads'][:8])}; "
          f"they are routed as open nets ({out})", flush=True)
    return out


def _from_on_original_input(from_stage, board, st, stages):
    """--from a later stage given the run's original input board while the workdir already holds later stage output:
    the stage would start over on the unrouted input. Returns the refusal text, or None."""
    if not (from_stage and board and st and st.get("board0") and st.get("board")):
        return None
    if os.path.abspath(board) != os.path.abspath(st["board0"]) or os.path.abspath(st["board"]) == os.path.abspath(st["board0"]):
        return None
    i = stages.index(from_stage) if from_stage in stages else 0
    done = [n for n in (st.get("stages") or {}) if n in stages and stages.index(n) < i]
    if not done:
        return None
    return (f"pipeline: --from {from_stage} would start from the run's original input {st['board0']}, "
            f"but this workdir already ran {', '.join(done)}; its last output is {st['board']} (stage {st.get('stage')}). "
            f"Omit --from to resume, or give that board as the input.")


def _classify_update(a, stages):
    """A BOARD that already carries routed copper and no explicit --from is an update (new schematic/BOM on a shipped board): classify it
    against its own copper and pads and pick the entry stage.  New parts off the outline -> incremental floorplan (the re-net and swap
    strips run inside it); pads whose net changed -> route (the re-net entry, scoped to those nets); nothing electrical changed and no
    opens -> silk.  -> {"from", "line", ...} or None (no copper, nested run, unreadable board, open connections: today's whole flow)."""
    if not getattr(a, "board", None) or os.environ.get("FLUXPLACE_NESTED") or not os.path.isfile(a.board):
        return None
    from . import renet as RN_, routediag as RD_, constraints as C_
    try:
        B = RD_.load(a.board)
        cl = RN_.classify(B, (C_.load(a.constraints) or {}) if a.constraints else {})
    except Exception as e:                                                # noqa: BLE001 - detection is advisory
        print(f"pipeline: update classification skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
        return None
    if not cl:
        return None
    if cl["new"]:
        start = "floorplan"
    elif cl["renet_nets"]:
        start = "route"
    elif _open_count(a.board, B) == 0:
        start = "silk"
    else:
        print("update: routed board with open connections, not classified: whole flow", flush=True)
        return None
    if start not in stages:
        return None
    scope = "no placement/route stages" if start == "silk" else f"scope {len(cl['scope'])} nets"
    line = f"update: re-net {len(cl['renet_nets'])} nets, {len(cl['new'])} new parts, swaps found at the seat -> from {start}, {scope}"
    return {**cl, "from": start, "line": line}


def _retune_relaid(c, work, board, st, n, later):
    """Re-net / incremental run (state `route_scope`): the route re-laid the scope's nets, and the `tune` stage is not in this run (or was skipped as
    incremental), so a pair the route re-laid is never length-matched.  Runs the tune stage on the diff pairs the scope touches (other pairs and
    all other copper untouched; `needs_reroute` pairs are re-laid whole, else length-tuned as they stand).  -> the tuned board, or `board`."""
    sc = (st or {}).get("route_scope")
    if not sc or not os.path.isfile(board):
        return board
    from . import boardtext as BT, graph as G
    src = open(board, errors="surrogateescape").read()
    names = {BT.net_name(b) for _i, _j, _k, b in BT.scan(src)} - {None}
    masters = sorted(m for s_, m in G.diff_pairs(names).items() if s_ in sc["nets"] or m in sc["nets"])
    if not masters:
        return board
    os.environ["FLUXPLACE_TUNE_ONLY"] = ",".join(masters)
    try:
        res = _exec_stage(c, f"{n}b", "tune", board, later)
    finally:
        os.environ.pop("FLUXPLACE_TUNE_ONLY", None)
    print(f"pipeline: re-laid pairs tuned ({', '.join(masters)}): {res['verdict']} - {_clip(res.get('line', ''), 120)}", flush=True)
    st["retune"] = {"pairs": masters, "verdict": res["verdict"], "line": res.get("line", "")}
    save_state(work, st)
    return res["board"] if res["verdict"] in ("pass", "warn") and res.get("board") else board


def _no_new_gaps(c, n, name, board, res):
    """gaps.no_new_kinds: a stage output with a gap row of these kinds that its input `board` did not have fails the stage (the output
    stays the stage board, for the repair).  One measure of the output; the input is measured only when the output has such rows."""
    from . import gaps as GP
    kinds = GP.no_new_kinds(c.cons, name)
    out = res.get("board")
    if not kinds or res["verdict"] not in ("pass", "warn") or not out or os.path.abspath(out) == os.path.abspath(board):
        return res
    d = c.dir(n, "gate")
    try:
        left = GP.gate_measure(out, os.path.join(d, "no-new-out"), c.cons_path, c.cons, kinds=kinds)["left"]
        new = GP.split_preexisting(left, GP.gate_measure(board, os.path.join(d, "no-new-in"), c.cons_path, c.cons, kinds=kinds)["left"])[0] if left else []
    except (Exception, SystemExit) as e:                    # noqa: BLE001 - an unmeasured gate must not pass
        return dict(res, verdict="fail", line=f"gate {name}: new-gap measure crashed {type(e).__name__}: {str(e)[:80]}", next=[])
    if not new:
        return res
    with open(os.path.join(d, "no-new.json"), "w") as fh:
        json.dump({"kinds": kinds, "new": new}, fh, indent=1, default=str)
    return dict(res, verdict="fail", line=f"gate {name}: {len(new)} new {'/'.join(kinds)} gap(s) the stage input did not have: {_deferred_line(new)}"[:200],
                next=[f"gate {name}: {g.get('evidence') or g['id']}"[:160] for g in new[:4]] + [os.path.join(d, "no-new.json")])


def _exec_stage(c, n, name, board, later=()):
    """THE stage executor (the pipeline loop and tests/golden both call it): stage function (or the reused gate board), then the A3
    commit point, the pcbnew state guard and the stage gate. `later` = the stages still to run (gate deferral). -> the stage result."""
    from . import gaps as GP
    gd = c.dir(n, "gate")
    gk = GP.gate_kinds(c.cons, name)
    best_g = os.path.join(gd, "best.kicad_pcb")
    if gk and _gate_reusable(gd, board):              # PHASE3I F2 + H1: packets answered for this input; not re-run
        rp = os.path.join(gd, "resume.kicad_pcb")
        for ext in ("", ".kicad_pro", ".kicad_dru"):
            if os.path.exists(best_g + ext):
                shutil.copy2(best_g + ext, rp + ext)
        res = {"verdict": "pass", "line": f"{name}: stage not re-run; gate re-checked on the gate's best board", "board": rp}
    else:
        if gk and os.path.isdir(gd) and os.listdir(gd):
            # H1: a gate dir not written for this input is set aside (its ai/ answers are kept), never reused
            os.rename(gd, gd + ".stale-" + _file_sha1(board)[:10])
            gd = c.dir(n, "gate")
        from . import liveview as LV
        with LV.watching(name):                            # N12: a heartbeat line every few seconds while the stage works
            res = _call_stage(name, c, n, board)   # B4: the one stage call site (fresh interpreter, [flow] timeout)
        res.setdefault("verdict", "pass")
        if res["verdict"] in ("pass", "warn"):
            res = _commit_point(name, board, res, c.cons)   # A3 (+B1 contract check): only a stage that ran (a reused gate board was verified by close)
    res.setdefault("verdict", "pass")
    res = _pcbnew_state_guard(name, res)                   # a stage that broke pcbnew in this process fails here, named
    res = _placement_collision_gate(c, n, name, res)       # w83: a placement stage ends without a collision FAIL (legalised or failed, named)
    res = _placement_class_report(c, n, name, res)         # readychecks T2: the placement classes, counted into the stage line
    if res["verdict"] in ("pass", "warn") and gk:          # PHASE3I B1: a gated stage hands on only a clean scope
        g = _gate_check(c, n, name, res.get("board") or board, gk, src=board, later=later)
        res.update(verdict=g["verdict"], line=g["line"], next=g["next"], board=g["board"], gate=g["gate"])
        if g["verdict"] == "packets":
            res["gate_packets"] = True
    return _no_new_gaps(c, n, name, board, res)


def run(a):
    """Execute the stage range. -> exit code (0 ok, 1 stopped on fail/blocked). Emits the event stream."""
    work = os.path.abspath(a.workdir)
    os.makedirs(work, exist_ok=True)
    if getattr(a, "board", None):
        _link_lib(work, a.board)
    saved = {k: os.environ.get(k) for k in _EV_ENV}
    from . import codefreeze as CF
    pre_pythonpath, pre_path, pre_frozen = os.environ.get("PYTHONPATH"), list(sys.path), os.environ.get(CF.ENV)
    if not getattr(a, "status", False):
        a.code = CF.freeze(work)                      # every child and lazy import of this run reads <work>/.code, not the checkout
        print(f"pipeline: code {a.code['sha'][:12]}{' +dirty' if a.code['dirty'] else ''} frozen at {a.code['dir']}", flush=True)
    t0 = time.time()
    _ev_call(_ev_begin, a, work)
    rc = 1
    try:
        rc = _run(a)
        return rc
    finally:
        _ev_call(_ev_end, work, rc, t0, os.path.abspath(a.board) if getattr(a, "board", None) else None)
        if pre_frozen is None and getattr(a, "code", None):
            CF.release(pre_pythonpath, pre_path)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _run(a):
    """Execute the stage range (body of run())."""
    work = os.path.abspath(a.workdir)
    os.makedirs(work, exist_ok=True)
    st = load_state(work)
    if a.status:
        print(format_status(st))
        return 0
    flow = getattr(a, "flow", None) or (st or {}).get("flow") or "classic"
    STAGES_ = list(FLOWS[flow])
    if a.constraints and "plan-route" in STAGES_ and "relieve" not in STAGES_:
        from . import constraints as C_relieve
        if bool(((C_relieve.load(a.constraints) or {}).get("relieve") or {}).get("enable", False)):
            # default off: existing pipelines are unchanged. Before fan-out: the predictor sees a copper-free placement.
            if "fanout" in STAGES_:
                STAGES_.insert(STAGES_.index("fanout"), "relieve")
            else:
                STAGES_.insert(STAGES_.index("plan-route") + 1, "relieve")
    stale = _from_on_original_input(a.from_stage, a.board, st, STAGES_)
    if stale:
        raise SystemExit(stale)
    rp = None if a.from_stage or getattr(a, "status", False) else SG.resume_point(work, st, STAGES_, os.path.abspath(a.board) if a.board else (st or {}).get("board0"))
    if rp and rp[0] < len(STAGES_):
        a.from_stage = STAGES_[rp[0]]
        st["board"], a.board = rp[1], None
        print(f"pipeline: resume at {a.from_stage} (stages 1..{rp[0]} passed, input sha {SG.board_sha(rp[1])})", flush=True)
    upd = None if a.from_stage else _classify_update(a, STAGES_)
    if upd:
        a.from_stage = upd["from"]
        print(upd["line"], flush=True)
    first = a.from_stage or STAGES_[0]
    last = a.to_stage or STAGES_[-1]
    i0, i1 = STAGES_.index(first), STAGES_.index(last)
    if i0 > i1:
        raise SystemExit(f"pipeline: --from {first} is after --to {last}")
    router = None
    routing = "route" in STAGES_[i0:i1 + 1]
    if routing:
        from . import routefr as FR, constraints as C_
        want = getattr(a, "router", None)
        if not want:
            try:
                want = ((C_.load(a.constraints) or {}).get("route") or {}).get("router") if a.constraints else None
            except Exception:                           # noqa: BLE001 - the stage reports a bad constraints file
                want = None
        a.route_mode = "krt-whole" if str(want or "").lower() == "krt-whole" else None
        if a.route_mode:
            want = "krt"
        try:
            a.router_name, a.fr_loc, note = FR.choose(want or "krt", getattr(a, "freerouting_jar", None), getattr(a, "java", None))
        except (RuntimeError, ValueError) as e:
            raise SystemExit(f"pipeline: {e}")
        if note:
            print("pipeline: " + note, flush=True)
    # every run exports its router, not only one that contains the route stage: the gate / close rungs resolve it from the
    # environment (routerloc.resolve()), and a `--from close` resume repaired with the newest install instead of the run's
    # --router-dir (W16 route-11 resume: route 0.24.1, rungs 0.23.9).  No flag on a resume: the router the route stage recorded.
    from . import routerloc as RL
    rec = ((st or {}).get("stages", {}).get("route") or {}).get("router") or {}
    try:
        router = RL.resolve(getattr(a, "router_dir", None) or (None if routing else rec.get("dir")),
                            getattr(a, "router_py", None) or (None if routing else rec.get("py")))
        a.router_dir, a.router_py = router["dir"], router["py"]
        os.environ[RL.ENV_DIR], os.environ[RL.ENV_PY] = router["dir"], router["py"]
    except RuntimeError as e:
        if routing and a.router_name != "freerouting":
            raise SystemExit(f"pipeline: {e}")
        if routing:
            print(f"pipeline: {e} -- Freerouting only: no hybrid finish, no escalation ladder", flush=True)
            a.router_dir = a.router_py = None
        elif getattr(a, "router_dir", None) or getattr(a, "router_py", None):
            raise SystemExit(f"pipeline: {e}")           # an explicit router that does not exist is never replaced silently
    if i0 == 0:
        if not a.board:
            raise SystemExit("pipeline: BOARD is required when starting at the first stage")
        st = {"schema": 1, "flow": flow, "board0": os.path.abspath(a.board), "stages": {}, "paths": {
            "workdir": work, "constraints": a.constraints, "spec": a.spec}}
        board = os.path.abspath(a.board)
    else:
        if not st:
            if not a.board:
                raise SystemExit(f"pipeline: --from {first} needs BOARD (or {state_path(work)} from the previous stage)")
            # no state yet: start the pipeline at this stage on BOARD (no hand-written state.json needed)
            st = {"schema": 1, "flow": flow, "board0": os.path.abspath(a.board), "board": os.path.abspath(a.board), "stages": {},
                  "paths": {"workdir": work, "constraints": a.constraints, "spec": a.spec}}
        board = st["board"]
        if a.board:
            board = os.path.abspath(a.board)
        for k in STAGES_[i0:]:
            st["stages"].pop(k, None)
    if os.path.isfile(board) and not os.path.isfile(os.path.splitext(board)[0] + ".kicad_pro"):
        # ledger 2026-11-25: without its .kicad_pro KiCad runs default rules (+1100 false errors, FANOUT_FAIL 138/142)
        raise SystemExit(f"pipeline: REFUSED: {board} has no sibling {os.path.splitext(os.path.basename(board))[0]}.kicad_pro "
                         "(the project rules would silently default); copy the board with its .kicad_pro")
    if STAGES_[i0] in ("ready", "modules", "floorplan") and a.constraints:
        board = _apply_lock_at(a, work, board)         # [lock.at] is authoritative before any placement stage
        st["board"] = board
    if os.path.isfile(board):
        from . import constraints as C_layers
        try:
            cons_l = C_layers.load(a.constraints) if a.constraints else None
        except Exception:                               # noqa: BLE001 - the stage reports a bad constraints file
            cons_l = None
        a.layers = route_layers(board, getattr(a, "layers", None), cons_l)
    if "ready" in STAGES_[i0:]:
        st.pop("undocumented", None)               # the gate runs again; its bypass is re-recorded only if used again
    if upd:
        st["update"] = {k: upd[k] for k in ("from", "line", "new", "renet_nets", "scope")}
    sc = st.get("route_scope")
    if sc and a.board and os.path.abspath(a.board) != sc.get("input"):
        st.pop("route_scope")                       # a scope belongs to the run that made it: another BOARD argument is a normal whole-board run
    if getattr(a, "code", None):
        st["code"] = a.code
    c = Ctx(a, work, board, st)
    if i0 == 0 or a.board:
        _silk_version_line(c, board)
    from . import gaps as GP_
    rc = 0
    if "pairs" in STAGES_[:i0] and os.path.isfile(board):          # review 3: a --from run past `pairs` protects what is already laid
        from . import boardwrite as BW_
        try:
            _man = BW_.load_manifest(board)
            if not _man["nets"]:
                from . import tracefinish as TF_
                _man = TF_._beating("manifest seed", lambda: BW_.seed_from_board(board, c.cons, log=print), stage="pipeline")
                print(f"pipeline: input board had no manifest; protecting {len(_man['nets'])} net(s) (locked items + complete pairs)", flush=True)
            elif BW_.is_stale(board, _man):
                _man = BW_.fresh_manifest(board, log=print)       # B1: refused (ManifestStale) unless `versions accept` recorded this file
                if _man.get("reseeded") is not None:
                    _set_aside_evidence(c, STAGES_, i0, board)
        except BW_.ManifestStale as e:
            print(f"pipeline: {e} (exit 5, no stage started)", flush=True)
            return 5
        except Exception as e:                                        # noqa: BLE001 - a board pcbnew cannot read has nothing to protect
            print(f"pipeline: manifest seed skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
    if (c.cons or {}).get("specsync") and c.spec_path and os.path.isfile(board):
        rc = _specsync_entry(c, work, board, st)
        if rc:
            return rc
    if (c.cons or {}).get("pinswap") and os.path.isfile(board):
        board = _pinswap_entry(c, work, board, st)
    if STAGES_[i0] in RENET_FROM and os.path.isfile(board):
        board = _renet_entry(c, work, board, st)
    led = _Ledger(work, STAGES_, i0)
    done = reached = i0 - 1
    failed_on = []
    for k in STAGES_[:i0]:                                     # PHASE3I F2: a resume past an unclean gate does not start
        gk_prev = GP_.gate_kinds(c.cons, k)
        gst = ((st["stages"].get(k) or {}).get("gate") or {})
        if gk_prev and gst.get("stop") not in ("clean", "deferred", "allowed") and a.board:
            # M3: --from <stage> BOARD with no or an old state: the missing gate is checked on the input board
            # A5: measure only (one DRC, seconds); the repair loop runs inside the stage that owns the gap kinds.
            # Ledger 2026-11-25: a finding owned by a stage before --from was handled by that stage's run, which this run
            # skips, so it is deferred (warn, recorded), not an exit 5. Owners after --from are deferred as before.
            g = _gate_measure(c, STAGES_.index(k) + 1, k, board, gk_prev, src=board, later=STAGES_)
            rows = _earlier_gate_defers(g)
            if rows:
                _stamp_stop(g["gate"]["dir"], {"deferred": rows})
                g = {"verdict": "warn", "line": f"gate {k}: deferred, {_deferred_line(rows)} (owned by {k}, before --from)",
                     "gate": {"stop": "deferred", "deferred": rows}}
            gst = {"stop": g["gate"]["stop"]}
            if g["gate"].get("deferred"):
                gst["deferred"] = g["gate"]["deferred"]
            st["stages"].setdefault(k, {})["gate"] = dict(gst)
            if g["verdict"] in ("pass", "warn"):
                if g["verdict"] == "warn":
                    print(f"pipeline: {g['line']}", flush=True)
                continue
            sp = os.path.join(c.dir(STAGES_.index(k) + 1, "gate"), "stop.json")
            print(f"pipeline: gate {k} is not clean ({g['gate']['stop']}): {g['line']}; fix it in that stage: {sp} (exit 5, no stage started)")
            for r in g["gate"].get("left", [])[:10]:
                print(f"  gap {r['id']} {r['kind']} {r.get('nets')} at {r.get('at')}")
            return 5
        if gk_prev and gst.get("stop") not in ("clean", "deferred", "allowed"):
            sp = os.path.join(c.dir(STAGES_.index(k) + 1, "gate"), "stop.json")
            print(f"pipeline: gate {k} is not clean ({gst.get('stop') or 'never run'}); fix it first: {sp} (exit 5, no stage started)")
            return 5
    from . import incplace as IP
    incremental = False
    for i in range(i0, i1 + 1):
        reached = i
        name = STAGES_[i]
        if incremental and name in IP.SKIP_STAGES:      # w74: new parts on a routed board; nothing re-places or re-lays copper
            st["stages"][name] = {"verdict": "na", "line": "incremental placement: stage skipped (existing parts and copper stay)",
                                  "dir": f"{i + 1}-{name}", "board": board}
            print(f"[{i + 1}/{len(STAGES_)}] {name}: na - incremental placement: skipped", flush=True)
            done = i
            continue
        t = time.time()
        os.environ["FLUXPLACE_STAGE"] = name
        _ev_call(_ev_stage, "stage_start", i + 1, name)
        prev = board
        if name in KO_.GATED:                                  # T5: an input changed since ready passed -> ready's checklists run again first
            ko = KO_.reopen(c, board, work)
            if ko and ko["choice"] == "reopen":
                rr = st_ready(c, 0, board)
                print(f"pipeline: kickoff re-run: {rr['verdict']} - {_clip(rr.get('line', ''), 120)}", flush=True)
                if rr["verdict"] == "blocked" and KO_.stock_only(__import__("fluxplace.reportdir", fromlist=["x"]).redirect(c.a, os.path.splitext(board)[0]) + ".ready.json"):
                    rr = dict(rr, verdict="warn", line="WARN stock not checked (offline): " + rr.get("line", ""))
                    print(f"pipeline: {rr['line'][:140]}", flush=True)
                if rr["verdict"] not in ("pass", "warn"):
                    st["stages"]["ready"] = {"verdict": rr["verdict"], "line": rr.get("line", ""), "dir": f"{i}-ready", "board": board}
                    save_state(work, st)
                    print(f"pipeline: kickoff checklists FAIL after an input change ({ko['changed'][0][0]}...); {name} not started (exit 1)")
                    return 1
        led.before(prev)
        res = _exec_stage(c, i + 1, name, board, STAGES_[i + 1:])
        led.after(name, i + 1, res)                            # PHASE3I F2: the ledger records the gated verdict
        if name == "route" and res.get("board") and os.path.exists(res["board"]):
            try:                                               # plan's at-risk nets vs the nets the route left open (calibration data)
                from . import planroute as PRT_
                pb = (st["stages"].get("plan-route") or {}).get("board")
                if pb:
                    PRT_.risk_vs_open_ledger(led.path, os.path.splitext(pb)[0] + ".fluxmap.json", res["board"], _unc_nets(res["board"]))
            except Exception as e:                             # noqa: BLE001 - a calibration note never stops the flow
                print(f"pipeline: at-risk vs open note skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
        if res.get("board") and os.path.exists(res["board"]):
            _stage_link(work, name, res["board"])
        if res.get("board") and res["board"] != prev:
            from . import questions as QS
            QS.inherit(prev, res["board"])
        board = res.get("board", board)
        if res.get("incremental") and res["verdict"] in ("pass", "warn"):
            incremental = st["incremental"] = True
            c.answers.setdefault("rip-existing", "never")      # the existing copper stays: routing only adds (an owner --answer wins)
            from . import routediag as RD_, opengate as OG_, renet as RN_
            placed = set(res.get("placed") or ())
            _scope_add(c, {q["net"] for q in RD_.load(board)["pads"] if q["ref"] in placed and q["net"]})     # the new parts' nets are the route's scope
            near_refs = placed | RN_.changed_refs(prev, board)
            board = _lock_joined(work, board, st, placed)
            board = _renet_entry(c, work, board, st, near_refs, open_pads=True)     # an in-place footprint swap: pads against the shipped copper, mismatches stripped (renet), zones refilled
            if not st.get("renet"):                            # nothing stripped (the strip refills): an in-place swap still leaves the zones unfilled around its new pads and holes
                try:
                    OG_.refill(board)
                except Exception as e:                         # noqa: BLE001 - the zones stay as they were; DRC says so later
                    print(f"pipeline: zone refill after the in-place seat skipped ({type(e).__name__}: {str(e)[:80]})", flush=True)
        if res.get("ai_unanswered"):
            ua = res["ai_unanswered"]
            res["line"] = res.get("line", "")
            note = ua.get("line") or f"{ua['n']} packets, defaults used"
            if ua["line"] not in res["line"]:
                res["line"] += "; " + note
            st.setdefault("ai_unanswered", {})[name] = {"n": ua["n"], "packets": ua["packets"], "classes": ua.get("classes"), "note": note}
            with open(led.path, "a") as fh:
                fh.write(f"{name}: {note}: {', '.join(os.path.basename(x) for x in ua['packets'])}\n")
            print(f"pipeline: {name}: {note} (kept on disk; answer and re-run from {name} for an agent pass)", flush=True)
            from . import decider as DC_
            if ua.get("questions") and DC_.enabled(c.cons):                # w94: the AI decider settles owner packets; never suspends
                ua["questions"] = _decide_packets(c, work, name, ua["questions"])
            if ua.get("questions") and res["verdict"] != "questions":       # B12: an owner decision suspends the flow (exit 3), resumable
                res["verdict"] = "questions"
                res["next"] = [f"owner decision {q['id']}: {q['found']}; options: " + "/".join(o["choice"] for o in q["options"]) for q in ua["questions"]]
        if res.get("undocumented"):
            st["undocumented"] = _clip(res["undocumented"], 200)
            print("pipeline: " + st["undocumented"] + " (recorded in state.json and the ledger; repeated in the final report)", flush=True)
        st["stages"][name] = {"verdict": res["verdict"], "line": res.get("line", ""),
                              "dir": f"{i + 1}-{name}", "board": board}
        PV.stage(work, name, prev, board, PV.record(cli=getattr(a, "kicad_cli", None) or "kicad-cli", constraints=a.constraints, spec=c.spec_path))
        CST.record(board, "pipeline:" + name, parent=os.path.basename(prev))
        if i == i0 and st.get("renet"):
            st["stages"][name]["renet"] = {k: st["renet"][k] for k in ("nets", "items", "pads")}
        if res.get("gate"):
            st["stages"][name]["gate"] = {"stop": res["gate"]["stop"], "kinds": res["gate"]["kinds"], "dir": res["gate"]["dir"]}
            if res["gate"].get("deferred"):
                st["stages"][name]["gate"]["deferred"] = res["gate"]["deferred"]      # review reads these: findings a later stage owns
            if res["gate"].get("allowed"):
                st["stages"][name]["gate"]["allowed"] = res["gate"]["allowed"]        # rows inside the stage's [go] limit (stopgate.gate_allowed)
        if name == "route" and router:
            st["stages"][name]["router"] = {k: router[k] for k in ("dir", "py", "source", "version", "commit")}
        if name == "route":
            st["stages"][name].setdefault("router", {})["name"] = getattr(a, "router_name", "krt")
            if res.get("fr"):
                st["stages"][name]["fr"] = res["fr"]
        if res.get("engine"):
            st["stages"][name]["engine"] = res["engine"]
        st["stage"], st["verdict"], st["board"] = name, res["verdict"], board
        stop = [] if res["verdict"] in ("fail", "blocked", "packets", "questions") else \
            SG.check(c.cons, st, name, i, STAGES_, res, board, os.path.join(work, f"{i + 1}-{name}"))
        if not stop and res["verdict"] in ("pass", "warn", "na", "skipped"):
            st["stages"][name]["go"] = SG.board_sha(prev)      # k13: resume skips a stage with this stamp on this input
        _ev_call(_ev_stage_end, i + 1, name, res, board, time.time() - t)
        st["next"] = res.get("next", [])
        if res.get("scorecard"):
            st["scorecard"] = res["scorecard"]
        elif res["verdict"] in ("pass",) and name in ("anchor-check", "place", "route", "tune"):
            try:
                st["scorecard"] = _scorecard(board, c.cons, c.spec, a.waive or [])[0]
            except Exception:
                pass
        from . import questions as QS
        nr = QS.notready_reasons(board)
        if nr:
            st["not_ready"] = "; ".join(nr)
            _stamp_not_ready(os.path.join(work, f"{i + 1}-{name}"), st["not_ready"])
        else:
            st.pop("not_ready", None)
        save_state(work, st)
        print(("NOT READY " if nr else "") + f"[{i + 1}/{len(STAGES_)}] {name}: {res['verdict']} - {_clip(res.get('line', ''), 120)} "
              f"({time.time() - t:.0f}s)", flush=True)
        if res["verdict"] == "packets":
            rc = 5
            for l in res.get("next", [])[:40]:
                print(l)
            if res.get("gate_packets"):
                print(f"pipeline: gate {name} is open; the flow stops here (exit 5), later stages not started")
            else:
                print(f"pipeline: {name} wrote AI packets ([ai] answer = required); answer them and re-run from {name} (exit 5)")
            break
        if res["verdict"] == "questions":
            rc = 3
            for l in res.get("next", [])[:40]:
                print(l)
            print("pipeline: questions are open; relay them to the user, then re-run with --answer ID=CHOICE (never answer them yourself)")
            break
        if res["verdict"] in ("fail", "blocked") and res.get("blocked_only") and getattr(c.a, "allow_incomplete", False):
            print(f"pipeline: {name} FAIL on sealed pins only; --allow-incomplete: continuing (recorded in the ledger)", flush=True)
            failed_on.append(name)
            done = i
            continue
        if res["verdict"] in ("fail", "blocked"):
            SG.write_stop(work, name, i + 1, f"{res['verdict']}: {_clip(res.get('line', ''), 100)}",
                          [{"check": name, "measured": res["verdict"], "limit": "pass"}], board, SG.board_sha(prev))
            rc = 1
            break
        if stop:
            SG.write_stop(work, name, i + 1, "; ".join(f"{x['check']} {x['measured']} (limit {x['limit']})" for x in stop)[:200],
                          stop, board, SG.board_sha(prev))
            rc = SG.EXIT
            break
        if name == "close" and res["verdict"] in ("pass", "warn") and "tune" not in STAGES_[i + 1:i1 + 1]:
            board = _retune_relaid(c, work, board, st, i + 1, STAGES_[i + 1:])
            PV.stage(work, name, prev, board, PV.record(cli=getattr(a, "kicad_cli", None) or "kicad-cli", constraints=a.constraints, spec=c.spec_path))
            CST.record(board, "pipeline:" + name, parent=os.path.basename(prev))
        done = i
    if rc == 0:
        SG.clear_stop(work)
        if "route" in STAGES_[:done + 1]:                # a routed board: the engineer's review and its findings feed the next run
            from . import critique as CQ
            ask = os.path.splitext(board)[0] + ".review-request.md"
            CQ.request(board, ask, beside=st.get("board0") or board)
            print(f"pipeline: engineer review to run now: {ask}")
    if "route" in STAGES_[:reached + 1] and rc in (0, 1, SG.EXIT):       # open, failed or clean: the hand finish comes last
        from . import aifinish as AF
        print("pipeline: " + AF.last_step(board, st.get("board0"), kicad_cli=getattr(a, "kicad_cli", None) or "kicad-cli"))
    inc = led.finish(done)
    if failed_on:
        note = "stage(s) FAILED on sealed pins, passed by --allow-incomplete: " + ", ".join(failed_on)
        inc = f"{inc} | {note}" if inc else "INCOMPLETE - " + note
        with open(led.path, "a") as fh:
            fh.write(inc + "\n")
    if st.get("undocumented"):
        note = st["undocumented"]
        inc = f"{inc} | {note}" if inc else "INCOMPLETE - " + note
        with open(led.path, "a") as fh:
            fh.write(note + "\n")
    if inc:
        # loud notes first: a clip may drop remaining-stage names, never a warning
        parts = inc.split(" | ")
        loud = [x for x in parts[1:] if x]
        st["incomplete"] = _clip(" | ".join(loud + parts[:1]), 160) if loud else _clip(inc, 160)
    else:
        st.pop("incomplete", None)
    save_state(work, st)
    if inc:
        print(inc)
    print(f"pipeline: {st['verdict']} at {st['stage']}; state {state_path(work)}")
    return rc
