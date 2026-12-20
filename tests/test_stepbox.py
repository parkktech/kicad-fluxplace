"""A model file as an envelope: the exact box, KiCad's rotation sense, and 'unknown' when the size cannot be known."""
import hashlib
import shutil
import subprocess

import pcbgen as g
import pytest

from fluxplace import constraints as C, envelope as EN, routediag as RD, stepbox as SX

needs_occ = pytest.mark.skipif(not SX.available(), reason="OCP (cadquery-ocp) not installed")


def step(path, *boxes, cyl=None):
    """A STEP file of axis-aligned boxes (x0, y0, z0, x1, y1, z1) and one cylinder (r, h) at the origin."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    w = STEPControl_Writer()
    for b in boxes:
        w.Transfer(BRepPrimAPI_MakeBox(gp_Pnt(*b[:3]), gp_Pnt(*b[3:])).Shape(), STEPControl_AsIs)
    if cyl:
        w.Transfer(BRepPrimAPI_MakeCylinder(*cyl).Shape(), STEPControl_AsIs)
    w.Write(str(path))
    return str(path)


@needs_occ
def test_exact_box_tolerance_and_offset(tmp_path):
    step(tmp_path / "m.step", (0, 0, 0, 4, 2, 1), (4, 0, 0, 10, 1, 7))
    x, z = SX.envelope({"file": "m.step", "offset": [1, 2, 3], "tolerance_mm": 0.1}, str(tmp_path))
    assert x == pytest.approx([0.9, -4.1, 11.1, -1.9], abs=1e-3) and z == pytest.approx([2.9, 10.1], abs=1e-3)
    step(tmp_path / "c.step", cyl=(3.0, 5.0))
    x, z = SX.envelope({"file": "c.step"}, str(tmp_path))
    assert x == pytest.approx([-3, -3, 3, 3], abs=1e-3) and z == pytest.approx([0, 5], abs=1e-3)      # a round body: no vertex lies at x = -3


@needs_occ
@pytest.mark.parametrize("rot", [(90, 0, 0), (0, 90, 0), (0, 0, 90), (90, 90, 0), (30, 0, 45)])
def test_rotation_is_the_one_kicad_exports(tmp_path, rot):
    cli = shutil.which("kicad-cli")
    if not cli:
        pytest.skip("no kicad-cli")
    m = step(tmp_path / "m.step", (0, 0, 0, 5, 2, 1))
    p = tmp_path / "b.kicad_pcb"
    p.write_text(f"""(kicad_pcb (version 20241229) (generator "t") (general (thickness 1.6)) (paper "A4")
 (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
 (gr_rect (start 0 0) (end 40 40) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))
 (footprint "t:U" (layer "F.Cu") (at 20 20) (property "Reference" "U1" (at 0 0) (layer "F.SilkS"))
  (model "{m}" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz {rot[0]} {rot[1]} {rot[2]})))))""")
    out = tmp_path / "o.step"
    r = subprocess.run([cli, "pcb", "export", "step", "--no-board-body", "--user-origin", "20x20mm", "-o", str(out), str(p)], capture_output=True, text=True)
    assert out.exists(), r.stdout + r.stderr
    want = SX.exact_box(str(out))
    x, z = SX.envelope({"file": m, "rotate": list(rot)})
    assert [x[0], -x[3], x[2], -x[1]] == pytest.approx([want[0], want[1], want[3], want[4]], abs=0.01)
    assert z[1] - z[0] == pytest.approx(want[5] - want[2], abs=0.01)


@needs_occ
def test_a_model_becomes_an_envelope_of_the_board(tmp_path):
    step(tmp_path / "m.step", (-2, -2, 0, 2, 2, 25))
    p = g.board(tmp_path, g.fp("U1", 20, 20, [g.pad("1", 0, 0, "N1")], court=(-3, -3, 3, 3)))
    (tmp_path / "c.toml").write_text("""[enclosure]
inner_height_mm = 30.0
board_bottom_mm = 6.0
board_thickness_mm = 1.6
[enclosure.part.U1]
body = {file = "m.step"}
""")
    f = EN.findings(RD.load(p), C.load(str(tmp_path / "c.toml")))                  # found next to the constraints file, not in the cwd
    assert [x["msg"] for x in f] == ["U1 body reaches 32.60 mm, the lid is at 30.00 mm"]


def test_what_cannot_be_measured_is_said(tmp_path, monkeypatch):
    assert "not found" in SX.envelope({"file": "no.step"}, str(tmp_path))
    f = tmp_path / "m.step"
    f.write_text("".join(f"#{i}=CARTESIAN_POINT('',({x}.,{y}.,{z}.));\n" for i, (x, y, z) in enumerate(((a, b, c) for a in (0, 5) for b in (0, 2) for c in (0, 1)), 1)))
    assert "approved" in SX.envelope({"file": "m.step", "sha256": "0" * 64}, str(tmp_path))
    ok = {"file": "m.step", "sha256": hashlib.sha256(f.read_bytes()).hexdigest(), "approximate": True, "rotate": [90, 0, 0]}
    monkeypatch.setattr(SX, "available", lambda: False)
    assert "OCP" in SX.envelope({"file": "m.step"}, str(tmp_path))
    x, z = SX.envelope(ok, str(tmp_path))
    assert x == pytest.approx([0, -1, 5, 0], abs=1e-6) and z == pytest.approx([-2, 0], abs=1e-6)
