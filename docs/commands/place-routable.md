# `place --strategy routable` and legalise

### 4. Connection-driven placement — `place --strategy routable`

    fluxplace place --board B.kicad_pcb --strategy routable --constraints C.toml --spec S.json --out OUT

Text-only (no pcbnew). Fixed: locked parts, `[lock.at]`, mounting hardware, detected
anchors, `[placement] fixed`. Misoriented anchors are first turned to their best
rotation (`[placement] fixed` anchors excepted; give a group `rotations = [0, 180]`).
Every confident support part is laid out beside its own IC as a macro cell, so a unit
(IC + support) moves as one rigid body (units whose box is > 2.5x their parts' area
move piecewise). Units go to the class-weighted centroid of their external nets (rails
excluded), are rotated 0/90/180/270 when that cuts weighted length plus crossings
among their own nets by > 8 %, and parts in a chain of 2-pad nets between two fixed
anchors are ordered monotonically along the line between them; 3 rounds of
{25 sweeps, rotate, legalise (stage 5)}. Prints the route-ready scorecard before and
after. Result is deterministic. `auto --pre-place routable` and
`tournament --pre-place routable` run it first. Existing copper is not moved.

See also [templates.md](templates.md) (`[placement.template.*]`, chain detection) and [floorplan-check.md](floorplan-check.md).

### The whole placement at once: `[flow.fastplace]`

`[flow.fastplace] enable = true` adds a last step to `place --strategy routable` and `floorplan`: a native engine (`native/fastplace.rs`, compiled with
`rustc` on first use) anneals every free part together: position, quarter turns and, with `[placement.side] flip_cost`, the side. Its price is wire length
at the net weights, channel demand at the true track widths, support and loop distances, and near / away / region intent. Its result replaces the placement
only when PLAN_SCORE is lower and no rule (legality, collision gate, preroute findings, intent, support limits, fan-out) is worse; otherwise the board stays
and the line `fastplace: ...` says why. Optional: `seconds` (20, search effort per start, turned into a number of moves so a result repeats), `threads`
(up to the cores; default a quarter of them, at most 8; with fewer starts than threads the rest lay the traces of `plan` side by side, with the same result), `starts` (8), `seed` (1), `smallest = true` (report the smallest outline the parts fit in; the outline is never changed).
Held in place: fixed and locked parts, edge connectors, rigid groups, parts that carry a rule area. Record: `<board>.fastplace.json`.

**Held parts before the search.** A part with a `[lock.at]` row that stands elsewhere in the board given (another place, face or angle: a
board that starts from an older layout) is moved to its row before anything is measured, so every start, the support parts judged against
it and the before/after figures see it on its row; the record lists the parts moved back with both poses (`seated`) and the result line
names them. A held part that stands in a keep-out, over the outline or on fixed hardware cannot be repaired by a search that may not move
it: the step ends before the search, names each such part with its fault (`stuck`, `why`) and leaves the board as it is. The same
holds for a held part nearer than a hard `[[separation]]` allows to another held part, to a keep-out of the board, or to the keep-out
that goes with a held part. A part that
owns a keep-out is judged like any other part where it stands in another keep-out. A keep-out under a part that may move goes with that
part: a distance that other parts must keep to it (`keepout:NAME` in `[[separation]]`) is measured from where the owner stands in each
candidate (record `ROOM`), not from where it stood in the board given.

