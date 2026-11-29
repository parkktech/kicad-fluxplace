# Architecture

## Overview (original README intro)

**Signal-flow-aware component placement for KiCad.** Reads a board's *communication graph* —
who talks to whom, with power/ground excluded so they don't tie everything together — and
re-places components so routing falls out as a tree instead of a tangle. The objective is
**weighted wirelength** (HPWL): connected parts pull tight, decoupling caps collapse onto
their IC's power pins, buses line up — an organized, dense, autoroutable board.

Runs two ways from one pcbnew-free core:
- **In the PCB editor** — Tools → External Plugins → *fluxplace*
- **Headless CLI** — for scripting, CI, or an agent

> Built and proven on the RAZOR-01 CM5 carrier (178 parts): topology-blind placement →
> fluxplace cut weighted wirelength ~50% and shrank board area ~28%, with the CM5 module
> kept clear and every subsystem in its own zone.

## Architecture

```
fluxplace/
  graph.py       communication graph: power/signal split, passive collapse, net weighting
  topology.py    hub, forks, branches, lint (floating parts)
  placement.py   strategies (radial/flux/pack), rotation, legalization, HPWL, compaction
  kicad_io.py    the ONLY pcbnew-dependent module: read parts+nets+pads, write positions
  report.py      gather() + plan_markdown()
  audit.py       DRC scope, netlist read-back, stackup/impedance verifiability
  deps.py        the dependency registry both front ends preflight against
  mcp_server.py  MCP tools, derived from the CLI parser
plugins/         KiCad Action Plugin (GUI entry)
cli.py           headless entry
```

The core is pcbnew-free and unit-testable; swapping `kicad_io` would retarget another EDA tool.

## Knowledge base for the AI decision points (`knowledge.py`)

Every place where a model (or an agent reading a packet) decides is shown what earlier runs already learned, and the record of
the decision names the lessons it was shown.

**Sources** (markdown, read-only, a missing file is skipped): fluxplace's `docs/KNOWLEDGE.md`, `SOURCING-KNOWLEDGE.md`,
`ONE-SHOT-LEDGER.md`, `LIMITS.md`, `ROUTING-PLAYBOOK.md`; the project's `[ai] knowledge = ["docs/DECISIONS.md", ...]`
(relative to the nearest folder above the constraints file that has the path); `FLUXPLACE_KNOWLEDGE=path:path`.
An entry is one table row, one bullet or one paragraph: id `<FILE STEM>:<row id>` (`DECISIONS:D71da`) or `<FILE STEM>:L<line>`,
source file:line, title, text, date, and the finding codes, MPNs, refs and net-like names found in the text. The index is
cached per file by mtime and size.

**Retrieval** `knowledge.relevant({code, refs, mpns, nets, stage, text}, k, budget)`: tiers, compared in order - shared finding
code > shared MPN > shared ref / net > stage word > keyword overlap (BM25; a keyword-only hit under 4.0 is dropped) > newer
date. No network, no embeddings. `[ai] knowledge_k` (3; 0 = off) entries inside `[ai] knowledge_tokens` (300), each cut to the
table cells / sentences that share most terms with the query (<= 240 chars).

**Hooks** (the block is `Knowledge (...)` + `- [id] file:line date: text`):

| decision point | where | query |
|---|---|---|
| every flow question: `questions.Session.ask`, owner packets (`pipeline`), closure re-lay, kickoff stamp, live gate | `decider.decide` / `ask` | codes, refs, MPNs found in the question and its evidence |
| review AI waiver | `review.ai_waive` | the finding's code, refs, their MPNs |
| part substitution (drop-in) | `partsgate` -> `decider.ask` | the proposal's refs and MPN, stage sourcing |
| close `ai` rung | `gaps._r_ai` puts `knowledge` in `<sid>.packet.json` (dropped when the packet would pass 4096 bytes); `decider.act` adds the block to its prompt | gap kind, class, nets, stage close |
| limit research | `limits.research` | rule, interface, context |
| people and agents | `review` prints `  knowledge CODE: ...` (<= 3 lines) under the report for each new FAIL code (kept by the compact output, not by `--quiet`); `doctor` does the same per missing requirement | code, refs, MPNs |

**Audit trail**: every row of `decisions.jsonl` written by these paths has `knowledge: [ids]`, the entries its prompt showed
(a cached decision keeps the ids of the original call). The ids are advice, not part of the question hash: a new ledger row never
invalidates a recorded decision.

**Learning** (`knowledge.learn`, `[ai] learn = "off"` disables): a decision that changed an outcome appends ONE candidate row
(date, kind, rule, evidence, source run, key; de-duplicated by key) to `docs/KNOWLEDGE-INBOX.md`: a reasoned decider choice off
the default, an applied AI waiver, a committed `ai` rung repair, a limit re-grade FAIL->WARN, a `versions accept` that lowered
shorts / opens / errors, a `versions reject`. The inbox is not a source. **Promotion** is a review step by the lead / Fable:
check the evidence, rewrite the row as a general, board-agnostic rule in `KNOWLEDGE.md` (a tool gap goes to
`ONE-SHOT-LEDGER.md`), delete the inbox row, commit. Nothing writes `KNOWLEDGE.md` automatically.
Limits: nets in prose are recognised only by shape (`/x`, `+3V3`, `*_P`/`*_N`); a ref such as `U4` matches the same ref of
another board in a shared ledger (the MPN tier outranks it).
