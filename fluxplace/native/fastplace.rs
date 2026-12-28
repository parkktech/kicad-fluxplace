// fastplace: simulated annealing of a whole placement (position, 90 degree turns, side) on both faces of a board.
//
// usage: fastplace IN OUT starts=8 threads=4 moves=4000000 seed=1 cap=120 plan=0 jam=0 tidy=-1
// IN is a text file written by fluxplace/fastplace.py (one record per line, see `read`); OUT lists every start, cheapest first.
//
// Overlaps are priced, not forbidden, while the search is warm: on a full board two parts can only trade places through each other.
// The price rises as the search cools, and `settle` seats what still collides.  A start is bound by its number of moves, never by the
// clock, and has its own random stream: the same input and seed give the same result with any number of threads.
//
// A tournament names its own starts (START records): where each one begins and how it weighs channel room, pin escape room and crossed
// connections.  Without them start 0 improves the input and the others begin warm or scattered, all with the plain price.
// A spring start (kind 3) lays the free parts out by their nets and the room on each face first; the search that follows is cool
// and moves short, so that it seats that layout and does not dissolve it.
//
// With `plan=CELLS` (and a PLAN record) the traces of every start's placement are laid on a grid of one track pitch, over all signal
// layers, with vias: nets that collide are laid again at a rising price until none collides, the faults fall no more, or CELLS cells
// were looked at.  The best round is kept and measured as real copper by a separate check (`exact`).  The plan changes no placement.
//
// With `tidy=MM` (0 or more) neatness is a rule of its own, after all the others.  Like parts that stand in a row go on one line
// at an even pitch, each move only where it breaks no rule and costs at most MM per part, less where the board is full.  A board
// with circuits that repeat (a chip with the same small parts on the same pins, more than once) is searched a second time from
// the same start with those circuits tied to one arrangement: a block moves as one, a small part moves alike in every block.
// That result is taken only when it breaks no rule more and is no dearer than the free one plus the same allowance; the free
// search is the same, move for move, with and without.  The figures of neatness are written for every start (NEAT).
use std::collections::{BTreeMap, HashSet};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

type Rect = [f64; 4];

const FRONT: u8 = 1;
const BACK: u8 = 2;
const ALLOWANCE: f64 = 1.0; // price of 1 mm2 of another part in the escape room of a pin row
const FAR: f64 = 40.0; // price per mm beyond a hard limit
const LATE: f64 = 4.0; // the same for a soft limit
const SPRUNG: (f64, f64) = (4.0, 0.03); // after a spring start: how warm the search begins, and its longest move as a part of the board
const IMPROVE: (f64, f64) = (2.0, 0.5); // the same for a board that is improved: the input, or a result searched on with tied circuits
const TIED: usize = 4; // the search with the circuits that repeat as one moves one part for this many moves of the free search
const CROWD: f64 = 10.0; // price per mm of track pitch above what a cell can carry in one direction

/// A pad (or a drilled hole, with `ex` = radius) relative to the origin of its part, as the part stands on the input board.
#[derive(Clone, Copy)]
struct Pad {
    part: usize,
    x: f64,
    y: f64,
    ex: f64,
    ey: f64,
    layers: u8,
    net: i64,
}

/// How one start weighs the soft prices (1 = the plain price; `cross` = mm per crossed pair of connections, 0 = not counted).
#[derive(Clone, Copy)]
struct Tune {
    crowd: f64,
    cross: f64,
    allow: f64,
}

const PLAIN: Tune = Tune { crowd: 1.0, cross: 0.0, allow: 1.0 };

struct Part {
    fixed: bool,
    can_flip: bool,
    x: f64,
    y: f64,
    court: Rect,
    room: Rect,
    edge: Rect,
    body: u8,
    sides: u8,
    pads: Vec<usize>,
    holes: Vec<Pad>,
    forbid: [Vec<Rect>; 2],
    nets: Vec<usize>,
    links: Vec<usize>,
    aways: Vec<usize>,
    edges: Vec<usize>,
    needs: Vec<usize>,
    watch: Rect, // around the rectangles of its needs
    span: Rect,  // around its copper and its holes with their clearance
}

/// Of `rects` (relative to the part, like its pads) at least `need` must be free: inside the outline, without copper of another net and
/// without a hole of another part on `layers`.  The sides of a pad its copper area reaches it through, or the places for the via it needs.
struct Need {
    part: usize,
    net: i64,
    need: usize,
    layers: u8,
    rects: Vec<Rect>,
    watch: Rect, // around them
    at: usize,   // of the counter of its first rectangle
    group: usize,
    side: u8, // the face of its pad (as the part stands in the file), for a group that is asked for only on both faces
}

/// Needs that are counted together: the free rectangles of all of them are one sum.
struct Group {
    needs: Vec<usize>,
    faces: bool, // asked for only while its pads lie on both faces of the board
}

/// A heavy supply from its source to one load.  The copper between the two needs `width`; what other parts put in its way takes from
/// it.  Counted in straight lanes from end to end, up to `width` to either side of the line between the two.
struct Way {
    ends: [(usize, f64, f64, u8); 2], // part, the middle of its pads of the net (relative to the part), their layers
    net: i64,
    width: f64,
    weight: f64,
}

struct Net {
    weight: f64,
    width: f64,
    limit: f64,
    late: f64,
    gap: f64, // the clearance of its net class; 0: the board's
    pads: Vec<usize>,
}

/// A rule area that allows no tracks or no vias (BAR record), as the board draws it.
struct Bar {
    tracks: bool, // no track may touch it on its layers
    vias: bool,   // no via may touch it
    layers: u32,  // the planner's layers it lies on
    pts: Vec<(f64, f64)>,
}

/// The distance of the point `p` from the line `a`-`z`.
fn off(p: (f64, f64), a: (f64, f64), z: (f64, f64)) -> f64 {
    let (dx, dy) = (z.0 - a.0, z.1 - a.1);
    let t = (((p.0 - a.0) * dx + (p.1 - a.1) * dy) / (dx * dx + dy * dy).max(1e-12)).clamp(0.0, 1.0);
    (p.0 - a.0 - t * dx).hypot(p.1 - a.1 - t * dy)
}

impl Bar {
    fn inside(&self, p: (f64, f64)) -> bool {
        let (n, mut odd) = (self.pts.len(), false);
        for i in 0..n {
            let (a, z) = (self.pts[i], self.pts[(i + 1) % n]);
            if (a.1 > p.1) != (z.1 > p.1) && p.0 < a.0 + (p.1 - a.1) / (z.1 - a.1) * (z.0 - a.0) {
                odd = !odd;
            }
        }
        odd
    }

    /// How far the line `a`-`z` is from the area: 0 when an end lies in it or it crosses the border.
    fn far(&self, a: (f64, f64), z: (f64, f64)) -> f64 {
        if self.inside(a) || self.inside(z) {
            return 0.0;
        }
        let side = |p: (f64, f64), q: (f64, f64), r: (f64, f64)| (q.0 - p.0) * (r.1 - p.1) - (q.1 - p.1) * (r.0 - p.0);
        let n = self.pts.len();
        (0..n).fold(f64::MAX, |m, i| {
            let (c, d) = (self.pts[i], self.pts[(i + 1) % n]);
            if side(a, z, c) * side(a, z, d) < 0.0 && side(c, d, a) * side(c, d, z) < 0.0 {
                return 0.0;
            }
            m.min(off(a, c, d)).min(off(z, c, d)).min(off(c, a, z)).min(off(d, a, z))
        })
    }
}

/// Parts that belong near each other: the length is the sum over the steps of the closest pad pair of each step.
struct Link {
    limit: f64,
    weight: f64,
    hard: bool,
    same_side: bool,
    steps: Vec<Vec<(usize, usize)>>,
}

struct Away {
    min: f64,
    hard: bool,
    grow: f64, // ROOM: the courtyards of `b` grown by this much (a keep-out round a part that may move goes with it)
    a: Vec<usize>,
    b: Vec<usize>,
}

#[derive(Default)]
struct Board {
    pad_gap: f64,
    hole_gap: f64,
    margin: f64,
    layers: f64,
    grid: f64,
    bbox: Rect,
    plain: bool,
    segs: Vec<Rect>,
    parts: Vec<Part>,
    pads: Vec<Pad>,
    nets: Vec<Net>,
    links: Vec<Link>,
    aways: Vec<Away>,
    clusters: Vec<Vec<usize>>,
    needs: Vec<Need>,
    needy: Vec<usize>, // the parts that have needs
    groups: Vec<Group>,
    named: Vec<(i64, usize)>, // the groups the input names: its number, ours
    ways: Vec<Way>,
    slots: usize,
    free: HashSet<(usize, usize)>,
    movable: Vec<usize>,
    wire: Option<Wire>,  // PLAN record: the rules the trace planner lays by
    taps: Vec<usize>,    // TAP records: pads that reach their net through a via
    laid: Vec<Drawn>,    // LAID records: the traces of an earlier plan, to begin the next one from
    bars: Vec<Bar>,      // BAR records: the rule areas without tracks or vias
    families: Vec<Vec<Block>>, // the circuits that repeat, see `families`
    starts: Vec<(u8, Tune)>, // START records: 0 = improve the input, 1 = warm, 2 = scattered, 3 = spring
    edges: Vec<(usize, usize, usize)>, // the straight connections of the small signal nets: pad, pad, net
    bin: f64,
    bx: usize,
    by: usize,
    cell: f64,
    share: f64, // part of a cell's width that tracks in one direction can use on one layer
    nx: usize,
    ny: usize,
}

/// A family of circuits that repeat, given one arrangement: each block moves as one, and a small part moves in all of them alike.
#[derive(Clone)]
struct Tie {
    chips: Vec<usize>,      // per block
    slots: Vec<Vec<usize>>, // per seat of the arrangement: the small part that has it in each block
}

/// A pose turned about the origin of `h` (`turn` 0 and 1: a quarter turn one way and the other; else none), then shifted.
fn swung(h: Pose, q: Pose, turn: usize, dx: f64, dy: f64) -> Pose {
    let (x, y, t) = match turn {
        0 => (q.y - h.y, h.x - q.x, 1),
        1 => (h.y - q.y, q.x - h.x, 3),
        _ => (q.x - h.x, q.y - h.y, 0),
    };
    Pose { x: h.x + x + dx, y: h.y + y + dy, turn: (q.turn + t) & 3, flip: q.flip }
}

/// Where a part stands: origin, quarter turns after the optional flip, and whether it changed side.
#[derive(Clone, Copy, PartialEq)]
struct Pose {
    x: f64,
    y: f64,
    turn: u8,
    flip: bool,
}

/// Rule violations (mm or mm2, 0 = legal) and everything else (weighted mm).
#[derive(Clone, Copy, Default)]
struct Cost {
    hard: f64,
    soft: f64,
}

impl Cost {
    fn add(&mut self, o: Cost) {
        self.hard += o.hard;
        self.soft += o.soft;
    }
    fn total(&self, price: f64) -> f64 {
        self.hard * price + self.soft
    }
}

/// xorshift64* random numbers.
struct Rng(u64);

impl Rng {
    fn new(seed: u64) -> Rng {
        let mut z = seed.wrapping_add(0x9E37_79B9_7F4A_7C15);
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        Rng((z ^ (z >> 31)) | 1)
    }
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }
    fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }
    fn below(&mut self, n: usize) -> usize {
        ((self.next() >> 32) as usize) % n.max(1)
    }
    fn spread(&mut self, r: f64) -> f64 {
        (self.unit() * 2.0 - 1.0) * r
    }
}

/// A point of a part after its flip (left / right) and its quarter turns.
fn turned(x: f64, y: f64, p: Pose) -> (f64, f64) {
    let x = if p.flip { -x } else { x };
    match p.turn & 3 {
        0 => (x, y),
        1 => (y, -x),
        2 => (-x, -y),
        _ => (-y, x),
    }
}

/// A rectangle of a part at a pose, in board coordinates.
fn placed(r: &Rect, p: Pose) -> Rect {
    let (ax, ay) = turned(r[0], r[1], p);
    let (bx, by) = turned(r[2], r[3], p);
    [p.x + ax.min(bx), p.y + ay.min(by), p.x + ax.max(bx), p.y + ay.max(by)]
}

/// Copper or body sides after a flip.
fn swapped(m: u8, flip: bool) -> u8 {
    if flip {
        ((m & FRONT) << 1) | ((m & BACK) >> 1)
    } else {
        m
    }
}

/// How far two rectangles reach into each other in x and y (negative = the gap).
fn reach(a: &Rect, b: &Rect) -> (f64, f64) {
    (a[2].min(b[2]) - a[0].max(b[0]), a[3].min(b[3]) - a[1].max(b[1]))
}

/// Price of a forbidden overlap: a step, the way out, and the area.
fn clash(a: &Rect, b: &Rect) -> f64 {
    let (x, y) = reach(a, b);
    if x > 0.001 && y > 0.001 {
        0.5 + x.min(y) + 0.3 * x * y
    } else {
        0.0
    }
}

/// Distance between two rectangles, 0 when they touch.
fn gap(a: &Rect, b: &Rect) -> f64 {
    let (x, y) = reach(a, b);
    let (x, y) = ((-x).max(0.0), (-y).max(0.0));
    (x * x + y * y).sqrt()
}

/// True when a segment passes through a rectangle.
fn crosses(s: &Rect, r: &Rect) -> bool {
    let (dx, dy) = (s[2] - s[0], s[3] - s[1]);
    let (mut lo, mut hi) = (0.0f64, 1.0f64);
    for (p, q) in [(-dx, s[0] - r[0]), (dx, r[2] - s[0]), (-dy, s[1] - r[1]), (dy, r[3] - s[1])] {
        if p == 0.0 {
            if q < 0.0 {
                return false;
            }
        } else if p < 0.0 {
            lo = lo.max(q / p);
        } else {
            hi = hi.min(q / p);
        }
    }
    lo < hi
}

/// True when two rectangles share area.
fn meet(a: &Rect, b: &Rect) -> bool {
    a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3]
}

/// True when two segments (x0, y0, x1, y1) cross each other away from their ends.
fn cut(a: &Rect, b: &Rect) -> bool {
    if a[0].min(a[2]) > b[0].max(b[2]) || b[0].min(b[2]) > a[0].max(a[2]) || a[1].min(a[3]) > b[1].max(b[3]) || b[1].min(b[3]) > a[1].max(a[3]) {
        return false;
    }
    let side = |s: &Rect, x: f64, y: f64| (s[2] - s[0]) * (y - s[1]) - (s[3] - s[1]) * (x - s[0]);
    side(a, b[0], b[1]) * side(a, b[2], b[3]) < -1e-9 && side(b, a[0], a[1]) * side(b, a[2], a[3]) < -1e-9
}

impl Board {
    /// Price of a rectangle that must lie inside the outline, `margin` away from it.
    fn outside(&self, r: &Rect) -> f64 {
        let (m, b) = (self.margin - 1e-6, &self.bbox);
        let over = (b[0] + m - r[0]).max(0.0) + (b[1] + m - r[1]).max(0.0) + (r[2] - b[2] + m).max(0.0) + (r[3] - b[3] + m).max(0.0);
        if over > 0.0 {
            return 1.0 + over * 2.0;
        }
        if self.plain {
            return 0.0;
        }
        let wide = [r[0] - m, r[1] - m, r[2] + m, r[3] + m];
        let hits = self.segs.iter().filter(|s| crosses(s, &wide)).count();
        if hits > 0 {
            return 2.0 + (hits as f64).min(8.0) * 0.25 + 0.1 * (r[2] - r[0]).min(r[3] - r[1]);
        }
        if self.within((r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0) {
            0.0
        } else {
            6.0 + 0.3 * (r[2] - r[0]) * (r[3] - r[1])
        }
    }

    /// True when a point lies inside the outline.
    fn within(&self, cx: f64, cy: f64) -> bool {
        let mut inside = false;
        for s in &self.segs {
            if (s[1] > cy) != (s[3] > cy) && cx < s[0] + (cy - s[1]) * (s[2] - s[0]) / (s[3] - s[1]) {
                inside = !inside;
            }
        }
        inside
    }
}

/// The parts by the squares of the board their box covers, so that a move is priced against the parts around it and not against all.
struct Mesh {
    at: (f64, f64),
    d: f64,
    nx: usize,
    ny: usize,
    cells: Vec<Vec<u32>>,
    lies: Vec<Option<[usize; 4]>>, // per part: the squares it is noted in, both ends included
}

impl Mesh {
    fn new(b: &Board) -> Mesh {
        let (n, r) = (b.parts.len(), &b.bbox);
        let (w, h) = ((r[2] - r[0]).max(1.0), (r[3] - r[1]).max(1.0));
        let d = (2.0 * w * h / n.max(1) as f64).sqrt().max(0.5).max(w.max(h) / 400.0);
        let (nx, ny) = ((w / d) as usize + 1, (h / d) as usize + 1);
        Mesh { at: (r[0], r[1]), d, nx, ny, cells: vec![vec![]; nx * ny], lies: vec![None; n] }
    }

    /// The squares under a box; what lies off the board counts to the squares at its edge.
    fn under(&self, r: &Rect) -> [usize; 4] {
        let f = |v: f64, at: f64, n: usize| (((v - at) / self.d).max(0.0) as usize).min(n - 1);
        [f(r[0], self.at.0, self.nx), f(r[1], self.at.1, self.ny), f(r[2], self.at.0, self.nx), f(r[3], self.at.1, self.ny)]
    }

    fn put(&mut self, i: usize, r: &Rect) {
        let new = self.under(r);
        if self.lies[i] == Some(new) {
            return;
        }
        if let Some(q) = self.lies[i].replace(new) {
            for y in q[1]..=q[3] {
                for c in &mut self.cells[y * self.nx + q[0]..=y * self.nx + q[2]] {
                    let k = c.iter().position(|&j| j as usize == i).expect("a part is noted where it lies");
                    c.swap_remove(k);
                }
            }
        }
        for y in new[1]..=new[3] {
            self.cells[y * self.nx + new[0]..=y * self.nx + new[2]].iter_mut().for_each(|c| c.push(i as u32));
        }
    }

    /// Every part whose box may share area with `r`, each once and in the order of their numbers: a sum over them is the same to
    /// the last bit as one over all parts that leaves out those apart from `r`.
    fn find(&self, r: &Rect) -> Vec<usize> {
        let q = self.under(r);
        let mut out = vec![];
        for y in q[1]..=q[3] {
            for c in &self.cells[y * self.nx + q[0]..=y * self.nx + q[2]] {
                out.extend(c.iter().map(|&j| j as usize));
            }
        }
        out.sort_unstable();
        out.dedup();
        out
    }
}

struct State<'a> {
    b: &'a Board,
    mesh: Mesh,  // by all a part takes and its copper with its clearance (`all` and `span`)
    rooms: Mesh, // the parts with needs, by the room they ask for (`watch`)
    pose: Vec<Pose>,
    court: Vec<Rect>,
    room: Vec<Rect>,
    all: Vec<Rect>,
    sides: Vec<u8>,
    pad: Vec<(f64, f64)>,
    boxes: Vec<Rect>,
    demand: Vec<[f64; 2]>, // per cell: mm of track pitch wanted along x and along y
    heat: Vec<f64>,        // per cell: demand added where a plan of traces jammed (empty: none)
    focus: Vec<usize>,     // the parts a step is proposed for (empty: every part that may move)
    seen_net: Vec<u32>,
    seen_link: Vec<u32>,
    seen_away: Vec<u32>,
    stamp: u32,
    nets: Vec<usize>,
    links: Vec<usize>,
    aways: Vec<usize>,
    tune: Tune,
    line: Vec<Rect>,       // every connection as it lies now
    bins: Vec<Vec<u32>>,   // connections by the cells their box covers (kept only when crossings are priced)
    seen_edge: Vec<u32>,
    seen_pair: Vec<u32>,
    query: u32,
    edges: Vec<usize>,
    span: Vec<Rect>,
    watch: Vec<Rect>,
    spot: Vec<Rect>,   // per rectangle of a need: where it lies on the board
    way: Vec<f64>,     // per way: the share of its width it lacks now
    floor: Vec<f64>,   // per way: the share that parts which cannot move take from it, when its ends cannot move either
    wbox: Vec<Rect>,   // per way: around all it may use
    seen_way: Vec<u32>,
    ways: Vec<usize>,
    shade: Vec<(f64, f64)>,
    blocked: Vec<i32>, // per rectangle of a need: how many parts, supplies (and the outline) stand in it; all 0 while its group is not asked for
    want: Vec<usize>,  // per group: how many free rectangles it asks for here
    lacks: Vec<f64>,   // per group: what it lacks now
    seen_group: Vec<u32>,
    groups: Vec<usize>, // the groups a step touched
    whole: Vec<u32>,    // per group: the step that counts it from scratch
    again: Vec<usize>,  // those groups
    ties: Vec<Tie>,     // the families of circuits that repeat and were given one arrangement
    tied: Vec<Option<(usize, usize, usize)>>, // per part: its tie, its block there, and its seat in the arrangement (`CHIP`: the chip)
}

