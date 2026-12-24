"""A DRC without KiCad's global footprint libraries.

Before its first check `kicad-cli pcb drc` parses every library of the global footprint table (about 150 libraries, 12 CPU
seconds), whatever the severities say, for two checks: lib_footprint_issues and lib_footprint_mismatch.  A caller that does not
read those two runs kicad-cli with env(): the table's ${KICADn_FOOTPRINT_DIR} then names a directory that does not exist, the
libraries are skipped and the rest of the report is the same (tests/test_drclibs.py).  A library table beside the board is
still read."""
import os
import tempfile

CHECKS = ("lib_footprint_issues", "lib_footprint_mismatch")
MAJORS = range(6, 16)                       # the variable carries KiCad's major version; a spare one costs nothing


def nowhere():
    return os.path.join(tempfile.gettempdir(), "fluxplace-no-footprint-libraries")


def env(base=None):
    """the environment of a kicad-cli that skips the global footprint libraries"""
    e = dict(os.environ if base is None else base)
    e.update({f"KICAD{v}_FOOTPRINT_DIR": nowhere() for v in MAJORS})
    return e


def skipped(e):
    """whether a child environment skips the global libraries: the DRC cache keeps the two kinds of report apart"""
    e = os.environ if e is None else e
    return any(e.get(f"KICAD{v}_FOOTPRINT_DIR") == nowhere() for v in MAJORS)


def without_checks(report):
    """the report without the two library checks: they say nothing when the libraries were skipped"""
    if isinstance(report.get("violations"), list):
        report["violations"] = [v for v in report["violations"] if v.get("type") not in CHECKS]
    return report
