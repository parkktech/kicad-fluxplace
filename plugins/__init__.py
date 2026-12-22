"""Preview placement on a separate copy of the last saved board."""
import os
import sys

# make the core importable whether installed via PCM (plugins/ + fluxplace/ siblings)
# or run from a cloned repo (repo-root on the plugin path)
_here = os.path.dirname(os.path.abspath(__file__))
for cand in (_here, os.path.dirname(_here)):
    if cand not in sys.path:
        sys.path.insert(0, cand)

import pcbnew

try:
    from fluxplace import graph as G, topology as T, placement as P, kicad_io as IO
    _IMPORT_ERR = None
except Exception as e:            # surface import problems in the dialog, don't crash KiCad
    _IMPORT_ERR = str(e)


def _preflight_gate():
    """Check the suite's requirements before touching the board, and offer to
    install what pip can fix.

    A user who installs this plugin from the PCM gets the python package and
    nothing else — not the router jar, not LibreOffice, not python-docx. Finding
    that out when stage 4 of a pipeline dies is the worst possible time. So we
    say it up front, once, and offer to fix the part we can.

    Returns True when it is safe to continue.
    """
    import wx
    try:
        from fluxplace import deps
    except Exception:
        return True                     # never block the board on our own check

    res = deps.check_all()
    blocking = deps.blocking(res)
    missing = deps.missing(res)
    if not missing:
        return True

    pips = deps.pip_installable(res)
    lines = ["fluxplace needs the following to run as a full KiCad engineering",
             "suite. Missing right now:", ""]
    for m in missing:
        lines.append("  - %s" % m["label"])
        if m["why"]:
            lines.append("      needed for: %s" % m["why"])
    lines.append("")

    if blocking:
        lines.append("The first %d are CORE — placement cannot run without them."
                     % len(blocking))
        lines.append("")
    if pips:
        lines.append("%d of these are python packages this plugin can install"
                     % len(pips))
        lines.append("for you now, into:")
        lines.append("    %s" % sys.executable)
        lines.append("")
        lines.append("Install them now?")
        style = wx.YES_NO | wx.ICON_QUESTION
        if wx.MessageBox("\n".join(lines), "fluxplace — requirements", style) == wx.YES:
            ok = deps.install(pips)
            still = deps.missing(deps.check_all())
            wx.MessageBox(
                ("Install finished.\n\n" if ok else "Install FAILED.\n\n")
                + ("Everything required is now present."
                   if not still else
                   "Still missing:\n" + "\n".join("  - " + m["label"] for m in still)
                   + "\n\nThese are not pip-installable — see the README."),
                "fluxplace", wx.ICON_INFORMATION if ok else wx.ICON_ERROR)
            return not deps.blocking(deps.check_all())
        return not blocking             # user declined; continue only if usable
    else:
        lines.append("None of these can be installed with pip. See the README")
        lines.append("for how to install each one.")
        wx.MessageBox("\n".join(lines), "fluxplace — requirements",
                      wx.ICON_WARNING if not blocking else wx.ICON_ERROR)
        return not blocking


class FluxPlaceAction(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "fluxplace — signal-flow placement preview"
        self.category = "Placement"
        self.description = ("Route-aware placement: quadratic global solve (hub central), "
                            "constructive route-as-you-place builder, global-router gate.")
        self.show_toolbar_button = True
        icon = os.path.join(_here, "icon.png")
        if os.path.exists(icon):
            self.icon_file_name = icon

    def Run(self):
        import wx
        if _IMPORT_ERR:
            wx.MessageBox("fluxplace core failed to import:\n\n" + _IMPORT_ERR,
                          "fluxplace", wx.ICON_ERROR)
            return
        if not _preflight_gate():
            return
        from pathlib import Path
        import tempfile
        import shutil
        source = Path(pcbnew.GetBoard().GetFileName())
        if not source.is_file():
            wx.MessageBox("Save the board before creating a placement preview.", "fluxplace")
            return
        if wx.MessageBox("Create a preview from the last saved board? Unsaved edits are excluded.",
                         "fluxplace", wx.YES_NO | wx.NO_DEFAULT) != wx.YES:
            return
        try:
            board = pcbnew.LoadBoard(str(source))
            if len(board.GetTracks()):
                raise ValueError("Placement preview requires an unrouted board. Existing tracks and vias cannot follow moves.")
            parts, nets = IO.read_board(board)
            graph = G.build(parts, nets)
            topo = T.analyze(graph)
            pos, rot, rep = P.place_routed(parts, graph, topo, center=IO.board_center(board),
                                           layers=len(IO.signal_layers(board)))
            P.check_extent(parts, {r: v for r, v in pos.items() if not parts[r].get("locked")},
                           rot, IO.outline_bbox(board), redraw=False)
            IO.apply_orientations(board, rot, skip_locked=True)
            moved = IO.apply_positions(board, pos, parts, skip_locked=True)
            dest = Path(tempfile.mkdtemp(prefix="placement-", dir=source.parent)) / source.name
            for file in (source.with_suffix(".kicad_pro"), source.with_suffix(".kicad_dru"),
                         source.parent / "fp-lib-table"):
                if file.is_file():
                    shutil.copy2(file, dest.parent / file.name)
            if not pcbnew.SaveBoard(str(dest), board):
                raise OSError("Could not save the placement preview")
            wx.MessageBox(f"Preview of {moved} moves saved to {dest}\n"
                          f"Estimated congestion overflows: {rep['overflow']}\n"
                          "Verify clearances, edge geometry and routing before use.", "fluxplace")
        except Exception as exc:
            wx.MessageBox(str(exc), "Placement preview failed", wx.ICON_ERROR)


FluxPlaceAction().register()
