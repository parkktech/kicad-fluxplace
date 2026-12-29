# Routing: batch routing with checkpoints (`pipeline` route stage, `auto`, `compact`)

Scoped routing (named nets, parts, an area, protected copper): `finish.md`. `route` itself is an estimate unless `[flow.autoroute]` is on (below).

**Never time-box a whole-board router call; use batch routing.** The external router (KiCadRoutingTools
`py_router`) writes its output only when a whole pass, including its end-of-pass retry / rip-up phase, has
finished. Killing a whole-board call at a timeout therefore loses everything. `fluxplace/batchroute.py` routes in
batches instead. (`fluxplace route BOARD` itself is the internal grid estimate: it calls no external router.)

## Algorithm

1. The work list is the board's OPEN CONNECTIONS (`routeconn.py`: pads still not joined by tracks, vias or filled pours), per net; a net with some copper but unjoined pads is routed too. Order those nets: fan-out (fine-pitch escape) nets, power nets, critical classes (rf, pair,
   switch_node, clock, bypass), the rest; inside each group ascending estimated length (MST), so local nets go first.
2. One router call per batch of `batch_nets` nets (`--keep-input-copper`, so earlier copper is protected), each
   time-boxed to `batch_timeout_s`. The router runs with its retry phase limited (below).
3. After every batch that produced a usable board (parses, ends in `)`, no more unrouted nets than before) it is saved as
   `W/ck-NNN.kicad_pcb` (+ `.kicad_pro`) and becomes the input of the next batch. Earlier checkpoints are never touched.
4. Timeout: SIGINT, 4 s, SIGTERM, 5 s, SIGKILL (process group). If the router wrote nothing (or a worse/garbage board) the
   previous checkpoint is kept and the batch is HALVED (down to single nets) and retried; a partial output written on SIGINT
   is kept and its unrouted nets are retried in halves. A single net that still times out / writes nothing is a leftover.
5. Failed nets (router finished, net not routed) go to the leftovers list. After the last batch ONE leftovers pass runs
   those nets with the router's full retry phase on (`batch_timeout_s * 2`).
6. Then `route-diagnose` on what remains (`route-diagnose-N.txt`) and the existing stall loop (`--stall-rounds`,
   `--replace-on-stall`), whose re-routes are batch routed too.

The result is always the last good checkpoint, or the input board when nothing improved: the command never exits with a board
less routed than its input. `W/leftovers.json` = `{board, checkpoints, leftovers, reasons}` (exact list of requested nets that
still have an open connection in the final board; reason failed | timeout | no output | budget | RULE_VIOLATION). `leftovers.json` also carries `open_connections` / `open_nets`. There is no "a net with any copper counts as routed".

## Whole-board chain (`--router krt-whole`, `krtchain.py`)

The literal KiCadRoutingTools chain runs plane pours, then `route_diff.py` for open pairs, then `route.py` for everything else. Each call is capped by both `CAP_S` and the remaining `--route-budget`: the budget covers the WHOLE chain, not each call. A step that times out or fails stops the chain at the last complete step; no failed call is silently retried. Output files from earlier runs are deleted before each call, so stale copper cannot be accepted as a fresh result. `route_diff.py` and `route.py` also write `--json-out` summaries beside their logs. KiCad connectivity after zone refill, not the router's exit code or its own summary, decides the connectivity result. `pass` requires zero opens AND no pair/RF quality failures; `warn` means opens remain, controlled pairs/RF are out of tolerance, or the quality audit could not run. The status and result records carry `not_done` with the failing pairs/RF causes. With `[route] whole_post = true` (default), the chain finishes with DRC-guarded iterative via-centre snapping and plane ties, then saves fresh zone fills; set it false only to reproduce an earlier baseline before comparing another isolated change.

Monitor it exactly like batch routing: `fluxplace route-status W/<n>-route/routed.kicad_pcb.status.json`, or `fluxplace route-wait W/<n>-route/routed.kicad_pcb.status.json --timeout 900`. The status file carries the current step, per-call caps and return codes, structured summary paths and the final open-net list. Final state `warn` is NOT routing completion: it means the chain ended with open connections. Redirect long-run stdout/stderr to a file. Repeated native KiCad assertions are filtered from router logs; set `FLUXPLACE_QUIET_STDERR=1` to filter the console too, or `FLUXPLACE_RAW_STDERR=1` to preserve everything verbatim.

