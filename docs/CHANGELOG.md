# Change log (moved from the README)

## Unreleased

- `lay` takes a branch of a `[power]` net narrower than the net's width when what hangs on it proves it: every load behind it is known (`[[dcdrop]]` with
  that one part as `to`, a capacitor, a resistor) and the heat over the whole laid length is within the rise. The answer names the proof (`branch`).
- On a cut-out piece `suggest`, `probe` and `lay` keep new copper inside the rectangle, as `put-back` asks. The note of the piece (`.cutout.json`) goes
  along with every edit and into a session, so `put-back` takes the last edit as it is.
- `suggest`: the step limit grows with the window. A search that still meets it says `not finished` (`finished`: false) instead of `no grid path`.
- `put-back`: open connections are counted with the areas filled anew. It refused boards where an area had taken over the work of a removed track, and
  passed a new track that split an area.
- `cut-out`: copper areas are cut to the piece. Every check of a small piece filled the areas of the whole board.
- `route`: the vias in a large pad keep the hole spacing of the board on every grid and with every drill. 0.7 mm was rounded to whole grid steps.
- `marks`: a mark keeps clear of the box around a round courtyard, as the placement checks ask; the route stopped at one beside a mounting hole.
- `marks`: the guard of the command line no longer refuses the board for the marks it adds.
- `marks BOARD --out O`: three alignment marks for the placing machine on every side with soldered chips, two more at the parts named in `[marks] local`.
  The `pipeline` sets them before the fanout, `route-ready` names a side without them (ALIGNMENT_MARKS_MISSING).
- `[flow.autoroute.thin_branches]`: on the nets named there small parts (filter capacitors, resistors) hang on thin branches; the wide track joins only
  the pads that carry the load. One width for the whole net led the wide track past every small part and took the room of other nets.
- `stretch --copper`, `--routed R --routed-out R2`, `--step`: a board grows with its tracks, so a nearly finished route goes on with more room instead of starting again; `[stretch] hold_x`, `hold_y`.
- `stretch --copper` puts locked copper right that came too close to other copper: single supply vias are left to the router, other vias slide to a free place, a pair comes off whole and is named for `pairs`.
- `route`: a pin that came with locked copper of its own (a stub with a via, say) goes on from any of it, on every layer that copper is on. Only the pad
  counted, so a pin whose locked via was its way out needed a second way, and was given up as shut in where there was none.
- `route`: on a large board the first search heads for its goal 1.5 times as hard from the start, not 3 times and 1.5 at the end. Fewer nets cross where
  a way round was free; the repair starts with less to do and ends with fewer connections open.
- `[flow.autoroute] free_supply_vias = true`: a supply pin with one locked via beside its pad, on a net with an area, loses that via and its stub before
  the route; the router lays the pin itself and can move its via when another net needs the place. Vias in pads, shared, larger or doubled ones stay.
  `route-ready` knows this: a pin shut in only by such vias is no fault (PLACE_ESCAPE_UNRESERVED).
- `move-part --places-of START`: brings the input of the next route to the places of the routed board it goes on from, judged against the copper of that board.
- `placetour`: a candidate that takes a track between two parts off no longer loses the rest of the board.
- `route`: on a large board the supply pins that vias cut off from their area are joined again one by one, each judged for itself; the search that may
  push others aside gets only the rest. They were laid all at once and judged as one: a single jam gave everything back.
- `route`: the pieces of every supply are counted once more at the very end, joined on free ground or named as open. A joint, a polish or a row of
  vias laid after the last count could cut a piece off without a word, and the connections were counted against areas from before those steps.
- `free-pins --bend` ends when two passes in a row free one pin at most and have a place to try for less than a tenth of the pins shut in.
- `route`: a slanting track keeps the full distance from an inner corner of the board (it was asked at the grid points only, 0.004 mm too near).
- `free-pins` and `pairs` could wait for ever after their last piece of work: a worker that was told to stop just before it waited for its next task slept
  on. Worker pools now end by themselves (`procs.pool`), and what does not stop is killed.
- `free-pins --bend N` (on, 4): a pin that is still shut in gets its stub and via on a fine grid where at most N nets pass, and those are laid round it
  at once; where one of them does not come back whole, everything stays as it was. The tiles are smaller (`--tile 12`, was 24): a large tile spent its
  time limit on a few pins.
- `route`: a supply whose areas were cut apart is joined again, or named as open, wherever it was cut. The vias at large pads and layer changes of a
  supply passed for joined to each other, so the repair never heard of some of the pieces. Pieces no pin stands on get no track any more.
- `route` with `start`: the wide supply corridors and the vias that join the areas of a supply keep off the tracks and vias of the earlier board where
  there is other room, and those vias come back where they stood.

- `route` and every step that reads the lock class of all nets: the pairs and controlled nets of a board are looked for once, not once per net. On a
  board with 3,300 nets that was most of the minute before each run, now under a second; the classes are the same.
- `[flow.autoroute] keep_ways_out = true` (with `start`): the stub and via of an open pin on the earlier board are fixed copper during the run, so a pin
  that `free-pins` or a hand got out of a dense place is not shut in again when its net is given up. What no way used is taken out at the end.
- `free-pins`: new command. On a routed board whose repair gains no more, pins that cannot leave their side get a via; what is in the way is laid
  again and small parts step aside. The router goes on from the result.
- `pairs`: the two legs of a pair are evened out over the whole path (also through a protection part) and by the length KiCad counts, the run inside the
  pads included. Before, each section was judged by itself and without that run.
- `route-ready`, `PLACE_ESCAPE_UNRESERVED`: a pair or clock that is laid already crowds what lies beside its tracks, not beside the straight line between its
  pads; a pin whose way out on the board of `[flow.autoroute] start` is still free needs no second one; with `[route] via_in_pad` the pin's own pad is a via site.
- `route`: a large board that goes on from an earlier result (`start`) keeps every connection the earlier board had. Vias on the line of a narrow supply
  corridor, vias in the middle of a straight track and nets of one via only were dropped before.
- `route`: a tight place at a small part no longer narrows the whole corridor of a supply between two large pads.
- `route` calls a board with a supply below the width or the vias its current needs "NOT clean" (exit code 1); `[flow.autoroute] supplies_short_ok`
  names those that may stay so. Such a supply is laid anew at the end, with all its vias, while thinner nets make way.
- Where pins leave no room for the width a supply needs, `route` lays up to three further tracks beside it. A run that goes on from an earlier result
  or its own state keeps them, and the rows of vias.
- `raildrop`: every supply with a source and declared loads is solved on all of its copper with all loads at once. After a clean route it gets the areas
  and vias it lacks; the review and `[[dcdrop]]` judge by the solved currents (`docs/commands/route.md`).
- A shortened report keeps the lines that say what the command changed (`route-ready --strip-stale: removed ...`).
- `[flow.pairs] engine = "native"` lays the pairs group by group, keeps the best of several starts and keeps the pins beside them reachable.
- `fluxplace jam show` / `jam try`: the places where a route is stuck, every way there in a form that can be drawn anew, kept only when better.
- A route that ends unclean leaves `OUT.best.sol` and its state; `[flow.autoroute] resume = FILE` goes on from exactly that. New settings beside it:
  `nice`, `starts`, `share_supply_layers`, `loosen`, `[[flow.autoroute.fill]]`, `via_in_pad = [pads]` with `[fab] filled_vias = true`.
- `review` ends with the deal breakers in three groups (cannot be built, will not work as drawn, not shown yet) and explains matters of degree under
  "Worth a second look"; the delivery text says the same. The level stays: `PAIR_SKEW`, `PAIR_STUB` and `PAIR_IMPEDANCE_OFF` past their hard limit
  are a FAIL, between target and limit a WARN. No option changes that.
- `review`: a pair that goes on through series parts (capacitors, resistors) is also judged as a whole: the signed skews of its sections are added up and
  held against the same target and limit. The row names the sum and each section; an open or unmeasured section makes it `PAIR_UNMEASURED`.
- `review`: a via hole that opens into a solder pad is a FAIL (`VIA_IN_PAD`) unless `[fab] filled_vias = true` says that it is filled and capped.
- `route` asks one question more, `layers`, when the copper layers do not do for the supplies or the tracks: keep, other roles, a larger board or more
  layers, with the cost of each. Only a person answers it; `--assume-defaults` keeps the layers and says so.
- The last steps of a clean route are on by default: supplies are solved and widened (`[flow.autoroute] carry`), loose copper goes and the mask windows
  are cut again (`close`). `false` switches each off.
- A supply that could not be measured counts as short: the result is "NOT clean" with exit code 1, where it passed without a word before.
- `review`: a supply with a load of undeclared current keeps its `POWER_WIDTH` / `POWER_VIAS` FAIL, and the row names the load. Where the solve
  cannot run (no scipy or Pillow, KiCad fails) the rows stay as they are with "not solved: why"; `route` ends normally with its record.
- `route`: `supplies_short_ok` takes off each accepted supply once, however many lines it has; another short one no longer disappears behind it.
- `route`: a net given up after the search counts in `open`, in the last line and in the exit code. The number is KiCad's own.
  This holds also when that board is refused and none is written.
- `route`: a missing `resume` or `start` file is refused before the older result at `--out` is removed. When nothing of the earlier state fits, the log
  says so and the search starts at its usual price. `area_layers = "In4.Cu"` is one layer.
- Parts and tracks together (`coplace`): a net with a filled area can be asked for at a wider track; before, the engine stopped on it.
- Pairs: a net name with a blank in it no longer stops the pairs engine.
- `review`: the ways out of pins are taken as given only where the open connections were measured.
- Supply planner: a `[[dcdrop]]` row on a ground `from` one part `to` another is one current. The parts it leaves the board through are measured apart, under `GROUND@return_out` (report: "returns to GROUND, where they leave the board"), and the width is no longer asked for the sum of both ends. The barrels asked beside each part stay as they were.
- Supply planner: loose pieces of ground under 2 mm2 that the fill drops no longer fail the plan. The `ground LAYER` line names them ("N loose piece(s) under 2 mm2 dropped by the fill"). Larger ones, and those in an area that keeps its islands, fail as before.
- **A short supply says why** — `route` names for each branch of a supply that
  falls short what keeps it from its width: no room for its vias, no room even
  alone on the board, or its way taken by other supplies, and by which. The search
  for a better order ends when no order can help or four in a row gained nothing.
  `[flow.autoroute] supplies_partial = true` writes the supplies of a failed plan
  to `NAME.supplies.kicad_pcb`; the route stays failed.
