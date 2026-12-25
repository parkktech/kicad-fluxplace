//! The copper a heavy supply really has, measured on the filled board.  The judge of supplyplan.rs: it shares no code with it and
//! reads no plan, only what the board file holds after the areas were filled (areas with their cut-outs, tracks, pads, vias) and
//! the declared source and load parts.
//!
//! The copper is drawn on cells of 0.1 mm where the supply is small enough (a cell is copper when its centre is; drill holes
//! are taken out).  Two questions are answered:
//!
//!   width     For a set of loads: the narrowest copper between the source and all of them, as the largest flow the cells, the
//!             via barrels and the pads let through, against the width the current of the set needs on each layer (IPC-2221,
//!             the peak case on top of the lasting one).  Asked for every load alone, for all together, for every set the
//!             caller names and, up to three loads, for every set there is.  The copper a set hangs behind counts as ONE
//!             conductor for the sum of its currents, also where its pieces lie apart: that needs more width than the loads
//!             one by one, and nothing on the board says that two pieces do not heat each other.  With more than three
//!             loads a set nobody named is not asked.
//!   sharing   The current in every via barrel when all loads draw at once (potentials on the same cells).  The flow only says
//!             that the barrels could share the current; this says how they do.  A barrel above its limit is not met.
//!
//! "Met" needs both.  The flow reads low, never high: the sixteen directions it knows make a straight cut up to 3 % shorter than
//! it is and every edge of the copper loses about one cell.  A step between two cells counts only where every half cell on its
//! way is copper, so a gap of half a cell is not bridged; a supply too large for such cells gets no verdict.  Parts are never a
//! way through: a pad passes current only to the copper that touches it, the pads of a load are where its current ends.
//!
//! Rows in:  RULE rise plating thickness [smallest gap] | LAYER name oz inner | NET name amps | PEAK net amps secs | SRC net part |
//!           LOAD net part amps|? [its own peak] | SET net part,part | POLY net layer rings (n x y ..).. | SEG net layer x0 y0 x1 y1 width |
//!           VIA net x y diameter drill top bottom | PAD net part key layer drill x y rings (n x y ..)..
//! Rows out: MSET (one per set), MNET (one per supply; `above` = x,y,amps,limit of every barrel above its limit), TIME (per supply and in all; the only rows that differ between runs).
use std::{collections::HashMap, env, fmt::Write as _, fs, time::Instant};

const RHO: f64 = 1.72e-5;       // ohm mm, copper at 20 C
const HOT: f64 = 1.41;          // its resistance at 125 C against 20 C
const HEAT: f64 = 3.45e-3;      // J per mm3 and K
const MM_OZ: f64 = 0.035;
const CELLS: f64 = 400_000.;    // cells of one supply; a larger one is measured on larger cells
const FINEST: f64 = 0.1;
const COARSEST: f64 = 0.25;     // cells are never larger than this, nor than twice the smallest gap of the board's rules: a gap
                                // KiCad leaves in copper of one net is seen from half a cell on, so larger cells give no verdict
const OVER: f64 = 2.;           // a flow is followed up to this many times its current: beyond that it is "at least"
const RELAX: f64 = 1.6;         // over-relaxation of the sweeps that precondition the potentials
const MET: f64 = 0.9995;        // of its current a set has to get (the flow is counted in single precision)
const DUST: f64 = 2e-3;           // an arc with less than this part of the smallest copper arc left counts as full: the flow reads that much low
const INF: f32 = 1e9;
const NIL: u32 = u32::MAX;
/// The sixteen directions of a cell (half of them, the others are their reverse) and the weight of an edge in cell sizes, so
/// that the edges a straight line crosses add up to its length: scaled so that no direction reads longer than it is.
const DIRS: [(i32, i32, usize); 8] = [(1, 0, 0), (0, 1, 0), (1, 1, 1), (1, -1, 1), (2, 1, 2), (2, -1, 2), (1, 2, 2), (1, -2, 2)];
const WEIGHT: [f64; 3] = [0.228831, 0.112288, 0.086677];
const VIA: u8 = 250;
const JOIN: u8 = 251;
const FEED: u8 = 252;
const DRAW: u8 = 253;
const BACK: u8 = 255;

type P = [f64; 2];
struct Layer { name: String, oz: f64, inner: bool }
enum Shape { Poly(Vec<Vec<P>>), Seg(P, P, f64) }
struct Pad { part: String, key: String, layer: usize, drill: f64, at: P, rings: Vec<Vec<P>> }
struct Via { at: P, dia: f64, drill: f64, top: usize, bot: usize }
#[derive(Default)]
struct Net { name: String, amps: f64, peak: (f64, f64), copper: Vec<(usize, Shape)>, pads: Vec<Pad>, vias: Vec<Via>, src: Vec<String>,
             loads: Vec<(String, Option<f64>, Option<f64>)>, sets: Vec<Vec<String>> }
struct Input { rise: f64, plate: f64, thick: f64, gap: f64, layers: Vec<Layer>, nets: Vec<Net> }

fn rings(w: &[&str]) -> Vec<Vec<P>> {
    let (mut out, mut k) = (vec![], 0);
    while k < w.len() {
        let n: usize = w[k].parse().unwrap_or(0);
        out.push((0..n).map(|i| [num(w[k + 1 + 2 * i]), num(w[k + 2 + 2 * i])]).collect());
        k += 1 + 2 * n;
    }
    out
}
fn num(s: &str) -> f64 { s.parse().unwrap_or(0.) }

