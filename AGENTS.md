# fluxplace for AI agents (read this)

## Rule 1: the flow builds the board
Start: `fluxplace versions start-context`. Never script placement, copper or checks, never call a router yourself (job table:
`docs/INSTALL.md`). No command: stop, tell the person. Boards changed outside: exit 3; only the person adopts.

## Output rules
- Commands print a verdict line, counts, worst 10 (`--top N`) and the report path
  (`<board stem>.<cmd>.txt/.json`). `--full` = all, `-q` = verdict line.
- Exit: 0 ok, 1 FAIL; `route-wait` 2 timeout, 3 no status. Other commands: 3 = open questions
  (`<board>.questions.json`): relay to the user, wait; never answer them, never `--assume-defaults` for deliverables.
- `help-brief CMD`: 15 lines.
- No time-box on whole-board routing.
- Never overwrite the input board (`--out`). One agent per workdir.

## Commands by task
| task | command | flags that matter |
|---|---|---|
| whole flow | `pipeline BOARD --workdir W` | `--constraints --spec --from/--to --status --route-budget` |
| board map | `map BOARD` | `--constraints --show SEC --ref/--net/--group --render` |
| can it route? | `plan-route BOARD` | `plan-compare`, `plan-options` |
| room, blocks, escapes, intent | `density`, `modules`, `fanout`, `pairs`, `floorplan`, `intent` | FLOW.md, INTENT.md |
| ready to route | `route-ready BOARD` | `--waive CODE:REGEX --all` (+PLAN_*) |
| area budget | `floorplan-check BOARD` | `--constraints --spec` |
| silk | `silk BOARD` | `--fix --out O` |
| templates | `templates BOARD` | `--constraints --spec --out O` |
| rotate connectors | `anchor-check BOARD` | `--apply --out OUT` |
| IC supports | `clusters BOARD` | `--apply --out OUT` |
| place | `place --board B --strategy routable --out O` | `--constraints --spec --objective plan` |
| why not routed | `route-diagnose BOARD` | `--log --nets a,b --constraints --spec` |
| dense 2-layer board, routers leave opens | `[flow.negotiate] enable = true` in the constraints | route + close stage; keys: head of `fluxplace/negotiate.py` |
| last open nets | `open-nets window probe lay shove session` | `docs/AI-FINISH.md` |
| wait for a router | `route-wait STATUS`, `route-status` | `--timeout S --until done\|stall` |
| review | `--no-sourcing review --board B` | `--spec --no-api --waive --fail-on` |
| tuning | `tune --board B --out O` | `--constraints` |
| part count | `bom-opt --spec S` | `--constraints` |
| docs/sourcing | `spec-check`, `sourcing`, `datasheets` | `--no-api` offline |
| gates | `ready`, `parts`, `fp-check`, `closure`, `part-diff` | docs |
| fab package | `fab`, `deliver`, `pcbway` | after `review` |
| toolchain | `doctor`, `doctor --context` | |
| which board, resume | `versions status` | `step accept reject new` |

`--constraints` TOML, `--spec` JSON. Global flags (`--no-sourcing`, `--full`, `-q`, `--top`) precede the subcommand.

## Pipeline
`docs/AGENT-PIPELINE.md`: one subagent per stage, with stop conditions.
Stages: floorplan-check, anchor-check, place (`--objective plan`), route-ready (gate), route, tune, review.
`--flow constructive`: modules, floorplan, fanout (gate), pairs, route. Hand off `W/state.json` (<2 KB) + the stage command.

## MCP
Tools: `fluxplace_<cmd>`; `fluxplace_run` runs any other.