- `silk`: `[silk.pins]` and `[silk.labels]` name the pins of a connector and the connector; `[[deliver.option]]` lists the parts of an option apart.
- `sync-nets` takes a pin off its net when the schematic no longer connects it, and also a pad the schematic does not list at all: read its output
  when a board carries pads that are only in the layout; `tune` finds pairs named only in `[pairs.*]`; `versions accept` sees
  other part numbers, values, 3D bodies and a moved reference; `sourcing` reads price steps from the packaging on hand; `seat` puts named parts at
  exact positions on a routed board.
- The two lines of a pair are given up last: on a board without room for all nets they stay while single nets leave their lane, the repair takes them
  first and with its whole budget of steps, and a try may cost one single net for a line of a pair but not the other way round.
- `stretch --jams ROUTED.autoroute.txt` puts the room of a growing board where the last route of this placement left connections open. Pin density alone
  can send it to a part of the board that the router had no trouble with.
- `stretch`, `via-room` and `move-part` keep the support distance of a part that has only a soft `near` rule, as `route-ready` asks it. Before, such a
  part could leave its limit without a word.
- `[power."NET"] area_layers`: a supply or ground that is too narrow on its own plane layer gets a further area on a free plane layer.
- `[flow.autoroute] start_layers = {"In4.Cu" = "In3.Cu"}`: a board that got more layers can go on from the routing it had with fewer; the table gives
  the layers of the earlier board the names they have now.
- `route --out`: a large board (over 20,000 tracks and vias) with more than 100 connections open is handed over at once, its areas not filled and
  KiCad's check not run; the output says so and the exit code is 1. Where the board was routed before and the check has to choose between the two
  routings it still runs. `[flow.autoroute] check_unfinished = true` fills and checks always.
- `docs/ROUTE-WITH-AI.md`: a dense board from stackup to the last connection: what to settle before the first track, how router and agent take turns,
  how to clear a place by hand on a cut-out piece, when an edit becomes a rule, what brought how much, and what is not proven yet.
- The `pipeline` makes room for vias (`via-room`) between placement and fanout when pins have no place for one; `[via_room] auto = false` switches it off. The
  gap table of the placer has the new kind `via-shut`, counted in its score before the open connections. `via-room` takes the project file of the board along.
- `route-ready` counts the pins of a placement that no via fits beside (`VIA_PLACE_MISSING`, a warning; boards with three copper layers or more, before any copper).
- `fluxplace via-room BOARD`: small parts step aside for pins that cannot take a via because the parts of both sides leave no place for one, as behind a
  ball grid.
  No part comes to stand in the way out of a fine-pitch pin.
- `fluxplace move-part BOARD --part REF=X,Y[,ANGLE[,SIDE]]`: one part, or a few that trade places, by hand; SIDE (F or B) turns it to the other side; refused where a rule would newly break.
- `fluxplace more-layers BOARD --copper N`: more copper layers for a placed board, names on the board keep their meaning.
- `fluxplace cut-out` / `put-back`: a rectangle of a large board as a board of its own, for `window`, `lay`, `unlay` and `suggest` in seconds instead of
  minutes; only the edit goes back, and nothing the check on the piece could not see.
- `route-ready` names pads nearer to the board edge than the project's rule (`PAD_AT_EDGE`, a warning): no router can move them.
- Router: a supply pin whose fan-out via already stands on the area of its net stays on it. It was given a second via beside the first, which took a
  place from the signals; the vias a large pad came with now count for the number its current needs. The log says how many pins stay as they are.
- Mask windows: where the net of a drawn window has an area, the whole window belongs to it; another supply or the ground no longer lies bare in it.
- `[route] via_over_pad_edge_mm = 0.05` (with `via_in_pad`): the filled and capped hole may reach that far over the edge of its pad, so pins 0.25 mm
  wide take a via too. Router and fan-out. Default as before: the hole stays 0.05 mm inside.
- `[flow.autoroute] trade_open_nets = true`: the repair also keeps a try that leaves as many nets open, when those were tried in vain less often; the
  open ones move on to where there may be room. Off by default.
- `route`: a signal keeps no track or via that joins nothing; the log says how many nets had one.
- `[flow.autoroute] open_ends_out = true`: the repair gives a pin that other tracks shut in a way out to a via, as a step of its own, and keeps it though
  it joins nothing yet; the next turns go on from there. What still leads nowhere at the end is taken out. No gain on boards far too full to lay. Off by default.
- `[flow.autoroute] clear_under_balls = 2.0`: a net without a pad under a ball package pays for its way there, and with `start` a signal that only
  passes there is laid anew: the room under the balls is for the ways out of the balls. Off by default.
- `[flow.autoroute] guard_places = 0.25`: on a large board every pin that has to change layer keeps a via place; the others now pay a share of the price
  of an overlap for lying on it, and a pin that lost its connection gets its place back. Off by default.
- `route --out`: a routing that is not taken is kept as `O.routed.kicad_pcb`, and a start that has only its fan-out vias no longer wins against a
  routing because of one new kind of error.
- `[flow.autoroute] share_supply_vias = 2.0`: before the board is routed, small parts between a signal and a supply give up their own supply via and use
  a neighbour's over a track of at most that length. It frees places for the vias of signals where a board is full on both sides. Off by default.
- Router: when the repair gains hardly anything by moving one net after the other, it takes out all copper in a small square round an open pin and lays
  it anew together. Five small boards with more nets than fit, same time: 110 connections open before, 104 now.
- Router: the threads of the repair take nets far from each other's work, and a turn that lays squares anew gets no more time than one that moves nets.
- `fluxplace stretch BOARD --grow L,R,T,B`: grows the board by a little and shares the new room out between all parts instead of leaving it as a strip at
  the edge.  What a second board fits on keeps its place, edge connectors ride with the edge, no rule that held before is broken.
- Router: tracks that only pass by keep off the outer layers when there are signal layers inside, so the pins are not shut in between them; the pushing
  search starts at the pin that is shut in. Three small boards crowded on both sides: 24, 48 and 41 connections open before, 2, 0 and 5 now.
- Router: the pieces of a supply are joined by tracks, a net with one walled-in pin is joined as far as it can be, and every board keeps nearly half of
  the time for the repair if the search does not get all nets untangled.
- Router: a large board is planned on coarse squares first, and every net searches in its corridor. The search of such a board no longer ends early
  while an overlap is still cheap. The same board with 3000 nets, same time: 2796 connections open before, 2565 with the corridors.
- Router: the repair joins one pin of a net at a time and goes on while that works, instead of all its open pins at once. The same board with 3000
  nets: 1874 connections open on the finished board, 2072 before. The search ends with some rounds that aim less hard, and a net in conflict
  searches a wider corridor instead of the whole board.
- Router: `[flow.autoroute] start` goes on from an earlier result that has open connections: what is sound in it stays, the search is left out and the
  repair takes the time. Vias in pads are read back as well. The repair counts the pieces a net is in: its number is now the number of the result.
- Router: going on from an earlier board (`start`) joins the supply pins to their areas again first. They were left bare until after the repair: on a board
  with 3000 nets the signals went from 1845 to 1236 open, but the main ground lost a quarter of its vias. With
  the pins joined first, the same time brings the whole board from 1874 to 1474 open.
- Fanout: with `[route] via_in_pad = true` (holes filled and capped) the via of a supply pin stands in its own pad and leaves the ground beside it to
  the signals; the same board 2310 open, 2515 when only the router put its own vias in pads.
- `route` runs KiCad's check of its result once, and does not fill the areas again for it when many connections are open: over an hour less on a board
  of that size.