fn parse(text: &str) -> Input {
    let mut q = Input { rise: 10., plate: 0.02, thick: 1.6, gap: 0.2, layers: vec![], nets: vec![] };
    let mut id: HashMap<String, usize> = HashMap::new();
    for line in text.lines() {
        let w: Vec<&str> = line.split_whitespace().collect();
        if w.is_empty() { continue }
        match w[0] {
            "RULE" => { q.rise = num(w[1]); q.plate = num(w[2]); q.thick = num(w[3]); if w.len() > 4 { q.gap = num(w[4]) } }
            "LAYER" => q.layers.push(Layer { name: w[1].into(), oz: num(w[2]), inner: w[3] == "1" }),
            "NET" => { id.insert(w[1].into(), q.nets.len()); q.nets.push(Net { name: w[1].into(), amps: num(w[2]), ..Default::default() }) }
            _ => {}
        }
    }
    let layer = |s: &str| q.layers.iter().position(|l| l.name == s);
    let mut nets = std::mem::take(&mut q.nets);
    for line in text.lines() {
        let w: Vec<&str> = line.split_whitespace().collect();
        let Some(n) = w.get(1).and_then(|s| id.get(*s)).map(|&i| &mut nets[i]) else { continue };
        match w[0] {
            "PEAK" => n.peak = (num(w[2]), num(w[3])),
            "SRC" => n.src.push(w[2].into()),
            "LOAD" => n.loads.push((w[2].into(), w[3].parse().ok(), w.get(4).and_then(|p| p.parse().ok()))),
            "SET" => n.sets.push(w[2].split(',').map(String::from).collect()),
            "POLY" => if let Some(l) = layer(w[2]) { n.copper.push((l, Shape::Poly(rings(&w[3..])))) },
            "SEG" => if let Some(l) = layer(w[2]) { n.copper.push((l, Shape::Seg([num(w[3]), num(w[4])], [num(w[5]), num(w[6])], num(w[7])))) },
            "VIA" => if let (Some(a), Some(b)) = (layer(w[6]), layer(w[7])) {
                n.vias.push(Via { at: [num(w[2]), num(w[3])], dia: num(w[4]), drill: num(w[5]), top: a.min(b), bot: a.max(b) })
            },
            "PAD" => if let Some(l) = layer(w[4]) {
                n.pads.push(Pad { part: w[2].into(), key: w[3].into(), layer: l, drill: num(w[5]), at: [num(w[6]), num(w[7])], rings: rings(&w[8..]) })
            },
            _ => {}
        }
    }
    q.nets = nets;
    q
}

// ---- what a current needs (IPC-2221) ----

fn factor(inner: bool) -> f64 { if inner { 0.024 } else { 0.048 } }
fn width(a: f64, oz: f64, inner: bool, rise: f64) -> f64 {
    if a <= 0. { return 0. }
    (a / (factor(inner) * rise.powf(0.44))).powf(1. / 0.725) / (1.378 * oz) * 0.0254
}
fn rise_of(a: f64, w: f64, oz: f64, inner: bool) -> f64 { (a / (factor(inner) * (w / 0.0254 * 1.378 * oz).powf(0.725))).powf(1. / 0.44) }
/// The rise a width takes in a case: what the lasting current warms it, and on top what the peak adds in its time with no heat
/// leaving; never more than the peak would warm it if it lasted.
fn heat(c: &Case, w: f64, oz: f64, inner: bool) -> f64 {
    if w <= 0. { return 999.9 }
    let last = rise_of(c.a, w, oz, inner);
    let top = if c.p <= c.a { last } else if c.s <= 0. { rise_of(c.p, w, oz, inner) }
              else { rise_of(c.p, w, oz, inner).min(last + HOT * RHO * (c.p * c.p - c.a * c.a) * c.s / HEAT / (w * oz * MM_OZ).powi(2)) };
    top.min(999.9)
}
/// The smallest of `lo..hi` that fits, where everything above the smallest does.
fn least(mut lo: f64, mut hi: f64, fits: impl Fn(f64) -> bool) -> f64 {
    for _ in 0..60 {
        let m = (lo + hi) / 2.;
        if fits(m) { hi = m } else { lo = m }
    }
    hi
}
/// Width for a current that lasts with a peak of some seconds on top.  The copper is already as warm as the lasting current
/// makes it at this width; the peak adds what its extra loss heats in that time with nothing cooling it.  Never more than the
/// width the peak would need if it lasted.
fn need(a: f64, peak: (f64, f64), oz: f64, inner: bool, rise: f64) -> f64 {
    let w = width(a, oz, inner, rise);
    if peak.0 <= a { return w }
    let lasts = width(peak.0, oz, inner, rise);
    if peak.1 <= 0. { return lasts }
    let extra = HOT * RHO * (peak.0 * peak.0 - a * a) * peak.1 / HEAT;
    let fits = |w: f64| rise_of(a, w, oz, inner) + extra / (w * oz * MM_OZ).powi(2) <= rise;
    if fits(lasts) { least(w, lasts, fits) } else { lasts }
}
fn barrel(drill: f64, plate: f64) -> f64 { std::f64::consts::PI / 4. * ((drill + 2. * plate).powi(2) - drill * drill) }
fn via_limit(drill: f64, plate: f64, rise: f64) -> f64 { 0.024 * rise.powf(0.44) * (barrel(drill, plate) / (0.0254 * 0.0254)).powf(0.725) }
/// What one barrel may carry, counted in the current of the case (`c.unit`), by the same two rules as a width.
fn via_cap(drill: f64, plate: f64, rise: f64, c: &Case) -> f64 {
    let limit = via_limit(drill, plate, rise);
    let (last, top) = (c.a / c.unit, c.a.max(c.p) / c.unit);          // of one ampere counted: what lasts, and the peak
    if c.p <= c.a { return limit / last }
    let lasts = limit / top;
    if c.s <= 0. { return lasts }
    let section = barrel(drill, plate);
    let fits = |i: f64| rise * (i * last / limit).powf(1. / 0.44) + HOT * RHO * i * i * (top * top - last * last) * c.s / (HEAT * section * section) <= rise;
    let most = if last > 0. { limit / last } else { 1e3 * limit };
    -least(-most, -lasts, |m| fits(-m))
}

/// One question: the lasting current, the peak with its time, and the current the flow is counted in.
struct Case { a: f64, p: f64, s: f64, unit: f64 }

// ---- the copper on cells ----

