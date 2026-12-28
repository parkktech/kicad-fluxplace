"""`fluxplace more-layers BOARD --copper N`: more copper layers for a board that is placed, not yet routed (docs/commands/more-layers.md).

Only the layer table grows.  New inner layers come behind the last inner layer there is, so every name on the board keeps its meaning; which
layer is a plane and which carries signals is said by [stackup] of the constraints.  The stackup kept in the board no longer fits and is taken
out: `stackup-define --profile P --apply` writes a new one where there is a profile, else KiCad's board setup does."""
import os
import re
import shutil


def _block(text, head, at=0):
    """(start, end) of the s-expression that begins with `head`, or None.  Texts in quotes may hold brackets."""
    i = text.find(head, at)
    if i < 0:
        return None
    depth, k, quoted = 0, i, False
    while k < len(text):
        c = text[k]
        if quoted:
            k += c == "\\"
            quoted = c != '"'
        elif c == '"':
            quoted = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if not depth:
                return i, k + 1
        k += 1
    return None


def grow(text, n):
    """The board text with `n` copper layers -> (text, names added).  Only more, and an even number: boards are pressed in pairs."""
    table = _block(text, "(layers")
    if not table:
        raise SystemExit("more-layers: the board has no layer table")
    t = text[table[0]:table[1]]
    inner = sorted((int(m[2]), m[0]) for m in re.finditer(r'\((\d+) "In(\d+)\.Cu" \w+(?:[^()"]|"[^"]*")*\)', t))
    have = len(inner) + 2
    if n % 2 or not have < n <= 32:
        raise SystemExit(f"more-layers: the board has {have} copper layers; ask for an even number above that, 32 at most")
    names = [f"In{k}.Cu" for k in range(len(inner) + 1, n - 1)]
    last = inner[-1][1] if inner else re.search(r'\(0 "F\.Cu" \w+(?:[^()"]|"[^"]*")*\)', t)[0]
    gap = re.search(r"\s*$", t[:t.index(last)])[0]
    new = t.replace(last, last + "".join(f'{gap}({2 * int(x[2:-3]) + 2} "{x}" signal)' for x in names), 1)
    text = text[:table[0]] + new + text[table[1]:]
    setup = _block(text, "(setup")
    old = _block(text, "(stackup", setup[0]) if setup else None
    if old and old[1] <= setup[1]:
        a = len(text[:old[0]].rstrip())
        text = text[:a] + text[old[1]:]
    return text, names


def cmd_more_layers(a):
    if os.path.abspath(a.board) == os.path.abspath(a.out):
        raise SystemExit("more-layers never overwrites its input: give another --out")
    with open(a.board, errors="surrogateescape") as fh:
        text = fh.read()
    if re.search(r"\n\t\((?:segment|arc)\s[^\n]*(?:\n\t\t[^\n]*)*?\(layer \"In", text):
        print("more-layers: tracks on inner layers stay where they are; the new layers are empty")
    text, names = grow(text, a.copper)
    with open(a.out, "w", errors="surrogateescape") as fh:
        fh.write(text)
    s, d = os.path.splitext(a.board)[0], os.path.splitext(a.out)[0]
    for ext in (".kicad_pro", ".kicad_dru"):
        if os.path.exists(s + ext) and s != d:
            shutil.copy(s + ext, d + ext)
    print(f"more-layers: OK (exit 0) - {a.copper} copper layers, new: {', '.join(names)}; say their roles in [stackup] of the constraints; {a.out}")


def add_parser(sub):
    p = sub.add_parser("more-layers", help="more copper layers")
    p.add_argument("board")
    p.add_argument("--copper", type=int, required=True, metavar="N", help="copper layers afterwards")
    p.add_argument("--constraints", default=None, help="not used: the roles are asked by the steps that follow")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_more_layers)
