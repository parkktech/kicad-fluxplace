"""Design INTAKE: interview the user about external interfaces, connectors,
and mounting before any placement work, and write `design_intent.json` that
the rest of the pipeline (and the human) can hold the design against.

Questions per external interface:
  - on-board connector TYPE, EDGE-mounted or REMOTE (harness to a panel/enclosure face), and the panel connector when remote
Mounting:
  - holes or not; corners-equal-inset pattern or free placement; size
Environment:
  - where the product lives, and the transient class of its input power

An empty answer is recorded as `undecided`, never replaced by a part or a class this tool prefers. A project or company puts its
own preferences in the answers JSON, and only then are they offered as defaults:

    {"catalog": {"on_board": {"our-latching-2mm": ["Latching 2 mm header", "library part X"]},      # replaces the menu below
                 "panel": {"power": "our sealed 2-pin bulkhead"},                                    # offered for an unanswered panel connector
                 "environment": "industrial", "transient": "none"}}                                 # offered default classes

Everything runs on injected `ask`/`say` callables so it is testable and can
be driven non-interactively from an answers JSON (agent- and CI-friendly).
"""
import json

__all__ = ["ON_BOARD", "ENV_LOCATION", "run", "load_intent", "ask_environment"]

UNDECIDED = "undecided"

# choice key -> (label, note): kinds of connection, no maker or series
ON_BOARD = {
    "latching-signal": ("Latching wire-to-board, 2 to 2.5 mm pitch (signal, low power)", "positive latch"),
    "latching-fine": ("Latching wire-to-board, about 1.25 mm pitch (fine-pitch signal)", "positive latch"),
    "latching-power": ("Latching wire-to-board, power pitch", "check contact current at the product's temperature"),
    "terminal": ("Screw or spring terminal block (field-wireable)", ""),
    "pinheader": ("Pin header (friction fit)", "flagged by the review when the product vibrates"),
    "solder-pads": ("Solder pads / castellated edge (wires soldered direct)", "no connector cost; strain-relief the harness"),
    "usb-c": ("USB-C receptacle", ""),
    "coax-edge": ("Coaxial jack at the board edge (RF)", "impedance-matched launch"),
    "coax-micro": ("Micro coaxial connector to a pigtail (RF)", ""),
    "other": ("Other (describe)", ""),
    UNDECIDED: ("Not decided yet", ""),
}

KINDS = ("power", "audio", "rf", "data", "signal")


def _choice(ask, say, prompt, options, default=None):
    keys = list(options)
    for i, k in enumerate(keys, 1):
        label = options[k][0] if isinstance(options[k], tuple) else options[k]
        say(f"  {i}. {label}")
    raw = (ask(f"{prompt} [1-{len(keys)}"
               f"{', default ' + default if default else ''}]: ") or "").strip()
    if not raw and default:
        return default
    if raw.isdigit() and 1 <= int(raw) <= len(keys):
        return keys[int(raw) - 1]
    return raw if raw in options else (default or keys[0])


def _entry(v):
    return (v, "") if isinstance(v, str) else (v[0], v[1] if len(v) > 1 else "")


def run(ask=input, say=print, answers=None):
    """Interview -> intent dict. `answers` (dict) short-circuits questions:
    {"interfaces": [...], "mounting": {...}} entries are taken as given."""
    if answers and "interfaces" in answers and "mounting" in answers:
        # taken as given; a missing environment surfaces later as the
        # review gate's ENV_UNDEFINED warning rather than a prompt here
        return dict(answers)

    cat = (answers or {}).get("catalog") or {}
    menu = {k: _entry(v) for k, v in cat["on_board"].items()} if cat.get("on_board") else dict(ON_BOARD)
    menu.setdefault(UNDECIDED, ON_BOARD[UNDECIDED])
    panels = cat.get("panel") or {}
    intent = {"interfaces": [], "mounting": {}}
    say("== External interfaces (connectors) ==")
    while True:
        name = (ask("Interface name (power/comm/radio/... , empty to finish): ")
                or "").strip()
        if not name:
            break
        kind = _choice(ask, say, f"Kind of '{name}'",
                       {k: k for k in KINDS}, default="signal")
        say(f"On-board connector for '{name}':")
        conn = _choice(ask, say, "Choose", menu, default=UNDECIDED)
        detail = ""
        if conn == "other":
            detail = (ask("Describe the connector: ") or "").strip()
        where = _choice(ask, say, f"'{name}' placement",
                        {"edge": "board EDGE (direct external access)",
                         "remote": "REMOTE — harness to a panel/enclosure face",
                         UNDECIDED: "not decided yet"},
                        default=UNDECIDED)
        panel = None
        if where == "remote":
            panel = (ask(f"Panel connector for '{name}' "
                         f"(empty = {panels.get(kind, 'not decided yet')}): ") or "").strip()
            panel = panel or panels.get(kind, UNDECIDED)
        intent["interfaces"].append(dict(
            name=name, kind=kind, board_connector=conn,
            board_connector_note=detail or menu[conn][1],
            placement=where, panel_connector=panel))

    say("== Mounting ==")
    holes = _choice(ask, say, "Mounting holes",
                    {"yes": "yes", "no": "no"}, default="yes") == "yes"
    m = {"holes": holes}
    if holes:
        m["pattern"] = _choice(
            ask, say, "Pattern",
            {"corners": "4 corners, equal inset from the board edges",
             "free": "does not matter / place where space allows"},
            default="corners")
        m["size"] = _choice(ask, say, "Screw size",
                            {"M2.5": "M2.5", "M3": "M3", "M2": "M2"},
                            default="M3")
        m["inset_mm"] = float(ask("Corner inset in mm [default 4.0]: ")
                              or "4.0")
    intent["mounting"] = m
    env = (answers or {}).get("environment") or ask_environment(ask, say, cat.get("environment"), cat.get("transient"))
    if env:
        intent["environment"] = env
    return intent