struct Grid { h: f64, x0: f64, y0: f64, nx: usize, ny: usize }
impl Grid {
    fn at(&self, i: usize, j: usize) -> P { [self.x0 + (i as f64 + 0.5) * self.h, self.y0 + (j as f64 + 0.5) * self.h] }
    /// Cells whose centre lies in the box, as index ranges.
    fn span(&self, lo: P, hi: P) -> (usize, usize, usize, usize) {
        let f = |v: f64, o: f64, n: usize| (((v - o) / self.h - 0.5).ceil().max(0.) as usize).min(n);
        let g = |v: f64, o: f64, n: usize| (((v - o) / self.h - 0.5).floor() + 1.).clamp(0., n as f64) as usize;
        (f(lo[0], self.x0, self.nx), g(hi[0], self.x0, self.nx), f(lo[1], self.y0, self.ny), g(hi[1], self.y0, self.ny))
    }
}
fn inside(rings: &[Vec<P>], p: P) -> bool {
    let mut odd = false;
    for r in rings {
        for k in 0..r.len() {
            let (a, b) = (r[k], r[(k + 1) % r.len()]);
            if (a[1] <= p[1]) != (b[1] <= p[1]) && a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]) > p[0] { odd = !odd }
        }
    }
    odd
}
fn off(a: P, b: P, p: P) -> f64 {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let t = if dx == 0. && dy == 0. { 0. } else { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)).clamp(0., 1.) };
    ((p[0] - a[0] - t * dx).powi(2) + (p[1] - a[1] - t * dy).powi(2)).sqrt()
}
fn bbox(rings: &[Vec<P>]) -> (P, P) {
    let (mut lo, mut hi) = ([f64::MAX; 2], [f64::MIN; 2]);
    for p in rings.iter().flatten() {
        for k in 0..2 { lo[k] = lo[k].min(p[k]); hi[k] = hi[k].max(p[k]) }
    }
    (lo, hi)
}
/// Every cell of the box whose centre `hit` holds is set to `value`.
fn paint(g: &Grid, on: &mut [bool], lo: P, hi: P, value: bool, hit: impl Fn(P) -> bool) {
    let (i0, i1, j0, j1) = g.span(lo, hi);
    for j in j0..j1 {
        for i in i0..i1 {
            if hit(g.at(i, j)) { on[j * g.nx + i] = value }
        }
    }
}
/// The cells of an area with its cut-outs: along each row of centres, between the crossings of its outline, odd to even.
fn fill(g: &Grid, on: &mut [bool], rings: &[Vec<P>]) {
    let (lo, hi) = bbox(rings);
    let (_, _, j0, j1) = g.span(lo, hi);
    let mut xs: Vec<f64> = vec![];
    for j in j0..j1 {
        let y = g.at(0, j)[1];
        xs.clear();
        for r in rings {
            for k in 0..r.len() {
                let (a, b) = (r[k], r[(k + 1) % r.len()]);
                if (a[1] <= y) != (b[1] <= y) { xs.push(a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])) }
            }
        }
        xs.sort_by(f64::total_cmp);
        for pair in xs.chunks_exact(2) {
            let (i0, i1, _, _) = g.span([pair[0], y], [pair[1], y]);
            for i in i0..i1 { on[j * g.nx + i] = true }
        }
    }
}
fn disc(at: P, r: f64) -> (P, P) { ([at[0] - r, at[1] - r], [at[0] + r, at[1] + r]) }

/// `id`: the cell at each place of a layer.  `on`: the copper at every half step of the cells (a cell's centre is an even place,
/// the middle of every step to a neighbour an odd one): a step is taken only where its middle is copper too, so a gap of half a
/// cell is still seen.
struct Cells { id: Vec<Vec<u32>>, pos: Vec<(u8, u32, u32)>, on: Vec<Vec<bool>> }
impl Cells {
    fn get(&self, g: &Grid, l: usize, i: i64, j: i64) -> u32 {
        if self.id[l].is_empty() || i < 0 || j < 0 || i >= g.nx as i64 || j >= g.ny as i64 { NIL } else { self.id[l][j as usize * g.nx + i as usize] }
    }
    /// The cells of a layer in a box whose centre `hit` holds.
    /// Whether the place `(di, dj)` half steps from the centre of a cell is copper.
    fn half(&self, g: &Grid, l: usize, i: u32, j: u32, di: i32, dj: i32) -> bool {
        let (x, y) = (2 * i as i64 + di as i64, 2 * j as i64 + dj as i64);
        x >= 0 && y >= 0 && x < 2 * g.nx as i64 && y < 2 * g.ny as i64 && self.on[l][y as usize * 2 * g.nx + x as usize]
    }
    fn within(&self, g: &Grid, l: usize, lo: P, hi: P, hit: impl Fn(P) -> bool) -> Vec<u32> {
        let (i0, i1, j0, j1) = g.span(lo, hi);
        let mut out = vec![];
        if self.id[l].is_empty() { return out }
        for j in j0..j1 {
            for i in i0..i1 {
                let c = self.id[l][j * g.nx + i];
                if c != NIL && hit(g.at(i, j)) { out.push(c) }
            }
        }
        out
    }
}
/// The cells a barrel joins on a layer: those of its land and no more, so that the lands of two barrels stay two places
/// (one place for a whole field would share its current evenly, whatever the copper).  A land that holds no cell centre
/// joins the one cell nearest to its hole.
fn land(grid: &Grid, c: &Cells, v: &Via, l: usize) -> Vec<u32> {
    let far = |cell: u32| { let (_, i, j) = c.pos[cell as usize]; off(v.at, v.at, grid.at(i as usize, j as usize)) };
    let within = |r: f64| { let (lo, hi) = disc(v.at, r); c.within(grid, l, lo, hi, |p| off(v.at, v.at, p) <= r) };
    let own = within(v.dia / 2.);
    if !own.is_empty() { return own }
    let mut near = within(v.drill / 2. + 1.5 * grid.h);
    near.sort_by(|&a, &b| far(a).total_cmp(&far(b)).then(a.cmp(&b)));
    near.truncate(1);
    near
}

/// The sheet of a layer, made when the first copper lands on it.
fn sheet(on: &mut [Vec<bool>], l: usize, size: usize) -> &mut [bool] {
    if on[l].is_empty() { on[l] = vec![false; size] }
    &mut on[l]
}
fn raster(q: &Input, n: &Net, cells: &Grid) -> Cells {
    let g = &Grid { h: cells.h / 2., x0: cells.x0 + cells.h / 4., y0: cells.y0 + cells.h / 4., nx: 2 * cells.nx, ny: 2 * cells.ny };
    let mut on: Vec<Vec<bool>> = vec![vec![]; q.layers.len()];
    let size = g.nx * g.ny;
    for (l, s) in &n.copper {
        let m = sheet(&mut on, *l, size);
        match s {
            Shape::Poly(r) => fill(g, m, r),
            Shape::Seg(a, b, w) => paint(g, m, [a[0].min(b[0]) - w, a[1].min(b[1]) - w], [a[0].max(b[0]) + w, a[1].max(b[1]) + w], true, |p| off(*a, *b, p) <= w / 2.),
        }
    }
    for p in &n.pads { fill(g, sheet(&mut on, p.layer, size), &p.rings) }
    for (r, copper) in [(0.5, true), (0., false)] {                 // the lands first, then the holes out of everything
        for v in &n.vias {
            let reach = if copper { v.dia * r } else { v.drill / 2. };
            let (lo, hi) = disc(v.at, reach);
            for l in v.top..=v.bot { paint(g, sheet(&mut on, l, size), lo, hi, copper, |p| off(v.at, v.at, p) < reach) }
        }
    }
    for p in n.pads.iter().filter(|p| p.drill > 0.) {
        let (lo, hi) = disc(p.at, p.drill / 2.);
        paint(g, sheet(&mut on, p.layer, size), lo, hi, false, |c| off(p.at, p.at, c) < p.drill / 2.);
    }
    let mut c = Cells { id: vec![vec![]; on.len()], pos: vec![], on };
    for l in 0..c.on.len() {
        if c.on[l].is_empty() { continue }
        c.id[l] = vec![NIL; cells.nx * cells.ny];
        for j in 0..cells.ny {
            for i in 0..cells.nx {
                if c.on[l][2 * j * g.nx + 2 * i] {
                    c.id[l][j * cells.nx + i] = c.pos.len() as u32;
                    c.pos.push((l as u8, i as u32, j as u32));
                }
            }
        }
    }
    c
}

