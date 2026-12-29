// coplace: the parts and the copper of a window of one board in one memory, moved by one search.
//
// usage: coplace IN OUT steps=300 pops=60000000 secs=60 seed=1 check=0
// IN is a text file written by fluxplace/coplace.py (one record per line, see `load`); OUT lists what changed: input copper that is
// gone, copper that went along with a part, parts that moved, new copper.
//
// The board comes with the copper it has.  For every net it is asked about (`ASK`: open, in conflict, narrower than wished) the
// engine first lays the missing connection, where needed through copper of other nets that may be taken out: only the pieces in the
// way and what then leads nowhere, and those nets are joined again.  Where that does not cure the fault it asks which movable
// parts stand in the cheapest way through and tries moves of them: shift (what stands in the way slides along), quarter turn, swap
// with an equal part, two parts spread, other side where allowed.  A change stays only when a fault falls and no net it touched has
// a fault more than before.  Otherwise the journal takes every step back.
//
// Pads, tracks, vias, courtyards and mask windows are items in one index of bins.  What a cell of the grid says to a track or via
// of one width and clearance (`Class`) is a pure function of the items (`state`), worked out when it is first asked for and
// forgotten when an item near it comes or goes.  So undo is exact, and `check=1` proves it on every trial.  New copper and moved
// pads are measured against the true shapes before they are taken, not against the grid.
//
// A net with filled areas (`FILL`) is not laid again.  Of it the engine only joins pins that lost their area: a track into the
// fill of their own layer, or to a via down to one.  The feed of a part goes along with it; one that has no room at the new place
// is laid anew, unless it had more than one via.
//
// Never changed: copper that comes as fixed (locked, pairs, nets with filled areas, whatever the caller holds), parts that come as
// fixed.  Never broken, or never further than they were: outline, courtyard gaps, keep-outs, rooms, near and away distances, the
// limit of the way of a part.
//
// Same input and seed give the same output: the work is bound by `steps` (moves tried) and `pops` (search steps); `secs` only cuts,
// and the result line says so.
use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, VecDeque};
use std::rc::Rc;
use std::time::{Duration, Instant};

type P2 = [f64; 2];
type Rect = [f64; 4];

const NONE: usize = usize::MAX;
const MULTI: u16 = 0xFFFE; // more than one net, or none, keeps others away from here
const PAD: u8 = 0; // any outline of copper; `pin` tells the pads of parts
const SEG: u8 = 1;
const VIA: u8 = 2;
const COURT: u8 = 3;
const WINDOW: u8 = 4; // a hole in the solder mask: no copper of another net in it
const BAR: u8 = 5; // copper no hole may come near, whatever its net
const LEFT: u32 = u32::MAX;
const HARD: u8 = 0; // the search passes free cells only
const RIP: u8 = 1; // copper of other nets that may be taken out can be passed at a price
const GHOST: u8 = 2; // as RIP, and pads of movable parts at a higher price: the probe that names the parts in the way
const BIN: f64 = 1.0; // mm, side of a bin of the item index
const EPS: f64 = 1e-6;
const SEEN: f64 = 0.0005; // mm: copper too near by less than this is no conflict (KiCad's own rounding)
const STRAIGHT: u32 = 100;
const DIAGONAL: u32 = 141;
const VIA_COST: u32 = 2500;
const RIP_COST: u32 = 1500;
const GHOST_COST: u32 = 6000;
const BEND: [u32; 5] = [0, 15, 60, 400, 800]; // by eighths of a turn
const RIPS: u8 = 3; // times one net may rip others in one queue
const VIA_UM: i64 = 2000; // soft cost of a via, a bend, a part's way from its place, in thousandths of a mm of track
const BEND_UM: i64 = 150;
const WAY_UM: f64 = 300.0;
const TURNED_UM: i64 = 200;
const MOVED_UM: i64 = 1000; // every part off its place: the placer had reasons the router does not see, so the fewer the better
const BLOCKERS: usize = 5; // so many parts in the way are tried for one fault
const SLIDE: usize = 8; // so many parts slide as one at most
const BESIDE: f64 = 1.0; // mm: a movable part this near to a pin that finds no way is tried too
const DX: [i32; 8] = [1, 1, 0, -1, -1, -1, 0, 1];
const DY: [i32; 8] = [0, 1, 1, 1, 0, -1, -1, -1];

/// Where a part stands relative to the input board: origin, quarter turns after the optional flip, and whether it changed side.
#[derive(Clone, Copy, PartialEq, Debug)]
struct Pose {
    x: f64,
    y: f64,
    turn: u8,
    flip: bool,
}

/// One thing in the index.  Its shape is `pts` (a point, a line, or an outline) made thicker by `r`.
#[derive(Clone)]
struct Item {
    kind: u8,
    net: usize,
    mask: u32,
    pts: Rc<[P2]>,
    r: f64,
    c: P2,     // centre, and centre of the hole
    hole: f64, // radius of the hole, 0 = none
    cl: f64,
    owner: usize, // the part it moves with
    free: bool,   // copper that may be taken out and laid again
    pin: bool,
    fed: bool, // of a net with areas: reaches the fill
    src: u32, // number of the record in the input, u32::MAX for new copper
    bb: Rect,
}

struct Part {
    name: String,
    like: String, // parts of one kind may swap
    pose: Pose,
    home: Pose,
    origin: P2, // where the run began: the way of the part is measured from there
    back: bool,
    fixed: bool,
    can_flip: bool,
    group: usize, // parts of one group (> 0) only slide together
    sides: u8,
    court: Rc<[P2]>,  // relative to the origin, as the part stands on the input board
    room: Option<Rect>,
    own: Vec<Item>,   // pads and the feeds that go with it, relative like the courtyard
    nums: Vec<String>, // the pad numbers, "" for a feed
    ids: Vec<u32>, // the items, LEFT for a feed that was left behind
    item: u32,
    why: String,
}

struct Net {
    name: String,
    w: f64,    // least width
    want: f64, // wished width, >= w
    cl: f64,
    vd: f64,
    vh: f64,
    free: bool,
    area: bool,     // has filled areas
    pour: Vec<u32>, // by cell of the grid: the layers on which its areas are filled there
    items: Vec<u32>,
}

struct Keep {
    part: usize, // NONE = every part
    sides: u8,
    pts: Vec<P2>,
}

/// An end of a distance: a point on a part (relative to its origin on the input board) or on the board.
#[derive(Clone, Copy)]
struct End {
    part: usize,
    d: P2,
}

/// A chain of pin to pin distances whose sum has a limit; each link is the nearest of its pairs.
struct Link {
    limit: f64,
    steps: Vec<Vec<(End, End)>>,
}

struct Away {
    a: usize,
    b: usize,
    ra: Rect,
    rb: Rect,
    d: f64,
}

/// What a cell keeps away: the net (or MULTI) of the copper that stays, of the pads that could move, of the copper that could be
/// taken out; `own`: of the holes and pads a via of the same net may not touch either.  `tight`: a step from here needs measuring.
#[derive(Clone, Copy, Default, PartialEq, Debug)]
struct Cell {
    hard: u16,
    pad: u16,
    trk: u16,
    own: u16,
    known: bool,
    tight: bool,
}

struct Class {
    half: f64,
    cl: f64,
    hole: f64, // radius, 0 for a track
    via: bool,
    cells: Vec<Cell>,
}

#[derive(Clone, Copy, Default, PartialEq, Debug)]
struct Stat {
    open: u32,
    clash: u32,
    short: i64,
    soft: i64,
}

enum Op {
    Add(u32, bool), // the slot, and whether it was made for this item
    Del(u32, Item, usize), // where it stood in the list of its net
    Pose(usize, Pose),
    PartItem(usize, usize, u32),
    Court(usize, u32),
    Stat(usize, Stat),
}

/// Lower is better, field by field.
#[derive(Clone, Copy, PartialEq, PartialOrd, Debug)]
struct Cost {
    faults: i64,
    short: i64,
    soft: i64,
}

struct Move {
    set: Vec<(usize, Pose)>,
    from: usize, // the part in the way it was made for
    why: String,
}

struct Blocker {
    part: usize,
    at: P2,
    dir: P2,
    cells: u32,
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Kind {
    Open,
    Clash,
    Narrow,
}

struct Core {
    g: f64,
    hc: f64,
    hh: f64,
    edge: f64,
    margin: f64,
    pgap: f64,
    step: f64,
    drift: f64,
    slack: f64,
    most: f64, // nothing further from a cell than this matters to it
    win: Rect, // new copper lies inside
    o: P2,
    nx: usize,
    ny: usize,
    nl: usize,
    n: usize,
    layers: Vec<(String, bool)>,
    loops: Vec<Vec<P2>>,
    rim: Vec<f32>, // distance of a cell to the outline, negative outside, NaN = not asked yet
    parts: Vec<Part>,
    nets: Vec<Net>,
    ask: Vec<usize>,
    fills: Vec<(usize, u32, Vec<P2>, Rect, bool)>, // net, layers, where, whether a pin may be newly joined to it
    keeps: Vec<Keep>,
    areas: Vec<(bool, bool, u32, Vec<P2>, Rect)>, // no via, no track, layers, where
    links: Vec<Link>,
    aways: Vec<Away>,
    items: Vec<Option<Item>>,
    spare: Vec<u32>,
    bins: Vec<Vec<u32>>,
    bo: P2,
    bw: usize,
    bh: usize,
    classes: Vec<Class>,
    stat: Vec<Stat>,
    hist: Vec<u16>, // how often a rip went through a cell
    journal: Vec<Op>,
    cost_to: Vec<u32>,
    par: Vec<u8>,
    seen: Vec<u32>,
    goal: Vec<u32>,
    stamp: u32,
    heap: BinaryHeap<Reverse<(u32, u32)>>,
    pops: u64,
    pop_cap: u64,
    end: Instant,
    cut: &'static str,
    check: bool,
    tried: u32,
    kept: u32,
}

// ------------------------------------------------------------------------------------------------------------------------ shapes
fn turned(d: P2, p: Pose) -> P2 {
    let mut v = if p.flip { [-d[0], d[1]] } else { d };
    for _ in 0..p.turn {
        v = [-v[1], v[0]];
    }
    v
}

fn placed(d: P2, p: Pose) -> P2 {
    let v = turned(d, p);
    [p.x + v[0], p.y + v[1]]
}

fn bbox(pts: &[P2], r: f64) -> Rect {
    let f = |k: usize, s: f64| pts.iter().map(|p| s * p[k]).fold(f64::MAX, f64::min) * s;
    [f(0, 1.0) - r, f(1, 1.0) - r, f(0, -1.0) + r, f(1, -1.0) + r]
}

fn gap(a: &Rect, b: &Rect) -> f64 {
    (a[0] - b[2]).max(b[0] - a[2]).max(a[1] - b[3]).max(b[1] - a[3])
}

fn within(a: &Rect, b: &Rect, m: f64) -> bool {
    a[0] >= b[0] + m - EPS && a[1] >= b[1] + m - EPS && a[2] <= b[2] - m + EPS && a[3] <= b[3] - m + EPS
}

fn far(a: P2, b: P2) -> f64 {
    (a[0] - b[0]).hypot(a[1] - b[1])
}

fn seg_pt(a: P2, b: P2, p: P2) -> f64 {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let l = dx * dx + dy * dy;
    let t = if l > 0.0 { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l).clamp(0.0, 1.0) } else { 0.0 };
    (p[0] - a[0] - t * dx).hypot(p[1] - a[1] - t * dy)
}