## Status: `route-status` / `route-wait`

One status file for the whole run (`W/routed.kicad_pcb.status.json`, `<routed>.status.json` for auto) with `mode: "batch"`,
`batch`, `batches_total`, `batch_nets`, `halvings`, `last_good`, `last_good_open` / `last_good_open_nets`, `start_open`, `rounds[]` (`open_before` / `open_after` per router call or parallel round), `rule_violations`, `leftovers`, `checkpoint`,
`checkpoint_n`, `out` (= last good board). `route-status` prints
`route running  batch 3/9 (35 nets)  ... last good ck-003.kicad_pcb (41 open connections in 30 nets, 2 leftover)`. State stays `running`
until the whole run ends, so `route-wait` does not return after the first batch; `--until checkpoint` returns after the next
checkpoint. `route-wait` prints the last good board as the result.

## Constraints TOML `[route]`

    [route]
    batch_nets = 35          # nets per router call
    batch_timeout_s = 240    # wall clock per call
    batch_max_ripup = 3      # --max-ripup for the batches
    total_budget_s = 3600    # optional cap on the whole run (pipeline: --route-budget); rest become leftovers
    stage_timeout_s = 900    # stall-loop re-route budget (older key)
    batch_env = {}           # extra/override env for the batches; {} = the defaults below
    mode = "serial"          # "serial" batches | "parallel" per-net jobs + merge
    workers = 8              # parallel: default CPU count / 2, max 16;  job_timeout_s (default batch_timeout_s), round_jobs (default workers)
    via_in_pad = false       # default false: --same-net-pad-clearance keeps vias off every pad
    same_net_pad_clearance_mm = 0.2
    grid_mm = 0.05           # default 0.05 when any part has pitch <= 0.5 mm, else 0.1
    track_mm / clearance_mm                                   # PREFERRED sizes: CLI --track/--clearance > these > 0.2; always lifted to the floors below
    min_track_mm / min_clearance_mm / min_via_mm / min_drill_mm / hole_to_hole_mm   # extra floors (else [fab] and .kicad_pro)
    same_net_via_spacing = "hole"  # "freerouting" | "hole": how far apart two vias of ONE net are placed (fan-out, escape reservation, alternatives).
                             # hole = hole-to-hole only (KiCad DRC; always kept).  freerouting = also via + clearance centre to centre:
                             # KiCad does not need it, Freerouting counts less as a pre-existing clearance violation (~400 on a dense board).
                             # Default: "freerouting" when the route stage uses Freerouting ([route] router or --router), else "hole"
    clearance_margin_mm = 0.1  # asked of the router on top of the default clearance when a floor is set (default one grid step); the audit keeps the floor
    escalation = "off"       # router --escalation (off|board|fab); strict_sizes = true -> --strict-sizes
    rail_min_pads = 8        # >= this many pads and no plane/pour: routed as a tree of two-cluster jobs (parallel mode); rail_edges_per_round = 3
    allow_rip = "low-speed"  # "never" | "low-speed" | "any": see Rip policy;  controlled = [nets], controlled_patterns = [regex]
    finish_share = 0.4          # hybrid: the finish step (per-net rounds + ladder) keeps this share of --route-budget; Freerouting is cut to the rest
    ladder_reserve_frac = 0.25  # share of --route-budget kept back for the escalation ladder (0 = rounds may use it all)
    pair_audit = true        # a pair is routed only when both legs are complete and match; else removed and retried as a pair
    audit = true             # post-batch audit; audit_drc = false (true: kicad-cli DRC, new error types vs the input)
    conn_fill = true         # refill zones before counting open connections;  conn_method = "auto" | "pcbnew" | "text"

## Limiting the router's retry phase (batches only)

py_router env knobs (`py_router/env_knobs.py`, read-only reference) set for the batches; the leftovers pass restores the defaults:

| setting | value | effect |
|---|---|---|
| `KICAD_NET_RESCUE` | 0 | no post-pass net rescue (whole-net retries with rip-up of failed nets) |
| `KICAD_TERMINAL_ESCALATION` | 0 | no terminal re-route of failed nets at shrinking width / via size |
| `KICAD_DYNAMIC_ITERATIONS_CLAMP` | 200000 | A* iteration cap (speed over completion) |
| `--max-ripup` | 3 | blockers ripped up at once in the rip-up ladder (router default is also 3, now explicit) |

