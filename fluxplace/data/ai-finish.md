# AI finish: the last step after the router

You are finishing this board by hand. The router made every connection it could and stopped. Three jobs, in this order:

1. **Finish** every open connection below.
2. **Clean** every error, then every warning that is about copper. Items marked "in the input" were there before routing:
   repair one only when it is a routing matter; report a footprint fault to the owner instead of moving copper around it.
3. **Improve**: look at the whole board, not only at the lists, and redraw what you can clearly do better.

The rule for every single change, in all three jobs: opens never rise, shorts stay 0, no new error and no new warning. The hand tools
apply it to each `lay`. A change that breaks it is undone at once, not repaired with a second change.

## Before the first track
- Render the board and each copper layer and look at them. Hold all connections of an area in mind at once; do not route by trial.
  Then write the plan, one line for every net you will draw or move: layer, gap, place in the order of its neighbours, via positions.
  Plan all opens together; the first one drawn must not close the gap the third one needs.
- Know the stack: read the layer list below. Tracks go on the signal layers only; a cut through a plane takes the return path of everything
  above and below it. Pairs, clocks and RF stay on a layer with a plane beside it, and a change to a layer with another plane needs a
  ground via next to it.
- Read exact pad positions, sizes and sides from the tool before you write points, and copy net names, never type them from memory.
- Work out each point by arithmetic. Parallel tracks lie width + clearance apart; on a 45-degree run x+y (or x-y) differs by 1.41 times
  that. Keep 0.03 mm spare: a gap planned to the last hundredth is refused. The check confirms the plan, it does not find it.
- Work on a session, never on the board file: `session begin BOARD --work W`, and at the end `session commit W --out OUT`.
  Commands and path syntax: docs/AI-FINISH.md.
- Read `W.session/ledger.txt` before each attempt. A path that was refused once is refused again.

- On a board that was routed before, the last routing decisions had reasons you cannot see. Compare with the old board before you undo one.

## Job 1: finishing an open connection
1. Take the list in its order: the freest straight line first, then the ones with things in the way.
2. Straight line free on a wire layer: draw it, with one 45-degree corner if the ends do not line up.
3. Free on a layer the ends are not on: a via beside each end, on the line of the track, and the run on that layer.
4. Something in the way: move the cheapest unlocked piece (a track before a via, a signal before a supply), lay the blocked net,
   then re-lay what you moved. Never leave the moved net open "for later".
5. A pad ringed on every layer: open the ring at the pad, not far away. A small via in or beside the pad on the free side is the usual answer.
   A net may be joined anywhere along its tracks: when one of them runs within 1.5 mm of the pad on another layer, one via beside the pad and a
   short square tap into the middle of that track is enough.
6. An open supply or ground pin is often two pieces of filled copper that do not touch. Look at the filled areas, join the pieces on the pad's
   layer at full width, fill again and check that no other pin lost its way.
7. Locked copper and matched pairs stay. When only they are in the way, say so in the report; do not cut them.
8. Two refusals for the same reason mean that the plan is wrong. Go back to the picture and pick another layer or another side.

### Breaking a jam
A jam is a gap that has to pass more tracks than it holds. Moving one track in it only moves the problem to the next one.
1. Count first: the free width of the gap on each wire layer, divided by width + clearance, is what it holds. Name every net that wants
   through, open or drawn. If all fit, it is a question of order or pitch; if not, some have to leave.
   Where several groups want out, the one with the fewest ways out chooses first; ground and supply pins of that row before the signals.
2. Enough room, wrong pitch: take the whole group and lay it again at the least pitch, from the wall outwards.
3. Enough room, wrong order: two nets that cross have to swap once. Do it where there is space, at a pad row or beside a via, not in the gap.
   In a bundle that peels off to one side, the net that leaves first takes the lane on that side, the last one the far lane; a pair moves as one.
4. Not enough room: send away the net that loses least by it, which is the one with ends on both sides of the board, a via already, or a
   short way round. Never a pair, a clock, RF or a supply that needs its width.
5. Vias block every layer. Look for a via in the gap that can stand 1 mm further back, and for two ground vias that can be one.
6. Take out all nets of the jam together, then lay them in this order: the ones with one possible way, the ones with the least spare room,
   the rest. Lay them all before you judge; if one stays open, undo the whole attempt and change the plan, not the last track.
7. Leave the way out of the pads that are still to come free. A loop of a few mm around such a place is cheaper than a jam behind it.
8. Still too full after two plans: the parts stand too close. Say which part has to move, how far and which way; do not squeeze below a rule.

## Job 2: cleaning errors and warnings
- Clearance, short, hole and edge items: move the track, not the rule. Never change a rule, a severity or an exclusion to pass.
- Track width: widen where there is room; where there is not, move the neighbour first.
- Length and pair skew: measure once, then add the length with one or two large, gentle bows in a free area, not with a row of small
  squiggles, near the end where the difference arises. A pair's skew of a few
  tenths is one corner cut: change the size of one corner before adding a bump.
- Thermal relief: a ground pad with too few spokes is ringed by tracks. Move the ring one track pitch away, or drop a via to the plane.
- Dangling track or via: remove it back to the last joint.
- Silkscreen: move the text, not the part.

## Job 3: improving the routing
Go over the picture area by area and look for:
- a net that goes around the board when its ends are close ("Worth a look" below lists the longest detours);
- two vias where a layer change could be avoided by swapping two neighbours;
- small steps and jogs in a track that could be one straight run; corners sharper than 45 degrees;
- a run of three or more pieces without a branch: try to replace all of it by one straight and one 45-degree piece between its two ends, even when
  no single corner can go. With dx and dy between the ends, the least length is the longer one + 0.41 times the shorter one;
- a track that passes its via, reaches the pad and comes back: end the track at the via and feed the pad from there;
- parallel tracks that turn together: the outer one turns 0.41 times the pitch later, or the gap shrinks on the 45-degree run;
- tracks that go the same way but far apart: bring them together as a bundle at the minimum pitch and give the freed room to the rest;
- a track ending beside a pad's centre when it could run straight in: end inside the pad, already in line; the small steps beside pads are
  the most common flaw;
- the same net on two pads of a connector joined by a loop where one 45-degree T would do;
- power that is drawn thin where an area or a wider track fits, and a ground pad that has no via of its own or a
  neighbour's via close by; every separate patch of ground copper needs a via.
Keep an improvement only when it is shorter, has fewer vias or fewer corners, and breaks nothing. Stop when a full pass over the
picture finds nothing: do not polish for its own sake.

## Working fast
- Draw whole nets in one command, several nets per call, and check once per group instead of once per track.
- Read numbers from the lists, use the picture for the choice of path. Do not print the whole board as text.
- Delete a net's old copper before you redraw it; its vias go with it.
- Draw a bundle as one group with one set of points and an offset, not track by track.
- Put each via on the track's straight line. A via beside the line costs two extra corners.
- Run KiCad's own check after each group and at the end. Your own reading is not a check.

## Report
Say what you closed, what is still open and why, the error and warning counts before and after from KiCad's check, and what you
would change in the placement to make the board easier. Do not call the board finished while anything in jobs 1 and 2 is left.
