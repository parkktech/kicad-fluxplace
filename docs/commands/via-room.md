# `via-room` - small parts step aside for pins that cannot take a via

```
fluxplace via-room BOARD --constraints C --spec S --out O [--rounds 3] [--far 12] [--via MM]
```
A through via needs its place on both sides of the board.  A part behind a ball grid, or small parts back to back, can take the last
place a pin has; no router brings that pin to an inner layer.  The step counts the via places within reach of every pin from the pads of both
sides and moves the small parts that take them: by up to 1 mm if that is enough, else to the nearest free seat (up to `--far` mm).

A move is kept only if it is legal, helps more pins than it harms and does not make the nets of the part much longer.  Pins of parts with 100
pads or more count double.  At the end the rules of the constraints (near, edge, group, support) are measured on the written board; a part
whose move broke one goes back.  No part comes to stand in the way out of a fine-pitch pin (`PIN_ESCAPE_BLOCKED` of `route-ready`).
Whatever else `route-ready` refuses on the result and did not refuse before goes back too, or the moved part next to it.

The `pipeline` takes this step by itself before the fanout when pins have no place for a via, and keeps the result only when fewer are left;
the line of the fanout stage gives the count before and after.  The gap table of the placer lists the same pins as `via-shut`, one row a part.

Runs on a placement without tracks and vias; set the first vias afterwards.  Parts that never move: locked ones, connectors, parts at the
edge, holes, parts with drilled pads, more than 16 pads or a courtyard above `big_mm2`, and members of rigid groups.

```toml
[route]
via_in_pad = true               # a pad of the pin's own net counts as a place
[via_room]
auto = true                     # false: the pipeline does not take the step by itself
hold = ["Y1", "C2*"]            # keeps its place
big_mm2 = 40.0
via_mm = 0.45                   # default: [fab] min_via_dia_mm
```
Writes `O` and `O.via-room.json` (pins without a place before and after, every move, the pins that are left).
