// fastplace: simulated annealing of a whole placement (position, 90 degree turns, side) on both faces of a board.
//
// usage: fastplace IN OUT starts=8 threads=4 moves=4000000 seed=1 cap=120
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
use std::collections::HashSet;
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
    pads: Vec<usize>,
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

struct State<'a> {
    b: &'a Board,
    pose: Vec<Pose>,
    court: Vec<Rect>,
    room: Vec<Rect>,
    all: Vec<Rect>,
    sides: Vec<u8>,
    pad: Vec<(f64, f64)>,
    boxes: Vec<Rect>,
    demand: Vec<[f64; 2]>, // per cell: mm of track pitch wanted along x and along y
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
}

impl<'a> State<'a> {
    fn new(b: &'a Board, pose: Vec<Pose>, tune: Tune) -> State<'a> {
        let n = b.parts.len();
        let mut s = State {
            b,
            pose: pose.clone(),
            court: vec![[0.0; 4]; n],
            room: vec![[0.0; 4]; n],
            all: vec![[0.0; 4]; n],
            sides: vec![0; n],
            pad: vec![(0.0, 0.0); b.pads.len()],
            boxes: vec![[0.0; 4]; b.nets.len()],
            demand: vec![[0.0; 2]; b.nx * b.ny],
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
        let (dx, dy) = ((cx - ax) / len, (cy - ay) / len);
        let mut shade = std::mem::take(&mut self.shade);
        shade.clear();
        let mut cast = |r: &Rect, g: f64| {
            let (mut u, mut v) = ((f64::MAX, f64::MIN), (f64::MAX, f64::MIN));
            for (x, y) in [(r[0], r[1]), (r[2], r[1]), (r[0], r[3]), (r[2], r[3])] {
                let (pu, pv) = ((x - ax) * dx + (y - ay) * dy, (y - ay) * dx - (x - ax) * dy);
                (u, v) = ((u.0.min(pu), u.1.max(pu)), (v.0.min(pv), v.1.max(pv)));
            }
            if u.1 + g > 0.0 && u.0 - g < len && v.1 + g > -q.width && v.0 - g < q.width {
                shade.push(((v.0 - g).max(-q.width), (v.1 + g).min(q.width)));
            }
        };
        for j in 0..b.parts.len() {
            if j == q.ends[0].0 || j == q.ends[1].0 || (fixed && !b.parts[j].fixed) || !meet(&self.span[j], &wb) {
                continue;
            }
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
                for j in 0..b.parts.len() {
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
            for &j in &b.needy {
                if j != i && (meet(&w, &self.span[j]) || meet(&e, &self.watch[j])) && !moves[..n].iter().any(|x| x.0 == j) {
                    self.tally(i, j, sign);
                }
            }
            if b.parts[i].needs.is_empty() {
                continue;
            }
            for j in 0..b.parts.len() {
                if j != i && b.parts[j].needs.is_empty() && meet(&w, &self.span[j]) && !moves[..n].iter().any(|x| x.0 == j) {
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
        for (j, o) in self.all.iter().enumerate() {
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
        let step = if over > 1e-6 { 1.0 } else { 0.0 };
        Cost { hard: 0.0, soft: l.weight * d + if l.hard { FAR * (step + over) } else { LATE * (step + over) } }
    }

    fn away_cost(&self, k: usize) -> Cost {
        let w = &self.b.aways[k];
        let mut c = 0.0;
        for &i in &w.a {
            for &j in &w.b {
                if i != j && !(self.b.parts[i].fixed && self.b.parts[j].fixed) {
                    let d = w.min - gap(&self.court[i], &self.court[j]);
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
        let i = b.movable[rng.below(b.movable.len())];
        let (p, kind) = (self.pose[i], rng.below(100));
        if kind < 10 {
            // two parts trade places
            let j = b.movable[rng.below(b.movable.len())];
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
                let q = self.pose[k];
                let (x, y, t) = match turn {
                    0 => (q.y - h.y, h.x - q.x, 1),
                    1 => (h.y - q.y, q.x - h.x, 3),
                    _ => (q.x - h.x, q.y - h.y, 0),
                };
                moves.push((k, self.snap(Pose { x: h.x + x + dx, y: h.y + y + dy, turn: (q.turn + t) & 3, flip: q.flip })));
            }
        } else {
            let q = Pose { x: p.x + rng.spread(span), y: p.y + rng.spread(span), ..p };
            moves.push((i, self.snap(q)));
        }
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

    /// Seats every part that still breaks a rule at the cheapest legal place around it.
    fn settle(&mut self, price: f64) {
        for _ in 0..6 {
            let mut bad: Vec<usize> = self.b.movable.iter().copied().filter(|&i| self.breaks(i)).collect();
            if bad.is_empty() {
                return;
            }
            bad.sort_by(|&i, &j| area(&self.court[i]).total_cmp(&area(&self.court[j])));
            for i in bad {
                if !self.breaks(i) {
                    continue;
                }
                let (home, mut best, mut found) = (self.pose[i], 0.0, None);
                for ring in 0..60i32 {
                    for (u, v) in around(ring) {
                        for turn in 0..4u8 {
                            let r = ring as f64 * 0.4;
                            let q = self.centred(i, Pose { turn, ..home });
                            let q = self.snap(Pose { x: q.x + u * r, y: q.y + v * r, ..q });
                            let d = self.step(&[(i, q)]).total(price);
                            self.step(&[(i, home)]);
                            if d < best - 1e-9 {
                                (best, found) = (d, Some(q));
                            }
                        }
                    }
                    if ring > 4 && found.is_some_and(|q| self.fits(i, home, q)) {
                        break;
                    }
                }
                if let Some(q) = found {
                    self.step(&[(i, q)]);
                }
            }
        }
    }

    /// True when a part breaks a rule where it stands.
    fn breaks(&self, i: usize) -> bool {
        self.alone(i, &[]).hard + self.b.parts[i].aways.iter().map(|&k| self.away_cost(k).hard).sum::<f64>() > 0.0
            || self.b.parts[i].needs.iter().any(|&k| self.lack(self.b.needs[k].group) > 0.0)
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

struct Result {
    start: usize,
    cost: Cost,
    pose: Vec<Pose>,
    cut: bool,
    crossings: usize,
    drift: f64,
    wire: f64,
}

/// One start: start 0 improves the input, the others leave it warm (odd) or scattered over the board (even); a START record
/// names its own beginning, the spring start among them.
fn anneal(b: &Board, start: usize, moves: usize, seed: u64, end: Instant) -> Result {
    let mut rng = Rng::new(seed.wrapping_mul(1_000_003).wrapping_add(start as u64));
    let mut pose: Vec<Pose> = b.parts.iter().map(|p| Pose { x: p.x, y: p.y, turn: 0, flip: false }).collect();
    let (w, h) = (b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]);
    let (kind, tune) = match b.starts.get(start) {
        Some(&(k, t)) => (k as usize, t),
        None => (if start == 0 { 0 } else { 2 - start % 2 }, PLAIN),
    };
    let (warm, stride) = [(2.0, 0.5), (12.0, 0.5), (40.0, 0.5), SPRUNG][kind.min(3)];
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
    let price = |f: f64| 4.0 * 20f64.powf(f); // of a rule violation, over the run
    let last = price(1.0);
    let rounds = 200;
    let mut plan: Vec<(usize, Pose)> = vec![];
    let mut back: Vec<(usize, Pose)> = vec![];
    let mut cut = false;
    // the input itself is the result to beat
    let mut best = (f64::MAX, s.pose.clone());
    let mut run = s.full(); // the price as the single steps add it up, against the price from scratch: `drift`
    let mut drift = 0f64;
    if kind == 0 {
        best.0 = run.total(last);
    }
    for round in 0..rounds {
        let f = round as f64 / (rounds - 1) as f64;
        let (heat, now) = (warm * (0.05f64 / warm).powf(f), price(f));
        let span = (w.max(h) * stride * (1.0 - f).powi(2)).max(0.4);
        for _ in 0..moves / rounds {
            s.propose(&mut rng, span, &mut plan);
            if plan.is_empty() {
                continue;
            }
            back.clear();
            back.extend(plan.iter().map(|m| (m.0, s.pose[m.0])));
            let c = s.step(&plan);
            let d = c.total(now);
            run = Cost { hard: run.hard + c.hard, soft: run.soft + c.soft };
            if d > 0.0 && rng.unit() >= (-d / heat).exp() {
                let c = s.step(&back);
                run = Cost { hard: run.hard + c.hard, soft: run.soft + c.soft };
            }
        }
        let whole = s.full(); // from scratch: no rounding error builds up
        drift = drift.max((whole.hard - run.hard).abs()).max((whole.soft - run.soft).abs());
        run = Cost { hard: whole.hard, soft: whole.soft };
        let cost = whole.total(last);
        if f > 0.6 && cost < best.0 {
            best = (cost, s.pose.clone());
        }
        if Instant::now() > end {
            cut = true;
            break;
        }
    }
    let mut s = State::new(b, best.1, tune);
    s.settle(last);
    let cost = s.full();
    let wire = (0..b.nets.len()).filter(|&k| b.nets[k].weight > 0.0).map(|k| s.length(k)).sum();
    Result { start, cost, pose: s.pose.clone(), cut, crossings: s.crossings(), wire, drift }
}

/// Reads the input file.  Records: RULE, OUTLINE, SEG, NET, PART, PAD, HOLE, FORBID, LINK, AWAY, CLUSTER, FREE, NEED, WAY, START.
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
            "NET" => b.nets.push(Net { weight: v[0], width: v[1], limit: if v[2] < 0.0 { 1e9 } else { v[2] }, late: v[3], pads: vec![] }),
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
                b.aways.push(Away { min: v[0], hard: v[1] > 0.0, b: list(3 + a.len()), a });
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
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let opt = |name: &str, or: f64| -> f64 {
        let hit = args.iter().skip(3).find_map(|a| a.strip_prefix(name)?.strip_prefix('='));
        hit.map_or(or, |v| v.parse().expect("number"))
    };
    let begin = Instant::now();
    let b = read(&args[1]);
    if b.movable.is_empty() {
        println!("result movable 0");
        std::fs::write(&args[2], "").expect("output file");
        return;
    }
    let (moves, seed) = (opt("moves", 4e6) as usize, opt("seed", 1.0) as u64);
    let starts = if b.starts.is_empty() { opt("starts", 8.0) as usize } else { b.starts.len() };
    let end = begin + Duration::from_secs_f64(opt("cap", 120.0));
    let (next, done) = (AtomicUsize::new(0), Mutex::new(Vec::<Result>::new()));
    std::thread::scope(|scope| {
        for _ in 0..(opt("threads", 1.0) as usize).clamp(1, starts) {
            scope.spawn(|| loop {
                let k = next.fetch_add(1, Ordering::Relaxed);
                if k >= starts {
                    break;
                }
                let r = anneal(&b, k, moves, seed, end);
                println!("start {k}: cost {:.1}, rule violations {:.3}, {:.1} s", r.cost.soft, r.cost.hard, begin.elapsed().as_secs_f64());
                done.lock().unwrap().push(r);
            });
        }
    });
    let mut all = done.into_inner().unwrap();
    all.sort_by(|p, q| (p.cost.hard > 1e-6).cmp(&(q.cost.hard > 1e-6)).then(p.cost.total(80.0).total_cmp(&q.cost.total(80.0))).then(p.start.cmp(&q.start)));
    let mut out = String::new();
    for r in &all {
        out += &format!("SOL {} {:.4} {:.4} {} {:.2}\n", r.start, r.cost.hard, r.cost.soft, r.crossings, r.wire);
        for &i in &b.movable {
            let p = &r.pose[i];
            out += &format!("AT {i} {:.4} {:.4} {} {}\n", p.x, p.y, p.turn, p.flip as u8);
        }
    }
    std::fs::write(&args[2], out).expect("output file");
    let cut = all.iter().filter(|r| r.cut).count();
    let drift = all.iter().fold(0f64, |m, r| m.max(r.drift));
    println!("result movable {} starts {} cut {cut} hard {:.4} cost {:.2} drift {drift:.6}", b.movable.len(), all.len(), all[0].cost.hard, all[0].cost.soft);
}
