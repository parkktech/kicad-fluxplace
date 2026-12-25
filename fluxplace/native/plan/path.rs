//! The search of handroute.suggest: A* over (layer, row, column, direction of arrival) on one grid per layer.
use std::cmp::Ordering;
use std::collections::BinaryHeap;

const STEPS: [(isize, isize, f64); 8] =
    [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0), (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142)];
const TURN: f64 = 0.15;
const START: usize = 8;
const VIA: usize = 9;
const WAYS: usize = 10;

#[repr(C)]
pub struct Costs {
    pub layers: usize,
    pub ny: usize,
    pub nx: usize,
    pub most: usize,
    pub pitch: f64,
    pub via: f64,
    pub shove: f64,
    pub shove_via: f64,
}

/// `free`, `soft` (copper that would have to move), `from` and `to` per layer and cell; `via` and `via_soft` per cell; `ahead` the
/// distance of each cell to the middle of the targets.
pub struct Search<'a> {
    pub c: &'a Costs,
    pub free: &'a [u8],
    pub soft: &'a [u8],
    pub from: &'a [u8],
    pub to: &'a [u8],
    pub via: &'a [u8],
    pub via_soft: &'a [u8],
    pub ahead: &'a [f64],
}

struct Open {
    f: f64,
    g: f64,
    at: u32,
}

impl Ord for Open {
    fn cmp(&self, o: &Self) -> Ordering {
        o.f.total_cmp(&self.f).then(o.g.total_cmp(&self.g)).then(o.at.cmp(&self.at)) // the smallest first
    }
}
impl PartialOrd for Open {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl PartialEq for Open {
    fn eq(&self, o: &Self) -> bool {
        self.cmp(o) == Ordering::Equal
    }
}
impl Eq for Open {}

/// `came` holds the predecessor + 1, or `SOURCE`; 0 is a state not reached yet.
struct Front {
    best: Vec<f64>,
    came: Vec<u32>,
    order: Vec<u32>,
    open: BinaryHeap<Open>,
}

const SOURCE: u32 = u32::MAX;

impl Front {
    fn reach(&mut self, at: usize, g: f64, ahead: f64, came: u32) {
        if self.came[at] == 0 {
            self.order.push(at as u32);
        } else if g >= self.best[at] - 1e-12 {
            return;
        }
        self.best[at] = g;
        self.came[at] = came;
        self.open.push(Open { f: g + ahead, g, at: at as u32 });
    }
}

pub struct Found {
    pub pops: usize,
    /// The states from a source to the target, empty without a path.
    pub path: Vec<u32>,
    /// Every state reached, in the order it was first reached.
    pub reached: Vec<u32>,
}

impl Search<'_> {
    pub fn run(&self) -> Found {
        let states = self.free.len() * WAYS;
        let mut front = Front { best: vec![0.0; states], came: vec![0; states], order: Vec::new(), open: BinaryHeap::new() };
        let cells = self.c.ny * self.c.nx;
        for cell in (0..self.from.len()).filter(|&k| self.from[k] != 0) {
            front.reach(cell * WAYS + START, 0.0, self.ahead[cell % cells], SOURCE);
        }
        let (mut pops, mut goal) = (0, None);
        while let Some(Open { g, at, .. }) = front.open.pop() {
            let at = at as usize;
            if g > front.best[at] + 1e-12 {
                continue;
            }
            pops += 1;
            if pops > self.c.most {
                break;
            }
            if self.to[at / WAYS] != 0 {
                goal = Some(at);
                break;
            }
            self.step(&mut front, at, g);
            self.change_layer(&mut front, at, g);
        }
        Found { pops, path: goal.map_or(Vec::new(), |at| back(&front.came, at)), reached: front.order }
    }

    fn step(&self, front: &mut Front, at: usize, g: f64) {
        let (cell, way) = (at / WAYS, at % WAYS);
        let (ny, nx) = (self.c.ny as isize, self.c.nx as isize);
        let (y, x) = ((cell % (self.c.ny * self.c.nx) / self.c.nx) as isize, (cell % self.c.nx) as isize);
        let next = |dx: isize, dy: isize| (cell as isize + dy * nx + dx) as usize;
        for (k, &(dx, dy, len)) in STEPS.iter().enumerate() {
            if !(0..ny).contains(&(y + dy)) || !(0..nx).contains(&(x + dx)) || self.free[next(dx, dy)] == 0 {
                continue;
            }
            if dx != 0 && dy != 0 && (self.free[next(dx, 0)] == 0 || self.free[next(0, dy)] == 0) {
                continue;
            }
            let to = next(dx, dy);
            let turn = if way == START || way == k { 0.0 } else { TURN };
            let shove = if self.soft.get(to).is_some_and(|&s| s != 0) { self.c.shove } else { 0.0 };
            let ahead = self.ahead[((y + dy) * nx + x + dx) as usize];
            front.reach(to * WAYS + k, g + len * self.c.pitch + (turn + shove), ahead, at as u32 + 1);
        }
    }

    fn change_layer(&self, front: &mut Front, at: usize, g: f64) {
        let cells = self.c.ny * self.c.nx;
        let (layer, cell) = (at / WAYS / cells, at / WAYS % cells);
        if at % WAYS == VIA || self.via[cell] == 0 {
            return;
        }
        let shove = if self.via_soft.get(cell).is_some_and(|&s| s != 0) { self.c.shove_via } else { 0.0 };
        for other in (0..self.c.layers).filter(|&l| l != layer) {
            let to = other * cells + cell;
            if self.free[to] != 0 {
                front.reach(to * WAYS + VIA, g + self.c.via + shove, self.ahead[cell], at as u32 + 1);
            }
        }
    }
}

fn back(came: &[u32], goal: usize) -> Vec<u32> {
    let mut path = vec![goal as u32];
    let mut at = goal;
    while came[at] != SOURCE {
        at = came[at] as usize - 1;
        path.push(at as u32);
    }
    path.reverse();
    path
}
