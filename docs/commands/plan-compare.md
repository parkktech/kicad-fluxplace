# `plan-compare` - two plan verdicts side by side

```
fluxplace plan-compare MAP_A MAP_B
```
Both maps must come from `plan-route` (or `place --objective plan`). Prints PLAN_SCORE, result, mode, every score component and
every finding count for A and B with the delta, which is better, and how many findings are only in A / only in B / shared.

## `plan-compare CASES.toml`: one netlist in several cases

Judges one netlist in several body, process or stackup cases and ranks the feasible ones. The file names its own gates, required documents,
deductions, measures and ranking order; nothing is demanded that it does not ask for. Format: the head of `fluxplace/casecompare.py`.
Writes `<cases>.compare.json` and `.md` without clock times, so identical inputs give identical files, and lists under `reopened` every check whose
inputs changed since the previous file. Exit 1 when a case is unknown or missing, or nothing is ranked.