fn seg_seg(a: P2, b: P2, c: P2, d: P2) -> f64 {
    let o = |p: P2, q: P2, r: P2| (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
    if o(a, b, c) * o(a, b, d) < 0.0 && o(c, d, a) * o(c, d, b) < 0.0 {
        return 0.0;
    }
    seg_pt(a, b, c).min(seg_pt(a, b, d)).min(seg_pt(c, d, a)).min(seg_pt(c, d, b))
}

fn inside(poly: &[P2], p: P2) -> bool {
    let (mut r, mut j) = (false, poly.len() - 1);
    for i in 0..poly.len() {
        let (a, b) = (poly[i], poly[j]);
        if (a[1] > p[1]) != (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0] {
            r = !r;
        }
        j = i;
    }
    r
}

/// The lines of a shape: a point is a line without length.
fn sides(pts: &[P2]) -> impl Iterator<Item = (P2, P2)> + '_ {
    let n = if pts.len() < 3 { 1 } else { pts.len() };
    (0..n).map(move |i| (pts[i], pts[(i + 1) % pts.len()]))
}

fn rim(pts: &[P2], p: P2) -> f64 {
    sides(pts).map(|(a, b)| seg_pt(a, b, p)).fold(f64::MAX, f64::min)
}

/// Distance of a point to a shape without its thickness, 0 inside an outline.
fn to_shape(pts: &[P2], p: P2) -> f64 {
    if pts.len() > 2 && inside(pts, p) {
        0.0
    } else {
        rim(pts, p)
    }
}

/// Distance of two shapes without their thickness, 0 when they meet.
fn apart(a: &[P2], b: &[P2]) -> f64 {
    if (a.len() > 2 && inside(a, b[0])) || (b.len() > 2 && inside(b, a[0])) {
        return 0.0;
    }
    let mut d = f64::MAX;
    for (p, q) in sides(a) {
        for (s, t) in sides(b) {
            d = d.min(seg_seg(p, q, s, t));
        }
    }
    d
}

fn combine(s: u16, net: usize) -> u16 {
    if net == NONE {
        MULTI
    } else if s == 0 || s == net as u16 + 1 {
        net as u16 + 1
    } else {
        MULTI
    }
}

fn free(s: u16, net: usize) -> bool {
    s == 0 || (net != NONE && s == net as u16 + 1)
}

impl Item {
    fn new(kind: u8, net: usize, mask: u32, pts: Vec<P2>, r: f64, cl: f64) -> Item {
        let (bb, c) = (bbox(&pts, r), [pts.iter().map(|p| p[0]).sum::<f64>() / pts.len() as f64, pts.iter().map(|p| p[1]).sum::<f64>() / pts.len() as f64]);
        Item { kind, net, mask, pts: pts.into(), r, c, hole: 0.0, cl, owner: NONE, free: false, pin: false, fed: false, src: u32::MAX, bb }
    }

    fn dist(&self, p: P2) -> f64 {
        to_shape(&self.pts, p) - self.r
    }

    fn at(&self, pose: Pose, nl: usize) -> Item {
        let pts: Rc<[P2]> = self.pts.iter().map(|&p| placed(p, pose)).collect();
        let mask = if pose.flip { (0..nl).filter(|l| self.mask >> l & 1 == 1).map(|l| 1 << (nl - 1 - l)).sum() } else { self.mask };
        Item { bb: bbox(&pts, self.r), pts, c: placed(self.c, pose), mask, ..self.clone() }
    }

    fn copper(&self) -> bool {
        self.kind <= VIA
    }

    /// Whether two pieces are joined, as KiCad sees it: their copper meets on a layer.
    fn touches(&self, b: &Item) -> bool {
        self.mask & b.mask != 0 && gap(&self.bb, &b.bb) <= EPS && apart(&self.pts, &b.pts) <= self.r + b.r - EPS
    }
}

// ---------------------------------------------------------------------------------------------------------------- grid and index
impl Core {
    fn pt(&self, x: i32, y: i32) -> P2 {
        [self.o[0] + x as f64 * self.g, self.o[1] + y as f64 * self.g]
    }

    fn node(&self, l: usize, x: i32, y: i32) -> u32 {
        (l * self.n + y as usize * self.nx + x as usize) as u32
    }

    fn split(&self, v: u32) -> (usize, i32, i32) {
        let (l, c) = (v as usize / self.n, v as usize % self.n);
        (l, (c % self.nx) as i32, (c / self.nx) as i32)
    }

    /// The cells whose centres lie in `b` grown by `grow`: x0, y0, x1, y1 (empty when x1 < x0).
    fn span(&self, b: &Rect, grow: f64) -> (i32, i32, i32, i32) {
        let lo = |v: f64, o: f64| (((v - grow - o) / self.g).ceil() as i32).max(0);
        let hi = |v: f64, o: f64, n: usize| (((v + grow - o) / self.g).floor() as i32).min(n as i32 - 1);
        (lo(b[0], self.o[0]), lo(b[1], self.o[1]), hi(b[2], self.o[0], self.nx), hi(b[3], self.o[1], self.ny))
    }

    fn bin_of(&self, p: P2) -> usize {
        let k = |v: f64, o: f64, n: usize| (((v - o) / BIN).floor().max(0.0) as usize).min(n - 1);
        k(p[1], self.bo[1], self.bh) * self.bw + k(p[0], self.bo[0], self.bw)
    }

    fn bins_of(&self, b: &Rect, grow: f64) -> impl Iterator<Item = usize> {
        let (lo, hi, w) = (self.bin_of([b[0] - grow, b[1] - grow]), self.bin_of([b[2] + grow, b[3] + grow]), self.bw);
        (lo / w..=hi / w).flat_map(move |y| (lo % w..=hi % w).map(move |x| y * w + x))
    }

    /// Copper of a net far outside the window only tells what is joined out there: it is in no bin.
    fn near(&self, it: &Item) -> bool {
        gap(&it.bb, &[self.bo[0], self.bo[1], self.bo[0] + self.bw as f64 * BIN, self.bo[1] + self.bh as f64 * BIN]) <= self.most
    }

    fn put(&mut self, id: u32, it: Item) {
        if self.near(&it) {
            for b in self.bins_of(&it.bb, self.most) {
                self.bins[b].push(id);
            }
        }
        self.forget(&it);
        self.items[id as usize] = Some(it);
    }

    fn take(&mut self, id: u32) -> Item {
        let it = self.items[id as usize].take().unwrap();
        if self.near(&it) {
            for b in self.bins_of(&it.bb, self.most) {
                self.bins[b].retain(|&i| i != id);
            }
        }
        self.forget(&it);
        it
    }

    /// The cells near an item that came or went are worked out again when they are next asked for.
    fn forget(&mut self, it: &Item) {
        if it.kind == COURT {
            return;
        }
        let (x0, y0, x1, y1) = self.span(&it.bb, self.most);
        let (nx, n) = (self.nx, self.n);
        for c in &mut self.classes {
            for l in (0..c.cells.len() / n).filter(|l| c.via || it.hole > 0.0 || it.mask >> l & 1 == 1) {
                for y in y0..=y1 {
                    let k = l * n + y as usize * nx;
                    for x in x0..=x1 {
                        c.cells[k + x as usize].known = false;
                    }
                }
            }
        }
    }

    fn add(&mut self, it: Item) -> u32 {
        let (id, new) = match self.spare.pop() {
            Some(id) => (id, false),
            None => {
                self.items.push(None);
                (self.items.len() as u32 - 1, true)
            }
        };
        if it.net != NONE && it.copper() {
            self.nets[it.net].items.push(id);
        }
        self.put(id, it);
        self.journal.push(Op::Add(id, new));
        id
    }

    fn del(&mut self, id: u32) {
        let (it, mut k) = (self.take(id), 0);
        if it.net != NONE && it.copper() {
            k = self.nets[it.net].items.iter().position(|&i| i == id).unwrap();
            self.nets[it.net].items.remove(k);
        }
        self.spare.push(id);
        self.journal.push(Op::Del(id, it, k));
    }

    /// Takes back everything done since the journal had `mark` entries.
    fn undo(&mut self, mark: usize) {
        while self.journal.len() > mark {
            match self.journal.pop().unwrap() {
                Op::Add(id, new) => {
                    let it = self.take(id);
                    if it.net != NONE && it.copper() {
                        assert_eq!(self.nets[it.net].items.pop(), Some(id), "journal out of step");
                    }
                    if new {
                        self.items.pop(); // the journal is a stack: a later slot is gone already
                    } else {
                        self.spare.push(id);
                    }
                }
                Op::Del(id, it, k) => {
                    assert_eq!(self.spare.pop(), Some(id), "journal out of step");
                    if it.net != NONE && it.copper() {
                        self.nets[it.net].items.insert(k, id);
                    }
                    self.put(id, it);
                }
                Op::Pose(p, old) => self.parts[p].pose = old,
                Op::PartItem(p, k, id) => self.parts[p].ids[k] = id,
                Op::Court(p, id) => self.parts[p].item = id,
                Op::Stat(n, s) => self.stat[n] = s,
            }
        }
    }

    fn it(&self, id: u32) -> &Item {
        self.items[id as usize].as_ref().unwrap()
    }

    fn movable(&self, owner: usize) -> bool {
        owner != NONE && !self.parts[owner].fixed
    }

    /// Distance to the outline, negative outside the board.
    fn to_edge(&self, p: P2) -> f64 {
        let d = self.loops.iter().map(|l| rim(l, p)).fold(f64::MAX, f64::min);
        if inside(&self.loops[0], p) && !self.loops[1..].iter().any(|l| inside(l, p)) {
            d
        } else {
            -d
        }
    }

    /// What the items and the board keep away from a track or via of class k at p on layer l: the one definition of every cell.
    fn state(&self, k: usize, l: usize, p: P2, edge: f64) -> Cell {
        let (c, wall) = (&self.classes[k], Cell { hard: MULTI, known: true, ..Cell::default() });
        let here = [p[0], p[1], p[0], p[1]];
        if edge < self.edge + c.half - EPS || !within(&here, &self.win, 0.0) {
            return wall;
        }
        for (novia, notrack, mask, poly, bb) in &self.areas {
            let on = if c.via { *novia || *notrack } else { *notrack && mask >> l & 1 == 1 };
            if on && gap(bb, &here) < c.half && to_shape(poly, p) < c.half - EPS {
                return wall;
            }
        }
        let mut out = Cell { known: true, tight: edge < self.edge + c.half + self.slack, ..Cell::default() };
        for &id in &self.bins[self.bin_of(p)] {
            let it = self.it(id);
            if it.kind == COURT || gap(&it.bb, &here) > self.most {
                continue;
            }
            let (d, to_hole) = (it.dist(p), if it.hole > 0.0 { far(p, it.c) - it.hole } else { f64::MAX });
            if it.kind == BAR {
                if c.via && d < c.hole + self.hc - EPS {
                    out.hard = MULTI;
                }
                continue;
            }
            // by how much more than it must the item keeps away
            let mut over = f64::MAX;
            if c.via || it.mask >> l & 1 == 1 {
                over = d - c.half - if it.kind == WINDOW { 0.0 } else { c.cl.max(it.cl) };
            }
            if it.kind != WINDOW {
                over = over.min(to_hole - c.half - self.hc);
                if c.via {
                    over = over.min(d - c.hole - self.hc);
                    if to_hole < c.hole + self.hh - EPS || (it.pin && it.hole == 0.0 && d < c.half) {
                        out.own = combine(out.own, it.net); // no hole beside a hole, no via in a pad, of its own net either
                    }
                    if to_hole < c.hole + self.hh - EPS {
                        over = over.min(-1.0);
                    }
                }
            }
            if over < self.slack {
                out.tight = true;
            }
            if over < -EPS {
                let s = if it.free {
                    &mut out.trk
                } else if self.movable(it.owner) {
                    &mut out.pad
                } else {
                    &mut out.hard
                };
                *s = combine(*s, it.net);
            }
        }
        out
    }

    fn class(&mut self, half: f64, cl: f64, hole: f64) -> usize {
        let via = hole > 0.0;
        if let Some(k) = self.classes.iter().position(|c| c.via == via && (c.half - half).abs() < 1e-9 && (c.cl - cl).abs() < 1e-9 && (c.hole - hole).abs() < 1e-9) {
            return k;
        }
        let n = if via { self.n } else { self.nl * self.n };
        self.classes.push(Class { half, cl, hole, via, cells: vec![Cell::default(); n] });
        assert!(half + cl <= self.most, "a class wider than the index reaches");
        self.classes.len() - 1
    }

