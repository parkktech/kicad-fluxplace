"""The bounding box of a STEP model as an envelope.

    body = {file = "models/conn.step", rotate = [0, 0, 0], offset = [0, 0, 0], tolerance_mm = 0.1, sha256 = "..."}

rotate (degrees) and offset (mm) are the numbers of the footprint's 3D model entry in KiCad.  The box is exact when the OpenCASCADE bindings
(python module OCP, package cadquery-ocp) are installed.  Without them the cartesian points in the file are used only when `approximate = true`
is set: control points and construction origins are among them and a curved face may lie outside them, so by default the answer is unknown.
"""
import hashlib
import os


def available():
    try:
        import OCP.STEPControl  # noqa: F401
        return True
    except ImportError:
        return False


def exact_box(path, matrix=None):
    """(x0, y0, z0, x1, y1, z1) mm of every solid and face in the file, or None when it cannot be read."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    r = STEPControl_Reader()
    if r.ReadFile(path) != IFSelect_RetDone or not r.TransferRoots():
        return None
    shape = r.OneShape()
    if shape.IsNull():
        return None
    if matrix:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        shape = BRepBuilderAPI_Transform(shape, matrix(), True).Shape()
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    if b.IsVoid():
        return None
    lo, hi = b.CornerMin(), b.CornerMax()
    return (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z())


def _matrix(rot):
    """KiCad turns a model about X, then Y, then Z, each by minus the entered angle."""
    import math

    def make():
        from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf
        t = gp_Trsf()
        for ang, d in zip(rot, ((1, 0, 0), (0, 1, 0), (0, 0, 1))):
            s = gp_Trsf()
            s.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*d)), math.radians(-float(ang)))
            t.PreMultiply(s)
        return t
    return make


def envelope(b, base=".", tol=0.0):
    """-> (extent, z) in the footprint frame of envelope.py, or a string saying why it is unknown."""
    path = b["file"] if os.path.isabs(b["file"]) else os.path.join(base, b["file"])
    if not os.path.isfile(path):
        return f"model {b['file']} not found"
    if b.get("sha256"):
        with open(path, "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != b["sha256"]:
                return f"model {b['file']} is not the file the project approved (sha256)"
    rot, off, t = b.get("rotate") or [0, 0, 0], b.get("offset") or [0, 0, 0], float(b.get("tolerance_mm", tol))
    if available():
        box = exact_box(path, _matrix(rot) if any(rot) else None)
        if box is None:
            return f"model {b['file']} cannot be read"
    elif b.get("approximate"):
        from . import model_verify as MV
        pts = MV._rotate_xyz(MV.step_points(path), *(-float(r) for r in rot))
        if len(pts) < 8:
            return f"model {b['file']} has no usable points"
        box = tuple(f(p[i] for p in pts) for f in (min, max) for i in range(3))
    else:
        return f"model {b['file']} needs the OCP module for its exact size (pip install cadquery-ocp), or approximate = true"
    x0, y0, z0, x1, y1, z1 = box
    return ([x0 + off[0] - t, -(y1 + off[1]) - t, x1 + off[0] + t, -(y0 + off[1]) + t], [z0 + off[2] - t, z1 + off[2] + t])      # model y up, board y down