fn extent(n: &Net) -> Option<(P, P, f64)> {
    let (mut lo, mut hi, mut area) = ([f64::MAX; 2], [f64::MIN; 2], 0.);
    let mut add = |a: P, b: P| for k in 0..2 { lo[k] = lo[k].min(a[k]); hi[k] = hi[k].max(b[k]) };
    let ring = |r: &Vec<P>| (0..r.len()).map(|k| r[k][0] * r[(k + 1) % r.len()][1] - r[(k + 1) % r.len()][0] * r[k][1]).sum::<f64>().abs() / 2.;
    for (_, s) in &n.copper {
        match s {
            Shape::Poly(r) => { let (a, b) = bbox(r); add(a, b); area += r.iter().take(1).map(ring).sum::<f64>() - r.iter().skip(1).map(ring).sum::<f64>() }
            Shape::Seg(a, b, w) => { add([a[0].min(b[0]) - w, a[1].min(b[1]) - w], [a[0].max(b[0]) + w, a[1].max(b[1]) + w]); area += off(*a, *a, *b) * w }
        }
    }
    for p in &n.pads { let (a, b) = bbox(&p.rings); add(a, b); area += p.rings.iter().take(1).map(ring).sum::<f64>() }
    for v in &n.vias { let (a, b) = disc(v.at, v.dia); add(a, b) }
    (lo[0] < hi[0]).then_some((lo, hi, area))
}

// ---- the cells as a graph ----

#[derive(Default, Clone)]
struct Graph { head: Vec<u32>, next: Vec<u32>, to: Vec<u32>, cap: Vec<f32>, kind: Vec<u8>, eps: f32 }
impl Graph {
    fn node(&mut self) -> u32 { self.head.push(NIL); self.head.len() as u32 - 1 }
    fn half(&mut self, u: u32, v: u32, kind: u8) {
        self.next.push(self.head[u as usize]);
        self.head[u as usize] = self.to.len() as u32;
        self.to.push(v);
        self.cap.push(0.);
        self.kind.push(kind);
    }
    /// An arc and its reverse (index ^ 1): both ways for copper, one way for what only feeds or only draws.
    fn arc(&mut self, u: u32, v: u32, kind: u8, both: bool) -> u32 {
        self.half(u, v, kind);
        self.half(v, u, if both { kind } else { BACK });
        self.to.len() as u32 - 2
    }
    fn tail(&self, a: usize) -> usize { self.to[a ^ 1] as usize }
}
#[derive(Clone)]
struct Barrel { arc: u32, drill: f64, at: P }
#[derive(Clone)]
struct Model { g: Graph, s: u32, t: u32, feed: u32, draw: Vec<u32>, load: Vec<u32>, barrels: Vec<Barrel>, known: Vec<usize> }

fn copper_arcs(g: &mut Graph, grid: &Grid, c: &Cells) {
    for (u, &(l, i, j)) in c.pos.iter().enumerate() {
        for &(dx, dy, class) in &DIRS {
            let v = c.get(grid, l as usize, i as i64 + dx as i64, j as i64 + dy as i64);
            if v != NIL && open(grid, c, (l as usize, i, j), (dx, dy), class) { g.arc(u as u32, v, class as u8 * 32 + l, true); }
        }
    }
}
/// Whether a step is copper all the way.  Its middle has to be, and for a step longer than to the next cell one of the two
/// ways round by shorter steps, with their middles: every half cell on the way is looked at, from any side a gap may cross.
fn open(grid: &Grid, c: &Cells, (l, i, j): (usize, u32, u32), (dx, dy): (i32, i32), class: usize) -> bool {
    let cell = |a: i32, b: i32| c.get(grid, l, i as i64 + a as i64, j as i64 + b as i64) != NIL;
    let half = |a: i32, b: i32| c.half(grid, l, i, j, a, b);
    let s = dy / 2;
    half(dx, dy) && match class {
        0 => true,
        1 => (cell(dx, 0) && half(dx, 0) && half(2 * dx, dy)) || (cell(0, dy) && half(0, dy) && half(dx, 2 * dy)),
        _ if dx == 2 => cell(1, 0) && cell(1, dy) && half(1, 0) && half(3, dy) && half(1, dy) && half(3, 2 * dy),
        _ => cell(0, s) && cell(1, s) && half(0, s) && half(1, 3 * s) && half(1, s) && half(2, 3 * s),
    }
}
/// A node per barrel and layer, joined to the copper round its hole, with the barrel between each two layers.
fn via_arcs(m: &mut Model, grid: &Grid, c: &Cells, n: &Net) {
    for v in &n.vias {
        let mut last = NIL;
        for l in v.top..=v.bot {
            let b = m.g.node();
            for cell in land(grid, c, v, l) { m.g.arc(b, cell, JOIN, true); }
            if last != NIL {
                let arc = m.g.arc(last, b, VIA, true);
                m.barrels.push(Barrel { arc, drill: v.drill, at: v.at });
            }
            last = b;
        }
    }
}
/// The source parts feed their pads, the load parts draw at theirs; a pin in a plated hole joins the layers it passes.
fn pad_arcs(m: &mut Model, grid: &Grid, c: &Cells, n: &Net) {
    let join = m.g.node();
    m.feed = m.g.arc(m.s, join, FEED, false);
    m.known = (0..n.loads.len()).filter(|&k| n.loads[k].1.is_some()).collect();
    m.load = m.known.iter().map(|_| m.g.node()).collect();
    m.draw = m.load.clone().iter().map(|&p| m.g.arc(p, m.t, DRAW, false)).collect();
    let mut pins: HashMap<&str, u32> = HashMap::new();
    for p in &n.pads {
        let (lo, hi) = bbox(&p.rings);
        let cells = c.within(grid, p.layer, lo, hi, |x| inside(&p.rings, x));
        let pin = (p.drill > 0.).then(|| *pins.entry(p.key.as_str()).or_insert_with(|| m.g.node()));
        if let Some(pin) = pin { for &x in &cells { m.g.arc(pin, x, JOIN, true); } }
        let ends: Vec<u32> = pin.map_or(cells, |pin| vec![pin]);
        if n.src.contains(&p.part) { for &x in &ends { m.g.arc(join, x, JOIN, false); } }
        if let Some(k) = m.known.iter().position(|&k| n.loads[k].0 == p.part) { for &x in &ends { m.g.arc(x, m.load[k], JOIN, false); } }
    }
}
fn model(grid: &Grid, c: &Cells, n: &Net) -> Model {
    let mut g = Graph::default();
    for _ in 0..c.pos.len() { g.node(); }
    copper_arcs(&mut g, grid, c);
    let (s, t) = (g.node(), g.node());
    let mut m = Model { g, s, t, feed: 0, draw: vec![], load: vec![], barrels: vec![], known: vec![] };
    via_arcs(&mut m, grid, c, n);
    pad_arcs(&mut m, grid, c, n);
    m
}