    fn look(&mut self, k: usize, l: usize, x: i32, y: i32) -> Cell {
        let xy = y as usize * self.nx + x as usize;
        let i = if self.classes[k].via { xy } else { l * self.n + xy };
        if !self.classes[k].cells[i].known {
            let p = self.pt(x, y);
            if self.rim[xy].is_nan() {
                self.rim[xy] = self.to_edge(p) as f32;
            }
            self.classes[k].cells[i] = self.state(k, l, p, self.rim[xy] as f64);
        }
        self.classes[k].cells[i]
    }
}

// ----------------------------------------------------------------------------------------------------------------------- measuring
impl Core {
    /// Whether two items stand nearer than the rules allow (`give`: by more than this).
    fn clash(&self, a: &Item, b: &Item, give: f64) -> bool {
        if !(a.copper() || a.kind >= WINDOW) || !(b.copper() || b.kind >= WINDOW) || (a.owner != NONE && a.owner == b.owner && a.src == u32::MAX && b.src == u32::MAX) || gap(&a.bb, &b.bb) > self.most {
            return false;
        }
        let holes = a.hole > 0.0 && b.hole > 0.0;
        if holes && far(a.c, b.c) - a.hole - b.hole < self.hh - give && (a.net == NONE || a.net != b.net || far(a.c, b.c) > 1e-4) {
            return true;
        }
        for (u, v) in [(a, b), (b, a)] {
            if u.kind == BAR && v.hole > 0.0 && to_shape(&u.pts, v.c) - v.hole < self.hc - give {
                return true;
            }
        }
        if a.kind == BAR || b.kind == BAR || (a.net != NONE && a.net == b.net) || (a.kind == WINDOW && b.kind == WINDOW) {
            return false;
        }
        if a.mask & b.mask != 0 {
            let need = if a.kind == WINDOW || b.kind == WINDOW { 0.0 } else { a.cl.max(b.cl) };
            if apart(&a.pts, &b.pts) - a.r - b.r < need - give {
                return true;
            }
        }
        [(a, b), (b, a)].iter().any(|(u, v)| u.hole > 0.0 && v.copper() && to_shape(&v.pts, u.c) - v.r - u.hole < self.hc - give)
    }

    /// The items an item stands too near to.
    fn clashes(&self, it: &Item, me: u32, give: f64) -> Vec<u32> {
        let mut v = vec![];
        for b in self.bins_of(&it.bb, 0.0) {
            v.extend(self.bins[b].iter().copied().filter(|&id| id != me && self.clash(it, self.it(id), give)));
        }
        v.sort();
        v.dedup();
        v
    }

    /// The pairs of copper too near each other a net is part of.
    fn clash_ids(&self, n: usize) -> Vec<(u32, u32)> {
        let mut v = vec![];
        for &id in &self.nets[n].items {
            if self.near(self.it(id)) {
                v.extend(self.clashes(self.it(id), id, SEEN).into_iter().map(|o| (id, o)));
            }
        }
        v
    }

    /// The pieces of net n as groups of joined items.
    fn groups(&self, n: usize) -> Vec<Vec<u32>> {
        let (ids, mut rest) = (&self.nets[n].items, self.nets[n].items.clone());
        let mut out = vec![];
        while let Some(first) = (!rest.is_empty()).then(|| rest.remove(0)) {
            let (mut g, mut i) = (vec![first], 0);
            while i < g.len() {
                let a = self.it(g[i]);
                rest.retain(|&id| {
                    let on = a.touches(self.it(id));
                    if on {
                        g.push(id);
                    }
                    !on
                });
                i += 1;
            }
            out.push(g);
        }
        debug_assert_eq!(out.iter().map(|g: &Vec<u32>| g.len()).sum::<usize>(), ids.len());
        out
    }

    /// Of a net with areas: the groups of joined copper with a pin in the window that reach no fill.
    fn unfed(&self, n: usize) -> Vec<Vec<u32>> {
        let (ids, mut seen, mut out) = (&self.nets[n].items, vec![], vec![]);
        for &first in ids {
            let it = self.it(first);
            if !it.pin || it.fed || seen.contains(&first) || !within(&[it.c[0], it.c[1], it.c[0], it.c[1]], &self.win, 0.0) {
                continue;
            }
            let (mut g, mut i, mut fed) = (vec![first], 0, false);
            while i < g.len() && !fed {
                let a = self.it(g[i]);
                for &id in ids {
                    if !g.contains(&id) && a.touches(self.it(id)) {
                        fed |= self.it(id).fed;
                        g.push(id);
                    }
                }
                i += 1;
            }
            seen.extend(g.iter().copied());
            if !fed {
                out.push(g);
            }
        }
        out
    }

    /// Whether an item of a net with areas reaches a fill as it was on the input board.
    fn reaches(&self, it: &Item) -> bool {
        it.net != NONE && it.copper() && self.nets[it.net].area && self.fills.iter().any(|(n, mask, pts, bb, _)| *n == it.net && mask & it.mask != 0 && gap(bb, &it.bb) <= 0.0 && apart(pts, &it.pts) <= it.r)
    }

    /// The layers on which the areas of net n are filled at a cell and for `r` round it.
    fn poured(&self, n: usize, x: i32, y: i32, r: f64) -> u32 {
        let (t, k) = (&self.nets[n], (r / self.g).ceil() as i32);
        let on = |x: i32, y: i32| if x < 0 || y < 0 || x >= self.nx as i32 || y >= self.ny as i32 { 0 } else { t.pour[y as usize * self.nx + x as usize] };
        if t.pour.is_empty() {
            return 0;
        }
        (0..8).fold(on(x, y), |m, d| m & on(x + DX[d] * k, y + DY[d] * k))
    }

    fn pinned(&self, g: &[u32]) -> bool {
        g.iter().any(|&id| self.it(id).pin)
    }

    fn measure(&self, n: usize) -> Stat {
        let (t, mut s) = (&self.nets[n], Stat::default());
        if !t.free && !t.area {
            return s;
        }
        s.open = if t.area { self.unfed(n).len() as u32 } else { (self.groups(n).iter().filter(|g| self.pinned(g)).count() as u32).saturating_sub(1) };
        s.clash = if self.ask.contains(&n) { self.clash_ids(n).len() as u32 } else { 0 };
        for it in t.items.iter().map(|&id| self.it(id)).filter(|it| it.free) {
            if it.kind == SEG {
                let len = far(it.pts[0], it.pts[1]);
                s.short += if t.area { 0 } else { (len * 1000.0 * (t.want - 2.0 * it.r).max(0.0)).round() as i64 };
                s.soft += (len * 1000.0).round() as i64 + BEND_UM;
            } else {
                s.soft += VIA_UM;
            }
        }
        s
    }

    fn restat(&mut self, n: usize) {
        let s = self.measure(n);
        self.journal.push(Op::Stat(n, self.stat[n]));
        self.stat[n] = s;
    }

    fn cost(&self) -> Cost {
        let mut c = Cost { faults: 0, short: 0, soft: 0 };
        for s in &self.stat {
            c.faults += (s.open + s.clash) as i64;
            c.short += s.short;
            c.soft += s.soft;
        }
        for t in self.parts.iter().filter(|t| t.pose != t.home) {
            let turned = t.pose.turn != t.home.turn || t.pose.flip;
            c.soft += (far([t.pose.x, t.pose.y], [t.home.x, t.home.y]) * WAY_UM).round() as i64 + if turned { TURNED_UM } else { 0 } + MOVED_UM;
        }
        c
    }
}

// ------------------------------------------------------------------------------------------------------------------------ parts
impl Core {
    fn sides(&self, p: usize, pose: Pose) -> u8 {
        let s = self.parts[p].sides;
        if pose.flip && s < 3 {
            3 - s
        } else {
            s
        }
    }

    fn court(&self, p: usize, pose: Pose) -> Vec<P2> {
        self.parts[p].court.iter().map(|&d| placed(d, pose)).collect()
    }

    fn court_item(&self, p: usize) -> Item {
        let pose = self.parts[p].pose;
        Item { owner: p, ..Item::new(COURT, NONE, self.sides(p, pose) as u32, self.court(p, pose), 0.0, 0.0) }
    }

    fn set_part(&mut self, p: usize, pose: Pose) {
        for id in self.on_board(p) {
            self.del(id);
        }
        self.del(self.parts[p].item);
        self.journal.push(Op::Pose(p, self.parts[p].pose));
        self.parts[p].pose = pose;
        self.stand(p);
    }

    fn on_board(&self, p: usize) -> Vec<u32> {
        self.parts[p].ids.iter().copied().filter(|&id| id != LEFT).collect()
    }

    fn stand(&mut self, p: usize) {
        for k in (0..self.parts[p].ids.len()).filter(|&k| self.parts[p].ids[k] != LEFT).collect::<Vec<_>>() {
            let mut it = self.parts[p].own[k].at(self.parts[p].pose, self.nl);
            it.fed = self.reaches(&it);
            self.journal.push(Op::PartItem(p, k, self.parts[p].ids[k]));
            self.parts[p].ids[k] = self.add(it);
        }
        self.journal.push(Op::Court(p, self.parts[p].item));
        self.parts[p].item = self.add(self.court_item(p));
    }

    /// The parts whose courtyards come nearer than the part gap to the outline `c` on `sides`, with the distance.
    fn courts_at(&self, c: &[P2], sides: u8) -> Vec<(usize, f64)> {
        let (bb, mut v) = (bbox(c, self.pgap), vec![]);
        for b in self.bins_of(&bb, 0.0) {
            for it in self.bins[b].iter().map(|&id| self.it(id)).filter(|it| it.kind == COURT && it.mask as u8 & sides != 0 && gap(&it.bb, &bb) <= 0.0) {
                if !v.iter().any(|&(q, _)| q == it.owner) {
                    let d = apart(&it.pts, c);
                    if d < self.pgap.max(1e-3) - EPS {
                        v.push((it.owner, d));
                    }
                }
            }
        }
        v.sort_by_key(|q| q.0);
        v
    }

    /// Whether two parts may stand `d` apart: at the part gap, or as near as they stood on the input board but never on each other.
    fn near_enough(&self, p: usize, pose: Pose, q: usize, other: Pose, d: f64) -> bool {
        let (a, b) = (&self.parts[p], &self.parts[q]);
        let same = |u: Pose, h: Pose| u.turn == h.turn && u.flip == h.flip;
        let still = (pose.x - a.home.x - other.x + b.home.x).abs() < EPS && (pose.y - a.home.y - other.y + b.home.y).abs() < EPS;
        (still && same(pose, a.home) && same(other, b.home)) || (d > 1e-3 && d >= apart(&self.court(p, a.home), &self.court(q, b.home)).min(self.pgap) - EPS)
    }

    fn end(&self, e: &End, at: &dyn Fn(usize) -> Pose) -> P2 {
        if e.part == NONE {
            e.d
        } else {
            placed(e.d, at(e.part))
        }
    }

    fn link_mm(&self, k: &Link, at: &dyn Fn(usize) -> Pose) -> f64 {
        k.steps.iter().map(|s| s.iter().map(|(a, b)| far(self.end(a, at), self.end(b, at))).fold(f64::MAX, f64::min)).sum()
    }