- `fluxplace stretch`: a capacitor keeps the limit to the pin it serves as the check of the clusters takes it.
- `fluxplace stretch`: with `[stretch] dense = N` the new room goes where more pins than N stand on a cm2, and hardly elsewhere.
- Fanout: the second try for a pin that is shut in keeps the edge clearance the project asks for; it knew 0.3 mm only.
- Router: on a large board every pin that has to change layer keeps a via place while the others are laid, its own pad included where holes are filled
  and capped; pins move on to their next place for one that would have none. The same board 2144 open, 2310 before (without the pins' own pads).
- Router: one or two long searches held up all other threads at the end of each round, of the lift and of each repair turn. The slow ones go first and
  the last are called off; the log names the nets that took longest.
- Supply plan: small pads step aside for the heavy supplies. The supplies are planned first; a small pad keeps its hole through all layers
  beside them, and in their way only when it could not get out otherwise. Pads that stay shut in are named. `turns` sets how long the
  order of the supplies is searched; the option `alone=1` of the program shows what each supply lacks with the board to itself.
- Trace plan of the native placer (`plan`): traces that cannot reach each other are laid side by side, a job that no longer collides is
  left alone, later rounds lift only the pieces that collide, and a net with many taps to a plane is one job per part. The plan is the same
  with any number of threads, but not the one an earlier version gave. About four times sooner on 900 parts.
- `[flow.fastplace] threads` may be as large as the number of cores (it was cut to 8); the copies that judge placements stay at 8. With
  fewer starts than threads the rest lay the traces of `plan`.
- The exact check of the plan measures the short way from a pad to the via of its plane at the least track width, as it is laid. It was
  measured at the width of the supply: clean plans were called faulty and the jam loop (`jam`) moved parts for it.
- A move of the native placer is priced against its neighbours only: the same placements, sooner on large boards.
- Judged step (`tournament`): when KiCad passes no candidate, the board as it came is read by the same check and stays unless it has more
  findings. A smaller outline is measured against the best clean full one again after its full route, supply by supply. A check that gives no
  answer loses one candidate, not the run.
- The automatic blocks of a board of thousands of parts are found in seconds instead of many minutes; the blocks are the same.
- Judged step (`tournament`): every short track of a supply counts, not only its worst. A candidate carries them as `branches`, and `lack` is
  the sum over all of them. A smaller outline is refused when the tracks of a supply lack more together, or when it has more short widths
  than the best clean board. What the plain step inside the tournament logs is no longer dropped.
- Judged step (`tournament`): how much a short supply lacks is taken from the measurement of the laid board, not from the router's words.
  The words print a tenth of a millimetre while "met" is decided far finer: a supply that reached 3.97 of 4.00 mm printed as "needs 4.0 mm,
  4.0 mm measured", counted as wholly missing, and a smaller outline with half the width won. A candidate now carries `lacks` (by supply),
  `worst` and `lack`.
- Judged step: the supplies are compared each for itself, the one that lacks most first, then their sum. An outline in which one supply
  gets much shorter is refused although another gains more than that; the reason names the supply.
- `place-routable` logs when the copies that judge placements gave no answer and the placements are judged one after the other (the same
  answers in the time of one core); before, only a number in the module said so.
- `place-routable` with a declared heavy supply no longer waits minutes per round: the copies that judge candidates hung in KiCad's library
  (the supply planner read the board in each) until their wait ran out, then every candidate was judged one after the other. The terminals of
  the supplies are read once, before the copies are made; a copy that would load a board ends with an error and its share is done in the
  main process. Same answers, much sooner.
- Judged step (`tournament`): the rank has one more place, between the supply widths missed and the area: how much the short supplies lack
  (`lack` of a candidate, the share of its width each lacks, from the router's own words). A smaller outline that leaves a short supply shorter
  is refused and says so. Boards with a supply that is short everywhere can keep a larger outline than before.
- Judged step: `repeatable` is false also when the router was cut short only on candidates that lost (the smaller outlines). A routed board
  that was judged is taken again only when the engines that plan and measure the supplies (and every other engine a module of the router
  names) are unchanged as well: boards judged before this change are routed once more.
- Bypass capacitors on a shared rail: no chip of a block gets a second equal one while another chip of the block has none; a `support` row
  is taken before any guess. Boards with capacitors numbered chip by chip get other owners, and with them other near limits.
- `BULK_NO_OWNER`: a warning for a bulk capacitor of a planned supply that no support or near row names while others of that rail are named.
- Supply planner: a supply branch that cannot be laid at all is reported as not met; it ended the run with a division by zero.
- `SUPPLY_NO_SOURCE`: with `[flow.autoroute] supplies = true` the ready gate fails a heavy supply without a source part on the board and names the
  parts that could be it. Before, the planner refused after minutes. `SUPPLY_SOURCE_SMALL` warns when the named source is a small part beside a
  large one that joins the same rail.
- Supply currents: a test point and a diode to ground draw 0 A, and a shunt is a series part of unknown current instead of V / R. They were planned with
  the whole current of the supply, or with thousands of amperes. A declared `[[dcdrop]]` current now wins for every part. Results change for boards
  whose loads are not declared.
- `ready` line `layers`: the role of each copper layer, and `LAYER_ROLES_NO_AREA` when a supply needs an area and no layer may carry one. See docs/LAYERS.md.
- The layer orders and stack-up rules come from published guides (Altium, TI, Microchip, ICD, JLCPCB, PCBWay and others), each with link, trade-off and the
  opposite view where sources disagree; what has no source is marked as our own estimate.
- The layer count is judged before routing (wire length, supply areas, rings, pins; OK / TIGHT / NOT ENOUGH), a search of the whole-board
  engine that ends by itself with more than 3 % of the connections open (`[layer_plan] stall_share`) counts as stalled, and both ask: other roles, move parts, grow, two more layers. Layers are never added
  without an answer. `ready` and the route stage can stop at exit 3 on boards that passed before; `route` takes `--answer` and `--assume-defaults`.
- `floorplan`: a support part, or a part of a hard `[[intent.near]]` row, whose pocket is full of other small parts with limits of their own is
  seated together with them by an exact search (0.25 mm grid, four angles, the sides the board allows). When no packing exists, one large
  movable part beside the pocket moves by 0.5 to 2 mm and the search runs again. A pocket without an answer is named: the parts that fill it, the large
  parts tried or held, and whether "no packing exists on this grid" or the search was "stopped by time". 90 s per pocket, 300 s per run.
- `route-ready` warns (`PAIR_ORDER_CROSSED`) when pairs between two parts stand in another order at the second one, with both orders; the
  repair loop does not spend time on the crossings they make.
- Repair loop: says when the start has more hard faults than its time can cure, and when the first lay or a window ended by its time limit.
- `ready` and `route-ready` fail (`AREA_NOT_LAID`) when `[flow.autoroute]` is on and a filled area on the board on a plane layer belongs to a net
  that is neither a ground nor `pour = true` in `[power]`: the engine refused such a board only at routing time.
- Repair loop (`[flow.loop]`): a net is joined on the copper that is there; unlocked tracks in its way are taken out piece by piece, also far
  from the fault, and laid again (`coplace-through`, needs `rustc`). It comes before the lays that empty whole nets.
- Repair loop (`[flow.loop]`): small parts in the way of a net are shifted, turned or swapped and the nets they touch laid again in one
  native step (docs/COPLACE.md; needs `rustc`, else the older steps run). No repair moves a part more than 2 mm (a longer part: its own
  length) from where it stood when the run began. A fault that is left names why no part was moved for it.
  Known fault: on one of four boards tried it left one connection to the ground area open. Do not take its result as finished before KiCad's check
  shows no open connection.
- `schematic` refuses with the fault, the parts and the cure in its last line instead of "N undocumented part(s)".
- `SUPPLY_NO_CAP` names the rail's capacitors and the pins they serve, or says that the netlist has none.
- `PORT_DC_TOLERANCE`: a clamp to ground behind a series resistor may conduct for good when its facts `vbr_min_v`, `vbr_max_v` and `clamp_w` are stated;
  its heat is graded against the rating, and the parts behind it at the clamp's hot upper voltage. Without the facts it fails as before.
- `[intent.connectors] opening`, `[placement.connectors] opening` and `[[intent.edge]] front` are read as the footprint is drawn in the library,
  like `[intent.mate]`: for a part on the BACK `+y` and `-y` are now turned over. Results change for back-side parts that declare one of them.
- Escape reservation: uses `[escape] via_pad_gap_mm` like the fan-out solver, and two pins of one net on one part may share a via.
- A locked part beside the outline is named as a warning; a loose one still fails the floorplan.
- A bypass capacitor is seated and graded at the chip's supply pin, not at an input tied to the same rail (needs pin names in the spec's
  `pinmap` and a pad named as a supply; everything else as before). Boards may show capacitors as too far that passed beside a tied input.
- Escape reservation (`route-ready`, fan-out claims): a pin that finds no via site because a neighbour's reservation took it gets one when the
  neighbour can take another. Fewer `PLACE_ESCAPE_UNRESERVED`; the sites of the neighbours concerned can differ from before.
- `[[intent.near]]` between parts that share only a supply is measured on that supply however many pads it has (before: rails of more than
  12 pads fell back to any two pads, so a capacitor turned the wrong way could pass). Boards may show new misses. See docs/INTENT.md.
- `[flow.loop] enable = true` (with `[flow.autoroute]`; keys `seconds`, `threads`, `seed`): `route --board B --out O` and the placement
  stages repair their result until every check passes. Each round the worst finding gets the cheapest repair; a step stays only when no
  hard fault is new and the total is better. `PASSED` (exit 0) only when every check ran and passed and KiCad is clean; else the best
  board, what is left and exit 1 (`BUDGET`, `NOT_CHECKED`, `IMPOSSIBLE`, `EXHAUSTED`). Held parts never move, a hard `[intent]` rule is
  never broken or broken further by a repair, the user's copper areas stay. Off unless it is asked for (docs/commands/route.md).
  A `.kicad_pro` or `.kicad_dru` beside `O` that is not the input's is moved to `<name>.old` (next free name) and named, never removed.
- `floorplan`, `place` and `intent --apply` refuse, before anything is placed, rules that no placement can meet together: a part whose
  written coordinate lies in a hard room that excludes it (or outside its own room), a room with no free place left for a part, hard
  distances that cannot reach between two written coordinates. `intent` lists them. `[intent] contradictions = "warn"` reports only.
- `fp-check`, `route-ready` and the parts gate refuse a chip footprint drawn mirrored (`FP_PINS_CLOCKWISE`): pins that run clockwise seen from the top.
- Fixed (supply plan, returns): each declared return has its own barrel count. A measured overload raises the ask of the part it was
  measured at, at most to three times what its current asks; a part whose own count stands and measures met no longer fails because a
  neighbour was raised. A plated hole in a ground pad is counted and measured as one barrel of its drill, and the rest of the current
  gets barrels beside the pad: before, any hole switched the return off, unmeasured. A return that was not measured is reported as
  `NOT CHECKED`; a `[[dcdrop]]` row on a ground that is not read as a return is a `WARN` line.
- Changed: a `[[dcdrop]]` row whose `net` is a ground (`from` = a part, `current_a` above 0) now also declares the current that returns
  through the pads of that part. The supply plan (`fluxplace/supplyplan.py`) stands the barrels this current asks beside those pads, down to
  the ground planes, and measures them; such a row was read for its voltage drop only before. `current_a = 0` asks no barrel. The plan's
  report has one line for every such row: `current GND: U2 returns 12 A through its pads: its [[dcdrop]] row on GND sizes barrels to the
  ground planes, less what the plated holes of its own pads carry`.
- A rung of `close` that runs in a process of its own finds a relative `[docs] datasheets` beside the board's project as well, as the run itself does.
- `corpus`: a baseline that is empty or did not finish is refused; `NOT READY` counts as a failure in the history; the tree of `--baseline-ref` has a name
  of its own, so two runs do not remove each other's.
- `fab`: every line of the JLCPCB order must carry the reference and LCSC number of the exported BOM; two codes exchanged between two parts passed before.
- `session_usage` of the project server counts calls, errors, bytes and time per operation; a call works on the specification of its own revision.
- Router: where a supply has no area at a pad, the track that joins it carries its current: it is made as wide as that needs, with as many vias as that
  needs. What stays too thin is measured, named with the width of the track and counted in `width_short`. New log line `joins: ...`.
- Router: the ends of a heavy supply are the parts with the most pad copper on it, however small the single pads are, or what its `[[dcdrop]]` rows
  state as `from` and `to` (each load with its own `to_a`). A supply that cannot be measured counts in `width_short` and in the new number
  `width_unmeasured`; small pads that carry a share of the current together get the vias for it.
- Router: a ground whose current is declared in `[power]` (from 1.5 A on) is measured like a supply and counts in `width_short`. Its ends are the parts
  that also carry a heavy supply, or what `[[dcdrop]]` states; pads that hang on spokes count with the width of the spokes, and the line says so.
- A part may stand behind the body of a through-hole part. On its far face such a part counts with its leads and `[placement] lead_margin_mm`
  (0.5) around their pads, no longer with its whole courtyard. Mounting holes, stand-offs and footprints with a courtyard on both faces count whole as before.
- Router: a supply that runs as tracks has a width for each layer, what its current needs in the copper there. The width of the thinnest copper inside was
  asked on every layer before, and where that had no room the track stayed thin. New log line `track widths by layer, as the current needs them: ...`.
- Router, supply plan and its judge: a `[[stackup.layers]]` row with a `weight_oz` and no `type` is copper, and a weight that is not used is named in a `CHECK:` line with its reason.
  The layers there may have the names the board shows, as in `[preroute]`.
- `floorplan` on a board that holds every part: a pin the fan-out check or the breakout gate plans no escape for, but that has a free way out, is "not proven, the router decides" (named, counted, exit 0); a pin that is shut in still fails. A through-hole signal pin counts as reached by its barrel and gets no fan-out copper (docs/commands/floorplan.md, docs/commands/fanout.md).

## 0.37.1 - 2026-12-28

- The repair starts with many short tries and lets each further turn look four times as far: a few long searches used up the time of hundreds of nets.
  Both versions side by side, 130 s on two threads: 219 connections open before, 178 now; 173 before, 144 now; a board with little left 62 and 65
  (counted by the router).

## 0.37.0 - 2026-12-28

- The repair takes every open net for itself: it may push others aside, those are laid again at once and may push in their turn, and what comes out
  stays only if nothing overlaps and fewer connections are open. A whole group was judged as one, and the gains of a few were lost with the losses of
  the rest. The threads work side by side; the first turn moves up to 4 nets for one, each further turn twice as many, and it ends when a turn brings
  nothing. Public boards with more to lay than there is room, both versions side by side, 200 s on two threads: 219 connections open before, 154 now;
  159 before, 130 now (counted by the router).
- The search ends whenever a quarter of its time brought less than a tenth of the nets and a fifth of the places in conflict, not only late or after ten minutes; the repair gets the rest.
- The closing line names the stage that the time limit ended and says when the search had settled before it.

## 0.36.3 - 2026-12-27

- Fanout, breakout templates and the escape planners keep the project's copper-to-edge clearance; 0.30 mm was built in, whatever the project asked.
- They also keep out of solder-mask windows drawn in a footprint; only windows drawn on the board itself counted. A window belongs to the net of the
  pad it opens, else to the area that covers it. Windows over pads of several nets, and footprints that allow mask bridges, are left alone.
- `route-ready` refuses tracks and vias already on the board that are too near to the edge (`COPPER_AT_EDGE`) or in the mask window of another net
  (`COPPER_IN_MASK_WINDOW`): no router moves what is laid. Both follow the severities of the project.

## 0.36.2 - 2026-12-27

- The log names a grid that wastes room: tracks and gaps of 0.13 mm take 0.30 mm on a grid of 0.05 mm and 0.26 on one of 0.13. On a public board with
  these rules, four minutes each: 410 connections open with 0.05, 145 with 0.1, 131 with 0.13 (counted by the router).
- The search ends in time also in the middle of a net, so the repair gets its share on a board whose rounds take minutes. The repair starts with a few
  nets and sizes its next group by how long the last one took.
- Large maps lie on huge pages: 10 to 20 % faster on large boards.
- With more than 100 connections open the fitting of lengths and widths is left for a later run, and the check at the end does not fill the areas a
  second and third time: same findings in 6 s instead of 29 on one public board. The time limit of KiCad's check grows with the board file.
- Tracks, vias and areas keep off the copper ring round a hole that is not plated; only the hole was known.
- Clearances are kept to 0.0002 mm. A track could lie 0.0005 mm too near, which KiCad reports.

## 0.36.1 - 2026-12-27

- An area keeps 5 um off the mask window of a pad of another net. It ended exactly on the edge of the window where that is a hair wider than the
  clearance, and KiCad calls that a bridge: 32 errors on one public board, none after.
- A slanted track keeps off the corner of an area that forbids tracks. It could pass over the corner between two grid points.

## 0.36.0 - 2026-12-27

- What is taken out at the end because it overlaps is searched anew in small groups, with leave to push others aside, for as long as time is left. A
  turn that leaves more connections open than before is undone. Branches of a net that lie well stay, only what is missing is searched. The log says `repair: 206 nets with 260 open connections, 59 with 119 after 8 turns`.
- A net with many pins of which one cannot be reached is joined as far as it goes. It lost all its branches when one was in the way.
- Measured against 0.35.0 on public boards with signal layers taken away, same time and processors: 103 and 25 connections open, 55 and 50, 274 and 218.
  These three were counted by the router itself, not by KiCad.
- The search on a large or slow board ends when it gains no more: from three fifths of its time on when the last quarter of the time took less than a
  tenth of the conflicts away, and after ten minutes when it took less than 3 in 100. A fifth of the time is kept for the repair in any case. The rest of the time goes to the repair (`settled: ...`).
- Supplies with twelve pads or more get their trunks between the parts before the tracks are laid, and the tracks go round them.
- A connection whose end is walled in is recognised by a look around that end. The search saw the whole board before it gave up.
- A connection that took a narrower width in the last moment is checked against the ground of its new width: 31 clearance errors on one public board.
- The board is written before its areas are filled, and the log has the seconds of each part after the search. On boards with more than 100
  connections open loose track ends stay: taking them away costs a full KiCad check per step, which was most of the time after the result.
- `[flow.autoroute] iters` (rounds at most) and `start = "earlier.kicad_pcb"` (begin with the tracks and vias of an earlier result) in the rules file.
  A start saves time on a board whose parts stand where they stood; what comes out is about as good as what went in.
- A track that a later via for the layer change of a supply lands on is taken out and laid again. It stayed in conflict to the end.

## 0.35.0 - 2026-12-27

- A board that cannot be finished in its time now comes out clean, with a list of what is open. What still overlaps at the end is taken out, looks
  for a way on free ground once more, and is named if it finds none; branches of a net that were not in the way stay. Overlaps used to stay in the
  result, and with more than a few of them no board was written. A public board with half its signal layers taken away: 0 conflicts and 0 errors with
  219 connections open, before 468 conflicts and 3,000 errors. The smoothing that waits for a board without overlaps now runs on such boards too.
  Boards of 2,000 pads and more keep 15 % of the search time for this.
- A pin on its way to its area gives up by distance (15 mm) and not by price. In a jam the price of a single via passed the limit, and after three rounds
  the pin was never tried again. Pins without a way are tried again every fifth round on large and slow boards.
- The best round is the one with the fewest conflicts and shut-in pins together, and the line of a round counts all shut-in pins, not those of that round.
- A jam gets room when the count falls by less than one in a hundred for six rounds. It waited for six rounds without any gain.
- Tracks keep the hole clearance to the drill of a plated pad, also where its ring is thin. An oval hole is checked as an oval and not as a circle of its
  length: on one public board that was 44 errors that were none.
- A supply whose copper is in two pieces says where each piece ends and how far apart they are, not "reaches 0.0 mm, narrowest around 0.0,0.0".
- `<out>.autoroute.txt`: every open connection, shut-in pin, conflict and error with its place, counted per kind and net. The log shows the first ones.

## 0.34.0 - 2026-12-27

- Large and slow boards of the whole-board router: on a public board of ten layers, 4,862 pads and 144 pairs, 24 to 35 pieces of 2,586 are left in
  conflict after three minutes on two threads. 0.33.3 left 543 after four minutes. What does it:
  - a place the search has settled is not searched again (seven of ten steps went there);
  - one net of a pair looks for its way beside the other, not on the whole board;
  - the price of an overlap is no longer let down every few rounds. A jam that has settled gets room from the best state so far;
  - a run that ends on its time limit hands over its best round, not its last one.
- Smaller boards on which a round takes long are searched the same way: a board of 825 pads that was left with 81 conflicts is routed without any.
- Boards with two planes: the first is ground and the second carries areas of the supplies. They were laid as tracks. With one plane they still are,
  and a `CHECK:` line says so.
- One net with a wide clearance no longer takes the fine pins of all other nets their way out: every net keeps its own clearance to pads, tracks and vias.
- A net laid as planned stays as planned, limits of vias and layers of a net are kept, and a net keeps the width it needs at its neck.

## 0.33.3 - 2026-12-26

- Drawn areas on signal layers keep the vias that stitch them together (counted as `stitches`). The areas stayed and every such via was lost
  when the whole board was laid. Only a via too near to the new copper goes.

## 0.33.2 - 2026-12-26

- The whole-board router needs about a quarter of the search steps per round on large boards, and its rounds no longer get slower as overlap gets dearer.
- On large boards the neatening step takes at most two fifths of the time that is left. It took all of it, and the pins that the areas cut off stayed open.
- The time limit is also looked at inside a round, and on large boards a pin that was cut off from its area looks for a way down within 15 mm. Hundreds
  of such pins searched the whole board, far past the limit.
- A heavy supply that is laid as a track because the board has only two plane layers is named in a `CHECK:` line, with its width. On large boards the
  track is at most 3 mm and the rest is reported as missing; more than 255 nets in one place end with a sentence and not with a crash.
- From round 10 on it names the three 5 mm squares with the most overlap, their layer and their nets, so that a placement can be changed early.

## 0.33.1 - 2026-12-26

- `route --out` refuses a board without its project file (`.kicad_pro`): its widths, clearances and vias are in there, and KiCad's own defaults were used
  without a word.
- The whole-board router names the nets and pads that are shut in every five rounds, not only at the end.
- A net of eight pads or more is a supply only with a supply-like name, two capacitors to ground, a coil or a pad of power size. Resets, enables and
  shared clocks were asked for a way to a plane at each pin, and the board was refused.
- Boards of 4,000 pads and more get one try with all processors instead of three tries that share them.
- The AI finish has five more rules, from a board finished by hand: joining a track along its length, split supply copper, who leaves a bundle first, long doglegs, feeds that double back.
- The router prints a line at least every 10 seconds or at the next round, with the time left.
- Power check: loads in `[[dcdrop]]` that add up to more than `[power]` gives their net are a warning, POWER_OVERCOMMIT.

## 0.33.0 - 2026-12-26

- `route --out` on a board that is routed already keeps the better routing: the new one is taken only when KiCad finds no more opens and no new
  error and it is shorter or simpler; else the board comes back as it was, with the reason. Both are measured in `O.route.json`.
- A net whose tracks were drawn wider than its class asks for keeps that width, and a result that puts any net on thinner tracks is not taken.
- Boards with areas on signal layers, such as a two-layer board with a ground pour, are routed instead of refused; the areas stay.

## 0.32.1 - 2026-12-26

- Copper layers with a name of their own ("Top" for F.Cu) carry tracks. Before, the whole-board router found no layer on such a board and left
  every connection open.
- An error the engine's last check finds on a net costs that net, not the board.
- Copper weight is read from the board's own stackup when the constraints do not give it (they go first). Before, every layer counted as 1 oz, so
  supply tracks on thinner inner copper came out too narrow for their current.
- Every run prints and records what it takes each copper layer for: signal, plane or not used, why, its copper weight, its height and the planes
  beside it, and names what it had to assume (`docs/commands/route.md`, Layers and stackup). The AI hand-over carries the same list.
- `[flow.autoroute]` without a `seed`: up to three tries run side by side, one per free processor, and the one with no fault and the least length,
  vias and corners stays (`tries`, `seed` in the record). On three boards the neatness score rises from 113.7 (mean of single tries) to 117.6
  in about the same time. A `seed` in the constraints runs that one alone.

## 0.32.0 - 2026-12-26

- `route --out` and `[flow.autoroute]`: the engine draws neater boards. Tracks that go the same way run as tight bundles, room is kept for the
  nets still to come, finished nets are drawn again as long as that saves length, corners or vias, tracks run straight into their pads, and
  matched nets are tuned with few tall bumps. On three boards of 91, 451 and 365 connections every connection was made and the router
  added no error; 0.31.0 added 43, 28 and 170 errors on the same placements.
- A least track width in the board's `.kicad_dru` (of a net class, a net or all tracks) is kept instead of refused. Rules on uncoupled pair
  length no longer stop the run; KiCad judges them.
- New fit pass after the engine: length, width, thermal spokes and dangling ends that KiCad still reports are cured on the copper itself, and kept
  only where the DRC gets no worse.
- A conflict that is left at the end costs its net, not the board: the fewest nets that end all conflicts are left out and named
  (`given_up`), the rest is written when KiCad agrees that it is clean. Before, no board was written.
- `O.route.json` has `kicad.router_errors`: errors that were not in the input already.
- The last step is the AI finish: `pipeline` and `route --out` write `<board>.ai-finish.md` with the instructions and the facts an agent needs to
  close open nets, clean errors and warnings and improve the routing by hand.

## 0.31.0 - 2026-12-24

- `route --board B --out O` and `[flow.autoroute] enable = true`: a native engine (needs `rustc`) lays all nets and supply areas of a board in
  one run: supply widths from the current, ground vias, +/- pairs, net ties and each net's own class, clearance and via. KiCad judges the file;
  exit 0 only when every connection is made and KiCad reports no error. Off unless it is asked for.
- Supply widths are measured as the narrowest cut of the real copper and reported as needed / reached per supply; what is short is named.
- `route-ready` grades support parts, power tabs and congestion by the rule that fits them.
- `silk` measures texts and outlines as KiCad draws them.
- Searches of `plan-route`, `floorplan`, `suggest` and `route-ready` run in Rust with the same answers; without a compiler Python does the work.
- `negotiate`: a net that no route can reach is given up at once, also on a slow machine.
- A check that did not run is never a pass.
- `parts-fetch --json` / `--verbose`: `tried` lists the sources that were reached. A source is asked only when the ones before it did not
  serve the part, so a missing element14 key is no longer reported for a part DigiKey or Mouser served.
- `parts-fetch`: a block, a throttle, a server error or a timeout is no longer remembered for 24 h as "nobody has it"; the outcome names it.
  Nexar's lookups are metered: its own answer is kept for 24 h in any case.
- `datasheets`, `parts-fetch`: several parts at once; every host gets one request at a time and at most 2 a second (element14 and
  jlcsearch 1, DigiKey 4, Mouser one per 2.1 s).
- `route-ready`: an escape check that could not run is a FAIL that no waiver covers (was a WARN, exit 0).
- A numpy that is installed but does not load stops every board command with exit 1, and `doctor` names it.
- **`place-routable` writes other placements than before, with every option off.** The plain step (no `tournament`, no `plan`, no
  `tidy`) with the same board, seed and settings does not give the positions it gave before these commits: d5f3ff2 (room for spokes, vias
  and net-tie vias at pads), ed71ca9 (parts leave the way of a heavy supply), 79993e0 (a via place for a small net on both faces),
  862486c (hard distances from the first step, held parts settled before the search). A placement kept from an earlier run is not
  reproduced by a new run; what was placed before stays valid only as far as the new rules pass it. In detail (whole-board placer,
  `fastplace`): (1) Always on since they were
  added: room for spokes, vias and net-tie vias at pads (NEED), parts leaving the way of a heavy supply (WAY), a via place for a small net
  on both faces, and the gate that refuses a candidate that breaks them. The spokes of a ground the whole-board router lays itself are
  asked for only where the constraints of the board switch that router on (`[flow.autoroute] enable`, or `tournament`): placements change
  there, and nowhere else because of it. (2) A hard
  distance limit (the support of a pin, `[[intent.near]]` with `hard`) is a broken rule from the first step, and the seating picks the
  parts it moves from every kind of fault: placements and the `hard` figure of a result change. (3) A part with a `[lock.at]` row that
  stands elsewhere is moved to its row before anything is measured; the record (`seated`) and the result line name it. (4) A held part
  in a keep-out, over the outline, on fixed hardware, or nearer than a hard `[[separation]]` allows to something else that cannot move,
  ends the step before the search, named (`stuck`). (5) A distance to a keep-out
  under a part that may move is measured where that part stands in each candidate (record `ROOM`): changes placements where such a
  `[[separation]]` exists. Options only: the trace plan (`plan`) changes plans, never placements; the neatness rule's search of
  repeated circuits may move a quarter as many parts as the free search has moves, and changes results only on boards with repeated circuits.
- Judged step of the placer (`tournament`): a supply the router measures as wide enough is no missed width (`width_short` decides); a
  router the time limit ended is said (`stopped`); with `[flow.autoroute] supplies = true` candidates are laid as the route stage lays
  them and the status `supplies short` / `supplies failed` stays in the record, in `NAME.tournament.json` and in what the route stage
  reports for the board it takes. `repeatable = false` (with `cut_short`) also when the time limit ended the plan of the traces or a
  router, not only a search.
- Placer tests: `tests/test_fastplace.py` is five files by theme, plus `test_fastrepair.py`, `test_fastheld.py`, `test_fastneat.py`,
  `test_fastplan.py`; one engine build for a session (`tests/fastkit.py`).

## 0.30.0 - 2026-12-23

- `floorplan`, `intent --apply` and `clusters --apply` apply `[lock.at]` first, on a copy, also to parts that stand off the board.
- `floorplan --jobs N`: many tries side by side, a short round for all and the full effort for the best; the result does not depend on N.
- `[placement] main_first`: the main parts are placed alone first, with room for their circuits; `[placement.arrangement.NAME]` gives own arrangements.
- `work plan / claim / release / submit / merge / status`: several agents place areas of one board; the merge is checked as a whole board.
- Fixed: the seats found for the small parts of a held chip were not written to the board (`floorplan`).
- Fixed: support parts listed in `[placement] fixed` were re-seated by `intent --apply`, `clusters --apply` and `place`.
- Off-board parts reach the whole board in all four turns; a broken `near` distance is no longer frozen into a rigid body.

## 0.29.2 - 2026-12-23

- `floorplan`, `modules` and `ready` ask `main-parts` when a board has no connector, or no held connector, module or main chip.
- `[placement] partial` declares a board that is not complete; `[placement.region.NAME] reserved` keeps room for a circuit that is not drawn yet.
- `floorplan-check` and `floorplan` list what was placed first and what holds it.
- `negotiate` works with locked copper; `flexboard.copper` lets extra parts join a copied net.

## 0.29.1 - 2026-12-22

- `[floorplan] movable` also frees test points and mounting hardware that it names; hardware that is not named stays fixed.
- Parts gate: PowerPAK package numbers (SO-8, 1212-8, SC-70-6) are body names, not pin counts, and do not match a SOIC or SC-70 land.

## 0.29.0 - 2026-12-22

- Expand seeded board coverage and reject incomplete release checks. See [roadmap features](roadmap-features.md).

## 0.28.0 - 2026-12-22

- Preflight candidate resource budgets and guide recovery after interruption. See [roadmap features](roadmap-features.md).

## 0.27.0 - 2026-12-22

- Bind delivery to exported CAM inputs and verify every JLCPCB archive entry. See [roadmap features](roadmap-features.md).

## 0.26.0 - 2026-12-22

- Measure arc lengths, layer-specific copper losses and via clearance at bends. See [roadmap features](roadmap-features.md).

## 0.25.0 - 2026-12-22

- Reject scoped repairs that worsen pair skew or controlled return paths. See [roadmap features](roadmap-features.md).

## 0.24.0 - 2026-12-22

- Compare diverse congestion forecasts and retain valid placement predictions. See [roadmap features](roadmap-features.md).

## 0.23.0 - 2026-12-22

- Track replicated block dependencies and reuse verified MCP expansions. See [roadmap features](roadmap-features.md).

## 0.22.0 - 2026-12-22

- Unify build allowances and optimize exact-part basket costs across price breaks. See [roadmap features](roadmap-features.md).

## 0.21.0 - 2026-12-22

- Block incomplete purchasing decisions and regressions on already failing boards. See [roadmap features](roadmap-features.md).

## 0.20.0 - 2026-12-22

- Track board families, shared blocks and recurring regressions in corpus reports. See [roadmap features](roadmap-features.md).

## 0.19.0 - 2026-12-22

- Compare supplier quotes and verify stencil, orientation and release inventory. See [roadmap features](roadmap-features.md).

## 0.18.0 - 2026-12-22

- Batch MCP component reads, cache parsed inputs and expose restart history and local usage. See [roadmap features](roadmap-features.md).

## 0.17.0 - 2026-12-22

- Review routed electrical margins, thermal via coverage and nominal bend strain. See [roadmap features](roadmap-features.md).

## 0.16.0 - 2026-12-22

- Prioritize blocked nets and enforce local repair copper and via budgets. See [roadmap features](roadmap-features.md).

## 0.15.0 - 2026-12-22

- Score placement candidates for electrical paths, access, spacing, repeated groups and bends. See [roadmap features](roadmap-features.md).

## 0.14.0 - 2026-12-22

- Check sourced ratings and rank component offers at aggregate build demand. See [roadmap features](roadmap-features.md).

## 0.13.0 - 2026-12-22

- Build review measures planar copper length, vias, DRC findings, opens and candidate runtime.
- Consignment checks require recent stock and price evidence for the exact distributor model.
- Router status allows the supervisor to write the final result after the router exits.

## 0.12.0 - 2026-12-22

- Fab and deliver now report order readiness, verify JLCPCB picks and price build quantities with spares.
- Flex packages include declared drawings. Local placement corrections override the rotation table.
- MCP project sessions recover candidate outcomes after restart and show paged changes by reference and requirement.
- Optional project policies check part evidence, mating geometry, assembly artifacts and routing regressions.
- Linux pair escape workers have a shutdown fallback for blocked termination.

## 0.11.0 - 2026-12-21

- The editor creates a saved-board preview. Place and auto preserve existing edges by default.
  Pass --redraw-outline to explicitly replace edges in basic placement or auto. Compact is an explicit resize.
- The default MCP surface is limited to analysis. Project mode adds isolated jobs and verified promotion.
- Two-row connector banks share cached escape geometry. Flex outlines and whole-board negotiation are available.
- Earlier revisions can supply component records. Manufacturer and MPN travel with schematic symbols.

- floorplan: block-first placement with functional blocks (overlaps allowed while sorting, then seated in tiers), twisted pairs and
  parts in a pair's lane are costs, a part between two pins of one IC is seated for both ends
- route / close: every signal layer is used; reference planes are typed in the board file (`stackup-define --apply`)
- pairs: centre-line search in C with a Python fallback, same paths
- trace-finish: `[power."NET"] island_mm = 0.8` lays copper islands of a local net (chassis, analog ground) round its routed copper, each kept only when DRC is no worse
- a converter's catch diode is seated with it
- `sync-nets --parts`: parts follow a changed schematic without the GUI; `[parts] prior`: previous versions are read before the network

Placement and routing quality (details, keys and measurements: `docs/changes/placement-quality.md`):
- floorplan: one incremental ratsnest for search, gate and report; rails laid as tracks count as crossings; lanes have width (`corridor.py`);
  a third start in signal-flow order; repeated circuits move and swap as one; in-line parts can be put in lane order (`lanes.py`, `[floorplan] lane_iters = 120`); starts are
  chosen by support distance, pair twists, then the plan; `OUT.placement.svg` and a "quality" entry.
- route: the way out of every connector pin can be chosen before the router (`exits.py`, `[route] exits = true`); the whole board goes to the router in one call first, batches
  finish what is left, also when KiCad finds an open connection the router did not report (`[route] first = "batch"` = as before).
- trace-finish: pass F1 redraws routed copper: shortcuts, needless via pairs, bundles, arcs (`tracesmooth.py`).
- tune `--match`: S-turns with round corners. A path through arcs was measured too long or too short; fixed.
- every `kicad-cli pcb drc` is answered from a cache by content (`drccache.py`, `FLUXPLACE_DRC_CACHE=0` = off).
- custody: a command that builds on a board stops (exit 3) when parts or copper were changed outside fluxplace (`docs/INSTALL.md`).

- schematic: a diode's arrow points at its cathode (pin names K / A of the spec, else pad 1). It always pointed right or down; the netlist was right

## 0.10.0 - 2026-12-19

New, inactive until a project declares it: replicated circuit blocks (`docs/commands/blocks.md`), 3D envelopes (`floorplan-check.md`), ratings and
derating from the datasheet on file (`bom-opt.md`), via structures and microvia escape (`review.md`), case comparison (`plan-compare.md`),
`[sourcing] distributors`. Reports carry a provenance record.

Behavior that changed:
- `ready` stops on a fitted part with no connection and on a footprint no library holds, also with `--allow-undocumented`. State an intended one with
  `"unconnected": "why"` in the spec.
- `intake` records an unanswered question as `undecided`.
- `patch`, `launder`, `auto` take the fab profile from the project's `[fab]` before the old default.
- `FLUXPLACE_AI=0` switches off every model call; model calls no longer load user or project settings.
- The congestion verdict no longer depends on the footprint order in the file; scores of existing boards can move slightly.

## 2026-12-19

- parts/ready: an electrical part on no net (PART_UNCONNECTED) and a footprint in no library (FP_UNRESOLVED) block layout, no waiver
- reusable blocks: `replicate` in a spec expands a reviewed block file; templates `kind = "replicate"` copies its placement
- floorplan-check / anchor-check / map: connector, lever, lid and boss envelopes in three dimensions ([enclosure])
- bom-opt: [[bom.alternative]] judges replacements on ratings before whole-circuit area
- plan-compare CASES.toml: enclosure and fabrication cases, reproducible ranking, reopened checks
- doctor reports the code revision and the KiCad libraries; `__version__` matches pyproject (0.9.0)

## 2026-11-27

- re-net/incremental runs strip foreign copper on swapped/new pads before the zone refill (open_pads)
- route gate baselines inherited gaps
- [ai] decide = "on": the AI decider answers route/tool questions, logged with evidence
- run records live outside the code tree (~/.local/share/fluxplace/runs.jsonl)
- pad-net audit treats same-number twin pads as one pin
- pair skew measured by copper per path; FAIL only above the interface's sourced hard limit, tighter targets are WARN (PACKAGING-RULES P1)
- review/fab/deliver --baseline: new-vs-inherited by finding code + refs; a worse value is new
- title block rev from [project] version; swapped footprints get a resolving 3D model
- deliver for a version of an existing delivery (prev BOM/DNP/assembly carried, README-FIRST what-changed + KNOWN OPEN, review/, renders, datasheets, project)
- JLCPCB set beside PCBWay (rotation corrections fetched from JLCKicadTools at a pinned sha, consigned/thin-stock lists)
- spec-sync; pinmaps of swapped parts rebuilt from datasheet pin tables
- POWER_WIDTH judges plane taps by branch current; unknown rail loads are a kickoff finding
- limits registry + AI limit research on numeric FAILs
- fabconform: sub-minimum features fixed or written as per-house order options
- PACKAGING-RULES P1-P8 enforced by the deliver gate


## 2026-11-19 - fp-check: footprint defects caught before placement, never waived

`fluxplace/fpcheck.py` measures every footprint with pcbnew (exact edge-to-edge via `SHAPE.Collide`): pad/pad and pad/hole clearance, keep-out self-conflict, courtyard. A spec `landpattern.pads` / `vendor_footprint` table is checked pad by pad (`LANDPATTERN_PAD_*`); the summary `landpattern` could not see one corner pad 0.55 mm off. The parts gate and `route-ready` run it; `review` and `route-ready` refuse waivers for `FP_*` / `LANDPATTERN_*`; `--allow-undocumented` does not pass it. Only `landpattern.allow` (a manufacturer dimension, file present, value within 0.03 mm) is accepted. Tests: `tests/test_fpcheck.py`. Docs: [commands/fp-check.md](commands/fp-check.md).


## 2026-11-18 - pour-connected pads are not keepout_trapped

A pad inside a track-forbidding rule area is not trapped when a filled zone of its own net, on a layer the pad is on, touches the pad and the rule area allows copper pours (`copperpour` not `not_allowed`). `legality.poured_pad` is the shared test; the route gate (`legality.collisions`) and `preroute.keepout_trapped` both use it. Without such a pour, or with another net's pour, the FAIL stays. Tests: `tests/test_placecheck_gate.py`.

## 2026-11-18 - MODEL_PATH_UNRESOLVED: 3D model paths checked in placement-check and progress checkpoint

`fluxplace/modelpaths.py` resolves every `(model "...")` path of a board: `${KIPRJMOD}` is the board's folder, `${KICAD*_3DMODEL_DIR}` is a library path and is skipped. Unresolved paths print one `WARN MODEL_PATH_UNRESOLVED: n of m` line with the fix hint; the command still exits 0 (WARN, not FAIL). `placement-check --json` carries a `model_paths` object. The work copy itself is not changed. Tests: `tests/test_placecheck_gate.py`.

## 2026-11-18 - progress checkpoint refuses new shorts

`measure` (DRC of a temp copy) also counts `shorting_items` as the `shorts` metric. `progress checkpoint` refuses a board whose `shorts` is higher than the last accepted checkpoint's, writing nothing; `--allow-new-shorts` accepts it. A checkpoint is measured when `--measure` is given or when the last accepted checkpoint recorded `shorts`, so the comparison needs a measured predecessor. Tests: `tests/test_progress.py`.

## 2026-11-18 - final DRC summary lists zone islands apart from track opens

`drcguard.open_split` splits a DRC report's unconnected items into zone islands (`Zone [NET] on LAYER`) and track/via opens. `progress checkpoint --measure` prints `ZONE_ISLAND <net> <layer> xN` rows with the track-open count and the `fluxplace pour-island BOARD --net NET` fix; the checkpoint records `track_opens` and `zone_islands` metrics. The fab package DRC scope note lists the same rows. The pipeline itself prints no final DRC line in this code; the two places above are the summaries that exist. Tests: `tests/test_zone_islands.py`.

## 2026-11-18 - thermal areas: `[thermal.NAME]` and `fluxplace thermal --stage pre|post`

New generic command (`fluxplace/thermal.py`, docs/commands/thermal.md). A `[thermal.NAME]` block gives rect or polygon, side, net (GND default), via diameter/drill/pitch, exclude_refs and mask_open. `pre` lays locked through vias of the net on a pitch grid, skipping sites within clearance of copper, holes or its own vias, and adds a no-tracks rule area on the side with a cut-out of pad half-size + 1.0 mm around each exclude_refs pad. `post` opens the solder mask on that side around every non-net via, pad and track (+0.25 mm), dropping slivers under 0.5 mm. It generalises W11 `02-thermal.py`, `02b-h201-clear.py` and `03-thermal-mask.py`; no constants from that board are in code. Measured on a scratch copy of W11 planes: 158 vias placed, 9 cut-outs, 35 vias carved on the mask. Refuses a second pre run. Tests: `tests/test_thermal.py`.

Note for pcbnew users: the zone and mask shape keep pointers to their polygon, and `FindNet`/pad wrappers must outlive the board call; `thermal` keeps every added object alive until the save (a missing reference segfaulted the save).

## 2026-11-18 - fail fast: placement-check and pairs run the route collision gate, rule areas included

`placement-check` now reports every FAIL row of the route stage's collision gate, including the board's track/pad-forbidding rule areas (`keepout_trapped`, "inside a rule area that forbids it"), not only part-against-part overlaps. Rows already listed as keep-out or under-height violations are not counted twice. `pairs` (not `--plan-only`) refuses before any work with the same COLLISION rows. Tests: `tests/test_placecheck_gate.py`.

## 2026-11-16 - whole-chain monitoring and budgets, version-aware Freerouting inputs

`krt-whole` now honors one total `--route-budget` across its plane/pair/single-ended calls, streams each call through the standard status writer, rejects stale output from earlier runs, and records per-step caps, logs and `--json-out` paths. Final `warn` means open connections remain; `route-status` prints them. Freerouting's JVM command passes `.kicad_pro` and `.kicad_dru` only for releases that support them (2.5.0 accepts DSN/SES/RULES, not those sidecars) and uses the non-deprecated `--router.max_threads` setting. `[route] whole_post` (default true) adds iterative via-centre snap, guarded plane ties and a saved zone refill to the whole chain. `snapiter` accepts in-place boards and uses the shared zone-flicker-safe DRC key set. A `pairs` stage exception is now a `fail`, never a `pass` with the input board; `[pairlay] fallback = false` gives a bounded main pass with atomic state-c handoff, and `W/<n>-pairs/progress.json` exposes live stage state through `route-status`. Tests cover the total budget, stale-output rejection, status completion, sidecar ordering, in-place snapping, zone-fill flicker and pair-stage failure.

`krt-whole` now also runs the pair/RF quality audit on its final board: zero opens with mismatched pairs, RF violations or an unavailable quality audit is `warn`, not `done`, with `not_done` in status and the result record. `route-wait` treats final `warn` as terminal and exits 1 instead of timing out. Hand-route suggestions require both endpoints to touch the intended islands on reachable layers instead of reporting geometric clearance alone as success. Hand-edit guards ignore only foreign-net via-centring refill flicker (exact net match); other new violations and edited-net errors still reject. `_apply_prims` reuses an exact same-net, same-size via instead of duplicating its hole. `fab-advise` serializes via sizes as JSON-safe strings instead of crashing on tuple keys.

## 2026-11-15 - one board, two fabs: `[fab] profile` list, common stackup, verified capability rows

`fabcaps.limits` takes a list of profiles (strictest per rule, provenance per limit; `constraints.fab_profile` returns `profiles`,
`provenance`, `hard_provenance`); review `FAB_PROFILE` / `FAB_MIN_*` name the fab that sets each limit; `fab-advise` gains the
"FITS ALL OF" verdict (`--profiles`) and `--stackups` (fabcommon.py: one 50/90/100 ohm geometry across fab stackups). `[stackup] profile`
in the constraints now drives review's impedance/delay/copper-weight checks (`STACKUP_BOARD_MISMATCH` when the board file differs).
Data: PCBWay Regular 6L 1.6 mm and JLCPCB JLC06161H-2116B stackups, surface finish / mask / via-covering / e-test notes, PCBWay ring
and hole rows verified against the capability page; `stackup-define` printed a KeyError after `--apply` (fixed).

## 2026-11-15 - breakout: escape planning is part of placement

`fluxplace/breakout.py`, `docs/BREAKOUT.md`: per-part escape templates (lanes + staggered via field) from footprint geometry; placement keeps
the regions free and prefers orientations facing open board; whole-board gate at the end of `floorplan`; `fanout` lays the templates first.

## 2026-11-15 - placement: pin conflicts resolved, holes go through the board

`fluxplace/pins.py` (`docs/commands/floorplan.md`, "Pinned-part conflicts"): before `floorplan` searches, collisions among
parts it may not move are resolved by precedence (`[lock.at]` > hard intent > `fixed` > hardware; rigid groups move as one body),
the loser re-seated at the nearest legal pose with a `stay` cost; two explicit coordinates stop with `PIN_CONFLICT` unless
`[placement] resolve_pin_conflicts = "auto"`; review reports `PIN_RELEASED`. `legality.Legal.hole_issues`: a drilled hole occupies
both sides, in the placers and (same code) in the collision gate; the route floor now also bounds `Legal`'s pad clearance.
`[[intent.group]] rigid` (default true); relieve moves a group member only with its group.
## 2026-11-15 - manufacturer capability profiles, fab-advise, power sizing from current

`[fab] profile = "<vendor>-<tier>"` + the board's layer count select a row of `fluxplace/data/fab_capabilities.json` (PCBWay,
JLCPCB; source URL + retrieved date per table); those are HARD limits, `[route]` floors stay the preferred floor, an unknown name is
an error. `fluxplace fab-advise` recommends the cheapest tier that builds the board. `fluxplace/power.py` sizes `[power.X]` copper
from current/voltage/fab copper (POWER_WIDTH / POWER_VIAS / POWER_CURRENT_UNKNOWN). Docs: `docs/commands/fab-advise.md`.
## 2026-11-15 - AI component fetch: datasheet and model source chains, drop-in equivalents, pin-table citation