// ---- width: the largest flow ----

/// Steps of every node to the sink through arcs that still take flow (`far` = none), walked back from the sink.
fn steps(g: &Graph, t: usize, label: &mut [u32], queue: &mut Vec<u32>) {
    let far = g.head.len() as u32;
    label.fill(far);
    queue.clear();
    queue.push(t as u32);
    label[t] = 0;
    let mut k = 0;
    while k < queue.len() {
        let v = queue[k] as usize;
        k += 1;
        let mut a = g.head[v];
        while a != NIL {
            let u = g.to[a as usize] as usize;
            if g.cap[a as usize ^ 1] > g.eps && label[u] == far { label[u] = label[v] + 1; queue.push(u as u32) }
            a = g.next[a as usize];
        }
    }
}
/// The largest flow from `s` to `t` by pushing excess downhill and lifting what is stuck.  Only its amount and the side of the
/// sink are wanted, so excess that cannot reach the sink stays where it is.  -> (amount, steps to the sink of every node).
fn flow(g: &mut Graph, s: usize, t: usize) -> (f64, Vec<u32>) {
    let far = g.head.len() as u32;
    let (mut label, mut excess, mut it) = (vec![0u32; g.head.len()], vec![0f64; g.head.len()], g.head.clone());
    let (mut queue, mut waits, mut order) = (std::collections::VecDeque::new(), vec![false; g.head.len()], vec![]);
    steps(g, t, &mut label, &mut order);
    label[s] = far;
    excess[s] = f64::MAX;
    queue.push_back(s);
    let mut lifted = 0;
    while let Some(u) = queue.pop_front() {
        waits[u] = false;
        while excess[u] > 1e-12 && (label[u] < far || u == s) {
            let a = it[u] as usize;
            if it[u] == NIL {
                if u == s { break }
                lifted += 1;
                label[u] = far;
                let mut b = g.head[u];
                while b != NIL {
                    if g.cap[b as usize] > g.eps { label[u] = label[u].min(label[g.to[b as usize] as usize] + 1) }
                    b = g.next[b as usize];
                }
                it[u] = g.head[u];
                continue;
            }
            let v = g.to[a] as usize;
            if g.cap[a] > g.eps && (u == s || label[u] == label[v] + 1) && label[v] < far {
                let f = excess[u].min(g.cap[a] as f64);
                g.cap[a] -= f as f32;
                g.cap[a ^ 1] += f as f32;
                excess[u] -= f;
                excess[v] += f;
                if v != s && v != t && !waits[v] { waits[v] = true; queue.push_back(v) }
            } else {
                it[u] = g.next[a];
            }
        }
        if lifted >= g.head.len() {
            lifted = 0;
            steps(g, t, &mut label, &mut order);
            label[s] = far;
            it.copy_from_slice(&g.head);
        }
    }
    steps(g, t, &mut label, &mut order);
    (excess[t], label)
}

struct Found { loads: Vec<usize>, amps: f64, need: f64, reached: f64, rise: f64, carried: f64, more: bool, at: P, layer: String, vias: usize }