    /// The rule a part would break at `pose`, while the parts in `with` stand at their new poses.  A rule that was broken on the
    /// input board already is not broken further.
    fn broken(&self, p: usize, pose: Pose, with: &[(usize, Pose)]) -> Option<&'static str> {
        let (t, c, sides) = (&self.parts[p], self.court(p, pose), self.sides(p, pose));
        let at = |q: usize| if q == p { pose } else { with.iter().find(|m| m.0 == q).map_or(self.parts[q].pose, |m| m.1) };
        let home = |q: usize| self.parts[q].home;
        if pose.flip && !t.can_flip {
            return Some("side");
        }
        let way = |q: Pose| far([q.x, q.y], t.origin);
        if way(pose) > self.drift.max(way(t.home)) + EPS {
            return Some("drift");
        }
        let edge = |c: &[P2]| if c.iter().any(|&v| self.to_edge(v) < 0.0) { -1.0 } else { self.loops.iter().map(|l| apart_rim(l, c)).fold(f64::MAX, f64::min) };
        if edge(&c) < self.margin.min(edge(&self.court(p, t.home))) - EPS {
            return Some("outline");
        }
        let bb = bbox(&c, 0.0);
        if t.room.is_some_and(|room| !within(&bb, &room, 0.0)) {
            return Some("region");
        }
        for k in self.keeps.iter().filter(|k| (k.part == NONE || k.part == p) && k.sides & sides != 0) {
            if gap(&bbox(&k.pts, 0.0), &bb) < -EPS && apart(&k.pts, &c) <= EPS && apart(&k.pts, &self.court(p, t.home)) > EPS {
                return Some("keep-out");
            }
        }
        for (q, d) in self.courts_at(&c, sides) {
            if q != p && !with.iter().any(|m| m.0 == q) && !self.near_enough(p, pose, q, self.parts[q].pose, d) {
                return Some("overlap");
            }
        }
        for &(q, other) in with.iter().filter(|m| m.0 != p && self.sides(m.0, m.1) & sides != 0) {
            if !self.near_enough(p, pose, q, other, apart(&c, &self.court(q, other))) {
                return Some("overlap");
            }
        }
        for k in self.links.iter().filter(|k| k.steps.iter().flatten().any(|(a, b)| a.part == p || b.part == p)) {
            if self.link_mm(k, &at) > k.limit.max(self.link_mm(k, &home)) + EPS {
                return Some("near");
            }
        }
        let rect = |q: usize, r: &Rect, at: &dyn Fn(usize) -> Pose| if q == NONE { *r } else { bbox(&self.court(q, at(q)), 0.0) };
        for a in self.aways.iter().filter(|a| a.a == p || a.b == p) {
            let d = |at: &dyn Fn(usize) -> Pose| {
                let (u, v) = (rect(a.a, &a.ra, at), rect(a.b, &a.rb, at));
                (u[0] - v[2]).max(v[0] - u[2]).max(0.0).hypot((u[1] - v[3]).max(v[1] - u[3]).max(0.0))
            };
            if d(&at) < a.d.min(d(&home)) - EPS {
                return Some("away");
            }
        }
        None
    }

    fn legal(&self, set: &[(usize, Pose)]) -> bool {
        set.iter().all(|&(p, pose)| !self.parts[p].fixed && self.broken(p, pose, set).is_none())
    }

    fn moved(&self, p: usize, v: P2) -> Pose {
        let q = self.parts[p].pose;
        let r = |v: f64| (v * 1e4).round() / 1e4;
        Pose { x: r(q.x + v[0]), y: r(q.y + v[1]), ..q }
    }

    /// A shift of a part with its group; movable parts it would run into slide along.
    fn shift(&self, p: usize, v: P2, why: &str) -> Option<Move> {
        let mut set: Vec<usize> = self.group(p);
        for _ in 0..4 {
            let mut hit = vec![];
            for &q in &set {
                let pose = self.moved(q, v);
                let near = self.courts_at(&self.court(q, pose), self.sides(q, pose));
                hit.extend(near.into_iter().filter(|&(o, d)| !set.contains(&o) && !self.near_enough(q, pose, o, self.parts[o].pose, d)).map(|h| h.0));
            }
            if hit.is_empty() {
                break;
            }
            for q in hit {
                for m in self.group(q) {
                    if !set.contains(&m) {
                        set.push(m);
                    }
                }
            }
            if set.len() > SLIDE {
                return None;
            }
        }
        set.sort();
        let set: Vec<(usize, Pose)> = set.iter().map(|&q| (q, self.moved(q, v))).collect();
        let slid = if set.len() > 1 { format!(" (slides {} parts)", set.len()) } else { String::new() };
        self.legal(&set).then(|| Move { set, from: p, why: format!("{why}{slid}") })
    }

    fn group(&self, p: usize) -> Vec<usize> {
        let g = self.parts[p].group;
        if g == 0 {
            vec![p]
        } else {
            (0..self.parts.len()).filter(|&q| self.parts[q].group == g).collect()
        }
    }

    fn turn(&self, p: usize, k: u8, why: &str) -> Option<Move> {
        let pose = Pose { turn: (self.parts[p].pose.turn + k) % 4, ..self.parts[p].pose };
        let set = vec![(p, pose)];
        (self.parts[p].group == 0 && self.legal(&set)).then(|| Move { set, from: p, why: format!("{why} (turned)") })
    }

    fn flip(&self, p: usize, why: &str) -> Option<Move> {
        let set = vec![(p, Pose { flip: !self.parts[p].pose.flip, ..self.parts[p].pose })];
        (self.parts[p].can_flip && self.parts[p].group == 0 && self.legal(&set)).then(|| Move { set, from: p, why: format!("{why} (other side)") })
    }

    /// The quarter turns at which part p lies as part q lies now, pad on pad; None when they are not equal.
    fn as_lies(&self, p: usize, q: usize) -> Option<u8> {
        let (a, b) = (&self.parts[p], &self.parts[q]);
        let pads = |t: &Part, pose: Pose| -> Vec<(String, u32, P2, Rect)> {
            let stand = Pose { x: 0.0, y: 0.0, ..pose };
            (0..t.own.len()).filter(|&k| t.own[k].pin).map(|k| (t.nums[k].clone(), t.own[k].at(stand, self.nl))).map(|(n, i)| (n, i.mask, i.c, i.bb)).collect()
        };
        let there = pads(b, b.pose);
        let same = |u: &(String, u32, P2, Rect), v: &(String, u32, P2, Rect)| u.0 == v.0 && u.1 == v.1 && far(u.2, v.2) < 2e-3 && (0..4).all(|i| (u.3[i] - v.3[i]).abs() < 2e-3);
        if a.like != b.like || a.pose.flip != b.pose.flip {
            return None;
        }
        (0..4).find(|&turn| {
            let here = pads(a, Pose { turn, ..a.pose });
            here.len() == there.len() && here.iter().all(|u| there.iter().any(|v| same(u, v)))
        })
    }

    fn swap(&self, p: usize, q: usize, why: &str) -> Option<Move> {
        let (a, b) = (&self.parts[p], &self.parts[q]);
        if p == q || a.group + b.group > 0 || b.fixed || a.like != b.like {
            return None;
        }
        let set = vec![(p, Pose { turn: self.as_lies(p, q)?, ..b.pose }), (q, Pose { turn: self.as_lies(q, p)?, ..a.pose })];
        self.legal(&set).then(|| Move { set, from: p, why: format!("{why} ({} and {} change places)", a.name, b.name) })
    }

    /// The feeds of a part to an area that have no room where it stands now stay behind (all of that net), when each has one via only.
    fn leave_feeds(&mut self, p: usize) {
        let t = &self.parts[p];
        let feeds: Vec<usize> = (0..t.ids.len()).filter(|&k| t.ids[k] != LEFT && !t.own[k].pin).collect();
        let shut = |k: usize| self.clashes(self.it(t.ids[k]), t.ids[k], EPS).iter().any(|&o| !self.it(o).free);
        let mut nets: Vec<usize> = feeds.iter().filter(|&&k| shut(k)).map(|&k| t.own[k].net).collect();
        nets.retain(|&n| self.nets[n].area && feeds.iter().filter(|&&k| t.own[k].net == n && t.own[k].kind == VIA).count() <= 1);
        for k in feeds.into_iter().filter(|&k| nets.contains(&self.parts[p].own[k].net)).collect::<Vec<_>>() {
            let id = self.parts[p].ids[k];
            self.del(id);
            self.journal.push(Op::PartItem(p, k, id));
            self.parts[p].ids[k] = LEFT;
        }
    }

    /// Whether the pads and feeds of a part stand clear of the outline and of everything that stays.
    fn stands(&self, p: usize) -> bool {
        self.on_board(p).into_iter().all(|id| {
            let it = self.it(id);
            let room = |v: &P2| self.to_edge(*v) - it.r >= self.edge - EPS;
            it.pts.iter().all(room) && self.clashes(it, id, EPS).iter().all(|&o| self.it(o).free)
        })
    }
}

/// Distance of a shape to a closed line, also from inside it.
fn apart_rim(line: &[P2], c: &[P2]) -> f64 {
    let mut d = f64::MAX;
    for (a, b) in sides(line) {
        for (p, q) in sides(c) {
            d = d.min(seg_seg(a, b, p, q));
        }
    }
    d
}

// ----------------------------------------------------------------------------------------------------------------------- search
impl Core {
    /// The price of copper of `net` centred on a cell (0 = free), or None where it cannot be.
    fn enter(&mut self, net: usize, k: usize, l: usize, x: i32, y: i32, mode: u8) -> Option<(u32, bool)> {
        if x < 0 || y < 0 || x >= self.nx as i32 || y >= self.ny as i32 {
            return None;
        }
        let c = self.look(k, l, x, y);
        let (pad, track) = (!free(c.pad, net), !free(c.trk, net));
        if !free(c.hard, net) || (pad && mode != GHOST) || (track && mode == HARD) || (self.classes[k].via && c.own != 0 && (c.own == MULTI || c.own == net as u16 + 1)) {
            return None;
        }
        let h = self.hist[y as usize * self.nx + x as usize] as u32;
        Some((if track { RIP_COST + 100 * h } else { 0 } + if pad { GHOST_COST } else { 0 }, c.tight))
    }

    /// Whether a step between two cells may be made, measured on the true shapes: between the grid points a track can come nearer.
    fn step_ok(&self, net: usize, k: usize, l: usize, a: P2, b: P2, mode: u8) -> bool {
        let (c, way, mid) = (&self.classes[k], [a, b], [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]);
        let bb = bbox(&way, c.half);
        if self.to_edge(mid) < self.edge + c.half - EPS {
            return false;
        }
        !self.bins[self.bin_of(mid)].iter().any(|&id| {
            let it = self.it(id);
            if !(it.copper() || it.kind == WINDOW) || (it.net != NONE && it.net == net) || (it.free && mode != HARD) || (mode == GHOST && self.movable(it.owner)) || gap(&it.bb, &bb) > self.most {
                return false;
            }
            let need = if it.kind == WINDOW { 0.0 } else { c.cl.max(it.cl) };
            (it.mask >> l & 1 == 1 && apart(&way, &it.pts) - it.r - c.half < need - EPS) || (it.hole > 0.0 && seg_pt(a, b, it.c) - it.hole - c.half < self.hc - EPS)
        })
    }

    fn over(&mut self) -> bool {
        if self.cut.is_empty() && self.pops > self.pop_cap {
            self.cut = "pops";
        }
        if self.cut.is_empty() && Instant::now() > self.end {
            self.cut = "clock";
        }
        !self.cut.is_empty()
    }

