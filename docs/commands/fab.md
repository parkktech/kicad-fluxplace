# fab

Run `fluxplace fab --board design.kicad_pcb --constraints design.toml --out build`.
Inspect ORDER.txt first. READY covers the recorded review, DRC, package inventory and
selected sourcing checks. It does not include a supplier quote or authorize purchasing.
On an early refusal the report identifies the blocker. Existing CAM files may be stale.
A skipped review cannot yield READY. See [delivery](deliver.md) and [pricing](sourcing.md).

The manifest records copper layers and the selected fab profile. Gerbers, Excellon
and placement coordinates use the absolute board origin even when the drill/place
origin is offset. Negative positions produce a warning. Check the viewer before use.
The JLCPCB folder includes CAM, BOM, CPL, supply notes and VIEWER.txt listing
footprints and refs without rotation rules. The assembly BOM excludes DNP, hand-fitted
and excluded components. The package checks refs, duplicates and footprint names.
A qualified library name must match in full. An unqualified name must match exactly.

## Local corrections

```toml
[[jlcpcb.fix]]
footprint = "Example_Package"
rotation = 90
dx = 0.2
dy = -0.1
```

Each exact KiCad package name overrides the pinned table. Offsets are mm in the
part frame, rotated by the original placement angle. Table offsets stay in board
coordinates. The existing bottom rotation conversion applies after the correction.

## Flex drawings

```toml
[flexboard]
layers = { "User.1" = "Stiffener.B", "User.2" = "Bend.Areas" }

[[flexboard.stiffener]]
rect = [1, 1, 4, 4]
material = "PI"
side = "bottom"
thickness = 0.2

[[flexboard.bend]]
rect = [5, 1, 6, 4]
```

Use the actual project geometry and approved thickness in mm. Set layer on each entry
to override User.1 for stiffeners or User.2 for bends. Declare custom layer titles
in flexboard.layers. Only the declared flex drawings supplement the JLCPCB CAM set.
Missing or ambiguous plots block delivery. Without material, side and thickness the
source drawing is preserved for inspection and the order remains NOT READY.
PI, FR4 and steel use pit/pib, fr4t/fr4b and gpt/gpb respectively, followed by
an underscore and thickness. Check the [JLCPCB stiffener guide](https://jlcpcb.com/help/article/fpc-stiffener-emi-guide)
for permitted options. Bend plots retain their descriptive layer name.