impl<'a> State<'a> {
    fn new(b: &'a Board, pose: Vec<Pose>, tune: Tune) -> State<'a> {
        let n = b.parts.len();
        let mut s = State {
            b,
            mesh: Mesh::new(b),
            rooms: Mesh::new(b),
            pose: pose.clone(),
            court: vec![[0.0; 4]; n],
            room: vec![[0.0; 4]; n],
            all: vec![[0.0; 4]; n],
            sides: vec![0; n],
            pad: vec![(0.0, 0.0); b.pads.len()],
            boxes: vec![[0.0; 4]; b.nets.len()],
            demand: vec![[0.0; 2]; b.nx * b.ny],
            heat: vec![],
            focus: vec![],
            seen_net: vec![0; b.nets.len()],
            seen_link: vec![0; b.links.len()],
            seen_away: vec![0; b.aways.len()],
            stamp: 0,
            nets: vec![],
            links: vec![],
            aways: vec![],
            tune,
            line: vec![[0.0; 4]; b.edges.len()],
            bins: vec![vec![]; if tune.cross > 0.0 { b.bx * b.by } else { 0 }],
            seen_edge: vec![0; b.edges.len()],
            seen_pair: vec![0; b.edges.len()],
            query: 0,
            edges: vec![],
            span: vec![[0.0; 4]; n],
            watch: vec![[0.0; 4]; n],
            spot: vec![[0.0; 4]; b.slots],
            way: vec![0.0; b.ways.len()],
            floor: vec![0.0; b.ways.len()],
            wbox: vec![[0.0; 4]; b.ways.len()],
            seen_way: vec![0; b.ways.len()],
            ways: vec![],
            shade: vec![],
            blocked: vec![0; b.slots],
            want: b.groups.iter().map(|g| b.needs[g.needs[0]].need).collect(),
            lacks: vec![0.0; b.groups.len()],
            seen_group: vec![0; b.groups.len()],
            groups: vec![],
            whole: vec![0; b.groups.len()],
            again: vec![],
            ties: vec![],
            tied: vec![None; n],
        };
        for i in 0..n {
            s.put(i, pose[i]);
            s.cover(i, 1.0);
        }
        // what parts that cannot move take from each other is nobody's fault here: a need asks for no more than they leave
        s.recount(true);
        for (g, q) in b.groups.iter().enumerate() {
            if q.needs.iter().all(|&k| b.parts[b.needs[k].part].fixed) {
                s.want[g] = s.want[g].min(q.needs.iter().map(|&k| s.open(k)).sum());
            }
        }
        s.recount(false);
        for w in 0..b.ways.len() {
            if b.ways[w].ends.iter().all(|e| b.parts[e.0].fixed) {
                s.floor[w] = s.narrow(w, true);
            }
            s.way[w] = (s.narrow(w, false) - s.floor[w]).max(0.0);
        }
        for e in 0..b.edges.len() {
            s.lay(e);
        }
        for k in 0..b.nets.len() {
            s.boxes[k] = s.net_box(k);
            s.smear(k, 1.0);
        }
        s
    }

    /// Moves the shapes of one part.
    fn put(&mut self, i: usize, p: Pose) {
        let q = &self.b.parts[i];
        self.pose[i] = p;
        self.court[i] = placed(&q.court, p);
        self.room[i] = placed(&q.room, p);
        self.sides[i] = swapped(q.sides, p.flip);
        let e = placed(&q.edge, p);
        let (r, g) = (self.room[i], self.b.hole_gap.max(self.b.pad_gap));
        self.all[i] = [r[0].min(e[0] - g), r[1].min(e[1] - g), r[2].max(e[2] + g), r[3].max(e[3] + g)];
        self.span[i] = placed(&q.span, p);
        self.watch[i] = placed(&q.watch, p);
        let (a, c) = (&self.all[i], &self.span[i]);
        self.mesh.put(i, &[a[0].min(c[0]), a[1].min(c[1]), a[2].max(c[2]), a[3].max(c[3])]);
        if !q.needs.is_empty() {
            self.rooms.put(i, &self.watch[i]);
        }
        for &k in &q.needs {
            let d = &self.b.needs[k];
            for (s, r) in d.rects.iter().enumerate() {
                self.spot[d.at + s] = placed(r, p);
            }
        }
        for &k in &q.pads {
            let (x, y) = turned(self.b.pads[k].x, self.b.pads[k].y, p);
            self.pad[k] = (p.x + x, p.y + y);
        }
    }

    /// Copper of a pad on the board.
    fn copper(&self, k: usize) -> Rect {
        let (q, (x, y)) = (&self.b.pads[k], self.pad[k]);
        let (ex, ey) = if self.pose[q.part].turn & 1 == 1 { (q.ey, q.ex) } else { (q.ex, q.ey) };
        [x - ex, y - ey, x + ex, y + ey]
    }

    /// The cells a segment's box covers.
    fn cells(&self, s: &Rect) -> (usize, usize, usize, usize) {
        let b = self.b;
        let at = |v: f64, lo: f64, n: usize| (((v - lo) / b.bin).max(0.0) as usize).min(n - 1);
        (at(s[0].min(s[2]), b.bbox[0], b.bx), at(s[1].min(s[3]), b.bbox[1], b.by), at(s[0].max(s[2]), b.bbox[0], b.bx), at(s[1].max(s[3]), b.bbox[1], b.by))
    }

    /// Lays connection `e` where its pads are now.
    fn lay(&mut self, e: usize) {
        let (p, q, _) = self.b.edges[e];
        self.line[e] = [self.pad[p].0, self.pad[p].1, self.pad[q].0, self.pad[q].1];
        if !self.bins.is_empty() {
            let (x0, y0, x1, y1) = self.cells(&self.line[e]);
            for y in y0..=y1 {
                for x in x0..=x1 {
                    self.bins[y * self.b.bx + x].push(e as u32);
                }
            }
        }
    }

    fn lift(&mut self, e: usize) {
        let (x0, y0, x1, y1) = self.cells(&self.line[e]);
        for y in y0..=y1 {
            for x in x0..=x1 {
                let v = &mut self.bins[y * self.b.bx + x];
                let k = v.iter().position(|&f| f as usize == e).expect("a connection in its cell");
                v.swap_remove(k);
            }
        }
    }

    /// How many connections of other nets the connections in `self.edges` cross; a pair inside the list counts once.
    fn crossed(&mut self) -> f64 {
        let mut n = 0usize;
        for k in 0..self.edges.len() {
            let e = self.edges[k];
            self.query += 1;
            let (x0, y0, x1, y1) = self.cells(&self.line[e]);
            for y in y0..=y1 {
                for x in x0..=x1 {
                    for &f in &self.bins[y * self.b.bx + x] {
                        let f = f as usize;
                        if self.seen_pair[f] == self.query {
                            continue;
                        }
                        self.seen_pair[f] = self.query;
                        if (self.seen_edge[f] == self.stamp && f <= e) || self.b.edges[f].2 == self.b.edges[e].2 {
                            continue;
                        }
                        n += cut(&self.line[e], &self.line[f]) as usize;
                    }
                }
            }
        }
        n as f64
    }

    /// Every crossed pair of connections on the board, counted once.
    fn crossings(&self) -> usize {
        let (e, mut n) = (&self.b.edges, 0);
        for i in 0..e.len() {
            for j in i + 1..e.len() {
                n += (e[i].2 != e[j].2 && cut(&self.line[i], &self.line[j])) as usize;
            }
        }
        n
    }

    /// Price of the holes of `i` in the courtyard, the copper and the holes of `j`.
    fn holes(&self, i: usize, j: usize) -> f64 {
        let (a, b) = (&self.b.parts[i], &self.b.parts[j]);
        let mut c = 0.0;
        for h in &a.holes {
            let (x, y) = turned(h.x, h.y, self.pose[i]);
            let (x, y, r) = (self.pose[i].x + x, self.pose[i].y + y, h.ex);
            let o = [x - r, y - r, x + r, y + r];
            c += clash(&o, &self.court[j]);
            let at = [x, y, x, y];
            for &k in &b.pads {
                let q = &self.b.pads[k];
                if q.net < 0 || q.net != h.net {
                    let d = self.b.hole_gap + r - gap(&at, &self.copper(k));
                    if d > 1e-6 {
                        c += 0.5 + d;
                    }
                }
            }
            for t in &b.holes {
                let (tx, ty) = turned(t.x, t.y, self.pose[j]);
                let d = self.b.hole_gap + r + t.ex - (self.pose[j].x + tx - x).hypot(self.pose[j].y + ty - y);
                if d > 1e-6 {
                    c += 0.5 + d;
                }
            }
        }
        c
    }

    /// Where a way runs now: its two ends and the layers both of them are on.
    fn run(&self, w: usize) -> ((f64, f64), (f64, f64), u8) {
        let e = &self.b.ways[w].ends;
        let at = |k: usize| {
            let (p, (x, y)) = (self.pose[e[k].0], turned(e[k].1, e[k].2, self.pose[e[k].0]));
            ((p.x + x, p.y + y), swapped(e[k].3, p.flip))
        };
        let ((a, la), (c, lc)) = (at(0), at(1));
        (a, c, la & lc)
    }

    /// The share of its width a way lacks (0 = all of it is there).  `fixed`: only the parts that cannot move are counted.
    fn narrow(&mut self, w: usize, fixed: bool) -> f64 {
        let b = self.b;
        let q = &b.ways[w];
        let ((ax, ay), (cx, cy), layers) = self.run(w);
        let (len, far) = ((cx - ax).hypot(cy - ay), q.width + b.pad_gap.max(b.hole_gap));
        let wb = [ax.min(cx) - far, ay.min(cy) - far, ax.max(cx) + far, ay.max(cy) + far];
        self.wbox[w] = wb;
        if layers == 0 || len < 1e-6 {
            return 0.0; // the two are not on one layer, or on each other: nothing a lane could say
        }
        let mut shade = std::mem::take(&mut self.shade);
        shade.clear();
        for j in self.mesh.find(&wb) {
            if !(fixed && !b.parts[j].fixed) {
                self.shadow(w, j, |lo, hi| shade.push((lo, hi)));
            }
        }
        shade.sort_by(|a, c| a.0.total_cmp(&c.0));
        let (mut free, mut at) = (0.0, -q.width);
        for &(lo, hi) in &shade {
            free += (lo - at).max(0.0);
            at = at.max(hi);
        }
        free += (q.width - at).max(0.0);
        self.shade = shade;
        ((q.width - free) / q.width).max(0.0)
    }

    /// What part `j` takes from the width of way `w`, as it is measured now (`wbox`): `f` gets every stretch across the way, from
    /// `-width` to `width`, that copper or a hole of the part closes.  Nothing for the two ends of the way.
    fn shadow(&self, w: usize, j: usize, mut f: impl FnMut(f64, f64)) {
        let b = self.b;
        let q = &b.ways[w];
        if j == q.ends[0].0 || j == q.ends[1].0 || !meet(&self.span[j], &self.wbox[w]) {
            return;
        }
        let ((ax, ay), (cx, cy), layers) = self.run(w);
        let len = (cx - ax).hypot(cy - ay);
        if layers == 0 || len < 1e-6 {
            return;
        }
        let (dx, dy) = ((cx - ax) / len, (cy - ay) / len);
        let mut cast = |r: &Rect, g: f64| {
            let (mut u, mut v) = ((f64::MAX, f64::MIN), (f64::MAX, f64::MIN));
            for (x, y) in [(r[0], r[1]), (r[2], r[1]), (r[0], r[3]), (r[2], r[3])] {
                let (pu, pv) = ((x - ax) * dx + (y - ay) * dy, (y - ay) * dx - (x - ax) * dy);
                (u, v) = ((u.0.min(pu), u.1.max(pu)), (v.0.min(pv), v.1.max(pv)));
            }
            if u.1 + g > 0.0 && u.0 - g < len && v.1 + g > -q.width && v.0 - g < q.width {
                f((v.0 - g).max(-q.width), (v.1 + g).min(q.width));
            }
        };
        for &p in &b.parts[j].pads {
            let c = &b.pads[p];
            if layers & swapped(c.layers, self.pose[j].flip) != 0 && (c.net < 0 || c.net != q.net) {
                cast(&self.copper(p), b.pad_gap);
            }
        }
        for h in &b.parts[j].holes {
            if h.net < 0 || h.net != q.net {
                let (x, y) = turned(h.x, h.y, self.pose[j]);
                let (x, y) = (self.pose[j].x + x, self.pose[j].y + y);
                cast(&[x - h.ex, y - h.ex, x + h.ex, y + h.ex], b.hole_gap);
            }
        }
    }

    /// Notes in `self.ways` the ways the parts of a move end, or stand in where they are now.
    fn near(&mut self, moves: &[(usize, Pose)]) {
        for w in 0..self.b.ways.len() {
            let e = &self.b.ways[w].ends;
            if self.seen_way[w] != self.stamp && moves.iter().any(|m| m.0 == e[0].0 || m.0 == e[1].0 || meet(&self.span[m.0], &self.wbox[w])) {
                self.seen_way[w] = self.stamp;
                self.ways.push(w);
            }
        }
    }

    /// The ways noted by `near`, measured again: the change of their price.
    fn widths(&mut self) -> f64 {
        let mut d = 0.0;
        for n in 0..self.ways.len() {
            let w = self.ways[n];
            let now = (self.narrow(w, false) - self.floor[w]).max(0.0);
            d += self.b.ways[w].weight * (now - self.way[w]);
            self.way[w] = now;
        }
        d
    }

    /// Free rectangles of a need.
    fn open(&self, k: usize) -> usize {
        let q = &self.b.needs[k];
        self.blocked[q.at..q.at + q.rects.len()].iter().filter(|&&c| c == 0).count()
    }

    /// True while a group is asked for.
    fn live(&self, g: usize) -> bool {
        let q = &self.b.groups[g];
        !q.faces || q.needs.iter().fold(0u8, |m, &k| m | swapped(self.b.needs[k].side, self.pose[self.b.needs[k].part].flip)) == 3
    }

    /// Free rectangles a group lacks.
    fn lack(&self, g: usize) -> f64 {
        if !self.live(g) {
            return 0.0;
        }
        self.want[g].saturating_sub(self.b.groups[g].needs.iter().map(|&k| self.open(k)).sum()) as f64
    }

    /// True when need `k` is counted pair by pair in this step.
    fn counted(&self, k: usize) -> bool {
        let g = self.b.needs[k].group;
        self.whole[g] != self.stamp && self.live(g)
    }

    fn touch(&mut self, g: usize) {
        if self.seen_group[g] != self.stamp {
            self.seen_group[g] = self.stamp;
            self.groups.push(g);
        }
    }

    /// True when part `j` stands in rectangle `r` of need `k`.
    fn blocks(&self, k: usize, r: &Rect, j: usize) -> bool {
        let (q, o) = (&self.b.needs[k], &self.b.parts[j]);
        if !meet(r, &self.span[j]) {
            return false;
        }
        let layers = swapped(q.layers, self.pose[q.part].flip);
        for &p in &o.pads {
            let c = &self.b.pads[p];
            if layers & swapped(c.layers, self.pose[j].flip) != 0 && (c.net < 0 || c.net != q.net) {
                let (x, y) = reach(r, &self.copper(p));
                if x > 1e-6 && y > 1e-6 {
                    return true;
                }
            }
        }
        let g = self.b.hole_gap;
        for h in &o.holes {
            if q.layers == 3 || h.net < 0 || h.net != q.net {
                let (x, y) = turned(h.x, h.y, self.pose[j]);
                let (x, y) = (self.pose[j].x + x, self.pose[j].y + y);
                let (dx, dy) = reach(r, &[x - h.ex - g, y - h.ex - g, x + h.ex + g, y + h.ex + g]);
                if dx > 1e-6 && dy > 1e-6 {
                    return true;
                }
            }
        }
        false
    }

    /// One blocker more or less in a rectangle of a need.
    fn bump(&mut self, k: usize, s: usize, sign: i32) {
        self.blocked[self.b.needs[k].at + s] += sign;
        self.touch(self.b.needs[k].group);
    }

    /// What two parts take from each other's needs, counted in (`sign` 1) or out (-1).
    fn tally(&mut self, i: usize, j: usize, sign: i32) {
        let b = self.b;
        for (a, o) in [(i, j), (j, i)] {
            if b.parts[a].needs.is_empty() || !meet(&self.watch[a], &self.span[o]) {
                continue;
            }
            for &k in &b.parts[a].needs {
                let q = &b.needs[k];
                if !meet(&placed(&q.watch, self.pose[a]), &self.span[o]) || !self.counted(k) {
                    continue;
                }
                for s in 0..q.rects.len() {
                    let r = self.spot[q.at + s];
                    if self.blocks(k, &r, o) {
                        self.bump(k, s, sign);
                    }
                }
            }
        }
    }

    /// The same for what the outline takes from the needs of a part.
    fn fenced(&mut self, i: usize, sign: i32) {
        let b = self.b;
        for &k in &b.parts[i].needs {
            if !self.counted(k) {
                continue;
            }
            for s in 0..b.needs[k].rects.len() {
                if b.outside(&self.spot[b.needs[k].at + s]) > 0.0 {
                    self.bump(k, s, sign);
                }
            }
        }
    }

    /// The copper way `w` needs, from end to end and half its width to either side: where it starts, its direction, length and half
    /// width.  None when its ends share no layer: where it will run is not known then.
    fn lane(&self, w: usize) -> Option<(f64, f64, f64, f64, f64, f64)> {
        let ((ax, ay), (cx, cy), layers) = self.run(w);
        let len = (cx - ax).hypot(cy - ay);
        if layers == 0 || len < 1e-6 {
            return None;
        }
        Some((ax, ay, (cx - ax) / len, (cy - ay) / len, len, self.b.ways[w].width / 2.0))
    }

    /// True when rectangle `r` reaches into that copper.
    fn inside(l: &(f64, f64, f64, f64, f64, f64), r: &Rect) -> bool {
        let &(ax, ay, dx, dy, len, h) = l;
        let (mut u, mut v) = ((f64::MAX, f64::MIN), (f64::MAX, f64::MIN));
        for (x, y) in [(r[0], r[1]), (r[2], r[1]), (r[0], r[3]), (r[2], r[3])] {
            let (pu, pv) = ((x - ax) * dx + (y - ay) * dy, (y - ay) * dx - (x - ax) * dy);
            (u, v) = ((u.0.min(pu), u.1.max(pu)), (v.0.min(pv), v.1.max(pv)));
        }
        u.1 > 1e-6 && u.0 < len - 1e-6 && v.1 > -h + 1e-6 && v.0 < h - 1e-6
    }

    /// What the copper of way `w` takes from the needs of part `i` that go through the board (a via of another net cannot stand in it).
    fn banded(&mut self, w: usize, i: usize, sign: i32) {
        let b = self.b;
        if b.parts[i].needs.is_empty() {
            return;
        }
        let Some(l) = self.lane(w) else { return };
        let (cx, cy) = (l.0 + l.2 * l.4, l.1 + l.3 * l.4);
        let around = [l.0.min(cx) - l.5, l.1.min(cy) - l.5, l.0.max(cx) + l.5, l.1.max(cy) + l.5];
        if !meet(&self.watch[i], &around) {
            return;
        }
        for &k in &b.parts[i].needs {
            let q = &b.needs[k];
            if q.layers != 3 || q.net == b.ways[w].net || !self.counted(k) {
                continue;
            }
            for s in 0..q.rects.len() {
                let r = self.spot[q.at + s];
                if meet(&r, &around) && Self::inside(&l, &r) {
                    self.bump(k, s, sign);
                }
            }
        }
    }

    /// Every rectangle of the needs of group `g` counted from scratch.
    fn count(&mut self, g: usize) {
        let b = self.b;
        for n in 0..b.groups[g].needs.len() {
            let k = b.groups[g].needs[n];
            let q = &b.needs[k];
            let lanes: Vec<_> = if q.layers == 3 { (0..b.ways.len()).filter(|&w| b.ways[w].net != q.net).filter_map(|w| self.lane(w)).collect() } else { vec![] };
            for s in 0..q.rects.len() {
                let r = self.spot[q.at + s];
                let mut c = (b.outside(&r) > 0.0) as i32 + lanes.iter().filter(|l| Self::inside(l, &r)).count() as i32;
                for j in self.mesh.find(&r) {
                    c += (j != q.part && self.blocks(k, &r, j)) as i32;
                }
                self.blocked[q.at + s] = c;
            }
        }
    }

    /// The needs around the parts of a move, counted out where they stand (before the move, `sign` -1) or in (after it).  A group that is
    /// asked for only on both faces is counted as a whole when one of its parts changes face.
    fn needs(&mut self, moves: &[(usize, Pose)], sign: i32) {
        let b = self.b;
        if sign < 0 {
            self.again.clear();
            for m in moves {
                for &k in &b.parts[m.0].needs {
                    let g = b.needs[k].group;
                    self.touch(g);
                    if b.groups[g].faces && m.1.flip != self.pose[m.0].flip && self.whole[g] != self.stamp {
                        self.whole[g] = self.stamp;
                        self.again.push(g);
                        for &n in &b.groups[g].needs {
                            self.blocked[b.needs[n].at..b.needs[n].at + b.needs[n].rects.len()].iter_mut().for_each(|c| *c = 0);
                        }
                    }
                }
            }
        } else {
            for n in 0..self.again.len() {
                let g = self.again[n];
                if self.live(g) {
                    self.count(g);
                }
            }
        }
        for (n, m) in moves.iter().enumerate() {
            let (i, (w, e)) = (m.0, (self.watch[m.0], self.span[m.0]));
            self.fenced(i, sign);
            let mut near = if b.parts[i].needs.is_empty() { vec![] } else { self.mesh.find(&w) };
            let mut needy: Vec<usize> = near.iter().copied().filter(|&j| !b.parts[j].needs.is_empty()).chain(self.rooms.find(&e)).collect();
            needy.sort_unstable();
            needy.dedup();
            for j in needy {
                if j != i && (meet(&w, &self.span[j]) || meet(&e, &self.watch[j])) && !moves[..n].iter().any(|x| x.0 == j) {
                    self.tally(i, j, sign);
                }
            }
            near.retain(|&j| b.parts[j].needs.is_empty());
            for j in near {
                if j != i && meet(&w, &self.span[j]) && !moves[..n].iter().any(|x| x.0 == j) {
                    self.tally(i, j, sign);
                }
            }
        }
        for w in 0..b.ways.len() {
            let e = &b.ways[w].ends;
            if moves.iter().any(|m| m.0 == e[0].0 || m.0 == e[1].0) {
                for n in 0..b.needy.len() {
                    self.banded(w, b.needy[n], sign);
                }
            } else {
                for m in moves {
                    self.banded(w, m.0, sign);
                }
            }
        }
    }

    /// What the groups a step touched lack now: the change.
    fn lacked(&mut self) -> f64 {
        let mut d = 0.0;
        for n in 0..self.groups.len() {
            let g = self.groups[n];
            let now = self.lack(g);
            d += now - self.lacks[g];
            self.lacks[g] = now;
        }
        d
    }

    /// Every need counted from scratch: what all of them lack.  `fixed` = only what the parts that cannot move take from each other.
    fn recount(&mut self, fixed: bool) -> f64 {
        let b = self.b;
        self.blocked.iter_mut().for_each(|c| *c = 0);
        if b.needs.is_empty() {
            return 0.0;
        }
        self.stamp += 1; // no group is counted as a whole here
        for i in 0..b.parts.len() {
            if fixed && !b.parts[i].fixed {
                continue;
            }
            self.fenced(i, 1);
            for j in 0..i {
                if !(fixed && !b.parts[j].fixed) {
                    self.tally(i, j, 1);
                }
            }
        }
        for w in 0..b.ways.len() {
            if fixed && !b.ways[w].ends.iter().all(|e| b.parts[e.0].fixed) {
                continue;
            }
            for n in 0..b.needy.len() {
                if !(fixed && !b.parts[b.needy[n]].fixed) {
                    self.banded(w, b.needy[n], 1);
                }
            }
        }
        for g in 0..b.groups.len() {
            self.lacks[g] = self.lack(g);
        }
        self.lacks.iter().sum()
    }

    /// Price of two parts near each other: courtyards, copper, holes, and the escape room of their pins.
    fn pair(&self, i: usize, j: usize) -> Cost {
        let mut c = Cost::default();
        if !self.b.free.is_empty() && self.b.free.contains(&(i.min(j), i.max(j))) {
            return c;
        }
        let shared = self.sides[i] & self.sides[j] != 0;
        let (a, b) = (&self.b.parts[i], &self.b.parts[j]);
        if shared {
            c.hard += clash(&self.court[i], &self.court[j]);
            let (x, y) = reach(&self.room[i], &self.room[j]);
            if x > 0.0 && y > 0.0 {
                c.soft += ALLOWANCE * self.tune.allow * x * y;
            }
            let near = self.b.pad_gap;
            for &p in &a.pads {
                let r = self.copper(p);
                let w = [r[0] - near, r[1] - near, r[2] + near, r[3] + near];
                let (x, y) = reach(&w, &self.all[j]);
                if x <= 0.0 || y <= 0.0 {
                    continue;
                }
                let la = swapped(self.b.pads[p].layers, self.pose[i].flip);
                for &q in &b.pads {
                    let (x, y) = reach(&w, &self.copper(q));
                    if x <= 0.0 || y <= 0.0 || la & swapped(self.b.pads[q].layers, self.pose[j].flip) == 0 {
                        continue;
                    }
                    if self.b.pads[p].net < 0 || self.b.pads[p].net != self.b.pads[q].net {
                        let d = near - gap(&r, &self.copper(q));
                        if d > 1e-9 {
                            c.hard += 0.5 + d;
                        }
                    }
                }
            }
        }
        if !a.holes.is_empty() {
            c.hard += self.holes(i, j);
        }
        if !b.holes.is_empty() {
            c.hard += self.holes(j, i);
        }
        c
    }

    /// Price of one part against the outline, its forbidden areas and every other part not in `done`.
    fn alone(&self, i: usize, done: &[(usize, Pose)]) -> Cost {
        let q = &self.b.parts[i];
        let mut c = Cost::default();
        if !q.fixed {
            c.hard += self.b.outside(&placed(&q.edge, self.pose[i]));
            for r in &q.forbid[self.pose[i].flip as usize] {
                c.hard += clash(&self.court[i], r);
            }
        }
        let me = self.all[i];
        for j in self.mesh.find(&me) {
            let o = &self.all[j];
            let apart = (me[0] >= o[2]) | (me[2] <= o[0]) | (me[1] >= o[3]) | (me[3] <= o[1]);
            if apart || j == i || (q.fixed && self.b.parts[j].fixed) || done.iter().any(|d| d.0 == j) {
                continue;
            }
            c.add(self.pair(i, j));
        }
        c
    }

    fn net_box(&self, k: usize) -> Rect {
        let mut r = [f64::MAX, f64::MAX, f64::MIN, f64::MIN];
        for &p in &self.b.nets[k].pads {
            let (x, y) = self.pad[p];
            r = [r[0].min(x), r[1].min(y), r[2].max(x), r[3].max(y)];
        }
        r
    }

    /// Expected wire length of a net: half the box, more for many pins.
    fn length(&self, k: usize) -> f64 {
        let r = &self.boxes[k];
        let n = self.b.nets[k].pads.len() as f64;
        (r[2] - r[0] + r[3] - r[1]) * (1.0 + 0.06 * (n - 3.0).max(0.0)).min(2.0)
    }

    fn net_cost(&self, k: usize) -> Cost {
        let (n, l) = (&self.b.nets[k], self.length(k));
        Cost { hard: 0.0, soft: n.weight * l + n.late * (l - n.limit).max(0.0) }
    }

    /// Cell of a point (clamped to the board).
    fn cell_at(&self, x: f64, y: f64) -> (usize, usize) {
        let b = self.b;
        let at = |v: f64, lo: f64, n: usize| (((v - lo) / b.cell).max(0.0) as usize).min(n - 1);
        (at(x, b.bbox[0], b.nx), at(y, b.bbox[1], b.ny))
    }

    /// Changes the demand of the cells x0..=x1 of row y. -> change of the crowding price
    fn load(&mut self, y: usize, x0: usize, x1: usize, add: [f64; 2]) -> f64 {
        let room = self.b.share * self.b.cell * self.b.layers;
        let free = 0.9 * room;
        let crowd = CROWD * self.tune.crowd;
        let price = |d: f64| if d > free { crowd * (d - free) * (1.0 + (d - free) / room) } else { 0.0 };
        let mut change = 0.0;
        for d in &mut self.demand[y * self.b.nx + x0..=y * self.b.nx + x1] {
            let new = [d[0] + add[0], d[1] + add[1]];
            if d[0].max(d[1]).max(new[0]).max(new[1]) > free {
                change += price(new[0]) + price(new[1]) - price(d[0]) - price(d[1]);
            }
            *d = new;
        }
        change
    }

    /// Adds (sign 1) or removes (sign -1) the tracks a net needs, at their true width, spread over the cells of its box.  Counted as the
    /// congestion check of the flow counts them: an edge fills every cell of its run along x and of its run along y, and one that stays in
    /// a row fills that cell twice. -> change of the crowding price
    fn smear(&mut self, k: usize, sign: f64) -> f64 {
        let (r, n) = (self.boxes[k], &self.b.nets[k]);
        if n.weight <= 0.0 {
            return 0.0;
        }
        let ((x0, y0), (x1, y1)) = (self.cell_at(r[0], r[1]), self.cell_at(r[2], r[3]));
        let (nx, ny, pins) = ((x1 - x0 + 1) as f64, (y1 - y0 + 1) as f64, n.pads.len() as f64);
        let longer = 1.0 + 0.06 * (pins - 3.0).max(0.0); // a tree over many pins is longer than half its box
        let short = 0.5 * (pins - 2.0).max(0.0); // and its edges inside one cell count too
        let (h, v) = if y0 == y1 { (nx * longer + 1.0 + 2.0 * short, 0.0) } else { (nx * longer + short, ny * longer + short) };
        let one = sign * n.width / (nx * ny);
        let mut change = 0.0;
        for y in y0..=y1 {
            change += self.load(y, x0, x1, [one * h, one * v]);
        }
        change
    }

    /// The same for the room that the pads of a part take from the tracks.
    fn cover(&mut self, part: usize, sign: f64) -> f64 {
        let b = self.b;
        let mut change = 0.0;
        for &p in &b.parts[part].pads {
            let q = &b.pads[p];
            let layers = if q.layers == FRONT | BACK { b.layers } else { 1.0 };
            let take = sign * 4.0 * q.ex * q.ey * layers * b.share / b.cell;
            let (x, y) = self.cell_at(self.pad[p].0, self.pad[p].1);
            change += self.load(y, x, x, [take, take]);
        }
        change
    }

    fn link_cost(&self, k: usize) -> Cost {
        let l = &self.b.links[k];
        let (mut d, mut limit) = (0.0, l.limit);
        for s in &l.steps {
            let mut best = f64::MAX;
            for &(p, q) in s {
                let (a, b) = (self.pad[p], self.pad[q]);
                best = best.min((a.0 - b.0) * (a.0 - b.0) + (a.1 - b.1) * (a.1 - b.1));
            }
            d += best.sqrt();
        }
        if l.same_side {
            let (p, q) = l.steps[0][0];
            let side = |k: usize| {
                let i = self.b.pads[k].part;
                swapped(self.b.parts[i].body, self.pose[i].flip)
            };
            if side(p) != side(q) {
                limit = limit.min(0.9); // under the pin or not at all
            }
        }
        let over = (d - limit).max(0.0);
        let miss = if over > 1e-6 { 1.0 + over } else { 0.0 };
        // a hard limit that is missed is a broken rule from the first move, as an overlap is; its pull stays what it was
        if l.hard {
            Cost { hard: miss, soft: l.weight * d + FAR * miss }
        } else {
            Cost { hard: 0.0, soft: l.weight * d + LATE * miss }
        }
    }

    fn away_cost(&self, k: usize) -> Cost {
        let w = &self.b.aways[k];
        let mut c = 0.0;
        for &i in &w.a {
            for &j in &w.b {
                if i != j && !(self.b.parts[i].fixed && self.b.parts[j].fixed) {
                    let (x, y) = reach(&self.court[i], &self.court[j]);
                    let (x, y) = ((-x - w.grow).max(0.0), (-y - w.grow).max(0.0));
                    let d = w.min - (x * x + y * y).sqrt();
                    if d > 1e-6 {
                        c += 0.5 + d;
                    }
                }
            }
        }
        if w.hard {
            Cost { hard: c, soft: 0.0 }
        } else {
            Cost { hard: 0.0, soft: LATE * c }
        }
    }

    /// Price of everything the parts of a move touch, congestion left out.
    fn local(&self, moves: &[(usize, Pose)]) -> Cost {
        let mut c = Cost::default();
        for (n, m) in moves.iter().enumerate() {
            c.add(self.alone(m.0, &moves[..n]));
        }
        for &k in &self.nets {
            c.add(self.net_cost(k));
        }
        for &k in &self.links {
            c.add(self.link_cost(k));
        }
        for &k in &self.aways {
            c.add(self.away_cost(k));
        }
        c
    }

    /// Moves the parts and returns the change of the price; the same call with the old poses takes it back.
    fn step(&mut self, moves: &[(usize, Pose)]) -> Cost {
        self.stamp += 1;
        self.nets.clear();
        self.links.clear();
        self.aways.clear();
        for m in moves {
            let q = &self.b.parts[m.0];
            for (list, seen, out) in [
                (&q.nets, &mut self.seen_net, &mut self.nets),
                (&q.links, &mut self.seen_link, &mut self.links),
                (&q.aways, &mut self.seen_away, &mut self.aways),
            ] {
                for &k in list {
                    if seen[k] != self.stamp {
                        seen[k] = self.stamp;
                        out.push(k);
                    }
                }
            }
        }
        let old = self.local(moves);
        let mut crowd = 0.0;
        let priced = self.tune.cross > 0.0;
        if priced {
            self.edges.clear();
            for m in moves {
                for &e in &self.b.parts[m.0].edges {
                    if self.seen_edge[e] != self.stamp {
                        self.seen_edge[e] = self.stamp;
                        self.edges.push(e);
                    }
                }
            }
            crowd -= self.tune.cross * self.crossed();
            for k in 0..self.edges.len() {
                self.lift(self.edges[k]);
            }
        }
        for n in 0..self.nets.len() {
            crowd += self.smear(self.nets[n], -1.0);
        }
        let mut room = 0.0;
        self.groups.clear();
        if !self.b.needs.is_empty() {
            self.needs(moves, -1);
        }
        self.ways.clear();
        self.near(moves);
        for m in moves {
            crowd += self.cover(m.0, -1.0);
            self.put(m.0, m.1);
            crowd += self.cover(m.0, 1.0);
        }
        if !self.b.needs.is_empty() {
            self.needs(moves, 1);
            room += self.lacked();
        }
        self.near(moves);
        room += self.widths();
        if priced {
            for k in 0..self.edges.len() {
                self.lay(self.edges[k]);
            }
            crowd += self.tune.cross * self.crossed();
        }
        for n in 0..self.nets.len() {
            let k = self.nets[n];
            self.boxes[k] = self.net_box(k);
            crowd += self.smear(k, 1.0);
        }
        let new = self.local(moves);
        Cost { hard: new.hard - old.hard + room, soft: new.soft - old.soft + crowd }
    }

    /// Price of the whole board from scratch.
    fn full(&mut self) -> Cost {
        self.demand.iter_mut().for_each(|d| *d = [0.0; 2]);
        for (d, h) in self.demand.iter_mut().zip(&self.heat) {
            *d = [*h; 2];
        }
        let mut c = Cost::default();
        if self.tune.cross > 0.0 {
            c.soft += self.tune.cross * self.crossings() as f64;
        }
        for i in 0..self.b.parts.len() {
            c.soft += self.cover(i, 1.0);
        }
        for k in 0..self.b.nets.len() {
            self.boxes[k] = self.net_box(k);
            c.soft += self.smear(k, 1.0);
            c.add(self.net_cost(k));
        }
        for k in 0..self.b.links.len() {
            c.add(self.link_cost(k));
        }
        for k in 0..self.b.aways.len() {
            c.add(self.away_cost(k));
        }
        c.hard += self.recount(false);
        for w in 0..self.b.ways.len() {
            self.way[w] = (self.narrow(w, false) - self.floor[w]).max(0.0);
            c.hard += self.b.ways[w].weight * self.way[w];
        }
        let mut done: Vec<(usize, Pose)> = vec![];
        for &i in &self.b.movable {
            c.add(self.alone(i, &done));
            done.push((i, self.pose[i]));
        }
        c
    }

    /// Proposes a move: the parts it touches with their new poses.
    fn propose(&self, rng: &mut Rng, span: f64, moves: &mut Vec<(usize, Pose)>) {
        let b = self.b;
        moves.clear();
        let pool = if self.focus.is_empty() { &b.movable } else { &self.focus };
        let i = pool[rng.below(pool.len())];
        if let Some((t, u, k)) = self.tied[i] {
            if k == CHIP || rng.below(2) == 0 {
                self.rigid(t, u, rng, span, moves);
                return;
            }
        }
        let (p, kind) = (self.pose[i], rng.below(100));
        if kind < 10 {
            // two parts trade places
            let j = pool[rng.below(pool.len())];
            if i != j {
                let mid = |k: usize| ((self.court[k][0] + self.court[k][2]) / 2.0, (self.court[k][1] + self.court[k][3]) / 2.0);
                let ((ax, ay), (bx, by), q) = (mid(i), mid(j), self.pose[j]);
                moves.push((i, self.snap(Pose { x: p.x + bx - ax, y: p.y + by - ay, ..p })));
                moves.push((j, self.snap(Pose { x: q.x + ax - bx, y: q.y + ay - by, ..q })));
            }
        } else if kind < 25 {
            // a turn about the middle of the courtyard
            let q = Pose { turn: (p.turn + 1 + rng.below(3) as u8) & 3, ..p };
            moves.push((i, self.snap(self.centred(i, q))));
        } else if kind < 31 {
            // the other side
            if b.parts[i].can_flip {
                let q = Pose { turn: rng.below(4) as u8, flip: !p.flip, ..p };
                moves.push((i, self.snap(self.centred(i, q))));
            }
        } else if kind < 46 {
            // next to something it is connected to
            if let Some((mine, other)) = self.partner(i, rng) {
                let mut q = Pose { turn: rng.below(4) as u8, ..p };
                if b.parts[i].can_flip && rng.below(4) == 0 {
                    q.flip = !q.flip;
                }
                let (x, y) = turned(b.pads[mine].x, b.pads[mine].y, q);
                let (tx, ty) = self.pad[other];
                q.x = tx - x + rng.spread(4.0);
                q.y = ty - y + rng.spread(4.0);
                moves.push((i, self.snap(q)));
            }
        } else if kind < 60 && !b.clusters.is_empty() {
            // a part with everything that serves it
            let c = &b.clusters[rng.below(b.clusters.len())];
            let (h, turn) = (self.pose[c[0]], rng.below(3));
            let (dx, dy) = (rng.spread(span), rng.spread(span));
            for &k in c {
                moves.push((k, self.snap(swung(h, self.pose[k], turn, dx, dy))));
            }
        } else {
            let q = Pose { x: p.x + rng.spread(span), y: p.y + rng.spread(span), ..p };
            moves.push((i, self.snap(q)));
        }
        if !self.ties.is_empty() && moves.iter().any(|m| self.tied[m.0].is_some()) {
            match self.echoed(moves) {
                Some(v) => *moves = v,
                None => moves.clear(),
            }
        }
    }

    /// The blocks that move as one from now on.
    fn tie(&mut self, ties: Vec<Tie>) {
        self.tied = vec![None; self.b.parts.len()];
        for (t, tie) in ties.iter().enumerate() {
            for (u, &c) in tie.chips.iter().enumerate() {
                self.tied[c] = Some((t, u, CHIP));
                for (k, slot) in tie.slots.iter().enumerate() {
                    self.tied[slot[u]] = Some((t, u, k));
                }
            }
        }
        self.ties = ties;
    }

    /// A block of a tie as one: shifted by whole steps of the grid, sometimes turned about its chip.  Not when a part of it is held.
    fn rigid(&self, t: usize, u: usize, rng: &mut Rng, span: f64, moves: &mut Vec<(usize, Pose)>) {
        let (tie, g) = (&self.ties[t], self.b.grid);
        let (h, turn) = (self.pose[tie.chips[u]], rng.below(4));
        let (dx, dy) = ((rng.spread(span) / g).round() * g, (rng.spread(span) / g).round() * g);
        let all = || std::iter::once(tie.chips[u]).chain(tie.slots.iter().map(|s| s[u]));
        if all().any(|k| self.b.parts[k].fixed) {
            return;
        }
        for k in all() {
            moves.push((k, self.snap(swung(h, self.pose[k], turn, dx, dy))));
        }
    }

    /// A plan of moves with what the ties add to it: a chip that shifts takes its block along, and a small part of a tied
    /// block moves in every block of its family alike.  Nothing when a tie forbids the plan: a chip would turn alone, a part
    /// that is held would have to follow, or two moves want one part in two places.
    fn echoed(&self, moves: &[(usize, Pose)]) -> Option<Vec<(usize, Pose)>> {
        let b = self.b;
        let same = |p: Pose, q: Pose| (p.x - q.x).abs() < 1e-6 && (p.y - q.y).abs() < 1e-6 && p.turn == q.turn && p.flip == q.flip;
        let put = |out: &mut Vec<(usize, Pose)>, i: usize, q: Pose| match out.iter().find(|m| m.0 == i) {
            Some(m) => same(m.1, q),
            None if b.parts[i].fixed => same(self.pose[i], q),
            None => {
                out.push((i, q));
                true
            }
        };
        let (mut out, mut gone) = (vec![], vec![]);
        for &(i, q) in moves {
            if let Some((t, u, CHIP)) = self.tied[i] {
                let now = self.pose[i];
                if q.turn != now.turn || q.flip != now.flip || !put(&mut out, i, q) {
                    return None;
                }
                for slot in &self.ties[t].slots {
                    let p = self.pose[slot[u]];
                    if !put(&mut out, slot[u], Pose { x: p.x + q.x - now.x, y: p.y + q.y - now.y, ..p }) {
                        return None;
                    }
                }
                gone.push(t);
            }
        }
        for &(i, q) in moves {
            match self.tied[i] {
                Some((_, _, CHIP)) => {}
                Some((t, u, k)) => {
                    let tie = &self.ties[t];
                    if gone.contains(&t) || !put(&mut out, i, q) {
                        return None;
                    }
                    for v in (0..tie.chips.len()).filter(|&v| v != u) {
                        let (j, m) = (tie.slots[k][v], twin(self, tie.chips[u], tie.chips[v])?);
                        let to = seat(self, m, tie.chips[u], tie.chips[v], i, q, j)?;
                        if (to.flip != self.pose[j].flip && !b.parts[j].can_flip) || !put(&mut out, j, to) {
                            return None;
                        }
                    }
                }
                None => {
                    if !put(&mut out, i, q) {
                        return None;
                    }
                }
            }
        }
        out.retain(|m| !same(self.pose[m.0], m.1));
        Some(out)
    }

    /// Where a plan of traces jammed (`hot`: x, y, weight) the cell is counted as full and `push` of its room more for each
    /// weight, on top of what earlier calls added: what asks for tracks there (pads, connections) pays, so the search moves
    /// parts out of it.  -> the parts that may move and stand there
    fn warm(&mut self, hot: &[(f64, f64, f64)], push: f64) -> Vec<usize> {
        let b = self.b;
        if self.heat.is_empty() {
            self.heat = vec![0.0; b.nx * b.ny];
        }
        let mut weight = vec![0f64; b.nx * b.ny];
        for &(x, y, w) in hot {
            let (cx, cy) = self.cell_at(x, y);
            weight[cy * b.nx + cx] += w;
        }
        let room = b.share * b.cell * b.layers;
        for (c, &w) in weight.iter().enumerate().filter(|(_, &w)| w > 0.0) {
            let d = self.demand[c];
            self.heat[c] += (0.9 * room - d[0].max(d[1])).max(0.0) + push * room * w.min(4.0);
        }
        let near = |r: &Rect| hot.iter().any(|&(x, y, _)| x > r[0] - b.cell && x < r[2] + b.cell && y > r[1] - b.cell && y < r[3] + b.cell);
        b.movable.iter().copied().filter(|&i| near(&self.court[i])).collect()
    }

    /// The pose moved so that the courtyard keeps its middle.
    fn centred(&self, i: usize, q: Pose) -> Pose {
        let (now, new) = (&self.court[i], placed(&self.b.parts[i].court, q));
        Pose { x: q.x + (now[0] + now[2] - new[0] - new[2]) / 2.0, y: q.y + (now[1] + now[3] - new[1] - new[3]) / 2.0, ..q }
    }

    fn snap(&self, p: Pose) -> Pose {
        let g = self.b.grid;
        Pose { x: (p.x / g).round() * g, y: (p.y / g).round() * g, ..p }
    }

    /// A pad of part `i` and the pad of another part it should be close to.
    fn partner(&self, i: usize, rng: &mut Rng) -> Option<(usize, usize)> {
        let q = &self.b.parts[i];
        let n = rng.below(q.links.len() * 2 + q.nets.len()); // a link counts double
        if n < q.links.len() * 2 {
            let s = &self.b.links[q.links[n / 2]].steps;
            for step in s.iter().cycle().skip(rng.below(s.len())).take(s.len()) {
                let (p, o) = step[rng.below(step.len())];
                if self.b.pads[p].part == i {
                    return Some((p, o));
                }
                if self.b.pads[o].part == i {
                    return Some((o, p));
                }
            }
            return None;
        }
        let pads = &self.b.nets[*q.nets.get(n - q.links.len() * 2)?].pads;
        let mine = *pads.iter().find(|&&p| self.b.pads[p].part == i)?;
        let other = pads[rng.below(pads.len())];
        (self.b.pads[other].part != i).then_some((mine, other))
    }

    /// Seats every part that still breaks a rule.  First, each round, the parts that miss a hard distance are seated at their
    /// partner, the tightest limit first (`dock`); then every part that breaks a rule or stands in one goes to the cheapest legal
    /// place around it, the smallest first, and a part with a hard distance looks for that place at its partner.
    fn settle(&mut self, price: f64) {
        let mut held = vec![0u8; self.b.parts.len()];
        for _ in 0..6 {
            let mut far: Vec<usize> = (0..self.b.links.len()).filter(|&k| self.b.links[k].hard && self.link_cost(k).hard > 0.0).collect();
            far.sort_by(|&j, &k| self.b.links[j].limit.total_cmp(&self.b.links[k].limit));
            for k in far {
                if self.link_cost(k).hard > 0.0 {
                    self.seat(k, None, price, &mut held);
                }
            }
            let mut bad: Vec<usize> = self.b.movable.iter().copied().filter(|&i| self.breaks(i)).collect();
            if bad.is_empty() {
                return;
            }
            bad.sort_by(|&i, &j| area(&self.court[i]).total_cmp(&area(&self.court[j])));
            for i in bad {
                if !self.breaks(i) {
                    continue;
                }
                let k = self.tightest(i).filter(|_| held[i] == 0 && self.alone(i, &[]).hard > 0.0);
                if !k.is_some_and(|k| self.seat(k, Some(i), price, &mut held)) {
                    self.reseat(i, price);
                }
            }
        }
    }

    /// Moves part `i` to the cheapest place around it, in any quarter turn, when one is better than where it stands.  A place
    /// where the part lies inside the outline and on nothing is better than any where it does not, whatever else it costs: a
    /// distance or the room of a pad is never mended with a fault that cannot be built.  A part that lies on something looks as
    /// far as the rings go; one that stands free gives up after `STALE` rings without a better place.
    fn reseat(&mut self, i: usize, price: f64) {
        const STALE: i32 = 12;
        let home = self.pose[i];
        let (mut best, mut found, mut last) = ((self.alone(i, &[]).hard > 0.0, 0.0), None, 0);
        let free = !best.0;
        for ring in 0..60i32 {
            for (u, v) in around(ring) {
                for turn in 0..4u8 {
                    let r = ring as f64 * 0.4;
                    let q = self.centred(i, Pose { turn, ..home });
                    let q = self.snap(Pose { x: q.x + u * r, y: q.y + v * r, ..q });
                    let d = self.step(&[(i, q)]).total(price);
                    let on = self.alone(i, &[]).hard > 0.0;
                    self.step(&[(i, home)]);
                    if (on, d + 1e-9) < best {
                        (best, found, last) = ((on, d), Some(q), ring);
                    }
                }
            }
            if ring > 4 && (found.is_some_and(|q| self.fits(i, home, q)) || (free || found.is_some()) && ring - last > STALE) {
                break;
            }
        }
        if let Some(q) = found {
            self.step(&[(i, q)]);
        }
    }

    /// The tightest hard distance of a part (none: no limit at all).
    fn tight(&self, i: usize) -> f64 {
        self.tightest(i).map_or(f64::MAX, |k| self.b.links[k].limit)
    }

    /// The hard distance of a part with the smallest limit.
    fn tightest(&self, i: usize) -> Option<usize> {
        let b = self.b;
        b.parts[i].links.iter().copied().filter(|&k| b.links[k].hard).min_by(|&j, &k| b.links[j].limit.total_cmp(&b.links[k].limit).then(j.cmp(&k)))
    }

    /// Seats a part of hard distance `k` at its partner: first among the parts that may be pushed aside, then, when that leaves
    /// no place, with the parts of the same limit making room too.  The marks of one such chain (2) become "seated" (1) at its end.
    fn seat(&mut self, k: usize, only: Option<usize>, price: f64, held: &mut [u8]) -> bool {
        let done = self.dock(k, only, false, price, held) || self.dock(k, only, true, price, held);
        held.iter_mut().for_each(|h| *h = (*h).min(1));
        done
    }

    /// A hard distance that is missed gets a move of its own: the smaller part of link `k` that may move (or `only`) is seated at
    /// its partner, its pad within the limit of the other's, where it breaks no rule against anything that stays; the parts in
    /// its way are pushed aside: one with a hard distance of its own is seated at its partner in turn, the others go to the
    /// cheapest place around them.  What stays: a part that cannot move, one that was seated before (the tighter limits come
    /// first), and one whose own hard distance is as tight or tighter, so the room round a chip goes to the tightest limit first.
    /// With `alike` the parts of the same limit make room too (they move along the chip, each once); a part with a tighter limit
    /// never does.  Without a place nothing moves, and the answer is false.
    fn dock(&mut self, k: usize, only: Option<usize>, alike: bool, price: f64, held: &mut [u8]) -> bool {
        const FINE: i32 = 10; // places tried across the limit, each way
        let b = self.b;
        let l = &b.links[k];
        let mut ends: Vec<(usize, usize, usize)> = vec![]; // part to move, its pad, the pad to reach
        for &(p, q) in l.steps.iter().flatten() {
            for (p, q) in [(p, q), (q, p)] {
                let i = b.pads[p].part;
                if !b.parts[i].fixed && held[i] < 2 && (alike || held[i] == 0) && b.pads[q].part != i && only.map_or(true, |o| o == i) {
                    ends.push((i, p, q));
                }
            }
        }
        ends.sort_by(|a, c| area(&self.court[a.0]).total_cmp(&area(&self.court[c.0])).then(a.cmp(c)));
        let stays = |s: &State, held: &[u8], j: usize| {
            b.parts[j].fixed || if alike { held[j] == 2 || s.tight(j) < l.limit - 1e-9 } else { held[j] > 0 || s.tight(j) <= l.limit + 1e-9 }
        };
        for (i, p, q) in ends {
            let (home, goal) = (self.pose[i], self.pad[q]);
            let mut best: Option<((f64, f64), Pose)> = None;
            for turn in 0..4u8 {
                let t = Pose { turn, ..home };
                let (px, py) = turned(b.pads[p].x, b.pads[p].y, t);
                for (u, v) in (-FINE..=FINE).flat_map(|u| (-FINE..=FINE).map(move |v| (u, v))) {
                    let r = l.limit / FINE as f64;
                    let at = self.snap(Pose { x: goal.0 - px + u as f64 * r, y: goal.1 - py + v as f64 * r, ..t });
                    let d = self.step(&[(i, at)]).total(price);
                    let mut hard = b.parts[i].links.iter().filter(|&&j| b.links[j].hard).map(|&j| self.link_cost(j).hard).sum::<f64>();
                    hard += b.parts[i].aways.iter().map(|&a| self.away_cost(a).hard).sum::<f64>();
                    let (mut push, me) = (0.0, self.all[i]);
                    if hard == 0.0 {
                        hard += b.outside(&placed(&b.parts[i].edge, at));
                        hard += b.parts[i].forbid[at.flip as usize].iter().map(|r| clash(&self.court[i], r)).sum::<f64>();
                        for j in self.mesh.find(&me) {
                            if j != i && meet(&me, &self.all[j]) {
                                let h = self.pair(i, j).hard;
                                if stays(self, held, j) {
                                    hard += h;
                                } else {
                                    push += h;
                                }
                            }
                        }
                    }
                    self.step(&[(i, home)]);
                    if hard == 0.0 && best.map_or(true, |o| (push, d) < o.0) {
                        best = Some(((push, d), at));
                    }
                }
            }
            let Some((_, at)) = best else { continue };
            self.step(&[(i, at)]);
            held[i] = 2;
            let me = self.all[i];
            let mut aside: Vec<usize> = self.mesh.find(&me).into_iter()
                .filter(|&j| j != i && !stays(self, held, j) && meet(&me, &self.all[j]) && self.pair(i, j).hard > 0.0)
                .collect();
            aside.sort_by(|&x, &y| self.tight(x).total_cmp(&self.tight(y)).then(area(&self.court[x]).total_cmp(&area(&self.court[y]))).then(x.cmp(&y)));
            for j in aside {
                if !self.tightest(j).is_some_and(|n| self.dock(n, Some(j), alike, price, held)) {
                    self.reseat(j, price);
                }
            }
            return true;
        }
        false
    }

    /// True when a part breaks a rule where it stands, or stands in a rule that another part breaks: every kind of fault the price
    /// counts as hard names its parts here (the outline, a forbidden area, another part, a distance to keep or to stay within, room
    /// a pad needs and the part that takes it, a way that must stay wide and the part that stands in it).
    fn breaks(&self, i: usize) -> bool {
        let (b, q) = (self.b, &self.b.parts[i]);
        self.alone(i, &[]).hard + q.aways.iter().map(|&k| self.away_cost(k).hard).sum::<f64>() > 0.0
            || q.needs.iter().any(|&k| self.lack(b.needs[k].group) > 0.0)
            || q.links.iter().any(|&k| self.link_cost(k).hard > 0.0)
            || (0..b.ways.len()).any(|w| {
                self.way[w] > 0.0 && (b.ways[w].ends.iter().any(|e| e.0 == i) || {
                    let mut shut = false;
                    self.shadow(w, i, |_, _| shut = true);
                    shut
                })
            })
            || self.rooms.find(&self.span[i]).into_iter().filter(|&o| o != i && meet(&self.watch[o], &self.span[i])).any(|o| {
                b.parts[o].needs.iter().any(|&k| {
                    let d = &b.needs[k];
                    self.lack(d.group) > 0.0 && (0..d.rects.len()).any(|s| self.blocks(k, &self.spot[d.at + s], i))
                })
            })
    }

    /// True when a part would break no rule at `q`; it stays at `home`.
    fn fits(&mut self, i: usize, home: Pose, q: Pose) -> bool {
        self.step(&[(i, q)]);
        let ok = !self.breaks(i);
        self.step(&[(i, home)]);
        ok
    }
}

fn area(r: &Rect) -> f64 {
    (r[2] - r[0]) * (r[3] - r[1])
}

/// Directions to try on a ring: the square ring of radius `n`, in steps that keep about 0.4 mm between the points.
fn around(n: i32) -> Vec<(f64, f64)> {
    if n == 0 {
        return vec![(0.0, 0.0)];
    }
    let (r, by) = (n as f64, (n / 6).max(1) as usize);
    let mut out = vec![];
    for k in (-n..n).step_by(by) {
        let t = k as f64 / r;
        out.extend([(t, -1.0), (1.0, t), (-t, 1.0), (-1.0, -t)]);
    }
    out
}

/// Calls `f` with every cell of a `gx` x `gy` grid a rectangle touches and the part of the cell it covers.
fn shares(r: &Rect, o: (f64, f64), cell: f64, gx: usize, gy: usize, mut f: impl FnMut(usize, f64)) {
    let at = |v: f64, n: usize| (v / cell).floor().clamp(0.0, n as f64 - 1.0) as usize;
    for j in at(r[1] - o.1, gy)..=at(r[3] - o.1, gy) {
        let (lo, hi) = (o.1 + j as f64 * cell, o.1 + (j + 1) as f64 * cell);
        let dy = r[3].min(hi) - r[1].max(lo);
        for i in at(r[0] - o.0, gx)..=at(r[2] - o.0, gx) {
            let (lo, hi) = (o.0 + i as f64 * cell, o.0 + (i + 1) as f64 * cell);
            let dx = r[2].min(hi) - r[0].max(lo);
            if dx > 0.0 && dy > 0.0 {
                f(j * gx + i, dx * dy / (cell * cell));
            }
        }
    }
}

/// The derivative of the smooth width of a net along one axis by each of its pads (`v`: where they are, `soft`: the smoothing length).
fn pull(v: &[f64], soft: f64, out: &mut Vec<f64>) {
    let (lo, hi) = v.iter().fold((f64::MAX, f64::MIN), |(a, b), &x| (a.min(x), b.max(x)));
    let (mut sp, mut xp, mut sn, mut xn) = (0.0, 0.0, 0.0, 0.0);
    for &x in v {
        let (p, n) = (((x - hi) / soft).exp(), ((lo - x) / soft).exp());
        (sp, xp, sn, xn) = (sp + p, xp + x * p, sn + n, xn + x * n);
    }
    let (xp, xn) = (xp / sp, xn / sn);
    out.clear();
    out.extend(v.iter().map(|&x| {
        let (p, n) = (((x - hi) / soft).exp(), ((lo - x) / soft).exp());
        p * (1.0 + (x - xp) / soft) / sp - n * (1.0 - (x - xn) / soft) / sn
    }));
}

/// The spring start: every free part begins somewhere on the board, its nets and links draw it to what it is connected to, and
/// the copper and bodies of each face push apart where a face is fuller than it can be (the held parts and what lies outside the
/// outline are full from the beginning).  The push grows until the parts are spread; each part takes the quarter turn that points
/// its pads at their nets.  A fixed number of steps: the same input and seed give the same poses.  Nothing here is legal yet;
/// the search that follows seats the parts.
fn spring(b: &Board, rng: &mut Rng, room: f64) -> Vec<Pose> {
    const STEPS: usize = 320;
    const DRAW: usize = 60; // steps in which the nets alone draw the parts together
    let mut pose: Vec<Pose> = b.parts.iter().map(|p| Pose { x: p.x, y: p.y, turn: 0, flip: false }).collect();
    let n = b.movable.len();
    let (o, w, h) = ((b.bbox[0], b.bbox[1]), b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]);
    let mean = b.movable.iter().map(|&i| area(&b.parts[i].court)).sum::<f64>() / n as f64;
    let cell = (1.5 * mean.sqrt()).clamp(w.max(h) / 96.0, w.max(h) / 12.0);
    let (gx, gy) = ((w / cell).ceil().max(2.0) as usize, (h / cell).ceil().max(2.0) as usize);
    let faces = |p: &Part| [(p.body | p.sides) & FRONT != 0, (p.body | p.sides) & BACK != 0];
    // what is full before any free part stands: outside the outline, and the held parts
    let mut full = [vec![0f64; gx * gy], vec![0f64; gx * gy]];
    for k in 0..gx * gy {
        let (x, y) = (o.0 + (k % gx) as f64 * cell + cell / 2.0, o.1 + (k / gx) as f64 * cell + cell / 2.0);
        if x > b.bbox[2] || y > b.bbox[3] || !(b.plain || b.within(x, y)) {
            (full[0][k], full[1][k]) = (1.0, 1.0);
        }
    }
    for (i, p) in b.parts.iter().enumerate().filter(|(_, p)| p.fixed) {
        for s in (0..2).filter(|&s| faces(p)[s]) {
            shares(&placed(&p.court, pose[i]), o, cell, gx, gy, |k, f| full[s][k] = (full[s][k] + f).min(1.0));
        }
    }
    // the free parts: middle of the courtyard, half sizes, turn; the charge of a part is its courtyard with room for its traces
    let mid: Vec<(f64, f64)> = b.movable.iter().map(|&i| &b.parts[i].court).map(|c| ((c[0] + c[2]) / 2.0, (c[1] + c[3]) / 2.0)).collect();
    let half: Vec<(f64, f64)> = b.movable.iter().map(|&i| &b.parts[i].court).map(|c| ((c[2] - c[0]) / 2.0, (c[3] - c[1]) / 2.0)).collect();
    let mut grow = 1.5 * room.max(0.25).sqrt();
    for s in 0..2 {
        let want: f64 = b.movable.iter().filter(|&&i| faces(&b.parts[i])[s]).map(|&i| area(&b.parts[i].court)).sum();
        let free: f64 = full[s].iter().map(|f| (1.0 - f) * cell * cell).sum();
        if want > 0.0 {
            grow = grow.min(0.85 * free / want);
        }
    }
    let grow = grow.max(0.5);
    let mut at: Vec<(f64, f64)> = (0..n).map(|_| (o.0 + rng.unit() * w, o.1 + rng.unit() * h)).collect();
    let mut turn = vec![0u8; n];
    let slot: Vec<usize> = {
        let mut v = vec![usize::MAX; b.parts.len()];
        for (m, &i) in b.movable.iter().enumerate() {
            v[i] = m;
        }
        v
    };
    let size = |m: usize, t: u8| if t & 1 == 1 { (half[m].1, half[m].0) } else { half[m] };
    let spot = |k: usize, at: &[(f64, f64)], turn: &[u8]| -> (f64, f64) {
        let (c, i) = (&b.pads[k], b.pads[k].part);
        let m = slot[i];
        if m == usize::MAX {
            return (b.parts[i].x + c.x, b.parts[i].y + c.y);
        }
        let (x, y) = turned(c.x - mid[m].0, c.y - mid[m].1, Pose { x: 0.0, y: 0.0, turn: turn[m], flip: false });
        (at[m].0 + x, at[m].1 + y)
    };
    // every pull: the pads of a net, or the two pads of a link step, and its weight
    let mut pulls: Vec<(Vec<usize>, f64)> = b.nets.iter().filter(|t| t.weight > 0.0).map(|t| (t.pads.clone(), t.weight)).collect();
    for l in &b.links {
        pulls.extend(l.steps.iter().flatten().map(|&(p, q)| (vec![p, q], l.weight.max(1.0))));
    }
    let mut psi = [vec![0f64; gx * gy], vec![0f64; gx * gy]];
    let (mut g, mut m1, mut m2) = (vec![(0f64, 0f64); n], vec![(0f64, 0f64); n], vec![(0f64, 0f64); n]);
    let (mut push, mut scale) = (0f64, 0f64);
    let over = 2.0 / (1.0 + (std::f64::consts::PI / gx.max(gy) as f64).sin());
    let (mut xs, mut ys, mut dx, mut dy) = (vec![], vec![], vec![], vec![]);
    for step in 0..STEPS {
        let f = step as f64 / (STEPS - 1) as f64;
        let soft = cell * (4.0 - 3.5 * f);
        let mut wire = vec![(0f64, 0f64); n];
        for (pads, weight) in &pulls {
            xs.clear();
            ys.clear();
            for &k in pads {
                let (x, y) = spot(k, &at, &turn);
                xs.push(x);
                ys.push(y);
            }
            pull(&xs, soft, &mut dx);
            pull(&ys, soft, &mut dy);
            for (j, &k) in pads.iter().enumerate() {
                let m = slot[b.pads[k].part];
                if m != usize::MAX {
                    wire[m] = (wire[m].0 + weight * dx[j], wire[m].1 + weight * dy[j]);
                }
            }
        }
        // how full each face is, and the potential that pushes away from the full places
        let mut fill = full.clone();
        let rects: Vec<Rect> = (0..n)
            .map(|m| {
                let (hw, hh) = size(m, turn[m]);
                let (hw, hh) = ((hw * grow.sqrt()).max(cell / 2.0), (hh * grow.sqrt()).max(cell / 2.0));
                [at[m].0 - hw, at[m].1 - hh, at[m].0 + hw, at[m].1 + hh]
            })
            .collect();
        let charge = |m: usize| 4.0 * half[m].0 * half[m].1 * grow / (cell * cell);
        for m in 0..n {
            let thin = charge(m) * cell * cell / area(&rects[m]);
            for s in (0..2).filter(|&s| faces(&b.parts[b.movable[m]])[s]) {
                shares(&rects[m], o, cell, gx, gy, |k, f| fill[s][k] += f * thin);
            }
        }
        let mut spill = 0.0;
        for s in 0..2 {
            let mean = fill[s].iter().sum::<f64>() / (gx * gy) as f64;
            spill += fill[s].iter().map(|f| (f - 1.0).max(0.0)).sum::<f64>();
            for _ in 0..(gx.max(gy) / 3).max(8) {
                for j in 0..gy {
                    for i in 0..gx {
                        let (k, mut sum, mut cnt) = (j * gx + i, 0.0, 0.0);
                        for (ok, q) in [(i > 0, k.wrapping_sub(1)), (i + 1 < gx, k + 1), (j > 0, k.wrapping_sub(gx)), (j + 1 < gy, k + gx)] {
                            if ok {
                                sum += psi[s][q];
                                cnt += 1.0;
                            }
                        }
                        psi[s][k] += over * ((sum + fill[s][k] - mean) / cnt - psi[s][k]);
                    }
                }
            }
        }
        let spill = spill / (0..n).map(charge).sum::<f64>().max(1e-9);
        let mut dense = vec![(0f64, 0f64); n];
        for m in 0..n {
            for s in (0..2).filter(|&s| faces(&b.parts[b.movable[m]])[s]) {
                let (p, q) = (&psi[s], charge(m) * cell * cell / area(&rects[m]));
                shares(&rects[m], o, cell, gx, gy, |k, f| {
                    let (i, j) = (k % gx, k / gx);
                    let ex = p[if i + 1 < gx { k + 1 } else { k }] - p[if i > 0 { k - 1 } else { k }];
                    let ey = p[if j + 1 < gy { k + gx } else { k }] - p[if j > 0 { k - gx } else { k }];
                    dense[m] = (dense[m].0 + f * q * ex / 2.0, dense[m].1 + f * q * ey / 2.0);
                });
            }
        }
        if step == DRAW {
            let sum = |v: &[(f64, f64)]| v.iter().map(|d| d.0.abs() + d.1.abs()).sum::<f64>();
            scale = sum(&wire) / sum(&dense).max(1e-9);
            push = 0.05;
        } else if step > DRAW {
            push = (push * if spill > 0.1 { 1.05 } else { 0.97 }).clamp(0.05, 200.0);
        }
        let rate = cell * if step < DRAW { 1.0 } else { 0.7 - 0.6 * (step - DRAW) as f64 / (STEPS - DRAW) as f64 };
        for m in 0..n {
            g[m] = (wire[m].0 + push * scale * dense[m].0, wire[m].1 + push * scale * dense[m].1);
            m1[m] = (0.9 * m1[m].0 + 0.1 * g[m].0, 0.9 * m1[m].1 + 0.1 * g[m].1);
            m2[m] = (0.99 * m2[m].0 + 0.01 * g[m].0 * g[m].0, 0.99 * m2[m].1 + 0.01 * g[m].1 * g[m].1);
            let (c1, c2) = (1.0 - 0.9f64.powi(step as i32 + 1), 1.0 - 0.99f64.powi(step as i32 + 1));
            let go = |a: f64, v: f64| rate * (a / c1) / ((v / c2).sqrt() + 1e-9);
            let (hw, hh) = size(m, turn[m]);
            at[m].0 = (at[m].0 - go(m1[m].0, m2[m].0)).clamp(b.bbox[0] + hw.min(w / 2.0), b.bbox[2] - hw.min(w / 2.0));
            at[m].1 = (at[m].1 - go(m1[m].1, m2[m].1)).clamp(b.bbox[1] + hh.min(h / 2.0), b.bbox[3] - hh.min(h / 2.0));
        }
        if step >= DRAW && step % 20 == 0 {
            // the quarter turn that brings the pads of a part closest to the rest of their nets
            let mut aim: Vec<Vec<(usize, f64, f64, f64)>> = vec![vec![]; n];
            for (pads, weight) in &pulls {
                let all: Vec<(f64, f64)> = pads.iter().map(|&k| spot(k, &at, &turn)).collect();
                let (sx, sy) = all.iter().fold((0.0, 0.0), |a, p| (a.0 + p.0, a.1 + p.1));
                for (j, &k) in pads.iter().enumerate() {
                    let (m, rest) = (slot[b.pads[k].part], (pads.len() - 1) as f64);
                    if m != usize::MAX && rest > 0.0 {
                        aim[m].push((k, (sx - all[j].0) / rest, (sy - all[j].1) / rest, *weight));
                    }
                }
            }
            for m in 0..n {
                let mut best = (f64::MAX, turn[m]);
                for t in 0..4u8 {
                    let t = (turn[m] + t) & 3;
                    let far: f64 = aim[m]
                        .iter()
                        .map(|&(k, x, y, weight)| {
                            let (px, py) = turned(b.pads[k].x - mid[m].0, b.pads[k].y - mid[m].1, Pose { x: 0.0, y: 0.0, turn: t, flip: false });
                            weight * ((at[m].0 + px - x).abs() + (at[m].1 + py - y).abs())
                        })
                        .sum();
                    if far < best.0 - 1e-9 {
                        best = (far, t);
                    }
                }
                turn[m] = best.1;
            }
        }
    }
    for (m, &i) in b.movable.iter().enumerate() {
        let q = Pose { x: 0.0, y: 0.0, turn: turn[m], flip: false };
        let (x, y) = turned(mid[m].0, mid[m].1, q);
        pose[i] = Pose { x: ((at[m].0 - x) / b.grid).round() * b.grid, y: ((at[m].1 - y) / b.grid).round() * b.grid, ..q };
    }
    pose
}

