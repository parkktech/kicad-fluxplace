# Placement and routing quality (2026-12-20)

## What changed

| Module | Does | Keys (constraints TOML) |
|---|---|---|
| `ratsnest.py` | spanning tree and crossings, the same for search, gate and report, whatever the rotation or file order | |
| `corridor.py` | lane width every net needs against the room each 2 mm cell has; wide copper counts with its width, planes and pours do not | `[floorplan] corridor_weight` 1.0 (0 = off), `corridor_cell_mm` 2.0 |
| `repeats.py` | finds circuits that occur more than once from connectivity and values; the search moves and swaps them whole | `[floorplan] repeats` true |
| `lanes.py` | parts in series with a lane are reordered, turned and lined up after the search; a ring for escape vias stays free round dense parts | `[floorplan] lane_iters` 0 = off; 120 switches it on |
| `exits.py` | which way a net leaves a pad row: straight, or from the back round either end (that reverses the order of the lines that go) | `[floorplan] exits`, `[route] exits`: false; true switches it on |
| `placeselect.py` | choice between the starts: gates, supports beyond their limit, pairs with crossing legs, then the plan router among those none beats | `[floorplan] route_judge` false: route the best two and take the better |
| `tracesmooth.py` | after routing: shortcuts, via pairs nobody needs, even bundles, arcs round one centre; a board is kept only when its DRC is not worse | `[finish] smooth` true, `[finish] curves` false |
| `drccache.py` | one DRC per board content | env `FLUXPLACE_DRC_CACHE` |
| `placereport.py` | crossings, alignment, twists, vias, bends, detour, bundle share; SVG | |
| `custody.py`, `startcard.py`, `agenthook.py` | keep an agent on the flow: see `docs/INSTALL.md` | `[flow] custody` stop / warn / off, `[flow.adopt]` |

Pairs, RF, switch nodes, locked copper and nets of a `[match]` group are never redrawn by `tracesmooth`.

## Measured (synthetic boards of `tests/benchboards.py`)

`tools/bench-placement.py --tree old=DIR --tree new=DIR --kinds procio,powerbank,mixed,mech --seeds 1,2,3,4,5` writes the table, the boards and the pictures.

Means over seeds 1 to 3, the full router (`--quick 0`), signal nets; supplies are not routed in this benchmark. Every column after the finish pass.

| board | released: vias / opens | this version | this version + `lane_iters = 120` |
|---|---|---|---|
| procio | 142 / 0 | 143 / 1 | 134 / 1 |
| mixed | 26 / 0 | 28 / 0 | 22 / 0 |
| powerbank | 79 / 0 | 82 / 0 | 82 / 0 |
| mech | 154 / 1 | 158 / 0 | 173 / 3 |

(opens: total over the three boards.) The placement routes about as well as before. Lane order helps two kinds of board and hurts one, so it is an option.

Route stage (`pipeline --from route`) on one procio placement, supplies included: released version 2 connections open after 344 s, stage fails;
this version 0 open, 0 DRC errors after 115 s, stage passes.

Finish pass on 12 routed boards: 7 % fewer vias, 12 % fewer bends, no connection lost, DRC never worse.

Connector exits on 9 placements with such connectors: crossings a third lower, but vias higher on 6 of them (worst 142 -> 196): the detailed router
spends elsewhere what the exits save. Off until a router keeps the planned order.

## Known limits

- Fewer crossings do not give fewer vias by themselves: the detailed router lays one net at a time, treats earlier tracks as walls, and keeps no
  planned order. What is missing is a step that plans the order of all nets round a dense part, gives each a layer, and pushes laid tracks aside.
- `exits` knows straight rows of pads, not two-row connectors or chip sides.
- Finish arcs are off by default.