fn case_of(n: &Net, set: &[usize]) -> Case {
    let sum: f64 = set.iter().map(|&k| n.loads[k].1.unwrap_or(0.)).sum();
    let a = if n.amps > 0. { sum.min(n.amps) } else { sum };
    let p = peak_of(n, set);
    Case { a, p, s: n.peak.1, unit: if a > 0. { a } else { p } }
}
/// The peak a set of loads can draw: the whole peak of the supply, since a fault can sit at one load.  Less only where every
/// load of the set declares its own.
fn peak_of(n: &Net, set: &[usize]) -> f64 {
    let own: Option<f64> = set.iter().map(|&k| n.loads[k].2).sum();
    match own { Some(p) if n.peak.0 > 0. => p.min(n.peak.0), Some(p) => p, None => n.peak.0 }
}
/// The amperes a millimetre of each layer lets through in this case.
fn per_mm(q: &Input, c: &Case) -> Vec<f64> {
    q.layers.iter().map(|l| { let w = need(c.a, (c.p, c.s), l.oz, l.inner, q.rise); if w > 0. { c.unit / w } else { 0. } }).collect()
}
/// The layer widths are told in: the heaviest inner one, the heaviest of all without one.
fn told(q: &Input) -> usize {
    let best = |inner: bool| (0..q.layers.len()).filter(|&l| q.layers[l].inner == inner).max_by(|&a, &b| q.layers[a].oz.total_cmp(&q.layers[b].oz).then(b.cmp(&a)));
    best(true).or(best(false)).unwrap_or(0)
}
/// The capacities of one question: how much reaches the loads of the set, whichever of them.  That each load gets its own is
/// asked with the load alone and with every smaller set.
fn charge(q: &Input, m: &mut Model, h: f64, c: &Case, set: &[usize]) -> Vec<f64> {
    let j = per_mm(q, c);
    m.g.eps = (DUST * h * WEIGHT[2] * j.iter().copied().filter(|&x| x > 0.).fold(f64::MAX, f64::min)) as f32;
    for a in 0..m.g.to.len() {
        m.g.cap[a] = match m.g.kind[a] {
            k if k < 96 => (h * WEIGHT[k as usize / 32] * j[k as usize % 32]) as f32,
            JOIN => INF,
            _ => 0.,
        };
    }
    for b in &m.barrels {
        let cap = via_cap(b.drill, q.plate, q.rise, c) as f32;
        m.g.cap[b.arc as usize] = cap;
        m.g.cap[b.arc as usize ^ 1] = cap;
    }
    m.g.cap[m.feed as usize] = (OVER * c.unit) as f32;
    for (k, &a) in m.draw.iter().enumerate() {
        if set.contains(&m.known[k]) { m.g.cap[a as usize] = INF }
    }
    j
}
/// Where the flow stopped: the copper and the barrels between what still reaches the loads and the rest.
fn cut(q: &Input, m: &Model, grid: &Grid, c: &Cells, steps: &[u32], j: &[f64], f: &mut Found) {
    let far = m.g.head.len() as u32;
    let (mut sum, mut at, mut by) = (0., [0.; 2], vec![0.; q.layers.len()]);
    for a in 0..m.g.to.len() {
        let (u, v, k) = (m.g.tail(a), m.g.to[a] as usize, m.g.kind[a]);
        if steps[u] < far || steps[v] == far || k >= 96 { continue }
        let (pu, pv) = (c.pos[u], c.pos[v]);
        let w = WEIGHT[k as usize / 32] * j[k as usize % 32];
        let mid = [(grid.at(pu.1 as usize, pu.2 as usize)[0] + grid.at(pv.1 as usize, pv.2 as usize)[0]) / 2., (grid.at(pu.1 as usize, pu.2 as usize)[1] + grid.at(pv.1 as usize, pv.2 as usize)[1]) / 2.];
        sum += w;
        at = [at[0] + w * mid[0], at[1] + w * mid[1]];
        by[k as usize % 32] += w;
    }
    let cut_vias: Vec<&Barrel> = m.barrels.iter().filter(|b| (steps[m.g.tail(b.arc as usize)] < far) != (steps[m.g.to[b.arc as usize] as usize] < far)).collect();
    f.vias = cut_vias.len();
    if sum > 0. {
        f.at = [at[0] / sum, at[1] / sum];
        f.layer = q.layers[(0..by.len()).max_by(|&a, &b| by[a].total_cmp(&by[b]).then(b.cmp(&a))).unwrap_or(0)].name.clone();
    } else if let Some(b) = cut_vias.first() {
        f.at = b.at;
        f.layer = "vias".into();
    }
}
fn ask(q: &Input, n: &Net, m: &mut Model, grid: &Grid, c: &Cells, set: &[usize]) -> Found {
    let case = case_of(n, set);
    if case.unit <= 0. { return Found { loads: set.to_vec(), amps: 0., need: 0., reached: 0., rise: 0., carried: 0., more: false, at: [0.; 2], layer: "-".into(), vias: 0 } }
    let j = charge(q, m, grid.h, &case, set);
    let (got, steps) = flow(&mut m.g, m.s as usize, m.t as usize);
    let l = told(q);
    let more = got >= OVER * case.unit * 0.999;
    let mut f = Found { loads: set.to_vec(), amps: case.unit, need: if j[l] > 0. { case.unit / j[l] } else { 0. }, reached: if j[l] > 0. { got / j[l] } else { 0. },
                        rise: if j[l] > 0. { heat(&case, got / j[l], q.layers[l].oz, q.layers[l].inner) } else { 0. }, carried: got.min(case.unit), more, at: [0.; 2], layer: "-".into(), vias: 0 };
    if !more { cut(q, m, grid, c, &steps, &j, &mut f) }
    f
}
/// Every load alone, all together, the sets the caller names, and every set there is while the loads are few.
fn sets(n: &Net, known: &[usize]) -> Vec<Vec<usize>> {
    let mut out: Vec<Vec<usize>> = known.iter().map(|&k| vec![k]).collect();
    let mut add = |s: Vec<usize>| if !s.is_empty() && !out.contains(&s) { out.push(s) };
    add(known.to_vec());
    for s in &n.sets { add(known.iter().copied().filter(|&k| s.contains(&n.loads[k].0)).collect()) }
    if known.len() <= 3 {
        for bits in 1..(1usize << known.len()) { add((0..known.len()).filter(|k| bits >> k & 1 == 1).map(|k| known[k]).collect()) }
    }
    out
}

// ---- sharing: potentials ----

fn root(up: &mut [u32], mut x: u32) -> u32 {
    while up[x as usize] != x { up[x as usize] = up[up[x as usize] as usize]; x = up[x as usize] }
    x
}
/// The conductances of every node but the source, row by row: the neighbours before the node, then those after it
/// (`mid` parts them); `diag` is the sum of all that end at the node, those to the source too.
struct Rows { start: Vec<usize>, mid: Vec<usize>, to: Vec<(u32, f64)>, diag: Vec<f64> }

fn rows_of(n: usize, edges: &[(u32, u32, f64)]) -> Rows {
    let (mut diag, mut start) = (vec![0.; n], vec![0usize; n + 1]);
    let inner = |e: &&(u32, u32, f64)| (e.0 as usize) < n && (e.1 as usize) < n;
    for &(u, v, g) in edges { for k in [u, v] { if (k as usize) < n { diag[k as usize] += g } } }
    for &(u, v, _) in edges.iter().filter(inner) { start[u as usize + 1] += 1; start[v as usize + 1] += 1 }
    for k in 0..n { start[k + 1] += start[k] }
    let (mut at, mut to) = (start.clone(), vec![(0u32, 0f64); start[n]]);
    for &(u, v, g) in edges.iter().filter(inner) { for (a, b) in [(u, v), (v, u)] { to[at[a as usize]] = (b, g); at[a as usize] += 1 } }
    let mut mid = vec![0; n];
    for k in 0..n {
        to[start[k]..start[k + 1]].sort_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)));
        mid[k] = start[k] + to[start[k]..start[k + 1]].iter().filter(|t| (t.0 as usize) < k).count();
    }
    Rows { start, mid, to, diag }
}

impl Rows {
    fn apply(&self, x: &[f64], y: &mut [f64]) {
        for k in 0..self.diag.len() { y[k] = self.diag[k] * x[k] - self.to[self.start[k]..self.start[k + 1]].iter().map(|&(j, g)| g * x[j as usize]).sum::<f64>() }
    }
    /// One sweep down the nodes and one back up (symmetric over-relaxation): with it the search needs a tenth of the rounds
    /// that scaling by the diagonal alone takes on a plane of copper.
    fn smooth(&self, r: &[f64], z: &mut [f64]) {
        let n = self.diag.len();
        for k in 0..n {
            let before: f64 = self.to[self.start[k]..self.mid[k]].iter().map(|&(j, g)| g * z[j as usize]).sum();
            z[k] = (r[k] + RELAX * before) / self.diag[k];
        }
        for k in (0..n).rev() {
            let after: f64 = self.to[self.mid[k]..self.start[k + 1]].iter().map(|&(j, g)| g * z[j as usize]).sum();
            z[k] = RELAX * (2. - RELAX) * z[k] + RELAX * after / self.diag[k];
        }
    }
}