`--quick` is NOT used: it skips cleanup/smoothing and ships a diagnosis board. Verified only against a fake router
(`tests/test_batchroute.py`), not against a real `py_router` run.

## Project rules passed to the router (`routerules.py`)

Every py_router call fluxplace builds (pipeline route stage, `auto` route + plane finalize, adaptive route-fresh /
length-match / diff / fanout) gets: `--track-width/--clearance/--via-size/--via-drill` raised to the floors,
`--fab-overrides W/router-fab.txt` (clearance, track_width, via_diameter, via_drill, hole_to_hole = the strictest of
`[fab]`, `[route]` and the `.kicad_pro` rules; pins the floor to one hard rung, no descent), `--same-net-pad-clearance=0.2`
(`=-1` only when `via_in_pad = true`), `--grid-step` and `--fab-tier standard`. A flag the checkout does not know is left out
(the audit still holds). py_router has no skip-pour-refill option; `--write-fill` is simply not passed.

## Post-batch audit (`routeaudit.py`) - the router is not trusted

After every router call the NEW copper (tracks/vias the output has and the input lacks) is checked: a via whose barrel
overlaps ANY pad (exact rect/oval/circle shape, any net) unless `via_in_pad`; track width, via diameter and drill below the
floors; edge-to-edge clearance to other-net tracks, vias and pads below the floor; with `audit_drc` a KiCad DRC error type
the input did not have. A batch that fails is discarded (last checkpoint kept), halved, retried; a single net that still
fails is a leftover `RULE_VIOLATION` (`route-status` shows the count). A serial batch that leaves another net MORE open than
before (it ripped it) is also discarded.

## Parallel mode (`[route] mode = "parallel"`, `routepar.py`)

Round: single-net jobs (up to `workers` at once), each on its own copy of the checkpoint (no refill-per-batch cost, own
status/log in `W/jobs-rNN/`). Per job: new copper vs the checkpoint; a job that REMOVED another net's copper is not
mergeable (queued for the final serial pass); a rule-violating job is `RULE_VIOLATION`; a hung job is `timeout`. Merge in
routing order: of two jobs whose new copper (different nets) comes within clearance, the first wins, the other is dropped
and re-queued for the next round; accepted tracks/vias are imported as text into the checkpoint (vias snapped to the end of
the same net's new track), the merged board is audited and its open connections counted; it becomes `ck-NNN` only if clean
and not worse. Repeat until a round reduces no open connection, then ONE serial pass over the ripped nets.
Status: `mode: "parallel"`, `round`, `workers`, `rounds[]` with `merged/dropped/ripped/timeouts/violations/failed/open_before/open_after`.

## Plan hints (`[route] plan_map`)

`[route] plan_map = "<board>.fluxmap.json"` (a `plan-route` map): `batchroute.order_nets` routes the nets whose planned path crosses
a `PLAN_OVERFLOW` channel first inside their group, then differential pairs, then by length. **The router takes no per-net layer or
corridor hints** (KiCadRoutingTools has no such interface), so the plan can only order nets; planned layers and cell paths are not
passed on. Read them with `map --show route --net N`.

## Dropped results by reason
Status JSON `dropped` (total) and per round `dropped_by`; the compact line prints "dropped ...": under-floor, rips-other-net,
via-in-pad, off-board (copper crossing the outline), timeout, no-path, other (`routedrops.py`).

## Rails, rip policy, pairs, plain copper (parallel mode, `routepar.py`)
- **Rails** (`railroute.py`): a net with >= `rail_min_pads` pads and no zone / `[[plan.pour]]` / ground-by-name is never one job.
  MST over its pad clusters, one job per edge (nearest connected cluster first, the net taken off the other pads), merged round by
  round; width from `[power."NET"] max_current_ma`. Poured rails: `fanout --add-zones` writes the zone. Status `rails`.
- **Rip policy** (`ripolicy.py`): a result that removes other nets' copper is adopted only when none is controlled (pair, rf, clock,
  switch node, `[nets.X]` rules, `controlled*`), none locked, and a trial merge (pcbnew, zones refilled) lowers the total open count
  with every affected net still joined; else dropped as `rips-other-net`. "never" drops all; "any" skips the class test.
