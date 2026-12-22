# Project review and manufacturing

## Component qualification (0.14)

Verified projects can add a qualification object to a spec component. Declare exact
pinout, polarity, footprint, package, max_mm by axis and limits by parameter.
For example a voltage limit with min 0, max 9, unit V and factor 0.8 requires
an upper rating of at least 11.25 V. Evidence rows and alternatives carry
manufacturer, source, lifecycle, matching fields, dimensions_mm and ratings with
min, max, unit and datasheet page. These checks use structured records reviewed
against the hashed datasheets. They cannot establish facts absent from the records.

Use component_options(ref) with selection_review to rank up to ten offers across
all populated instances of the MPN. Each offers entry supplies mpn, source, as_of
(ISO date), stock, usd as quantity/price pairs and assembly_usd per line.
The ranking is advisory. Use bom-opt for cross-value consolidation proposals.

## Placement objectives (0.15)

Each [[floorplan.objective]] has kind, refs, optional nonnegative weight and
mm. Legal starts with the fewest distant support parts and pair twists compete
on total weighted penalty before the existing route predictor. The selector
logs each term and attaches placement_penalties to each result.

Use loop for a closed path or decoupling for an open path of refs or REF:pad.
Use separation for minimum courtyard spacing, access with at = [x,y] for a
connector target, repeat with a corresponding template list for relative
offsets and bend for clearance from flexboard bend rectangles. A bend overlap
also costs the square root of the overlapping area. These are preferences,
not thermal simulations or mechanical certification.

## Local repair (0.16)

The optional [repair_scope] table sets priority (ordered net names), editable
(net names allowed to change), max_added_vias and max_added_mm per repair.
KRT shortlists order declared priorities first, then nets appearing in more
gaps. Existing lock and pair exclusions still apply. The close loop checks
the scope alongside existing DRC, open, high-speed and power guards, including
after cleanup. The comparison counts native segment, arc, zone and via records,
so even a rewritten protected zone can cause a conservative refusal. This scope
applies to repair candidates, not initial whole-board routing.

## Engineering review (0.17)

Add [[engineering.screen]] entries to constraints. Each has kind and a project
limit max, except thermal_vias uses min. A missing input fails the requested check.

- drop (mV), density (A/mm²) and rise (°C) take net, amps, oz and optional layer.
  Drop sums full-current track and arc segments. Density uses minimum width.
  Rise models the entire length at minimum width between ideal heat sinks.
  Branches, pours, vias and real cooling can materially change actual results.
- impedance takes net, optional layer and target_ohm. The limit is maximum
  absolute deviation of the single-ended estimate on any segment.
- thermal_vias counts matching net and span (e.g. F.Cu-B.Cu) within rect
  [left, top, right, bottom] meeting min_drill_mm. Count alone cannot establish cooling.
- bend takes neutral_offset_mm and radius_mm. The limit is nominal strain in percent.

These screens complement existing return-path and power-flow review. They do not
replace simulation, stackup confirmation, fatigue testing or bench measurements.

## Project MCP efficiency (0.18)

Start with recent_jobs(index=0) to recover the latest eight saved outcomes.
Use component_batch(refs="U1,U2") to summarize up to 25 references in one
revision. Drill down with component_evidence or explain_finding. The session
caches parsed input records by content digest. Input checks, evidence freshness
and promotion authority remain live. session_usage returns prior call count,
errors, parse counts, hits, elapsed milliseconds and compact JSON payload bytes.
These counters exclude transport framing and are not a billable token count.
Model choice, usage limits and conversation pruning belong to the MCP client.

## Manufacturing inspection (0.19)

Each [[fab.quote]] records source, boards and whole-order USD amounts for
fabrication, assembly, parts, fees, shipping and tax. Enter zero only for a
confirmed zero. ORDER.txt groups supplied quotes by quantity then total cost.

Enable [fab.inspection] to attach a placement checklist and save inspection.json
beside a passing export. Delivery must match the board, inspection policy and
uncompressed package files. Re-export after a change. Optional previous names
a prior snapshot relative to the board. Byte comparisons include timestamps.
Use [fab.inspection.orientation.U1] with side (Top or Bottom), degrees and
source to check a corrected CPL row. [fab.inspection.stencil] takes min_paste_mm
and min_mask_expansion_mm. Pad-face checks use KiCad sizes and effective margins.
They cannot validate custom stencil window geometry, bridges or actual solder yield.

## Regression tracking (0.20)

Give each corpus manifest board a stable name and optional `family`. The
scorecard groups results by family and lists shared block templates by SHA-256.
The tier's `history.json` retains 20 single runs for one manifest path. Each
board compares failure codes against its last observation in that window.
Use separate output directories for distinct manifests and concurrent runs.
A cleared code means the latest checks no longer reported it. Verify the
underlying design before closing an issue.

Each run keeps private working directories listed in the scorecard, including
project rules and copies of replicated blocks. Remove old work directories
when their logs are no longer needed. The full tier measures the board named
by pipeline state. Optional `[rules]` entries `max_added_vias` and `max_added_mm`
bound increases from the baseline. Missing DRC and routed copper metrics,
more opens, more parity findings and DRC errors beyond the margin regress.