/// Potentials of a net of conductances with currents drawn at some nodes; node `n` is the source and stays at zero.
fn potentials(n: usize, edges: &[(u32, u32, f64)], draw: &[f64]) -> Vec<f64> {
    let a = rows_of(n, edges);
    let dot = |a: &[f64], b: &[f64]| a.iter().zip(b).map(|(x, y)| x * y).sum::<f64>();
    let (mut x, mut r, mut ap, mut z) = (vec![0.; n + 1], draw.iter().map(|d| -d).collect::<Vec<f64>>(), vec![0.; n], vec![0.; n]);
    a.smooth(&r, &mut z);
    let (mut p, mut rz) = (z.clone(), dot(&r, &z));
    let stop = 1e-6 * dot(&r, &r).sqrt();
    for round in 0..40_000 {
        if dot(&r, &r).sqrt() <= stop { if trace() { eprintln!("  potentials: {round} rounds, {n} nodes") }; break }
        a.apply(&p, &mut ap);
        let alpha = rz / dot(&p, &ap);
        for k in 0..n { x[k] += alpha * p[k]; r[k] -= alpha * ap[k] }
        a.smooth(&r, &mut z);
        let next = dot(&r, &z);
        for k in 0..n { p[k] = z[k] + next / rz * p[k] }
        rz = next;
    }
    x
}
struct Shared { most: f64, limit: f64, over: usize, at: P, above: Vec<(P, f64, f64)> }
/// The barrel currents with every load drawing: ideal joints become one node, copper conducts cell to cell along the two axes.
fn sharing(q: &Input, n: &Net, m: &Model, case: &Case) -> Shared {
    let g = &m.g;
    let mut up: Vec<u32> = (0..g.head.len() as u32).collect();
    for a in (0..g.to.len()).step_by(2) {
        if g.kind[a] == JOIN { let (x, y) = (root(&mut up, g.to[a]), root(&mut up, g.to[a ^ 1])); up[x as usize] = y }
    }
    let join = root(&mut up, g.to[m.feed as usize]);
    let sheet: Vec<f64> = q.layers.iter().map(|l| l.oz * MM_OZ / RHO).collect();
    let step = q.thick / (q.layers.len().max(2) - 1) as f64;
    let mut edges: Vec<(u32, u32, f64)> = vec![];
    for a in (0..g.to.len()).step_by(2) {
        let (u, v) = (root(&mut up, g.to[a ^ 1]), root(&mut up, g.to[a]));
        if u != v && g.kind[a] < 32 { edges.push((u, v, sheet[g.kind[a] as usize])) }
    }
    let first = edges.len();
    for b in &m.barrels {
        let (u, v) = (root(&mut up, g.to[b.arc as usize ^ 1]), root(&mut up, g.to[b.arc as usize]));
        edges.push((u, v, barrel(b.drill, q.plate) / (RHO * step)));
    }
    let (index, count) = reached(g.head.len(), &edges, join);
    let all: f64 = m.known.iter().map(|&k| n.loads[k].1.unwrap_or(0.)).sum();
    let mut draw = vec![0.; count];
    for (k, &p) in m.load.iter().enumerate() {
        let i = index[root(&mut up, p) as usize];
        if i != NIL && (i as usize) < count && all > 0. { draw[i as usize] += n.loads[m.known[k]].1.unwrap_or(0.) / all * case.unit }
    }
    let local: Vec<(u32, u32, f64)> = edges.iter().filter(|e| index[e.0 as usize] != NIL && index[e.1 as usize] != NIL).map(|e| (index[e.0 as usize], index[e.1 as usize], e.2)).collect();
    let x = if m.barrels.is_empty() { vec![0.; count + 1] } else { potentials(count, &local, &draw) };
    let volt = |node: u32| x[index[node as usize] as usize];
    let mut s = Shared { most: 0., limit: 0., over: 0, at: [0.; 2], above: vec![] };
    let mut last = [f64::NAN; 2];                                   // a via with several barrels above the limit is one via
    for (b, e) in m.barrels.iter().zip(&edges[first..]) {
        if index[e.0 as usize] == NIL || index[e.1 as usize] == NIL { continue }
        let (i, limit) = ((e.2 * (volt(e.0) - volt(e.1))).abs(), via_cap(b.drill, q.plate, q.rise, case));
        if i > limit * 1.001 && b.at != last { s.over += 1; last = b.at; s.above.push((b.at, i, limit)) }
        else if i > limit * 1.001 && i > s.above.last().map_or(0., |a| a.1) { *s.above.last_mut().unwrap() = (b.at, i, limit) }
        if s.limit == 0. || i / limit > s.most / s.limit { s.most = i; s.limit = limit; s.at = b.at }
    }
    s
}
/// Numbers for the nodes the source reaches (the source itself gets the last one, `count`), NIL for the rest.
fn reached(nodes: usize, edges: &[(u32, u32, f64)], from: u32) -> (Vec<u32>, usize) {
    let mut up: Vec<u32> = (0..nodes as u32).collect();
    for &(u, v, _) in edges { let (x, y) = (root(&mut up, u), root(&mut up, v)); up[x as usize] = y }
    let home = root(&mut up, from);
    let (mut index, mut count) = (vec![NIL; nodes], 0);
    for &(u, v, _) in edges {
        for x in [u, v] {
            if index[x as usize] == NIL && x != from && root(&mut up, x) == home { index[x as usize] = count; count += 1 }
        }
    }
    index[from as usize] = count;
    (index, count as usize)
}

// ---- one supply ----

/// The supply drawn on cells of `h` or, when those are too many, on the smallest cells that are few enough.
fn drawn(q: &Input, n: &Net, lo: P, hi: P, mut h: f64) -> (Grid, Cells) {
    loop {
        let grid = Grid { h, x0: lo[0] - h, y0: lo[1] - h, nx: ((hi[0] - lo[0]) / h) as usize + 3, ny: ((hi[1] - lo[1]) / h) as usize + 3 };
        let cells = raster(q, n, &grid);
        if cells.pos.len() as f64 <= 1.3 * CELLS { return (grid, cells) }
        h *= (cells.pos.len() as f64 / CELLS).sqrt();
    }
}
/// One supply drawn and ready to be asked.
struct Ready { grid: Grid, cells: Cells, m: Model, secs: f64 }

/// The supply on its cells with its model, or why it cannot be measured.
fn ready(q: &Input, n: &Net) -> Result<Ready, &'static str> {
    let t0 = Instant::now();
    let Some((lo, hi, area)) = extent(n) else { return Err("no_copper") };
    if n.src.is_empty() { return Err("no_source") }
    let coarsest = COARSEST.min(2. * q.gap).max(0.05);          // half a cell is the narrowest gap that is surely seen
    let fit = ((hi[0] - lo[0]) * (hi[1] - lo[1]) / 3e6).sqrt();
    let (grid, cells) = drawn(q, n, lo, hi, FINEST.min(coarsest).max((area / CELLS).sqrt()).max(fit));
    if grid.h > coarsest * 1.0001 { return Err("too_large_to_measure") }
    let m = model(&grid, &cells, n);
    if m.known.is_empty() { return Err("no_load") }
    Ok(Ready { grid, cells, m, secs: t0.elapsed().as_secs_f64() })
}

