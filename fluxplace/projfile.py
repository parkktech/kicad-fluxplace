"""Saving a board must never clobber or lose the project rules.  pcbnew.SaveBoard writes a DEFAULT .kicad_pro at the destination when the
board was loaded from a path with no sibling .kicad_pro (measured: a stage copy without its project overwrote the destination's real
rules and DRC then judged the board against KiCad defaults).  Every stage writes its board through `save_board`:
  - an existing destination .kicad_pro is kept byte for byte (never overwritten, even by the source's);
  - a destination without one gets the source board's .kicad_pro (and .kicad_dru) when the source has one;
  - neither exists: pcbnew's default is left (callers that stamp limits do it after the save)."""
import os
import shutil

EXTS = (".kicad_pro", ".kicad_dru")


def _side(path, ext):
    return os.path.splitext(os.path.abspath(path))[0] + ext


def save_board(pcbnew, board, dst):
    src = board.GetFileName() if hasattr(board, "GetFileName") else ""
    kept = {}
    for ext in EXTS:
        p = _side(dst, ext)
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                kept[ext] = fh.read()
    pcbnew.SaveBoard(dst, board)
    for ext in EXTS:
        p = _side(dst, ext)
        if ext in kept:
            with open(p, "rb") as fh:
                same = fh.read() == kept[ext]
            if not same:
                with open(p, "wb") as fh:
                    fh.write(kept[ext])
        elif src and os.path.isfile(_side(src, ext)) and os.path.abspath(_side(src, ext)) != os.path.abspath(p):
            shutil.copyfile(_side(src, ext), p)
