# `stretch` - grow the board by a little and share the new room out between the parts

```
fluxplace stretch BOARD --grow L,R,T,B --constraints C --spec S --out O [--split X,Y] [--jams ROUTED.autoroute.txt] [--keep 0.25] [--constraints-out C2]
```
For a placement that is legal but too dense to route: there is no room for vias between the parts.  Growing an edge alone puts
the new ground into a strip where nobody needs it.  Here every part goes along with the edge in proportion to its distance from
the line that stays put (`--split`, `[stretch] split`), so all gaps open by a little.  No part is turned or changes side.

Runs on a placement without tracks and vias (refused otherwise); set the first vias afterwards.  Grow in small steps and route
each one.

```toml
[stretch]
hold = ["H1", "J5*"]            # keeps its place: hole patterns and plugs a second board fits on
edge = ["J1", "H6"]             # rides with the nearest growing edge (edge connectors do so by themselves)
split = [140.0, 200.0]          # the lines that stay put; default: by the share of each side
together = [["NT1", "NT2"]]     # moves as one body
dense = 60.0                    # the room goes where more pins than this stand on a cm2 (both sides together, pins without a hole);
                                # left out: evenly over the board
big_mm2 = 40.0                  # small parts behind a part of this courtyard go with it
[stretch.follow]
room-under-coil = "L1"          # the [[intent.region]] of this name goes with that part
```
- `--jams FILE`: the room goes where the last route of this very placement left connections open (its `<board>.autoroute.txt`), before `dense`:
  what stopped the router says more than how close the pins stand.  Route, stretch by its jams, route again.
- Locked parts keep their place, unless they stand at a growing edge.
- Parts whose courtyards overlap on one side move as one.  A recess in the outline goes with the plug that stands in it.
- A gap between two courtyards is never closed below `--keep` mm, or below what it was.
- The rules (courtyards, outline, holes, regions, `near`, `away`, edge, groups, support distances) are measured after each turn.
  Parts that a broken distance rule names are tied together; a part that breaks any other rule goes half as far, then not at
  all.  The result breaks no rule that held before; if that cannot be reached nothing is written.

`--constraints-out` writes the constraints with the new seats (`[lock.at]`) and the regions that went along; everything else
stays letter by letter.  `<out>.stretch.json` lists every move.  Exit 0 = written.
