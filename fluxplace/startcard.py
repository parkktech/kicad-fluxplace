"""What an AI model sees first in a PCB project that has fluxplace: where the project stands, the ONE next command, and which command does
which job.  One text, three ways in: the MCP server's instructions, `fluxplace versions start-context` (a SessionStart hook) and the
top of AGENTS.md.  Tests hold every command it names against the parser, so it cannot name one that does not exist."""
import glob
import json
import os

from . import critique

RULE = ("fluxplace builds this board. Use its commands for every placement, routing, check and fab step. Do NOT write your own placement, routing or "
        "board-editing script, call a router directly, or edit .kicad_pcb text: later stages refuse such boards (custody, exit 3). "
        "If a command cannot do what is needed, say so and name the gap; do not work around it. "
        "Exit 3 = a question for the person: relay it, wait, never answer it yourself.")
JOBS = (("whole board", "pipeline"), ("inputs fit to start?", "ready"), ("place blocks", "floorplan"), ("place or improve parts", "place"), ("relieve congestion", "relieve"),
        ("will it route?", "plan-route"), ("gate before routing", "route-ready"), ("differential pairs", "pairs"), ("route", "route"), ("why is a net open", "route-diagnose"),
        ("finish a net by hand", "open-nets, window, probe, lay, shove, session"), ("wait for the router", "route-wait"), ("board review", "review"),
        ("fab package", "fab"), ("flags of any command", "help-brief"), ("tool broken?", "doctor"))


def _newest(root, name):
    f = [p for d in ("*", "*/*", "*/*/*") for p in glob.glob(os.path.join(root, d, name))]
    return max(f, key=os.path.getmtime) if f else None


def _json(p):
    try:
        with open(p) as fh:
            return json.load(fh)
    except (OSError, ValueError, TypeError):
        return {}


def files(root):
    """(board or None, constraints or None, spec or None): only when there is exactly one, never a pick by date."""
    def one(pat, ok=lambda p: True):
        f = [p for d in ("", "*") for p in glob.glob(os.path.join(root, d, pat)) if ok(p)]
        return f[0] if len(f) == 1 else None

    def is_cons(p):
        try:
            t = open(p, errors="replace").read(20000)
        except OSError:
            return False
        return any(k in t for k in ("[placement", "[flow", "[preroute", "[fab", "[route", "[power"))
    return one("*.kicad_pcb"), one("*.toml", is_cons), one("*.json", lambda p: '"components"' in open(p, errors="replace").read(200000))


def next_step(root, active=None):
    """(state line, the next command)"""
    board, cons, spec = files(root)
    board = active or board
    rel = lambda p, d: os.path.relpath(p, root) if p else d          # noqa: E731
    args = f"{rel(board, 'BOARD')} --constraints {rel(cons, 'CONSTRAINTS')}" + (f" --spec {rel(spec, '')}" if spec else "")
    stop = _newest(root, "STOP.json")
    state = _newest(root, "state.json")
    if stop and (not state or os.path.getmtime(stop) >= os.path.getmtime(state) - 5):
        s = _json(stop)
        return f"pipeline stopped at {s.get('stage')}: {str(s.get('reason'))[:200]} ({rel(stop, '')})", s.get("resume") or f"fluxplace pipeline {args} --workdir {rel(os.path.dirname(stop), 'W')}"
    if state:
        w = rel(os.path.dirname(state), "W")
        return f"pipeline state in {w}", f"fluxplace pipeline --status --workdir {w}"
    if not board:
        return "no single board found here", "ask which board is current, then: fluxplace ready SPEC --constraints CONSTRAINTS --board BOARD"
    if glob.glob(os.path.join(os.path.dirname(board), "*.ready.json")) or glob.glob(os.path.join(os.path.dirname(board), "*.kickoff.json")):
        return f"{rel(board, '')} passed or ran `ready`", f"fluxplace pipeline {args} --workdir work/run1"
    return f"{rel(board, '')}: nothing run yet", f"fluxplace ready {rel(spec, 'SPEC')} --constraints {rel(cons, 'CONSTRAINTS')} --board {rel(board, '')}"


def in_project(root):
    return any(glob.glob(os.path.join(root, d, p)) for d in ("", "*", "*/*") for p in ("*.kicad_pcb", "*.kicad_pro"))


def card(root=None, active=None):
    root = os.path.abspath(root or os.getcwd())
    L = [RULE]
    if in_project(root):
        st, nx = next_step(root, active)
        L += ["STATE: " + st, "NEXT: " + nx]
        board = active or files(root)[0]
        if board:
            L += critique.card_lines(os.path.join(root, board))
    L.append("JOBS: " + "; ".join(f"{j} = {c}" for j, c in JOBS) + ".")
    return "\n".join(L)