// ---------------------------------------------------------------- the trace planner
// Every connection of a placement is laid as a trace on a grid of one track pitch, on every signal layer, so that a placement is
// judged by the traces it leaves room for and not by straight lines.  Traces run along the grid only: two slanted traces one cell
// apart would be closer than the clearance, and two could cross without sharing a cell.  Pads keep the traces of other nets a clearance away, a wide
// net takes the cells its width needs, a via takes its block of cells on every layer, and a pad that reaches its net through a
// copper area on another layer gets a via.  Nets may share cells at first; a shared cell costs more each round it stays shared
// (its history) and the nets that share one are laid again, in another order each round.  The best round is what counts, and the
// search ends when the count of shared cells has not fallen for `patience` rounds or the work it may do (cells looked at) is used.
// The plan is an estimate on a grid: its figures rank placements and show where traces jam; they are no proof of a clean route.
// What the grid says is clean is believed only after `Planner::exact`, which measures the laid traces and vias themselves.
const NOBODY: i32 = -1; // a cell no pad claims
const SHUT: i32 = -2; // a cell no trace may use
const HOP: f32 = 8.0; // a via, in cells of track
const CLEAN: u8 = 0; // why a plan ended: nothing is shared
const STALE: u8 = 1; // no fewer shared cells for `patience` rounds
const SPENT: u8 = 2; // the work it may do is used
const WALLED: u8 = 3; // no trace collides with another, but a pad cannot be reached or a via stands too close
const REFUTED: u8 = 4; // nothing collides on the grid, but the exact check faults a trace or a via
const STRUCK: u8 = 5; // the hard stop of the whole run (`cap`) struck
const ROUNDS: usize = 400;
const PUSH: f64 = 0.05; // of a cell's room: what a jam adds to its demand in the first round of the jam loop, twice that in the second, ...
const LOCAL: usize = 3000; // moves of the search of one jam round, for each part that stands where it jams

