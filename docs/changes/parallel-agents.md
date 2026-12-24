# Explicit positions first, many tries, several agents (0.30.0)

- `[lock.at]` is applied by `floorplan`, `intent --apply`, `clusters --apply`, `place --strategy routable` and `pipeline` through one function
  (`lockat.stage`). Before, `floorplan` left a named part where the input had it, also off the board.
- Bug: the small parts of a held chip were seated in the model only; the written board kept their old positions (`floorplan2.held_seats`).
- Bug: support parts in `[placement] fixed` were re-seated by `intent --apply`, `clusters --apply` and `place`.
- `floorplan --jobs N` (`placesearch.py`), `[placement] main_first` and `[placement.arrangement.NAME]` (`mainfirst.py`): `docs/commands/floorplan.md`.
- `work` (`workorders.py`): `docs/commands/work.md`; roles and briefs: `docs/AGENT-PIPELINE.md`.

Limits: `--size` tries one size after the other. `work merge` runs the legality, intent and connectivity checks, not KiCad's DRC. The automatic
cut into areas does not know current paths or switching loops: declare `[work.area.NAME]` where they matter. Checked with the test suite on
synthetic boards; the board corpus was not run.
