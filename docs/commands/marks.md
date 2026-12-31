# `marks` - alignment marks for the machine that places the parts

```
fluxplace marks BOARD --constraints C --out O
fluxplace marks BOARD --check
```
A side with soldered chips needs three alignment marks (fiducials), far apart and not on one line: the placing machine takes the place, the angle
and the stretch of the board from them.  A mark is a round bare pad in a larger opening of the solder mask with nothing else in the opening.  No net
asks for them and no rule of KiCad misses them, so they are easily forgotten.

The command sets what is missing, on each side for itself: of the free places nearest to the corners of the board it takes the three that span the
most.  Marks that are there (`FID1` or a footprint named `Fiducial...`) count.  A mark stands clear of parts, pads, tracks, vias, holes, print and the
keep-outs of the constraints, comes locked, and carries a small area that keeps tracks, vias and poured copper out of its opening.  It is a part
of the board only: not in the parts list, not in the position file, no difference to the schematic.

The `pipeline` takes the step by itself before the fanout; `route-ready` warns with `ALIGNMENT_MARKS_MISSING` when a side has none.  Set them before the
route: afterwards there is often no free round place left.

```toml
[marks]
auto = true              # false: the pipeline sets none
copper_mm = 1.0          # the pad
mask_mm = 2.0            # the opening round it
edge_mm = 5.0            # from the board edge to the middle of a mark; ask the assembler when it has to be less
local = ["U1"]           # two more at opposite corners of these parts (fine pitch, ball grids)
```
Exit 0 with all marks there, 1 when a side or a named part has no room for them.  Writes `O` and `O.marks.json`.