    /// The cheapest way of a track of `net` and width `w` from any node of `src` to any of `goals`, as nodes.
    fn search(&mut self, net: usize, w: f64, mode: u8, src: &[u32], goals: &[u32]) -> Option<Vec<u32>> {
        let (cl, vd, vh, area) = (self.nets[net].cl, self.nets[net].vd, self.nets[net].vh, self.nets[net].area);
        let (k, kv) = (self.class(w / 2.0, cl, 0.0), self.class(vd / 2.0, cl, vh / 2.0));
        let mut b = [i32::MAX, i32::MAX, i32::MIN, i32::MIN];
        self.stamp += 1;
        let s = self.stamp;
        for &v in goals {
            let (_, x, y) = self.split(v);
            b = [b[0].min(x), b[1].min(y), b[2].max(x), b[3].max(y)];
            self.goal[v as usize] = s;
        }
        let ahead = move |x: i32, y: i32| {
            if area || b[0] > b[2] {
                return 0; // the fill may be anywhere
            }
            let (dx, dy) = ((b[0] - x).max(x - b[2]).max(0), (b[1] - y).max(y - b[3]).max(0));
            STRAIGHT * dx.max(dy) as u32 + (DIAGONAL - STRAIGHT) * dx.min(dy) as u32
        };
        self.heap.clear();
        for &v in src {
            let (l, x, y) = self.split(v);
            if self.enter(net, k, l, x, y, mode).is_some() {
                (self.seen[v as usize], self.cost_to[v as usize], self.par[v as usize]) = (s, 0, 255);
                self.heap.push(Reverse((ahead(x, y), v)));
            }
        }
        while let Some(Reverse((f, u))) = self.heap.pop() {
            let (l, x, y) = self.split(u);
            let at = self.cost_to[u as usize];
            if f != at + ahead(x, y) {
                continue;
            }
            self.pops += 1;
            if self.pops & 4095 == 0 && self.over() {
                return None;
            }
            if self.goal[u as usize] == s || l == self.nl {
                return Some(self.walk_back(u));
            }
            if area && self.poured(net, x, y, w / 2.0) >> l & 1 == 1 {
                let v = self.node(self.nl, x, y); // the layer below the last stands for "in the fill"
                self.relax(v, at, 8 + l as u8, s, at);
            }
            let (from, tight) = (self.par[u as usize], self.look(k, l, x, y).tight);
            for d in 0..8 {
                let (vx, vy) = (x + DX[d], y + DY[d]);
                let Some((pen, near)) = self.enter(net, k, l, vx, vy, mode) else { continue };
                if (tight || near) && !self.step_ok(net, k, l, self.pt(x, y), self.pt(vx, vy), mode) {
                    continue;
                }
                let bend = if from < 8 { BEND[((from as i32 - d as i32).abs()).min(8 - (from as i32 - d as i32).abs()) as usize] } else { 0 };
                let (v, c) = (self.node(l, vx, vy), at + if d % 2 == 0 { STRAIGHT } else { DIAGONAL } + bend + pen);
                self.relax(v, c, d as u8, s, c + ahead(vx, vy));
            }
            let Some((via, _)) = self.enter(net, kv, 0, x, y, mode) else { continue };
            if area && self.poured(net, x, y, vd / 2.0) != 0 {
                let v = self.node(self.nl, x, y);
                self.relax(v, at + VIA_COST + via, 8 + l as u8, s, at + VIA_COST + via);
            }
            for l2 in 0..self.nl {
                if l2 != l && self.layers[l2].1 {
                    if let Some((pen, _)) = self.enter(net, k, l2, x, y, mode) {
                        let (v, c) = (self.node(l2, x, y), at + VIA_COST + via + pen);
                        self.relax(v, c, 8 + l as u8, s, c + ahead(x, y));
                    }
                }
            }
        }
        None
    }

    fn relax(&mut self, v: u32, c: u32, par: u8, s: u32, f: u32) {
        let k = v as usize;
        if self.seen[k] != s || c < self.cost_to[k] {
            (self.seen[k], self.cost_to[k], self.par[k]) = (s, c, par);
            self.heap.push(Reverse((f, v)));
        }
    }

    fn walk_back(&self, goal: u32) -> Vec<u32> {
        let (mut path, mut v) = (vec![goal], goal);
        loop {
            let (l, x, y) = self.split(v);
            v = match self.par[v as usize] {
                255 => break,
                d if d < 8 => self.node(l, x - DX[d as usize], y - DY[d as usize]),
                d => self.node(d as usize - 8, x, y),
            };
            path.push(v);
        }
        path.reverse();
        path
    }

    /// The nodes from which a track takes hold of an item: well inside a pad, on the line of a track, in a via.
    fn nodes(&self, it: &Item) -> Vec<u32> {
        let (x0, y0, x1, y1) = self.span(&it.bb, 0.0);
        let mut v: Vec<(f64, i32, i32)> = vec![];
        for (y, x) in (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| (y, x))) {
            let p = self.pt(x, y);
            let deep = if it.pts.len() > 2 { if inside(&it.pts, p) { rim(&it.pts, p) } else { -1.0 } } else { it.r - rim(&it.pts, p) };
            if deep > 1e-3 {
                v.push((deep, x, y));
            }
        }
        let least = v.iter().map(|q| q.0).fold(0.0, f64::max) * 0.6;
        let on: Vec<usize> = (0..self.nl).filter(|&l| self.layers[l].1 && it.mask >> l & 1 == 1).collect();
        v.iter().filter(|q| q.0 >= least).flat_map(|q| on.iter().map(|&l| self.node(l, q.1, q.2)).collect::<Vec<_>>()).collect()
    }
}

// ----------------------------------------------------------------------------------------------------------------------- copper
impl Core {
    fn widths(&self, n: usize) -> Vec<f64> {
        let (mut v, mut w) = (vec![], self.nets[n].want);
        while w > self.nets[n].w * 1.05 {
            v.push(w);
            w = (w * 0.7 * 20.0).round() / 20.0;
        }
        v.push(self.nets[n].w);
        v
    }

    /// A way found by `search` as straight tracks and vias.
    fn copper(&self, n: usize, w: f64, path: &[u32]) -> Vec<Item> {
        let (t, at) = (&self.nets[n], |i: usize| self.split(path[i]));
        let mut out: Vec<Item> = vec![];
        let mut seg = |a: usize, b: usize| {
            let ((l, x0, y0), (_, x1, y1)) = (at(a), at(b));
            if (x0, y0) != (x1, y1) {
                out.push(Item { free: true, ..Item::new(SEG, n, 1 << l, vec![self.pt(x0, y0), self.pt(x1, y1)], w / 2.0, t.cl) });
            }
        };
        let (mut a, mut vias) = (0, vec![]);
        for i in 1..path.len() {
            let ((l0, x0, y0), (l1, x1, y1)) = (at(i - 1), at(i));
            if l0 != l1 {
                seg(a, i - 1);
                if !vias.contains(&(x0, y0)) && !(l1 == self.nl && self.poured(n, x0, y0, w / 2.0) >> l0 & 1 == 1) {
                    vias.push((x0, y0));
                }
                a = i;
            } else if i - 1 > a {
                let (_, xp, yp) = at(i - 2);
                if (x0 - xp, y0 - yp) != (x1 - x0, y1 - y0) {
                    seg(a, i - 1);
                    a = i - 1;
                }
            }
        }
        if at(path.len() - 1).0 < self.nl {
            seg(a, path.len() - 1);
        }
        let all = (1u32 << self.nl) - 1;
        out.extend(vias.into_iter().map(|(x, y)| Item { free: true, hole: t.vh / 2.0, ..Item::new(VIA, n, all, vec![self.pt(x, y)], t.vd / 2.0, t.cl) }));
        out
    }

    /// One connection of net n between a group of its copper and the rest: the widest width that goes, through copper of other nets
    /// only when `rip` allows it. -> the new copper and what has to go for it.
    fn connect(&mut self, n: usize, src: &[u32], goals: &[u32], rip: bool) -> Option<(Vec<Item>, Vec<u32>)> {
        let ws = self.widths(n);
        for (i, &w) in ws.iter().enumerate() {
            for mode in [HARD, RIP] {
                if mode == RIP && !(rip && (i == 0 || i + 1 == ws.len())) {
                    continue;
                }
                let Some(path) = self.search(n, w, mode, src, goals) else { continue };
                let new = self.copper(n, w, &path);
                let mut gone: Vec<u32> = new.iter().flat_map(|it| self.clashes(it, u32::MAX, EPS)).collect();
                gone.sort();
                gone.dedup();
                if gone.iter().any(|&id| !self.it(id).free || self.it(id).net == n) {
                    continue; // measured, it does not hold: the way is not taken
                }
                for &v in path.iter().filter(|_| !gone.is_empty()) {
                    let k = v as usize % self.n;
                    if mode == RIP && !free(self.classes.iter().map(|c| c.cells[k].trk).max().unwrap_or(0), n) {
                        self.hist[k] = self.hist[k].saturating_add(1);
                    }
                }
                return Some((new, gone));
            }
        }
        None
    }

    /// Takes pieces of copper out, and what then leads nowhere. -> the nets they were of.
    fn take_out(&mut self, ids: &[u32]) -> Vec<usize> {
        let mut nets: Vec<usize> = ids.iter().map(|&id| self.it(id).net).collect();
        nets.sort();
        nets.dedup();
        for &id in ids {
            self.del(id);
        }
        for &n in &nets {
            self.prune(n);
        }
        nets
    }

    /// Tracks with an end on nothing and vias that join no two layers go, one after the other until nothing hangs loose.
    fn prune(&mut self, n: usize) {
        loop {
            let ids = &self.nets[n].items;
            let loose = ids.iter().copied().find(|&id| {
                let it = self.it(id);
                let on = |p: P2| ids.iter().any(|&o| o != id && self.it(o).mask & it.mask != 0 && gap(&self.it(o).bb, &[p[0], p[1], p[0], p[1]]) < it.r && self.it(o).dist(p) <= it.r - EPS);
                let filled = |p: P2| it.fed && self.fills.iter().any(|(m, mask, pts, ..)| *m == n && mask & it.mask != 0 && inside(pts, p));
                it.free && match it.kind {
                    VIA if it.fed => !ids.iter().any(|&o| o != id && it.touches(self.it(o))),
                    SEG => !it.pts.iter().all(|&p| on(p) || filled(p) || ids.iter().any(|&o| o != id && self.it(o).kind != SEG && it.touches(self.it(o)) && far(self.it(o).c, p) <= it.r + self.it(o).r)),
                    _ => ids.iter().filter(|&&o| o != id && it.touches(self.it(o))).fold(0, |m, &o| m | self.it(o).mask).count_ones() < 2,
                }
            });
            match loose {
                Some(id) => self.del(id),
                None => break,
            }
        }
    }

    /// Joins the pieces of net n as far as it goes. -> the nets it took copper from.
    fn route_net(&mut self, n: usize, rip: bool) -> Vec<usize> {
        let mut hit = vec![];
        if self.nets[n].area {
            let mut shut: Vec<Vec<u32>> = vec![];
            while let Some(g) = self.unfed(n).into_iter().find(|g| !shut.contains(g)) {
                let src: Vec<u32> = g.iter().flat_map(|&id| self.nodes(self.it(id))).collect();
                let near = self.nets[n].items.iter().filter(|&&id| !g.contains(&id) && self.near(self.it(id)));
                let goals: Vec<u32> = near.flat_map(|&id| self.nodes(self.it(id))).collect();
                match if self.over() { None } else { self.connect(n, &src, &goals, rip) } {
                    Some((new, gone)) => {
                        hit.extend(self.take_out(&gone).into_iter().filter(|v| !hit.contains(v)).collect::<Vec<_>>());
                        for it in new {
                            let fed = self.reaches(&it);
                            self.add(Item { fed, ..it });
                        }
                        if self.unfed(n).contains(&g) {
                            shut.push(g);
                        }
                    }
                    None => shut.push(g),
                }
            }
            return hit;
        }
        'more: loop {
            let mut groups: Vec<Vec<u32>> = self.groups(n);
            let loose: Vec<u32> = groups.iter().filter(|g| !self.pinned(g) && g.iter().all(|&id| self.it(id).free)).flatten().copied().collect();
            groups.retain(|g| self.pinned(g));
            let many = groups.len();
            for id in loose {
                self.del(id); // it joins no pin to anything
            }
            if groups.len() < 2 || self.over() {
                break;
            }
            let mut ends: Vec<Vec<u32>> = groups.iter().map(|g| g.iter().flat_map(|&id| self.nodes(self.it(id))).collect()).collect();
            ends.retain(|e| !e.is_empty());
            ends.sort_by_key(|e| e.len()); // from the smallest piece: a pin that is shut in is found out at once
            for rip in [false, true].into_iter().take(1 + rip as usize) {
                for i in 0..ends.len() {
                    let goals: Vec<u32> = (0..ends.len()).filter(|&j| j != i).flat_map(|j| ends[j].iter().copied()).collect();
                    if goals.is_empty() {
                        break;
                    }
                    if let Some((new, gone)) = self.connect(n, &ends[i], &goals, rip) {
                        for v in self.take_out(&gone) {
                            if !hit.contains(&v) {
                                hit.push(v);
                            }
                        }
                        for it in new {
                            self.add(it);
                        }
                        if hit.is_empty() && self.groups(n).iter().filter(|g| self.pinned(g)).count() >= many {
                            break 'more; // joined nothing: once more would do the same
                        }
                        continue 'more;
                    }
                }
            }
            break;
        }
        hit
    }

    /// Lays the nets of a queue; a net that loses copper on the way joins the queue. -> every net it touched.
    fn route_queue(&mut self, first: Vec<usize>, rip: bool) -> Vec<usize> {
        let (mut q, mut rips, mut all) = (VecDeque::from(first.clone()), vec![0u8; self.nets.len()], first);
        while let Some(n) = q.pop_front() {
            if self.over() {
                break;
            }
            let hit = self.route_net(n, rip && rips[n] < RIPS);
            rips[n] += !hit.is_empty() as u8;
            for v in hit {
                if !q.contains(&v) {
                    q.push_back(v);
                }
                if !all.contains(&v) {
                    all.push(v);
                }
            }
        }
        all
    }
}