/// A laid trace as a line: its net, whether it only reaches a via, and its corners (layer, x, y).  A change of layer is a via, as
/// is the end of a trace that only reaches one.
type Drawn = (usize, bool, Vec<(usize, f64, f64)>);

/// The board's rules for copper (PLAN record).
#[derive(Clone, Copy, Default)]
struct Wire {
    track: f64,
    gap: f64,
    via: f64,
    drill: f64,
    holes: f64, // least copper-free distance between two holes
    edge: f64,  // copper to the outline
    keep: f64,  // the part of a pad's clearance the grid keeps (1; less only to test the exact check, which always measures the whole)
}

/// A net as the planner lays it.  `tap`: each pad only needs a via (its net is a copper area on another layer).
struct Job {
    net: usize,
    pads: Vec<usize>,
    tap: bool,
    brush: i32, // cells on each side of the centre line its width takes
    hole: i32,  // cells on each side of its middle a via of it takes
}

/// The traces of one job.
#[derive(Clone, Default)]
struct Laid {
    ends: Vec<u32>,      // the cells of its pads when it was laid
    runs: Vec<Vec<u32>>, // each connection, cell by cell
    vias: Vec<u32>,      // the cell of each via
    cells: Vec<u32>,     // every cell it takes, once
    missed: Vec<usize>,  // pads it did not reach
}

/// What a plan found.
#[derive(Clone, Default)]
struct Figures {
    jam: usize,   // cells that more than one net takes
    open: usize,  // pads not reached
    close: usize, // pairs of holes of one net that are too close
    exact: usize, // traces, vias and pads the exact check faults
    vias: usize,
    length: f64,
    rounds: usize,
    work: usize,
    stop: u8,
    hot: Vec<(f64, f64, f64)>, // where it jams: x, y, weight
    loops: usize, // rounds of the jam loop that were run
    first: usize, // the faults before the jam loop
    laid: Vec<Drawn>,
}

impl Figures {
    fn faults(&self) -> usize {
        self.jam + self.close + self.exact + 50 * self.open
    }
}

const TAPS: usize = 8; // up to so many taps of one net are one job
const PART_FROM: usize = 3; // from this round on only the pieces of a net that collide are laid again
const HAND: usize = 16_000; // cells to look at that make one more thread worth its start
const TILE: usize = 16; // cells: which traces may be laid side by side is decided on tiles of this size
const GRID_MAX: usize = 12_000_000; // cells of the grid on all layers: above it the planner lays nothing (and `main` says so)

/// The planner's grid on a board: its pitch (one track and one clearance) and its cells along x, along y and its layers.
fn grid(b: &Board, w: &Wire) -> (f64, usize, usize, usize) {
    let p = w.track + w.gap;
    if p <= 0.0 {
        return (p, 0, 0, 0);
    }
    (p, ((b.bbox[2] - b.bbox[0]) / p).ceil().max(1.0) as usize, ((b.bbox[3] - b.bbox[1]) / p).ceil().max(1.0) as usize, (b.layers as usize).max(1))
}

struct Planner<'a> {
    b: &'a Board,
    w: Wire,
    p: f64,
    gx: usize,
    gy: usize,
    nl: usize,
    apart: f64, // least distance between the middles of two vias of one net, in cells
    barred: Vec<u32>, // the cells of the rule areas that allow no track
    novia: Vec<bool>, // per cell of one layer: a rule area allows no via here
    own: Vec<i32>,
    occ: Vec<u16>,
    hist: Vec<f32>,
    jobs: Vec<Job>,
    laid: Vec<Laid>,
    spots: Vec<Vec<u32>>, // per pad: its cells
    mark: Vec<u32>,
    stamp: u32,
    jam: usize,
    work: usize,
    limit: usize, // the work this plan may do; a search that reaches it ends without a trace
    end: Instant, // the hard stop of the whole run
    out: u8,      // 0, or why the searches have ended: SPENT or STRUCK
    pf: f32,
    most: usize,  // the most threads that laid traces of this plan at once
    turns: usize, // jobs laid so far, with `work` the usual cost of one
    crew: Vec<Scratch>, // one for each thread that lays traces of this plan
}

/// What one thread needs to search a trace.  Everything else of the planner is only read while traces are searched.
struct Scratch {
    dist: Vec<f32>,
    prev: Vec<u32>,
    seen: Vec<u32>,
    done: Vec<u32>,
    aim: Vec<u32>,
    stamp: u32,
    aims: u32, // the stamp of the cells a trace may end on
    heap: std::collections::BinaryHeap<(std::cmp::Reverse<u32>, u32)>,
    dug: Vec<u32>,         // per cell of one layer: the search that asked for the price of a via here last ...
    toll: Vec<f32>,        // ... and the answer (infinite: none may stand); every layer asks, the answer is one
    room: [usize; 4],      // the box of cells this search may use
    work: usize,
    limit: usize,
    out: u8,
}

impl Scratch {
    fn new(per: usize, nl: usize) -> Scratch {
        let n = per * nl + 1;
        Scratch {
            dist: vec![0.0; n],
            prev: vec![0; n],
            seen: vec![0; n],
            done: vec![0; n],
            aim: vec![0; n],
            stamp: 0,
            aims: 0,
            heap: Default::default(),
            dug: vec![0; per],
            toll: vec![0.0; per],
            room: [0; 4],
            work: 0,
            limit: usize::MAX,
            out: 0,
        }
    }
}

