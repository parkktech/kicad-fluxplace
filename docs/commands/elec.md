# Electrical checks (datasheet facts vs the spec netlist)

Run in `review` and in `parts` / the parts-first stage, from the spec alone. Facts: [parts-fact](parts-fact.md). Codes: `SUPPLY_RANGE` (rail outside the part's recommended supply range, FAIL), `SOURCE_OVERLOAD` (sum of loads over the source limit FAIL, within 10 % WARN), `CONTACT_CURRENT` (pins x per-contact rating below the rail current, FAIL), `FUSE_SIZING` (`[fuse]` rating vs input current at the stated minimum voltage and temperature rerate, FAIL/WARN), `PIN_STRAP` (configuration pin straight on a rail/ground against its pin rule; a documented same-net mode is INFO), `CAP_VOLTAGE_MARGIN` (rating under the rail max or surge FAIL, under `[elec] cap_margin` WARN). `PORT_DC_TOLERANCE` (a part on a port net conducts or is over its limit at the port's DC voltage FAIL, missing fact WARN, margins INFO), `ISOLATION_FIT` (non-isolated bus transceiver with the ground offset over its common-mode range FAIL; isolation on a shared ground INFO). Anything without data is one `ELEC_NOT_EVALUATED` INFO naming it, never a pass.

Constraints: `[power."NET"] nominal_v min_v max_v surge_v source source_a load_extra_ma input_eff`; `[fuse] rating_a v_min also_v continuous_pct rerate extra_w`; `[elec] cap_margin source_warn_pct`; `[nets.NAME] role = "signal"` removes a sense/reference net from `POWER_CURRENT_UNKNOWN`.

Power budget (`fluxplace/powerbudget.py`, shown by `ready` as the "power plan" line and `power-plan.json`): `[[dcdrop]]` also takes `from` / `to` / `temp_c` / `to_a = {REF = amps}`; `[route] power_crowding` (1.25) and `[env] temp_max_c` set the reach (`L_max = (R_allow - R_vias) x W / (Rsq(T_hot) x 1.15 x crowding)`); `[power.NET] support = {REF = "IC.PAD"}` names the pin a rail-only support part serves. Facts `decap_mm` / `bulk_mm` replace the default support limits.

Changed: a `[[dcdrop]]` row on a ground net (`net = "GND"`, `from` = a part, `current_a`, for a short case `peak_a` with `peak_s`) also declares
the current that returns through the pads of that part (and of `to`, where it is one part). The supply plan (`fluxplace/supplyplan.py`) stands
the barrels this current asks beside those pads, down to the ground planes, and measures them like a supply; before, such a row gave a voltage
drop budget only. `current_a = 0` says the current leaves through other pins and asks no barrel. The plan's report names every such row:
`current GND: U2 returns 12 A through its pads: its [[dcdrop]] row on GND sizes barrels to the ground planes, less what the plated holes
of its own pads carry`. A plated hole in such a pad counts as one barrel of its own drill (0.3 mm: 0.8 A), not as a free way to every
plane. A row on a ground with a negative `current_a`, or without a part in `from`, is not read as a return and the report warns.

## Ports and isolation ([KNOWLEDGE.md](../KNOWLEDGE.md) lessons 1-3)

```toml
[ports]
connectors = ["J1", "J2*"]   # connectors foreign equipment plugs into (refs, globs); none = PORT_DC_TOLERANCE not evaluated
dc_min_v = 12                # DC every pin must stand. Default: [env] transient auto-12v -> 12, auto-24v -> 24 (the nominal system voltage); else not evaluated
low_v = 0                    # lowest pin voltage vs board ground; negative = swings below ground; unset = unknown (unidirectional clamps WARN)
ac_nets = ["^LINE_"]         # AC nets by regex (audio-named pairs are AC already)
[ports.J2]                   # per-connector dc_min_v / low_v
dc_min_v = 24

[env]
ground_offset_v = 2          # worst ground difference to the far bus nodes (same battery + chassis: ~2 V transient; separate supplies: tens of V)
same_ground = true           # one supply and one ground reference for the product and every bus node
[elec]
iso_margin = 2               # "well inside": offset x this <= common-mode range
```

`PORT_DC_TOLERANCE` walks each port net (ground and declared `[power]` rails excluded), the nets behind a ferrite / inductor, and one resistor further. Behind a resistor with a resistor leg to ground the node voltage is the divider's (FAIL when over a limit); with no leg the pin clamps and the current through the resistor is graded against the fact `clamp_ma` (absolute maximum pin current): over it FAIL, over `[ports] clamp_derate` (0.1) of it WARN, else INFO; without the fact WARN. A clamp to ground behind the resistor may conduct for good when its facts `vbr_min_v`, `vbr_max_v` and `clamp_w` (steady power rating as printed) are stated: current through all resistors that feed the net together, heat over `clamp_w` FAIL, over `clamp_derate` of it WARN, and the other parts on that net are graded at 1.1 x `vbr_max_v` (temperature). A clamp directly on the port gets no such allowance. Parts are classed by reference: C, D/TVS (only with a pin on ground or a rail: a series diode is not a clamp), U/IC/Q; relays, transformers and other connectors are not graded.
Facts: `vrwm_v`, `vbr_min_v`, `vbr_max_v`, `clamp_w`, `vz_v`, `bidirectional`, `clamp_ma`, `abs_max_in_v` (number or `{pin: V, "all": V}`; a limit stated against a rail, e.g. AVDD + 0.3, is stored as the number with `"derived": true`), `v_rated`; `cm_range_v` (+-V), `isolated`. A part is a bus transceiver when it has `cm_range_v` or CANH/CANL pin names.
