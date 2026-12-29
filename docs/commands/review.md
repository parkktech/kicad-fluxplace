# `review` - the design-review gate

### The design-review gate (`review`)

An outside reviewer looked at a finished board — 0 DRC at full scope, netlist
verified, sourcing graded, packaged for the fab — and found nine problems in an
afternoon. Every tool had been green, because every tool checked the board
against **itself**: schematic vs copper, netclass vs track, pad vs pin. None
checked it against the **spec**, the **datasheet** or the **environment**.
`fluxplace review` does, and `fab`/`deliver` refuse to package a board with a
FAIL in it.

| Finding | What it holds the board against |
|---|---|
| `NET_STRAIGHT_COPPER` | `[nets.X] straight_copper = ["J1:1","J2:1"]` — the net may touch **only** those pads. Caught two ESD arrays sitting on a fail-safe PTT line the spec said no component may touch. |
| `PAIR_SKEW`, `PAIR_LAYER_MISMATCH`, `PAIR_VIA_MISMATCH` | P and N of every diff pair (by name convention) must arrive together, on the same layers, through the same via count. Caught a 45 mm intra-pair mismatch on a Gigabit pair. |
| `RF_IMPEDANCE_OFF`, `RF_VIA_COUNT` | RF-named nets graded segment by segment **on the layer the copper is actually on**, against the planes that layer really sees (microstrip on the outside, asymmetric stripline inside). A 0.15 mm trace is 50 Ω on a 0.1 mm outer prepreg and ~66 Ω on the inner layer where 85 % of the net was routed. |
| `FOOTPRINT_PACKAGE_MISMATCH`, `PIN_COUNT_MISMATCH` | The distributor's package for the MPN (DigiKey `Supplier Device Package` / Mouser `Package / Case`) vs the footprint name, by package family and pin count. Caught a PowerDI5060-8 MOSFET on a SOIC-8 land pattern. |
| `PINMAP_ROLE_MISMATCH`, `PINMAP_PIN_ABSENT`, `PINMAP_UNVERIFIED` | The spec's pinmap vs the **KiCad official symbol** for the same part (`/usr/share/kicad/symbols`, prefix-matched on the MPN). Ground on the wrong pin is a FAIL; a pinmap with no library match and no `pinmap_source` is a WARN — evidence, or it is a guess. |
| `TEMP_RATING` | Operating temperature from the distributor vs `[env] temp_min_c/temp_max_c`. Caught a 0..+70 °C LAN transformer on an outdoor vehicle product. |
| `SPEC_SIZE_MISMATCH`, `SPEC_LAYER_MISMATCH`, `SPEC_COMPONENT_MISMATCH`, `SPEC_FOOTPRINT_MISMATCH` | The spec JSON vs Edge.Cuts, the copper layer count, and the component list. A spec that says 65 × 50 mm 4-layer for a 76 × 87 mm 6-layer board is a document nobody is reviewing against. |
| `HOLDUP_SHORT` | `[power."+5V"] holdup_ms / nominal_v / min_v / load_a` vs the bulk capacitance actually on the rail. 3000 µF holds 5.0→4.75 V at 1 A for 0.75 ms, not "tens of ms". |
| `TVS_MARGIN` | `[protection]` clamp voltage vs the downstream device rating (clamp from the constraints or from the distributor data). |
| `ENV_UNDEFINED` | Nobody answered the environment questions, so nothing can be derated. |

**No part without its papers.** With `[docs]` in the constraints (`datasheets =
"docs/datasheets"`, `strict = true` — the default) the gate fails a part that
has no manufacturer part number (`MPN_MISSING`), whose datasheet is not on disk
in the project (`DATASHEET_MISSING`), that uses more than two pins without a
named pinmap (`PINMAP_MISSING`), or whose pinmap names are not found on the
datasheet page it cites (`PINMAP_EVIDENCE_WEAK`). A distributor that cannot
describe the part is a FAIL too (`PART_DATA_UNAVAILABLE`). The rule exists
because a board reached an outside reviewer with an ESD array's ground on the
wrong pin — the pinmap had been typed from memory and no tool had asked for
the page it came from.

