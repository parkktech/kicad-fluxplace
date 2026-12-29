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


def cut_supplies(seed, nx, ny):
    """Input of nx times ny parts of 28 pins with four supplies on one layer, half of their pins anywhere on the board."""
    rng = random.Random(seed)
    w, h = nx * 9 + 6, ny * 8.5 + 6
    pins = [(f"U{a}_{b}", s * 14 + j + 1, 4.8 + a * 9 + s * 4.6, 3.9 + b * 8.5 + j * .5, a, b) for a in range(nx) for b in range(ny) for s in (0, 1) for j in range(14)]
    rng.shuffle(pins)
    at = {i: "GND" if p[1] % 7 == 0 else f"V{rng.randrange(4) if rng.random() < .5 else p[4] * 2 // nx + 2 * (p[5] * 2 // ny)}" for i, p in enumerate(pins) if p[1] % 7 == 0 or p[1] in (1, 15)}
    free, n = set(range(len(pins))) - set(at), 0
    for i, p in enumerate(pins):
        if i in free:
            free.discard(i)
            near = [k for k in sorted(free) if abs(pins[k][2] - p[2]) < 12 and abs(pins[k][3] - p[3]) < 12 and pins[k][0] != p[0]]
            if near:
                k = rng.choice(near)
                free.discard(k)
                at[i] = at[k] = f"N{n}"
                n += 1
    t = ["RULE 0.13 0.45 0.2 0.25 0.25 0.3 0.2 10 0.02"] + [f"LAYER {a} {b} 1" for a, b in (("F.Cu", "S"), ("In1.Cu", "P"), ("In2.Cu", "S"), ("In3.Cu", "S"), ("In4.Cu", "P"), ("B.Cu", "S"))]
    t += [f"LOOP {rect(w / 2, h / 2, w, h)}", "NET GND G 0.25 0.13 0 - 0"] + [f"NET V{k} P 0.25 0.13 2 - 0" for k in range(4)] + [f"NET N{k} S 0.13 0.13 0 - 0" for k in range(n)]
    t += [f"PAD {pins[q][0]} {pins[q][1]} {at[q]} 1 0 0 {pins[q][2]:.3f} {pins[q][3]:.3f} {rect(pins[q][2], pins[q][3], 1, .25)}" for q in sorted(at)]
    return "\n".join(t) + "\n"


@needs_rust
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_supply_cut_into_pieces_is_joined_by_tracks(tmp_path, seed):
    """Four supplies on one layer, half of their pins anywhere on the board: their areas cannot all be of one piece. Every pin had its
    via and looked for the main piece near by, so whole groups stayed apart. The pieces are now joined by tracks from via to via."""
    txt = tmp_path / "in.txt"
    txt.write_text(cut_supplies(seed, 6, 5))
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=4", "secs=20", "seed=1"], capture_output=True, text=True).stdout
    apart = sum(int(k) - 1 for k in re.findall(r"^open (?:V\d|GND) (\d+) pieces", p, re.M))
    assert apart <= 3 and " rule_errors 0 " in p and " conflicts 0 " in p, p[-3000:]


