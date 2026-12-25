//! One sweep of the negotiated global router (globalroute.route_net for a list of nets): each net searches the
//! (layer, cell) graph from its terminals to the tree it has so far, then its demand is added before the next net starts.
use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::ops::Range;

/// Cells a net may leave the bounding box of its tree and the next terminal, before the whole grid is searched.
const MARGIN: i64 = 7;
const FAR: f64 = 1e18;

#[repr(C)]
pub struct Shape {
    pub nx: usize,
    pub ny: usize,
    pub layers: usize,
    pub nets: usize,
    pub terms: usize,
    pub cell: f64,
    pub wrong: f64,
    pub outer: f64,
    pub via_units: f64,
    pub pres: f64,
}

/// Per direction (0 east-west, 1 north-south): layers * cells values.  Per cell: the via figures and the width factor.
pub struct Grid<'a> {
    pub shape: &'a Shape,
    pub cap: [&'a [f64]; 2],
    pub used: [&'a mut [f64]; 2],
    pub hist: [&'a [f64]; 2],
    pub via_cap: &'a [f64],
    pub via_used: &'a mut [f64],
    pub via_hist: &'a [f64],
    pub mult: &'a [f64],
    /// Preferred direction of a layer, -1 for none, and whether it is an outer layer.
    pub pref: &'a [i64],
    pub outer: &'a [i64],
}

/// units, via cost, demand of one via
pub const NET: usize = 3;
/// cell, layer mask, bit mask of the directions that cost nothing in the pad's cell, lane of a fine-pitch pad
pub const TERM: usize = 4;

pub struct Nets<'a> {
    pub figures: &'a [f64],
    pub fixed_width: &'a [i64],
    pub first_term: &'a [i64],
    pub terms: &'a [i64],
}

struct Net<'a> {
    units: f64,
    via_cost: f64,
    via_demand: f64,
    fixed_width: bool,
    terms: &'a [i64],
}

impl Net<'_> {
    fn cell(&self, k: usize) -> usize {
        self.terms[k * TERM] as usize
    }

    fn on_layer(&self, k: usize, l: usize) -> bool {
        self.terms[k * TERM + 1] >> l & 1 == 1
    }
}

struct Open {
    f: f64,
    g: f64,
    node: usize,
}

impl Ord for Open {
    /// Smallest (f, g, node) first out of a max-heap.
    fn cmp(&self, o: &Self) -> Ordering {
        o.f.total_cmp(&self.f).then(o.g.total_cmp(&self.g)).then(o.node.cmp(&self.node))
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

/// Inclusive cell range.
#[derive(Clone, Copy)]
struct Bounds {
    x0: i64,
    x1: i64,
    y0: i64,
    y1: i64,
}

impl Bounds {
    fn of(x: i64, y: i64) -> Self {
        Bounds { x0: x, x1: x, y0: y, y1: y }
    }

    fn add(&mut self, x: i64, y: i64) {
        *self = Bounds { x0: self.x0.min(x), x1: self.x1.max(x), y0: self.y0.min(y), y1: self.y1.max(y) };
    }

    fn steps_to(&self, x: i64, y: i64) -> i64 {
        (self.x0 - x).max(0).max(x - self.x1) + (self.y0 - y).max(0).max(y - self.y1)
    }

    fn has(&self, x: i64, y: i64) -> bool {
        x >= self.x0 && x <= self.x1 && y >= self.y0 && y <= self.y1
    }
}

const FREE: u8 = 1;
const MINE: u8 = 2;
/// A path of the net runs over the node (kept in direction 0).
const COPPER: u8 = 4;

/// Working memory of the searches; every entry touched is put back before the next net.
struct Scratch {
    dist: Vec<f64>,
    prev: Vec<usize>,
    seen: Vec<usize>,
    heap: BinaryHeap<Open>,
    tree: Vec<bool>,
    tree_nodes: Vec<usize>,
    /// FREE / MINE / COPPER per node, for each direction.
    own: [Vec<u8>; 2],
    own_nodes: Vec<usize>,
}

pub struct Sweep<'a> {
    grid: Grid<'a>,
    cells: usize,
    s: Scratch,
}

impl<'a> Sweep<'a> {
    pub fn new(grid: Grid<'a>) -> Self {
        let cells = grid.shape.nx * grid.shape.ny;
        let n = cells * grid.shape.layers;
        let s = Scratch {
            dist: vec![FAR; n],
            prev: vec![usize::MAX; n],
            seen: Vec::new(),
            heap: BinaryHeap::new(),
            tree: vec![false; n],
            tree_nodes: Vec::new(),
            own: [vec![0; n], vec![0; n]],
            own_nodes: Vec::new(),
        };
        Sweep { grid, cells, s }
    }

