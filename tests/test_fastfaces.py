"""The native placer (fastplace.py, native/fastplace.rs) on boards that need both faces: parts turn over only where the constraints
allow it, and a through-hole part keeps both faces free."""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pcbgen as g
from fluxplace import geom as GM, routediag as RD
from fastkit import broken, chip, cons_of, needs_rust, one_engine, quad, solved   # noqa: F401  (one_engine: a fixture)


def crowded():
    """Parts whose courtyards need 89 % of one face of a 14 x 9 mm board."""
    return "".join(quad(f"U{k + 1}", 60 + 8 * k, 6, [f"N{k}_{j}" for j in range(8)]) for k in range(4)) + "".join(
        chip(f"R{k + 1}", 60 + 3 * k, 20, f"N{k % 4}_{k // 4}", f"N{(k + 1) % 4}_{4 + k // 4}") for k in range(16))


@needs_rust
def test_two_faces_only_where_the_constraints_allow_it(tmp_path):
    B = RD.load(g.board(tmp_path, crowded(), outline=(0, 0, 14, 9)))
    one = cons_of()
    N, sols, _r = solved(B, one, tmp_path)
    assert sols[0]["hard"] > 0 and {p["side"] for p in N["parts"].values()} == {"F.Cu"}           # one face is too small
    two = cons_of(placement={"side": {"flip_cost": 0.0, "override": {"U1": "F"}}})
    N, sols, _r = solved(B, two, tmp_path)
    assert sols[0]["hard"] == 0 and not broken(N, two), broken(N, two)
    assert {p["side"] for p in N["parts"].values()} == {"F.Cu", "B.Cu"} and N["parts"]["U1"]["side"] == "F.Cu"
    parts = list(N["parts"].values())
    assert any(GM.overlap(a["court"], b["court"], -0.1) for a in parts for b in parts if a["side"] < b["side"])     # nested on the two faces


@needs_rust
def test_a_through_hole_part_keeps_both_faces_free(tmp_path):
    post = g.fp("J1", 15, 12, [g.pad(str(k), 2.54 * k - 3.81, 0, f"N{k}_0", 1.7, 1.7, typ="thru_hole").replace('(layers "F.Cu")', '(drill 1.0) (layers "*.Cu")')
                               for k in range(4)], name="Header", locked=True, court=(-5.5, -1.5, 5.5, 1.5))
    B = RD.load(g.board(tmp_path, crowded() + post, outline=(0, 0, 30, 24)))
    cons = cons_of(placement={"side": {"flip_cost": 0.0}})
    N, sols, _r = solved(B, cons, tmp_path)
    assert B["parts"]["J1"]["tht"] and sols[0]["hard"] == 0 and not broken(N, cons)
    assert not [r for r, p in N["parts"].items() if r != "J1" and GM.overlap(p["court"], N["parts"]["J1"]["court"], -0.001)]