@needs_rust
@pytest.mark.parametrize("seed", [1, 3, 5])
def test_every_piece_of_a_supply_is_known_to_the_repair(tmp_path, seed):
    """Six supplies of 4 A with three large pads each on two planes: their areas cut each other. The vias at the large pads and layer
    changes of a net counted as joined to each other wherever they stood, so pads whose areas never met passed for one piece: the repair
    did not hear of them, and only the last count found them open (three or four here, none of them reported before)."""
    rng, w, h = random.Random(seed), 48, 32
    t = ["RULE 0.13 0.45 0.2 0.25 0.25 0.3 0.2 10 0.02"]
    t += [f"LAYER {a} {b} 1" for a, b in (("F.Cu", "S"), ("In1.Cu", "P"), ("In2.Cu", "S"), ("In3.Cu", "P"), ("In4.Cu", "S"), ("B.Cu", "S"))]
    t += [f"LOOP {rect(w / 2, h / 2, w, h)}", "NET GND G 0.2 0.2 0 - 0"]
    t += [f"NET V{i} P 0.2 0.2 4 - 0" for i in range(6)] + [f"NET N{i} S 0.13 0.13 0 - 0" for i in range(120)]
    cells = [(4 + 6 * i, 4 + 6 * j) for i in range(7) for j in range(5)]
    rng.shuffle(cells)
    cells = cells[:18]
    for n, (x, y) in enumerate(cells):
        t += [f"PAD Q{n} 1 V{n // 3} 1 0 0 {x} {y} {rect(x, y, 3, 2.4)}", f"PAD Q{n} 2 GND 1 0 0 {x} {y + 2.2} {rect(x, y + 2.2, .8, .8)}"]
    for i in range(120):
        for r, m in (("A", 1), ("B", 32)):
            while True:
                x, y = round(rng.uniform(1.5, w - 1.5), 1), round(rng.uniform(1.5, h - 1.5), 1)
                if m > 1 or all(abs(x - a) > 2.4 or abs(y - b - .5) > 3 for a, b in cells):
                    break
            t.append(f"PAD {r}{i} 1 N{i} {m} 0 0 {x} {y} {rect(x, y, .4, .4)}")
    txt = tmp_path / "in.txt"
    txt.write_text("\n".join(t) + "\n")
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=1", "secs=12", "seed=1"], capture_output=True, text=True).stdout
    apart = {n: int(k) - 1 for n, k in re.findall(r"^open (V\d) (\d+) pieces", p, re.M)}
    told = re.findall(r"^sealed (V\d) ", p, re.M)
    assert all(k <= told.count(n) for n, k in apart.items()), (apart, told)
    assert " rule_errors 0 " in p and " conflicts 0 " in p, p[-3000:]


