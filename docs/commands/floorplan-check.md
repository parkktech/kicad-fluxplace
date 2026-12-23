# `floorplan-check` - area budget before placing

Usage: `fluxplace floorplan-check BOARD --constraints C [--spec S] [--json OUT]` (compact output: `--full`, `--top N`, `-q`; full report `<board stem>.floorplan-check.txt/.json`).

For each block and each side: courtyard area (+ the escape allowance the legaliser keeps around fine-pitch
ICs and big connectors; a through-hole part counts on both sides) against the free area of the region the
block is assigned to, or of the whole side when it has none, after the outline's corners/cut-outs,
`[placement.keepout.*]`/`[[keepout]]` rectangles of that side, height-limited regions the block's known-tall
parts cannot use, and fixed parts of other blocks. FAIL `REGION_OVERFULL` above `[placement.floorplan]
max_utilisation` (0.7) and when a big part (>= 25 mm2) has no free rectangle its size in its region. Blocks:
`[placement.blocks]` (name = refs/globs), `[placement] blocks_dir = "docs/v16-blocks"` (block JSONs), spec
`block` field, or `block_refdes = true`. Regions: `[placement.region.NAME] rect, side, blocks`. Pure text,
sub-second on a 337-part board (0.5 mm grid, `cell_mm`).

## Placed first, and boards that are not complete yet

The report lists the main parts (connectors, modules, main chip): position, whether the floorplan holds them, what holds them, and the
reason from `[placement.fixed_reason."REF"]`. `RESULT: fits (...)` says so when nothing is there to build around. `--json`: `placed_first`,
`partial`, `reserved`.

A board that is drawn circuit by circuit declares what is still missing and keeps room for it:

```toml
[placement]
partial = "radio and display circuits"
[placement.region.radio]
rect = [60, 0, 100, 30]
side = "both"
reserved = "radio"          # a keep-out for every placement command; allow = ["J5"] lets named parts in
```

A reserved region is not a routing keep-out. `RESERVED_NO_RECT` (FAIL): `reserved` without a `rect`.

## The enclosure in three dimensions

With `[enclosure] inner_height_mm`, `[[enclosure.zone]]` or `[enclosure.part.REF]` declared, the check also places every part, boss, plug, cable
and service space in three dimensions. Any part can have any named envelope (`body`, `mated`, `cable`, `heatsink`, `tool`, ...), as one or several
boxes or read from a STEP file. All keys: the head of `fluxplace/envelope.py`; STEP: `fluxplace/stepbox.py`.

- `ENVELOPE_COLLISION` (FAIL): two bodies, or a body and the lid or floor, are closer than the clearance.
- `ENVELOPE_UNKNOWN` (FAIL, or WARN with `[enclosure] unknown = "WARN"`): a dimension, a required envelope or a height is missing.

Policies are off unless the project sets them: `require = ["body", "mated"]`, `cover = "connectors"`, `require_source = true`, `clearance_mm`,
`tolerance_mm`. A STEP size is exact with the `step` extra (`pip install cadquery-ocp`); without it the size is unknown unless `approximate = true`.
`anchor-check` reports the same findings for the orientation as placed; `map` stores them under `board.enclosure`.