Datasheet fetching does not need a human: `datasheets` asks DigiKey, Mouser
and Nexar for the URL and downloads it with **`curl_cffi` impersonating
Chrome** (`pip install fluxplace[docs]`), which is what the manufacturer CDNs
that 403 a plain client (Amphenol, Littelfuse, onsemi, C&K, Molex, measured)
actually check. A host that is unreachable outright is reported for a browser
fetch and registered with `--adopt`.

Part data comes from the **DigiKey and Mouser APIs**, with **Nexar (Octopart)**
as the third source when both miss — its datasheets are mirrored on
`datasheet.octopart.com`, which serves plain PDFs where manufacturers'
own hosts bot-wall a script (`NEXAR_CLIENT_ID` / `NEXAR_CLIENT_SECRET`,
supply.domain). Nexar meters part lookups (10/day on the evaluation plan),
so it is consulted only after both distributors miss (same credentials as
`sourcing` and `models`), cached for 7 days beside the `mpn_map.json`. A part
the distributors cannot describe is reported as `PART_DATA_UNAVAILABLE`, never
silently passed. `--no-api` runs the offline checks alone.

```bash
PYTHONPATH=$KP python3 cli.py review --board board.kicad_pcb \
    --spec spec.json --constraints constraints.toml --json review.json
PYTHONPATH=$KP python3 cli.py fab --board board.kicad_pcb --out fab/ \
    --spec spec.json --constraints constraints.toml      # aborts on FAIL
```

Closing the findings is tool work too — `repair` and `tune` are the mechanical
fixes (`repair --pairs ETH_ --rf --remap map.json --fix-pads --text "…"`, then
`tune --prefix ETH_`), and `[review] waive = ["CODE:REGEX", …]` in the
constraints records a waiver *with the file it lives in*, so a waived finding
stays visible in review instead of disappearing.

Constraint blocks the gate reads (all optional, see `fluxplace/constraints.py`):
`[env]`, `[nets.<NET>]` (`straight_copper`, `max_vias`), `[rf]` (`target_z`,
`tolerance_pct`, `max_vias`, `nets`), `[pairs.<FAMILY>]` (`skew_mm`),
`[power."<RAIL>"]` (`holdup_ms` …), `[protection]`, `[fab]` (`blind_vias`,
`buried_vias`, `microvias`, `min_track_mm`, `min_clearance_mm`,
`min_drill_mm`, `min_annular_mm`, `min_via_dia_mm`, `min_silk_width_mm`,
`profile`), `[silk]` (see `silk.md`).

`HOLE_TO_HOLE` (FAIL, `holes.py`): edge-to-edge distance between every pair of drilled holes (vias, PTH and NPTH pads;
same pad skipped). The minimum is the `[fab] profile`'s `hole_to_hole` (profiles.py) when it names one, else the board's
`.kicad_pro` `min_hole_to_hole`; with neither the check reports `HOLE_TO_HOLE_UNDEFINED` (INFO) and guesses nothing.

`SWLOOP` (INFO) / `SWLOOP_LARGE` (WARN, or FAIL against `[placement] hot_loop_max_mm` / `sw_node_max_mm`), `swloop.py`: each switching
regulator's hot loop (input-cap rail pad, IC input pin, IC ground pin, input-cap ground pad) perimeter and area, and the switch-node
extent (largest pad-pair span on the SW net). WARN past 3 x the IC body diagonal. Works on a placed, unrouted board. The existing
`[placement.budget] switch_node` is an MST net budget graded by route-ready and is not reused.

