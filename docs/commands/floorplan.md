# `floorplan` - place modules, prove the fan-out, size the board

```
fluxplace floorplan BOARD --constraints C [--spec S] --out O [--grow L,R,T,B] [--size] [--max-grow 10]
                    [--iters 4000] [--rounds 3] [--seed 1] [--start both|construct|source] [--step 1.0] [--jobs N]
```
Places the modules of `fluxplace modules` as rigid blocks (translate, rotate 0/90/180/270; side flips are not searched) on the
outline; fixed modules are held. Hard: every member legal by `legality.Legal`, and no block sits on another block's claimed
fan-out copper (the isolated fan-out geometry of each module). Then: weighted wire length (class weights; RF and pairs shortest;
penalty over the net budget; plane/pour nets excluded), port-to-port crossings, compactness. Search: constructive placement in
order of connection to what is placed (cheapest legal pose on a grid around the connected ports), then annealing (translate,
rotate, swap, jump to the connected centroid; fixed `--iters` and `--seed`: deterministic); `--start both` also anneals from the
source poses and keeps the better. After every search the WHOLE-board fan-out is re-run; modules owning a blocked pin get a halo
(+0.4 mm a round) and are searched again (`--rounds`). Pass = FANOUT_OK, no new legality violation.

`--size`: when a size fails, one edge grows 1 mm at a time (edge order: crowded density cells per mm of edge), up to `--max-grow`
per edge; fixed parts within 1.5 mm of a grown edge ride with it; plane-size zones grow with the outline. One line per size with
the first failing reason; the last line is the minimal passing size. `<out>.floorplan.json` has every size.
Channel overflow (plan-route) is reported by `plan-route` on the result, not searched. Metrics printed: RF_EXT length, pair spans.

Before the search the main parts are listed (`placed first: ...`, also `placed_first` in the JSON). `floorplan` and `modules` stop with the
question `main-parts` (exit 3) when there is nothing to build around: see `questions.md`; for a part of a larger board: `floorplan-check.md`.

## Explicit positions first (`[lock.at]`; `fluxplace/lockat.py`)
`[lock.at] REF = [x, y, "F"|"B", angle]` rows are applied before anything is searched: the parts are moved on a copy and held there, also
when they stood off the board. `intent --apply`, `clusters --apply` and `place --strategy routable` do the same. With `--grow` the board
grows first, so a row may lie in the new part. When a board with copper only gets new parts, its placed parts are not moved.
The small parts of a held chip are seated at its pins and written with it. A part listed in `[placement] fixed` is never re-seated.

## Main parts first (`[placement] main_first`; `fluxplace/mainfirst.py`)
`main_first = true`: connectors, modules, the main chip and the largest other parts (until half of the courtyard area is covered, 60 at
most) are floorplanned alone, each with room for the small parts of its circuit. They are then held while the rest is placed.
`main_first = ["U1", "L3"]` names the parts. `[placement.arrangement.NAME] REF = [x, y, "F"|"B", angle]` is an arrangement you wrote:
no search. Several arrangements are compared only with `--jobs`; without it the first is used. Off by default.

Parts that stand off the board are brought in before the search, largest module first, from anywhere on the board and in all four turns.
A hard `[[intent.near]]` distance that is broken at the start is not frozen into a rigid body: the search brings the parts together.

## Many tries side by side (`--jobs N`; `fluxplace/placesearch.py`)
A try is an arrangement, a start and a seed. `[floorplan] tries` (16) sets how many there are; N only sets how many run at once, so the
result is the same for every N and on every machine. Round 1 runs all tries with a tenth of `--iters`; round 2 runs the best quarter in
full (at least one of every arrangement that was legal) and the usual judge picks the winner. Each try writes `TAG.log` in the work folder;
the table is `search` in `<out>.floorplan.json`. Without `--jobs` the search is the single one described above.
`--size` still tries one size after the other; only the tries of one size run side by side. To split a board between agents: [work.md](work.md).

## Block-first placement (`[placement] use_blocks = true`; `fluxplace/blockplan.py`)
The annealing accepts legal moves only, and on a half-full board nearly no large move is legal (measured: 101 of 1500 tries on a
300-part board), so the order of the first pass used to stand. With functional blocks on, the constructive start now:
1. **sorts with overlaps allowed**: each module in turn goes to the best of all positions and turns on a grid (wire length, net budgets,
   crossings, pull of its block, overlap at a price that rises every sweep). Courtyards carry a lane margin taken from the free area;
   the escape room of fine-pitch parts counts as partly occupied;
