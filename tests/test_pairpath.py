"""pairpath.py: the C loops give the same numbers and the same path as the Python reference in pairlay.py."""
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import numpy as np  # noqa: E402
from fluxplace import pairlay as PL, pairpath as PP  # noqa: E402


@pytest.fixture
def both(tmp_path, monkeypatch):
    if not any(map(shutil.which, ("cc", "gcc", "clang"))):
        pytest.skip("no C compiler")
    monkeypatch.setenv("FLUXPLACE_CACHE", str(tmp_path))
    monkeypatch.setattr(PP, "_LIB", None)
    assert PP.lib() is not None

    def run(fn, *a, **k):
        monkeypatch.delenv("FLUXPLACE_NATIVE", raising=False)
        native = fn(*a, **k)
        monkeypatch.setenv("FLUXPLACE_NATIVE", "0")
        return native, fn(*a, **k)
    return run


def test_path_and_field_are_identical(both):
    rng = np.random.default_rng(3)
    found = set()
    for case in range(24):
        nl, ny, nx = (1, 3)[case % 2], 90, 120
        allowed = [rng.random((ny, nx)) > 0.02 * (case % 6) for _ in range(nl)]
        for a in allowed:
            a[:, 55:60] &= rng.random((ny, 5)) > 0.8 if case % 4 < 3 else False
        layers = [f"L{k}" for k in range(nl)]
        via = {ax: rng.random((ny, nx)) > 0.5 for ax in range(4)}
        goals = {((40 + k) * nx + 110) * nl: {0: 0.2 * k, 1: 0.3, 2: 0.1} for k in range(3)}
        cells = [(0, 40 + k, 110) for k in range(3)]
        n, p = both(PL.coarse_dist, allowed, via[0] if nl > 1 else None, cells, 4, 0.1, 2.0)
        assert n.dtype == p.dtype and np.array_equal(n, p)
        H = {0: p, 1: p}
        seeds = [(0.1 * k, 0, 40, 5 + k, 0, k % 2) for k in range(4)]
        cc = [bytes(rng.integers(0, 4, nx * ny, dtype=np.uint8)) for _ in range(nl)] if case % 3 == 0 else None
        n, p = both(PL.astar, nx, ny, layers, dict(zip(layers, allowed)), via if nl > 1 else None, seeds, goals, H, 4, 3, 0.1, 0.4, 2.0,
                    50 if case == 5 else 10 ** 6, [1.0, 1.3, 1.1][:nl], cc)
        assert n == p, case
        found.add("path" if p[0] else p[1]["reason"])
    assert found == {"path", "no path", "search budget"}


def test_without_a_compiler_the_python_loops_run(tmp_path, monkeypatch):
    monkeypatch.setenv("FLUXPLACE_CACHE", str(tmp_path / "none"))
    monkeypatch.setattr(PP, "_LIB", None)
    monkeypatch.setattr(PP.shutil, "which", lambda c: None)
    assert PP.lib() is None
    assert PL.coarse_dist([np.ones((8, 8), bool)], None, [(0, 0, 0)], 4, 1.0, 1.0)[0, 0, 0] == 0.0
