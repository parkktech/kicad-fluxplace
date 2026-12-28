# Placement intent

What the owner wants from the placement, written in the constraints file, honoured by the placers and the legaliser, and
graded by the **INTENT gate**. Everything comes from the board, the spec and the constraints; where they leave a question
open the tool asks (exit 3, `[answers]`, `--assume-defaults`; see [commands/questions.md](commands/questions.md)).

    fluxplace intent-draft BOARD [--spec S] [--constraints C]     # propose an [intent] section (a draft to edit)
    fluxplace intent BOARD --constraints C [--spec S]             # the gate: every item met / NOT MET, exit 1 on unmet hard
    fluxplace intent BOARD --constraints C --apply --out O        # seat the hard items only (what floorplan / place do first)
    fluxplace intent BOARD --constraints C --connectors           # the connector table

Code: `fluxplace/intent.py` (keys, zones, gate, seating engine, floorplan hooks), `fluxplace/connectors.py` (entry
direction), `fluxplace/intentdraft.py` (the draft). Tests: `tests/test_intent.py`.
With `--engine cypress` the same intent is seated first and then given to Cypress as fixed cells, blockages, weighted nets and
macros, and every trial is judged by this gate: [CYPRESS.md](CYPRESS.md), section "With an `[intent]` table".

## Keys

All under `[intent]`. Every `refs` list takes globs (`"U30*"`). Sides are board axes as drawn: `left` = min x, `top` = min y.
Names below are examples.

```toml
[intent]                 # the table's presence switches the gate on for `floorplan` and `place --strategy routable`
edge_gap_mm = 1.0        # how far from the outline still counts as "on the edge"
plug_mm = 5.0            # default depth kept clear in front of a part that faces out
lead_protrusion_mm = 1.5 # how far through-hole leads reach into a height-limited region on the OTHER side
contradictions = "refuse" # rules that no placement can meet together stop the placer before it starts ("warn": reported only)
near_gap_mm = 1.5        # pad-to-pad room left when an IC is seated next to its hard `near` partner (escape room)

[[intent.edge]]          # part(s) on an outline edge
name = "radio-modules"
refs = ["U20", "U21"]
side = "not:top"         # any | left | right | top | bottom | "not:<side>" | a list of sides
facing = "out"           # the opening / antenna end points across that edge
front = "+x"             # that end as the footprint is DRAWN IN THE LIBRARY (+x -x +y -y; turned over for a part on the back); needed when it cannot be derived (see below)
clear_mm = 3.0           # nothing may sit in front of it inside this depth (default plug_mm when facing = "out")
overhang_mm = 0.5        # the courtyard may pass the outline by this much (pads stay inside)
gap_mm = 1.0
hard = true              # default true

[[intent.near]]          # keep parts together, with a budget
name = "rf-in"
chain = ["J1", "C7", "U3"]   # pad to pad along the chain, link by link (closest pads on a shared signal; if they share none, on a shared supply; never on ground), summed
max_mm = 12.0
hard = true              # default false = a weighted cost
weight = 3.0             # soft weight (hard: 20)

[[intent.near]]
name = "jack-leds"
refs = ["R8", "R9"]      # each ref to one part
to = "J2"
max_mm = 8.0

[[intent.away]]          # minimum separation, courtyard to courtyard, every a against every b
name = "switchers-vs-receiver"
a = ["U10", "L10"]
b = ["U3", "J1"]
min_mm = 20.0
hard = true              # default true; false = penalty only

[[intent.region]]        # keep-out / keep-in rectangle
name = "under-module"
rect = [10.0, 20.0, 60.0, 55.0]    # or: under = "J5", margin_mm = 8.0   (the courtyard of J5, grown)
side = "B"               # F | B | both
max_height_mm = 1.5      # keep-out: only parts TALLER than this are forbidden; leave it out = nothing at all
allow = ["J5"]
# keep = "in", refs = ["C1", "C2"]   -> these refs must be inside the rectangle
# refs = ["J*"] on a keep-out        -> only these refs are concerned

[[intent.group]]         # several parts are ONE rigid body
name = "card"
refs = ["J7", "H1", "H2"]          # socket + stand-offs
# rigid = false          # opt out: members may then move alone (default true: one body in floorplan, pins, relieve)
swept = "all"            # the bounding box of these refs (or a list of them) is occupied space ...
swept_margin_mm = 4.0
swept_side = "B"         # ... on this side (default: the side of the first ref) ...
swept_max_height_mm = 1.4          # ... parts up to this height may sit under it; leave it out = nothing, holes included
swept_allow = ["J8"]
rel = { H1 = [40.0, 0.0, 0.0] }    # optional: [dx, dy, rot] in the frame of the first ref, verified by the gate

[intent.support]         # an IC's support parts (clusters.py: decoupling, feedback, enable, boot, switch node)
follow = true            # they move WITH the IC whenever it is seated or relocated, then are re-seated at their pins
decap_hard = true        # a decoupling cap beyond its limit FAILS the gate, offenders listed
hard = false             # the same for the other support parts
waive = ["C99"]

[intent.connectors.J9]   # override what the footprint says
entry = "side"           # side | top
opening = "+y"
edge = false             # a side-entry connector that is NOT meant to sit on an edge
overhang_mm = 0.5
```
`opening` and every side in `[intent.mate]` are written as the footprint is drawn in the library, seen from its own front; a part on
the back is turned over for you (y is mirrored, then the part is rotated).