- **Pairs** (`pairaudit.py`): one two-net job. Complete = both legs closed, same layer sequence, same via count, skew <=
  `[pairs.*] skew_mm` / `[si] default_skew_mm`. A half or mismatched result is not merged; a half pair in the input is stripped
  (unlocked copper) first. Status `pairs`: complete / mismatch / half-removed / failed.
- **Plain copper** (`[nets.X] straight = true`): routed first, rejected when it changes layer beyond what its pads force, never ripped.
- After every merge `snapvias` moves track ends inside a via to its centre (`docs/commands/snap-vias.md`).

## Routing order, escape reservations, quality gates
- **Order** (batch and parallel; status `order`): escape (fan-out + reserved escapes, `first`), plain copper, power pins and boxed-in passives (nets that own a
  reserved escape, the map's `escapes`), rails (tree / pour), controlled pairs / RF / clocks, the rest; inside a phase plan criticality, then length. Parallel jobs
  are taken in this order (rail edges at most half the slots while other nets wait); merge conflicts go to the earlier phase. Reservations are small locked stubs
  and vias, not corridor blocks; the router still takes no per-net layer hint, so a pair routed after them chooses its own layer.
- **Reservations** (`escres.py`, `docs/FLOW.md`): `route-ready` FAILs `PLACE_ESCAPE_UNRESERVED` naming the pin and what crowds it; `fanout` writes them as locked
  stub + via copper before its own search and records them in the map (`escapes`). `[escape] near_mm lane_mm window_mm radius_mm enabled`.
- **Quality** (`qualaudit.py`): after every merge the checkpoint is audited; a pair (both legs, same layers, same vias, skew <= limit) or RF net (declared
  width per layer / impedance, layer changes <= limit) out of tolerance is NOT DONE: not counted in `nets_routed`, listed with its cause in status `not_done`,
  `route-status` and the route stage line. At the end of the route stage pairs failing ONLY on skew go through `tune` (`[route] tune_rounds` 3, `tune_pairs` 8);
  the result is kept when no connection opens and the skew falls.

## Freerouting as the route stage (`--router freerouting|auto`, `routefr.py`)

`pipeline --router krt|freerouting|auto` (or `[route] router = "..."`; default `krt`). `freerouting` = one whole-board
Freerouting run, then the per-net router and the escalation ladder on what is left (hybrid finish). `auto` = Freerouting
when a supported jar and a Java runtime are found, else `krt` (the reason is printed). Asked for by name and missing or
too old = the pipeline stops with the paths tried.

Tools: jar from `--freerouting-jar`, `$FLUXPLACE_FREEROUTING_JAR`, else the newest `~/tools/freerouting*.jar`; Java from
`--java`, `$FLUXPLACE_JAVA`, `$JAVA_HOME`, `~/tools/jdk*/bin/java`, `PATH`. **2.5.0 or newer only**: 2.3.0 hangs at the job
timeout and loses the session. Without KiCadRoutingTools the stage still runs, without hybrid finish or ladder (said in `next`).

What one run does (each step is in `W/<n>-route/freerouting.json`):

| Step | What | Why |
|---|---|---|
| DSN copy | pours on signal layers removed from the copy; plane layers (every copper layer not in `--layers`, the same signal-layer list the per-net router gets) declared `(type power)`; rule widths and untyped clearances raised to the floors; every existing wire and via `(type fix)` | KiCad exports every layer as signal and every pour as an obstacle; fixed copper is how fan-out and scripted pairs survive untouched. A plane that cannot be declared stops the run |
| JVM | `-de` gets the DSN and, only for releases that support them, the board's `.kicad_pro` and `.kicad_dru`; then `-do --router.autorouter.max_passes --gui.enabled=false --router.max_threads --router.job_timeout`; own `java.io.tmpdir`, `-XX:ActiveProcessorCount` = threads, analytics off | Freerouting 2.5.0 accepts only DSN/SES/RULES (its own release documentation); current master adds KiCad sidecars, which are not auto-loaded. The session is written at the job timeout; a watchdog kills that PID after `grace_s` (or 30 s after the session is on disk) and the session is still used |
| fan-out | `fanout = "auto"`: `--router.fanout.enabled=false` when the board already has fan-out (Freerouting's own stage cost 15-35 min on a 339-part board and escaped 54 %) | `on` / `off` force it |
| necks | `--router.automatic_neckdown=false` (`neckdown = true` re-enables) | pad-entry necks came out below the minimum track width |
| import | session copper ADDED to the board's own (`ses.import_into(replace=False)`, duplicates skipped), zones refilled | the board keeps its pours and its locked copper |
| sub-floor repair | every unlocked track below `min_track` is widened to its net-class width, else to the floor, where clearance to other-net copper and pads allows | **the ones that cannot be widened fail the stage**, each listed with net, layer, position, width and blocker. Locked sub-floor tracks are counted, not changed |
| post | snap + join gaps, refill; open connections from pcbnew (after refill) and from `kicad-cli pcb drc` on the saved fills | both counts are in the record (`open`, `open_cli`) |

Pairs and other controlled nets (`ripolicy.controlled_nets`: pairs, RF, clocks, switch nodes, plain copper): Freerouting
has no true differential-pair routing and misses skew badly. Complete locked pairs are fixed copper. `pairs = "exclude"`
(default): a controlled net that is still open has its pins taken off the net in the DSN copy (Freerouting has nothing to
connect and keeps clear of the pads; anything the session still holds for it is not imported); the net stays open for the
per-net router (`route_diff.py`) and the ladder. `pairs = "route"`: it is imported and the pair audit runs on it
(`pairs_audit` in the record); the stage's NOT DONE audit covers both cases, so a Freerouting pair is never reported good unaudited.

`[route.freerouting]`: `threads` (min(8, cores/2)), `passes` (100), `budget_s` or `budget_frac` (0.6 of `--route-budget`;
`--freerouting-budget` wins), `fanout`, `pairs`, `neckdown`, `grace_s` (180), `analytics` (false).

Stage record (`state.json`, `stages.route`): `router.name`, `fr.jar`, `fr.v`, `fr.flags`, `fr.curve` = up to 5 points
`[pass, minutes, unrouted, violations]` (all passes: `freerouting.json`), `fr.open` = `[before, after pcbnew, after kicad-cli]`,
`fr.subfloor` = `[found, widened, not fixable]`, `fr.locked_same`. The stage FAILS when locked copper changed or a track
landed on a plane layer. `--from route` re-runs it; checkpoints of the hybrid finish are as before.

## Time budget and the ladder's slice

`--route-budget` is wall clock for the whole stage. The rounds stop at `(1 - ladder_reserve_frac)` of it minus the measured
cost of one audit (connectivity count x 3, at most a quarter of their share): merge, post-step and audit after a round
are not covered by any router timeout and used to eat the ladder's reserve. The ladder then gets what is left, and never
less than `[route] ladder_min_s` (default `min(reserve, max(60, 10 % of the budget))`) counted from its start, even when the
rounds overran. `W/<n>-route/result.json` `times` = `budget, reserve, ladder_min, overhead, rounds_end, ladder_left, ladder_end`.



## Hybrid finish step: budget, order, resume
After Freerouting the per-net router finishes what is left (`route_batches(hybrid=True)`).
- **Budget split.** `[route] finish_share` (default 0.4) of `--route-budget` is guaranteed to the finish step (rounds + ladder):
  Freerouting's budget is `min(budget x (1 - finish_share), budget - ladder_min) - elapsed` (`batchroute.router_cap`). Time the router
  hands back (stall stop, early finish) goes to the rounds.
- **Order and caps.** Cheapest nets first (`order_finish`: net length per connection x open connections; nets that failed in an earlier
  run last). Batch size and the time cap of a call scale with the measured seconds per CLOSED net (`Pace`: cap = 4 x k x measured, at
  least 20 s, at most `batch_timeout_s`); small batches (8 nets, 20 s a net) until something is measured. The leftovers pass only retries nets that were tried.
- **Accounting.** `leftovers.json`, the stage line, `result.json` (`finish`) and the stage result say how many leftover nets were
  `untried` (the budget ended first, reason `budget`) and how many were `tried and failed`.
- **Resume.** The stage writes `finish_resume.json` + `resume.kicad_pcb`. `pipeline --from route` with the same stage input (hash) does
  not run Freerouting again: the finish step continues on that board, untried nets first, failed ones last. `--no-resume` runs everything again.
- **Handed-over pairs.** Pairs the pairs stage leaves in state `c` (see `pairs.md`) are not on Freerouting's skip list; they are routed as ordinary nets of their class.

## The whole board at once: `[flow.autoroute]`

`[flow.autoroute] enable = true` lays every net and every supply area in one run of a native engine (`native/autoroute.rs`, needs `rustc`),
before any net-by-net router and in place of the KiCadRoutingTools chain. Layers, widths, currents, pairs and hard-locked nets come from the
board, its net classes and the constraints. The board is taken only when the engine's own check finds no rule error and KiCad then counts
fewer opens and no more violations; what is left goes to the usual rounds. `"status"` in the route line: `ran` (every connection made),
`partial` (the counts say what is open), `not clean` (errors whose nets are not known; nothing written), `not applicable` (the reason is named). Keys: head of
`fluxplace/autoroute.py`. Unlocked tracks and areas are replaced. Locked tracks and nets of the hard lock level (RF, gated pairs, controlled)
keep their copper. Supplies get areas on boards with more than two plane layers. Heavy supplies: compare the reported narrowest widths with the
needed ones, the engine reports what does not fit.

`[flow.autoroute] supplies = true` (off by default) plans the heavy supplies before any signal is routed (`fluxplace/supplyplan.py`): their
areas and vias go to the engine as fixed copper, on signal and plane layers alike, and are measured on the finished board. Only that
measurement says a supply is met: `"supplies"` in the route line carries one verdict per supply with its numbers, `supplies short` as status
means one of them measures narrower than its current needs, `supplies failed` that the plan would harm the ground and no board was written.
A supply the plan leaves short has its reason in the log (`supplies, short NET FROM -> TO: ...`) and in `"supply_why"`: no room for its vias, no
room even alone on the board, or its way taken by other supplies (named); the last line says which layers give area, how much of it is used
and how much is asked. `[flow.autoroute] supplies_partial = true` (off by default) writes, when the plan fails, the supplies as far as they were
laid to `NAME.supplies.kicad_pcb` beside the result, to go on by hand: no signal is routed on it, and the status stays `supplies failed`.
In a FluxPlace without `fluxplace/supplyplan.py` the option is refused (`not applicable`, the reason says so) and nothing is laid: it is
never dropped silently. With the option on or off, copper without a hole on an inner plane layer (a locked track, a pad or planned
copper there) is a wall for the areas of every other net on that layer, and on that layer only.

A supply narrower than its current needs, with too few vias at a layer change, or not measured, makes the result "NOT clean" (exit code 1), also when
every connection is made. `[flow.autoroute] supplies_short_ok = ["VBAT"]` names those that may stay so.
A net given up at the end is open: the last line and the record's `open` carry KiCad's count of what is missing.
Where pins stand too close for the width a supply needs, further tracks are laid beside it through the next gaps; its `width` line then says
"tracks beside each other carry it". A run that goes on from an earlier result (`start`) keeps the widths, via rows and
further tracks that result has, so repeated runs add up; further tracks are given up only where connections would stay open for them.

`fluxplace route --board B --constraints C --out O` runs it alone: the route-ready gate, the engine, then KiCad's own check on the file
written. Exit 0 only when every connection is made and KiCad reports no error; the numbers are in `O.route.json` (name without `.kicad_pcb`)
and a clean board gets its review request beside it. A search that ends with many connections open asks how to go on: exit 3, `--answer ID=CHOICE`
([LAYERS.md](../LAYERS.md)). Without `--out`, or without the switch, `route` stays the estimate it was.

## Repaired until every check passes: `[flow.loop]`

`[flow.loop] enable = true` (with `[flow.autoroute]` on; keys `seconds` 600, `threads`, `seed` 1) puts a repair loop behind the same
`route --board B --constraints C --out O`: the board is laid once, every check reports findings (rule, place, items, missing amount,
suggested repair), and each round the worst finding gets the cheapest repair that can cure it. A step stays only when no hard fault is new,
no check lost an input and the total is better; otherwise the board is exactly the one before. A repair that fails goes one rung up and is
never tried twice on the same board: fit the texts, lay the nets again (a group of nearby findings of one rule in one go, then one), lay
the area again, lay the whole board with another seed, push the parts apart, another placement. When the first lay ends with rule errors of
its own the loop starts from it all the same if it leaves less to repair than the bare board. When all checks pass KiCad's own check judges; what it alone finds goes back in as a finding and into
`O.loop/escapes.json`. After a pass the rest of the time lays the board again with other seeds and keeps a result only when it is shorter
with fewer vias and still passes.

A part that is locked or held by the constraints (`[lock.at]`, `[placement] fixed`, mounting hardware) is never moved by a repair; a
fault that stays because of it names the held parts. With an `[intent]` table its rules are one more check: a part move that breaks a
hard rule is undone, and so is a step that breaks a hard rule further that the input already broke (with `enabled = false` in
`[intent]` no rule is judged). Copper areas on the input board stay; nets with areas keep their copper when a part of theirs is moved.

The result, record and review request of an earlier run are removed when the command starts: what lies there afterwards is this run's.
The result carries the project and rules files of the input (`.kicad_pro`, `.kicad_dru`). Another one that lies beside `O` is never
removed or written over: it is moved to `O.kicad_dru.old` / `O.kicad_pro.old` (the next free name: `.old.1`, ...) and one line names
it. A project beside `O` with the same rules, severities, exclusions, net classes and component classes as the input's own or as
the copy the loop worked on (KiCad writes a project out again when the board is opened) is the input's: it stays as it is.
The engine is built before the time of the first step starts.
End states (last line and `O.route.json`): `PASSED` (exit 0) = every check ran and passed and KiCad is clean. Exit 1 with the best board
written, what is left and the repair it would try next: `BUDGET` (time over), `NOT_CHECKED` (a check could not run; the line names the
input it needs, for example `[flow.signoff] enable`), `IMPOSSIBLE` (every fault left carries a proof), `EXHAUSTED` (no piece has anything
further to offer). `O.loop/` holds the state (`state.json`: the same command continues there; another board, other constraints, other project
or rules files beside the board or another seed start anew), what the run learned (`learned.json`: which rung cured which rule, places that kept failing) and the candidate boards.
The same input and seed give the same steps as long as no time limit cuts an engine short.
A piece that cannot run does not end the run: a repair that falls over is listed under `failed` in the record and the next step is tried;
a check that falls over has not checked, which is `NOT_CHECKED` and never a pass.

`place` with the switch on repairs the placement the same way before copper exists: parts KiCad finds too close are pushed apart, then the
placer is run with another seed (`[flow.fastplace]`); exit 1 with what is left when that does not cure it. Pieces and stand-ins: head of
`fluxplace/looppieces.py`; the loop itself and the interfaces a new piece has to meet: head of `fluxplace/loop.py`.

**A further layer for one supply.** `[power."NET"] area_layers = ["In6.Cu"]` lays an area of the net on a plane layer beside the one its role
gives, for a supply or ground that stays too narrow. The layer is a plane that holds no supply area and is not the ground's first plane; nets that
name the same layer share it side by side. Anything else is refused with the free layers named. The layers are joined where the net has vias or
plated holes (its pads); no vias are added along the way. The ground on that layer is cut where the area lies: check the signals that use it as
their return path.

### A board that is routed already

`fluxplace route --board ROUTED.kicad_pcb --constraints C --out O.kicad_pcb` on a board with tracks routes it anew and compares. Its unlocked
tracks are replaced, by tracks of the width each net had where that is more than its class asks for; lock what has to stay (locked tracks, RF and gated pairs keep their copper). KiCad checks both boards and the new routing is
taken only when it leaves no more connections open, brings no error that was not there, puts no net on tracks under 80 % of the mean width it had, and has fewer opens or errors or less effort (length + 3 mm for a via +
1 mm for a corner or a short piece). Else `O` is the board you gave, unchanged, and the last lines say why. The new routing then stands beside it as
`O.routed.kicad_pcb`. When less than a quarter of the connections stay open the new routing is taken in any case: the old copper was a start (a fan-out).
`O.route.json` has both measures (`was`, `now`), `taken` (`new` or `old`) and `why`; the layer list and the AI hand-over are written in either case, so
the run also brings the notes of a finished board up to date. The input file is never touched.

Areas on signal layers (a ground pour on a two-layer board) stay as they are drawn and are filled again round the new tracks; the tracks join
their nets without them.

### Layers and stackup

The engine routes on every signal layer of the board at once, two or eight. Each run prints, and writes to `engine.layers` in `O.route.json`
and to the AI hand-over, what it takes each copper layer for; read it before you trust a result, on boards of four layers and more above all.

- **Which layers are planes**: `[preroute] plane_layers = [...]` or `signal_layers = [...]`; else `[stackup] planes`; else an inner layer is a plane
  when one copper area of the board covers 90 % of it. Layer names may be KiCad's (`In1.Cu`) or the board's own.
- **Copper weight** (track width for a current; inner layers need more): `weight_oz` of `[[stackup.layers]]`, else the thickness in the board's
  own stackup, else 1 oz.
- **Heights** (length of vias in matched groups): the board's stackup.
- `CHECK:` lines name what was assumed or looks wrong: no plane on a board of more than two layers, a signal layer without a plane beside it, no
  stackup in the file.
- **Not done**: widths and gaps for an impedance are those of the net classes (`netclass` computes them from the stackup, the engine does not), and
  nothing says yet whether another number of layers would do.

For eight layers, for example: `[preroute] plane_layers = ["In1.Cu", "In3.Cu", "In4.Cu", "In6.Cu"]`, signals on F, In2, In5 and B, each beside a plane.

What the run does about KiCad's findings, before it hands the board over:
- **Custom rules** (`.kicad_dru` beside the board). A least `track_width` of a net class, a net or of every track is kept by every piece the
  engine draws, necks at pads and planes included. Rules for silkscreen, courtyards, text, length, skew and uncoupled pair length do not stop
  the run: KiCad judges them on the result. Any other rule on copper that asks for more than the board's own minimum is refused by name,
  because the engine would break it without knowing.
- **Fit pass** (`trackfit.py`). KiCad's report on the engine's board is read and only the copper it names is changed: too short pair and group
  members get bumps, thin tracks are widened (or moved up to 0.05 mm to make room), pads with too few spokes join their area solid, dangling
  ends go. No way is searched. A net that costs a new DRC item stays as it was.
- **Conflicts.** Nets still in conflict at the end are left out, as few as end all conflicts (`given_up` in the record), and stay open for the
  usual rounds or the AI finish. The board is written only when KiCad then finds no other new error.
- **Whose error is it.** KiCad checks the input too. `kicad.router_errors` in `O.route.json` counts the errors that were not there before; the
  line says when all errors came with the input. The exit code stays strict: any error is exit 1.
- **AI finish.** `O.ai-finish.md` is written for every result, see [AI-FINISH.md](../AI-FINISH.md).

## Dense 2-layer boards that stay open: `[flow.negotiate]`

`[flow.negotiate] enable = true` in the constraints adds a whole-board step to the route and close stages: copper and movable parts are
solved together, and the board is taken only when no conflict is left. Limits: 2 copper layers, one net class, parts at 90 degree steps.
It does not close every time; try another `seed`. A clean result is kept in the cache and used again while parts, rules and settings stay the
same (a silkscreen edit does not cost it; delete `~/.cache/fluxplace/negotiate-*.sol` to search anew). Keys: head of `fluxplace/negotiate.py`.
On a board that is still unrouted run it alone: `pipeline B --from close --to close` (all nets are laid together; the route stage before it
would lay them one by one first).

## The last steps of a clean route: supplies and closing

With the engine on (`[flow.autoroute]`) a clean route goes on by itself (`raildrop.cure`, then `autoroute._close`):

1. **Supplies** (`carry = false` switches it off). Every net of `[power]` with a source and declared loads is solved on all of its copper with
   all loads drawing at once: areas and pads as sheet resistance, tracks, vias and holes as resistors (`fluxplace/raildrop.py`,
   `native/spdsolve.rs`). A track that carries more than its width may at 20 C rise gets an area of its net on its own layer; a via that does
   gets others beside it, in solder pads of the net only with `[fab] filled_vias = true`. KiCad fills, the net is solved again, up to four
   rounds, while that gains. Signals and ground planes are not touched.
2. **Closing** (`close = false` switches it off). Copper that connects nothing goes; the solder mask openings of `[thermal.NAME]` are cut again
   round the tracks that are there now.

The review judges a solved net by the same currents: `POWER_WIDTH` / `POWER_VIAS` FAIL only above the laminate's sourced limit (the target of
20 C is a WARN), `POWER_SOLVED` says that all is within, and a `[[dcdrop]]` row reads the solved drop instead of one path. A net with a load of undeclared current keeps its FAIL and
the row names the load; without scipy or Pillow, or when KiCad fails, the rows stay with "not solved: why". The way back through
the ground, solder joints and the heating of the copper itself are not in it.