// ----------------------------------------------------------------------------------------------------------------------- moves
impl Core {
    fn fault(&self, n: usize) -> Option<Kind> {
        let s = self.stat[n];
        if s.open > 0 {
            Some(Kind::Open)
        } else if s.clash > 0 {
            Some(Kind::Clash)
        } else if s.short > 0 {
            Some(Kind::Narrow)
        } else {
            None
        }
    }

    /// The copper of the faulty net that has to be laid again: what is in conflict, or what is too narrow.
    fn faulty(&self, n: usize) -> Vec<u32> {
        let mut v: Vec<u32> = self.clash_ids(n).into_iter().map(|(a, b)| if self.it(a).free { a } else { b }).filter(|&id| self.it(id).free).collect();
        let want = self.nets[n].want / 2.0 - EPS;
        if self.stat[n].open == 0 {
            v.extend(self.nets[n].items.iter().copied().filter(|&id| self.it(id).free && self.it(id).kind == SEG && self.it(id).r < want));
        }
        v.sort();
        v.dedup();
        v
    }

    /// The movable parts whose pads lie in the cheapest way of net n, the most in the way first, then those beside its pins.
    fn probe(&mut self, n: usize) -> Vec<Blocker> {
        let (mark, w, mut found) = (self.journal.len(), if self.stat[n].open == 0 && self.stat[n].clash == 0 { self.nets[n].want } else { self.nets[n].w }, vec![]);
        let hist = self.hist.clone();
        for (a, b) in self.clash_ids(n) {
            for (p, at) in [a, b].map(|id| (self.it(id).owner, self.it(id).c)) {
                if self.movable(p) && !found.iter().any(|f: &Blocker| f.part == p) {
                    let o = self.it(if self.it(a).owner == p { b } else { a });
                    let dir = if o.kind == SEG { [o.pts[1][0] - o.pts[0][0], o.pts[1][1] - o.pts[0][1]] } else { [at[1] - o.c[1], at[0] - o.c[0]] };
                    found.push(Blocker { part: p, at: o.c, dir, cells: 1000 });
                }
            }
        }
        self.take_out(&self.faulty(n));
        let area = self.nets[n].area;
        let loose = if area { self.unfed(n) } else { self.groups(n).into_iter().filter(|g| self.pinned(g)).collect() };
        let mut ends: Vec<Vec<u32>> = loose.iter().map(|g| g.iter().flat_map(|&id| self.nodes(self.it(id))).collect()).collect();
        ends.retain(|e: &Vec<u32>| !e.is_empty());
        ends.sort_by_key(|e| e.len());
        for i in 0..ends.len().min(3) {
            let goals: Vec<u32> = (0..ends.len()).filter(|&j| j != i).flat_map(|j| ends[j].iter().copied()).collect();
            if goals.is_empty() && !area {
                continue; // in one piece
            }
            if let Some(path) = self.search(n, w, GHOST, &ends[i], &goals) {
                self.blockers(n, w / 2.0, &path, &mut found);
            }
            let pins: Vec<P2> = ends[i].iter().take(1).map(|&v| self.split(v)).map(|(_, x, y)| self.pt(x, y)).collect();
            for &at in &pins {
                for p in (0..self.parts.len()).filter(|&p| self.movable(p)) {
                    let c = self.court(p, self.parts[p].pose);
                    if to_shape(&c, at) <= BESIDE && !found.iter().any(|f: &Blocker| f.part == p) {
                        found.push(Blocker { part: p, at, dir: [self.parts[p].pose.y - at[1], self.parts[p].pose.x - at[0]], cells: 0 });
                    }
                }
            }
        }
        self.undo(mark);
        self.hist = hist;
        found.sort_by(|a, b| b.cells.cmp(&a.cells).then(a.part.cmp(&b.part)));
        found
    }

    fn blockers(&self, n: usize, half: f64, path: &[u32], found: &mut Vec<Blocker>) {
        for (i, &v) in path.iter().enumerate() {
            let (l, x, y) = self.split(v);
            let (a, b) = (self.split(path[i.saturating_sub(1)]), self.split(path[(i + 1).min(path.len() - 1)]));
            if l == self.nl {
                continue; // in the fill
            }
            let p = self.pt(x, y);
            let sinks = b.0 == self.nl && self.poured(n, x, y, half) >> l & 1 == 1;
            let via = a.0 != l || (b.0 != l && !sinks);
            let probe = if via {
                Item { hole: self.nets[n].vh / 2.0, ..Item::new(VIA, n, u32::MAX, vec![p], self.nets[n].vd / 2.0, self.nets[n].cl) }
            } else {
                Item::new(SEG, n, 1 << l, vec![p, p], half, self.nets[n].cl)
            };
            let mut here: Vec<usize> = self.clashes(&probe, u32::MAX, EPS).iter().map(|&id| self.it(id).owner).filter(|&o| self.movable(o)).collect();
            here.sort();
            here.dedup();
            for part in here {
                match found.iter_mut().find(|f| f.part == part) {
                    Some(f) => f.cells += 1,
                    None => found.push(Blocker { part, at: p, dir: [(b.1 - a.1) as f64, (b.2 - a.2) as f64], cells: 1 }),
                }
            }
        }
    }

    /// The moves of one part in the way: out of the way first, then along it, turned, swapped, flipped.
    fn around(&self, b: &Blocker, why: &str, out: &mut Vec<Move>) {
        let (p, pose) = (b.part, self.parts[b.part].pose);
        let level = b.dir[0].abs() >= b.dir[1].abs();
        let (across, along) = if level { ([0.0, 1.0], [1.0, 0.0]) } else { ([1.0, 0.0], [0.0, 1.0]) };
        let s = if (pose.x - b.at[0]) * across[0] + (pose.y - b.at[1]) * across[1] >= 0.0 { self.step } else { -self.step };
        let mut steps: Vec<P2> = vec![];
        for k in [1.0, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0] {
            steps.extend([[across[0] * s * k, across[1] * s * k], [-across[0] * s * k, -across[1] * s * k]]);
        }
        for k in [2.0, 3.0, 4.0, 6.0, 8.0, 12.0] {
            steps.extend([[along[0] * self.step * k, along[1] * self.step * k], [-along[0] * self.step * k, -along[1] * self.step * k]]);
        }
        out.extend(steps.into_iter().filter_map(|v| self.shift(p, v, why)));
        self.in_place(p, why, out);
    }

    fn in_place(&self, p: usize, why: &str, out: &mut Vec<Move>) {
        out.extend([2, 1, 3].iter().filter_map(|&k| self.turn(p, k, why)));
        out.extend((0..self.parts.len()).filter_map(|q| self.swap(p, q, why)));
        out.extend(self.flip(p, why));
    }

    /// Two parts in the way go apart, each by half of what is asked.
    fn spread(&self, a: &Blocker, b: &Blocker, why: &str, out: &mut Vec<Move>) {
        let (p, q) = (self.parts[a.part].pose, self.parts[b.part].pose);
        let level = (p.x - q.x).abs() >= (p.y - q.y).abs();
        let s = if (if level { p.x - q.x } else { p.y - q.y }) >= 0.0 { self.step } else { -self.step };
        for k in [1.0, 2.0, 4.0] {
            let v = if level { [s * k, 0.0] } else { [0.0, s * k] };
            let set = vec![(a.part, self.moved(a.part, v)), (b.part, self.moved(b.part, [-v[0], -v[1]]))];
            if self.group(a.part).len() + self.group(b.part).len() == 2 && self.legal(&set) {
                out.push(Move { set, from: a.part, why: format!("{why} (two parts go apart)") });
            }
        }
    }

    fn moves(&mut self, n: usize, kind: Kind) -> Vec<Move> {
        let mut out = vec![];
        let what = match kind {
            Kind::Open => format!("net {} is open", self.nets[n].name),
            Kind::Clash => format!("net {} stands too near", self.nets[n].name),
            Kind::Narrow => format!("net {} is narrower than {} mm", self.nets[n].name, self.nets[n].want),
        };
        // a feed that runs into its own part cannot be cured by a move of the two: a new one, the part where it is
        let own = |id: u32| self.it(id).owner;
        let mut tied: Vec<usize> = self.clash_ids(n).into_iter().filter(|&(a, b)| own(a) == own(b) && self.movable(own(a))).map(|(a, _)| own(a)).collect();
        tied.sort();
        tied.dedup();
        out.extend(tied.into_iter().map(|p| Move { set: vec![(p, self.parts[p].pose)], from: NONE, why: format!("{what}: a new feed for {}", self.parts[p].name) }));
        let mut found = self.probe(n);
        found.truncate(BLOCKERS);
        for b in &found {
            self.around(b, &format!("{what}: in its way at {:.2} {:.2}", b.at[0], b.at[1]), &mut out);
        }
        if found.len() > 1 {
            self.spread(&found[0], &found[1], &what, &mut out);
        }
        let mut own: Vec<usize> = self.nets[n].items.iter().map(|&id| self.it(id).owner).filter(|&p| self.movable(p)).collect();
        own.sort();
        own.dedup();
        for p in own {
            let why = format!("{what}: its own part");
            self.in_place(p, &why, &mut out);
            for k in [2.0, 4.0, 8.0] {
                for v in [[1.0, 0.0], [-1.0, 0.0], [0.0, 1.0], [0.0, -1.0]] {
                    out.extend(self.shift(p, [v[0] * k * self.step, v[1] * k * self.step], &why));
                }
            }
        }
        let mut seen: Vec<Vec<(usize, Pose)>> = vec![];
        out.retain(|m| !seen.contains(&m.set) && { seen.push(m.set.clone()); true });
        out
    }

