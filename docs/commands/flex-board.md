# `flex-board`

`fluxplace flex-board --sch ROOT.kicad_sch --constraints C.toml --out B.kicad_pcb` draws a flex board: outline with tails, stiffeners,
bend areas (rule areas: no vias, pads or parts), cut lines on the silkscreen, pours and the first position of every part. Parts and nets
come from the schematic. All numbers are sheet millimetres in `[flexboard]`; keys: head of `fluxplace/flexboard.py`.

It stops, and writes nothing, when a part has no position, a position has no part, a footprint is missing, or a bend lies under a
stiffener. `fit-sheet --constraints` shifts every `[flexboard]` coordinate with the board. `origin` at 0,0 counts as not set in KiCad: run `flex-board` once more after the shift
if the board file has to carry it (drill, pos and 3D exports measured from it).

Stiffeners: one `layer` per material and side. `fill = true` draws the area the fabs ask for (filled polygon) instead of a line;
`openings_of = ["J1"]` cuts out the circles that these footprints draw on the same layer (contacts that must stay open).

A family of boards that share a section (ring sizes, cable lengths): route one member, then give the others `[flexboard.copper]` with
`from` = that finished board and `skip` = the nets that differ. Its tracks and vias come over locked, measured from both origins; the
router lays only the skipped nets. It refuses when a part of a copied net stands elsewhere.

Next: `route-ready`, then `pipeline` (`[flow.negotiate]` for dense 2-layer boards), `silk`, `review`.
