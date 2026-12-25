//! The incremental ratsnest of ratsnest.Net: spanning trees of the moved nets and the crossings their edges take part in.
//! The arrays belong to Python; the functions read and write them in place.

const ANGLE: f64 = 1e-9; // ratsnest.EPS
const NANOMETRE: f64 = 1e6; // ratsnest.Q
const SLACK: f64 = 1e-9; // boxes further apart than this hold no crossing, whatever the rounding

pub type Point = [f64; 2];

pub struct Net<'a> {
    pub a: &'a mut [Point],
    pub b: &'a mut [Point],
    pub ia: &'a mut [i64],
    pub ib: &'a mut [i64],
    pub net_of_edge: &'a [i64],
    pub mute: &'a [u8],
    pub wx: &'a [f64],
    pub wy: &'a [f64],
    pub body: &'a [i64],
    pub rank: &'a [i64],
    pub first_pad: &'a [i64],
    pub first_edge: &'a [i64],
    pub still: &'a [u8],
}

type Key = (f64, i64, i64);

impl Net<'_> {
    /// The tree of net `k` over the pads of active bodies; slots without an edge hold NaN and -1.
    pub fn span(&mut self, k: usize, active: Option<&[u8]>) {
        let slots = self.first_edge[k] as usize..self.first_edge[k + 1] as usize;
        if slots.is_empty() {
            return;
        }
        if active.is_some() || self.still[k] == 0 || self.ia[slots.start] < 0 {
            let pads: Vec<usize> =
                (self.first_pad[k] as usize..self.first_pad[k + 1] as usize).filter(|&p| active.map_or(true, |on| on[self.body[p] as usize] != 0)).collect();
            let tree = self.tree(&pads);
            for (n, e) in slots.clone().enumerate() {
                let (i, j) = tree.get(n).map_or((-1, -1), |&(i, j)| (i as i64, j as i64));
                (self.ia[e], self.ib[e]) = (i, j);
            }
        }
        for e in slots {
            (self.a[e], self.b[e]) = (self.at(self.ia[e]), self.at(self.ib[e]));
        }
    }

    fn at(&self, pad: i64) -> Point {
        if pad < 0 { [f64::NAN; 2] } else { [self.wx[pad as usize], self.wy[pad as usize]] }
    }

    /// ratsnest.mst: Prim from the pad of the lowest rank, lengths rounded to the nanometre, equal ones ordered by the ranks of their ends.
    fn tree(&self, pads: &[usize]) -> Vec<(usize, usize)> {
        let Some(&start) = pads.iter().min_by_key(|&&p| self.rank[p]) else { return Vec::new() };
        let mut todo: Vec<(usize, Key, usize)> = pads.iter().filter(|&&p| p != start).map(|&p| (p, (f64::INFINITY, 0, 0), start)).collect();
        let (mut from, mut out) = (start, Vec::with_capacity(todo.len()));
        while !todo.is_empty() {
            let (x, y, r) = (self.wx[from], self.wy[from], self.rank[from]);
            let mut next = 0;
            for n in 0..todo.len() {
                let (p, best, _) = todo[n];
                let s = self.rank[p];
                let key = (((x - self.wx[p]).hypot(y - self.wy[p]) * NANOMETRE).round_ties_even(), r.min(s), r.max(s));
                if key < best {
                    (todo[n].1, todo[n].2) = (key, from);
                }
                if todo[n].1 < todo[next].1 {
                    next = n;
                }
            }
            let (p, _, parent) = todo.remove(next);
            out.push(if self.rank[parent] < self.rank[p] { (parent, p) } else { (p, parent) });
            from = p;
        }
        out
    }

    fn counts(&self, e: usize) -> bool {
        !self.a[e][0].is_nan() && self.mute[e] == 0
    }

    fn edge(&self, e: usize) -> Edge {
        Edge::new(self.a[e], self.b[e], self.net_of_edge[e])
    }

    /// Crossings of the edges in `slots` with every other edge, a pair inside `slots` once.
    pub fn against(&self, slots: &[i64]) -> i64 {
        let mut listed = vec![false; self.a.len()];
        let mine: Vec<Edge> = slots.iter().map(|&s| s as usize).filter(|&s| self.counts(s)).map(|s| {
            listed[s] = true;
            self.edge(s)
        }).collect();
        let Some(all) = mine.iter().map(|e| e.bounds).reduce(|p, q| [p[0].min(q[0]), p[1].min(q[1]), p[2].max(q[2]), p[3].max(q[3])]) else { return 0 };
        let (mut outside, mut inside) = (0, 0);
        for e in (0..self.a.len()).filter(|&e| self.counts(e)) {
            let other = self.edge(e);
            if !meet(&all, &other.bounds, 0.0) {
                continue;
            }
            let hits = mine.iter().filter(|m| m.net != other.net && m.crosses(&other)).count() as i64;
            *(if listed[e] { &mut inside } else { &mut outside }) += hits;
        }
        outside + inside - inside / 2
    }

    /// Every crossing of the ratsnest, each once (ratsnest._self_count).
    pub fn total(&self) -> i64 {
        let mut edges: Vec<Edge> = (0..self.a.len()).filter(|&e| self.counts(e)).map(|e| self.edge(e)).collect();
        edges.sort_by(|p, q| p.bounds[0].total_cmp(&q.bounds[0]));
        let mut n = 0;
        for (k, e) in edges.iter().enumerate() {
            let near = edges[k + 1..].iter().take_while(|o| o.bounds[0] <= e.bounds[2] + SLACK);
            n += near.filter(|o| e.net != o.net && e.crosses(o)).count() as i64;
        }
        n
    }
}

struct Edge {
    from: Point,
    along: Point,
    bounds: [f64; 4],
    net: i64,
}

fn meet(p: &[f64; 4], q: &[f64; 4], slack: f64) -> bool {
    p[0] <= q[2] + slack && q[0] <= p[2] + slack && p[1] <= q[3] + slack && q[1] <= p[3] + slack
}

impl Edge {
    fn new(a: Point, b: Point, net: i64) -> Edge {
        Edge { from: a, along: [b[0] - a[0], b[1] - a[1]], bounds: [a[0].min(b[0]), a[1].min(b[1]), a[0].max(b[0]), a[1].max(b[1])], net }
    }

    /// ratsnest.cross_pairs for one pair: a proper intersection, a touch is none.
    fn crosses(&self, o: &Edge) -> bool {
        if !meet(&self.bounds, &o.bounds, SLACK) {
            return false;
        }
        let ([ax, ay], [bx, by]) = (self.along, o.along);
        let (rx, ry) = (o.from[0] - self.from[0], o.from[1] - self.from[1]);
        let den = ax * by - ay * bx;
        let sign = if den < 0.0 { -1.0 } else { 1.0 };
        let (d, t, u) = (den * sign, (rx * by - ry * bx) * sign, (rx * ay - ry * ax) * sign);
        if !(t > 0.0 && t < d && u > 0.0 && u < d) {
            return false;
        }
        let (la, lb) = (ax.hypot(ay), bx.hypot(by));
        if d <= ANGLE * la * lb {
            return false;
        }
        let (ta, tb) = (1e-7 * d / la.max(1e-12), 1e-7 * d / lb.max(1e-12));
        t > ta && t < d - ta && u > tb && u < d - tb
    }
}
