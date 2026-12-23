# main parts first, partial boards

- New question `main-parts` (`questions.check_main_parts`; `floorplan`, `modules`, `ready`): 20 or more free parts and no connector on the
  board, or none of its connectors, modules and main chips held. Before, a `[placement] fixed` list with any part in it silenced the
  `fixed-parts` question, so a floorplan could run with every connector loose.
- `[placement] partial = "what is missing"` answers it for a board that is one part of a larger one.
- `[placement.region.NAME] reserved = "circuit"`: expands to `[placement.keepout."reserved.NAME"]` (`placerules.expand`), so every
  placement command, the area budget and `placement-check` honour it. Not a routing keep-out.
- `floorplan-check` / `floorplan` report `placed first` (`anchors.first`).
- Not covered: the older `place` command (it keeps locked parts only and has no question flags).