impl<'a> Planner<'a> {
    /// None when the input has no PLAN record or the board is too large for a grid of one track pitch.
    /// `crew`: how many threads lay traces side by side; the plan is the same with any number.
    fn new(b: &'a Board, crew: usize) -> Option<Planner<'a>> {
        let w = b.wire?;
        let (p, gx, gy, nl) = grid(b, &w);
        if p <= 0.0 || gx * gy * nl > GRID_MAX {
            return None;
        }
        let cells = |width: f64| ((width / 2.0 + w.gap + w.track / 2.0) / p - 1e-9).ceil() as i32 - 1;
        // what a net keeps clear beyond the board's clearance (its class) counts as copper on the grid; a via is as large as its
        // copper with that clearance or its hole with the hole clearance needs, whichever is more
        let more = |k: usize| 2.0 * (b.nets[k].gap - w.gap).max(0.0);
        let hole = |k: usize| cells(w.via.max(w.drill + 2.0 * (b.hole_gap - w.gap)) + more(k)).max(0);
        let mut jobs: Vec<Job> = (0..b.nets.len())
            .filter(|&k| b.nets[k].weight > 0.0 && b.nets[k].pads.len() > 1)
            .map(|k| Job { net: k, pads: b.nets[k].pads.clone(), tap: false, brush: cells(b.nets[k].width - w.gap + more(k)).max(0), hole: hole(k) })
            .collect();
        let mut taps: Vec<(usize, usize)> = b.taps.iter().filter(|&&k| b.pads[k].net >= 0).map(|&k| (b.pads[k].net as usize, k)).collect();
        taps.sort_by_key(|&(net, k)| (net, b.pads[k].part, k));
        taps.dedup();
        // the taps of a net are one job while they are few; a net with many (a ground of a thousand pads) has one job per part,
        // so that a fault at one pad does not tear up the vias of the whole board.  By part, not by place: the jobs stay the
        // same when parts move, and an earlier plan can be taken over
        let mut many = vec![0usize; b.nets.len()];
        taps.iter().for_each(|t| many[t.0] += 1);
        for (net, k) in taps {
            match jobs.last_mut() {
                Some(j) if j.tap && j.net == net && (many[net] <= TAPS || b.pads[*j.pads.last().unwrap()].part == b.pads[k].part) => j.pads.push(k),
                _ => jobs.push(Job { net, pads: vec![k], tap: true, brush: cells(w.track + more(net)).max(0), hole: hole(net) }),
            }
        }
        let n = gx * gy * nl;
        // the rule areas do not move: the cells a track of the least width cannot use, and those a via cannot stand on
        let (mut barred, mut novia) = (vec![], vec![false; gx * gy]);
        for a in &b.bars {
            let r = a.pts.iter().fold([f64::MAX, f64::MAX, f64::MIN, f64::MIN], |r, q| [r[0].min(q.0), r[1].min(q.1), r[2].max(q.0), r[3].max(q.1)]);
            let reach = w.via.max(w.track) / 2.0 + p;
            let (x0, y0) = ((((r[0] - reach - b.bbox[0]) / p).floor().max(0.0)) as usize, (((r[1] - reach - b.bbox[1]) / p).floor().max(0.0)) as usize);
            let (x1, y1) = ((((r[2] + reach - b.bbox[0]) / p).ceil() as usize).min(gx), (((r[3] + reach - b.bbox[1]) / p).ceil() as usize).min(gy));
            for y in y0..y1 {
                for x in x0..x1 {
                    let m = (b.bbox[0] + (x as f64 + 0.5) * p, b.bbox[1] + (y as f64 + 0.5) * p);
                    let d = a.far(m, m);
                    if a.vias && d < w.via / 2.0 {
                        novia[y * gx + x] = true;
                    }
                    if a.tracks && d < w.track / 2.0 {
                        barred.extend((0..nl).filter(|&l| a.layers >> l & 1 == 1).map(|l| ((l * gy + y) * gx + x) as u32));
                    }
                }
            }
        }
        Some(Planner {
            b,
            w,
            p,
            gx,
            gy,
            nl,
            barred,
            novia,
            apart: (w.drill + w.holes) / p,
            own: vec![NOBODY; n],
            occ: vec![0; n],
            hist: vec![0.0; n],
            laid: (0..jobs.len()).map(|_| Laid::default()).collect(),
            jobs,
            spots: vec![vec![]; b.pads.len()],
            mark: vec![0; n + 1],
            stamp: 0,
            jam: 0,
            work: 0,
            turns: 0,
            limit: usize::MAX,
            end: Instant::now(),
            out: 0,
            pf: 0.5,
            most: 0,
            crew: (0..crew.max(1)).map(|_| Scratch::new(gx * gy, nl)).collect(),
        })
    }

    fn at(&self, node: u32) -> (usize, usize, usize) {
        let (c, n) = (node as usize % (self.gx * self.gy), node as usize / (self.gx * self.gy));
        (n, c % self.gx, c / self.gx)
    }

    fn node(&self, l: usize, x: usize, y: usize) -> u32 {
        ((l * self.gy + y) * self.gx + x) as u32
    }

    /// The cells whose middle lies in a rectangle, on the layers of `mask` (both faces = every layer).
    fn within(&self, r: &Rect, mask: u8, mut f: impl FnMut(u32)) {
        let (o, p) = ((self.b.bbox[0], self.b.bbox[1]), self.p);
        let lo = |v: f64| ((v / p - 0.5).ceil().max(0.0)) as usize;
        let hi = |v: f64, n: usize| ((v / p - 0.5).floor().min(n as f64 - 1.0)) as i64;
        let layers = match mask & 3 {
            3 => 0..self.nl,
            FRONT => 0..1,
            BACK => self.nl - 1..self.nl,
            _ => 0..0,
        };
        for l in layers {
            for y in lo(r[1] - o.1) as i64..=hi(r[3] - o.1, self.gy) {
                for x in lo(r[0] - o.0) as i64..=hi(r[2] - o.0, self.gx) {
                    f(self.node(l, x as usize, y as usize));
                }
            }
        }
    }

    /// Who may use each cell for the parts as they stand: the outline, every pad with its clearance, every hole.
    fn field(&mut self, s: &State) {
        let (b, w, p) = (self.b, self.w, self.p);
        self.own.fill(NOBODY);
        self.occ.fill(0);
        self.hist.fill(0.0);
        self.jam = 0;
        let (keep, per) = (w.edge + w.track / 2.0, self.gx * self.gy);
        for c in 0..per {
            let (x, y) = (b.bbox[0] + (c % self.gx) as f64 * p + p / 2.0, b.bbox[1] + (c / self.gx) as f64 * p + p / 2.0);
            let mut out = x - b.bbox[0] < keep || y - b.bbox[1] < keep || b.bbox[2] - x < keep || b.bbox[3] - y < keep;
            if !out && !b.plain {
                out = !b.within(x, y)
                    || b.segs.iter().any(|g| {
                        let (dx, dy) = (g[2] - g[0], g[3] - g[1]);
                        let t = (((x - g[0]) * dx + (y - g[1]) * dy) / (dx * dx + dy * dy).max(1e-12)).clamp(0.0, 1.0);
                        (x - g[0] - t * dx).hypot(y - g[1] - t * dy) < keep
                    });
            }
            if out {
                for l in 0..self.nl {
                    self.own[l * per + c] = SHUT;
                }
            }
        }
        for &n in &self.barred {
            self.own[n as usize] = SHUT;
        }
        let mut list: Vec<u32> = vec![];
        for k in 0..b.pads.len() {
            let (r, q) = (s.copper(k), &b.pads[k]);
            let (mask, net) = (swapped(q.layers, s.pose[q.part].flip), if q.net < 0 { SHUT } else { q.net as i32 });
            let halo = w.keep * (w.gap.max(if q.net < 0 { 0.0 } else { b.nets[q.net as usize].gap }) + w.track / 2.0);
            list.clear();
            self.within(&[r[0] - halo, r[1] - halo, r[2] + halo, r[3] + halo], mask, |n| list.push(n));
            for &n in &list {
                let o = &mut self.own[n as usize];
                *o = if *o == NOBODY || *o == net { net } else { SHUT };
            }
        }
        for (i, part) in b.parts.iter().enumerate() {
            for h in &part.holes {
                let (x, y) = turned(h.x, h.y, s.pose[i]);
                let (x, y, e) = (s.pose[i].x + x, s.pose[i].y + y, h.ex + b.hole_gap + w.track / 2.0);
                let net = if h.net < 0 { SHUT } else { h.net as i32 };
                list.clear();
                self.within(&[x - e, y - e, x + e, y + e], 3, |n| list.push(n));
                for &n in &list {
                    let o = &mut self.own[n as usize];
                    *o = if *o == NOBODY || *o == net { net } else { SHUT };
                }
            }
        }
        for k in 0..b.pads.len() {
            let (r, q) = (s.copper(k), &b.pads[k]);
            let mask = swapped(q.layers, s.pose[q.part].flip);
            list.clear();
            if q.net >= 0 {
                self.within(&r, mask, |n| list.push(n));
                let (x, y) = s.pad[k];
                self.within(&[x - p / 2.0, y - p / 2.0, x + p / 2.0 - 1e-9, y + p / 2.0 - 1e-9], mask, |n| list.push(n));
                list.sort();
                list.dedup();
                for &n in &list {
                    self.own[n as usize] = q.net as i32;
                }
            }
            self.spots[k] = list.clone();
        }
    }

    /// True when a trace of `net` may have its middle on a cell: nobody else's, and with a brush nothing of another net beside it.
    /// Inside the clearance of its own pads a wide trace may be as narrow as it must.
    fn free(&self, net: i32, brush: i32, node: u32) -> bool {
        let o = self.own[node as usize];
        if o == net || (o == NOBODY && brush == 0) {
            return true;
        }
        if o != NOBODY {
            return false;
        }
        let (l, x, y) = self.at(node);
        for v in y as i32 - brush..=y as i32 + brush {
            for u in x as i32 - brush..=x as i32 + brush {
                if u < 0 || v < 0 || u >= self.gx as i32 || v >= self.gy as i32 {
                    return false;
                }
                let o = self.own[self.node(l, u as usize, v as usize) as usize];
                if o != NOBODY && o != net {
                    return false;
                }
            }
        }
        true
    }

    /// The cells a trace with its middle on `node` takes.
    fn brushed(&self, net: i32, brush: i32, node: u32, mut f: impl FnMut(u32)) {
        if brush == 0 {
            return f(node);
        }
        let (l, x, y) = self.at(node);
        for v in (y as i32 - brush).max(0)..=(y as i32 + brush).min(self.gy as i32 - 1) {
            for u in (x as i32 - brush).max(0)..=(x as i32 + brush).min(self.gx as i32 - 1) {
                let n = self.node(l, u as usize, v as usize);
                if self.own[n as usize] == NOBODY || self.own[n as usize] == net {
                    f(n);
                }
            }
        }
    }

    /// How much dearer a cell is than an empty one: its history, and the nets that take it now.
    fn dear(&self, net: i32, brush: i32, node: u32) -> f32 {
        let mut others = 0u32;
        self.brushed(net, brush, node, |n| others += self.occ[n as usize] as u32);
        (1.0 + self.hist[node as usize]) * (1.0 + self.pf * others as f32)
    }

    /// The block of cells a via in the middle of cell `c` (of one layer) takes, on every layer.
    fn block(&self, c: usize, hole: i32, mut f: impl FnMut(Option<u32>)) {
        let (x, y) = ((c % self.gx) as i32, (c / self.gx) as i32);
        for l in 0..self.nl {
            for v in y - hole..=y + hole {
                for u in x - hole..=x + hole {
                    f(if u < 0 || v < 0 || u >= self.gx as i32 || v >= self.gy as i32 { None } else { Some(self.node(l, u as usize, v as usize)) });
                }
            }
        }
    }

    /// The price of a via of `net` in cell `c`, None where none may stand: on a pad or within its clearance, on the copper or
    /// too near a hole of another net, off the board, or too close to another via of the same net (`vias`).
    fn via(&self, net: i32, hole: i32, c: usize, vias: &[u32]) -> Option<f32> {
        let (mut ok, mut others, mut worn) = (!self.novia[c], 0u32, 0f32);
        for l in 0..self.nl {
            ok &= self.own[l * self.gx * self.gy + c] == NOBODY;
        }
        self.block(c, hole, |n| match n {
            Some(n) if self.own[n as usize] == NOBODY || self.own[n as usize] == net => {
                others += self.occ[n as usize] as u32;
                worn = worn.max(self.hist[n as usize]);
            }
            _ => ok = false,
        });
        let (x, y) = ((c % self.gx) as f64, (c / self.gx) as f64);
        ok &= vias.iter().all(|&v| v as usize == c || (x - (v as usize % self.gx) as f64).hypot(y - (v as usize / self.gx) as f64) >= self.apart);
        ok.then(|| HOP * (1.0 + worn) * (1.0 + self.pf * others as f32))
    }

    /// The cheapest trace of `net` from the cells `from` to a cell marked as an aim (within `goal`, a box of cells), or with
    /// no goal to the nearest place for a via.  -> its cells, the first one of `from`; a via is a step to the same cell of
    /// another layer, or with no goal the end of the trace.  It stays in the box `room` of its scratch.
    fn search(&self, sc: &mut Scratch, net: i32, (brush, hole): (i32, i32), from: &[u32], goal: Option<[usize; 4]>, vias: &[u32]) -> Option<Vec<u32>> {
        let (per, sink) = (self.gx * self.gy, (self.gx * self.gy * self.nl) as u32);
        sc.stamp += 1;
        let stamp = sc.stamp;
        sc.heap.clear();
        let ahead = |x: usize, y: usize| -> f32 {
            let Some(g) = goal else { return 0.0 };
            (g[0].saturating_sub(x).max(x.saturating_sub(g[2])) + g[1].saturating_sub(y).max(y.saturating_sub(g[3]))) as f32
        };
        for &n in from {
            let (_, x, y) = self.at(n);
            (sc.dist[n as usize], sc.prev[n as usize], sc.seen[n as usize]) = (0.0, u32::MAX, stamp);
            sc.heap.push((std::cmp::Reverse(ahead(x, y).to_bits()), n));
        }
        let mut end = None;
        while let Some((_, n)) = sc.heap.pop() {
            if sc.done[n as usize] == stamp {
                continue;
            }
            sc.done[n as usize] = stamp;
            if n == sink || (goal.is_some() && sc.aim[n as usize] == sc.aims) {
                end = Some(n);
                break;
            }
            // the limits are read here, cell by cell: one round over all nets of a large board is more than a whole budget
            if sc.out == 0 && sc.work >= sc.limit {
                sc.out = SPENT;
            }
            if sc.out == 0 && sc.work % 4096 == 0 && Instant::now() > self.end {
                sc.out = STRUCK;
            }
            if sc.out != 0 {
                return None;
            }
            sc.work += 1;
            let (l, x, y) = self.at(n);
            let d = sc.dist[n as usize];
            let relax = |sc: &mut Scratch, m: u32, cost: f32, h: f32| {
                let i = m as usize;
                if sc.done[i] != stamp && (sc.seen[i] != stamp || d + cost < sc.dist[i]) {
                    (sc.dist[i], sc.prev[i], sc.seen[i]) = (d + cost, n, stamp);
                    sc.heap.push((std::cmp::Reverse((d + cost + h).to_bits()), m));
                }
            };
            for (u, v) in [(-1i32, 0i32), (1, 0), (0, -1), (0, 1)] {
                let (ax, ay) = (x as i32 + u, y as i32 + v);
                if ax < sc.room[0] as i32 || ay < sc.room[1] as i32 || ax > sc.room[2] as i32 || ay > sc.room[3] as i32 {
                    continue;
                }
                let m = self.node(l, ax as usize, ay as usize);
                if sc.done[m as usize] != stamp && self.free(net, brush, m) {
                    let cost = self.dear(net, brush, m);
                    relax(sc, m, cost, ahead(ax as usize, ay as usize));
                }
            }
            if goal.is_none() || self.nl > 1 {
                let c = n as usize % per;
                if sc.dug[c] != stamp {
                    (sc.dug[c], sc.toll[c]) = (stamp, self.via(net, hole, c, vias).unwrap_or(f32::INFINITY));
                }
                let cost = sc.toll[c];
                if cost.is_finite() {
                    if goal.is_none() {
                        relax(sc, sink, cost, 0.0);
                    } else {
                        for k in (0..self.nl).filter(|&k| k != l) {
                            let m = self.node(k, x, y);
                            if self.free(net, brush, m) {
                                relax(sc, m, cost, ahead(x, y));
                            }
                        }
                    }
                }
            }
        }
        let mut n = if end? == sink { sc.prev[sink as usize] } else { end? };
        let mut run = vec![n];
        while sc.prev[n as usize] != u32::MAX {
            n = sc.prev[n as usize];
            run.push(n);
        }
        run.reverse();
        Some(run)
    }

    /// The box of cells job `j` is searched in: its pads (and what is kept of it) with room round them, more in every round.
    fn room(&self, j: usize, keep: &[Vec<u32>], round: usize, wide: bool) -> [usize; 4] {
        let whole = [0, 0, self.gx - 1, self.gy - 1];
        if wide {
            return whole;
        }
        let cells = self.jobs[j].pads.iter().flat_map(|&k| &self.spots[k]).chain(keep.iter().flatten());
        let r = cells.map(|&n| self.at(n)).fold([usize::MAX, usize::MAX, 0, 0], |r, (_, x, y)| [r[0].min(x), r[1].min(y), r[2].max(x), r[3].max(y)]);
        if r[0] == usize::MAX {
            return whole;
        }
        let more = (24 + ((r[2] - r[0]).max(r[3] - r[1]) / 4).min(60)) * (4 + round) / 4;
        [r[0].saturating_sub(more), r[1].saturating_sub(more), (r[2] + more).min(self.gx - 1), (r[3] + more).min(self.gy - 1)]
    }

    /// Lays the jobs `list`, those side by side whose boxes do not touch: such a trace reads no cell that another one of its
    /// batch takes, so which thread lays it, and when, changes nothing.  Never lay traces side by side that cannot see each
    /// other: most of them collide and the plan stops getting better.  A job that finds no way in its box is laid once more
    /// alone on the whole board.
    fn route_all(&mut self, list: &[usize], round: usize, part: bool) {
        // a job is taken up when its turn comes, not all at once: it then sees where the others lie, those still to be laid as well
        let mut todo: Vec<(usize, Option<Vec<Vec<u32>>>, bool)> = list.iter().map(|&j| (j, None, false)).collect();
        let (tx, ty) = (self.gx / TILE + 1, self.gy / TILE + 1);
        let mut full = vec![0u32; tx * ty];
        let mut turn = 0;
        while !todo.is_empty() {
            turn += 1;
            let (mut batch, mut rest) = (vec![], vec![]);
            let mut lots = tx * ty; // tiles still free: a full board ends the look through the list
            for t in todo {
                if lots == 0 {
                    rest.push(t);
                    continue;
                }
                if round > 0 && t.1.is_none() && self.laid[t.0].missed.is_empty() && self.laid[t.0].cells.iter().all(|&n| self.occ[n as usize] < 2) {
                    continue; // what it collided with has gone elsewhere in this round: it stays
                }
                let kept = t.1.clone().unwrap_or_else(|| if part { self.sound(t.0) } else { vec![] });
                let room = self.room(t.0, &kept, round, t.2);
                let rim = self.jobs[t.0].brush.max(self.jobs[t.0].hole).max(0) as usize;
                let (x0, y0) = (room[0].saturating_sub(rim) / TILE, room[1].saturating_sub(rim) / TILE);
                let (x1, y1) = ((room[2] + rim).min(self.gx - 1) / TILE, (room[3] + rim).min(self.gy - 1) / TILE);
                if (y0..=y1).any(|y| full[y * tx + x0..=y * tx + x1].iter().any(|&f| f == turn)) {
                    rest.push(t);
                    continue;
                }
                (y0..=y1).for_each(|y| full[y * tx + x0..=y * tx + x1].fill(turn));
                lots -= (y1 + 1 - y0) * (x1 + 1 - x0);
                batch.push(((t.0, kept, t.2), t.1.is_none(), room));
            }
            for k in 0..batch.len() {
                let ((j, keep, _), fresh, _) = &batch[k];
                if *fresh {
                    let (j, at) = (*j, self.cells(*j, keep, &self.bored(*j, keep)));
                    self.lift(j);
                    self.hold(&at, 1); // what a job keeps stays taken while it is laid again
                }
            }
            let spare = self.limit.saturating_sub(self.work);
            let mut crew = std::mem::take(&mut self.crew);
            let mut done: Vec<Option<(Laid, usize, u8)>> = batch.iter().map(|_| None).collect();
            let hands = {
                let (me, batch, next) = (&*self, &batch, std::sync::atomic::AtomicUsize::new(0));
                let lay = |sc: &mut Scratch| {
                    let mut got = vec![];
                    loop {
                        let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                        let Some(((j, keep, _), _, room)) = batch.get(i) else { return got };
                        (sc.work, sc.limit, sc.out, sc.room) = (0, spare, me.out, *room);
                        let laid = me.route(sc, *j, keep);
                        got.push((i, laid, sc.work, sc.out));
                    }
                };
                // a thread that starts for a few short traces costs more than it lays: as many as the usual job makes worth it
                let due = batch.len() * (self.work / self.turns.max(1));
                let hands = crew.len().min(batch.len()).min(1 + due / HAND);
                let mut all = vec![];
                if hands < 2 {
                    all = lay(&mut crew[0]);
                } else {
                    std::thread::scope(|scope| {
                        let run: Vec<_> = crew[..hands].iter_mut().map(|sc| scope.spawn(|| lay(sc))).collect();
                        all = run.into_iter().flat_map(|h| h.join().expect("a thread that lays traces")).collect();
                    });
                }
                for (i, laid, work, out) in all {
                    done[i] = Some((laid, work, out));
                }
                hands
            };
            self.most = self.most.max(hands);
            self.crew = crew;
            // taken in the order of the list: the work is added up the same way with any number of threads
            for ((t, _, room), got) in batch.into_iter().zip(done) {
                let (j, keep, wide) = t;
                let (mut laid, work, out) = got.expect("every job of a batch is laid");
                let whole = wide || room == [0, 0, self.gx - 1, self.gy - 1];
                self.turns += 1;
                self.work += work;
                if self.out == 0 && out != 0 {
                    self.out = out;
                }
                if self.work > self.limit {
                    (self.work, self.out) = (self.limit, if self.out == 0 { SPENT } else { self.out });
                    laid = self.unlaid(j); // it was laid with work that was not there any more
                }
                if !laid.missed.is_empty() && !whole && self.out == 0 {
                    rest.push((j, Some(keep), true));
                    continue;
                }
                let at = self.cells(j, &keep, &self.bored(j, &keep));
                self.hold(&at, -1);
                self.take(j, laid);
            }
            todo = rest;
        }
    }

    /// Job `j` without a trace: every pad that needs one is missed.
    fn unlaid(&self, j: usize) -> Laid {
        let pads = &self.jobs[j].pads;
        Laid { ends: pads.iter().flat_map(|&k| self.spots[k].iter().copied()).collect(), missed: pads[if self.jobs[j].tap { 0 } else { 1 }..].to_vec(), ..Laid::default() }
    }

    /// Counts (`by` 1) or releases (-1) cells that a job keeps while it is laid again.
    fn hold(&mut self, cells: &[u32], by: i32) {
        for &n in cells {
            let o = &mut self.occ[n as usize];
            if by > 0 {
                *o += 1;
                self.jam += (*o == 2) as usize;
            } else {
                self.jam -= (*o == 2) as usize;
                *o -= 1;
            }
        }
    }

    /// The places where the traces `runs` of job `j` change the layer; a tap ends in a via.
    fn bored(&self, j: usize, runs: &[Vec<u32>]) -> Vec<u32> {
        let per = self.gx * self.gy;
        let cell = |n: u32| (n as usize % per) as u32;
        let mut vias: Vec<u32> = vec![];
        for run in runs {
            let last = run.last().map(|&n| cell(n)).filter(|_| self.jobs[j].tap);
            for v in run.windows(2).filter(|w| cell(w[0]) == cell(w[1])).map(|w| cell(w[0])).chain(last) {
                if !vias.contains(&v) {
                    vias.push(v);
                }
            }
        }
        vias
    }

    /// The traces of job `j` that share no cell with another net: they stay when the job is laid again.
    fn sound(&self, j: usize) -> Vec<Vec<u32>> {
        let runs = &self.laid[j].runs;
        if runs.len() < 2 {
            return vec![];
        }
        runs.iter().filter(|r| self.cells(j, std::slice::from_ref(r), &self.bored(j, std::slice::from_ref(r))).iter().all(|&n| self.occ[n as usize] < 2)).cloned().collect()
    }

    /// Finds the traces of job `j` on what the others have taken, beside the traces `keep` it has already.
    fn route(&self, sc: &mut Scratch, j: usize, keep: &[Vec<u32>]) -> Laid {
        let (net, brush, tap, pads) = (self.jobs[j].net as i32, (self.jobs[j].brush, self.jobs[j].hole), self.jobs[j].tap, &self.jobs[j].pads);
        let (per, mut out) = (self.gx * self.gy, Laid::default());
        out.ends = pads.iter().flat_map(|&k| self.spots[k].iter().copied()).collect();
        out.runs = keep.to_vec();
        out.vias = self.bored(j, keep);
        // what a trace costs counts the cells of the others: its own kept ones are not in its way, and `dear` would count them.
        // They are cells of the tree or aims, so a search that meets them ends there or began there
        if tap {
            for &k in pads {
                if keep.iter().any(|r| r.first().is_some_and(|n| self.spots[k].contains(n))) {
                    continue;
                }
                match self.search(sc, net, brush, &self.spots[k], None, &out.vias) {
                    Some(run) => {
                        let v = (*run.last().unwrap() as usize % per) as u32;
                        if !out.vias.contains(&v) {
                            out.vias.push(v); // two pads may share a via
                        }
                        out.runs.push(run);
                    }
                    None => out.missed.push(k),
                }
            }
        } else {
            // the pieces of the net: every pad, with the kept traces that touch it
            let mut piece = self.pieces(pads, keep);
            let mut tree = piece[0].1.clone();
            let spot = |k: usize| self.spots[k].first().map(|&n| self.at(n)).unwrap_or((0, 0, 0));
            let apart = |a: &[usize], z: &[usize]| a.iter().flat_map(|&a| z.iter().map(move |&z| (a, z))).map(|(a, z)| spot(a).1.abs_diff(spot(z).1) + spot(a).2.abs_diff(spot(z).2)).min().unwrap_or(0);
            let first = piece.remove(0).0;
            let mut left = piece;
            let mut near: Vec<usize> = left.iter().map(|p| apart(&p.0, &first)).collect();
            while !left.is_empty() {
                sc.stamp += 1;
                sc.aims = sc.stamp;
                for &n in left.iter().flat_map(|p| &p.1) {
                    sc.aim[n as usize] = sc.aims;
                }
                // towards the piece that is nearest to what is joined already; any piece of the net that is met on the way ends the trace
                let next = (0..left.len()).min_by_key(|&i| (near[i], i)).unwrap();
                let mut goal = [usize::MAX, usize::MAX, 0, 0];
                for &n in &left[next].1 {
                    let (_, x, y) = self.at(n);
                    goal = [goal[0].min(x), goal[1].min(y), goal[2].max(x), goal[3].max(y)];
                }
                let Some(run) = self.search(sc, net, brush, &tree, Some(goal), &out.vias) else {
                    out.missed.extend(left.iter().flat_map(|p| &p.0));
                    break;
                };
                let end = *run.last().unwrap();
                let k = left.iter().position(|p| p.1.contains(&end)).unwrap();
                for w in run.windows(2) {
                    if w[0] as usize % per == w[1] as usize % per && !out.vias.contains(&((w[0] as usize % per) as u32)) {
                        out.vias.push((w[0] as usize % per) as u32);
                    }
                }
                let got = left.swap_remove(k);
                near.swap_remove(k);
                tree.extend(&run);
                tree.extend(&got.1);
                out.runs.push(run);
                for (i, p) in left.iter().enumerate() {
                    near[i] = near[i].min(apart(&p.0, &got.0));
                }
            }
            if !keep.is_empty() && out.missed.is_empty() {
                out.runs = self.pruned(&out.runs, &out.ends);
                out.vias = self.bored(j, &out.runs);
            }
        }
        out.cells = self.cells(j, &out.runs, &out.vias);
        out
    }

    /// The pads `pads` and the traces `keep`, joined where they share a cell: (pads, cells) of every piece that holds a pad, the
    /// first pad's first.  A kept trace that touches no pad any more belongs to no piece and is left out by `pruned`.
    fn pieces(&self, pads: &[usize], keep: &[Vec<u32>]) -> Vec<(Vec<usize>, Vec<u32>)> {
        let n = pads.len();
        let mut up: Vec<usize> = (0..n + keep.len()).collect();
        fn top(up: &mut [usize], mut i: usize) -> usize {
            while up[i] != i {
                up[i] = up[up[i]];
                i = up[i];
            }
            i
        }
        if !keep.is_empty() {
            let mut who: std::collections::HashMap<u32, usize> = Default::default();
            for i in 0..n + keep.len() {
                for &c in if i < n { &self.spots[pads[i]] } else { &keep[i - n] } {
                    let o = *who.entry(c).or_insert(i);
                    let (a, z) = (top(&mut up, o), top(&mut up, i));
                    up[a.max(z)] = a.min(z);
                }
            }
        }
        let mut out: Vec<(Vec<usize>, Vec<u32>)> = vec![];
        let mut slot = vec![usize::MAX; up.len()];
        for i in 0..up.len() {
            let r = top(&mut up, i);
            if slot[r] == usize::MAX {
                if i >= n {
                    continue; // pads come first: this trace touches none
                }
                slot[r] = out.len();
                out.push((vec![], vec![]));
            }
            let o = &mut out[slot[r]];
            if i < n {
                o.0.push(pads[i]);
                o.1.extend(&self.spots[pads[i]]);
            } else {
                o.1.extend(&keep[i - n]);
            }
        }
        out
    }

    /// The traces `runs` of one net without the ends that lead nowhere, cut where they branch and at the cells `ends` of the pads.
    fn pruned(&self, runs: &[Vec<u32>], ends: &[u32]) -> Vec<Vec<u32>> {
        let mut next: std::collections::BTreeMap<u32, Vec<u32>> = Default::default();
        for w in runs.iter().flat_map(|r| r.windows(2)) {
            for (a, z) in [(w[0], w[1]), (w[1], w[0])] {
                let l = next.entry(a).or_default();
                if !l.contains(&z) {
                    l.push(z);
                }
            }
        }
        let pad: std::collections::HashSet<u32> = ends.iter().copied().collect();
        let mut loose: Vec<u32> = next.iter().filter(|(n, l)| l.len() == 1 && !pad.contains(n)).map(|(&n, _)| n).collect();
        while let Some(n) = loose.pop() {
            let Some(l) = next.remove(&n) else { continue };
            for m in l {
                if let Some(o) = next.get_mut(&m) {
                    o.retain(|&k| k != n);
                    if o.is_empty() {
                        next.remove(&m);
                    } else if o.len() == 1 && !pad.contains(&m) {
                        loose.push(m);
                    }
                }
            }
        }
        let knot = |n: u32, l: &Vec<u32>| l.len() != 2 || pad.contains(&n);
        let mut gone: std::collections::HashSet<(u32, u32)> = Default::default();
        let mut out = vec![];
        for all in [false, true] {
            for (&n, l) in &next {
                if !all && !knot(n, l) {
                    continue; // the second time round: what is left are closed loops
                }
                for &m in l {
                    if gone.contains(&(n, m)) {
                        continue;
                    }
                    let (mut a, mut z, mut run) = (n, m, vec![n]);
                    loop {
                        gone.insert((a, z));
                        gone.insert((z, a));
                        run.push(z);
                        let l = &next[&z];
                        if knot(z, l) || z == n {
                            break;
                        }
                        let k = if l[0] == a { l[1] } else { l[0] };
                        (a, z) = (z, k);
                    }
                    out.push(run);
                }
            }
        }
        out
    }

    /// Every cell the traces `runs` and the vias `vias` of job `j` take, once.
    fn cells(&self, j: usize, runs: &[Vec<u32>], vias: &[u32]) -> Vec<u32> {
        let (net, brush) = (self.jobs[j].net as i32, self.jobs[j].brush);
        let mut cells: Vec<u32> = vec![];
        for run in runs {
            for &n in run {
                self.brushed(net, brush, n, |m| cells.push(m));
            }
        }
        for &v in vias {
            self.block(v as usize, self.jobs[j].hole, |m| cells.extend(m));
        }
        cells.sort();
        cells.dedup();
        cells
    }

    /// The laid traces as lines, to draw them and to begin a later plan from them.
    fn drawn(&self) -> Vec<Drawn> {
        let mid = |n: u32| {
            let (l, x, y) = self.at(n);
            (l, self.b.bbox[0] + (x as f64 + 0.5) * self.p, self.b.bbox[1] + (y as f64 + 0.5) * self.p)
        };
        let mut out = vec![];
        for (j, t) in self.laid.iter().enumerate() {
            for run in &t.runs {
                let step = |k: usize| run[k] as i64 - run[k - 1] as i64;
                let mut pts = vec![mid(run[0])];
                pts.extend((1..run.len()).filter(|&k| k + 1 == run.len() || step(k) != step(k + 1)).map(|k| mid(run[k])));
                out.push((self.jobs[j].net, self.jobs[j].tap, pts));
            }
        }
        out
    }

    /// The traces the input brings along (LAID records) on this grid, for the jobs whose every pad they still reach; the other
    /// jobs come back empty and are laid.  After `field`: the pads lie where the parts stand now.
    fn saved(&self) -> Vec<Laid> {
        self.given(true)
    }

    /// The LAID records on this grid; `whole`: only the jobs whose every pad they reach, else every trace that lies along the grid.
    fn given(&self, whole: bool) -> Vec<Laid> {
        let mut out: Vec<Laid> = (0..self.jobs.len()).map(|_| Laid::default()).collect();
        let mut dead = vec![false; self.jobs.len()];
        let cell = |v: f64, o: f64, n: usize| (((v - o) / self.p).floor().max(0.0) as usize).min(n - 1);
        for (net, tap, pts) in &self.b.laid {
            let Some(first) = self.jobs.iter().position(|j| j.net == *net && j.tap == *tap) else { continue };
            let at: Vec<[usize; 3]> = pts.iter().map(|&(l, x, y)| [l.min(self.nl - 1), cell(x, self.b.bbox[0], self.gx), cell(y, self.b.bbox[1], self.gy)]).collect();
            let begin = at.first().map(|a| self.node(a[0], a[1], a[2]));
            let own = |j: &Job| begin.is_some_and(|n| j.pads.iter().any(|&k| self.spots[k].contains(&n)));
            let j = (first..self.jobs.len()).take_while(|&j| self.jobs[j].net == *net && self.jobs[j].tap == *tap).find(|&j| *tap && own(&self.jobs[j])).unwrap_or(first);
            if at.is_empty() || at.windows(2).any(|w| (0..3).filter(|&k| w[0][k] != w[1][k]).count() > 1) {
                dead[j] = true; // not a line along the grid: it was laid on another one
                continue;
            }
            let mut run = vec![self.node(at[0][0], at[0][1], at[0][2])];
            for w in at.windows(2) {
                let (mut a, b) = (w[0], w[1]);
                while let Some(k) = (0..3).find(|&k| a[k] != b[k]) {
                    a[k] = if a[k] < b[k] { a[k] + 1 } else { a[k] - 1 };
                    run.push(self.node(a[0], a[1], a[2]));
                }
            }
            out[j].runs.push(run);
        }
        for (j, t) in out.iter_mut().enumerate() {
            let job = &self.jobs[j];
            let reached = job.pads.iter().all(|&k| self.spots[k].iter().any(|n| t.runs.iter().any(|r| r.contains(n))));
            if dead[j] || (whole && !reached) {
                *t = Laid::default();
                continue;
            }
            let vias = self.bored(j, &t.runs);
            t.cells = self.cells(j, &t.runs, &vias);
            t.vias = vias;
            t.ends = job.pads.iter().flat_map(|&k| self.spots[k].iter().copied()).collect();
        }
        out
    }

    fn take(&mut self, j: usize, laid: Laid) {
        for &n in &laid.cells {
            self.occ[n as usize] += 1;
            self.jam += (self.occ[n as usize] == 2) as usize;
        }
        self.laid[j] = laid;
    }

    fn lift(&mut self, j: usize) {
        for &n in &std::mem::take(&mut self.laid[j]).cells {
            self.jam -= (self.occ[n as usize] == 2) as usize;
            self.occ[n as usize] -= 1;
        }
    }

    /// Pairs of vias of one job that are closer than two holes may be.
    fn close(&self, laid: &[Laid]) -> usize {
        let at = |v: u32| ((v as usize % self.gx) as f64, (v as usize / self.gx) as f64);
        laid.iter().map(|t| (0..t.vias.len()).map(|i| t.vias[..i].iter().filter(|&&v| (at(v).0 - at(t.vias[i]).0).hypot(at(v).1 - at(t.vias[i]).1) < self.apart).count()).sum::<usize>()).sum()
    }

    fn figures(&self, laid: &[Laid], rounds: usize, stop: u8) -> Figures {
        let per = self.gx * self.gy;
        let length = laid.iter().flat_map(|t| &t.runs).flat_map(|r| r.windows(2)).map(|w| {
            let (a, b) = (self.at(w[0]), self.at(w[1]));
            if a.0 != b.0 { 0.0 } else { self.p }
        });
        Figures {
            jam: self.jam,
            open: laid.iter().map(|t| t.missed.len()).sum(),
            close: self.close(laid),
            exact: 0,
            vias: laid.iter().map(|t| t.vias.len()).sum(),
            length: length.sum(),
            rounds,
            work: self.work,
            stop,
            loops: 0,
            first: 0,
            laid: vec![],
            hot: {
                let mut hot: Vec<(f64, f64, f64)> = vec![];
                let spot = |c: usize| (self.b.bbox[0] + (c % self.gx) as f64 * self.p + self.p / 2.0, self.b.bbox[1] + (c / self.gx) as f64 * self.p + self.p / 2.0);
                let mut shared: Vec<usize> = laid.iter().flat_map(|t| &t.cells).filter(|&&n| self.occ[n as usize] > 1).map(|&n| n as usize % per).collect();
                shared.sort();
                shared.dedup();
                hot.extend(shared.iter().map(|&c| (spot(c).0, spot(c).1, 1.0)));
                hot.extend(laid.iter().flat_map(|t| &t.missed).filter_map(|&k| self.spots[k].first()).map(|&n| (spot(n as usize % per).0, spot(n as usize % per).1, 5.0)));
                hot
            },
        }
    }

    /// Plans the placement `s`.  `old`: the traces of an earlier plan of nearly the same placement; what still ends on its pads
    /// and lies on free cells is kept, and only the rest is laid new.  The traces of the best round stay in `self.laid`.
    fn lay(&mut self, s: &State, old: Option<Vec<Laid>>, budget: usize, patience: usize, end: Instant) -> Figures {
        self.field(s);
        (self.work, self.limit, self.end, self.out) = (0, budget, end, 0);
        self.pf = if old.is_some() { 3.0 } else { 0.5 };
        let span = |j: &Job| {
            let r = j.pads.iter().map(|&k| s.pad[k]).fold([f64::MAX, f64::MAX, f64::MIN, f64::MIN], |r, (x, y)| [r[0].min(x), r[1].min(y), r[2].max(x), r[3].max(y)]);
            if j.tap { 0.0 } else { r[2] - r[0] + r[3] - r[1] }
        };
        let spans: Vec<f64> = self.jobs.iter().map(span).collect();
        let mut order: Vec<usize> = (0..self.jobs.len()).collect();
        order.sort_by(|&i, &j| self.jobs[j].brush.cmp(&self.jobs[i].brush).then(spans[i].total_cmp(&spans[j])).then(i.cmp(&j)));
        self.laid = (0..self.jobs.len()).map(|_| Laid::default()).collect();
        let mut new = vec![];
        let mut old = old.unwrap_or_default();
        for &j in &order {
            let net = self.jobs[j].net as i32;
            let ends: Vec<u32> = self.jobs[j].pads.iter().flat_map(|&k| self.spots[k].iter().copied()).collect();
            match old.get_mut(j) {
                Some(t) if t.missed.is_empty()
                    && !t.runs.is_empty()
                    && t.ends == ends
                    && t.cells.iter().all(|&n| self.own[n as usize] == NOBODY || self.own[n as usize] == net) =>
                {
                    let t = std::mem::take(t);
                    self.take(j, t)
                }
                _ => new.push(j),
            }
        }
        self.route_all(&new, 0, false);
        let mut best = (self.figures(&self.laid, 0, CLEAN), self.laid.clone());
        let (mut last, mut round) = (0, 0);
        let stop = loop {
            let shared = |t: &Laid| t.cells.iter().any(|&n| self.occ[n as usize] > 1);
            let mut bad: Vec<usize> = order.iter().copied().filter(|&j| shared(&self.laid[j]) || (round % 8 == 7 && !self.laid[j].missed.is_empty())).collect();
            if self.out != 0 {
                break self.out; // a limit struck while the traces were laid: the best round so far is the plan
            }
            if bad.is_empty() || best.0.faults() == 0 {
                break if best.0.faults() == 0 { CLEAN } else { WALLED };
            }
            round += 1;
            self.stamp += 1;
            for &j in &bad {
                for &n in &self.laid[j].cells {
                    if self.occ[n as usize] > 1 && self.mark[n as usize] != self.stamp {
                        self.mark[n as usize] = self.stamp;
                        self.hist[n as usize] += 0.5;
                    }
                }
            }
            self.pf = (self.pf * 1.5).min(40.0);
            let turn = round % bad.len();
            bad.rotate_left(turn);
            if round % 2 == 1 {
                bad.reverse();
            }
            self.route_all(&bad, round, round >= PART_FROM && round % 8 != 0);
            let now = self.figures(&self.laid, round, CLEAN);
            if now.faults() < best.0.faults() {
                (best, last) = ((now, self.laid.clone()), round);
            }
            if self.out != 0 {
                break self.out;
            }
            if round - last >= patience || round >= ROUNDS {
                break STALE;
            }
        };
        self.laid = best.1;
        let (exact, at) = self.exact(s);
        let mut hot = best.0.hot.clone();
        hot.extend(at.iter().map(|&(x, y)| (x, y, 1.0)));
        let stop = if stop == CLEAN && exact > 0 { REFUTED } else { stop };
        Figures { rounds: round, work: self.work, stop, exact, hot, ..best.0 }
    }

    /// The check the grid does not take part in: the laid traces and vias as copper of their real width, measured against every
    /// pad, hole, trace and via of another net (by the larger clearance of the two nets' classes), the hole of every via of
    /// another net, the outline, the rule areas without tracks or vias and the least distance between holes; and every pad
    /// must be joined to the rest of its net (a pad with a via: to that via) by traces that end on it.  A trace ends in the middle of a cell, so a
    /// pad smaller than a cell counts as reached from the cell its middle lies in.
    /// -> (traces and vias at fault + pads not joined, where).
    fn exact(&self, s: &State) -> (usize, Vec<(f64, f64)>) {
        #[derive(Clone, Copy)]
        struct Item {
            r: Rect,
            half: f64, // copper round `r`: half a trace, the radius of a via or hole
            gap: f64,  // the clearance its net asks for
            layers: u32,
            net: i32,
            kind: u8, // 0 trace, 1 via, 2 pad, 3 hole of a part
            cell: u32,
        }
        let (b, w, p, per) = (self.b, self.w, self.p, self.gx * self.gy);
        let every = (1u32 << self.nl) - 1;
        let mid = |n: u32| (b.bbox[0] + (n as usize % self.gx) as f64 * p + p / 2.0, b.bbox[1] + (n as usize % per / self.gx) as f64 * p + p / 2.0);
        let bits = |mask: u8| match mask & 3 {
            3 => every,
            FRONT => 1,
            BACK => 1 << (self.nl - 1),
            _ => 0,
        };
        let mut items: Vec<Item> = vec![];
        let mut widest: f64 = w.via;
        for (j, t) in self.laid.iter().enumerate() {
            let (job, net) = (&self.jobs[j], self.jobs[j].net as i32);
            // the short way from a pad to the via of its plane is laid at the least width, and is measured as that
            let wide = if job.tap { w.track } else { (b.nets[job.net].width - w.gap).max(w.track) };
            let gap = w.gap.max(b.nets[job.net].gap);
            widest = widest.max(wide);
            for run in &t.runs {
                for c in run.windows(2) {
                    let (a, z) = (mid(c[0]), mid(c[1]));
                    if c[0] as usize / per != c[1] as usize / per {
                        continue;
                    }
                    let narrow = self.own[c[0] as usize] == net || self.own[c[1] as usize] == net;
                    items.push(Item {
                        r: [a.0.min(z.0), a.1.min(z.1), a.0.max(z.0), a.1.max(z.1)],
                        half: if narrow { w.track } else { wide } / 2.0,
                        gap,
                        layers: 1 << (c[0] as usize / per),
                        net,
                        kind: 0,
                        cell: c[0],
                    });
                }
            }
            for &v in &t.vias {
                let (x, y) = mid(v);
                items.push(Item { r: [x, y, x, y], half: w.via / 2.0, gap, layers: every, net, kind: 1, cell: v });
            }
        }
        let movers = items.len();
        for k in 0..b.pads.len() {
            let q = &b.pads[k];
            let gap = w.gap.max(if q.net < 0 { 0.0 } else { b.nets[q.net as usize].gap });
            items.push(Item { r: s.copper(k), half: 0.0, gap, layers: bits(swapped(q.layers, s.pose[q.part].flip)), net: q.net as i32, kind: 2, cell: 0 });
        }
        for (i, part) in b.parts.iter().enumerate() {
            for h in &part.holes {
                let (x, y) = turned(h.x, h.y, s.pose[i]);
                let (x, y) = (s.pose[i].x + x, s.pose[i].y + y);
                items.push(Item { r: [x, y, x, y], half: h.ex, gap: 0.0, layers: every, net: h.net as i32, kind: 3, cell: 0 });
            }
        }
        let most = items.iter().fold(w.gap.max(b.hole_gap).max(w.holes), |m, t| m.max(t.gap));
        let side = (2.0 * widest + most + p).max(1.0);
        let (bx, by) = (((b.bbox[2] - b.bbox[0]) / side).ceil().max(1.0) as usize, ((b.bbox[3] - b.bbox[1]) / side).ceil().max(1.0) as usize);
        let bin = |x: f64, y: f64| ((((x - b.bbox[0]) / side).floor().max(0.0) as usize).min(bx - 1), (((y - b.bbox[1]) / side).floor().max(0.0) as usize).min(by - 1));
        let mut bins: Vec<Vec<u32>> = vec![vec![]; bx * by];
        for (i, t) in items.iter().enumerate() {
            // with its copper round it: a hole wider than a bin lies in every bin it reaches into
            let (lo, hi) = (bin(t.r[0] - t.half, t.r[1] - t.half), bin(t.r[2] + t.half, t.r[3] + t.half));
            for y in lo.1..=hi.1 {
                for x in lo.0..=hi.0 {
                    bins[y * bx + x].push(i as u32);
                }
            }
        }
        let apart = |a: &Rect, z: &Rect| (a[0] - z[2]).max(z[0] - a[2]).max(0.0).hypot((a[1] - z[3]).max(z[1] - a[3]).max(0.0));
        let eps = 1e-6;
        let mut bad = vec![false; movers];
        for i in 0..movers {
            let t = items[i];
            let (cx, cy) = ((t.r[0] + t.r[2]) / 2.0, (t.r[1] + t.r[3]) / 2.0);
            let rim = if b.plain {
                (t.r[0] - b.bbox[0]).min(t.r[1] - b.bbox[1]).min(b.bbox[2] - t.r[2]).min(b.bbox[3] - t.r[3])
            } else if !b.within(cx, cy) {
                0.0
            } else {
                let spots = [(t.r[0], t.r[1]), (cx, cy), (t.r[2], t.r[3])];
                b.segs.iter().fold(f64::MAX, |m, g| {
                    let (dx, dy) = (g[2] - g[0], g[3] - g[1]);
                    spots.iter().fold(m, |m, &(x, y)| {
                        let u = (((x - g[0]) * dx + (y - g[1]) * dy) / (dx * dx + dy * dy).max(1e-12)).clamp(0.0, 1.0);
                        m.min((x - g[0] - u * dx).hypot(y - g[1] - u * dy))
                    })
                })
            };
            bad[i] = rim < t.half + w.edge - eps;
            for a in &b.bars {
                let touch = a.far((t.r[0], t.r[1]), (t.r[2], t.r[3])) < t.half - eps;
                bad[i] |= touch && if t.kind == 1 { a.vias } else { a.tracks && a.layers & t.layers != 0 };
            }
            let (hx, hy) = bin(cx, cy);
            for y in hy.saturating_sub(1)..=(hy + 1).min(by - 1) {
                for x in hx.saturating_sub(1)..=(hx + 1).min(bx - 1) {
                    for &o in &bins[y * bx + x] {
                        let o = &items[o as usize];
                        let d = apart(&t.r, &o.r);
                        if t.kind == 1 && (o.kind == 1 || o.kind == 3) && !(o.kind == 1 && o.net == t.net && d < eps) {
                            bad[i] |= d - w.drill / 2.0 - if o.kind == 1 { w.drill / 2.0 } else { o.half } < w.holes - eps; // two holes
                        }
                        if t.kind == 1 && o.kind == 2 && d < eps {
                            bad[i] = true; // a via on a pad
                        }
                        if o.net == t.net || o.layers & t.layers == 0 {
                            continue;
                        }
                        bad[i] |= d < t.half + o.half + if o.kind == 3 { b.hole_gap } else { t.gap.max(o.gap) } - eps;
                        // copper to the hole of a via of another net, either way round
                        if o.kind == 1 {
                            bad[i] |= d < t.half + w.drill / 2.0 + b.hole_gap - eps;
                        }
                        if t.kind == 1 && o.kind != 3 {
                            bad[i] |= d < w.drill / 2.0 + o.half + b.hole_gap - eps;
                        }
                    }
                }
            }
        }
        let mut at: Vec<(f64, f64)> = (0..movers).filter(|&i| bad[i]).map(|i| mid(items[i].cell)).collect();
        // joined: per job the cells its traces link, a via linking the layers
        let mut group: std::collections::HashMap<u32, u32> = Default::default();
        fn top(g: &mut std::collections::HashMap<u32, u32>, mut n: u32) -> u32 {
            while let Some(&m) = g.get(&n) {
                if m == n {
                    break;
                }
                n = m;
            }
            g.entry(n).or_insert(n);
            n
        }
        for (j, t) in self.laid.iter().enumerate() {
            group.clear();
            for run in &t.runs {
                for c in run.windows(2) {
                    let (a, z) = (top(&mut group, c[0]), top(&mut group, c[1]));
                    group.insert(a, z);
                }
                if let [n] = run[..] {
                    top(&mut group, n);
                }
            }
            for &v in &t.vias {
                let a = top(&mut group, v % per as u32);
                for l in 1..self.nl {
                    let z = top(&mut group, v % per as u32 + (l * per) as u32);
                    group.insert(z, a);
                }
            }
            let cells: Vec<u32> = group.keys().copied().collect();
            let job = &self.jobs[j];
            let mut tops: Vec<Option<u32>> = vec![]; // per pad: the traces that end on it, which its copper joins
            for &k in &job.pads {
                let (r, q) = (s.copper(k), &b.pads[k]);
                let (layers, (px, py)) = (bits(swapped(q.layers, s.pose[q.part].flip)), s.pad[k]);
                let mut on = cells.iter().copied().filter(|&n| {
                    let (x, y) = mid(n);
                    let inside = x >= r[0] - eps && x <= r[2] + eps && y >= r[1] - eps && y <= r[3] + eps;
                    layers >> (n as usize / per) & 1 == 1 && (inside || ((x - px).abs() <= p / 2.0 + eps && (y - py).abs() <= p / 2.0 + eps))
                });
                let head = on.next().map(|n| top(&mut group, n));
                for n in on.collect::<Vec<u32>>() {
                    let z = top(&mut group, n);
                    if Some(z) != head {
                        group.insert(z, head.unwrap());
                    }
                }
                tops.push(head);
            }
            let vias: Vec<u32> = t.vias.iter().map(|&v| top(&mut group, v % per as u32)).collect();
            let tops: Vec<Option<u32>> = tops.into_iter().map(|g| g.map(|g| top(&mut group, g))).collect();
            for (i, &k) in job.pads.iter().enumerate() {
                let joined = match tops[i] {
                    Some(g) if job.tap => vias.contains(&g),
                    Some(g) => tops[0] == Some(g),
                    None => false,
                };
                if !joined {
                    at.push(s.pad[k]);
                }
            }
        }
        (at.len(), at)
    }
}

// ---- neatness: like parts on common lines at an even pitch, and circuits that repeat placed alike ----

const ON: f64 = 0.03; // mm: two centre lines or edges closer than this are one line
const REACH: f64 = 3.0; // lengths of a part along a row: like parts farther apart are not one row
const CHIP: usize = usize::MAX; // the seat of a block's chip
const MODELS: usize = 8; // blocks of a family that are tried as the model for the others

/// A chip with the small parts that hang on its pins.  The blocks of one family are the same small parts on the same pins of the
/// same chip: one circuit that repeats.
struct Block {
    chip: usize,
    parts: Vec<(u64, usize)>, // what a small part is and where it hangs, and the part
}

fn mix(h: u64, v: u64) -> u64 {
    let x = (h ^ v.wrapping_mul(0x9e37_79b9_7f4a_7c15)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    x ^ (x >> 29)
}

fn centre(r: &Rect) -> (f64, f64) {
    ((r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0)
}

/// What a part is, however it is turned: its number of pads, its size and how far its pads lie from the first one.
fn shape(b: &Board, i: usize) -> u64 {
    let (q, r) = (&b.parts[i], |v: f64| (v * 100.0).round() as i64 as u64);
    let (w, h) = (q.court[2] - q.court[0], q.court[3] - q.court[1]);
    let first = q.pads.first().map_or((0.0, 0.0), |&p| (b.pads[p].x, b.pads[p].y));
    let k = mix(mix(q.pads.len() as u64, r(w.max(h))), r(w.min(h)));
    q.pads.iter().fold(k, |k, &p| mix(k, r((b.pads[p].x - first.0).hypot(b.pads[p].y - first.1))))
}

/// The circuits that repeat.  A chip is a part of more than two pads of which the board has several; a small part (one or two pads)
/// hangs on the chip that is the only chip of one of its nets or that a LINK names, or on a small part that hangs there already.
/// Between two chips it goes to the one with fewer pads, then to the one it meets at the lower pin.
fn families(b: &Board) -> Vec<Vec<Block>> {
    let n = b.parts.len();
    let shapes: Vec<u64> = (0..n).map(|i| shape(b, i)).collect();
    let mut many: BTreeMap<u64, usize> = BTreeMap::new();
    for i in (0..n).filter(|&i| b.parts[i].pads.len() > 2) {
        *many.entry(shapes[i]).or_default() += 1;
    }
    let chip = |i: usize| b.parts[i].pads.len() > 2 && many[&shapes[i]] > 1;
    let pin = |p: usize| b.parts[b.pads[p].part].pads.iter().position(|&k| k == p).unwrap() as u64;
    let on: Vec<Vec<usize>> = b
        .nets
        .iter()
        .map(|net| {
            let mut v: Vec<usize> = net.pads.iter().map(|&p| b.pads[p].part).filter(|&i| chip(i)).collect();
            v.sort();
            v.dedup();
            v
        })
        .collect();
    let mut home: Vec<Option<(usize, u64)>> = vec![None; n];
    loop {
        let mut new = vec![];
        for i in (0..n).filter(|&i| (1..=2).contains(&b.parts[i].pads.len()) && home[i].is_none()) {
            let mut hangs: Vec<(usize, u64, u64, u64)> = vec![]; // the chip, its first pin there, the pad of the small part, what it meets
            for &p in &b.parts[i].pads {
                let Ok(net) = usize::try_from(b.pads[p].net) else { continue };
                if let [u] = on[net][..] {
                    let pins: Vec<u64> = b.nets[net].pads.iter().filter(|&&k| b.pads[k].part == u).map(|&k| pin(k)).collect();
                    hangs.push((u, pins[0], pin(p), pins.iter().fold(1, |h, &v| mix(h, v))));
                } else if on[net].is_empty() {
                    let mut via: Vec<(usize, u64, u64)> = vec![];
                    for &k in b.nets[net].pads.iter().filter(|&&k| b.pads[k].part != i) {
                        if let Some((u, sig)) = home[b.pads[k].part] {
                            via.push((u, sig, pin(k)));
                        }
                    }
                    via.sort();
                    if !via.is_empty() && via.iter().all(|v| v.0 == via[0].0) {
                        hangs.push((via[0].0, u64::MAX, pin(p), via.iter().fold(2, |h, v| mix(mix(h, v.1), v.2))));
                    }
                }
            }
            let mut named: BTreeMap<(usize, u64), Vec<u64>> = BTreeMap::new();
            for &(x, y) in b.parts[i].links.iter().flat_map(|&l| b.links[l].steps.iter().flatten()) {
                for (own, other) in [(x, y), (y, x)] {
                    if b.pads[own].part == i && chip(b.pads[other].part) {
                        named.entry((b.pads[other].part, pin(own))).or_default().push(pin(other));
                    }
                }
            }
            for ((u, own), mut pins) in named {
                pins.sort();
                pins.dedup();
                hangs.push((u, pins[0], own, pins.iter().fold(3, |h, &v| mix(h, v))));
            }
            let Some(u) = hangs.iter().map(|h| (b.parts[h.0].pads.len(), h.1, h.0)).min().map(|m| m.2) else { continue };
            let mut mine: Vec<(u64, u64)> = hangs.iter().filter(|h| h.0 == u).map(|h| (h.2, h.3)).collect();
            mine.sort();
            new.push((i, u, mine.iter().fold(shapes[i], |h, m| mix(mix(h, m.0), m.1))));
        }
        if new.is_empty() {
            break;
        }
        for (i, u, sig) in new {
            home[i] = Some((u, sig));
        }
    }
    let mut blocks: BTreeMap<usize, Vec<(u64, usize)>> = BTreeMap::new();
    for i in 0..n {
        if let Some((u, sig)) = home[i] {
            blocks.entry(u).or_default().push((sig, i));
        }
    }
    let mut all: BTreeMap<u64, Vec<Block>> = BTreeMap::new();
    for (chip, mut parts) in blocks {
        parts.sort();
        all.entry(parts.iter().fold(shapes[chip], |h, p| mix(h, p.0))).or_default().push(Block { chip, parts });
    }
    all.into_values().filter(|f| f.len() > 1).collect()
}

fn close(p: (f64, f64), q: (f64, f64)) -> bool {
    (p.0 - q.0).abs() < 0.01 && (p.1 - q.1).abs() < 0.01
}

/// The quarter turn and mirror that lay the pads of chip `t` on those of chip `u`, as both stand.
fn twin(s: &State, t: usize, u: usize) -> Option<Pose> {
    let (a, c) = (&s.b.parts[t].pads, &s.b.parts[u].pads);
    let (o, e) = (s.pad[a[0]], s.pad[c[0]]);
    let fits = |m: &Pose| a.iter().zip(c).all(|(&p, &q)| close(turned(s.pad[p].0 - o.0, s.pad[p].1 - o.1, *m), (s.pad[q].0 - e.0, s.pad[q].1 - e.1)));
    (0..8u8).map(|k| Pose { x: 0.0, y: 0.0, turn: k & 3, flip: k > 3 }).find(fits)
}

/// A place at chip `t` as it lies at chip `u`; `m` lays `t` on `u`.
fn through(s: &State, m: Pose, t: usize, u: usize) -> impl Fn((f64, f64)) -> (f64, f64) {
    let (o, e) = (s.pad[s.b.parts[t].pads[0]], s.pad[s.b.parts[u].pads[0]]);
    move |p| {
        let v = turned(p.0 - o.0, p.1 - o.1, m);
        (e.0 + v.0, e.1 + v.1)
    }
}

/// Where part `j` stands at chip `u` as part `i` does at chip `t` when its pose is `q`: pad on pad, on the face that answers.
fn seat(s: &State, m: Pose, t: usize, u: usize, i: usize, q: Pose, j: usize) -> Option<Pose> {
    let (b, to) = (s.b, through(s, m, t, u));
    let at = |k: usize, q: Pose| {
        let v = turned(b.pads[k].x, b.pads[k].y, q);
        (q.x + v.0, q.y + v.1)
    };
    let face = swapped(b.parts[i].sides, q.flip);
    let (want, now) = (if m.flip { swapped(face, true) } else { face }, s.pose[j]);
    let flip = [now.flip, !now.flip].into_iter().find(|&f| swapped(b.parts[j].sides, f) == want)?;
    let goal: Vec<(f64, f64)> = b.parts[i].pads.iter().map(|&p| to(at(p, q))).collect();
    let (mid, pads) = (to(centre(&placed(&b.parts[i].court, q))), &b.parts[j].pads);
    let mut best: Option<(f64, Pose)> = None;
    for turn in 0..4 {
        let r = Pose { x: 0.0, y: 0.0, turn, flip };
        let h = turned(b.pads[pads[0]].x, b.pads[pads[0]].y, r);
        let r = Pose { x: goal[0].0 - h.0, y: goal[0].1 - h.1, ..r };
        let c = centre(&placed(&b.parts[j].court, r));
        let d = (c.0 - mid.0).hypot(c.1 - mid.1);
        if pads.iter().zip(&goal).all(|(&p, g)| close(at(p, r), *g)) && best.map_or(true, |x| d < x.0 - 1e-9) {
            best = Some((d, r));
        }
    }
    best.map(|x| x.1)
}

/// The small parts of two blocks, pair by pair: by what they are, then by where they stand around the chip.
fn mates(s: &State, m: Pose, t: &Block, u: &Block) -> Vec<(usize, usize)> {
    let to = through(s, m, t.chip, u.chip);
    let order = |k: &Block, own: bool| {
        let mut v: Vec<(u64, i64, i64, usize)> = vec![];
        for &(sig, i) in &k.parts {
            let c = centre(&s.court[i]);
            let c = if own { c } else { to(c) };
            v.push((sig, (c.0 * 100.0).round() as i64, (c.1 * 100.0).round() as i64, i));
        }
        v.sort();
        v
    };
    order(t, false).iter().zip(&order(u, true)).map(|(x, y)| (x.3, y.3)).collect()
}

/// The moves that give block `u` the arrangement of block `t` around its own chip, however that chip is turned and on whichever
/// face it lies (none: it has that arrangement), or nothing when it cannot take it.
fn alike(s: &State, t: &Block, u: &Block, hold: &[bool]) -> Option<Vec<(usize, Pose)>> {
    let m = twin(s, t.chip, u.chip)?;
    let mut moves = vec![];
    for (i, j) in mates(s, m, t, u) {
        let (q, now) = (seat(s, m, t.chip, u.chip, i, s.pose[i], j)?, s.pose[j]);
        if (q.x - now.x).abs() > 1e-4 || (q.y - now.y).abs() > 1e-4 || q.turn != now.turn || q.flip != now.flip {
            if hold[j] || (q.flip != now.flip && !s.b.parts[j].can_flip) {
                return None;
            }
            moves.push((j, q));
        }
    }
    Some(moves)
}

/// The blocks of a family in the order they are tried as the model: one with a part that is held first, then the most compact.
fn models(s: &State, fam: &[Block]) -> Vec<usize> {
    let spread = |k: &Block| {
        let m = centre(&s.court[k.chip]);
        k.parts.iter().map(|p| centre(&s.court[p.1])).map(|c| (c.0 - m.0).hypot(c.1 - m.1)).sum::<f64>()
    };
    let free = |k: &Block| k.parts.iter().all(|p| !s.b.parts[p.1].fixed);
    let mut v: Vec<usize> = (0..fam.len()).collect();
    v.sort_by(|&x, &y| free(&fam[x]).cmp(&free(&fam[y])).then(spread(&fam[x]).total_cmp(&spread(&fam[y]))).then(x.cmp(&y)));
    v
}

/// Gives each family of circuits that repeat the arrangement of one of its blocks, whatever that costs where they stand, and ties
/// the blocks that took it: the search goes on with each as one and with the arrangement as one.  The model is the block the
/// most others can take (a part that is held keeps its place), then the one that costs least.  -> whether anything is tied
fn bind(s: &mut State, price: f64) -> bool {
    let b = s.b;
    let hold: Vec<bool> = b.parts.iter().map(|p| p.fixed).collect();
    let mut ties = vec![];
    for fam in &b.families {
        let cast = |s: &mut State, t: usize| {
            let (mut took, mut cost, mut back) = (vec![], 0.0, vec![]);
            for u in (0..fam.len()).filter(|&u| u != t) {
                let Some(m) = twin(s, fam[t].chip, fam[u].chip) else { continue };
                let pairs = mates(s, m, &fam[t], &fam[u]);
                let Some(moves) = alike(s, &fam[t], &fam[u], &hold) else { continue };
                back.push(moves.iter().map(|m| (m.0, s.pose[m.0])).collect::<Vec<_>>());
                cost += s.step(&moves).total(price);
                took.push((u, pairs));
            }
            (took, cost, back)
        };
        let mut best: Option<(usize, f64, usize)> = None;
        for t in models(s, fam).into_iter().take(MODELS) {
            let (took, cost, back) = cast(s, t);
            for old in back.iter().rev() {
                s.step(old);
            }
            if best.map_or(true, |x| took.len() > x.0 || took.len() == x.0 && cost < x.1 - 1e-9) {
                best = Some((took.len(), cost, t));
            }
        }
        let Some((many, _, t)) = best else { continue };
        if many == 0 {
            continue;
        }
        let mut tie = Tie { chips: vec![fam[t].chip], slots: fam[t].parts.iter().map(|p| vec![p.1]).collect() };
        for (u, pairs) in cast(s, t).0 {
            tie.chips.push(fam[u].chip);
            for (i, j) in pairs {
                let k = fam[t].parts.iter().position(|p| p.1 == i).unwrap();
                tie.slots[k].push(j);
            }
        }
        ties.push(tie);
    }
    let any = !ties.is_empty();
    s.tie(ties);
    any
}

/// Takes the moves when they break no rule more and cost no more than neatness may (`allow` per part); else nothing has moved.
fn fair(s: &mut State, moves: &[(usize, Pose)], allow: &dyn Fn(&State, usize) -> f64) -> Option<f64> {
    let wide;
    let moves = if s.ties.is_empty() {
        moves
    } else {
        wide = s.echoed(moves)?; // what is tied goes along
        &wide[..]
    };
    let back: Vec<(usize, Pose)> = moves.iter().map(|m| (m.0, s.pose[m.0])).collect();
    let may: f64 = moves.iter().map(|m| allow(s, m.0)).sum();
    let c = s.step(moves);
    if c.hard <= 1e-9 && c.soft <= may + 1e-9 {
        return Some(c.soft);
    }
    s.step(&back);
    None
}

/// Gives the blocks of a family the arrangement of block `model`, each where `fair` lets it. -> how many have it now (the model
/// among them), what that cost, and the way back.
fn cast(s: &mut State, fam: &[Block], model: usize, hold: &[bool], allow: &dyn Fn(&State, usize) -> f64) -> (Vec<usize>, f64, Vec<Vec<(usize, Pose)>>) {
    let (mut same, mut cost, mut back) = (vec![model], 0.0, vec![]);
    for u in (0..fam.len()).filter(|&u| u != model) {
        let Some(moves) = alike(s, &fam[model], &fam[u], hold) else { continue };
        let old: Vec<(usize, Pose)> = moves.iter().map(|m| (m.0, s.pose[m.0])).collect();
        if moves.is_empty() {
            same.push(u);
        } else if let Some(c) = fair(s, &moves, allow) {
            same.push(u);
            cost += c;
            back.push(old);
        }
    }
    (same, cost, back)
}

/// One family: the model is the block whose arrangement the most others can take, then the one that costs least; of the blocks
/// only the most compact ones are tried.  What is placed alike is held from then on.
fn repeat(s: &mut State, fam: &[Block], hold: &mut [bool], allow: &dyn Fn(&State, usize) -> f64) {
    let mut best: Option<(usize, f64, usize)> = None;
    for t in models(s, fam).into_iter().take(MODELS) {
        let (same, cost, back) = cast(s, fam, t, hold, allow);
        for old in back.iter().rev() {
            s.step(old);
        }
        if best.map_or(true, |b| same.len() > b.0 || same.len() == b.0 && cost < b.1 - 1e-9) {
            best = Some((same.len(), cost, t));
        }
    }
    let Some((many, _, t)) = best else { return };
    if many < 2 {
        return;
    }
    for u in cast(s, fam, t, hold, allow).0 {
        hold[fam[u].chip] = true;
        fam[u].parts.iter().for_each(|p| hold[p.1] = true);
    }
}

/// Rows of like parts along x (`axis` 0) or y: the same faces, the same size as they stand, the same number of pads, their centres
/// within half a part of one line across the row and no farther apart along it than `REACH` lengths.
fn rows(s: &State, hold: &[bool], axis: usize) -> Vec<Vec<usize>> {
    let b = s.b;
    let mut kinds: BTreeMap<(u8, i64, i64, usize), Vec<usize>> = BTreeMap::new();
    for i in (0..b.parts.len()).filter(|&i| !b.parts[i].pads.is_empty()) {
        let c = &s.court[i];
        kinds.entry((s.sides[i], ((c[2] - c[0]) * 20.0).round() as i64, ((c[3] - c[1]) * 20.0).round() as i64, b.parts[i].pads.len())).or_default().push(i);
    }
    let at = |i: usize| {
        let m = centre(&s.court[i]);
        if axis == 0 { m } else { (m.1, m.0) }
    };
    let mut out = vec![];
    for v in kinds.values_mut().filter(|v| v.len() > 1 && v.iter().any(|&i| !hold[i])) {
        let c = &s.court[v[0]];
        let (long, wide) = if axis == 0 { (c[2] - c[0], c[3] - c[1]) } else { (c[3] - c[1], c[2] - c[0]) };
        v.sort_by(|&i, &j| at(i).1.total_cmp(&at(j).1).then(at(i).0.total_cmp(&at(j).0)).then(i.cmp(&j)));
        let mut used = vec![false; v.len()];
        for a in 0..v.len() {
            if used[a] {
                continue;
            }
            let mut near: Vec<usize> = (a..v.len()).filter(|&k| !used[k] && at(v[k]).1 - at(v[a]).1 <= wide / 2.0).collect();
            near.sort_by(|&x, &y| at(v[x]).0.total_cmp(&at(v[y]).0).then(x.cmp(&y)));
            let me = near.iter().position(|&k| k == a).unwrap();
            let (mut lo, mut hi) = (me, me);
            while lo > 0 && at(v[near[lo]]).0 - at(v[near[lo - 1]]).0 <= REACH * long {
                lo -= 1;
            }
            while hi + 1 < near.len() && at(v[near[hi + 1]]).0 - at(v[near[hi]]).0 <= REACH * long {
                hi += 1;
            }
            used[a] = true;
            if hi > lo {
                near[lo..=hi].iter().for_each(|&k| used[k] = true);
                out.push(near[lo..=hi].iter().map(|&k| v[k]).collect());
            }
        }
    }
    out
}

/// Puts a row on one line: that of a part in it that is held, else of its middle part.  All at once where that is fair, else each
/// part that can.  -> the parts on the line
fn level(s: &mut State, row: &[usize], axis: usize, hold: &[bool], allow: &dyn Fn(&State, usize) -> f64) -> Vec<usize> {
    let across = |s: &State, i: usize| {
        let m = centre(&s.court[i]);
        if axis == 0 { m.1 } else { m.0 }
    };
    let line = match row.iter().find(|&&i| hold[i]) {
        Some(&i) => across(s, i),
        None => {
            let mut v: Vec<f64> = row.iter().map(|&i| across(s, i)).collect();
            v.sort_by(f64::total_cmp);
            v[v.len() / 2]
        }
    };
    let shift = |s: &State, i: usize| {
        let (d, q) = (line - across(s, i), s.pose[i]);
        (i, if axis == 0 { Pose { y: q.y + d, ..q } } else { Pose { x: q.x + d, ..q } })
    };
    let mut off: Vec<usize> = row.iter().copied().filter(|&i| !hold[i] && (across(s, i) - line).abs() > 1e-6).collect();
    off.sort_by(|&i, &j| (across(s, i) - line).abs().total_cmp(&(across(s, j) - line).abs()).then(i.cmp(&j)));
    let all: Vec<(usize, Pose)> = off.iter().map(|&i| shift(s, i)).collect();
    if !all.is_empty() && fair(s, &all, allow).is_none() {
        for &i in &off {
            let one = [shift(s, i)];
            fair(s, &one, allow);
        }
    }
    let on: Vec<usize> = row.iter().copied().filter(|&i| (across(s, i) - line).abs() < 1e-6).collect();
    if on.len() > 1 { on } else { vec![] }
}

/// Gives the parts on one line an even pitch, a multiple of the grid where an end of the row may move.  Not where a part between
/// the ends is held or stands on a line across (`bound`): that line would break.
fn space(s: &mut State, row: &[usize], axis: usize, hold: &[bool], bound: &[bool], allow: &dyn Fn(&State, usize) -> f64) {
    let along = |s: &State, i: usize| {
        let m = centre(&s.court[i]);
        if axis == 0 { m.0 } else { m.1 }
    };
    let mut v = row.to_vec();
    v.sort_by(|&i, &j| along(s, i).total_cmp(&along(s, j)).then(i.cmp(&j)));
    let n = v.len();
    if n < 3 || v[1..n - 1].iter().any(|&i| hold[i] || bound[i]) {
        return;
    }
    let (a, z, g) = (along(s, v[0]), along(s, v[n - 1]), s.b.grid);
    let (ends, even) = ([hold[v[0]] || bound[v[0]], hold[v[n - 1]] || bound[v[n - 1]]], (z - a) / (n - 1) as f64);
    let tries = if ends[0] && ends[1] { vec![(a, even)] } else { vec![(even / g).round() * g, (even / g).floor() * g, (even / g).ceil() * g].into_iter().map(|p| {
        let slack = (z - a) - p * (n - 1) as f64;
        (if ends[0] { a } else if ends[1] { a + slack } else { a + (slack / 2.0 / g).round() * g }, p)
    }).collect() };
    for (from, pitch) in tries {
        let mut moves = vec![];
        for (k, &i) in v.iter().enumerate() {
            let (d, q) = (from + pitch * k as f64 - along(s, i), s.pose[i]);
            if d.abs() > 1e-6 {
                moves.push((i, if axis == 0 { Pose { x: q.x + d, ..q } } else { Pose { y: q.y + d, ..q } }));
            }
        }
        if moves.is_empty() || fair(s, &moves, allow).is_some() {
            return;
        }
    }
}

/// Rows along x, then along y, each put on its line; then the even pitch.
fn straighten(s: &mut State, hold: &[bool], allow: &dyn Fn(&State, usize) -> f64) {
    let mut lines: [Vec<Vec<usize>>; 2] = [vec![], vec![]];
    for axis in 0..2 {
        for row in rows(s, hold, axis) {
            lines[axis].push(level(s, &row, axis, hold, allow));
        }
    }
    let mut bound = [vec![false; s.b.parts.len()], vec![false; s.b.parts.len()]];
    for axis in 0..2 {
        lines[axis].iter().flatten().for_each(|&i| bound[axis][i] = true);
    }
    for axis in 0..2 {
        for row in &lines[axis] {
            space(s, row, axis, hold, &bound[1 - axis], allow);
        }
    }
}

/// The part of each face of the board that no part covers.
fn spare(s: &State) -> [f64; 2] {
    let b = s.b;
    let mut whole = area(&b.bbox);
    if !b.plain {
        let cells = (0..b.nx * b.ny).filter(|&c| b.within(b.bbox[0] + ((c % b.nx) as f64 + 0.5) * b.cell, b.bbox[1] + ((c / b.nx) as f64 + 0.5) * b.cell)).count();
        whole = cells as f64 * b.cell * b.cell;
    }
    let mut used = [0f64; 2];
    for i in 0..b.parts.len() {
        (0..2).filter(|&f| s.sides[i] & (1 << f) != 0).for_each(|f| used[f] += area(&s.court[i]));
    }
    used.map(|u| (1.0 - u / whole.max(1e-9)).clamp(0.0, 1.0))
}

/// The free part of the face a part stands on (of the fuller one when it stands on both).
fn share(s: &State, room: &[f64; 2], i: usize) -> f64 {
    (0..2).filter(|&f| s.sides[i] & (1 << f) != 0).map(|f| room[f]).fold(1.0, f64::min)
}

/// Neatness, after everything else is decided: like parts that stand in a row go on one line at an even pitch, and the circuits
/// that repeat take the arrangement of one of them.  A move is taken only when it breaks no rule more and raises the price by no
/// more than `give` (weighted mm for each part moved) times the free part of the board's face: where the board is full, wire
/// length and room for traces decide alone.  Parts that are held do not move; a rule that keeps a part at a pin is in the price.
/// -> parts moved
fn tidy(s: &mut State, give: f64) -> usize {
    let (b, room, before) = (s.b, spare(s), s.pose.clone());
    let allow = move |s: &State, i: usize| give * share(s, &room, i);
    let mut hold: Vec<bool> = b.parts.iter().map(|p| p.fixed).collect();
    straighten(s, &hold, &allow);
    let held = hold.clone();
    for fam in &b.families {
        if fam.iter().all(|k| s.tied[k.chip].is_none()) {
            repeat(s, fam, &mut hold, &allow);
        }
    }
    if hold != held {
        straighten(s, &hold, &allow); // what a block took with it left its row
    }
    s.full();
    (0..b.parts.len()).filter(|&i| s.pose[i] != before[i]).count()
}

/// The figures of neatness: parts, those on a line with a neighbour (a part on the same faces within three of its lengths and
/// 3 mm shares a centre line or an edge of its box with it), those in a row (a like part stands on the same centre line within
/// `REACH` lengths), blocks of circuits that repeat, those placed like another one.
fn neat(s: &State) -> [usize; 5] {
    let (b, n) = (s.b, s.b.parts.len());
    let lined = |&i: &usize| {
        let (c, m) = (&s.court[i], centre(&s.court[i]));
        let reach = 3.0 * (c[2] - c[0]).max(c[3] - c[1]) + 3.0;
        (0..n).filter(|&j| j != i && s.sides[j] == s.sides[i]).any(|j| {
            let (d, o) = (&s.court[j], centre(&s.court[j]));
            (o.0 - m.0).hypot(o.1 - m.1) <= reach && ((o.0 - m.0).abs() < ON || (o.1 - m.1).abs() < ON || (0..4).any(|k| (d[k] - c[k]).abs() < ON))
        })
    };
    let like = |i: usize| {
        let c = &s.court[i];
        (s.sides[i], ((c[2] - c[0]) * 20.0).round() as i64, ((c[3] - c[1]) * 20.0).round() as i64, b.parts[i].pads.len())
    };
    let row = |&i: &usize| {
        let (c, m) = (&s.court[i], centre(&s.court[i]));
        (0..n).filter(|&j| j != i && like(j) == like(i)).map(|j| centre(&s.court[j])).any(|o| {
            let d = ((o.0 - m.0).abs(), (o.1 - m.1).abs());
            d.1 < ON && d.0 <= REACH * (c[2] - c[0]) || d.0 < ON && d.1 <= REACH * (c[3] - c[1])
        })
    };
    let free = vec![false; n];
    let same = |f: &Vec<Block>| (0..f.len()).filter(|&u| (0..f.len()).any(|t| t != u && alike(s, &f[t], &f[u], &free).is_some_and(|m| m.is_empty()))).count();
    [n, (0..n).filter(lined).count(), (0..n).filter(row).count(), b.families.iter().map(|f| f.len()).sum(), b.families.iter().map(same).sum()]
}

struct Result {
    start: usize,
    cost: Cost,
    pose: Vec<Pose>,
    cut: bool,
    crossings: usize,
    drift: f64,
    wire: f64,
    plan: Option<Figures>,
    neat: [usize; 5],
    moved: usize, // parts the pass for neatness moved
    tied: Option<(f64, f64, bool)>, // the price without and with the circuits that repeat as one arrangement, and whether that was kept
    moves: usize, // moves the searches of this start tried: its work, whatever the clock says
}

impl Result {
    /// Takes the figures of the placement `s`.
    fn read(&mut self, s: &mut State) {
        let b = s.b;
        self.cost = s.full();
        self.pose = s.pose.clone();
        self.crossings = s.crossings();
        self.wire = (0..b.nets.len()).filter(|&k| b.nets[k].weight > 0.0).map(|k| s.length(k)).sum();
        self.neat = neat(s);
    }
}

/// The price of a rule violation at the part `f` of a search.
fn fine(f: f64) -> f64 {
    4.0 * 20f64.powf(f)
}

/// What a search runs by: how warm it begins, its longest move as a part of `size`, the moves of all its rounds, its hard stop.
struct Search {
    warm: f64,
    stride: f64,
    size: f64,
    moves: usize,
    parts: bool, // `moves` counts the parts moved, not the moves tried
    rounds: usize,
    end: Instant,
}

/// What a search found: the best placement of its last part with its price, the price now, and how far the price the single
/// steps add up strayed from the price from scratch.
struct Track {
    best: (f64, Vec<Pose>),
    run: Cost,
    drift: f64,
    moves: usize,
}

/// One search from warm to cool, the price of a rule violation rising with it. -> true when its hard stop struck
fn cool(s: &mut State, rng: &mut Rng, a: &Search, t: &mut Track) -> bool {
    let last = fine(1.0);
    let (mut plan, mut back): (Vec<(usize, Pose)>, Vec<(usize, Pose)>) = (vec![], vec![]);
    for round in 0..a.rounds {
        let f = round as f64 / (a.rounds - 1) as f64;
        let (heat, now) = (a.warm * (0.05f64 / a.warm).powf(f), fine(f));
        let span = (a.size * a.stride * (1.0 - f).powi(2)).max(0.4);
        let mut left = a.moves / a.rounds;
        while left > 0 {
            t.moves += 1;
            s.propose(rng, span, &mut plan);
            left -= if a.parts { plan.len().clamp(1, left) } else { 1 };
            if plan.is_empty() {
                continue;
            }
            back.clear();
            back.extend(plan.iter().map(|m| (m.0, s.pose[m.0])));
            let c = s.step(&plan);
            let d = c.total(now);
            t.run = Cost { hard: t.run.hard + c.hard, soft: t.run.soft + c.soft };
            if d > 0.0 && rng.unit() >= (-d / heat).exp() {
                let c = s.step(&back);
                t.run = Cost { hard: t.run.hard + c.hard, soft: t.run.soft + c.soft };
            }
        }
        let whole = s.full(); // from scratch: no rounding error builds up
        t.drift = t.drift.max((whole.hard - t.run.hard).abs()).max((whole.soft - t.run.soft).abs());
        t.run = Cost { hard: whole.hard, soft: whole.soft };
        let cost = whole.total(last);
        if f > 0.6 && cost < t.best.0 {
            t.best = (cost, s.pose.clone());
        }
        if Instant::now() > a.end {
            return true;
        }
    }
    false
}

/// A short, cool search over the parts in `s.focus`; then every part is seated. -> the price from scratch
fn local(s: &mut State, rng: &mut Rng, moves: usize, price: f64, span: f64) -> Cost {
    let (mut plan, mut back): (Vec<(usize, Pose)>, Vec<(usize, Pose)>) = (vec![], vec![]);
    for m in 0..moves {
        let heat = 0.05f64.powf(m as f64 / moves as f64);
        s.propose(rng, span, &mut plan);
        if plan.is_empty() {
            continue;
        }
        back.clear();
        back.extend(plan.iter().map(|m| (m.0, s.pose[m.0])));
        let d = s.step(&plan).total(price);
        if d > 0.0 && rng.unit() >= (-d / heat).exp() {
            s.step(&back);
        }
    }
    s.settle(price);
    s.full()
}

/// The jam loop: while the plan of traces `fig` of the placement `s` has faults, the cells where it jams are counted as full, the
/// parts there are searched again (cool, short moves), and the traces are laid again from the old ones.  A round is kept only when
/// it has fewer faults and breaks no rule more; the cells stay full either way and each round adds more, so the push begins
/// gently (the parts move as little as clears the jam) and grows.  Only for a placement that breaks no rule: one that does is no
/// candidate, and its jams are those of parts that lie in each other.  The loop may do as much work again as the plan was given
/// (`work`) and ends at the hard stop of the run.
/// -> the figures of the placement it leaves in `s`
#[allow(clippy::too_many_arguments)]
fn unjam<'a>(b: &'a Board, mut s: State<'a>, p: &mut Planner, mut fig: Figures, rng: &mut Rng, jams: usize, work: usize, price: f64, end: Instant) -> (State<'a>, Figures) {
    let (first, before, tune) = (fig.faults(), fig.work, s.tune);
    let (mut used, mut loops, legal) = (0, 0, s.full().hard);
    let mut kept = (s.pose.clone(), p.laid.clone());
    while loops < jams && fig.faults() > 0 && used < work && legal <= 1e-9 && Instant::now() < end {
        loops += 1;
        s.focus = s.warm(&fig.hot, PUSH * loops as f64);
        if s.focus.is_empty() {
            break;
        }
        s.full();
        let moves = LOCAL * s.focus.len();
        let c = local(&mut s, rng, moves, price, b.cell);
        let mut better = c.hard <= legal + 1e-9;
        if better {
            let next = p.lay(&s, Some(kept.1.clone()), work - used, 30, end);
            used += next.work;
            better = next.faults() < fig.faults();
            if better {
                fig = next;
                kept = (s.pose.clone(), p.laid.clone());
            }
        }
        if !better {
            let back: Vec<(usize, Pose)> = b.movable.iter().filter(|&&i| s.pose[i] != kept.0[i]).map(|&i| (i, kept.0[i])).collect();
            s.step(&back);
        }
    }
    p.laid = kept.1;
    (fig.work, fig.loops, fig.first) = (before + used, loops, first);
    (State::new(b, kept.0, tune), fig)
}

/// One start: start 0 improves the input, the others leave it warm (odd) or scattered over the board (even); a START record
/// names its own beginning, the spring start among them.
#[allow(clippy::too_many_arguments)]
fn anneal<'a>(b: &'a Board, start: usize, moves: usize, seed: u64, end: Instant, give: f64) -> (Result, State<'a>) {
    let mut rng = Rng::new(seed.wrapping_mul(1_000_003).wrapping_add(start as u64));
    let mut pose: Vec<Pose> = b.parts.iter().map(|p| Pose { x: p.x, y: p.y, turn: 0, flip: false }).collect();
    let (w, h) = (b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]);
    let (kind, tune) = match b.starts.get(start) {
        Some(&(k, t)) => (k as usize, t),
        None => (if start == 0 { 0 } else { 2 - start % 2 }, PLAIN),
    };
    let (warm, stride) = [IMPROVE, (12.0, 0.5), (40.0, 0.5), SPRUNG][kind.min(3)];
    if kind == 3 {
        pose = spring(b, &mut rng, tune.crowd);
    }
    if kind == 2 {
        for &i in &b.movable {
            let (c, turn) = (&b.parts[i].court, rng.below(4) as u8);
            let mid = Pose { x: b.bbox[0] + rng.unit() * w, y: b.bbox[1] + rng.unit() * h, turn, flip: false };
            pose[i] = Pose { x: mid.x - (c[0] + c[2]) / 2.0, y: mid.y - (c[1] + c[3]) / 2.0, ..mid };
        }
    }
    let mut s = State::new(b, pose, tune);
    let (last, rounds) = (fine(1.0), 200);
    let search = Search { warm, stride, size: w.max(h), moves, parts: false, rounds, end };
    // the input itself is the result to beat
    let mut t = Track { best: (f64::MAX, s.pose.clone()), run: s.full(), drift: 0.0, moves: 0 };
    if kind == 0 {
        t.best.0 = t.run.total(last);
    }
    // with neatness a board of circuits that repeat is searched twice: as without it (the same search, move for move), and then
    // from what that found with those circuits as one arrangement, as a board that is improved and with a share of the same
    // work (`TIED`): a board that gains nothing by it loses that share and no more.  Work is parts moved, counted as they are
    // moved: a tied move moves a small part in every block, or a chip with its block, or a part with what serves it in every
    // block, and takes that much of the share.  Which of the two is kept is decided below
    let mut cut = cool(&mut s, &mut rng, &search, &mut t);
    let mut bound = None;
    if give >= 0.0 && !b.families.is_empty() && !cut {
        let mut o = State::new(b, t.best.1.clone(), tune);
        if bind(&mut o, fine(0.0)) {
            let mut rng = Rng::new(seed.wrapping_mul(15_485_863).wrapping_add(start as u64)); // its own stream
            let mut u = Track { best: (f64::MAX, o.pose.clone()), run: o.full(), drift: 0.0, moves: 0 };
            let (warm, stride) = IMPROVE;
            cut = cool(&mut o, &mut rng, &Search { warm, stride, moves: moves / TIED, parts: true, ..search }, &mut u);
            (t.drift, t.moves) = (t.drift.max(u.drift), t.moves + u.moves);
            bound = (!cut).then(|| (u.best.1, o.ties.clone()));       // a search the time limit ended is no result to choose
        }
    }
    let (best, drift, tried) = (t.best, t.drift, t.moves);
    let mut s = State::new(b, best.1, tune);
    s.settle(last);
    let mut tied = None;
    if let Some((pose, ties)) = bound {
        let mut o = State::new(b, pose, tune);
        o.settle(last);
        o.tie(ties);
        let (free, with, room) = (s.full(), o.full(), spare(&o));
        let may: f64 = (0..b.parts.len()).filter(|&i| o.tied[i].is_some()).map(|i| give * share(&o, &room, i)).sum();
        let kept = with.hard <= free.hard + 1e-9 && with.total(last) <= free.total(last) + may + 1e-9;
        tied = Some((free.total(last), with.total(last), kept));
        if kept {
            s = o;
        }
    }
    let moved = if give >= 0.0 { tidy(&mut s, give) } else { 0 };
    let mut r = Result { start, cost: s.full(), pose: vec![], cut, crossings: 0, wire: 0.0, drift, plan: None, neat: [0; 5], moved, tied, moves: tried };
    r.read(&mut s);
    (r, s)
}

