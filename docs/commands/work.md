# work: several workers, one board

`fluxplace work` lets several agents or people place different areas of ONE board at the same time. Nobody writes the
same file. Each worker gets a copy, and only the poses of the parts it owns are taken back. The base board is never written.

It works with any agent tool, or none: an order is a folder with a JSON file and command lines.

## Actions

| Action | What it does |
|---|---|
| `work plan BOARD --constraints C [--spec S] --workdir W [--areas K]` | cut the board into areas, write `W/work.json` and one folder per area |
| `work claim W NAME --by WHO` or `claim W --next --by WHO` | take an order; one holder at a time |
| `work release W NAME --by WHO [--force]` | give it back; `--force` frees an order somebody else holds |
| `work submit W NAME --by WHO --board RESULT` | check a result and keep a copy; allowed again until the order is merged |
| `work merge W --out OUT [--partial]` | all submitted poses on a copy of the base, whole-board check, then write OUT |
| `work status W` | one line per order, then the open questions of all orders in one list |

Exit 0 = done, 1 = refused with the reason, 3 = the board is not accounted for (custody). `--full` prints every row.

## Areas

```toml
[work.area.input]
rect = [0, 0, 40, 60]        # mm: x0, y0, x1, y1
side = "both"                # "F", "B" or "both" (default)
refs = ["U1", "C1?"]         # optional; default: the parts whose centre is inside
```

Two areas may not overlap on the same side. Without declared areas, `--areas K` cuts the placed board: even courtyard area
first, then the fewest nets cut. The same board gives the same cut. Look at the cut before you hand out orders.

Some parts belong to nobody and stay where they are (`held` in `work.json`): fixed and locked parts, parts whose courtyard
crosses a border, and a rigid group that is not inside one area. Place the main parts first and fix them with `[lock.at]`.
`plan` refuses a base board on which `[lock.at]` is not applied yet.

**Do not cut these apart:**

- one high-current path: its connector, switches, shunt and inductor belong in one area
- one switching loop: input capacitors, switches and controller belong in one area
- a sensitive input and its filter

The automatic cut counts nets. It does not know current or loop area, so declare such areas yourself.

## The order file

`W/orders/NAME/` holds `board.kicad_pcb` (the base, all other parts locked), `constraints.toml` (all other parts fixed,
keep-outs around the area) and `order.json`:

| Key | Content |
|---|---|
| `area`, `parts` | the rectangle and side, and the parts this order may move |
| `held_inside` | parts inside the area that stay, with the reason |
| `ports` | each net that leaves the area: where it crosses the border, on which border, the pads inside |
| `rules` | intent rows that bind these parts; `shared_with` names other orders bound by the same row |
| `commands` | the exact command lines, in order. Exit 1 of `intent` means a hard rule is still open: go on |
| `finish` | the test and the submit line |
| `base_sha256` | the base board the order was cut from |

## Why a submit is refused

- another worker holds the order, or nobody claimed it
- `base sha changed`: the board, constraints or spec is not the file `plan` read. Plan again in a new workdir
- `part not owned moved`
- `outside the area`: a courtyard outside the rectangle, or a side the area does not cover
- something other than a pose changed: footprint, value, pad, net, outline, tracks, zones or copper graphics
- `finish test`: a legality issue the base does not have, or a hard rule of these parts that got worse
- custody: the board was moved by something other than the listed commands (exit 3)

A rule that also binds parts of another order is judged by `merge`. A refused retry leaves the last accepted result in place.

`merge` refuses when the whole board has a new legality issue, more hard rules not met than the base, or other connectivity.
It names the two orders when their parts collide. OUT is then not written. `merge` does not run KiCad's DRC: run the usual
checks on OUT before you route.

## Roles

- **Fast, cheap model:** part data, heights and 3D models.
- **Strong model or experienced person:** arrangement of an area, and review of the merged board.
- **Every worker:** choose among the options the commands compute. Never move a part outside the listed commands.
- **Questions go to the owner in one list** (`work status`). `work` never answers one, and neither does a worker.
- **One writer per board.** One worker per order folder, and one person or agent runs `merge`.