Part heights for `max_height_mm`: `[placement.heights]` (`"U2*" = 2.3` by reference or `"C_1210*" = 2.7` by footprint
name, first match wins), else an estimate for chip passives
from the size code in the footprint name, else **unknown = treated as tall** (the gate prints "height unknown").
### Room to plug and unplug: `[intent.mate]`

Two parts that do not overlap can still make a plug useless: the mated housing is wider than the header, a latch needs a finger,
a right-angle plug has to be drawn back. `[intent.mate]` (key = ref or footprint glob, first match wins) reserves that room; the
zones move and turn with the connector and are held by the placers, the legaliser and the gate like any other region.

```toml
[intent.mate."J1"]
housing = [-3.75, -2.1, 3.75, 2.1]   # outline of the MATED plug (default: the courtyard)
above_mm = 0.5                       # parts up to this height may stand under it (absent = nothing)
grip_mm = {"-y" = 4.0}               # finger or tool room, latch side first
grip_above_mm = 4.0                  # height where the fingers reach (default above_mm)
travel_mm = 15                       # side entry only: how far the plug is drawn back beyond the housing
[intent.mate."J2"]
none = "board-to-board, held by the stack"   # nothing is plugged by hand
```

Every box and side is written as the footprint is drawn in the library, seen from its own side; for a part on the back FluxPlace mirrors
it as KiCad does. A side entry reserves the housing and, beyond it, the way out. An entry that fits no connector is reported, a misspelt
key or a wrong number stops the run.

Once the table exists, a connector without an entry or without a known entry direction fails (`size of the mated plug or its entry direction not given`), a part whose height is unknown
counts as too tall, and two plugs that need the same room fail. Card sockets keep their swept area instead.

`[[intent.region]] rect` is a registered coordinate (`fit-sheet` shifts it).

## Connectors

`connectors.py` reads the entry direction of every connector (reference J/P/CN/CON/X/USB or a `Connector*` library;
crystals, test points and mounting hardware are not connectors):

| entry | from | consequence |
|---|---|---|
| `side` | name: Horizontal, RightAngle, EdgeMount, EdgeLaunch, `_RA_`; or a courtyard that reaches >= 2 mm beyond the pads on one side only | implicit hard `edge` item: on an edge, opening out, `plug_mm` clear. The gate accepts any overhang that keeps the pads on the board; the seat is flush unless the name says edge launch or `overhang_mm` is given |
| `top` | name: Vertical, Straight, TopEntry, coax snap-on families; or an SMD pad grid in a symmetric courtyard | never under a height-limited region or a swept area, whatever its own height |
| `card` | name: M.2, NGFF, mPCIe, SIM, SD | no edge rule; the card area is a group's swept area |
| `unknown` | nothing decides | **asked**: `connector-entry:<footprint>` = `side` \| `top` (one question per footprint) |