/// The traces of the placement a start ended with (`r`, `s`), and with `jams` the jam loop.  A step of its own after every start
/// has ended and been written: a plan that is stopped from outside does not take the placements with it.
#[allow(clippy::too_many_arguments)]
fn planned<'a>(b: &'a Board, r: &mut Result, s: State<'a>, seed: u64, end: Instant, work: usize, jams: usize, crew: usize) -> State<'a> {
    let Some(mut p) = Planner::new(b, crew) else { return s };
    let old = (!b.laid.is_empty()).then(|| {
        p.field(&s);
        p.saved()
    });
    let fig = p.lay(&s, old, work, 100, end);
    let mut rng = Rng::new(seed.wrapping_mul(7_368_787).wrapping_add(r.start as u64)); // its own stream: the search before it is the same with and without
    let (mut left, fig) = unjam(b, s, &mut p, fig, &mut rng, jams, work, fine(1.0), end);
    if p.most > 1 {
        println!("start {}: up to {} threads laid traces of the plan at once", r.start, p.most);
    }
    r.plan = Some(Figures { laid: p.drawn(), ..fig });
    r.read(&mut left);
    left
}

/// `check=1`: no search and no plan.  The traces the input brings (LAID records) are measured as they are by the exact check, on
/// the placement of the input: one start with the figures of a plan.
fn check(b: &Board, path: &str) {
    let mut s = State::new(b, b.parts.iter().map(|p| Pose { x: p.x, y: p.y, turn: 0, flip: false }).collect(), PLAIN);
    let Some(mut p) = Planner::new(b, 1) else {
        println!("no plan: no rules for traces, or the board is too large for the grid");
        return std::fs::write(path, "").expect("output file");
    };
    p.field(&s);
    p.laid = p.given(false);
    let (exact, at) = p.exact(&s);
    let fig = p.figures(&p.laid, 0, if exact > 0 { REFUTED } else { CLEAN });
    let mut r = Result { start: 0, cost: s.full(), pose: vec![], cut: false, crossings: 0, wire: 0.0, drift: 0.0, plan: None, neat: [0; 5], moved: 0, tied: None, moves: 0 };
    r.read(&mut s);
    r.plan = Some(Figures { exact, hot: at.iter().map(|&(x, y)| (x, y, 1.0)).collect(), laid: p.drawn(), ..fig });
    write(path, b, &mut [(r, s)]);
    println!("result movable {} starts 1 cut 0 hard {:.4} cost {:.2} drift 0", b.movable.len(), 0.0, 0.0);
}