    /// Makes a move for the fault of net n (one without parts only lays copper) and lays what it touched again. -> the cost after it
    /// when a fault fell and no net it touched has a fault more.  Length, vias and bends only choose between such moves.  The
    /// move stays only with `keep`; otherwise the board is exactly as before.
    fn trial(&mut self, n: usize, m: &Move, keep: bool) -> Option<Cost> {
        let (mark, before, digest) = (self.journal.len(), self.cost(), if self.check { self.digest() } else { 0 });
        let hist = self.hist.clone();
        let mut q = vec![n];
        let join = |v: Vec<usize>, q: &mut Vec<usize>| q.extend(v.into_iter().filter(|x| !q.contains(x)).collect::<Vec<_>>());
        // the copper on the pads of the moved parts first: it ends where the pads were
        for &(p, _) in &m.set {
            let pads: Vec<Item> = self.on_board(p).iter().map(|&id| self.it(id).clone()).filter(|it| it.net != NONE && (self.nets[it.net].free || self.nets[it.net].area)).collect();
            for pad in &pads {
                let on: Vec<u32> = self.nets[pad.net].items.iter().copied().filter(|&id| self.it(id).free && self.it(id).touches(pad)).collect();
                self.take_out(&on);
                join(vec![pad.net], &mut q);
            }
        }
        for &(p, pose) in &m.set {
            self.set_part(p, pose);
        }
        for &(p, _) in &m.set {
            self.leave_feeds(p);
        }
        let stands = m.set.iter().all(|&(p, _)| self.stands(p));
        let mut after = None;
        if stands {
            for &(p, _) in &m.set {
                for id in self.on_board(p) {
                    let under: Vec<u32> = self.clashes(self.it(id), id, EPS).into_iter().filter(|&o| self.it(o).free).collect();
                    join(self.take_out(&under), &mut q);
                }
            }
            let again = self.faulty(n);
            join(self.take_out(&again), &mut q);
            // the wider and the longer first is not known here; the faulty net goes first, it has the fewest ways
            let all = self.route_queue(q, true);
            for &v in &all {
                self.restat(v);
            }
            for v in self.ask.clone() {
                if !all.contains(&v) {
                    self.restat(v);
                }
            }
            after = Some(self.cost());
        }
        let was = |k: usize| self.journal[mark..].iter().find_map(|o| if let Op::Stat(n, s) = o { (*n == k).then_some(*s) } else { None });
        let worse = (0..self.nets.len()).filter_map(|k| was(k).map(|w| (w, self.stat[k]))).any(|(w, s)| s.open > w.open || s.clash > w.clash || (s.short > w.short && s.open >= w.open));
        let fell = after.is_some_and(|a| self.cut.is_empty() && !worse && (a.faults < before.faults || (a.faults == before.faults && a.short * 20 < before.short * 19)));
        if fell && keep {
            self.journal.clear();
            self.note(m, before, after.unwrap());
            return after;
        }
        self.undo(mark);
        self.hist = hist;
        assert!(!self.check || digest == self.digest(), "undo left the board changed");
        if fell { after } else { None }
    }

    fn note(&mut self, m: &Move, before: Cost, after: Cost) {
        for &(p, pose) in &m.set {
            self.parts[p].why = m.why.clone();
            println!("move {} to {}: {}", self.parts[p].name, self.pose_text(p, pose), m.why);
        }
        if m.set.is_empty() {
            println!("move none: {}", m.why);
        }
        println!("  faults {} -> {}, short {} -> {}, soft {} -> {}", before.faults, after.faults, before.short, after.short, before.soft, after.soft);
    }

    fn pose_text(&self, p: usize, pose: Pose) -> String {
        format!("{:.4} {:.4} {} {}", pose.x, pose.y, pose.turn, if self.parts[p].back != pose.flip { "back" } else { "front" })
    }

    /// Every net asked about: first copper alone, then with moved parts; the best move stays.  A fault nothing cures waits until
    /// the board has changed.
    fn improve(&mut self, steps: u32) {
        let mut dead: Vec<usize> = vec![];
        loop {
            let Some((n, kind)) = self.ask.iter().filter(|n| !dead.contains(n)).find_map(|&n| self.fault(n).map(|k| (n, k))) else { break };
            if self.over() {
                break;
            }
            let lay = Move { set: vec![], from: NONE, why: format!("net {} laid", self.nets[n].name) };
            if self.trial(n, &lay, true).is_some() {
                self.kept += 1;
                dead.clear();
                continue;
            }
            let moves = if self.tried < steps { self.moves(n, kind) } else { vec![] };
            let mut best: Option<(Cost, usize)> = None;
            for (i, m) in moves.iter().enumerate() {
                if self.tried >= steps || self.over() || best.is_some_and(|(_, k)| moves[k].from != m.from) {
                    break; // the part most in the way cures it: the others stay where they are
                }
                self.tried += 1;
                if let Some(c) = self.trial(n, m, false) {
                    if best.map_or(true, |(b, _)| c < b) {
                        best = Some((c, i));
                    }
                }
            }
            match best.and_then(|(_, i)| self.trial(n, &moves[i], true)) {
                Some(_) => {
                    self.kept += 1;
                    dead.clear();
                }
                None => dead.push(n),
            }
        }
    }

    /// A number of everything a move may change.
    fn digest(&self) -> u64 {
        let mut h = 0xcbf29ce484222325u64;
        let mut eat = |v: u64| h = (h ^ v).wrapping_mul(0x100000001b3);
        self.hist.iter().for_each(|&s| eat(s as u64));
        for (id, it) in self.items.iter().enumerate().filter_map(|(id, it)| it.as_ref().map(|it| (id, it))) {
            [id as u64, it.kind as u64, it.net as u64, it.mask as u64, it.r.to_bits(), it.hole.to_bits(), it.owner as u64, it.src as u64].into_iter().for_each(&mut eat);
            it.pts.iter().flatten().for_each(|v| eat(v.to_bits()));
        }
        for t in &self.parts {
            [t.pose.x.to_bits(), t.pose.y.to_bits(), t.pose.turn as u64, t.pose.flip as u64, t.item as u64].into_iter().for_each(&mut eat);
            t.ids.iter().for_each(|&i| eat(i as u64));
        }
        for (n, s) in self.nets.iter().zip(&self.stat) {
            n.items.iter().for_each(|&i| eat(i as u64));
            [s.open as u64, s.clash as u64, s.short as u64, s.soft as u64].into_iter().for_each(&mut eat);
        }
        self.spare.iter().for_each(|&i| eat(i as u64));
        eat(self.items.len() as u64);
        h
    }

    /// Whether every cell that is known says what the items say.
    fn cells_true(&self) -> bool {
        (0..self.classes.len()).all(|k| {
            self.classes[k].cells.iter().enumerate().filter(|(_, c)| c.known).all(|(i, c)| {
                let (l, x, y) = self.split(i as u32);
                *c == self.state(k, l, self.pt(x, y), self.rim[i % self.n] as f64)
            })
        })
    }
}

// ------------------------------------------------------------------------------------------------------------------- in and out
fn refuse(why: &str) -> ! {
    eprintln!("coplace: {why}");
    std::process::exit(2)
}

/// The words of a record, read one after the other.
struct Row<'a> {
    w: Vec<&'a str>,
    i: usize,
}

impl<'a> Row<'a> {
    fn word(&mut self) -> &'a str {
        self.i += 1;
        self.w.get(self.i).copied().unwrap_or_else(|| refuse(&format!("this record is cut short: {}", self.w.join(" "))))
    }

    fn num(&mut self) -> f64 {
        let w = self.word();
        w.parse().unwrap_or_else(|_| refuse(&format!("\"{w}\" is not a number in: {}", self.w.join(" "))))
    }

    fn flag(&mut self) -> bool {
        self.num() != 0.0
    }

    fn pt(&mut self) -> P2 {
        [self.num(), self.num()]
    }

    fn rect(&mut self) -> Rect {
        [self.num(), self.num(), self.num(), self.num()]
    }

    fn poly(&mut self) -> Vec<P2> {
        let n = self.num() as usize;
        if n < 3 {
            refuse(&format!("an outline of {n} points: {}", self.w.join(" ")));
        }
        (0..n).map(|_| self.pt()).collect()
    }
}

/// Records, one per line (mm; names without blanks; `-` = none; a part or net is named by its record before it is used; OUTLINE is
/// a number of points and the points; layer_mask: bit 0 = front):
///   RULE grid hole_clearance hole_to_hole edge_clearance outline_margin part_gap step longest_way
///   WINDOW x0 y0 x1 y1                 new copper lies inside; the index reaches 5 mm further
///   LAYER name signal                  copper layers, front first; signal 1 = tracks may be laid on it
///   LOOP OUTLINE                       the board first, then its cut-outs
///   NET name width wished_width clearance via_diameter via_drill free
///   FILL net layer_mask join OUTLINE  where an area of the net is filled now (join: a new feed may end there); the net is not free
///   ASK net                            a net whose faults are to be cured, the worst first
///   PART name like x y origin_x origin_y back fixed can_flip group sides OUTLINE      the courtyard, on the board
///   PAD owner|- number net|- layer_mask hole_diameter clearance x y pin OUTLINE       copper that is no track, on the board
///   SEG id owner|- net|- layer_mask width clearance free x0 y0 x1 y1
///   VIA id owner|- net|- diameter drill clearance free x y
///   MASK net|- layer_mask OUTLINE      a window in the solder mask
///   BAR OUTLINE                        no hole near it
///   AREA no_via no_track layer_mask OUTLINE
///   KEEP part|- sides OUTLINE          no part (or not this one) on these sides (1 front, 2 back, 3 both)
///   ROOM part x0 y0 x1 y1              the part stays inside
///   LINK limit steps { pairs { owner|- x y owner|- x y } }       nearest pair of each step, summed, at most limit
///   AWAY part|- part|- mm x0 y0 x1 y1 x0 y0 x1 y1                distance of two courtyards (the boxes stand for `-`)
fn load(path: &str) -> Core {
    let text = std::fs::read_to_string(path).unwrap_or_else(|e| refuse(&format!("cannot read {path}: {e}")));
    let mut c = empty();
    let (mut part_no, mut net_no): (HashMap<String, usize>, HashMap<String, usize>) = Default::default();
    let mut loose: Vec<Item> = vec![];
    let look = |m: &HashMap<String, usize>, w: &str| if w == "-" { NONE } else { *m.get(w).unwrap_or_else(|| refuse(&format!("unknown name {w}"))) };
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        let mut r = Row { w: line.split_whitespace().collect(), i: 0 };
        match r.w[0] {
            "RULE" => (c.g, c.hc, c.hh, c.edge, c.margin, c.pgap, c.step, c.drift) = (r.num(), r.num(), r.num(), r.num(), r.num(), r.num(), r.num(), r.num()),
            "WINDOW" => c.win = r.rect(),
            "LAYER" => c.layers.push((r.word().to_string(), r.flag())),
            "LOOP" => c.loops.push(r.poly()),
            "NET" => {
                let name = r.word().to_string();
                net_no.insert(name.clone(), c.nets.len());
                let (w, want) = (r.num(), r.num());
                c.nets.push(Net { name, w, want: want.max(w), cl: r.num(), vd: r.num(), vh: r.num(), free: r.flag(), area: false, pour: vec![], items: vec![] })
            }
            "FILL" => {
                let (n, mask, sure, pts) = (look(&net_no, r.word()), r.num() as u32, r.flag(), r.poly());
                c.nets[n].area = true;
                let bb = bbox(&pts, 0.0);
                c.fills.push((n, mask, pts, bb, sure))
            }
            "ASK" => {
                let n = look(&net_no, r.word());
                if !c.ask.contains(&n) {
                    c.ask.push(n)
                }
            }
            "PART" => {
                let (name, like, at) = (r.word().to_string(), r.word().to_string(), r.pt());
                part_no.insert(name.clone(), c.parts.len());
                let (origin, back, fixed, can_flip, group, sides) = (r.pt(), r.flag(), r.flag(), r.flag(), r.num() as usize, r.num() as u8);
                let (pose, court) = (Pose { x: at[0], y: at[1], turn: 0, flip: false }, r.poly().iter().map(|p| [p[0] - at[0], p[1] - at[1]]).collect());
                c.parts.push(Part { name, like, pose, home: pose, origin, back, fixed, can_flip, group, sides, court, room: None, own: vec![], nums: vec![], ids: vec![], item: 0, why: String::new() })
            }
            "PAD" | "SEG" | "VIA" => {
                let kind = r.w[0];
                let src = if kind == "PAD" { u32::MAX } else { r.num() as u32 };
                let owner = look(&part_no, r.word());
                let num = if kind == "PAD" { r.word().to_string() } else { String::new() };
                let net = look(&net_no, r.word());
                let mut it = match kind {
                    "PAD" => {
                        let (mask, hole, cl, at, pin) = (r.num() as u32, r.num() / 2.0, r.num(), r.pt(), r.flag());
                        Item { hole, pin, ..Item { c: at, ..Item::new(PAD, net, mask, r.poly(), 0.0, cl) } }
                    }
                    "SEG" => {
                        let (mask, w, cl, free) = (r.num() as u32, r.num(), r.num(), r.flag());
                        Item { free, ..Item::new(SEG, net, mask, vec![r.pt(), r.pt()], w / 2.0, cl) }
                    }
                    _ => {
                        let (d, hole, cl, free) = (r.num(), r.num() / 2.0, r.num(), r.flag());
                        Item { free, hole, ..Item::new(VIA, net, u32::MAX, vec![r.pt()], d / 2.0, cl) }
                    }
                };
                (it.src, it.owner) = (src, owner);
                if owner == NONE {
                    loose.push(it)
                } else {
                    let t = &mut c.parts[owner];
                    let (x, y) = (t.home.x, t.home.y);
                    let pts: Rc<[P2]> = it.pts.iter().map(|p| [p[0] - x, p[1] - y]).collect();
                    t.own.push(Item { bb: bbox(&pts, it.r), pts, c: [it.c[0] - x, it.c[1] - y], free: false, ..it });
                    t.nums.push(num);
                    t.ids.push(0)
                }
            }
            "MASK" => {
                let (net, mask) = (look(&net_no, r.word()), r.num() as u32);
                loose.push(Item::new(WINDOW, net, mask, r.poly(), 0.0, 0.0))
            }
            "BAR" => loose.push(Item::new(BAR, NONE, u32::MAX, r.poly(), 0.0, 0.0)),
            "AREA" => {
                let (v, t, m, p) = (r.flag(), r.flag(), r.num() as u32, r.poly());
                let bb = bbox(&p, 0.0);
                c.areas.push((v, t, m, p, bb))
            }
            "KEEP" => c.keeps.push(Keep { part: look(&part_no, r.word()), sides: r.num() as u8, pts: r.poly() }),
            "ROOM" => {
                let p = look(&part_no, r.word());
                c.parts[p].room = Some(r.rect())
            }
            "LINK" => {
                let (limit, n) = (r.num(), r.num() as usize);
                let end = |r: &mut Row, c: &Core| {
                    let (part, p) = (look(&part_no, r.word()), r.pt());
                    End { part, d: if part == NONE { p } else { [p[0] - c.parts[part].home.x, p[1] - c.parts[part].home.y] } }
                };
                let steps = (0..n).map(|_| (0..r.num() as usize).map(|_| (end(&mut r, &c), end(&mut r, &c))).collect()).collect();
                c.links.push(Link { limit, steps })
            }
            "AWAY" => c.aways.push(Away { a: look(&part_no, r.word()), b: look(&part_no, r.word()), d: r.num(), ra: r.rect(), rb: r.rect() }),
            w => refuse(&format!("unknown record {w}")),
        }
    }
    if c.loops.is_empty() || c.layers.is_empty() || c.g <= 0.0 || c.win[2] <= c.win[0] || c.win[3] <= c.win[1] {
        refuse("no outline, no layer, no grid or no window");
    }
    c.set_up(loose);
    c
}

