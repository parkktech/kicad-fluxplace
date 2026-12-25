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
