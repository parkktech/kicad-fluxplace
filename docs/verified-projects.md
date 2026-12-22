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
