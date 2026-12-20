"""Claude Code PreToolUse hook: stops a home-made placement, routing or board-editing step before it runs, and names the command for it.

In the PCB project's .claude/settings.json (docs/INSTALL.md):

    {"hooks": {"PreToolUse": [{"matcher": "Bash|Write|Edit|NotebookEdit", "hooks": [{"type": "command", "command": "python3 -P FLUXPLACE/fluxplace/agenthook.py"}]}]}}

Refused: writing a .kicad_pcb with the editor tools or a text command; a script (inline or a file) that moves parts, adds or removes
copper and saves through pcbnew; starting a router (KiCadRoutingTools, freerouting) directly.  Reading a board, plotting, DRC and every
fluxplace command pass.  A script the person wants kept is listed by them in `.fluxplace/allowed-scripts` (one path pattern a line).
Standard library only; any error inside the hook lets the call through, so it can never block a session by breaking."""
import fnmatch
import json
import os
import re
import shlex
import sys

HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITS = re.compile(r"\bPCB_(TRACK|VIA|ARC)\s*\(|\bSetPosition\s*\(|\bSetOrientation(Degrees)?\s*\(|\.Flip\s*\(|\bZONE_FILLER\b|\.(Add|Remove|RemoveNative|Delete)\s*\(")
SAVES = re.compile(r"\bSaveBoard\s*\(|\.Save\s*\(|\.kicad_pcb[\"']\s*,\s*[\"'][wa]|write_text\s*\(")
PCB_TEXT = re.compile(r"\((segment|via|footprint)\b")
ROUTER = re.compile(r"(^|[\s/])(py_router/\w+\.py|route\.py|route_diff\.py|batch_route\.py|freerouting[\w.-]*\.jar)(\s|$)")
TEXT_EDIT = re.compile(r"\b(sed|perl)\s+(-\w+\s+)*-\w*i\S*\s[^|;&]*\.kicad_pcb\b|(?<!\d)>{1,2}\s*[\"']?[^\s\"'|;&]+\.kicad_pcb\b|\btee\s+(-a\s+)?\S+\.kicad_pcb\b")
USE_PLACE = "Use `fluxplace floorplan`, `place`, `relieve` or `clusters --apply`; for a fixed position write `[lock.at]` in the constraints."
USE_ROUTE = "Use `fluxplace pipeline` or `route`; for single nets `open-nets`, `window`, `probe`, `lay`, `shove` (docs/AI-FINISH.md)."


def judge_script(text):
    """why this python text may not run, or None."""
    if not SAVES.search(text) or not ("pcbnew" in text or ".kicad_pcb" in text):
        return None
    if EDITS.search(text) or (PCB_TEXT.search(text) and ".kicad_pcb" in text):
        place = re.search(r"SetPosition|SetOrientation|\.Flip|footprint", text)
        copper = re.search(r"PCB_(TRACK|VIA|ARC)|\((segment|via)\b|ZONE_FILLER", text)
        return "this script edits the board itself. " + " ".join(([USE_PLACE] if place or not copper else []) + ([USE_ROUTE] if copper or not place else []))
    return None


def allowed(path, root):
    try:
        with open(os.path.join(root, ".fluxplace", "allowed-scripts")) as fh:
            pats = [x.strip() for x in fh if x.strip() and not x.startswith("#")]
    except OSError:
        return False
    rel = os.path.relpath(os.path.abspath(path), root)
    return any(fnmatch.fnmatch(rel, p) for p in pats)


def judge_bash(cmd, cwd, root):
    if TEXT_EDIT.search(cmd):
        return "this writes a .kicad_pcb as text. " + USE_PLACE + " " + USE_ROUTE
    try:
        words = shlex.split(cmd, posix=True)
    except ValueError:
        words = cmd.split()
    runs = [w for w in words if w.endswith(".py")]
    ours = any(os.path.abspath(os.path.join(cwd, w)).startswith(HOME + os.sep) for w in runs) or re.search(r"(^|[\s/;&|])fluxplace\s|-m\s+fluxplace\b", cmd)
    if re.search(r"(^|[\s/;&|])(python[\d.]*|java|uv|node)\b", cmd) and ROUTER.search(cmd) and not ours:
        return "this starts a router directly, without the project's rules, pairs, supplies and guards. " + USE_ROUTE
    if not ours and re.search(r"\bpython[\d.]*\b", cmd):
        why = judge_script(cmd)                                            # -c and here-documents
        if why:
            return why
        for w in runs:
            p = os.path.join(cwd, os.path.expanduser(w))
            if os.path.isfile(p) and not allowed(p, root):
                why = judge_script(open(p, errors="replace").read(400000))
                if why:
                    return f"{w}: {why}"
    return None


def judge(ev):
    """hook event -> reason to refuse, or None."""
    cwd = ev.get("cwd") or os.getcwd()
    root = os.environ.get("CLAUDE_PROJECT_DIR") or cwd
    if os.path.abspath(cwd).startswith(HOME) or os.path.abspath(root).startswith(HOME):
        return None                                                        # work on fluxplace itself
    t, i = ev.get("tool_name"), ev.get("tool_input") or {}
    if t in ("Write", "Edit", "NotebookEdit"):
        if str(i.get("file_path", "")).endswith(".kicad_pcb"):
            return "a board file is not edited as text. " + USE_PLACE + " " + USE_ROUTE
        return None
    return judge_bash(str(i.get("command", "")), cwd, root) if t == "Bash" else None


def main():
    try:
        why = judge(json.load(sys.stdin))
    except Exception:                                                      # noqa: BLE001
        return 0
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": "fluxplace: " + why + " If no command does the job, tell the person what is missing."}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