[parts-fetch](commands/parts-fetch.md) (`fluxplace/dsfetch.py`): datasheets through an ordered chain (distributor APIs, element14/Farnell,
LCSC, manufacturer templates, Nexar), every attempt recorded, every file validated (PDF header, size, part number or base code in the text;
series-level documents flagged). [parts-model](commands/parts-model.md) (`fluxplace/modelchain.py`): the same for 3D models, with STEP and
footprint-size validation. `parts-todo` gives short parts ranked `alternatives` with `drop_in` only when fully verified (`fluxplace/dropin.py`);
`parts-apply` auto-applies a verified substitution and logs old -> new with evidence, anything else stays owner. [parts-page](commands/parts-page.md)
and [parts-cite](commands/parts-cite.md): drawing-only pin tables go to the agent as PNG and come back as a recorded, compared citation.
Model fetch and datasheet fetch no longer present a browser user agent.

## 2026-11-15 - parts first: the first-stage parts gate, parts-todo, parts-apply

Parts are resolved BEFORE placement or routing. `ready` (and the pipeline `ready` stage) gained the **parts gate**
(`fluxplace/partsgate.py`, [ready.md](commands/ready.md)): every part needs a concrete MPN (not generic, not typed into the value),
stock at the build quantity (`[bom] quantity_target` boards x parts per board), a datasheet on disk, cited pin data, footprint/package
agreement and a real 3D model; anything not checked (offline, no board) blocks. **Behaviour change:** the pipeline `ready` stage is
live (DigiKey/Mouser) by default (`--no-api` for offline) and `--force` / `--allow-incomplete` no longer skip the parts gate; the only
bypass is `--allow-undocumented` (recorded in `state.json` and the ledger, repeated in the final report, later outputs stamped NOT
READY, fab/deliver refuse). New [parts-todo](commands/parts-todo.md) (JSON work list for an agent, with distributor candidates) and
[parts-apply](commands/parts-apply.md) (validates agent proposals, writes only what passes, never owner decisions).

