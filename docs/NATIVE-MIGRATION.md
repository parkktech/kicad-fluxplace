# Moving slow steps to native code

Measured from the local call logs on 2026-12-24 (about 175 h of commands, several projects).

| step today | logged | native replacement | state |
|---|---|---|---|
| `pipeline` (external router, a KiCad check per round) | 101 h | `autoroute` + native rule check in the loop | router in use, opt-in; rule check in work |
| `floorplan`, `place` | 29 h | `fastplace` + tournament | opt-in; tournament in work |
| `pairs`, `fanout` | 19 h | `autoroute` limited to chosen nets | whole board only so far |
| `repair-region`, `hand-repair`, `finish`, `open-nets`, `lay`, `window`, `shove` | 11 h | `autoroute` with existing copper locked | not started |
| `review`, `suggest`, `tune` | 11 h | native electrical and fabrication checks | in work |
| board loading in every command | part of all | one shared native board reader | with the rule check |

Stays as it is: schematic, parts and datasheet steps (network, KiCad), the final KiCad check, fabrication output.

A step is retired only when the native one is at least as good on the same boards, judged by KiCad's own check, and never
because it is faster. Until then it is opt-in through the constraints file, and the old step stays the fallback.
