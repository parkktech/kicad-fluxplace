# Layers: what each one is for, and how many

Code: `fluxplace/layerplan.py`. FluxPlace aims for the fewest layers that work and never adds one by itself: it measures, says so and asks.

## Structures

Published layer orders; code and sources: `fluxplace/layerstacks.py`. The first row of a count with enough supply layers is taken.

| layers | structure, front to back | taken when | rests on | costs | gives up |
|---|---|---|---|---|---|
| 2 | Sig/Sig | no controlled pair or RF net; ground is a pour on both sides, supplies are tracks or local pours | "always have a ground plane or grounded pour"; a pour on both sides, tied by vias, is a compromise [4] | the pour is cut by every track, so return paths are longer and there is no even impedance | signal without ground |
| 4 | Sig/GND/GND/Sig | no supply needs an area: supplies are tracks on the signal layers | Sig/GND/GND/Sig with routed supplies [1]; "the best stackup from a signal integrity and EMI perspective" [3]; each signal layer has a reference plane; a layer given to supply is left out as not recommended for EMC [2] | supplies take room on the signal layers | - |
| 4 | Sig/GND/PWR/Sig | supplies need areas; controlled pairs only on the front, the back refers to the supply layer | figure 2, signal layers under 10 mil from their planes, a thick core between ground and supply [8]; listed as the usual four-layer order [11] | tracks on the back return through the supply layer and capacitors; the two planes lie too far apart to decouple each other | signal without ground |
| 6 | Sig/GND/Sig/Sig/GND/Sig | no supply needs an area; most signal layers | its standard order, signal layers close to ground [10]; option 1: signals on 1, 3, 4, 6, references on 2 and 5 [2] | layers 3 and 4 lie side by side: route them at right angles; supplies take room on the signal layers | - |
| 6 | Sig/GND/Sig/PWR/GND/Sig | supplies need areas | Sig/GND/Sig/PWR/GND/Sig [1]; its optimised order [10]; table 4-1, model 3 (the mirror image): decoupling, EMC and signal integrity good [20] | one signal layer less; the copper is not mirrored, so fill layer 3 with ground | planes not mirrored |
| 6 | Sig/GND/PWR/PWR/GND/Sig | supplies need two layers of areas and the signals fit on the two outer layers | option 2: signals on 1 and 6, references on 2 and 5, supplies on 3 and 4 [2] | only two signal layers | - |
| 8 | Sig/GND/Sig/GND/GND/Sig/GND/Sig | no supply needs an area | figure 4: planes on 2, 4, 5 and 7, there two of them supplies [8]; "Use multiple ground planes, where possible, rather than power planes" [9] (published places, ground instead of a supply is our own estimate) | four signal layers of eight | - |
| 8 | Sig/GND/Sig/PWR/GND/Sig/GND/Sig | supplies need one layer of areas | Sig/GND/Sig/PWR/GND/Sig/GND/Sig [1]; the mirror image, given as an example [12] | four signal layers of eight | - |
| 8 | Sig/GND/PWR/Sig/Sig/PWR/GND/Sig | supplies need two layers of areas | figure 2-2: Sig/GND/PWR/Sig/Sig/PWR/GND/Sig, made for the supplies [21] | the two inner signal layers refer to supply areas: no controlled pair there, no track across a gap between areas | signal without ground |
| 10 | Sig/GND/Sig/Sig/GND/GND/Sig/Sig/GND/Sig | no supply needs an area; six signal layers | "when six routing layers and four planes are required"; planes on 2, 5, 6 and 9, there some of them supplies [8]; "Use multiple ground planes, where possible, rather than power planes" [9] (published places, ground instead of a supply is our own estimate) | two pairs of signal layers side by side: route them at right angles | - |
| 10 | Sig/GND/Sig/Sig/GND/PWR/Sig/Sig/GND/Sig | supplies need one layer of areas; six signal layers | figure 1: layer 5 ground, layer 6 supply, 4.32 mil apart; layer 7 refers to the supply [9]; the mirror image, the order it recommends [17] | layer 7 refers to the supply layer: no controlled pair there | signal without ground |
| 10 | Sig/GND/Sig/GND/PWR/PWR/GND/Sig/GND/Sig | supplies need two layers of areas | table 5-1: every signal layer beside ground, each supply layer beside ground, two supplies in the centre [14] | four signal layers of ten | - |