    /// Per net and connection: the terminal, the number of nodes (0: no way) and the nodes from the terminal to the tree.
    pub fn run(&mut self, nets: &Nets) -> Vec<i64> {
        let mut out = Vec::new();
        for k in 0..self.grid.shape.nets {
            let f = &nets.figures[k * NET..][..NET];
            let terms = nets.first_term[k] as usize * TERM..nets.first_term[k + 1] as usize * TERM;
            let net = Net { units: f[0], via_cost: f[1], via_demand: f[2], fixed_width: nets.fixed_width[k] != 0, terms: &nets.terms[terms] };
            self.route(&net, &mut out);
        }
        out
    }

    fn xy(&self, cell: usize) -> (i64, i64) {
        ((cell % self.grid.shape.nx) as i64, (cell / self.grid.shape.nx) as i64)
    }

    fn route(&mut self, net: &Net, out: &mut Vec<i64>) {
        let mut paths: Vec<Range<usize>> = Vec::new();
        self.start(net);
        let (x, y) = self.xy(net.cell(0));
        let mut reach = Bounds::of(x, y);
        for k in self.order(net) {
            let path = if self.s.tree_nodes.is_empty() { Vec::new() } else { self.connect(net, k, reach) };
            out.push(k as i64);
            out.push(path.len() as i64);
            paths.push(out.len()..out.len() + path.len());
            for &node in &path {
                let (x, y) = self.xy(node % self.cells);
                reach.add(x, y);
                self.plant(node);
            }
            self.mark(&path);
            out.extend(path.iter().map(|&node| node as i64));
        }
        self.commit(net, out, &paths);
        self.finish();
    }

    fn start(&mut self, net: &Net) {
        for k in 0..net.terms.len() / TERM {
            for l in (0..self.grid.shape.layers).filter(|&l| net.on_layer(k, l)) {
                let node = l * self.cells + net.cell(k);
                self.s.own_nodes.push(node);
                for d in 0..2 {
                    if net.terms[k * TERM + 2] >> d & 1 == 1 {
                        self.s.own[d][node] |= FREE | MINE;
                    }
                }
                if k == 0 {
                    self.plant(node);
                }
            }
        }
    }

    fn plant(&mut self, node: usize) {
        if !self.s.tree[node] {
            self.s.tree[node] = true;
            self.s.tree_nodes.push(node);
        }
    }

    /// Prim's order over the terminal cells: the nearest one to those already taken, the lowest index on a tie.
    fn order(&self, net: &Net) -> Vec<usize> {
        let n = net.terms.len() / TERM;
        let at: Vec<_> = (0..n).map(|k| self.xy(net.cell(k))).collect();
        let mut near = vec![i64::MAX; n];
        let (mut left, mut last, mut out): (Vec<usize>, usize, Vec<usize>) = ((1..n).collect(), 0, Vec::new());
        while !left.is_empty() {
            for &k in &left {
                near[k] = near[k].min((at[k].0 - at[last].0).abs() + (at[k].1 - at[last].1).abs());
            }
            let best = (0..left.len()).min_by_key(|&i| (near[left[i]], left[i])).unwrap_or(0);
            last = left.remove(best);
            out.push(last);
        }
        out
    }

    fn connect(&mut self, net: &Net, k: usize, reach: Bounds) -> Vec<usize> {
        let (x, y) = self.xy(net.cell(k));
        let mut near = reach;
        near.add(x, y);
        let near = Bounds { x0: near.x0 - MARGIN, x1: near.x1 + MARGIN, y0: near.y0 - MARGIN, y1: near.y1 + MARGIN };
        let all = Bounds { x0: 0, x1: self.grid.shape.nx as i64 - 1, y0: 0, y1: self.grid.shape.ny as i64 - 1 };
        for area in [near, all] {
            let path = self.search(net, k, area, reach);
            for node in self.s.seen.drain(..) {
                self.s.dist[node] = FAR;
                self.s.prev[node] = usize::MAX;
            }
            self.s.heap.clear();
            if !path.is_empty() {
                return path;
            }
        }
        Vec::new()
    }

    fn reach_node(&mut self, node: usize, from: usize, g: f64, steps: i64) {
        if g < self.s.dist[node] {
            self.s.dist[node] = g;
            self.s.prev[node] = from;
            self.s.seen.push(node);
            self.s.heap.push(Open { f: g + steps as f64 * self.grid.shape.cell, g, node });
        }
    }