`REF_PLANE_GAP` (WARN; FAIL with `[review] return_path = "fail"`), `RETURN_VIA_MISSING` and `EDGE_TRACE` (WARN), `returnpath.py`: for controlled nets (diff pairs, RF
nets, and `[review] return_path_nets = ["regex", ...]`): a track run with no filled plane under it on either adjacent reference layer
longer than `[review] plane_gap_mm` (1.0), where the first/last `plane_gap_mm` of a track that starts or ends on a same-net pad or via are exempt (antipad); a layer change between layers with different reference planes and no via on the reference
net within `[review] return_via_mm` (2.0); a track within `[review] edge_trace_mm` (0.5) of the outline. Reads the saved zone fills
of the board file. No findings on a board without tracks.

`review` also runs the part-entry gate (`PART_*`, [parts.md](parts.md): offline unless the review fetched distributor data; waive like any code) and the pin-group checks (`MAG_*`, `PINGRP_*`, [pin-groups.md](pin-groups.md)).
## Open connections, stale fills, pair and RF quality
- `UNROUTED` (FAIL, one per open connection: net, both pads, distance): pcbnew counts after a FRESH zone fill, cross-checked with
  `kicad-cli pcb drc` (`opengate.py`). `STALE_FILL` (FAIL): the saved fills disagree (pcbnew saved vs refilled, kicad-cli saved vs
  `--refill-zones`, DRC clearance errors against zones). Waive per net: `[review] waive = ["UNROUTED:^\\+3V3$"]` with a reason comment;
  off: `[review] open_gate = false`. `fab`, `deliver` and `pcbway` refuse while either remains (not skipped by `--no-review`).
  Every command that writes a routed board (route stage, tune) saves it with fresh fills (`opengate.refill`). What to do: `closure BOARD`.
- `PAIR_SKEW / PAIR_LAYER_MISMATCH / PAIR_VIA_MISMATCH` and `RF_IMPEDANCE_OFF / RF_WIDTH_OFF / RF_VIA_COUNT` come from the routing audit
  (`qualaudit.py`, `pairaudit.py`): one implementation. RF width: `[nets.X] width_mm`, the map's `rf_geometry`, `[rf] width_mm` (a width or
  per-layer table; tolerance `width_tol_mm` 0.02), else the impedance computed from the stackup (`target_z`, `tolerance_pct`).

## Control-pin default levels (`lint --spec S`, also in review)

Enable / reset / gate / chip-select / power-down inputs (by pin name, spec `pin_types`, or `lint --sch` symbol types):
INFO `control-pin-default` with the pull, rail and resulting level (active-low noted, one hop through a series resistor);
WARN `control-pin-floating` (only drivers can be Hi-Z at power-up: GPIO-expander/SoC GPIO outputs, connector pins),
`control-pin-intent` (level differs from `[lint.default_level] NET = "high"|"low"`), `control-pin-dnp`,
`open-drain-no-pullup`, `input-undriven`. Review codes are the upper-case forms (relevance electrical);
`[review] control_pins = false` turns them off. Name regexes: `[lint.control_pins] control|gpio|open_drain|output|active_low`;
extra rails: `[lint] rails = [...]`, `rail_regex`.

## Schematic ERC (`fluxplace/ercnet.py`)