Where good sources say otherwise:

| structure | the other side | what decides here |
|---|---|---|
| Sig/Sig | "one of the layers should be used as a dedicated ground plane and only that" [13]; "Two layers are sufficient to accomplish a low EMI PCB design", with solid ground under the fast tracks [22] | a whole ground side when all tracks fit on the other: write `[preroute] plane_layers = ["B.Cu"]` |
| Sig/GND/PWR/Sig | table 4-2 rates it: decoupling good, EMC bad, signal integrity bad [20]; planes about 1 mm apart give a supply of high inductance [6] | only when a supply needs an area; else ground on both inner layers |
| Sig/GND/Sig/Sig/GND/Sig | figure 3 makes layer 5 a supply plane; so does the first order of JLCPCB's count guide [8] | ground on both planes while no supply needs an area |
| Sig/GND/Sig/PWR/GND/Sig | "imbalanced stacking" that "usually causes trouble for processing" [17] | when supplies need an area and three signal layers are wanted |
| Sig/GND/Sig/PWR/GND/Sig/GND/Sig | table 4-3: Sig/GND/Sig/Sig/plane/Sig/GND/Sig, five signal layers, planes not mirrored [20] | mirrored planes and no two signal layers side by side; the fifth signal layer is worth it only when tracks lack room |
| Sig/GND/PWR/Sig/Sig/PWR/GND/Sig | Sig/PWR/GND/Sig/Sig/GND/PWR/Sig: fast signals inside between ground, slow ones outside; figure 2-3 of the TI note has it too [15] | ground under the parts' own side, where pairs reach their pins without a via; the whole-board engine lays areas on inner planes only |
| Sig/GND/Sig/GND/PWR/PWR/GND/Sig/GND/Sig | "do not stack the power planes on adjacent layers; separate them with a GND plane" [5] | mirrored, and every signal layer keeps its ground; the thick dielectric belongs between the two supply layers |

## Rules

| rule | rests on | costs | the other side | what decides here |
|---|---|---|---|---|
| every signal layer lies next to a ground layer | "a minimum of one ground reference layer closely adjacent to any signal or power layer" [1]; "All signal layers should be adjacent to the ground plane as much as possible" [16] | planes take layers from the tracks | "A power plane (as well as a ground) can be used for the return path" [8]; "A signal layer does not always need a dedicated ground plane immediately next to it" [12] | a supply layer as reference is taken for slow signals only |
| a supply layer lies next to ground | power and ground plane pairs "should be closely coupled together" [21]; "It is good to have power and ground layers side-by-side" [14] | a ground layer for each supply layer or pair of them | - | - |
| planes lie in mirrored places | "To avoid warping ... it's important to maintain symmetry in the layer stackup" [10]; "Build a symmetric stack-up of the top and bottom layers inward" [23]; bow and twist by IPC-6012 at most 0.75 % with surface-mount parts, 1.5 % without (quoted there, the standard itself not read) [18] | planes come in pairs | its six-layer order is not mirrored and it does not speak of symmetry [1] | an order that is not mirrored needs ground copper in the free space of the opposite signal layer |
| at most two signal layers lie between two planes | "not recommended to have more then two adjacent signal layers between the planes" [8]; tables of 6, 8 and 10 layers with two side by side: "Route directly adjacent signal layers at a 90° offset to each other" [19] | a plane for every two inner signal layers | "Avoid placing two signal layers adjacent to each other" [23] | two are allowed when tracks need the room, routed at right angles |
| controlled pairs and RF nets run beside ground, first on layers that touch no supply layer | "routed over a solid GND reference plane and not across a plane split" [20]; "all critical high-speed signals ... have a solid ground reference" [14] | fewer layers for the pairs | "Put fast signals on internal layers between two GND planes" [5]; "on the top or bottom layer of the PCB with an adjacent GND layer. TI does not recommend stripline routing" [20] | outer or inner is left to `[pairs.X] layers`: outer without a via, inner where radiation counts |
| two layers are not proposed for a board with controlled pairs or RF nets | our own estimate | a small board with one short pair gets four layers proposed | "Two layers are sufficient", with a solid ground plane just below the fast tracks [22] | the two-layer structure here has pours, no solid ground |
| start with the fewest layers that work, look at placement before adding any | "it is much easier to increase the number of layers than to reduce them - so start with the minimum" [9]; "If it won't route - just keep adding layers" is "not good practice"; poor placement is often the cause [8] | a search may fail before the count is raised | "TI recommends a PCB of at least six layers for PCBs with high speed signals" [20] | the numbers of the board, then the person |