    fn search(&mut self, net: &Net, k: usize, area: Bounds, goal: Bounds) -> Vec<usize> {
        let (nx, ny, layers) = (self.grid.shape.nx as i64, self.grid.shape.ny as i64, self.grid.shape.layers);
        let from = net.cell(k);
        let (x, y) = self.xy(from);
        for l in (0..layers).filter(|&l| net.on_layer(k, l)) {
            let node = l * self.cells + from;
            if self.s.tree[node] {
                return vec![node];
            }
            self.reach_node(node, usize::MAX, 0.0, goal.steps_to(x, y));
        }
        while let Some(Open { g, node, .. }) = self.s.heap.pop() {
            if g > self.s.dist[node] {
                continue;
            }
            if self.s.tree[node] {
                return self.trace(node);
            }
            let (l, c) = (node / self.cells, node % self.cells);
            let (x, y) = self.xy(c);
            for (dx, dy, dir) in [(1, 0, 0), (-1, 0, 0), (0, 1, 1), (0, -1, 1)] {
                let (x2, y2) = (x + dx, y + dy);
                if area.has(x2, y2) && x2 >= 0 && y2 >= 0 && x2 < nx && y2 < ny {
                    let c2 = (y2 * nx + x2) as usize;
                    let step = self.step(net, l, c2, dir);
                    self.reach_node(l * self.cells + c2, node, g + step, goal.steps_to(x2, y2));
                }
            }
            let steps = goal.steps_to(x, y);
            for l2 in (0..layers).filter(|&l2| l2 != l) {
                let cost = self.via(net, c, l.abs_diff(l2));
                self.reach_node(l2 * self.cells + c, node, g + cost, steps);
            }
        }
        Vec::new()
    }

    fn step(&self, net: &Net, l: usize, c: usize, dir: usize) -> f64 {
        let (g, cell, node) = (&self.grid, self.grid.shape.cell, l * self.cells + c);
        let mut step = cell;
        if self.s.own[dir][node] & MINE == 0 {
            let units = if net.fixed_width { net.units * g.mult[c] } else { net.units };
            let over = g.used[dir][node] + units - g.cap[dir][node];
            step = cell * (1.0 + g.hist[dir][node]) + if over > 0.0 { g.shape.pres * cell * over } else { 0.0 };
            if g.pref[l] >= 0 && g.pref[l] != dir as i64 {
                step *= g.shape.wrong;
            }
        }
        if g.outer[l] != 0 { step * g.shape.outer } else { step }
    }

    fn via(&self, net: &Net, c: usize, levels: usize) -> f64 {
        let g = &self.grid;
        let over = g.via_used[c] + net.units - g.via_cap[c];
        net.via_cost * levels as f64 + g.via_hist[c] + if over > 0.0 { g.shape.pres * g.shape.cell * over } else { 0.0 }
    }

    fn trace(&self, mut node: usize) -> Vec<usize> {
        let mut path = vec![node];
        while self.s.prev[node] != usize::MAX {
            node = self.s.prev[node];
            path.push(node);
        }
        path.reverse();
        path
    }

    /// The cell-directions a path runs through are free for the rest of the net.
    fn mark(&mut self, path: &[usize]) {
        for &node in path {
            self.s.own[0][node] |= COPPER;
            self.s.own_nodes.push(node);
        }
        for w in path.windows(2).filter(|w| w[0] / self.cells == w[1] / self.cells) {
            let dir = usize::from(self.xy(w[0] % self.cells).1 != self.xy(w[1] % self.cells).1);
            for &node in w {
                self.s.own[dir][node] |= MINE;
            }
        }
    }

    fn commit(&mut self, net: &Net, out: &[i64], paths: &[Range<usize>]) {
        for i in 0..self.s.own_nodes.len() {
            let node = self.s.own_nodes[i];
            for d in 0..2 {
                if self.s.own[d][node] & (FREE | MINE) == MINE {
                    self.grid.used[d][node] += if net.fixed_width { net.units * self.grid.mult[node % self.cells] } else { net.units };
                    self.s.own[d][node] |= FREE;                       // charged once
                }
            }
        }
        for c in self.via_cells(net, out, paths) {
            self.grid.via_used[c] += net.via_demand;
            if self.grid.shape.via_units > 0.0 {
                self.block_layers(c);
            }
        }
    }

    /// Cells where the net changes layer, without those of its own pads (a fine-pitch lane's cell does count).
    fn via_cells(&self, net: &Net, out: &[i64], paths: &[Range<usize>]) -> Vec<usize> {
        let pad = |c: usize| (0..net.terms.len() / TERM).any(|k| net.cell(k) == c && net.terms[k * TERM + 3] == 0);
        let mut cells = Vec::new();
        for path in paths {
            for w in out[path.clone()].windows(2) {
                let (a, b) = (w[0] as usize, w[1] as usize);
                if a / self.cells != b / self.cells && !pad(a % self.cells) {
                    cells.push(a % self.cells);
                }
            }
        }
        cells.sort_unstable();
        cells.dedup();
        cells
    }

    /// A via's barrel takes room on the layers the net has no copper on in that cell.
    fn block_layers(&mut self, c: usize) {
        for l in 0..self.grid.shape.layers {
            let node = l * self.cells + c;
            if self.s.own[0][node] & COPPER == 0 {
                self.grid.used[0][node] += self.grid.shape.via_units;
                self.grid.used[1][node] += self.grid.shape.via_units;
            }
        }
    }

    fn finish(&mut self) {
        for node in self.s.own_nodes.drain(..) {
            self.s.own[0][node] = 0;
            self.s.own[1][node] = 0;
        }
        for node in self.s.tree_nodes.drain(..) {
            self.s.tree[node] = false;
        }
    }
}