Use a separate `--baseline FILE` with `--update-baseline` to initialize or
advance a reference. A regression, crash, step error or input change blocks
the update. A baseline measures change and can contain known design failures.
It does not certify manufacturing readiness.

## Readiness and regressions (0.21)

A new failing review, route-ready or lint code blocks the comparison even
on an already failing board. Tool errors make a run incomplete. CAM export
can still finish without sourcing, but ORDER.txt stays NOT READY. Confirm
the per-code extended fee in USD using sourcing.cn_extended_fee, including
an explicit zero if waived. Order lines must cover the BOM population.

## Purchasing policy (0.22)

For JLCPCB projects the verified MCP uses the same allowance, minimum and
loss calculation as fab. A conflicting BOM quantity blocks selection. Other
profiles use populated count times board count. Offer ranking checks stock
at higher quantity breaks and suggests extra units only for a lower total.
With offers present, project_status summarizes an exact-MPN basket at the
cheapest eligible line prices including supplied assembly fees. Incomplete
evidence suppresses the total. This estimate excludes freight and cross-line
discounts. Confirm manufacturer and quantities before purchase.

## MCP block dependencies (0.23)

Project sessions expand relative block templates inside the project before
checking evidence. The project revision and isolated candidate now include
the templates even when omitted from inputs. Absolute paths and symlink
aliases are refused. Repeated reads reuse an expansion only while all source
hashes match. session_usage reports expanded and block_hits. A new session
can use recent_jobs to detect stale results after template edits.

## Placement forecasts (0.24)

After legality, support distance, pair twists and configured objectives,
the planner compares up to three nondominated placements. It reserves
room for lower corridor pressure and fewer crossings when those improve
on the cheapest start. A missing forecast no longer discards successful
forecasts. With none available the original cost ranking decides. The
winner records placement_forecast when the comparison ran.

## Local repair comparison (0.25)

Scoped repairs reject worsening measured skew on a still-failing pair.
Set guard_returns = true in [repair_scope] to also reject increases in
return-path warnings or failures per code and net, including after cleanup.
This reuses review's controlled nets, plane, edge and return-via thresholds.
It costs two extra board analyses per comparison and cannot establish
signal integrity. Rejected candidates leave the previous board in place.

## Engineering margins (0.26)

The file reader uses copper arc sweep for engineering lengths. Drop, loss,
rise and density accept a single oz value or an oz table keyed by copper
layer. Missing weights are unresolved. The loss screen uses a maximum in
mW and assumes the specified current traverses every selected segment.
Rise uses the smallest cross section throughout. These are conservative
series estimates without vias or a current distribution model.
bend_via_clearance measures minimum clearance in mm from via copper to
a declared bend rect, using min as the limit. No vias yields unresolved.

## Fabrication integrity (0.27)

Re-export older packages before delivery. export.json records hashes of
the board, local project and rules if present, DRC, manifest, placement,
CAM and extra formats. Delivery checks those hashes even without optional
inspection. JLCPCB sourcing documents can refresh. Each Gerber archive
entry must match its source bytes, including renamed flex drawings. Extra,
duplicate and missing entries block release. This checks local consistency,
without authenticating the origin of an externally supplied package.

## Candidate budgets and recovery (0.28)

propose_change previews the attempt count, snapshot bytes, estimated free
space after copying and blockers. Set positive integers max_attempts,
max_input_bytes or min_free_bytes in the verified manifest. The launch
lease protects the second budget check. Each job saves its recipe, input
hashes and budget. These controls cover local launches and snapshot space.

After reconnecting use recent_jobs then job_status. next_operation suggests
polling an active job, verifying a current successful review, or preparing a
fresh candidate after interruption. A broken checkpoint cannot authorize a
promotion. Retries use new isolated inputs and count against the same limit.

## Release regression coverage (0.29)

The mandatory golden suite includes seeded four-layer boards with shuffled
footprints and copper, mixed sides, rotations, placement loop scores and
voltage-drop estimates, plus 200 purchasing scenarios. The merge gate
requires a committed tracked tree. For batch releases request the slow
replay suite with GATE_REPLAY=1. Missing or skipped replay cases block that
gate. The replay harness uses the normal router locator with explicit
REPLAY_ROUTER_DIR and REPLAY_ROUTER_PY taking precedence.

## End-to-end review (0.30)

1. Use project_status for the current revision and component_batch for
   exceptions. Inspect component_options before proposing a part change.
2. Read propose_change and its budget. Launch only against that revision.
   Review job_status, compare_artifacts and verify_candidate. Promotion
   still requires operator approval. Recheck any changed inputs.
3. Use session_usage.operations to locate costly MCP calls by elapsed
   milliseconds and serialized output bytes. Unknown calls share one
   counter. No inputs or component data are logged in these counters.
4. Run corpus against an independent baseline. Incomplete references are
   rejected. The same completion check covers repeat runs and updates.
   Use separate output folders when comparing different board families.
5. Re-export the package after changes. Check ORDER.txt and the inspection
   files, then independently review the supplier's placement preview.
   No step here places an order.

The order check also matches the exact reference and LCSC number on each
purchasing line against the exported BOM. Equal row counts alone cannot
detect codes exchanged between two references.
