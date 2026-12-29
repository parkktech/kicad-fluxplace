# `route-ready` - the pre-route gate

Footprint geometry (`FP_*`, see [fp-check.md](fp-check.md)) is checked here too, and is never waived.

### 8. One objective, hard budgets, side/height/connector/stale checks

* **Single score** (`preroute.score`, printed by `route-ready`, minimised by `routable`):
  class-weighted ratsnest mm + 20 x mm over budget on rf/switch_node/bypass/pair nets
  (HARD) + 3 x mm over budget on other nets + 5 x mm support parts are beyond their limit
  + 500 x each PIN_ESCAPE_BLOCKED / KEEPOUT_TRAPPED / CONNECTOR_BLOCKED / HEIGHT_REGION FAIL
  + 25 x congestion overflow + 0.05 x crossings + 300 x ANCHOR_MISORIENTED
  + 0.5 x block bounding-box half-perimeters (when blocks are defined). Waived findings do
  not count. `routable` scores the live board after every round, keeps the best legal state
  (the input counts), stops on plateau (< 1 % better over 2 rounds), `[placement]
  time_limit_s` (600) or `max_rounds` (6), and never returns a worse board than the best seen.
* **Hard vs soft**: HARD classes pull 3x in the placer and cost 20 vs 3 per mm in the score; a
  round that breaks one is simply not the best state. (No per-move rejection.)
* `[placement.side]` `default`, `override` (ref/glob -> side), `flip_cost` (score units): `SIDE_POLICY` WARN
  for parts off their side and for support parts on the other side of their IC unless within 1 mm of one of
  its pins. The text writer cannot mirror a footprint, so side flips go through pcbnew (`fluxplace/flip.py`):
  `geom.flip` is the same flip on the text model (left/right about the origin, angle -> 180 - angle,
  pad layers swapped, courtyard mirrored), and when `place --strategy routable --refine` keeps a flip it hands
  the refs to a helper (`flip_helper.py`, run by `/usr/bin/python3` where `pcbnew` lives; override with
  `FLUXPLACE_KICAD_PYTHON`) that flips them with `Footprint.Flip` and splices only those `(footprint ...)` nodes
  into the board text. A flip is tried only when `flip_cost` is set and is kept only when the gate score drops
  by more than that; through-hole parts, parts matching `override`, and parts with > 4 pads are never flipped.
  The CLI re-parses the result and prints the mismatches between the model, the file and pcbnew's own pads,
  layers, angle and courtyard (0 on all 323 SMD parts of the 337-part test board; courtyard agrees to 0.05 mm).
  `[[placement.height_region]]` (`name`, `rect`, `side`, `max_height_mm`) + `[placement.heights]`
  (ref/glob -> mm): `HEIGHT_REGION` FAIL above the limit, WARN for unknown height. STEP bounding
  boxes are NOT read; heights must be given.
* Blocks: `spec["blocks"]` / a component `block` field / `[placement] block_refdes = true`.
* Regulator clusters rank support parts: switch node, input-cap loop, bootstrap, then
  feedback/output (`clusters` prints the lengths achieved).
* `ANCHOR_SPACING` (WARN): a budget that cannot be met because every part on the net is
  locked / `[lock.at]` / `[placement] fixed`; names the anchors and the minimum achievable length.
  Support-part distance is measured from the edge of the 0.6 mm escape halo of fine-pitch ICs.
* `SUPPORT_MAP` (FAIL): a `[power."NET"] support` row whose part or pad does not exist or is not on NET. `SUPPLY_NO_CAP` (FAIL, WARN for
  a part of 16 pads or fewer): a chip with four or more pads on a planned rail that owns no capacitor there.
* `CONNECTOR_BLOCKED`: edge connectors (`[placement.connectors] J12 = {opening = "-y"}` in
  footprint coordinates, else inferred from courtyard-vs-pad asymmetry, WARN only when inferred)
  must open outward across the nearest edge and a `plug_mm` (15) box projected outward must
  hit no part.
* `STALE_COPPER` (WARN): tracks/vias with an end that lands on no pad, via or track of their net
  (to a fixpoint); `route-ready --strip-stale [--out]` and `place --strategy routable --strip-stale`.

### 6. Pre-route gate — `fluxplace route-ready BOARD [--constraints TOML] [--spec JSON] [--json OUT] [--all]`

One-screen scorecard (class-weighted ratsnest length, counts per code, worst 10); `route-ready` alone answers "is this placement legal and ready to route" (legality is `PLACEMENT_ILLEGAL`),
exit 1 on any FAIL. Same checks run inside `review` as FAIL codes
(`[preroute] enabled = false` turns that off) and `[review] waive = ["CODE:REGEX"]`
waives them. `route`, `auto` and `compact` print the scorecard and refuse to
start routing on a failing placement unless `--force`.