Runs on the spec netlist when `--spec` is given (else the board's), pin names from the spec `pinmap` or the official KiCad symbol.

| code | level | meaning |
|---|---|---|
| DECAP_MISSING | WARN | IC power pin on a rail with no capacitor rail-to-ground (not for a part whose datasheet fact says `no_supply`: protection array, passive network) |
| DECAP_FAR | WARN | nearest such capacitor farther than `[lint] decap_mm` (default 5.0), pad to pad, placed board only |
| I2C_PULLUP_MISSING | WARN | SDA/SCL-named net with no resistor to a rail |
| PASSIVE_VALUE | WARN / INFO | R/C/L value does not parse to number + unit; INFO for a pull resistor outside `[erc] pull_min_ohm`..`pull_max_ohm` (1k..100k) |
| NET_NO_DRIVER | INFO | every pin is an input by official symbol pin type (needs the symbol) |

Skew precedence (one rule, `constraints.skew_limit_source`): every `skew_mm` / `skew_ps` entry (`[pairs.FAMILY]`, and
`[[rule]]` with `skew_mm` or `skew_ps`) is a rule; the best-ranked hit wins (explicit rule, then longest pair family,
regardless of unit). Only when no rule matches do `[si]` kind defaults apply. ps values need the layer delay; without it
the pair is reported `PAIR_DELAY_UNKNOWN` and not graded.
Skew limits accept `_ps` spellings (`[pairs.FAMILY] skew_ps`, `[si] default_skew_ps`, `audio_skew_ps`, `skew_ps_by_kind`);
they convert to mm by the delay of the layers the net runs on (`impedance.delay_ps_per_mm`). Pair findings print ps beside mm.
A ps limit with no known layer delay is reported as PAIR_DELAY_UNKNOWN, never converted by a guess.

`BLOCK_SCATTERED` (INFO; WARN with `[placement] use_blocks = true`): a functional block split across regions with another block's part between them, `blocks.py: check`. Details in `docs/commands/blocks.md`.

## Gerber gate (`[fab] gerber_check`)

`fab` and `deliver` re-read the exported Gerbers and drill (`gerbercheck.py`).
`gerber_check = "fail" | "warn" | "off"` (default `"warn"`):

- `fail`: any FAIL-level `GERBER_*` finding, or a check error (`GERBER_CHECK_ERROR`), exits non-zero from `fab` and `deliver`.
- `warn`: findings print in the command output (not only in MANIFEST / `gerbercheck.txt`); exit code unchanged.
- `off`: the check does not run.

Layer rules: a present but featureless copper layer is WARN (`GERBER_LAYER_EMPTY`);
featureless mask/silk is INFO; a missing copper/mask/silk file or an empty Edge.Cuts is FAIL.

## INCOMPLETE

A check that could not run or left items ungraded (codes in `review.INCOMPLETE_CODES`: `*_UNAVAILABLE`, `*_NOT_EVALUATED`,
`*_DELAY_UNKNOWN`, `POLICY_UNCHECKED`, `PINMAP_UNVERIFIED`, `RF_NO_STACKUP`, ...) makes the review say
`review: INCOMPLETE - not covered: CODE xN` and exit 1, distinct from pass and fail. Cover it with `[review] waive` (with a
reason) or `--allow-incomplete` (exit 0, line still printed). `--fail-on never` never exits 1.

## Microvias and other via structures (`[[fab.via]]`)

Declare the structures the project's fab builds (kind, layers, pad, drill, source; format: the head of `fluxplace/hdi.py`). The review then checks every
blind, buried and micro via against them: `VIA_STRUCT_UNDECLARED`, `VIA_STACKED`, `VIA_ASPECT`, `VIA_STRUCT_INCOMPLETE`. `plan-route` uses them to take
the pins of dense parts down, layer by layer. No fab's numbers are built in. Without a declaration nothing changes.

## What a report was made from

`review --json X.json` also writes `X.provenance.json`: the fluxplace revision, the KiCad version, the sha256 of every input and the seed. `parts`,
`bom-opt` and `plan-compare` hold the same record inside their JSON; `pipeline` keeps one per stage in `<workdir>/provenance.json`.

**Deal breakers.** A review ends with every FAIL in one of three groups (`fluxplace/dealbreaker.py`): THE MAKER CANNOT BUILD IT, IT WILL
NOT WORK AS DRAWN, and NOT SHOWN YET (a part, a paper or a setting without an answer). It names the makers whose limits were used, or
says that none is named.

**Worth a second look.** A matter of degree (skew, a stub, an impedance, one layer change too many) is a WARN between its target and its hard limit and
a FAIL past the limit; no option changes that. The section says for both where it is, by how much, what to watch for on the bench and what to try.
