# `fluxplace more-layers BOARD --copper N --out OUT`

More copper layers for a placed board that is too full to route: the usual next step when parts cover both sides, the outline is fixed and
the search settles with overlaps on every inner layer. Vias go through all layers, so every new signal layer brings its full room.

- New inner layers come behind the last one there is (`In9.Cu`, `In10.Cu` after `In8.Cu`): no name on the board changes its meaning.
- Say in `[stackup]` of the constraints what each layer is (`planes`, and signal beside a plane); `[preroute] plane_layers` and `signal_layers` name the same.
- The stackup kept in the board is taken out, it no longer fits. Write the new one before fabrication: `stackup-define --profile P --apply`
  where a profile with that many layers exists, else KiCad's board setup.
- Mind the hole: depth to width of the smallest via grows with the thickness; keep the board as thick as it was.

Costs money at the board house: compare with a slightly larger outline first.