| code | level | number vs threshold |
|---|---|---|
| NET_OVER_BUDGET | FAIL | MST length of a net vs its class budget (pairs judged per net) |
| SUPPORT_PART_FAR | FAIL | confidently-owned support part pad-to-pin vs limit (clusters) |
| ANCHOR_MISORIENTED | FAIL | anchor > `anchor_tolerance_pct` (15) worse than its best rotation |
| PIN_ESCAPE_BLOCKED | FAIL | fine-pitch (<= 0.5 mm) pin with a foreign pad / courtyard / rule area / copper in its outward lane, lane = track wide and track + clearance long (project net class) |
| VIA_PLACE_MISSING | WARN | pins of a placement without copper (three copper layers or more) that no through via fits beside, both sides counted; `via-room` moves the small parts that take the places |
| KEEPOUT_TRAPPED | FAIL | pad inside a track-forbidding rule area (a rule area named after the part, e.g. an antenna's own, is skipped) |
| CONGESTION | FAIL | coarse global route: 2 mm cells, each non-rail net's MST as L-shapes on the signal layers (layers without a plane pour; override `signal_layers`), capacity = layers x track slots x `utilisation` 0.7, derated by pads and rule areas; overflow > `max_overflow` (0) |
| PLACEMENT_ILLEGAL | FAIL | one finding per kind: same-side courtyard overlap (`[placement] allow_overlap = [["H200","MH1"]]` for intentional ones; on its far face a through-hole part (not one whose holes are vias, under 0.45 mm) counts with its leads, `[placement] lead_margin_mm` 0.5 around their pads), courtyard outside the real outline (rounded corners; edge connectors from `[placement] edge_mounted`, `[placement.connectors]` or a J/P/CN/X part touching the outline may overhang by their mating side only, their pads must be inside), part in a forbidden region (`[placement.keepout.NAME]`, `[[keepout]]`, rule areas), through-hole pad in `[placement.no_tht.NAME]`. Scores 500 per violation. |
| RATSNEST_CROSSINGS | WARN | MST edges of different nets that cross |

    [preroute]
    cell_mm = 2.0   utilisation = 0.7   max_overflow = 0   signal_layers = 4

### 9. PLAN_* (stricter, optional gate)

With `[route_ready] use_plan = true` (default) the gate also runs `plan-route` in default mode (`docs/commands/plan-route.md`): FAIL
for `PLAN_PIN_SEALED` and `PLAN_OVERFLOW`, WARN for `PLAN_NO_VIA_SITE`, `PLAN_NET_OVER_BUDGET`, `PLAN_PAIR_SPLIT`,
`PLAN_RF_LAYER_CHANGES`, `PLAN_UNREACHABLE`; `card["plan"]` holds PLAN_SCORE and counts. Waive like any finding (`--waive PLAN_OVERFLOW:REGEX`).
The optimisers (`routable`, `--refine`) call `preroute.run` per move without it (plan=False); `place --objective plan` uses the plan itself.

### 10. COLLISION (copper-collision gate, seconds, no DRC)

`route-ready BOARD --collisions-only [--relevance TAGS] [--json J]` runs only this check; the full gate, `review` and the
pipeline's `route` stage (before any router call; `W/<n>-route/collisions.{txt,json}`, blocked unless `--force`) run it too.
One finding per footprint pair (or part x rule area, or pour piece), never per pad. True pad shapes (circle, oval, roundrect,
rotated rect); pads of the same footprint are never tested against each other (multi-piece pins sharing a number are fine).

| kind | relevance | level |
|---|---|---|
| copper_overlap (different nets) | electrical | always FAIL |
| copper_clearance (< `[placement] pad_clearance_mm`, default the board clearance) | manufacturing | project `clearance` |
| keepout (pad in a pads-forbidding rule area, courtyard in a footprints-forbidding one, constraint keep-out) | placement | always FAIL |
| keepout_trapped (connected pad in a tracks-forbidding rule area) | routing | always FAIL |
| keepout_own (a footprint's own NPTH in its own pads-forbidding rule area: library) | manufacturing | project `items_not_allowed` |
| courtyard_overlap | placement | project `courtyards_overlap` |
| hole_in_courtyard (PTH / NPTH in another part's courtyard) | placement | project `pth_/npth_inside_courtyard` |
| hole_clearance (hole to another part's copper < project `min_hole_clearance`) | manufacturing | project `hole_clearance` |
| pour_island (a filled piece touching no pad / via / track of its net; needs fills in the file) | electrical | WARN by default; `[review] pour_island = "fail"` makes it FAIL (project `isolated_copper` is then used) |

Project severity `error` = FAIL, `warning` = WARN, `ignore` = INFO. Waive with `COLLISION:REGEX` (matches the pair text, e.g.
`J1 x U1`). Not covered: tracks and vias against other copper (routed copper: DRC, `route-diagnose`), a footprint's own pads
against each other, pad-to-pour clearance.
