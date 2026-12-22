# Candidate projects

Start with `python3 -m fluxplace.mcp_server --project project.json`.
The operator owns the manifest and approval files. This mode replaces the raw CLI bridge,
including when the environment enables all tools. Use a trusted local checkout and limit
filesystem access separately. The process does not sandbox external routers.

```json
{
  "id": "prototype",
  "stage": "layout",
  "board": "board.kicad_pcb",
  "schematic": "circuit.kicad_sch",
  "spec": "spec.json",
  "constraints": "intent.toml",
  "components": "evidence.json",
  "inputs": ["sheet.kicad_sch", "datasheets/device.pdf", "lib.pretty/device.kicad_mod"],
  "allow_apply": false
}
```

List every dependency under the manifest directory, including sub-sheets, evidence files,
symbols and footprints. The board project, local design rules and footprint table are
included automatically. Use project-relative libraries. Keep the schematic and PCB
in the same directory if library tables use KIPRJMOD. Supply the complete expanded spec.

The evidence file contains a parts array. Each reference needs ref, mpn, footprint,
rating_source and datasheet (file relative to the root, sha256, pages, pin_check_by,
land_check_by). Each checks entry needs a page and a verdict of "within" or
"within (alternative row)". Explicit exemptions begin with "exempt:" and state the reason.
Unresolved sheets go in sheets_without_spec. Reviewers remain responsible for the
accuracy and applicability of the underlying calculations.

1. Read project_status and inspect component_evidence by ref or explain_finding by index.
2. Read propose_change and pass its revision to run_candidate. Only layout is enabled.
   The constructive pipeline runs from ready through review in a fresh directory.
   Use job_status or cancel_job with its job ID. Keep the job ID across restarts. The POSIX worker holds an exclusive board lease
   and writes an atomic exit record. A restarted session can inspect a completed job,
   but must verify it again before promotion. Missing exit evidence means interrupted
   or unconfirmed while a writer holds the lease. Only the initiating session can
   signal its child. An interrupted job requires a new candidate run.
3. Run compare_artifacts and verify_candidate. Verification runs KiCad with refill and
   schematic parity. Any warning, ignored check, open or parity difference blocks promotion.
   Review the actual placement and route, fabrication requirements and engineering budgets.
4. For promotion, the operator must have set allow_apply to true at session start.
   Write approval.json in the job directory with approved_by, revision and candidate
   (the two hashes returned by verification). Call apply_candidate with the job ID.
   A matching approval is an operator assertion under local file permissions, not a digital signature.
   Close the editor first. The original PCB is saved as original.kicad_pcb in the job folder.
   Only the board is promoted. Recheck project settings and regenerate manufacturing data separately.

## Change and release review

Use project_changes with job and index 0, following next until null. The comparison
uses the job's recorded input hashes and snapshots. It works even after a part
swap makes the job stale. The affected checks are conservative hints. The full
revision check still applies. Requirements in the spec may be keyed by ID or
listed with id and sheet. Older jobs without input hashes need a fresh baseline.

These optional manifest fields enable stricter gates. Omit fields independently
when migrating an existing project.

```json
{
  "max_attempts": 3,
  "selection_review": {"limits":["voltage"], "quantity":10, "max_age_days":7},
  "placement_review": {
    "editable":["R1","C1","R2","C2"],
    "repeat_groups":[[["R1","C1"],["R2","C2"]]],
    "mates":[{
      "board":"peer.kicad_pcb",
      "local":{"ref":"J1","side":"F.Cu","at":[10,20,0],"pins":{"1":"TX"}},
      "peer":{"ref":"J2","side":"B.Cu","at":[30,40,180],"pins":{"1":"RX"}}
    }]
  },
  "build_review":{"seed":7}
}
```

Selection requires matching package fields on the spec and evidence row and an
MPN property on the PCB. Supply checks with parameter, page and verdict within
for temperature and each named limit. Record stock with mpn, source, quantity and
as_of (UTC calendar date YYYY-MM-DD). Provide alternatives with mpn, package and
source or a no_alternative_reason. Alternatives require separate qualification.

Track each peer board in inputs. Define mating endpoints in their own local board
coordinates in mm and degrees, with complete pin-to-net maps. The verifier checks
the operator's geometry contract, without simulating fit. Repeat groups list
corresponding parts in order and require identical translated layouts. Use the
existing placement replicate templates to generate them. Editable limits moves
to named references. Locked features retain their independent protection.

max_attempts counts launched jobs per revision including interrupted attempts.
Keep job directories for the lifetime of the revision. For build_review, place
review.json in the job directory before verification. Supply revision, toolchain,
recipe and two objects named baseline and candidate. Each contains board (SHA256),
seed, metrics, and three artifact descriptors named measurements, bom and positions.
Each descriptor has file (relative to the job) and sha256. Use the same recipe,
toolchain and seed for both runs. Verification measures opens, DRC findings, planar track length (including arcs)
and via counts from both boards. For new jobs the worker also records elapsed
pipeline seconds. The routing field of verify_candidate exposes those values
even when review.json is absent. Omit these measured keys from the supplied
metrics or supply matching values. Any discrepancy blocks approval. Provide
the baseline pipeline time from a comparable run. The review fingerprint binds
the automatic results to the board hashes and the operator report.
The comparison cannot confirm the router actually used the specified seed.

Metrics are opens, drc, return_path_breaks, peak_temp_c, drop_mv, pair_skew_ps,
stub_mm, vias, length_mm and runtime_s. Missing or increased values block approval,
as do nonzero opens or drc. Never substitute zero for an unknown. Document any BOM
or position file change with assembly_explanation in review.json. Inspect the files
before approval. Copy build_review.review into the approval file's review field.
Application rechecks the report and artifact hashes. This is a board promotion
gate only. It does not order parts or authorize fabrication.