2. **seats in tiers**, largest modules first (30 / 55 / 75 / 90 / 100 % of the area), and re-plans the rest round them each time;
3. **polishes** with legal jumps anywhere on the board, then slides single parts into line with their block (`tidy`);
4. does this for 16 seeds, the same number on every machine, and keeps the cheapest complete one. Deterministic for `--seed`.
`[floorplan] block_weight` (1.0) sets the pull; 3 keeps the circuits of a mixed board together.

**Pairs.** Two cost terms keep differential pairs routable: a *twist* (the legs cross each other between two parts, so one needs a
via or a detour) and the *pair way* (parts standing in the straight lane between the ends of a pair). Both also count when a part is seated.
**Crossings** use one rule everywhere (`fluxplace/ratsnest.py`: spanning tree over the pads), so turning the board changes nothing.
**The winner** of the 16 seeds is the cheapest complete one by the total cost. The input's own poses are tried only when block-first fails a gate.

## Pinned-part conflicts (runs first; `fluxplace/pins.py`)
Two parts the placer may not move (`[lock.at]`, locked, `[placement] fixed` / `anchors`, mounting hardware, group centres; minus
`[floorplan] movable`) can collide with each other (a `fixed` part keeps its input position, a `[lock.at]` row puts another part
on it; a bottom standoff's hole lands in a top connector's courtyard). The test is `legality.Legal` (courtyard per side, pad
short, drilled holes through BOTH sides). Before any search the lower-precedence pin yields:

| rank | pin | |
|---|---|---|
| 0 | `[lock.at]`, locked footprint | explicit coordinate |
| 1 | pinned part in a hard declared `[[intent.edge]]` | hard intent |
| 2 | `[placement] fixed` / `anchors` | inherits the input position |
| 3 | mounting hardware, group centres | |

A rigid unit (`[[intent.group]]`, rigid unless `rigid = false`; `[placement.group]`) moves as ONE body with the best rank of its
members, so a socket and its standoffs follow the socket's pin. The loser is released (out of `fixed` / `anchors` / `[lock.at]`,
into `[floorplan] movable`) and seated at the nearest legal pose (same rotation and side, hard intent kept; a unit against the
outline first slides along it, up to 25 mm). The floorplan starts there and a `stay` cost (`[placement] pin_stay_weight`,
default 100 per mm) keeps it near. Equal ranks: rank 1..3 the unit with the smaller displacement moves; rank 0 (two explicit
coordinates) stops the stage with `PIN_CONFLICT` (overlap geometry + the three smallest legal moves of each) unless
`[placement] resolve_pin_conflicts = "auto"` (then the smaller displacement moves, recorded). Decisions go to the log
(`pins: PIN_RELEASED ...`), `<out>.pins.json` (travels with the board) and `review` (`PIN_RELEASED` WARN, `PIN_CONFLICT` FAIL).
Make a decision permanent by updating the lock. A released `[lock.at]` row also shows as `LOCK_MOVED` in review (the lock file is
unchanged by design). Mounting-hardware-only modules stay held at their re-seated pose.


## Breakout regions and gate
Each dense part's breakout region is kept free of other modules' pads and holes and of other dense parts' regions; a cost term prefers
orientations whose breakout faces open board. The run ends with the whole-board breakout gate (`BREAKOUT_PIN_BLOCKED`, exit 1;
not waived by `--allow-incomplete`). See [../BREAKOUT.md](../BREAKOUT.md).

**A board that holds every part** (all in `[lock.at]`, fixed or locked): there is no part left to move, so the fan-out check and the
breakout gate no longer fail a pin only because they planned no escape for it. Each such pin is checked against the pads, holes,
keep-outs, outline and copper that are there: with a free way out (a via place, or 3 mm of free track room) it is `FANOUT_NOT_PROVEN` /
`BREAKOUT_PIN_NOT_PROVEN`, named, counted, in the report under `unproven`, exit 0, and the router decides; without one it is shut in and
fails as before. "Not proven" is no promise: copper still to come is not judged. With one part free to move nothing changes.