## 2026-11-13 - Freerouting as a route stage; exit codes

`pipeline --router krt|freerouting|auto` (`[route] router`, `fluxplace/routefr.py`, `docs/commands/route.md`): one whole-board
Freerouting 2.5.0+ run with fan-out and scripted pairs fixed, planes declared, signal pours stripped and re-poured, sub-floor
tracks widened (the stage fails on the ones it cannot widen), then the per-net router and the ladder on what is left. The
ladder has a guaranteed slice (`[route] ladder_min_s`); the rounds are charged their audit overhead. A command that returns
its verdict code (`fanout`, `pairs`, `snap-vias`) now exits with it; `fluxplace --help` renders again.

## 2026-11-13 - wl-refine: wire-length refinement under the gate

`fluxplace wl-refine` (`fluxplace/wlrefine.py`, `docs/commands/wl-refine.md`): incremental class-weighted HPWL + decap/support
proximity, moves kept only when legality, pin lanes, intent, routing demand, escapes, plan-route and the gate score are not
worse than the input. Optional last step of `place --strategy routable` and `floorplan` (`[placement.wl] enabled = true`).
`preroute.run(escape=False)` skips the escape reservation (same score); `PlanState.escapes` is the escape half of `update`.

## 2026-11-11 - batch routing with checkpoints; round-2 merge

