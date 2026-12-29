# `free-pins` - vias for the shut-in pins of a routed board

```
fluxplace free-pins BOARD --constraints C --out O [--spec S] [--rounds 3] [--tile 12] [--steps 200] [--secs 60] [--threads N] [--seed 1] [--bend 4] [--cut N]
```
For a routed board whose repair gains no more.  Many open connections are then one pin without a via, shut in by tracks and small parts,
with its other end far away.  The router asks for the whole way at once and gives up.  This step asks for the first bit only: every group
of pins that has copper on one outer layer and is not joined to the rest of its net has to reach another layer.

The engine of [coplace](../COPLACE.md) lays that way out, takes out and lays again what is in the way, and moves small parts where that
is not enough (`--steps 0`: no part moves).  The board is cut into tiles that are solved side by side; each round cuts elsewhere.  The
copper of a net may be taken out and laid again in several tiles at once: each keeps it as whole as it was.

`--bend N` (4; 0 = off) is for the pins that are still shut in after the rounds, which work on the router's grid.  On a fine grid it looks for
the place of the stub and via where the fewest nets pass (at most N), takes those tracks out round that place and lays them round it at once,
on any layer.  A net that does not come back as whole as it was takes its via back with it: nothing is left cut.  A pass does as many pins as
do not touch each other; a pin is tried at two places, each with 2 mm and with 4 mm of room.  `--rounds 0` does this alone.

`--cut N` (0 = off) then goes for the pins that are still shut in.  A signal way has room in many layers, a place for a via beside a pin
has none to spare; so each such pin gets its stub and via at the place where the fewest nets are in the way, and those (at most N) are
cut there.  The router lays them again.  Only free tracks are cut: never a via, locked copper, a supply, a pair, or the way of another
pin to its via.  Up to four passes; the one with the fewest pins shut in is taken.  Takes seconds; `--rounds 0 --bend 0 --cut N` does this alone.
More connections are open afterwards than before, and on a full board they do not all come back: on one with 14,000 connections and 270 pins
shut in, a start with 215 to 390 nets cut stayed behind the same board without a cut (382 open against 287 after 15 repair turns).  Use it
for a few pins, not for all.  Go on with `start` and `keep_ways_out`, else the router gives the new vias up again.

Areas are filled again only if they were filled in `BOARD` (`route` writes them unfilled).

What stays: locked copper and parts, pairs, nets with filled areas.  A tile goes back when a part it moved breaks a rule of the
constraints, or when a net it touched has more separate groups than before (of several tiles that touched it the one that freed the
fewest pins goes back first).

Without `--cut` the number of open connections hardly changes: the long way is the router's.  Go on from the result with `[flow.autoroute] start`, on
the same `grid_mm`.

Writes `O` and `O.free-pins.json` (groups shut in before and after, open connections, every move, the nets cut, the nets bent round a via, the pins that are left).  Exit 1:
nothing could be freed, nothing written.