**Hard distances and the repair.** A distance limit that is hard (the support of a pin, `[[intent.near]]` with `hard`) is a rule of the engine
from its first step: a part beyond it is a broken rule like an overlap (`hard` of the result; such a placement is not legal), in the seating
before the search and in the search. The seating has its own move for it: the part is seated at its partner, tightest limit first and smallest
part first, on the places inside the limit round the partner's pad (a tenth of the limit apart, four turns), and what stands there is pushed
aside: to its own partner when it has a hard distance too, else to the nearest free place. A part with a looser limit gives way to one with a
tighter limit and never the other way; parts with the same limit make room for each other only in a second pass. A place that cannot be built
(off the board, in a keep-out, on another part) never mends a distance: a part that cannot stand within its limit stands free and counts as
missed. Before the run the step adds up, for each partner and limit, the courtyards of the parts that must stand within it and the room there
(the box of the partner's pads grown by the limit and the longest reach of those parts, inside the outline when the partner is held, less the
partner itself; both faces where the parts may turn over): when the parts need more, the line `fastplace: N part(s) must stand within L mm of
REF: their courtyards take A mm2, there are R mm2 there` says so and the record carries the rows as `short_room`. The sum is a necessary
condition only: room that passes it can still be too small.
The repair (the seating before and after the search) picks the parts it moves from every fault the result counts: off the board, in a keep-out,
on another part, a hard `away`, a missed hard distance, room for spokes or a via that a pad of the part lacks or that the part takes from a
pad of another part, and the way of a heavy supply that it narrows or ends. With `seconds = 0` and the board as its only beginning the step
is this repair alone. The jam step of the trace plan takes its places from every fault of the plan (cells shared, pads not reached, every
fault of the exact check). Since this rule the results of the plain step differ from before wherever a hard distance was missed or a part
stood in another part's room: such results now count as not legal and are repaired first.

**Trace plan: `[flow.fastplace] plan = true`** (or a number: the cells the planner may look at; `true` = 30 000 per part; without the key
nothing is planned and nothing changes). After its search the engine lays the traces of every start's placement: a grid of one track pitch
(track + clearance of the board's rules) on every signal layer, each pad with its clearance, vias with the board's via size, drill and
hole-to-hole distance, a via for every pad that needs one to its plane, wide nets with their width. Nets that collide are taken up and laid
again at a rising price, the others stay; the best round is kept. It stops when no cell is shared (`clean`), when the faults have not
fallen for 100 rounds, when the work is used, or when nothing collides but a pad is not reached, and says which (`stop`). A separate check
then measures the laid traces and vias as copper against pads, holes, each other, the outline and what must be joined (`exact`): a plan is
only `clean` when that check finds nothing. What both the grid and the check keep, each from the board and its project, never a constant:
the clearance of a net's own class where it is larger than the board's (fifth value of a `NET` record); the copper-to-hole clearance
round every drilled hole, a via's own hole included (a trace or via beside a hole of any size, a hole beside a via); the width of a wide
net; rule areas without tracks, per layer, and without vias (`BAR tracks vias layers x y ...`: the areas of the board, and those of the
footprints of locked parts); the board edge; the end of a trace on the pad it is for. The engine run with `check=1` searches nothing and
plans nothing: it measures the `LAID` traces of its input on the placement of its input, so the check can be tested alone, with traces
written by hand. Known limits, said rather than hidden: the grid is the safe side by up to about one cell, so a wide net or a net with a
large class clearance between pads at a tight pitch ends `open` (it is not laid wrong); a net of weight 0 is neither laid nor counted
open; a round pad is measured by its box; inside the clearance of its own pads a wide net counts at track width; a rule area inside the
footprint of a part that moves is not followed. Figures per start (`judged[].plan` of the record, `engine.plan` of every candidate of a
tournament): `jammed` (cells two nets take), `open` (pads not reached), `close` (vias of one net too near each other), `exact`, `vias`,
`length_mm`, `rounds`, `work`, `stop`, `hot` (x, y, weight: where the faults are). The same input gives the same plan with any number of
threads. The plan changes no placement (unless `jam` is set, below) and does not decide a tournament. The time limit of a run, which only
guards against an overloaded machine, ends its plans too; `stop` then says `the time limit of the run struck`. Both limits are read cell by
cell inside the search for a trace, so no plan does more work than it may, however large the board. The engine writes every start's
placement before it lays the first trace: when it is ended during the plan (killed, out of memory), `solve` returns the placements without
`plan`, and the record carries `unplanned` with the reason. A board whose grid would have more than 12 million cells is not planned;
the record then carries `no_plan`. `plan = "yes"` counts as `true`; any other word is refused by name. Measured on 96 placements of 64 and 150 synthetic parts, each also
routed: its length follows the routed length as well as the wire estimate does, its vias are about 1.3 times the router's, and as the rank
for the finalists it found the best routed placement less often than wire length and crossings do (2 of 6 groups against 4 of 6 with four
finalists). 6 of the 96 plans had a fault where the router had none: the plan lays traces only on its grid, so a fault in it is a place to
look at, not a verdict.

**Jam loop: `[flow.fastplace] jam = 8`** (rounds; needs `plan`; without the key nothing changes). Where the plan of a start that breaks no
rule has faults, the cells there are counted as full, a little more every round; the parts that stand there are searched again with cool,
short moves, and the traces are laid again from the old ones, so only what the move disturbed is laid anew. A round is kept when it leaves
fewer faults and breaks no rule, otherwise the parts go back. It ends when the plan is clean, after `jam` rounds, when it has done as much
work again as the plan may do, or at the time limit. A start whose plan is clean is not touched. `plan.loops` and `plan.faults_before` say
what it did. Measured on the 36-part test circuit, 13 starts with faults in 8 runs: all 13 clean after 1 to 4 rounds, price of the
placement up 3.9 % on average. Measured against the router in outlines made smaller until plans jam (64 synthetic parts, six seeds; 150
parts, two seeds): 12 starts broke no rule, had plan faults and came clean. Routed before and after, by the tournament's order (faults,
vias, length): 5 better (router faults 14 to 0 and 5 to 0, three with a few vias or mm less) and 7 worse (router faults 0 to 3, 0 to 8 and
3 to 15, four with 1 to 5 vias more); all three at 150 parts were worse. So it is off unless asked for: a clean plan is not yet a board
the router finishes, and the loop is not a gain a tournament can count on.