ENV_LOCATION = {
    "bench": ("Indoors, desk or bench (0..+50 C, no vibration)",
              dict(temp_min_c=0, temp_max_c=50, vibration="low", moisture="dry")),
    "enclosed-outdoor": ("Sealed enclosure outdoors or in a vehicle (-30..+85 C, humid, vibration)",
                         dict(temp_min_c=-30, temp_max_c=85, vibration="high", moisture="humid")),
    "exposed-vehicle": ("Exposed outdoors: vehicle exterior, marine (-40..+85 C, wet, vibration and shock)",
                        dict(temp_min_c=-40, temp_max_c=85, vibration="high", moisture="outdoor")),
    "industrial": ("Industrial cabinet (-20..+70 C, dust, some vibration)",
                   dict(temp_min_c=-20, temp_max_c=70, vibration="high", moisture="humid")),
    "custom": ("Custom: enter the numbers", {}),
    UNDECIDED: ("Not decided yet (the review says so)", {}),
}

ENV_TRANSIENT = {
    "none": "Regulated supply / USB / battery only",
    "auto-12v": "12 V vehicle battery (load dump, ISO 7637 pulses)",
    "auto-24v": "24 V vehicle battery",
    UNDECIDED: "not decided yet",
}


def ask_environment(ask, say, location=None, transient=None):
    """Where will this product LIVE? Every part is derated against the answer
    and the review gate fails a part rated narrower than the product, so a
    class nobody chose is not assumed: `undecided` -> None, and the review
    reports ENV_UNDEFINED. `location`, `transient`: the project's defaults."""
    say("== Product environment ==")
    loc = _choice(ask, say, "Where does the product live", ENV_LOCATION, default=location or UNDECIDED)
    if loc == UNDECIDED:
        return None
    env = dict(ENV_LOCATION[loc][1])
    env["location"] = loc
    if loc == "custom":
        for k, w in (("temp_min_c", "Minimum"), ("temp_max_c", "Maximum")):
            try:
                env[k] = float(ask(f"{w} operating temperature C: ") or "")
            except ValueError:
                return None                              # without a range no part can be derated: the same as undecided
        env["vibration"] = _choice(ask, say, "Vibration", {"low": "low", "high": "high"}, default="low")
        env["moisture"] = _choice(ask, say, "Moisture",
                                  {k: k for k in ("dry", "humid", "condensing", "outdoor")}, default="dry")
    tr = _choice(ask, say, "Input power transient class", ENV_TRANSIENT, default=transient or UNDECIDED)
    if tr != UNDECIDED:
        env["transient"] = tr
    say(f"  -> env: {env['temp_min_c']:g}..{env['temp_max_c']:g} C, "
        f"vibration {env['vibration']}, moisture {env['moisture']}, "
        f"transient {env.get('transient', UNDECIDED)}")
    return env


def load_intent(path):
    return json.load(open(path))


HOLE_FP = {"M2": "MountingHole_2.2mm_M2_DIN965_Pad",
           "M2.5": "MountingHole_2.7mm_M2.5_DIN965_Pad_TopBottom",
           "M3": "MountingHole_3.2mm_M3_DIN965_Pad"}


def apply_mounting(board, intent, lib="/usr/share/kicad/footprints/"
                                      "MountingHole.pretty", log=print):
    """Add corner mounting holes per intent to a board WITH an outline.
    Locked, on GND when the net exists. Returns refs added."""
    import pcbnew
    m = intent.get("mounting", {})
    if not m.get("holes") or m.get("pattern") != "corners":
        return []
    bb = board.GetBoardEdgesBoundingBox()
    ins = pcbnew.FromMM(m.get("inset_mm", 4.0))
    corners = [(bb.GetLeft() + ins, bb.GetTop() + ins),
               (bb.GetRight() - ins, bb.GetTop() + ins),
               (bb.GetLeft() + ins, bb.GetBottom() - ins),
               (bb.GetRight() - ins, bb.GetBottom() - ins)]
    have = {f.GetReference() for f in board.GetFootprints()}
    gnd = board.FindNet("GND")
    added = []
    for i, (x, y) in enumerate(corners, 1):
        ref = f"H{i}"
        if ref in have:
            continue
        fp = pcbnew.FootprintLoad(lib, HOLE_FP[m.get("size", "M3")])
        fp.SetReference(ref)
        fp.SetValue(m.get("size", "M3") + " mount")
        board.Add(fp)
        fp.SetPosition(pcbnew.VECTOR2I(int(x), int(y)))
        fp.SetLocked(True)
        if gnd:
            for p in fp.Pads():
                p.SetNet(gnd)
        added.append(ref)
        log(f"  mounting hole {ref} at corner {i}")
    return added
