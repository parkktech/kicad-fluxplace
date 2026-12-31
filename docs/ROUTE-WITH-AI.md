# Router and agent in turns: getting a dense board to the end

For a board the router cannot finish in one go (thousands of parts, both sides full).  The router does the mass of the work; an agent clears
what it sticks on; the router goes on from the agent's board.  For the last few open nets of a nearly finished board use
[AI-FINISH.md](AI-FINISH.md); this page is the loop before that.

## Before the first track

Most of what stayed open on the measured board was decided here.  Settle it in this order; each line is cheap now and costs a new start later.

| decide | how | why |
|---|---|---|
| via: size, filled and capped or not | the tables of the makers you will order from; `[fab]`, `[route] via_in_pad` | a through via takes its place on **every** layer; the size sets how many pins can get down at all |
| copper layers | `density`; count signal layers apart from planes | more layers give lanes for tracks, **not** places for vias; do not buy layers for a board that lacks via places |
| planes | one ground plane beside each signal layer; areas for supplies planned with the parts | areas laid last cut pins off |
| track, clearance, grid | fix them once; the grid must suit pitch and track plus clearance | `start` goes on only on the same grid: another grid throws all earlier work away |
| outline and what holds it | write down which plugs, holes and joints must not move (`[stretch] hold`) | growth later must not break the mating board or the case |

Then place, and do not route before these hold:

1. every distance the checker grades is in the placer's input as a firm rule, with the same limit, and part sizes equal those of the board;
2. heavy supplies and power stages are seated first, near their plugs;
3. parts on the two sides do not stand back to back where both have pins that need vias; nothing foreign stands behind a ball grid;
4. small parts on the same supply stand side by side, so that two or three share one via;
5. `route-ready` has no FAIL, and `VIA_PLACE_MISSING` is as low as `via-room` can make it.  Pins left there stay open whatever the router does;
6. the densest squares are known.  Room is given there with `stretch`, not evenly round the board.

A fault of the placement that shows only in the route costs a whole round of the loop.  Write a check for it, not a repair.

## The loop

| step | who | what | leave the step when |
|---|---|---|---|
| 1 ready | tool | `route-ready BOARD`; `via-room` when pins have no place for a via (the `pipeline` does it by itself); `fanout` | no FAIL left |
| 2 route | tool | `route`, `[flow.autoroute] seconds` set; read the log lines below | the `result` line is there |
| 3 judge | agent | compare the open connections of the **`result` line** with the best run so far | better: this board is the new best; else keep the old one |
| 4 why | agent | group what is open by cause (table below) before touching copper | each group has a cause that was measured |
| 5 clear | agent | the worst places by hand, on a cut-out piece | the piece has fewer open connections, no new error |
| 6 rule | agent | a cause met again and again becomes a rule in the tool, with a test that fails without it | committed |
| 7 go on | tool | `[flow.autoroute] start = "best.kicad_pcb"`, then step 3 | 0 open, or two turns running without gain |
| 8 check | tool | areas filled, KiCad's whole check, review | no error |

Two turns without gain mean that the loop is not the cure: look for room (bigger outline, a smaller via the maker allows, more layers).
Ask the owner before changing the outline, the layers or a size a maker charges for.

## Reading a run

- **Compare `result` lines only.**  The last `repair` line is another count: it does not see all pins an area cuts off at the end.
- `settled: ... ends here` early with many conflicts: the search had no more to gain from rounds; the repair does the rest.
- `repair N: ... better` near 0 for several turns: stuck.  More seconds buy little; go to step 4.
- Go on with `start` only on the same grid and the same placement.
- Keep a copy of every best board outside the run's folder.  Change one thing per run, or the run proves nothing.

## Causes and cures

| what is open | how to see it | cure |
|---|---|---|
| pins without any place for a via before a track is laid | `via-room` counts them | `via-room`; via in pad where the holes are filled and capped; it is a fault of the placement, no router can mend it |
| pins shut in by the router's own tracks and vias | `free-pins` counts them; `window` on the pin: no free via site, no corridor | `free-pins`, then `start`; what it leaves by hand: take out the cheapest net in the way, lay the shut-in net **first**, lay the other anew |
| pins that were freed are shut in again after the next route | `free-pins` on the result finds the same pins | `keep_ways_out = true` beside `start`: their stubs and vias stay fixed during the run |
| nets with wide tracks take the room, and their capacitors and resistors stay open | the open pads of such nets are those of small parts | `[flow.autoroute.thin_branches] nets = [...]`: small parts get a thin branch, the wide track joins only the pads with the load |
| via places used up by supply pins | count vias per group of joined supply pads | `share_supply_vias`; a pin that has a via needs no second one |
| pins shut in by locked supply vias of the fan-out | take the locked copper near the pin out on a copy: it has a way then | `free_supply_vias = true` |
| supply pins cut off after the areas are laid | `repair` count lower than `result` count | bridge the area, or give the pin its via back |
| a pocket sealed by locked copper | `suggest --explore --include-locked` | re-escape, see [ROUTING-PLAYBOOK.md](ROUTING-PLAYBOOK.md) |
| the whole square is full | tracks and vias fill about 40 % of it and the open nets only pass through | send passing nets round it, or `stretch` a little there; small steps, plugs held |

## Work by hand on a large board

Every hand command fills all areas of the board it is given.  That is minutes to an hour on a large board, so never edit the whole board:

```
fluxplace cut-out BEST --at X,Y --size W,H --out piece.kicad_pcb
fluxplace window piece --at X,Y --size W,H --png p.png        look first
fluxplace probe  piece --net N --path "via x,y; B.Cu: x,y x,y"
fluxplace unlay  piece --net M --ids a,b --out p1             only what is in the way
fluxplace lay    p1 --net N --path "..." --out p2             the shut-in net first
fluxplace lay    p2 --net M --path "..." --out p3             then the one that was moved
fluxplace put-back BEST p3 --out NEXT
```

- Never past a guard: `lay`, `unlay` and `put-back` refuse an edit that makes the board worse, and say why.  Their reason is the finding.
- One writer per board.  A result that is not better is thrown away.
- Spend the hand where the router cannot see a way, not on what another turn would find.
- Write down each edit: cause, what was moved, open before and after.  The third edit of a kind is a rule (step 6).

## What has been measured, and what has not

Measured on one real board of several thousand parts and ten layers:

| change, one after another | connections open after the run, first run = 100 |
|---|---|
| first full run | 100 |
| outer layers cost more than inner ones; search starts at the shut-in pin; the repair may push for supplies; new fan-out | 73 |
| vias in filled and capped pads, nothing else changed | 65 (from 66) |
| a via place kept for every pin that must change layer | 56 (from 60) |
| rounds no longer wait for one long search | 54 |
| three times the time | 49 |
| going on from an earlier result with `start` | 38 |
| smaller via, shared supply vias, small parts moved out of via places, finer time budget (together, shares not known) | 33 |
| a price on kept places, trading open nets, a little more room (together) | 22 |
| a supply pin that has a via gets no second one, going on | below 17, run not finished |

Also seen: only about a sixth of the inner layers was in use while pins were shut in; open pins gathered where more than 90 pins stood per cm2; moving small
parts cut the pins without a via place from 2420 to 861 in one pass.  **No gain:** growing the outline evenly, preferred directions, a coarser grid, more time without a change of method.

**Not proven yet:** that hand rounds bring a board of this size to 0 open.  So far one place was cleared by hand as a trial.  Results by turn belong in this
section when there are any, the bad ones too.