Routing (pipeline route stage, `auto`, `compact`, stall loop) now routes in batches with a checkpoint board
after each (`docs/commands/route.md`). Round-2 commands `floorplan-check` and `templates` follow the compact-output,
help-brief and MCP conventions; their long docs are `docs/commands/floorplan-check.md` and `templates.md`.

## What changed 2026-11-10 — spec-net, keep-out, lock and policy gates

Four gates added to `review`, each a defect the utv-comms V1.5 board carried
with DRC 0/0 and every earlier gate green. All four run on the pure `facts`
dict (`tests/test_gates.py`, no pcbnew).

| Code | What it catches | Config |
|---|---|---|
| `NET_SINGLE_PAD` (FAIL) | A named net that lands on one pad. It has no ratsnest edge, so DRC reports 0 unconnected for a pin that was never wired (V1.5 `IMU_INT1`; still true of `ETH_nLED2/3`). | none |
| `SPEC_NET_SPLIT` (FAIL), `SPEC_PIN_UNRESOLVED` (WARN) | Every spec net compared to the copper pad by pad, through each component's `pinmap`. | `--spec` |
| `KEEPOUT_COMPONENT` (FAIL) | A part inside a `[[keepout]]` region on the forbidden side, or taller than `max_height_mm` (height from the distributor's "Height - Seated (Max)"; unknown height fails). V1.5 had 27 parts under the CM5 in a 1.5 mm mezzanine gap. | `[[keepout]] name, side, rect \| around, margin_mm, allow, max_height_mm` |
| `LOCK_MOVED` / `LOCK_MISSING` (FAIL) | A footprint the enclosure fixes (bolt pattern, panel connector) is not at its locked position. `fluxplace lock --board B --refs 'MH*,MK*'` prints the block from an existing board. | `[lock] tol_mm`, `[lock.at] REF = [x, y, "F"]` |
| `POLICY_DIELECTRIC` (FAIL), `POLICY_NOT_AEC` / `POLICY_PASSIVE_SIZE` (WARN) | House part-selection rules from distributor parameters: allowed MLCC dielectrics, automotive (AEC-Q) grade, largest default chip size. Exceptions go in `[review] waive` with the reason. | `[policy] grade, mlcc_dielectrics, passive_max, exempt` |

`facts_from_board()` gains `pos`, `side` and `bbox` per footprint.

## What changed 2026-09-06 → 2026-09-08

Three days closing out the utv-comms-bridge V1.5 external review, grouped
by command (commit hashes from `git log 61eccd9..HEAD`).

**`verify-models`** — new placement/verification rules, each found against a
real defect that had passed silently:

- **posture** (`posture_gap`, `400c4d5`) — flags a body standing on edge
  (Q1 at commit 7cb0f77: XY collapsed to 6.24×1.50mm against a
  5.99×5.00mm Fab outline). Requires a genuine shortfall recoverable by a
  90° swap, not just any Fab/XY mismatch — a tighter two-sided match tried
  first false-flagged every SOT-23/0805/RJ45/JST part whose leads
  legitimately extend past their drawn Fab body.
- **upside-down** (`buried_mass_gap`, `c5f5c52`) — flags T1/T2 (92% of the
  model's points sit >0.5mm below the mount plane after its offset).
  Catches only this one signature — see `NEXT.md` for the flat-but-inverted
  case it misses (Q1, a different defect) and why.
- **seat gap** (`seat_gap`, `400c4d5`) — the multi-axis-rotation skip that
  hid J10/J11's DF40C receptacles floating 0.75–0.8mm into the CM5 module
  is closed: any model with rotation on more than one axis is now
  Z-extent-checked via a full X→Y→Z rotation, not just the Z-only math the
  XY pin-fit check trusts.
- **library transform** (`library_transform_diff`, `c5f5c52`) — flags J5
  (board references the stock KiCad USB-C STEP but rotate.z is 180 vs the
  library footprint's 0); WARN when the model file still matches the
  library's, INFO when it's also a deliberately swapped-in body.
  `verify-models --constraints` feeds `[docs] project_libs` into the
  search. `--fix` never touches a model whose transform already equals
  the library's.
- **mated overlay** (`overlay_registration_gap`, `c5f5c52`) — flags the
  CM5 overlay on J10 (3beae58, D70ad) missing its mating registration to
  J10/J11; silent once corrected. Tuned against that one before/after
  pair — see `NEXT.md`.
- **board→footprint transform fixed** (`88d85f4`) — `_th_holes`'s
  board→local un-rotation used the same matrix KiCad's placement uses
  instead of its inverse, so `verify-models --fix` "solved" J5 into a
  180°-wrong rotation that fit a target which was itself rotated 180° from
  reality. Fixed in `_board_to_fp`; added an SMD-lead check (`_smd_pads`, a
  z∈[-0.05,0.05mm] lead-flange slice against the real SMD pads) as a
  second signal, and `solve_transform` now treats the on-board transform
  as a prior — a non-identity rotation is accepted only when it clears
  identity's own TH fit by a solid margin *and* doesn't worsen the
  SMD-lead fit.
- **MODEL_FILE_UNREADABLE** (`c5f5c52`) — FAIL when a model file resolves
  but doesn't parse into geometry (STEP under 50 points, or a WRL with no
  Shape/IndexedFaceSet), wired into `review.check_models`.

**`review`** — `is_mechanical()` now also exempts a footprint/reference
matching the MountingHole/Fiducial/TestPoint/Logo conventions, so a grounded
mounting hole (MH1-4/MK1-4) no longer FAILs `MODEL_MISSING` (`400c4d5`).
`check_models` messages reformatted `"{ref} 3D model..."` — the old
`"{ref}: 3D model..."` ate the space a `CODE:^REF ` waiver regex needs, so
`MODEL_STANDIN:^ANT1 ` never matched ANT1's antenna stand-in (`400c4d5`).
New **`VIA_TYPE`** FAIL (`0fbff9e`): any blind/buried/micro via found on the
board, unless the matching `[fab] blind_vias`/`buried_vias`/`microvias`
constraint is `true` — wired into both `review` and the gate `fab`/`deliver`
call, same stop-ship contract as every other FAIL. `facts_from_board()`
gains `facts["vias"]`/`facts["via_type_counts"]` from KiCad 10's
`VIATYPE_*` enum. Root cause closed in the same commit: `finish.route_nets()`
had copied the via type straight off the freerouting session, so a dense
net's blind/buried via choice reached the board; it now always creates
`VIATYPE_THROUGH` F.Cu–B.Cu vias regardless of what the session chose.

**`repair --patch`** (`3343fef`) — the maze router's new track ends could
land inside an existing via's copper but off its exact centre (a grid-cell
quantization artefact), so KiCad's own `track_not_centered_on_via` DRC
reverted an otherwise-correct route every time. `apply_path` now snaps
every track end onto any existing via's true centre before writing
geometry. Found closing the J4 SMA corridor on the UTV board.

**`fab`/`deliver`** (`098e8bf`) — `fab.emit()` wrote into `gerbers/`,
`drill/` and `place/` with plain `makedirs(exist_ok=True)`, so a re-cut
into the same `--out` never removed a prior cut's files; a blind-via cut's
stale drill files survived a through-via re-cut and `deliver()`'s
`shutil.copytree` carried them into the PCBWay gerber zip. `_reset_dir()`
now wipes those three subdirs before every export; `MANIFEST.txt` gains
machine-readable `FILE : <section>/<name>` lines for every file `emit()`
actually wrote, and `deliver()` zips exactly those manifest-listed files
instead of copying the directories wholesale.

## What changed 2026-09-08 — fab-capability gate

**`review`** — PCBWay's gerber-upload audit rejected the utv-comms V1.5
board ("The minimum trace width should be no less than 0.1mm") over two
0.09 mm GND stubs that `review`, DRC and lint had all passed clean, because
every one of them judged the copper against the board's OWN design-rule
minimum (0.088 mm) — looser than the fab that would actually build it —
never against the fab's real floor. `[fab]` gains `min_track_mm` (0.1),
`min_clearance_mm` (0.1), `min_drill_mm` (0.2), `min_annular_mm` (0.1),
`min_via_dia_mm` (0.4), `min_silk_width_mm` (0.15) and a `profile` label
(e.g. `"pcbway-6L"`) alongside the existing `blind_vias`/`buried_vias`/
`microvias`; `constraints.fab_profile()` fills defaults for whatever the
engineer didn't state. New `check_fab_capability()`: FAIL **`FAB_MIN_TRACK`**
for every track/arc segment narrower than `min_track_mm` (net, layer,
width, position — 10 shown + count); FAIL **`FAB_MIN_DRILL`** /
**`FAB_MIN_VIA`** / **`FAB_MIN_ANNULAR`** for vias and PTH pads under the
drill/diameter/annular-ring floors; WARN **`FAB_DESIGN_RULE_BELOW_PROFILE`**
when the board's own Board Setup minimums (`m_TrackMinWidth`,
`m_ViasMinSize`, `m_MinThroughDrill`, `m_MinClearance`) are looser than the
profile — the root-cause gap that let a repair pass draw the 0.09 mm stub
in the first place — INFO `FAB_DESIGN_RULE_OK` otherwise. Only grades when
`[fab]` is loaded; no constraints, no opinion. `facts_from_board()` gains
`facts["track_geom"]` (every track AND arc segment, net/layer/width/x/y —
arcs were previously invisible to any geometry check), `facts["pth_pads"]`,
`facts["design_min"]`, and vias gain `dia_mm`/`drill_mm`.