/// One question to a supply: what reaches a set of its loads, or (no set) how its barrels share the current of all.
struct Job<'a> { net: usize, n: &'a Net, r: &'a Ready, set: Option<Vec<usize>> }
enum Answer { Set(Found), Share(Shared) }

/// The questions of every supply that can be measured.  No question changes what another reads, so they are asked side by
/// side: a supply with much copper no longer waits for its own sets one after the other.
fn jobs<'a>(q: &'a Input, ready: &'a [Result<Ready, &'static str>]) -> Vec<Job<'a>> {
    let mut all = vec![];
    for (net, (n, r)) in q.nets.iter().zip(ready).enumerate() {
        let Ok(r) = r else { continue };
        all.extend(sets(n, &r.m.known).into_iter().map(|set| Job { net, n, r, set: Some(set) }));
        all.push(Job { net, n, r, set: None });
    }
    all
}

fn answer(q: &Input, j: &Job) -> (Answer, f64) {
    let t = Instant::now();
    let a = match &j.set {
        Some(set) => Answer::Set(ask(q, j.n, &mut j.r.m.clone(), &j.r.grid, &j.r.cells, set)),
        None => Answer::Share(sharing(q, j.n, &j.r.m, &case_of(j.n, &j.r.m.known))),
    };
    if trace() { eprintln!("{} {:?}: {:.2} s", j.n.name, j.set, t.elapsed().as_secs_f64()) }
    (a, t.elapsed().as_secs_f64())
}

/// The answers in the order of the questions; the largest supplies are asked first, their sharing before their sets.
fn answers(q: &Input, all: &[Job]) -> Vec<(Answer, f64)> {
    let mut order: Vec<usize> = (0..all.len()).collect();
    order.sort_by_key(|&i| (std::cmp::Reverse(all[i].r.cells.pos.len()), all[i].set.is_some(), i));
    let mut got: Vec<Option<(Answer, f64)>> = each(&order, |&i| answer(q, &all[i])).into_iter().map(Some).collect();
    let mut place = vec![0; all.len()];
    for (at, &i) in order.iter().enumerate() { place[i] = at }
    place.into_iter().map(|at| got[at].take().unwrap()).collect()
}

/// The rows of one supply from the answers to its questions.
fn rows(q: &Input, n: &Net, r: &Ready, got: &[&(Answer, f64)], out: &mut String) {
    let (mut worst, mut short, mut shared) = (1f64, 0, None);
    for (a, _) in got {
        let f = match a { Answer::Set(f) => f, Answer::Share(s) => { shared = Some(s); continue } };
        let met = f.carried >= f.amps * MET;
        if f.amps > 0. { worst = worst.min(f.carried / f.amps) }
        short += !met as usize;
        let names: Vec<&str> = f.loads.iter().map(|&k| n.loads[k].0.as_str()).collect();
        let _ = writeln!(out, "MSET net={} loads={} amps={:.3} need_mm={:.2} reached_mm={:.2} rise_c={:.1} carried={:.3} met={} more={} at={:.2},{:.2} layer={} cut_vias={}",
                         n.name, names.join(","), f.amps, f.need, f.reached, f.rise, f.carried, met as u8, f.more as u8, f.at[0], f.at[1], f.layer, f.vias);
    }
    let (whole, s) = (case_of(n, &r.m.known), shared.expect("every supply is asked for its sharing"));
    let unknown = n.loads.iter().any(|l| l.1.is_none());
    let why = if short > 0 { "width" } else if s.over > 0 { "vias" } else if unknown { "unknown_load" } else { "ok" };
    let above: Vec<String> = s.above.iter().map(|(at, i, limit)| format!("{:.4},{:.4},{:.3},{:.3}", at[0], at[1], i, limit)).collect();
    let _ = writeln!(out, "MNET net={} amps={:.3} carried={:.3} met={} why={why} rule_c={:.1} cell={:.3} cells={} via_max={:.3} via_limit={:.3} via_over={} via_at={:.2},{:.2}{}",
                     n.name, whole.unit, whole.unit * worst, (why == "ok") as u8, q.rise, r.grid.h, r.cells.pos.len(), s.most, s.limit, s.over, s.at[0], s.at[1],
                     if above.is_empty() { String::new() } else { format!(" above={}", above.join(";")) });
    let _ = writeln!(out, "TIME net={} secs={:.2}", n.name, r.secs + got.iter().map(|g| g.1).sum::<f64>());
}

/// Every supply measured: its rows, or the one row that says why it cannot be.
fn measure(q: &Input) -> String {
    let ready = each(&q.nets, |n| ready(q, n));
    let all = jobs(q, &ready);
    let got = answers(q, &all);
    let mut out = String::new();
    for (k, (n, r)) in q.nets.iter().zip(&ready).enumerate() {
        match r {
            Ok(r) => rows(q, n, r, &all.iter().zip(&got).filter(|(j, _)| j.net == k).map(|(_, g)| g).collect::<Vec<_>>(), &mut out),
            Err(why) => { let _ = writeln!(out, "MNET net={} amps={:.3} carried=0.000 met=0 why={why}", n.name, n.amps); }
        }
    }
    out
}

fn trace() -> bool { env::var("SUPPLYMEASURE_TRACE").is_ok() }

/// `f` of every item on up to four threads, the answers in the order of the items.
fn each<T: Sync, R: Send>(items: &[T], f: impl Fn(&T) -> R + Sync) -> Vec<R> {
    let next = std::sync::atomic::AtomicUsize::new(0);
    let done = std::sync::Mutex::new((0..items.len()).map(|_| None).collect::<Vec<Option<R>>>());
    std::thread::scope(|s| {
        for _ in 0..items.len().min(4) {
            s.spawn(|| loop {
                let k = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                if k >= items.len() { break }
                let r = f(&items[k]);
                done.lock().unwrap()[k] = Some(r);
            });
        }
    });
    done.into_inner().unwrap().into_iter().map(|r| r.unwrap()).collect()
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 3 { eprintln!("usage: supplymeasure INPUT OUTPUT"); std::process::exit(2) }
    let t0 = Instant::now();
    let q = parse(&fs::read_to_string(&args[1]).expect("input"));
    let mut out = measure(&q);
    let _ = writeln!(out, "TIME secs={:.2}", t0.elapsed().as_secs_f64());
    fs::write(&args[2], out).expect("output");
}
