# coplace: parts and copper in one engine

`fluxplace/native/coplace.rs` (engine), `fluxplace/coplace.py` (reads the board, writes the result). The command `free-pins` uses it on a routed board; the
repair loop (`[flow.loop]`) calls it on the rung `net` for copper alone, and on the rung `parts` before the older Python pieces
`push-apart` and `make-room`.

## Why

The router takes the parts as given; when a net does not fit, only the outer loop could ask for a shift, and every such shift was a
new board, a new lay and a new check. Most of these faults need one small change: a part a step aside, a quarter turn, two equal parts
swapped. The engine that sees the fault tries that change in memory, lays the nets it touches again and takes it back exactly.

## One window

`Scene` reads a board once; `window` cuts a box round the finding out of it:

- every signal layer, the outline with its corners and cut-outs, keep-outs, pads as KiCad draws them (turned pads, own clearances, mask
  windows), and the copper that is there. Width, clearance and via of each net come from its class.
- Only unlocked copper that lies wholly inside the box may be taken out, piece by piece, and only what is in the way.
- Copper of these stays as it is: pairs, RF nets, hard-locked nets, nets with teardrops, nets that want a ground via beside each via,
  arcs, blind vias. Asked to cure one of them, the engine refuses and says why (`kept`, `refused`).
- **Nets with filled areas** keep their areas, their stitching vias and their tracks. When a part moves, its own feed (track and via)
  goes along; a feed with one via that has no room at the new place is laid anew. A pin that lost its area is joined to the fill again.
  The areas are filled again when the board is written.
- A part stays when it is locked, held by the constraints, drilled, has more than 8 pads, stands partly outside the window, or shares
  copper that stays with another part. `still` names the reason for each.

## Search

1. The nets asked for are laid with the parts where they are; copper in the way is taken out and laid again.
2. What is still open or in conflict is probed: a search that may pass movable parts names those in its way.
3. For each of them: shifts (neighbours that would be hit slide along), quarter turns, a swap with an equal part, two parts spread, and
   the other side where that is allowed. Each trial lays the affected nets again.
4. A trial is kept only when faults fall and no net it touched has more opens, conflicts or missing width than before. Everything else is
   undone from a journal. With `check=1` a digest of the whole state proves each undo; the tests run that way.

Same input and seed give the same result unless the clock ends the run; `pops` and `steps` are limits that do not depend on the machine.

## Rules a move keeps

In the engine: outline margin, courtyards, keep-outs, the rectangles the placement model forbids the part, hard near and away distances,
hard support distances, and `DRIFT_MM` (2 mm) from where the part stood when the run began. `push-apart` and `make-room` have the same
limit (`Files.strays`; a part longer than 2 mm may go its own length).

After the engine the gates judge the moved board (`guard`: `intent.check`, `legality.issue_set`). A rule newly broken there takes the
move back: those parts stay and the window is solved again. KiCad's count of open connections after the areas are filled again has to
fall as far as the engine says; a filled area that no longer joins what it joined takes the move back too.

## In the loop

- `coplace-through` (rung `net`, before the lays that empty whole nets): copper only. The window reaches round all copper and pads of the
  finding's nets, so blockers anywhere along them, also far outside the box of the finding, are taken out and laid again.
- `coplace-group`: a window for each of up to 8 findings of the same kind, one after the other; twice as many after each step that was
  kept. KiCad checks the last board; when it has a new hard fault, the longest clean part of the row is kept.
- `coplace`: one finding, the window 3, 6, then 12 mm round it.
- `coplace.jsonl` in the work folder has one line per window. What is refused is named beside the fault that is left.

## Limits

- A courtyard overlap without a copper fault is left to `push-apart`.
- Pairs and parts with more than 8 pads do not move.
- New copper runs on a grid of 0.05 mm (the whole-board engine's grid above 400 mm2), in steps of 45 degrees.
