# `parts-fact`

### Record datasheet-verified electrical facts — `fluxplace parts-fact MPN key=value ... --source FILE.pdf#pN [--datasheets D] [--force]`

Writes facts into the part's entry in `<datasheets>/datasheets.json` (`"facts": {key: {value, source}}`). The cited file must exist, the page is read, and a number that is not on that page is refused (`--force` overrides). A fact with no source is ignored by every check. The checks read them in `review` and in the parts stage (before placement): [elec](elec.md).

Keys: `vrwm_v` `vbr_min_v` `vbr_max_v` `clamp_w` `vz_v` `bidirectional` `clamp_ma` `abs_max_in_v` (number or `{pin: V}`) `cm_range_v` `isolated` (ports and isolation: [elec](elec.md)), `vin_min` `vin_max` `supply_pins` (JSON list) `i_max_ma` (number or `{pin: mA}`) `i_out_max_a` `contact_a` `v_rated` `pin_rules` `decap_mm` `bulk_mm` (mm: the datasheet's largest pad-to-pin distance of a bypass / bulk capacitor; number or `{pin: mm}`, class REQ; a figure the datasheet only words as "as close as possible" is stored with the default number and the page cited).

```
fluxplace parts-fact TPS2051CDBVR vin_min=4.5 vin_max=5.5 supply_pins='["IN"]' --source TPS2051CDBVR.pdf#p5
```