A test checks each structure against the first four rules and its "gives up" entry.

Sources, read on 2026-12-25 (quotation marks = their words):

1. [Altium, PCB Stackup Basics](https://resources.altium.com/p/pcb-stackup-basics)
2. [Altium, How to Choose the Stackup for EMC Design (D. Fresu, 2024)](https://resources.altium.com/p/how-to-choose-stackup-for-emc-design)
3. [Altium, The Right Way to Use Power Planes in a 4-Layer PCB Stackup (Z. Peterson, 2024)](https://resources.altium.com/p/right-way-use-power-planes-4-layer-pcb-stackup)
4. [Altium, Understanding 2-Layer PCB Ground Planes (Z. Peterson)](https://resources.altium.com/p/understanding-ground-planes-your-two-layer-pcb)
5. [Altium, Board Layer Stackup Considerations for High Speed Board Design (Z. Peterson, 2022)](https://resources.altium.com/p/board-layer-stackup-considerations-for-high-speed-board-design)
6. [Altium, PCB Stack-up Design Best Practices with Rick Hartley (interview, 2018; read in part)](https://resources.altium.com/p/pc-board-stack-up-best-practices-with-rick-hartley)
7. [AMD UG1099, Layer Count Estimation and Optimization (2025)](https://docs.amd.com/r/en-US/ug1099-bga-device-design-rules/Layer-Count-Estimation-and-Optimization)
8. [ICD AN2011_2, Multilayer PCB Stackup Planning (B. Olney)](https://cdn.hackaday.io/files/251001073878400/Stackup_Planning_AN2011_2.pdf)
9. [ICD AN2015_9, Stackup Planning Part 4 (B. Olney)](https://www.icd.com.au/articles/Stackup_Planning_Pt4_PCBD-Oct2015.pdf)
10. [JLCPCB, 6-Layer PCB Stackup and Buildup Guidelines](https://jlcpcb.com/blog/six-layer-pcb-stackup-and-buildup-guidelines)
11. [JLCPCB, 4 Layer vs 6 Layer vs 8 Layer PCB](https://jlcpcb.com/blog/multilayer-pcb-stackup)
12. [JLCPCB, PCB Stackup Design for EMC (2026)](https://jlcpcb.com/blog/pcb-stackup-design-for-emc)
13. [Microchip AVR040, EMC Design Considerations, 4.7.5](https://onlinedocs.microchip.com/oxy/GUID-52972CAB-8C1D-44E1-99A1-4899C2769960-en-US-2/GUID-FCA6F4C8-473A-497F-A0AE-42F4DEE9B54F.html)
14. [Microchip AN5672, FPGA Package Fanout, section 5](https://onlinedocs.microchip.com/oxy/GUID-7FDF1450-875E-44EE-B2F5-78157F0C7F0D-en-US-1/GUID-E9515BAB-5F5A-42C5-8741-D1045AC6FBD5.html)
15. [NextPCB, PCB Layer Stackup](https://www.nextpcb.com/blog/pcb-stackup)
16. [PCBWay, PCB stack-up](https://www.pcbway.com/pcb_prototype/What_is_layer_stack_up.html)
17. [PCBWay in Elektor, Controlling EMI Radiation with PCB Layered Stack-up (sponsored, 2020; second page read)](https://www.elektormagazine.com/news/controlling-emi-radiation-with-pcb-layered-stack-up/22887?view=print)
18. [Sierra Circuits, Balanced Copper Distribution (2022), which quotes IPC-6012](https://www.protoexpress.com/blog/balanced-copper-distribution-and-copper-weight-in-pcbs/)
19. [Texas Instruments SPRAAR7J, High-Speed Interface Layout Guidelines, 3.12 (2023)](https://ti.com/document-viewer/lit/html/SPRAAR7J/GUID-2F542943-9F4A-4BB9-B015-CEE6A2B2D111)
20. [Texas Instruments SLLA414A, High-Speed Layout Guidelines, 4.12](https://www.ti.com/lit/an/slla414/slla414.pdf)
21. [Texas Instruments SPRAC76H, Power Distribution Networks, section 2](https://www.ti.com/document-viewer/lit/html/SPRAC76G/GUID-E1E002C7-2C10-4511-AB07-2EC7AB4669DA)
22. [Texas Instruments SLLSFC6E, 8.3.1 Layout Guidelines](https://ti.com/document-viewer/lit/html/SLLSFC6D/GUID-82CC5B90-113A-4146-8E52-3EEE13198E4A)
23. [Zuken, PCB Stack-up Design Rules (A. Bahl)](https://www.zuken.com/us/blog/pcb-stack-up-design-rules/)

Not read, so not cited: the IPC standards themselves (IPC-6012 only as quoted in [18]) and Henry Ott's stack-up articles.

## Which roles count

Written roles always win: `[preroute] signal_layers` / `plane_layers`, then `[stackup] planes`; then what the board shows. A supply *needs an
area* when `[power."NET"]` makes it a pour and its width is over the pour limit (2 mm, `[route] power_pour_over_mm`). The whole-board engine
(`[flow.autoroute]`) lays supply areas only between the first and the last of at least three plane layers. With fewer it lays them as tracks.
It uses every plane layer in between, also one the table gives to ground (four of them in the ten-layer order with two supply layers).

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
| `supply_tight` | 0.5 | supply areas / the layers that carry them; full width at the source, falling to none at the last load | our own estimate: areas follow the parts and keep gaps | no |
| `pins_tight` | 23 | pins per cm2 and signal layer | our own estimate: the densest finished board of the public ones looked at has 22.6 | no |
| rings | signal layers | layers the deepest fine part needs (`budgets`, closed form) | counts every ball as a signal, so it warns only | no |
| supply without a layer | - | see `LAYER_ROLES_NO_AREA` | NOT ENOUGH with the whole-board engine, TIGHT without | arithmetic |

No published figure was found for any of these limits: the calibrated ones are our own measurement, the others our own estimate. Published
ways to judge a count: a router that lays 85 % of the connections without tuning shows a stack that can be routed (ICD AN2015_9 [9]); layers
to leave a ball grid from its channels, with about 60 % of the balls as signals (AMD UG1099 [7]; our ring row counts all, so it only warns).
The same ICD note gives Rent's rule for the count and advises against relying on it.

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
| `plateau_local` | 0.03 | conflicts up to this share are "a few places": moving parts is offered | our own estimate, not calibrated |

The numbers of this table are our own as well: the first two measured, the third estimated.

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

The order (parts first, layers last) follows the rule "fewest layers"; the shares behind the options (half of the overflow, a tenth less wire
after a stall, 30 mm) are our own estimate.

`grow-N` and `layers-N` keep `ready` at FAIL until the board has changed. The model of `[ai] decide` never answers this question.