**Saved traces.** With `plan`, every result of `fastplace.solve` carries `laid`: its traces as corners (net, a tap to a plane, layer x y
...). Given to `fastplace.export(..., laid=)` for the same or a slightly moved placement, the next plan begins from them: a trace is kept
when its pads are where they were and its cells are still free, the others are laid again. The same placement: no work, the same traces.
One two-pad part moved 3 mm on the test circuit: its two nets and at most four others laid again, under a third of the work. No stage
writes them to a file yet.

**Neatness: `[flow.fastplace] tidy = 0`** (the default; a number = weighted mm a part may cost for it; `false` = off). It comes after
every other rule and has its own figures. *Rows:* parts of one size, face and direction that already stand in a row go on one centre line
at an even pitch. *Circuits that repeat:* a chip with the same small parts on the same pins, found more than once (a small part belongs to
the only such chip on one of its nets, or to the chip whose pin it supports), is searched a second time from the same start with those
circuits tied together: a block moves and turns as one, a small part moves alike in every block, and a block with a held part is the
model. That second result replaces the free one only when it breaks no rule more and its price is not above the free price plus the
allowance. A move for a row is taken under the same condition. The allowance is `tidy` times the free share of the part's face, so on a
full board wire length and trace room decide alone, and with 0 nothing is ever paid: the free search is the same, move for move, with and
without the rule. Held parts do not move; a capacitor's place at its pin is in the price like every rule. Report per start (engine log,
`neat` in the result and in the stage record, one line for the placement taken): parts on a line with a neighbour (same face, within three
lengths + 3 mm, a centre line or a courtyard edge in common), parts in a row of like parts, repeated circuits placed alike.
Measured with `tidy = 0` against off, same seeds and moves, 8 starts each, every start routed (all 0 faults, 0 width misses, before and
after): mesh of 64 synthetic parts: in a row 8 to 27 -> 17 to 35 parts, price never higher, vias 453 -> 439, routed length 3309 -> 3321 mm;
150 parts: in a row 11 to 44 -> 30 to 82, vias 1138 -> 1125, length 8597 -> 8592 mm; one circuit 8 times (57 parts): the tied result taken
in 2 of 8 starts (price 2 and 10 % lower there), 6 of 6 blocks alike in those, vias 379 -> 355, length 2295 -> 2277 mm. `tidy = 0.5`
bought a few more rows for up to 5.5 % price and 4 % routed length in single starts, which is why the default gives nothing. Work: the
tied search starts from the result of the free one and may move a quarter as many parts as the free search has moves, counted as they
are moved (a tied move moves a small part in every block, a chip with its block, or a part with what serves it in every block; work,
not time: the free result is the same move for move with and without the rule, and the result line counts the moves tried as `moves`).
Measured on a loaded machine, 8 starts, rule off -> on: one circuit 8 times (49 parts) 19.9 -> 29.0 s, 4 % more moves tried; 150 parts
(no tied result taken) 55.8 -> 56.8 s, 2.4 % more moves tried. Limits: of 8 equal chips 6 were one family because the
support export had given two capacitors to one chip; rows are only straightened, never formed from scattered parts.