**`repair` / `patch` / `bridge` / `drc-fix`** — every place copper gets
created or narrowed now clamps up to the `[fab]` floor when constraints are
loaded, instead of writing whatever the geometry solver asked for:
`repair.rf_widths` (a target-impedance solve on a thin layer), `repair.stitch`,
`repair.stitch_islands`, `repair.bridge`, `repair._gnd_via`/`remap_pins`,
`patch.apply_path`/`patch_board` (every track/via/drill it writes, including
the `net_widths` map), and `drcfix.fix`'s RF clearance-neck fallback — the
exact mechanism that produced the original 0.09 mm GND stubs. Each clamp
logs when it raises a width. `cli.py`'s `repair`, `patch` and (new
`--constraints`) `drc-fix` subcommands load `[fab]` once and thread it
through.

## What changed on 2026-09-04

Driven by the utv-comms V1.5 IMU add and a transformer footprint that turned out
to be wrong, all on `main`:

- **`models --fetch` / `--check`** — `review`'s `check_models` FAILs any
  electrical footprint with no 3D model or a model path that doesn't resolve;
  `--check` lists those with no network call, and `--fetch` closes the hole by
  looking up each ref's MPN on LCSC (`fluxplace.lcsc.lookup`) and pulling the
  body from EasyEDA via `easyeda2kicad --3d` — a second model source for parts
  whose DigiKey CAD-media link is login-walled. Attached at rotation/offset
  zero with a provenance line recorded in `model_sources.json`; every failure
  (no MPN, no LCSC match, exporter miss) is soft and reported, never faked.