fn empty() -> Core {
    let z = 0.0;
    Core {
        g: z, hc: z, hh: z, edge: z, margin: z, pgap: z, step: z, drift: z, slack: z, most: z, win: [z; 4], o: [z; 2], nx: 0, ny: 0, nl: 0, n: 0,
        layers: vec![], loops: vec![], rim: vec![], parts: vec![], nets: vec![], ask: vec![], fills: vec![], keeps: vec![], areas: vec![], links: vec![], aways: vec![],
        items: vec![], spare: vec![], bins: vec![], bo: [z; 2], bw: 0, bh: 0, classes: vec![], stat: vec![], hist: vec![], journal: vec![],
        cost_to: vec![], par: vec![], seen: vec![], goal: vec![], stamp: 0, heap: BinaryHeap::new(),
        pops: 0, pop_cap: u64::MAX, end: Instant::now(), cut: "", check: false, tried: 0, kept: 0,
    }
}

impl Core {
    fn set_up(&mut self, loose: Vec<Item>) {
        let copper = || loose.iter().chain(self.parts.iter().flat_map(|p| p.own.iter()));
        let cl = copper().map(|i| i.cl).chain(self.nets.iter().map(|n| n.cl)).fold(self.hc.max(self.hh), f64::max);
        let half = self.nets.iter().enumerate().filter(|(i, n)| n.free || n.area || self.ask.contains(i)).map(|(_, n)| n.want.max(n.vd) / 2.0).fold(0.0, f64::max);
        self.slack = self.g / 4.0; // a step of a track comes nearer to a corner than its two ends by less than this
        self.most = (cl + half + self.slack).max(self.pgap) + 0.01;
        self.o = [(self.win[0] / self.g).ceil() * self.g, (self.win[1] / self.g).ceil() * self.g];
        let count = |k: usize| ((self.win[k + 2] - self.o[k]) / self.g + 1e-6).floor().max(0.0) as usize + 1;
        (self.nx, self.ny) = (count(0), count(1));
        (self.nl, self.n) = (self.layers.len(), self.nx * self.ny);
        let reach = 5.0;
        self.bo = [self.win[0] - reach, self.win[1] - reach];
        self.bw = ((self.win[2] - self.win[0] + 2.0 * reach) / BIN).ceil() as usize + 1;
        self.bh = ((self.win[3] - self.win[1] + 2.0 * reach) / BIN).ceil() as usize + 1;
        self.bins = vec![vec![]; self.bw * self.bh];
        let all = (self.nl + 1) * self.n; // one layer more: the way of a net with areas ends in it
        (self.rim, self.hist) = (vec![f32::NAN; self.n], vec![0; self.n]);
        (self.cost_to, self.par, self.seen, self.goal) = (vec![0; all], vec![0; all], vec![0; all], vec![0; all]);
        self.stat = vec![Stat::default(); self.nets.len()];
        self.pour();
        let layers = ((1u64 << self.nl) - 1) as u32;
        for p in 0..self.parts.len() {
            self.stand(p);
        }
        for it in loose {
            let it = Item { mask: it.mask & layers, ..it };
            let fed = self.reaches(&it);
            self.add(Item { fed, ..it });
        }
        for n in 0..self.nets.len() {
            self.stat[n] = self.measure(n);
        }
        self.journal.clear();
    }

    /// The cells of the grid that lie in the fills, row by row.
    fn pour(&mut self) {
        for (n, mask, pts, bb, sure) in std::mem::take(&mut self.fills) {
            if self.nets[n].pour.is_empty() {
                self.nets[n].pour = vec![0; self.n];
            }
            for y in 0..if sure { self.ny } else { 0 } {
                let v = self.pt(0, y as i32)[1];
                let mut cut: Vec<f64> = sides(&pts).filter(|(a, b)| (a[1] > v) != (b[1] > v)).map(|(a, b)| (b[0] - a[0]) * (v - a[1]) / (b[1] - a[1]) + a[0]).collect();
                cut.sort_by(|a, b| a.partial_cmp(b).unwrap());
                for c in cut.chunks_exact(2) {
                    let (x0, _, x1, _) = self.span(&[c[0], v, c[1], v], 0.0);
                    for x in x0..=x1 {
                        self.nets[n].pour[y * self.nx + x as usize] |= mask;
                    }
                }
            }
            self.fills.push((n, mask, pts, bb, sure));
        }
    }

    fn line(&self, tag: &str, secs: f64) -> String {
        let c = self.cost();
        let sum = |f: &dyn Fn(&Stat) -> u32| self.stat.iter().map(f).sum::<u32>();
        let moved = self.parts.iter().filter(|t| t.pose != t.home).count();
        format!("{tag} open {} clash {} short {} soft {} moved {} tried {} kept {} pops {} cells {} time {:.2}", sum(&|s| s.open), sum(&|s| s.clash), c.short, c.soft, moved, self.tried, self.kept, self.pops, self.nl * self.n, secs)
    }

    fn write(&self, path: &str, had: &[u32]) {
        let mut out = String::new();
        let left: std::collections::HashSet<u32> = self.items.iter().flatten().map(|i| i.src).collect();
        had.iter().filter(|s| !left.contains(s)).for_each(|s| out += &format!("GONE {s}\n"));
        for (p, t) in self.parts.iter().enumerate().filter(|(_, t)| t.pose != t.home) {
            out += &format!("PART {} {} {}\n", t.name, self.pose_text(p, t.pose), t.pose.flip as u8);
            for (k, it) in t.ids.iter().enumerate().filter(|q| *q.1 != LEFT).map(|(k, &id)| (k, self.it(id))) {
                match it.kind {
                    PAD => out += &format!("PIN {} {} {:.4} {:.4}\n", t.name, t.nums[k], it.c[0], it.c[1]),
                    SEG => out += &format!("ALONG {} {:.4} {:.4} {:.4} {:.4}\n", it.src, it.pts[0][0], it.pts[0][1], it.pts[1][0], it.pts[1][1]),
                    _ => out += &format!("ALONG {} {:.4} {:.4}\n", it.src, it.c[0], it.c[1]),
                }
            }
        }
        for it in self.items.iter().flatten().filter(|i| i.free && i.src == u32::MAX) {
            let t = &self.nets[it.net];
            if it.kind == SEG {
                let (a, b) = (it.pts[0], it.pts[1]);
                out += &format!("SEG {} {} {:.4} {:.4} {:.4} {:.4} {:.4}\n", t.name, self.layers[it.mask.trailing_zeros() as usize].0, a[0], a[1], b[0], b[1], 2.0 * it.r);
            } else {
                out += &format!("VIA {} {:.4} {:.4} {:.4} {:.4}\n", t.name, it.c[0], it.c[1], 2.0 * it.r, 2.0 * it.hole);
            }
        }
        std::fs::write(path, out).unwrap_or_else(|e| refuse(&format!("cannot write {path}: {e}")));
    }

    fn report(&self, was: &[Stat]) {
        for (n, (a, b)) in was.iter().zip(&self.stat).enumerate() {
            if a.open + a.clash + b.open + b.clash > 0 || a.short + b.short > 0 {
                println!("net {} open {} -> {} clash {} -> {} short {} -> {}", self.nets[n].name, a.open, b.open, a.clash, b.clash, a.short, b.short);
            }
        }
        for (p, t) in self.parts.iter().enumerate().filter(|(_, t)| t.pose != t.home) {
            println!("moved {} from {} to {}: {}", t.name, self.pose_text(p, t.home), self.pose_text(p, t.pose), t.why);
        }
    }
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 3 {
        refuse("usage: coplace IN OUT [steps=] [pops=] [secs=] [seed=] [check=]");
    }
    let opt = |k: &str, d: f64| a.iter().find_map(|s| s.strip_prefix(&format!("{k}="))).map_or(d, |v| v.parse().unwrap_or_else(|_| refuse(&format!("{k} is not a number"))));
    let t0 = Instant::now();
    let mut c = load(&a[1]);
    (c.pop_cap, c.end, c.check) = (opt("pops", 6e7) as u64, t0 + Duration::from_secs_f64(opt("secs", 60.0)), opt("check", 0.0) > 0.0);
    let turn = (opt("seed", 1.0) as usize).saturating_sub(1) % c.ask.len().max(1);
    c.ask.rotate_left(turn);
    let had: Vec<u32> = c.items.iter().flatten().filter(|i| i.src != u32::MAX).map(|i| i.src).collect();
    let was = c.stat.clone();
    println!("{}", c.line("start", t0.elapsed().as_secs_f64()));
    c.improve(opt("steps", 300.0) as u32);
    assert!(!c.check || c.cells_true(), "a cell differs from the items");
    c.report(&was);
    c.write(&a[2], &had);
    println!("{} cut {}", c.line("result", t0.elapsed().as_secs_f64()), if c.cut.is_empty() { "none" } else { c.cut });
}
