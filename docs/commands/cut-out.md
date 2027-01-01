# `cut-out`, `put-back` - quick work by hand on a large board

```
fluxplace cut-out BOARD --at X,Y --size W,H [--margin 2] --out PIECE
fluxplace put-back BOARD PIECE [--partial] --out O
```
`window`, `lay`, `unlay` and `suggest` ask KiCad for a whole check with the areas filled: minutes per edit on a board with thousands of parts.
`cut-out` writes everything that touches the rectangle (and `--margin` mm round it) plus the outline as a board of its own.  The hand commands run
there in seconds.  Nets that go on outside the piece count as open in it, before and after an edit alike.
Copper areas are cut 1 mm outside that margin, so that filling takes as long as the piece is large; the large board keeps its own areas.

`put-back` carries the difference onto the large board: tracks and vias removed or added, parts moved.  It refuses

- what was added or moved to outside the rectangle (the check on the piece did not see all neighbours),
- a large board that has changed there since the cut,
- a result with more open connections than before (`--partial` writes it all the same).

Open connections are counted with the areas filled anew, before and after, so a supply track whose work an area takes over is no cut, and a track
that splits an area is one.  The rectangle is looked at first (seconds).  Only when something joined there came apart is the whole board filled, twice
(minutes on a large board): it may still be joined round the outside.  `--partial` leaves that out and prints how many groups came apart.

The file keeps its old fill until the next fill; run the whole check once after the last piece.
Writes `PIECE.cutout.json` beside the piece: do not lose it, `put-back` needs it.
