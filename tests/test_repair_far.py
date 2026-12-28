"""The way of a long connection: how far the search on free ground looks before it gives up."""
import random
import re
import shutil
import subprocess

import pytest

from fluxplace import autoroute as AR

needs_rust = pytest.mark.skipif(not (shutil.which("rustc") or AR.binary()), reason="no rustc")


def rect(x, y, w, h):
    return f"4 {x-w/2:.3f} {y-h/2:.3f} {x+w/2:.3f} {y-h/2:.3f} {x+w/2:.3f} {y+h/2:.3f} {x-w/2:.3f} {y+h/2:.3f}"


@needs_rust
@pytest.mark.parametrize("seed", [1, 2])
def test_a_long_connection_is_not_given_up_for_its_length(tmp_path, seed):
    """Fourteen nets across a board of 110 mm, with walls that leave one end open. The steps of the search on free ground were the same
    for 2 mm and for 100 mm, so every long net that was taken out stayed open with most of the board free."""
    rng, n, w, h = random.Random(seed), 14, 110, 50
    t = ["RULE 0.1 0.45 0.2 0.2 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(w / 2, h / 2, w, h)}"]
    t += [f"NET N{i} S 0.2 0.2 0 - 0" for i in range(n)] + [f"NET X{k} S 0.2 0.2 0 - 0" for k in range(8)]
    for s, x in enumerate((3, w - 3)):
        for j, i in enumerate(rng.sample(range(n), n)):
            y = 3 + j * (h - 6) / (n - 1)
            t.append(f"PAD U{s} {j} N{i} 1 0 0 {x} {y:.3f} {rect(x, y, .6, .4)}")
    for k in range(8):
        x, y = 12 + k * 12, h / 2 + (-1) ** k * 3
        t.append(f"PAD W{k} 1 X{k} 3 0 0 {x} {y} {rect(x, y, 1, h - 7)}")
    txt = tmp_path / "in.txt"
    txt.write_text("\n".join(t) + "\n")
    # one round only: the nets lie on each other and all but one are taken out
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=2", "secs=40", "seed=1", "iters=1"], capture_output=True, text=True).stdout
    out, laid = map(int, re.search(r"lifted: (\d+) connections .*, (\d+) of them laid again", p).groups())
    left = int(re.search(r"^result .* open (\d+)", p, re.M)[1])
    assert out >= 10 and laid > 0 and left <= out - 5 and " rule_errors 0 " in p, p[-2000:]


@needs_rust
def test_threads_that_repair_side_by_side_leave_no_net_on_another(tmp_path):
    """A thread that gave a try up put the nets it had moved back where they were, also when another thread had built there in the
    meantime: a clean search came out with hundreds of clearance errors. The ground of a moved net is held until its try is decided."""
    rng, nx, ny = random.Random(3), 9, 8
    w, h = nx * 9 + 6, ny * 8.5 + 6
    pins = [(f"U{a}_{b}", s * 14 + j + 1, 4.8 + a * 9 + s * 4.6, 3.9 + b * 8.5 + j * .5) for a in range(nx) for b in range(ny) for s in (0, 1) for j in range(14)]
    rng.shuffle(pins)
    free, nets = set(range(len(pins))), []
    for i, p in enumerate(pins):
        if i in free:
            free.discard(i)
            near = [k for k in sorted(free) if abs(pins[k][2] - p[2]) < 15 and abs(pins[k][3] - p[3]) < 15 and pins[k][0] != p[0]]
            some = sorted(free) if rng.random() < .45 else near
            if some:
                k = rng.choice(some)
                free.discard(k)
                nets.append((i, k))
    t = ["RULE 0.13 0.45 0.2 0.25 0.25 0.3 0.2 10 0.02", "LAYER F.Cu S 1", "LAYER In1.Cu S 1", "LAYER B.Cu S 1", f"LOOP {rect(w / 2, h / 2, w, h)}"]
    t += [f"NET N{n} S 0.13 0.13 0 - 0" for n in range(len(nets))]
    t += [f"PAD {pins[q][0]} {pins[q][1]} N{n} 1 0 0 {pins[q][2]:.3f} {pins[q][3]:.3f} {rect(pins[q][2], pins[q][3], 1, .25)}" for n, e in enumerate(nets) for q in e]
    txt = tmp_path / "in.txt"
    txt.write_text("\n".join(t) + "\n")
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=6", "secs=70", "seed=1", "iters=6"], capture_output=True, text=True).stdout
    tried = int(re.search(r"\(\d+ of (\d+) tries kept\)", p)[1])
    assert tried > 100 and " rule_errors 0 " in p and " conflicts 0 " in p, p[-3000:]
    assert set(re.findall(r"(\d+) nets lay on each other", p)) == {"0"}, p[-3000:]