/// The engine's output file: every start, best first.  Written beside it and then renamed, so a reader never finds half a file.
fn write(path: &str, b: &Board, all: &mut [(Result, State)]) {
    all.sort_by(|(p, _), (q, _)| (p.cost.hard > 1e-6).cmp(&(q.cost.hard > 1e-6)).then(p.cost.total(80.0).total_cmp(&q.cost.total(80.0))).then(p.start.cmp(&q.start)));
    let mut out = String::new();
    for (r, _) in all.iter() {
        out += &format!("SOL {} {:.4} {:.4} {} {:.2}\n", r.start, r.cost.hard, r.cost.soft, r.crossings, r.wire);
        out += &format!("NEAT {} {} {} {} {} {} {}\n", r.start, r.neat[0], r.neat[1], r.neat[2], r.neat[3], r.neat[4], r.moved);
        if let Some(f) = &r.plan {
            out += &format!("PLAN {} {} {} {} {} {} {:.2} {} {} {} {} {}\n", r.start, f.jam, f.open, f.close, f.exact, f.vias, f.length, f.rounds, f.work, f.loops, f.first, f.stop);
            for h in &f.hot {
                out += &format!("HOT {:.3} {:.3} {}\n", h.0, h.1, h.2);
            }
            for (net, tap, pts) in &f.laid {
                out += &format!("LAID {net} {}", *tap as u8);
                pts.iter().for_each(|p| out += &format!(" {} {:.4} {:.4}", p.0, p.1, p.2));
                out += "\n";
            }
        }
        for &i in &b.movable {
            let p = &r.pose[i];
            out += &format!("AT {i} {:.4} {:.4} {} {}\n", p.x, p.y, p.turn, p.flip as u8);
        }
    }
    let part = format!("{path}.part");
    std::fs::write(&part, out).expect("output file");
    std::fs::rename(&part, path).expect("output file");
}