@needs_rust
@pytest.mark.parametrize("seed", [1, 2])
def test_a_walled_in_pin_does_not_keep_the_rest_of_its_net_apart(tmp_path, seed):
    """Nets of 2 to 6 pins, one pin in 25 between two pads that leave it no way out. The repair laid a net whole or not at all, so the
    other pins of such a net stayed open too, with free ground between them."""
    rng, nx, ny = random.Random(seed), 5, 4
    w, h = nx * 9 + 6, ny * 8.5 + 6
    pins = [(f"U{a}_{b}", s * 14 + j + 1, 4.8 + a * 9 + s * 4.6, 3.9 + b * 8.5 + j * .5) for a in range(nx) for b in range(ny) for s in (0, 1) for j in range(14)]
    rng.shuffle(pins)
    free, nets = set(range(len(pins))), []
    for i, p in enumerate(pins):
        if i in free:
            free.discard(i)
            near = [k for k in sorted(free) if abs(pins[k][2] - p[2]) < 13 and abs(pins[k][3] - p[3]) < 13]
            more = rng.sample(near, min(len(near), rng.choice((1, 1, 2, 3, 4, 5))))
            free -= set(more)
            if more:
                nets.append([i] + more)
    t = ["RULE 0.13 0.45 0.2 0.25 0.25 0.3 0.2 10 0.02"] + [f"LAYER {n} S 1" for n in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")] + [f"LOOP {rect(w / 2, h / 2, w, h)}"]
    t += [f"NET N{n} S 0.13 0.13 0 - 0" for n in range(len(nets))]
    t += [f"PAD {pins[q][0]} {pins[q][1]} N{n} 1 0 0 {pins[q][2]:.3f} {pins[q][3]:.3f} {rect(pins[q][2], pins[q][3], 1, .25)}" for n, e in enumerate(nets) for q in e]
    shut = rng.sample(range(len(pins)), len(pins) // 25)
    t += [f"PAD W{q} {k} - 1 0 0 {pins[q][2] + x:.3f} {pins[q][3]:.3f} {rect(pins[q][2] + x, pins[q][3], .1, .8)}" for q in shut for k, x in enumerate((-.68, .68))]
    txt = tmp_path / "in.txt"
    txt.write_text("\n".join(t) + "\n")
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=4", "secs=20", "seed=1"], capture_output=True, text=True).stdout
    left = int(re.search(r"^result .* open (\d+)", p, re.M)[1])
    assert left <= len(shut) + 6 and " rule_errors 0 " in p and " conflicts 0 " in p, p[-3000:]


@needs_rust
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_board_crowded_on_both_sides_uses_the_layers_inside(tmp_path, seed):
    """Small parts on both faces, a third of the pins on supplies with their via beside them, four signal layers inside. Tracks that only
    passed by filled the outer layers and shut in the pins between them, while the layers inside stayed empty."""
    rng, n, pitch = random.Random(seed), 9, 3.4
    w = n * pitch + 4
    pins, vias = [], {}
    for side in (0, 1):
        for a in range(n):
            for b in range(n):
                x, y = 2 + (a + .5) * pitch, 2 + (b + .5) * pitch
                if rng.random() < .75:
                    x, y, up = x + rng.uniform(-.6, .6), y + rng.uniform(-.6, .6), rng.random() < .5
                    at = [(x - .5 * (not up), y - .5 * up, .5, .55), (x + .5 * (not up), y + .5 * up, .5, .55)]
                else:
                    at = [(x + s * 1.1, y + (j - 1.5) * .65, .9, .35) for s in (-1, 1) for j in range(4)]
                pins += [(f"U{side}_{a}_{b}", k + 1, side, *p) for k, p in enumerate(at)]
    used = [(p[3], p[4], .45) for p in pins]
    for i, p in enumerate(pins):
        for _ in range(12 if rng.random() < .35 else 0):
            q = (p[3] + rng.choice((-1, 1)) * rng.uniform(.65, 1.1), p[4] + rng.uniform(-.3, .3))
            if all((q[0] - x) ** 2 + (q[1] - y) ** 2 >= (.3 + r) ** 2 for x, y, r in used):
                vias[i] = q
                used.append((*q, .3))
                break
    free, nets = set(range(len(pins))) - set(vias), []
    for i in rng.sample(sorted(free), len(free)):
        if i in free:
            free.discard(i)
            p, d = pins[i], w if rng.random() < .2 else 7
            near = [k for k in sorted(free) if abs(pins[k][3] - p[3]) < d and abs(pins[k][4] - p[4]) < d and pins[k][0] != p[0]]
            more = rng.sample(near, min(len(near), rng.choice((1, 1, 1, 2, 2, 3, 4))))
            free -= set(more)
            if more:
                nets.append([i] + more)
    t = ["RULE 0.13 0.45 0.2 0.25 0.25 0.3 0.2 10 0.02"] + [f"LAYER {k} S 1" for k in ("F.Cu", "In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu", "B.Cu")]
    t += [f"LOOP {rect(w / 2, w / 2, w, w)}"] + [f"NET N{k} S 0.13 0.13 0 - 0" for k in range(len(nets))]
    owner = {q: f"N{k}" for k, e in enumerate(nets) for q in e} | {q: "-" for q in vias}
    t += [f"PAD {pins[q][0]} {pins[q][1]} {net} {32 if pins[q][2] else 1} 0 0 {pins[q][3]:.3f} {pins[q][4]:.3f} {rect(*pins[q][3:])}" for q, net in owner.items()]
    t += [f"PAD V{i} 1 - 63 0.2 0 {x:.3f} {y:.3f} {rect(x, y, .4, .4)}" for i, (x, y) in vias.items()]
    txt = tmp_path / "in.txt"
    txt.write_text("\n".join(t) + "\n")
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=4", "secs=25", "seed=1"], capture_output=True, text=True).stdout
    left = int(re.search(r"^result .* open (\d+)", p, re.M)[1])
    print("open", left, "of", sum(len(e) - 1 for e in nets))
    assert left <= 12 and " rule_errors 0 " in p and " conflicts 0 " in p, p[-3000:]


@needs_rust
def test_one_jam_does_not_give_back_the_supply_pins_that_were_joined(tmp_path):
    """The pins that vias cut off from their area were laid anew all at once on a large board, and the whole result was judged as one: a few in
    conflict and everything went back, 65 pins cut off before and 64 after. Each pin is judged for itself first now: 64 before and 33 after."""
    txt = tmp_path / "in.txt"
    txt.write_text(cut_supplies(1, 9, 9))                                   # more than 2,000 pads
    p = subprocess.run([AR.binary(), str(txt), str(tmp_path / "out"), "threads=2", "secs=60", "seed=1"], capture_output=True, text=True).stdout
    cut = {}
    for k, n in re.findall(r"^areas (\d+): \d+ (?:bridges, \d+ )?pieces, (\d+) pins cut off", p, re.M):
        cut[int(k)] = int(n)                                                # the last count of each round
    assert cut[0] > 40 and cut[1] < 0.75 * cut[0], (cut, p[-3000:])
    assert " rule_errors 0 " in p and " conflicts 0 " in p and " open 0 " in p, p[-3000:]