**Tournament: `[flow.fastplace] tournament = true`** (`fluxplace/placejudge.py`; without the key nothing changes). Several placements compete and the
whole-board router (`[flow.autoroute]`) is the judge. Candidates = weights (`plain`, `uncrossed` = crossed connections cost wire, `open` = more channel
and pin escape room, `tight` = less) x beginnings (`board` = the board as it is, `fresh` = every free part scattered, `spring` = the free parts laid out by their nets and the room on each
face, see below) x `seeds` x outlines; the board as it came in is a
candidate too. Dropped early, cheapest test first: the engine's own count of broken rules, then the cheap part of the gate (legality, collision gate,
intent, separations), then all but the best `finalists` by wire length and crossings. The finalists get a short run of the router on its input made
in memory (no board file), one thread each so that the numbers repeat, several at a time. The whole gate (the slow part; a rule worse than before =
refused) judges the candidates that were routed without a fault, side by side; when none passes, a further round with other seeds and a longer
search follows (`rounds`, 3). Rank: hard faults (the router's conflicts, sealed pins, open
connections, rule errors, plus placement rules missed) = 0 first, then supply widths met, then how much the supply that lacks most is short, then how much they all are, then area, then vias, then
track length. A supply
width is missed when the router itself counts it narrower than its current needs (`width_short`; a supply it measures as wide enough is no
miss). How much is the share of its width each short supply lacks (`lacks` of a candidate, by supply; `worst` the largest, `lack` their
sum). With the supplies laid first the widths are the ones of the measurement itself (`supplymeasure.out` of that run, hundredths of a
millimetre), not of the router's words, which print tenths: a supply that reaches 3.97 of 4.00 mm lacks 0.0075, not the whole. A run
without that measurement is read as its words print it, a width that prints as all there as half the last digit; words without the two
widths, or of a supply short for another reason (its vias), count as the whole. Each supply is compared for itself: an outline in which any
supply is shorter than on the best clean board so far is refused as a smaller board and names that supply, whatever another supply gains.
When the copies that judge candidates side by side give no answer and the candidates are judged one after the other, the log says how many. With `[flow.autoroute] supplies = true` every candidate is written as a board and laid as the route stage lays it, its heavy supplies
planned, laid and measured first (one after the other, slower): a reason the plan fails is a hard fault, a supply that does not measure as
met a missed width, and the router's `status` (`supplies short`, `supplies failed`) and its word on each supply stay in the record, in
`NAME.tournament.json` and in what the route stage reports for the board it takes. A router the time limit ended says so (`stopped` of the
candidate, in the line with `route_seconds`); a search, a plan of traces or a router the time limit ended makes the result one that need not
repeat (`repeatable = false`, `cut_short` names what was cut); a router cut short on a candidate that lost counts too, it may have decided
the outline. The winner is
written and checked as a file: the gate, the router's export of the file against what was judged, a full route, and KiCad's design rule check on that
routed copy (the board keeps no tracks). What the step writes without the tournament (`plain step`, searched with the step's own keys) and the board
as it is are always routed and ranked with the candidates, so the winner is never worse than either by that rank. Every candidate routed without a
fault is read by KiCad in its turn until one passes: none wins unread. An error that one route makes and another of the same placement need not
(`starved_thermal`, a spoke cut off by a track) does not cost the placement its rank at once: it is routed again with the next seed, `route_tries`
(3) times in all, and the record says how often (`routes`). When
KiCad passes none, the one with the fewest findings wins (the first by the router's numbers among equals), its findings on record. The routed copy KiCad passed is kept beside the board as
`NAME.tournament.kicad_pcb` with its project (`routed_board` of the record; removed when a later run has none). PLAN_SCORE is reported but does not decide.

What KiCad passed is what is delivered. Beside the routed copy lies `NAME.tournament.json` with one hash each of what it was judged from: the
board file, the rules (design and net settings of the project, its custom rules), the constraints (without `[flow.fastplace]` and the
router's `enable`, `seconds`, `threads`, `seed`), the router's source and KiCad's version. The route stage of `auto` asks for it before the
whole-board router runs (`placejudge.route_stage`): when all five are the same for its board, the routed copy is taken as it is and the
line says so; when one differs, or the copy was changed after KiCad read it, the board is routed again and the line names what changed.

The spring start (`begin = ["board", "spring"]`; engine start kind 3): every free part begins somewhere on the board, its nets and links draw
it to what it is connected to (held parts and edge connectors do not move, so the layout grows from them), parts on one face push each other apart
by their size and the room asked for, and the draw gets stronger step by step until the parts lie against each other. Only then the engine seats
them by the rules and searches, cooler and with shorter moves than after a scattered start, so the layout found is kept. It is not among the
beginnings a tournament takes when it names none (`board`, `fresh`): measured against `fresh` on the same five seeds and search work at 64
synthetic parts, its winner had fewer vias in two seeds and more in three (all ten routed clean and passed KiCad); the search alone ends with a
lower price from it, the more so the larger the board (on several hundred parts about 40 % lower, with a third of the crossings).

With `smallest = true` the outline is made smaller, only when it is one rectangle along the axes: sizes between the outline as it is and the smallest
box that still holds everything that may not move (held parts with their copper and the edge clearances, keep-outs, regions, height regions, rule
areas) are tried by halving. A size counts only when a placement in it passes every rule, is routed with zero hard faults and passes KiCad's check as
written; the smallest such size is written (Edge.Cuts becomes that rectangle). A size that was not routed is never reported, and without a clean route
in the outline as it is no smaller one is tried.

Keys of `[flow.fastplace.tournament]` (all optional): `variants` (the four above), `begin` (`["board", "fresh"]`; `"spring"` may be named), `seeds` (1), `finalists` (as many as `threads`), `rounds` (3), `seconds` (search per outline: 0.08 s
per movable part, 1 s at least, `seconds` of the step at most), `route_seconds` (20, the judge's budget for one placement), `sizes` (5 smaller outlines
at most), `kicad` (true), `check_seconds` (3 x `route_seconds`), `route_tries` (3). At most `threads` threads run at any time. The record gains `tournament`: the winner
and the plain step (`plain`) with their measured numbers (outline, rule misses, the router's counts, vias, length, KiCad's findings), every loser with the reason, and each outline
tried with `routed_clean`. A board the router refuses (no layer to route on, no compiler) gets the plain step, and the record says so.

Room a placement must leave (`fastplace.needs`, the engine's `NEED` records, counted as rules by the search and by the judge):
- a pad joined to a copper area by spokes keeps enough of its four sides free of the copper of other nets for the area's relief gap, its spoke
  and its least fill width (`min_resolved_spokes` of the project, KiCad's own 2 without it). The sizes are those of the area on the board. A ground
  without an area on the board gets the area of the whole-board router (its sizes, `autoroute.POUR`) only where the constraints of this board
  say that router lays it: `[flow.autoroute] enable`, or the judged step (`tournament`), which routes every candidate with it. A board routed
  another way is not asked for it, whatever the router's module holds (`fastplace.router_lays`);
- a small pad of a supply that lives as an area on another layer keeps one place for a via of the project's size beside it, a clearance away from every pad
  (its own too: where the escape plan puts no via the search does not count one);
- each pad of a net tie keeps one place for a via whose hole stays the hole clearance away from the bar (taken as what lies between the tied pads).
- a net of at most four pads with pads on both faces and no drilled pad keeps one place for the via it needs, beside one of its pads and
  outside the width the heavy supplies need (their lanes of the next paragraph, from end to end, on every layer: a via goes through). The
  places of all its pads are one sum (`no room for the via of a net on both faces`). The search is told of it for every part that may
  change face and counts it only while the net lies on both faces, so it may move the part or turn it over.
What the part's own copper takes away and what parts that cannot move take from each other is not held against the search; the judge still
counts it, and a placement is refused only when a count rises. Not checked: places for vias of different pads against each other, keep-out
areas for vias, spokes of drilled pads on inner layers, the way from a pad to the via of its net on the pad's own layer (a thin track through a
supply's lanes is not judged), nets of more than four pads. A board with such records costs the search 1.5 to 2.5 times the time per move
(measured on a loaded machine).

The width of a heavy supply (`fastplace.ways`, the engine's `WAY` records): for every supply that is laid as an area, from its source part
to each load with a declared current (the supply planner's list of ends when that module is there, else the `[[dcdrop]]` rows, each from
its own `from` part, or `source` of `[power.NET]` when the row names none; a load without a current is left out), the copper needs
the width that current asks for by the supply's own figures. It is counted in straight lanes from the middle of the source's pads to the middle of the
load's, up to that width to either side, which no
copper of another net on the layer both ends share and no hole of another part stands in. What is missing is a rule for the search (the
missing share of the width), and one count per supply for the judge (`supply: parts stand in the way of its width`). Not judged: ends that
share no outer layer, and lanes that bend; what parts that cannot move take from a way between two parts that cannot move is not held
against the search.

### 4d. Local refinement - `place --strategy routable --refine [--seed N] [--time-limit S]`

For an already good, dense placement the global rounds of `routable` can score worse than the input and
change nothing. `--refine` (`fluxplace/refine.py`) starts FROM the input and only makes local moves, each kept
only when the gate score (`preroute.score`, the single objective) improves and `legality.Legal` finds no
violation the input did not already have: nudge a unit (IC + support parts, or a single part) <= 3 mm
(toward its weighted pull first, then 8 compass directions; 3 / 1.5 / 0.75 mm), rotate a unit +-90 degrees,
slide a support part along its IC's edge (0.5 / 1 / 2 mm), swap two same-footprint parts, swap two units of
similar size (area within 25 %) - the swaps only when each side is pulled toward the other's seat. A cheap local filter
(class-weighted length + budget excess of the touched nets) discards hopeless candidates before the full
score is computed (~0.09 s on 337 parts). Passes repeat until one keeps nothing, `[placement] time_limit_s`
(600) or `max_passes` (30). Deterministic for a given `--seed` (visiting order); fixed/locked parts never
move. Sequences of kept nudges can add up to more than 3 mm per unit.

### 5. Legalise with channels — `fluxplace/legalise.py`; the `pack` fault

`legalise(B, targets, fixed, cons, hot)` removes overlaps by pushing movable parts
along the axis of least penetration (relative order survives), never moves fixed or
locked parts, handles both board sides (through-hole parts occupy both), and keeps
clear: fine-pitch ICs (pitch <= 0.5 mm) inflated per side by `max(0.6, 0.06 x pins
on that side)` mm; connectors with >= 40 pads 1.5 mm beside the pad rows;
track-forbidding rule areas (their own part, e.g. the antenna, exempt); `[[keepout]]`
rectangles (through-hole always, SMD when the keepout names the side and has no
`max_height_mm`; `allow` globs exempt); and corridors, i.e. cells where the coarse
demand map exceeds capacity (passives are lifted out when a legal seat is near).
It raises `PlacementError` instead of returning a part outside the outline or an
overlap it could not remove.

**The `pack` fault (> 1 m):** `placement._compact_blocks` pulled each block toward its
neighbours' centroid and pushed overlaps apart asymmetrically; neither has a fixed
point, so the whole arrangement walked ~4 mm per sweep (2 m after 500 sweeps on the
337-part board, 12 sheet blocks) while locked parts stayed at their true
coordinates and `place` shrink-wrapped the outline around both. Fixed by holding the
area-weighted centroid every sweep and falling back to the shelf layout when
compaction ends bigger than it started. Also: `place` now centres on the board when
parts are locked, and **every** path (`place` all strategies, `auto`) calls
`placement.check_extent` before writing: with a fixed outline (`--no-outline`) a part
outside it, with a redrawn outline a result more than `--max-growth` (4; `auto` 6) x the
starting area, or > 1 m, aborts with `REFUSED` and writes nothing.
