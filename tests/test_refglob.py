"""refglob.select gives fnmatch's answer without comparing every plain name with every part (the placement
intent step took ten minutes on a 5,000-part board, two thirds of it in one line of name comparisons)."""
import fnmatch
import random

from fluxplace import intent as IT
from fluxplace import refglob as RG

REFS = [f"{k}{n}" for k in ("R", "C", "U", "TP", "r") for n in range(1, 140)] + ["J1[A]", "X?1", "Q*"]


def test_same_answer_as_fnmatch():
    rnd = random.Random(3)
    bank = REFS + ["R1*", "C?", "U[1-3]", "U[!1]*", "TP1?", "*", "", "R", "J1[[]A]", "NONE7", "r1", "[", "X?1"]
    for _ in range(300):
        gl = rnd.sample(bank, rnd.randint(0, 5))
        assert RG.select(REFS, gl) == {r for r in REFS if any(fnmatch.fnmatch(r, g) for g in gl)}
        assert RG.select(set(REFS), gl, case=True) == {r for r in REFS if any(fnmatch.fnmatchcase(r, g) for g in gl)}


def test_plain_names_are_looked_up(monkeypatch):
    calls = []
    for f in ("fnmatch", "fnmatchcase", "filter"):
        real = getattr(fnmatch, f)
        monkeypatch.setattr(fnmatch, f, lambda *a, _r=real: (calls.append(a), _r(*a))[1])
    parts = {r: {} for r in REFS}
    assert IT.match(parts, [f"R{n}" for n in range(139, 0, -1)]) == sorted(f"R{n}" for n in range(1, 140))
    assert not calls
    assert IT.match(parts, ["U13?", "R7"]) == sorted([f"U13{n}" for n in range(10)] + ["R7"])
    assert len(calls) == 1