- **`repair --bridge REF:PAD`** — a multi-layer maze router for the one pad the
  last-mile patcher and freerouting both give up on. Dijkstra on a
  clearance-rasterised grid per copper layer, layer changes only where a
  through via clears every layer, final snap into the pad clearance-checked by
  exact shape, DRC-guarded, zones refilled on accept.
- **Land-pattern citations** — `landpattern` on a spec component names the
  drawing page and the pitch / pad / rows / pins read from it; `review`
  measures the footprint against those numbers (FAIL on 0.03 mm), FAILs any
  footprint from `[docs] project_libs` without a citation, and WARNs when the
  cited page is a text-less drawing ("read by eye — verify before ordering").
  Born from a 24-pin transformer drawn at 1.27 mm pitch for a 0.99 mm part.
- **Datasheet temperature** — `partdocs.datasheet_temp` reads the operating
  range from the PDF text; `review` prefers it over the distributor field.
  DigiKey said +85 °C for a relay whose sheet says +70 °C.
- **LCSC lookup** retries without punctuation (JLCPCB's search is literal
  about hyphens); **`finish --timeout`**; the patcher's launder worker takes
  absolute paths; LGA packages classify; split-paddle footprints report the
  modal pad size.
- **3D bodies are a gate and a fetch** — `review` FAILs any electrical
  footprint with no model (`MODEL_MISSING`), a model path that resolves to no
  file (`MODEL_FILE_MISSING`), or a file named as a stand-in
  (`MODEL_STANDIN`); mounting holes are exempt. `models --check` lists the
  holes, `models --fetch` fills them from EasyEDA by LCSC code (easyeda2kicad,
  optional `[models]` extra) and records provenance. Lesson from V1.5: a board
  that renders with holes had passed DRC, review and packaging; the RJ45 pointed
  at a library file that did not exist, the transformer had no body at all.
  pcbnew pitfall: `fp.Models()` iterates by value — write back by index.
- **Working rule** used on that project: the top-level model orchestrates,
  reviews reports and commits; every mechanical pipeline step runs in a
  Sonnet subagent from an exact recipe. Long jobs are watched with a
  grep-until loop on their log, never with `pgrep` on their own command line.
