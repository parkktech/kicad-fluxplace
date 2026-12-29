# `free-pins` - vias for the shut-in pins of a routed board

```
fluxplace free-pins BOARD --constraints C --out O [--spec S] [--rounds 3] [--tile 24] [--steps 200] [--secs 60] [--threads N] [--seed 1]
```
For a routed board whose repair gains no more.  Many open connections are then one pin without a via, shut in by tracks and small parts,
with its other end far away.  The router asks for the whole way at once and gives up.  This step asks for the first bit only: every group
of pins that has copper on one outer layer and is not joined to the rest of its net has to reach another layer.

The engine of [coplace](../COPLACE.md) lays that way out, takes out and lays again what is in the way, and moves small parts where that
is not enough (`--steps 0`: no part moves).  The board is cut into tiles that are solved side by side; each round cuts elsewhere.  The
copper of a net may be taken out and laid again in several tiles at once: each keeps it as whole as it was.

Areas are filled again only if they were filled in `BOARD` (`route` writes them unfilled).

What stays: locked copper and parts, pairs, nets with filled areas.  A tile goes back when a part it moved breaks a rule of the
constraints, or when a net it touched has more separate groups than before (of several tiles that touched it the one that freed the
fewest pins goes back first).

The number of open connections hardly changes: the long way is the router's.  Go on from the result with `[flow.autoroute] start`, on
the same `grid_mm`.

Writes `O` and `O.free-pins.json` (groups shut in before and after, open connections, every move, the pins that are left).  Exit 1:
nothing could be freed, nothing written.