/// Reads the input file.  Records: RULE, OUTLINE, SEG, NET, PART, PAD, HOLE, FORBID, LINK, AWAY, ROOM, CLUSTER, FREE, NEED, WAY, START,
/// PLAN (what the trace planner lays by: track, clearance, via, drill, hole to hole, copper to edge) and TAP (a pad that needs a via).
fn read(path: &str) -> Board {
    let text = std::fs::read_to_string(path).expect("input file");
    let mut b = Board { plain: true, ..Board::default() };
    for line in text.lines() {
        let mut t = line.split_whitespace();
        let Some(tag) = t.next() else { continue };
        let v: Vec<f64> = t.map(|x| x.parse().unwrap_or_else(|_| panic!("number expected: {line}"))).collect();
        let n = |k: usize| v[k] as usize;
        let rect = |k: usize| -> Rect { [v[k], v[k + 1], v[k + 2], v[k + 3]] };
        let list = |k: usize| -> Vec<usize> { v[k + 1..k + 1 + v[k] as usize].iter().map(|&x| x as usize).collect() };
        match tag {
            "RULE" => (b.pad_gap, b.hole_gap, b.margin, b.layers, b.grid, b.cell, b.share) = (v[0], v[1], v[2], v[3], v[4], v[5], v[6]),
            "OUTLINE" => (b.bbox, b.plain) = (rect(0), v[4] > 0.0),
            "SEG" => b.segs.push(rect(0)),
            "NET" => b.nets.push(Net { weight: v[0], width: v[1], limit: if v[2] < 0.0 { 1e9 } else { v[2] }, late: v[3], gap: *v.get(4).unwrap_or(&0.0), pads: vec![] }),
            "BAR" => b.bars.push(Bar { tracks: v[0] > 0.0, vias: v[1] > 0.0, layers: v[2] as u32, pts: v[3..].chunks_exact(2).map(|c| (c[0], c[1])).collect() }),
            "PART" => b.parts.push(Part {
                fixed: v[0] > 0.0,
                can_flip: v[1] > 0.0,
                x: v[2],
                y: v[3],
                court: rect(4),
                room: rect(8),
                edge: rect(12),
                body: v[16] as u8,
                sides: v[17] as u8,
                pads: vec![],
                holes: vec![],
                forbid: [vec![], vec![]],
                nets: vec![],
                links: vec![],
                aways: vec![],
                edges: vec![],
                needs: vec![],
                watch: [0.0; 4],
                span: [0.0; 4],
            }),
            "WAY" => b.ways.push(Way { ends: [(n(0), v[1], v[2], v[3] as u8), (n(4), v[5], v[6], v[7] as u8)], net: v[8] as i64, width: v[9], weight: v[10] }),
            "NEED" => {
                let (i, at, k) = (n(0), b.slots, b.needs.len());
                let rects: Vec<Rect> = (0..n(6)).map(|k| rect(7 + 4 * k)).collect();
                let w = rects.iter().fold([f64::MAX, f64::MAX, f64::MIN, f64::MIN], |w, r| [w[0].min(r[0]), w[1].min(r[1]), w[2].max(r[2]), w[3].max(r[3])]);
                let w = if rects.is_empty() { [0.0; 4] } else { w };
                let had = b.parts[i].needs.iter().any(|&k| !b.needs[k].rects.is_empty());
                let q = &mut b.parts[i];
                if !rects.is_empty() {
                    q.watch = if had { [q.watch[0].min(w[0]), q.watch[1].min(w[1]), q.watch[2].max(w[2]), q.watch[3].max(w[3])] } else { w };
                }
                q.needs.push(k);
                b.slots += rects.len();
                // a group number of 0 or more joins the needs of that number, which are asked for only while their pads lie on both faces
                let group = match b.named.iter().find(|x| v[4] >= 0.0 && x.0 == v[4] as i64) {
                    Some(x) => x.1,
                    None => {
                        if v[4] >= 0.0 {
                            b.named.push((v[4] as i64, b.groups.len()));
                        }
                        b.groups.push(Group { needs: vec![], faces: v[4] >= 0.0 });
                        b.groups.len() - 1
                    }
                };
                b.groups[group].needs.push(k);
                b.needs.push(Need { part: i, net: v[1] as i64, need: n(2), layers: v[3] as u8, rects, watch: w, at, group, side: v[5] as u8 });
            }
            "PLAN" => b.wire = Some(Wire { track: v[0], gap: v[1], via: v[2], drill: v[3], holes: v[4], edge: v[5], keep: *v.get(6).unwrap_or(&1.0) }),
            "TAP" => b.taps.push(n(0)),
            "LAID" => b.laid.push((n(0), n(1) == 1, v[2..].chunks_exact(3).map(|c| (c[0] as usize, c[1], c[2])).collect())),
            "START" => b.starts.push((v[0] as u8, Tune { crowd: v[1], cross: v[2], allow: v[3] })),
            "PAD" | "HOLE" => {
                let p = Pad { part: n(0), x: v[1], y: v[2], ex: v[3], ey: v[4], layers: v[5] as u8, net: v[6] as i64 };
                if tag == "HOLE" {
                    b.parts[p.part].holes.push(p);
                } else {
                    b.parts[p.part].pads.push(b.pads.len());
                    if p.net >= 0 {
                        b.nets[p.net as usize].pads.push(b.pads.len());
                    }
                    b.pads.push(p);
                }
            }
            "FORBID" => b.parts[n(0)].forbid[n(1)].push(rect(2)),
            "LINK" => {
                let (mut k, mut steps) = (5, vec![]);
                for _ in 0..n(4) {
                    let pads = list(k);
                    k += pads.len() + 1;
                    steps.push(pads.chunks(2).map(|c| (c[0], c[1])).collect());
                }
                b.links.push(Link { limit: v[0], weight: v[1], hard: v[2] > 0.0, same_side: v[3] > 0.0, steps });
            }
            "AWAY" => {
                let a = list(2);
                b.aways.push(Away { min: v[0], hard: v[1] > 0.0, grow: 0.0, b: list(3 + a.len()), a });
            }
            "ROOM" => {
                let a = list(2);
                b.aways.push(Away { min: v[0], hard: true, grow: v[1], b: list(3 + a.len()), a });
            }
            "CLUSTER" => b.clusters.push(list(0)),
            "FREE" => {
                b.free.insert((n(0).min(n(1)), n(0).max(n(1))));
            }
            _ => panic!("unknown record {tag}"),
        }
    }
    index(&mut b);
    b
}

/// Fills in what follows from the records: which nets, links and distances each part has, and the crowding cells.
fn index(b: &mut Board) {
    for i in 0..b.parts.len() {
        let (q, g) = (&b.parts[i], b.hole_gap);
        let boxes = q.pads.iter().map(|&k| &b.pads[k]).map(|c| (c.x, c.y, c.ex.max(c.ey))).chain(q.holes.iter().map(|h| (h.x, h.y, h.ex + g)));
        let span = boxes.fold([f64::MAX, f64::MAX, f64::MIN, f64::MIN], |w, (x, y, e)| [w[0].min(x - e), w[1].min(y - e), w[2].max(x + e), w[3].max(y + e)]);
        b.parts[i].span = if span[0] > span[2] { [0.0; 4] } else { span };
        if !b.parts[i].needs.is_empty() {
            b.needy.push(i);
        }
    }
    for (k, n) in b.nets.iter_mut().enumerate() {
        if n.pads.len() < 2 || n.weight <= 0.0 {
            n.weight = 0.0;
            n.late = 0.0;
            continue;
        }
        for &p in &n.pads {
            let list = &mut b.parts[b.pads[p].part].nets;
            if list.last() != Some(&k) {
                list.push(k);
            }
        }
    }
    for (k, l) in b.links.iter().enumerate() {
        for &(p, q) in l.steps.iter().flatten() {
            for i in [b.pads[p].part, b.pads[q].part] {
                if !b.parts[i].links.contains(&k) {
                    b.parts[i].links.push(k);
                }
            }
        }
    }
    for (k, w) in b.aways.iter().enumerate() {
        for &i in w.a.iter().chain(&w.b) {
            if !b.parts[i].aways.contains(&k) {
                b.parts[i].aways.push(k);
            }
        }
    }
    b.movable = (0..b.parts.len()).filter(|&i| !b.parts[i].fixed).collect();
    let (w, h) = (b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]);
    for (k, n) in b.nets.iter().enumerate() {
        // the straight connections of a small signal net: from the pad of its largest part to every other pad
        if n.weight <= 0.0 || n.pads.len() > 6 {
            continue;
        }
        let hub = *n.pads.iter().max_by_key(|&&p| (b.parts[b.pads[p].part].pads.len(), std::cmp::Reverse(p))).unwrap();
        for &p in n.pads.iter().filter(|&&p| b.pads[p].part != b.pads[hub].part) {
            for i in [b.pads[hub].part, b.pads[p].part] {
                b.parts[i].edges.push(b.edges.len());
            }
            b.edges.push((hub, p, k));
        }
    }
    b.bin = (w.max(h) / 32.0).max(1.0);
    b.bx = (w / b.bin).ceil().max(1.0) as usize;
    b.by = (h / b.bin).ceil().max(1.0) as usize;
    b.cell = b.cell.max(w.max(h) / 48.0);
    b.nx = (w / b.cell).ceil().max(1.0) as usize;
    b.ny = (h / b.cell).ceil().max(1.0) as usize;
    b.families = families(b);
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let opt = |name: &str, or: f64| -> f64 {
        let hit = args.iter().skip(3).find_map(|a| a.strip_prefix(name)?.strip_prefix('='));
        hit.map_or(or, |v| v.parse().expect("number"))
    };
    let begin = Instant::now();
    let b = read(&args[1]);
    if opt("check", 0.0) > 0.0 {
        return check(&b, &args[2]);
    }
    if b.movable.is_empty() {
        println!("result movable 0");
        std::fs::write(&args[2], "").expect("output file");
        return;
    }
    let (moves, seed, work, jams) = (opt("moves", 4e6) as usize, opt("seed", 1.0) as u64, opt("plan", 0.0) as usize, opt("jam", 0.0) as usize);
    let give = opt("tidy", -1.0);
    let starts = if b.starts.is_empty() { opt("starts", 8.0) as usize } else { b.starts.len() };
    let end = begin + Duration::from_secs_f64(opt("cap", 120.0));
    let (next, done) = (AtomicUsize::new(0), Mutex::new(Vec::<(Result, State)>::new()));
    let workers = opt("threads", 1.0) as usize;
    std::thread::scope(|scope| {
        for _ in 0..workers.clamp(1, starts) {
            scope.spawn(|| loop {
                let k = next.fetch_add(1, Ordering::Relaxed);
                if k >= starts {
                    break;
                }
                let (r, s) = anneal(&b, k, moves, seed, end, give);
                println!("start {k}: cost {:.1}, rule violations {:.3}, {:.1} s", r.cost.soft, r.cost.hard, begin.elapsed().as_secs_f64());
                if let Some((free, with, kept)) = r.tied {
                    println!("start {k}: the circuits that repeat as one arrangement: price {with:.1} against {free:.1} without, {}", if kept { "kept" } else { "not kept" });
                }
                let [n, lined, row, blocks, same] = r.neat;
                println!("start {k}: {lined} of {n} parts on a line with a neighbour, {row} in a row of like parts, {same} of {blocks} repeated circuits placed alike, {} parts moved for it", r.moved);
                done.lock().unwrap().push((r, s));
            });
        }
    });
    let mut all = done.into_inner().unwrap();
    // every placement is on file before a trace is laid: whatever ends the plan, the search is not lost
    write(&args[2], &b, &mut all);
    let total = |all: &[(Result, State)], word: &str| {
        let cut = all.iter().filter(|(r, _)| r.cut).count();
        let drift = all.iter().fold(0f64, |m, (r, _)| m.max(r.drift));
        let moves: usize = all.iter().map(|(r, _)| r.moves).sum();
        println!("{word} movable {} starts {} cut {cut} hard {:.4} cost {:.2} drift {drift:.6} moves {moves}", b.movable.len(), all.len(), all[0].0.cost.hard, all[0].0.cost.soft);
    };
    if let (true, Some(w)) = (work > 0, b.wire) {
        total(&all, "placed");
        let (_, gx, gy, nl) = grid(&b, &w);
        if gx * gy * nl > GRID_MAX {
            println!("no plan: a grid of one track pitch has {} cells on this board, more than the {GRID_MAX} the planner takes", gx * gy * nl);
        }
        let crew = (workers / starts.max(1)).max(1); // fewer starts than threads: the rest lay traces side by side
        let (next, seats): (AtomicUsize, Vec<Mutex<Option<(Result, State)>>>) = (AtomicUsize::new(0), all.into_iter().map(|a| Mutex::new(Some(a))).collect());
        std::thread::scope(|scope| {
            for _ in 0..workers.clamp(1, starts) {
                scope.spawn(|| loop {
                    let k = next.fetch_add(1, Ordering::Relaxed);
                    if k >= seats.len() {
                        break;
                    }
                    let (mut r, s) = seats[k].lock().unwrap().take().unwrap();
                    let s = planned(&b, &mut r, s, seed, end, work, jams, crew);
                    if let Some(f) = &r.plan {
                        println!("start {}: plan: {} cells shared, {} pads open, {} exact faults, work {}, {:.1} s", r.start, f.jam, f.open, f.exact, f.work, begin.elapsed().as_secs_f64());
                    }
                    *seats[k].lock().unwrap() = Some((r, s));
                });
            }
        });
        all = seats.into_iter().map(|m| m.into_inner().unwrap().unwrap()).collect();
        write(&args[2], &b, &mut all);
    }
    total(&all, "result");
}