## How it is honoured

0. **Rules that exclude each other are refused before anything is placed** (`contradict.find`; `fluxplace intent` lists them too): a
   part with an explicit coordinate that stands in a hard room which excludes it, or outside the hard room it must be in; a part
   whose hard keep-in room has no free place left for it between the rooms that exclude it; hard `near` distances that cannot
   reach between two parts with explicit coordinates; a hard `near` below a hard `away` of the same pair. Each is proven from the
   geometry alone, so there is no false alarm: change one of the rules that are named. A height nobody gave is not counted here
   (the gate asks for it).
1. **Hard intent is seated first, then held** (`intent.prepare`, run by `floorplan` and `place --strategy routable` before the
   search): rigid groups, hard `near` chains that start at a held part, edge parts (largest first, each with its support
   parts), the remaining hard `near` (no held member: the parts become one rigid body the floorplan moves as a block).
   Movable parts left on a held part or in a forbidden zone are moved to the nearest legal pose (an IC with its support
   parts; a support part first gets another seat at its own pin). Held parts are added to `[placement] fixed` for that run. `[lock.at]` rows are applied before the seating; a support part in `[placement] fixed` is not re-seated.
2. **Zones**: regions, swept areas, the clear depth in front of an edge part and hard `away` distances from held parts are
   forbidden rectangles in `legalise._Model` - the one model behind `legality.Legal` (every placer) and the legaliser.
3. **Soft intent is cost** in the floorplan: `near` = a two-pin net with weight and budget, `away` = a penalty; hard `away`
   between two movable blocks is a legality test.
4. **The gate** runs at the end of `floorplan` and `place --strategy routable`; an unmet hard item fails the command and the
   pipeline stage. Without an `[intent]` table nothing is gated (`fluxplace intent` still reports the connector rules).

A floorplan that ends `FAIL` (fan-out, legality) now exits 1 and fails its pipeline stage. The only way past it is
`[floorplan] waive_fail = "reason"`, which is printed and recorded in the stage line. A `REF.PIN` it names is also waived for the
fan-out stage (`docs/commands/fanout.md`, `[fanout] waive`).

## Reading the gate

```
INTENT: FAIL - 30 item(s): 25 met, 4 not met (1 hard), 1 not judged; report BOARD.intent.json
  NOT MET hard near      rf-in: J1 - C7 - U3: 23.99 (limit 12.0); links 4.5 + 19.5
  NOT MET soft support   other support parts within their limit (87 owned): 1 (limit 0); R60 44.3>5 mm of U10.1
  ?       hard group     card: rigid (J7, H1, H2): - (limit -); ... no `rel` poses to verify against
```

One row per item (per ref for `edge` and `refs`/`to`): state, hard/soft, kind, name, measured value, limit, detail. `?` = the
files do not let the tool judge (an unknown connector, a group without `rel`). `--full` lists the met rows too.

## The draft

`intent-draft` writes `BOARD.intent-draft.toml`. `# derived:` blocks are read from the board (connector names, a part's own
keep-out rule area, RF net classes walked part to part, the support clusters) and are live TOML. `# guess:` blocks (a card
socket with stand-offs, the space under a board-to-board connector, switchers near RF parts, any number the files do not
hold) are commented out with `#? `: pasting the draft applies no guess. `# ask:` lines name the question to answer.

## Limits

- Named sides use the board's bounding box; an outline with cut-outs is still checked by the legality model.
- The floorplan does not move held parts: where a hard item lands is decided by the seating pass (wire length to what is
  connected), not by the annealer.
- A footprint's own rule areas do not move with it when the tool moves the footprint (board writer); give `front` instead of
  relying on the rule area after a move.
- `rel`-less groups are rigid by construction but not verified by the gate.
