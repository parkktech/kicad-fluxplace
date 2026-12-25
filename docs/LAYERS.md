# Layers: what each one is for, and how many

Code: `fluxplace/layerplan.py`. FluxPlace aims for the fewest layers that work and never adds one by itself: it measures, says so and asks.

## Structures

| layers | structure, front to back | taken when | gives up | source |
|---|---|---|---|---|
| 2 | Sig/Sig | no controlled pair or RF net; ground is a pour on both sides, supplies are tracks or local pours | signal without ground | derived |
| 4 | Sig/GND/GND/Sig | no supply needs an area | - | [1] |
| 4 | Sig/GND/PWR/Sig | supplies need areas; controlled pairs only on the front | signal without ground (the back refers to the supply layer) | [2] |
| 6 | Sig/GND/Sig/Sig/GND/Sig | no supply needs an area | - | [2] |
| 6 | Sig/GND/Sig/PWR/GND/Sig | supplies need areas | planes not mirrored | [1] |
| 8 | Sig/GND/Sig/GND/GND/Sig/GND/Sig | no supply needs an area | - | [2] |
| 8 | Sig/GND/Sig/PWR/GND/Sig/GND/Sig | supplies need one layer of areas | - | [1] |
| 8 | Sig/GND/PWR/GND/Sig/PWR/GND/Sig | supplies need two layers of areas | planes not mirrored | derived |
| 10 | Sig/GND/Sig/Sig/GND/GND/Sig/Sig/GND/Sig | no supply needs an area | - | [2] |
| 10 | Sig/GND/Sig/Sig/GND/PWR/GND/Sig/GND/Sig | supplies need one layer of areas | planes not mirrored | derived |
| 10 | Sig/GND/Sig/PWR/GND/GND/PWR/Sig/GND/Sig | supplies need two layers of areas | - | derived |

[1] Altium, *PCB Stackup Basics*, resources.altium.com/p/pcb-stackup-basics. [2] In-Circuit Design, application note AN2011_2, *Multilayer
PCB Stackup Planning* (B. Olney); its text gives the number and place of the planes, which of them carries a supply is chosen here.
"Derived" = built from the rules below, no published structure cited.

Rules: a signal layer lies next to ground; a supply layer lies next to ground; planes lie in mirrored places (put ground in the free space
of the signal layer opposite a supply layer where they do not). Controlled pairs and RF use signal layers next to ground, those beside a
supply layer last. A test checks each row against the rules and its "gives up" entry.

## Which roles count

Written roles always win: `[preroute] signal_layers` / `plane_layers`, then `[stackup] planes`; then what the board shows. A supply *needs an
area* when `[power."NET"]` makes it a pour and its width is over the pour limit (2 mm, `[route] power_pour_over_mm`). The whole-board engine
(`[flow.autoroute]`) lays supply areas only between the first and the last of at least three plane layers. With fewer it lays them as tracks.

`ready` prints the line `layers`:

| finding | level | cure |
|---|---|---|
| `LAYER_ROLES_NO_AREA` | FAIL with the whole-board engine, WARN with the net-by-net flow (it pours on signal layers) | write the two lines it proposes, or answer the layer question |
| `LAYER_PAIR_NO_GROUND` | WARN | `[pairs.X] layers` names a layer without ground beside it |

## Is the count enough

`ready` (line `layers`) and the route stage judge the placed board. The verdict is the worst row; every number is printed. Lengths are
Manhattan lengths of each net's shortest tree. Limits: table `THRESHOLDS`, overridable as `[layer_plan] KEY = value`.

| key | value | what is measured | reason | calibrated |
|---|---|---|---|---|
| `wire_tight` | 0.15 | wire length (signals, and supplies laid as tracks at their width) / length of tracks that lie side by side on the signal layers | every synthetic board up to 0.157 came out clean, 0.159 to 0.189 was mixed | yes |
| `wire_short` | 0.21 | the same; above it NOT ENOUGH | none of the three boards from 0.214 on came out clean, the last that did had 0.189 | yes |
| `supply_tight` | 0.5 | supply areas / the layers that carry them; full width at the source, falling to none at the last load | areas follow the parts and keep gaps; half the layer is an estimate | no |
| `pins_tight` | 23 | pins per cm2 and signal layer | the densest finished board of the public ones looked at has 22.6 | no |
| rings | signal layers | layers the deepest fine part needs (`budgets`, closed form) | counts every ball as a signal, so it warns only | no |
| supply without a layer | - | see `LAYER_ROLES_NO_AREA` | NOT ENOUGH with the whole-board engine, TIGHT without | arithmetic |

A limit that is not calibrated never says NOT ENOUGH. With more than 5 % of the parts beside the outline the board counts as not placed:
wires and supply areas are not judged. The full parts (`density`) do not change the verdict, they are said beside the option of more layers.
`N layers would do by these numbers` names the smallest structure that is OK; it knows only what the constraints and net names tell.

Calibration (2026-12-25): 24 synthetic boards laid by the engine with shares of 0.085 to 0.223, 16 of them clean. Four of the eight others were cut by the time
limit on a busy machine, so the mixed range may reach less far than it looks. Limits of it: one kind of board (25 or 36 fine ICs with up to 20 pins, 0.13 mm track and gap, no supplies, no connectors,
no RF), 2 and 4 signal layers, one seed of the engine each, boards of 38 or 45 mm square. Cross-check on 16 finished public example boards (not laid
by this engine): shares of 0.03 to 0.18, one TIGHT, none NOT ENOUGH.

## Has the search stalled

`route` with the whole-board engine reads the engine's log (`layerplan.Plateau`) and stops it when all of these hold; table `PLATEAU`, same
way to override:

| key | value | condition | reason |
|---|---|---|---|
| `plateau_rounds` | 120 | rounds without fewer connections in conflict, with a new start of the engine among them | runs that ended clean went at most 54 rounds; the engine starts anew after 60 |
| `plateau_work` | 30 | work since the best round, in layings of all connections (steps / steps of the first round) | runs that ended clean spent at most 28.7 |
| `plateau_local` | 0.03 | conflicts up to this share are "a few places": moving parts is offered | not calibrated |

Time never stops it: half of `[flow.autoroute] seconds` used with conflicts left is one WARN line, since a busy machine is slower but no
worse. A run may be stopped that would have ended with fewer conflicts; none measured would have ended clean. `[layer_plan] plateau_stop = false`
lets the engine end by itself. With `[flow.loop]` it always does, the loop starts from that lay.

## The question

TIGHT, NOT ENOUGH, a supply without a layer (`layer-count:6L-100x80`) and a stalled search (`layer-stall:...`) ask the person
([questions.md](commands/questions.md)); the id names layers and size, so a changed board is asked anew and the same one is not. Options, each with
its effect by the same numbers and its cost relative to now:

1. `keep` (default; `--assume-defaults` keeps the present count and says so)
2. `roles-SGSPGS`: other roles for the same layers. The only answer FluxPlace carries out itself; write the lines to keep it.
3. `move-parts`: names the movable parts at the fullest places of the coarse route, when at least half of the overflow lies there or few
   conflicts are left.
4. `grow-N`: N mm on every side, the least that makes the verdict OK (up to 30 mm).
5. `layers-N`: two more, with the structure for that count; says when the fab profile does not offer it or the parts are what fills the board.

`grow-N` and `layers-N` keep `ready` at FAIL until the board has changed. The model of `[ai] decide` never answers this question.
