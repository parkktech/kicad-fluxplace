# One-shot ledger

Outcome codes: FAIL (command did not do its job), BYPASS (a hand script did the job instead).

| date | what | symptom | cause | fix | result |
|---|---|---|---|---|---|
| 2026-11-20 | review power check | POWER_WIDTH FAIL on a rail fed by a pour | the check measured the narrowest track and ignored the parallel pour | branch current per segment; a neck-down inside the drop budget is a WARN | 4 FAIL -> 0 |
| 2026-11-21 | pairs stage | PAIR_SKEW FAIL on a short pair | serpentine room not reserved | reserve the tuning area before fan-out | skew 0.9 -> 0.1 mm |
| 2026-11-22 | route close | open net beside a fine-pitch pad | a through via sealed the pocket | rip the neighbour and re-lay it on another layer | 1 open -> 0 |

## Notes

- Width rules: a track that carries power current is sized from the current, the copper weight and the allowed temperature rise, never from the signal default.
