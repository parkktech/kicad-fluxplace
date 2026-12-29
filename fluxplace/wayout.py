"""Which pins an estimate found no escape for are really shut in?

The fan-out check and the breakout gate judge a placement by the escapes they can plan themselves: straight stubs and lanes, rows of vias,
one pin after the other. A pin they find nothing for says "move a part" while there is a part to move. On a board that holds every part
there is none, and the answer has to be about the board: a pin with a free way out (`gaps._escapes`: a flood over the free cells round it
reaches a via place or the edge of the window, against the pads, holes, keep-outs, outline and copper that are there) is NOT PROVEN, the
router decides; a pin with none is shut in, and that fails. Copper still to come is not judged: "not proven" is no promise."""

import json
import os
import sys

from fluxplace import procs as _procs

PY = os.environ.get("FLUXPLACE_KICAD_PYTHON", "/usr/bin/python3")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARK = "@@WAYOUT@@"
WINDOW_MM = 3.0                     # half the window of the flood: wider than any single escape template reaches
LIMIT_S = 900                       # wall clock of one check; past it nothing is proven
NAMED = 12                          # pins named in one line


def split(board, rows, cons_path=None, track=None, log=print):
    """rows = [{"ref", "pin", "net", ...}] of the board at `board` -> (those with a way out, those shut in). Every pad of a pin needs its
    own way out; a through-hole pad may take any signal layer. `track`: the narrowest track a pin may leave with, when its net's own is
    wider. A check that cannot run proves nothing: every row counts as shut in, and the log says why.
    pcbnew runs in a process of its own: the starts of `floorplan` are forked, and a pcbnew the parent has used hangs in a fork."""
    if not rows:
        return [], []
    job = {"board": os.path.abspath(board), "cons": os.path.abspath(cons_path) if cons_path else None, "track": track,
           "pins": [[r["ref"], str(r["pin"]), r["net"]] for r in rows]}
    try:
        r = _procs.run([PY, "-m", "fluxplace.wayout"], input=json.dumps(job), capture_output=True, text=True, timeout=LIMIT_S, cwd=ROOT)
        line = next((l for l in r.stdout.splitlines() if l.startswith(MARK)), None)
        if line is None:
            raise RuntimeError(((r.stderr or r.stdout).strip().splitlines() or ["no answer"])[-1])
        free = json.loads(line[len(MARK):])
    except Exception as e:                       # noqa: BLE001 - no answer is no way out
        log(f"way out of blocked pins not checked ({type(e).__name__}: {str(e)[:120]}): they count as shut in")
        return [], list(rows)
    return [r for r, f in zip(rows, free) if f], [r for r, f in zip(rows, free) if not f]


def _check(job):
    from . import gaps as GP, handroute as HR, routediag as RD
    board, track = job["board"], job["track"]
    B, M, lays = RD.load(board), HR._model(board, job["cons"], refill=False), GP.signal_layers(board)
    out = []
    for ref, num, net in job["pins"]:
        rule = M.net_rule(net)
        if track:
            M._classes[net] = dict(rule, width=min(rule["width"], max(track, M.floors["track"])))
        pads = [q for q in (B["parts"].get(ref) or {"pads": ()})["pads"] if str(q["num"]) == num and q["net"] == net and not q.get("np")]
        out.append(bool(pads) and all(_free(GP, M, net, q, lays) for q in pads))
        M._classes[net] = rule
    return out


def _free(GP, M, net, q, lays):
    on = lays if q.get("tht") else sorted(q["layers"] & set(M.cu))
    return any(GP._escapes(M, net, (q["x"], q["y"]), l, lays if l in lays else [*lays, l], r=WINDOW_MM) for l in on)


def names(rows):
    return ", ".join(f"{r['ref']}.{r['pin']}" for r in rows[:NAMED]) + (f" and {len(rows) - NAMED} more" if len(rows) > NAMED else "")


if __name__ == "__main__":
    print(MARK + json.dumps(_check(json.load(sys.stdin))))
