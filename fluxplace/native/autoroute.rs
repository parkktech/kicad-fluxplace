// autoroute: whole-board router with negotiated congestion, any number of signal and plane layers, no crates.
// autoroute IN OUT [threads=N] [secs=S] [iters=N] [seed=N]      input and output: see fluxplace/autoroute.py
// Steps: 1 static maps  2 copper areas of the supplies on the plane layers  3 via groups of heavy pads  4 all nets at once  5 own exact check
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU32, AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::{collections::{BinaryHeap, HashMap}, env, fmt::Write as _, fs, time::Instant};
type P2 = [f32; 2];
const STEPS: [f32; 13] = [0.15, 0.2, 0.3, 0.5, 0.8, 1.2, 1.6, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0]; // track widths, mm
const SPOKE: f32 = 0.3;     // mm, width of one spoke of a thermal relief (autoroute.py writes the same)
const RELIEF: f32 = 0.2;    // mm, gap of a thermal relief around its pad (autoroute.py writes the same)
const THIN: f32 = 0.2;      // mm, the narrowest copper an area keeps (autoroute.py writes the same)
const FREE: u16 = 0; const WALL: u16 = u16::MAX; const EPS: f32 = 0.0005;
struct Pad { grp: usize, part: String, num: String, net: usize, mask: u32, hole: f32, big: bool, c: P2, poly: Vec<P2>, bb: [f32; 4], spoke: f32 }
struct Net { name: String, kind: u8, w: f32, cl: f32, amps: f32, mate: usize, pg: f32, ret: f32, vd: f32, vh: f32, cap: Option<usize>, lay: u32, even: Option<f32>, pads: Vec<usize> }
struct Layer { name: String, kind: u8, oz: f32 }
struct Area { novia: bool, notrack: bool, mask: u32, poly: Vec<P2>, bb: [f32; 4] }
/// A window in the solder mask over an outer layer: what lies bare in one window must be one net. `net`: the net of its pad (none:
/// shut for every net); `sole`: false for a drawn window with nothing fixed under it, which an area may cross.
struct Open { net: usize, sole: bool, mask: u32, poly: Vec<P2>, bb: [f32; 4] }
/// a planned way of a net: its width and its points, each on a layer of the input
struct Trace { net: usize, w: f32, pts: Vec<(usize, P2)> }
struct Input { grid: f32, vd: f32, vh: f32, hc: f32, hh: f32, edge: f32, gap: f32, rise: f32, plate: f32, spokes: usize, layers: Vec<Layer>, loops: Vec<Vec<P2>>, nets: Vec<Net>, pads: Vec<Pad>, areas: Vec<Area>, opens: Vec<Open>, bars: Vec<([f32; 4], Vec<P2>)>, traces: Vec<Trace> }

impl Input {
    /// the gap an area keeps from copper of this net on a layer inside the board: the gap of the planes or the net's own clearance
    fn keep(&self, net: usize) -> f32 { self.nets.get(net).map_or(self.gap, |t| t.cl.max(self.gap)) }
    /// the same on a given layer. The gap of the planes is for the layers inside: on an outer layer an area keeps the net's own
    /// clearance and no more, or the ground there loses copper and spokes round every pad for nothing. Copper without a net keeps
    /// the widest clearance of the board there: its class is not known here.
    fn keep_on(&self, net: usize, layer: usize) -> f32 {
        if layer != 0 && layer + 1 != self.layers.len() { return self.keep(net) }
        self.nets.get(net).map_or_else(|| self.nets.iter().fold(0f32, |g, t| g.max(t.cl)), |t| t.cl)
    }
    fn pair_on(&self, a: usize, b: usize, layer: usize) -> f32 { self.keep_on(a, layer).max(self.keep_on(b, layer)) }
    /// the gap between an area of one net and copper of another: the wider of the two, as KiCad's fill keeps it. Never one gap for
    /// the whole board: a single net with a wide clearance would take that width from every area.
    fn pair(&self, a: usize, b: usize) -> f32 { self.keep(a).max(self.keep(b)) }
    /// the widest gap any net asks for: how far to look, never how much to cut
    fn widest(&self) -> f32 { self.nets.iter().fold(self.gap, |g, t| g.max(t.cl)) }
    /// half the via and half the drill of a net: its class may ask for a via of its own, else the board's
    fn rv(&self, net: usize) -> f32 { self.nets.get(net).map_or(self.vd, |t| t.vd) / 2. }
    fn rh(&self, net: usize) -> f32 { self.nets.get(net).map_or(self.vh, |t| t.vh) / 2. }
    /// the current one via of this net carries
    fn per_via(&self, net: usize) -> f32 { via_amps(2. * self.rh(net), self.plate, self.rise) }
}
fn bbox(p: &[P2]) -> [f32; 4] { p.iter().fold([1e9, 1e9, -1e9, -1e9], |b, q| [b[0].min(q[0]), b[1].min(q[1]), b[2].max(q[0]), b[3].max(q[1])]) }
fn seg_pt(a: P2, b: P2, p: P2) -> f32 { let (dx, dy) = (b[0] - a[0], b[1] - a[1]); let l = dx * dx + dy * dy; let t = if l > 0. { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l).clamp(0., 1.) } else { 0. }; ((a[0] + t * dx - p[0]).powi(2) + (a[1] + t * dy - p[1]).powi(2)).sqrt() }
fn inside(poly: &[P2], p: P2) -> bool { let mut r = false; let mut j = poly.len() - 1; for i in 0..poly.len() { let (a, b) = (poly[i], poly[j]); if (a[1] > p[1]) != (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0] { r = !r } j = i } r }
fn rim(poly: &[P2], p: P2) -> f32 { let mut d = f32::MAX; let mut j = poly.len() - 1; for i in 0..poly.len() { d = d.min(seg_pt(poly[j], poly[i], p)); j = i } d }
fn dist(poly: &[P2], p: P2) -> f32 { if inside(poly, p) { 0. } else { rim(poly, p) } }
fn cross(a: P2, b: P2, c: P2, d: P2) -> bool { let o = |p: P2, q: P2, r: P2| (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]); o(a, b, c) * o(a, b, d) < 0. && o(c, d, a) * o(c, d, b) < 0. }
fn seg_seg(a: P2, b: P2, c: P2, d: P2) -> f32 { if cross(a, b, c, d) { 0. } else { seg_pt(a, b, c).min(seg_pt(a, b, d)).min(seg_pt(c, d, a)).min(seg_pt(c, d, b)) } }
fn seg_poly(poly: &[P2], a: P2, b: P2) -> f32 { if inside(poly, a) || inside(poly, b) { return 0. } let mut d = f32::MAX; let mut j = poly.len() - 1; for i in 0..poly.len() { d = d.min(seg_seg(poly[j], poly[i], a, b)); j = i } d }

/// An input the engine cannot work on ends the run with a sentence and exit code 2, never with a crash.
fn refuse(why: &str) -> ! { eprintln!("autoroute: {why}"); std::process::exit(2) }

/// A whole number of the input, or the sentence that it is none.
fn whole<T: std::str::FromStr>(s: &str) -> T { s.parse().unwrap_or_else(|_| refuse(&format!("\"{s}\" in the input is not a whole number"))) }
/// The fewest words a row of this kind has: a shorter one is a broken input.
fn fewest(kind: &str) -> usize { match kind { "RULE" => 9, "PAD" => 10, "NET" => 7, "AREA" => 5, "TRACE" => 9, "LAYER" | "OPEN" => 4, "EVEN" => 3, "LOOP" | "NOHOLE" => 2, _ => 0 } }

fn load(path: &str) -> Input {
    let t = fs::read_to_string(path).unwrap_or_else(|e| refuse(&format!("cannot read {path}: {e}")));
    let f = |s: &str| s.parse::<f32>().unwrap_or_else(|_| refuse(&format!("\"{s}\" in the input is not a number")));
    let mut q = Input { grid: 0.1, vd: 0., vh: 0., hc: 0., hh: 0., edge: 0., gap: 0.2, rise: 10., plate: 0.02, spokes: 2, layers: vec![], loops: vec![], nets: vec![], pads: vec![], areas: vec![], opens: vec![], bars: vec![], traces: vec![] };
    let mut id: HashMap<String, usize> = HashMap::new(); let mut mates = vec![];
    let poly = |w: &[&str]| -> Vec<P2> {
        let n: usize = whole(w[0]); if w.len() < 1 + 2 * n { refuse(&format!("a row of the input says {n} points and has fewer: {}", w.join(" "))) }
        (0..n).map(|i| [f(w[1 + 2 * i]), f(w[2 + 2 * i])]).collect() };
    let kind = |s: &str| s.bytes().next().unwrap_or_else(|| refuse("a row of the input has an empty word where its kind belongs"));
    for l in t.lines() { let w: Vec<&str> = l.split(' ').collect(); if w.len() < fewest(w[0]) { refuse(&format!("this row of the input is cut short: {l}")) } match w[0] {
        "RULE" => { q.grid = f(w[1]); q.vd = f(w[2]); q.vh = f(w[3]); q.hc = f(w[4]); q.hh = f(w[5]); q.edge = f(w[6]); q.gap = f(w[7]); q.rise = f(w[8]); q.plate = w.get(9).map_or(0.02, |v| f(v)); q.spokes = w.get(10).map_or(2, |v| whole(v)) }
        "LAYER" => q.layers.push(Layer { name: w[1].into(), kind: kind(w[2]), oz: f(w[3]) }),
        "LOOP" => q.loops.push(poly(&w[1..])),
        // NET name kind width clearance amps mate pair-gap [return-via limit [via drill [most-vias layers]]]: via and drill where the net's class has
        // a via of its own (0 0: the board's); most-vias (-1: any number) and layers (a mask, 0: all) for a net that has to keep them.
        // Kind F is a net that is not laid and never counts as open: its pads and fixed copper only stand in the way, with its clearance
        "NET" => { id.insert(w[1].into(), q.nets.len()); mates.push(w[6].to_string()); q.nets.push(Net { name: w[1].into(), kind: kind(w[2]), w: f(w[3]), cl: f(w[4]), amps: f(w[5]), mate: usize::MAX, pg: w.get(7).map_or(0., |v| f(v)), ret: w.get(8).map_or(0., |v| f(v)), vd: w.get(9).map_or(0., |v| f(v)), vh: w.get(10).map_or(0., |v| f(v)), cap: w.get(11).and_then(|v| v.parse().ok()), lay: w.get(12).and_then(|v| v.parse().ok()).unwrap_or(0), even: None, pads: vec![] }) }
        "PAD" => { let p = poly(&w[9..]); let n = id.get(w[3]).copied().unwrap_or(usize::MAX); if n != usize::MAX { let k = q.pads.len(); q.nets[n].pads.push(k) }
            q.pads.push(Pad { grp: q.pads.len(), part: w[1].into(), num: w[2].into(), net: n, mask: whole(w[4]), hole: f(w[5]), big: w[6] == "1", c: [f(w[7]), f(w[8])], bb: bbox(&p), spoke: if w[1].starts_with('@') { -1. } else { w.get(10 + 2 * p.len()).map_or_else(|| axis(&p, [f(w[7]), f(w[8])]), |s| f(s)) }, poly: p }) }
        // copper that has no net for KiCad's hole check (the bar of a net tie): no drill of any net nearer than the hole clearance
        "NOHOLE" => { let p = poly(&w[1..]); q.bars.push((bbox(&p), p)) }
        "AREA" => { let p = poly(&w[4..]); q.areas.push(Area { novia: w[1] == "1", notrack: w[2] == "1", mask: whole(w[3]), bb: bbox(&p), poly: p }) }
        // OPEN net mask poly: a window in the solder mask; net `-` for none, `*` for a drawn one that takes the net it lies on
        "OPEN" => { let p = poly(&w[3..]); q.opens.push(Open { net: id.get(w[1]).copied().unwrap_or(usize::MAX), sole: w[1] != "*", mask: whole(w[2]), bb: bbox(&p), poly: p }) }
        // EVEN net mm: so much may the tracks of this net and its twin differ in length
        "EVEN" => { if let Some(&n) = id.get(w[1]) { q.nets[n].even = Some(f(w[2])) } }
        // TRACE net width layer x y [layer x y ...]: a planned way of the net, to start from. A point on another layer than the one
        // before it is a via at the point before. A net without a NET row has nothing to lay: its rows are left out
        "TRACE" => { if w.len() % 3 != 0 { refuse(&format!("this row of the input is cut short: {l}")) }
            let layer = |s: &str| q.layers.iter().position(|y| y.name == s).unwrap_or_else(|| refuse(&format!("a planned way lies on {s}, which is no layer of the input")));
            let pts: Vec<(usize, P2)> = w[3..].chunks(3).map(|c| (layer(c[0]), [f(c[1]), f(c[2])])).collect();
            if let Some(&n) = id.get(w[1]) { q.traces.push(Trace { net: n, w: f(w[2]), pts }) } }
        _ => {} } }
    // a drawn window belongs to the net whose pad or fixed copper lies under it; under two nets it is shut for all, and so it is
    // for tracks and vias where nothing lies under it: the engine cannot know whom it is meant for
    for o in &mut q.opens { if o.sole { continue }
        let mut under: Vec<usize> = q.pads.iter().filter(|d| d.mask & o.mask != 0 && d.bb[0] <= o.bb[2] && d.bb[2] >= o.bb[0] && d.bb[1] <= o.bb[3] && d.bb[3] >= o.bb[1] && (inside(&o.poly, d.c) || d.poly.iter().any(|&p| inside(&o.poly, p)) || o.poly.iter().any(|&p| inside(&d.poly, p)))).map(|d| d.net).collect();
        under.sort(); under.dedup(); o.sole = !under.is_empty(); if under.len() == 1 { o.net = under[0] } }
    for (i, m) in mates.iter().enumerate() { if let Some(&k) = id.get(m) { q.nets[i].mate = k } }
    let (vd, vh) = (q.vd, q.vh); for t in &mut q.nets { if t.vd <= 0. || t.vh <= 0. { t.vd = vd; t.vh = vh } }      // no via of its own: the board's
    join_pads(&mut q);
    q
}

// Copper of one net that touches (pads, locked tracks, net-tie bars) is one piece from the start: `grp` names its first real pad.
// Only real pads, or a piece without one, ask for a connection.
fn join_pads(q: &mut Input) {
    for t in q.nets.iter_mut() {
        t.pads.sort_by_key(|&p| (q.pads[p].part.starts_with('@'), p));
        for (n, &first) in t.pads.iter().enumerate() {
            if q.pads[first].grp != first { continue }
            let mut todo = vec![first];
            while let Some(a) = todo.pop() {
                for &b in &t.pads[n + 1..] {
                    if q.pads[b].grp != b || b == first || !touch(&q.pads[a], &q.pads[b]) { continue }
                    q.pads[b].grp = first;
                    todo.push(b);
                }
            }
        }
        let pads = &q.pads;
        t.pads.retain(|&p| pads[p].grp == p || !pads[p].part.starts_with('@'));
    }
}

/// Only an outline of four sides along the axes and no cut-out lets a point well inside its box skip the edge test.
/// The angle of a pad's first spoke where the input does not give it: 45 degrees for a round pad, else along its longest side.
fn axis(p: &[P2], c: P2) -> f32 {
    let r: Vec<f32> = p.iter().map(|v| (v[0] - c[0]).hypot(v[1] - c[1])).collect();
    let (lo, hi) = r.iter().fold((f32::MAX, 0f32), |m, &v| (m.0.min(v), m.1.max(v)));
    if p.len() >= 8 && hi - lo < 0.02 * hi { return 45. }
    let mut best = (0f32, 0f32);
    for i in 0..p.len() { let (a, b) = (p[i], p[(i + 1) % p.len()]); let l = (b[0] - a[0]).hypot(b[1] - a[1]); if l > best.0 { best = (l, (b[1] - a[1]).atan2(b[0] - a[0]).to_degrees()) } }
    best.1.rem_euclid(90.)
}
fn upright(q: &Input) -> bool {
    let l = &q.loops[0];
    q.loops.len() == 1 && l.len() == 4 && (0..4).all(|i| { let (a, b) = (l[i], l[(i + 1) % 4]); ((a[0] - b[0]).abs() < EPS) != ((a[1] - b[1]).abs() < EPS) })
}

fn touch(a: &Pad, b: &Pad) -> bool {
    let apart = a.bb[0] > b.bb[2] || b.bb[0] > a.bb[2] || a.bb[1] > b.bb[3] || b.bb[1] > a.bb[3];
    a.mask & b.mask != 0 && !apart && (0..a.poly.len()).any(|i| seg_poly(&b.poly, a.poly[i], a.poly[(i + 1) % a.poly.len()]) <= EPS) || a.mask & b.mask != 0 && !apart && inside(&a.poly, b.poly[0])
}
// width a current needs, mm (IPC-2221)
fn width(a: f32, oz: f32, inner: bool, rise: f32) -> f32 { if a <= 0. { return 0. } (a / (if inner { 0.024 } else { 0.048 } * rise.powf(0.44))).powf(1. / 0.725) / (1.378 * oz) * 0.0254 }

// ------------------------------------------------------------------ search engine: any grid, any layers
/// set where the time limit ends work that was not done: the result then says so
static CUT: AtomicBool = AtomicBool::new(false);
const TWINS: usize = 150;    // so many overlapping units are laid again one after the other in a round
const STUCK: u16 = 40;        // rounds in a row a wide track may stay in conflict before it gets narrower (a tight fit can take 30)
/// The number a net adds to a node it takes, 17 bits so that 127 of them fit beside the count.  With the plain numbers of the nets two
/// others whose mean is `id` looked like `id` twice, and their overlap was not seen: a via of the ground stood on two tracks.  This
/// one is a permutation (x (2x + 1), as in RC6) that keeps no such means.
fn tag(id: u32) -> u32 { id.wrapping_mul(2 * id + 1).wrapping_mul(0x9e3b) & 0x1ffff }
fn foreign(v: u32, id: u32) -> u32 { let c = v >> 24; if c == 0 || (v & 0xffffff) == c * tag(id) { 0 } else { c } }
fn disc(r: f32, p: f32) -> Vec<(i32, i32)> { let k = (r / p).ceil() as i32; let mut v = vec![]; for y in -k..=k { for x in -k..=k { if ((x * x + y * y) as f32).sqrt() * p < r - EPS { v.push((x, y)) } } } if v.is_empty() { v.push((0, 0)) } v }
/// The nodes within `r` of a node for copper that runs on as a track: a slanted piece between two nodes that are both far enough
/// passes its middle nearer than either end, so a node from which such a piece would come too near counts as within `r` as well.
fn reach(r: f32, p: f32) -> Vec<(i32, i32)> {
    let mut v = disc(r, p); let k = (r / p).ceil() as i32 + 1;
    for y in -k..=k { for x in -k..=k { let m = x.abs().min(y.abs()) as f32 + 0.5;
        if (x.abs() - y.abs()).abs() == 1 && m * p * 2f32.sqrt() < r - EPS && !v.contains(&(x, y)) { v.push((x, y)) } } }
    v
}
/// Every node within `r` of an outline or inside it, with its distance to the outline (0 inside; right wherever it is below `r`).
/// Row by row only the spans the outline reaches are visited and only the sides near the row are measured: a long slanted piece
/// or a large outline of many corners costs its own size, not that of the box round it.
fn nearby(e: &Eng, poly: &[P2], bb: [f32; 4], r: f32, f: &mut dyn FnMut(usize, P2, f32)) {
    let (x0, y0, x1, y1) = e.window(bb, r); let n = poly.len(); let (mut act, mut sp, mut cr): (Vec<(P2, P2)>, Vec<(f32, f32)>, Vec<f32>) = (vec![], vec![], vec![]);
    for y in y0..=y1 { let yw = e.o[1] + y as f32 * e.p; act.clear(); sp.clear(); cr.clear();
        for i in 0..n { let (a, b) = (poly[i], poly[(i + 1) % n]); let (lo, hi) = (a[1].min(b[1]), a[1].max(b[1])); if lo > yw + r || hi < yw - r { continue } act.push((a, b));
            let at = |t: f32| a[0] + (b[0] - a[0]) * (t - a[1]) / (b[1] - a[1]);      // where the side is at height t
            let (u, v) = if hi - lo < 1e-6 { (a[0], b[0]) } else { (at(lo.max(yw - r)), at(hi.min(yw + r))) }; sp.push((u.min(v) - r, u.max(v) + r));
            if (a[1] > yw) != (b[1] > yw) { cr.push(at(yw)) } }
        cr.sort_by(f32::total_cmp); for c in cr.chunks_exact(2) { sp.push((c[0], c[1])) } sp.sort_by(|a, b| a.0.total_cmp(&b.0)); let mut next = x0;
        for &(a, b) in &sp { let col = |v: f32| ((v - e.o[0]) / e.p).max(0.); let (i0, i1) = ((col(a) as usize).max(next), (col(b).ceil() as usize).min(x1));
            for x in i0..=i1 { let k = y * e.nx + x; let p = e.xy(k); let within = cr.chunks_exact(2).any(|c| p[0] >= c[0] && p[0] <= c[1]);
                f(k, p, if within { 0. } else { act.iter().fold(f32::MAX, |m, &(a, b)| m.min(seg_pt(a, b, p))) }) }
            next = next.max(i1 + 1) } }
}
// a start of its own per seed: 0 for seed 1, else a fixed value in 0..1 per unit
fn jitter(seed: u32, i: usize) -> f32 { if seed < 2 { return 0. } let mut h = (i as u32 + 1).wrapping_mul(0x9E3779B1) ^ seed.wrapping_mul(0x85EBCA6B); h ^= h >> 15; h = h.wrapping_mul(0xC2B2AE35); h ^= h >> 13; (h % 1000) as f32 / 1000. }
struct Eng { seed: u32, nx: usize, ny: usize, nl: usize, n: usize, p: f32, o: P2, cls: Vec<(f32, f32)>, st: Vec<Vec<u16>>, sv: Vec<Vec<u16>>, occ: Vec<Vec<AtomicU32>>, ov: Vec<Vec<AtomicU32>>, oh: Vec<Vec<AtomicU32>>, own: Vec<AtomicU32>,
    hist: Vec<AtomicU16>, hv: Vec<AtomicU16>, soft: Vec<AtomicU32>, bias: Vec<u8>, vbias: Vec<u8>, dir: Vec<[f32; 2]>, via: f32, pres: f32, rounds: usize, land: Vec<Vec<u16>>, neck: Vec<Vec<u8>>, land0: Vec<Vec<u16>>, lower: Vec<usize>, slim: Vec<usize>, gnd: u16, dt: Vec<Vec<Vec<(i32, i32)>>>,
    /// the via sizes on the board (half via, half drill), the size each net takes, and per size the maps `sv`, `ov`, `oh` and the
    /// discs: `dtv[v][b]` a via of size v against a track of class b, `dvv[a][b]` and `dvh[a][b]` via against via and hole against hole
    vcl: Vec<(f32, f32, f32)>, nvk: Vec<usize>, dtv: Vec<Vec<Vec<(i32, i32)>>>, dvv: Vec<Vec<Vec<(i32, i32)>>>, dvh: Vec<Vec<Vec<(i32, i32)>>> }
#[derive(Default, Clone)] struct Unit { net: usize, cls: usize, terms: Vec<Vec<u32>>, plane: bool, want: f32, fixed: bool, paths: Vec<Vec<u32>>, vias: Vec<u32>, cells: Vec<Vec<u32>>, vc: Vec<Vec<u32>>, hc: Vec<Vec<u32>>, sc: Vec<u32>, sealed: usize, shove: bool, alt: Option<usize>, mate: usize, pull: std::collections::HashSet<u32>, len: f32, label: String, loose: u32, rows: bool, fewest: usize, stuck: u16, cap: Option<usize>, lay: u32, stay: bool, any: bool, even: f32,
    /// 1: laid as planned and not yet searched; 2: its plan leads its first search
    warm: u8 }
struct Thr { g: Vec<f32>, st: Vec<u32>, par: Vec<u8>, goal: Vec<u32>, mark: Vec<u32>, cur: u32, mk: u32, heap: BinaryHeap<(std::cmp::Reverse<u32>, u32)>, pops: u64, lax: bool, missed: usize, only: [i32; 4], pres: Option<f32> }
impl Thr { fn new(e: &Eng) -> Thr { let k = (e.nl + 1) * e.n; Thr { g: vec![0.; k], st: vec![0; k], par: vec![0; k], goal: vec![0; k], mark: vec![0; k], cur: 0, mk: 0, heap: BinaryHeap::new(), pops: 0, lax: false, missed: 0, only: [0, 0, i32::MAX, i32::MAX], pres: None } } }
const DX: [i32; 8] = [1, 1, 0, -1, -1, -1, 0, 1]; const DY: [i32; 8] = [0, 1, 1, 1, 0, -1, -1, -1];
fn atoms(n: usize) -> Vec<AtomicU32> { (0..n).map(|_| AtomicU32::new(0)).collect() }
/// The most units left in conflict for the jams to be undone one by one.
const MEND: usize = 250;
/// A square laid again may leave the two tracks of a pair this uneven (mm) where no limit is given, or as uneven as they were.
const EVEN: f32 = 3.;
/// The price of an overlap a run starts with that goes on from an earlier one: what is new finds its way round what lies. At the price
/// of a first search it went through: 55 nets of a dense board in conflict after the first round, 20 at this one.
const GO_ON: f32 = 20.;
/// So many squares without a unit less in conflict, and `mend` gives up; on a small board four per unit, it has fewer arrangements.
const PATIENCE: usize = 3000;
/// How good a state is, less is better: a net without a way weighs more than any number of overlaps. Counted by overlaps alone, a round
/// in which a large supply was not laid yet stayed the best one.
const UNLAID: usize = 1_000_000;
fn worth(left: usize, us: &[Unit]) -> usize { left + UNLAID * us.iter().filter(|u| u.sealed > 0).count() }
impl Eng {
    fn new(bb: [f32; 4], p: f32, nl: usize, cls: Vec<(f32, f32)>, vcl: Vec<(f32, f32, f32)>, hh: f32, via: f32) -> Eng {
        let o = [(bb[0] / p).floor() * p, (bb[1] / p).floor() * p]; let (nx, ny) = (((bb[2] - o[0]) / p).ceil() as usize + 1, ((bb[3] - o[1]) / p).ceil() as usize + 1); let n = nx * ny;
        let clmax = |a: (f32, f32), b: (f32, f32)| a.0 + b.0 + a.1.max(b.1);
        let dt = cls.iter().map(|a| cls.iter().map(|b| reach(clmax(*a, *b), p)).collect()).collect();
        let dtv = vcl.iter().map(|v| cls.iter().map(|a| reach(a.0 + v.0 + a.1.max(v.2), p)).collect()).collect(); let per = |f: &dyn Fn((f32, f32, f32), (f32, f32, f32)) -> f32| vcl.iter().map(|a| vcl.iter().map(|b| disc(f(*a, *b), p)).collect()).collect();
        let (dvv, dvh) = (per(&|a, b| (a.0 + b.0 + a.2.max(b.2)).max(a.1 + b.1 + hh)), per(&|a, b| a.1 + b.1 + hh)); let nv = vcl.len();
        Eng { seed: 1, nx, ny, nl, n, p, o, st: vec![vec![FREE; nl * n]; cls.len()], sv: vec![vec![FREE; n]; nv], occ: cls.iter().map(|_| atoms(nl * n)).collect(), ov: (0..nv).map(|_| atoms(n)).collect(), oh: (0..nv).map(|_| atoms(n)).collect(), own: atoms(n), hist: (0..nl * n).map(|_| AtomicU16::new(0)).collect(), hv: (0..n).map(|_| AtomicU16::new(0)).collect(),
            soft: vec![], bias: vec![], vbias: vec![0; n], dir: vec![[1., 1.]; nl], via, pres: 0.5, rounds: 0, land: vec![], neck: vec![], land0: vec![], lower: vec![], slim: vec![], gnd: 0, dt, vcl, nvk: vec![], dtv, dvv, dvh, cls }
    }
    /// the via size of a net (the board's where nothing else is said)
    fn vk(&self, net: usize) -> usize { self.nvk.get(net).copied().unwrap_or(0) }
    fn xy(&self, i: usize) -> P2 { [self.o[0] + (i % self.nx) as f32 * self.p, self.o[1] + (i / self.nx) as f32 * self.p] }
    fn window(&self, b: [f32; 4], r: f32) -> (usize, usize, usize, usize) { let f = |v: f32, o: f32, m: usize| (((v - o) / self.p).max(0.) as usize).min(m - 1); (f(b[0] - r, self.o[0], self.nx), f(b[1] - r, self.o[1], self.ny), f(b[2] + r + self.p, self.o[0], self.nx), f(b[3] + r + self.p, self.o[1], self.ny)) }
    /// the class a track of class `c` really has at node `m`: a wide track leaves its pad as a thin one where only that fits (neck),
    /// and there it takes the room of a thin one and meets what a thin one meets, as it is drawn
    fn laid(&self, c: usize, m: usize) -> usize { match self.neck.get(c) { Some(k) if !k.is_empty() && k[m] == 1 => self.slim[c], _ => c } }
    fn seen(&self, c: usize, m: usize) -> u32 { self.occ[self.laid(c, m)][m].load(Relaxed) }
    fn put(m: &mut u16, id: u16) { if *m == FREE { *m = id } else if *m != id { *m = WALL } }
    /// Connects all terminals of the unit; None = no way at all. A net with a limit of vias that came out with more is searched again
    /// with dear vias, then without any: it is laid within its limit or not at all.
    fn route(&self, t: &mut Thr, u: &Unit) -> Option<(Vec<Vec<u32>>, Vec<u32>, f32)> {
        let mut r = self.search(t, u, 1.); let Some(cap) = u.cap else { return r };
        for dear in [64., f32::INFINITY] { if matches!(&r, Some(x) if x.1.len() <= cap) { break } r = self.search(t, u, dear) }
        r.filter(|x| x.1.len() <= cap)
    }
    /// `dear`: times the cost of a via; infinite = no via at all
    fn search(&self, t: &mut Thr, u: &Unit, dear: f32) -> Option<(Vec<Vec<u32>>, Vec<u32>, f32)> {
        let id = (u.net + 1) as u32; let ids = id as u16; let near2 = !u.pull.is_empty(); let pres = t.pres.unwrap_or(self.pres); let area = !self.soft.is_empty(); let hs = if near2 { 0.7f32 } else if area { 0.5 } else { 1. }; let st = &self.st[u.cls]; let occ = &self.occ[u.cls]; let nk: &[u8] = self.neck.get(u.cls).map_or(&[], |v| v); let slim = &self.occ[if nk.is_empty() { u.cls } else { self.slim[u.cls] }]; let n = self.n; let nl = self.nl; let total = nl * n;
        let mut left: Vec<usize> = (1..u.terms.len()).collect(); let mut tree: Vec<u32> = u.terms[0].clone(); let mut paths = vec![]; let mut spot: Vec<u32> = vec![]; let mut vias: Vec<u32> = vec![]; let mut len = 0f32;
        let bb = |v: &Vec<u32>| v.iter().fold([i32::MAX, i32::MAX, i32::MIN, i32::MIN], |b, &q| { let k = q as usize % n; let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); [b[0].min(x), b[1].min(y), b[2].max(x), b[3].max(y)] });
        let tb: Vec<[i32; 4]> = u.terms.iter().map(bb).collect(); let gap = |a: [i32; 4], b: [i32; 4]| { let dx = (a[0] - b[2]).max(b[0] - a[2]).max(0); let dy = (a[1] - b[3]).max(b[1] - a[3]).max(0); dx.max(dy) * 10 + dx.min(dy) * 4 };
        let mut near: Vec<i32> = tb.iter().map(|b| gap(tb[0], *b)).collect(); let vk = self.vk(u.net); let (sv, ov, oh, dvh) = (&self.sv[vk], &self.ov[vk], &self.oh[vk], &self.dvh[vk][vk]); let hh = dvh.len();
        loop {
            let goal = if u.plane { usize::MAX } else { match left.iter().enumerate().min_by_key(|(_, &k)| near[k]) { None => break, Some((i, _)) => left.swap_remove(i) } };
            t.cur += 1; let cur = t.cur; t.heap.clear(); let gb = if u.plane { [0; 4] } else { for &q in &u.terms[goal] { t.goal[q as usize] = cur } tb[goal] };
            let h = |k: usize| -> f32 { if u.plane { return 0. } let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); let dx = (gb[0] - x).max(x - gb[2]).max(0) as f32; let dy = (gb[1] - y).max(y - gb[3]).max(0) as f32; (dx.max(dy) + 0.4142 * dx.min(dy)) * hs };
            for &q in &tree { let q = q as usize; t.g[q] = 0.; t.st[q] = cur; t.par[q] = 255; t.heap.push((std::cmp::Reverse((h(q % n) * 256.) as u32), q as u32)) }
            let mut end = usize::MAX;
            while let Some((std::cmp::Reverse(fq), q)) = t.heap.pop() {
                let q = q as usize; let g = t.g[q]; if q >= total { end = q; break } let k = q % n; if fq as f32 > (g + h(k)) * 256. + 1. { continue } t.pops += 1;
                if !u.plane && t.goal[q] == cur { end = q; break }
                let l = q / n; let (x, y) = (k % self.nx, k / self.nx); let from = t.par[q]; let dp = self.dir[l];
                for d in 0..8usize { if from < 8 { let turn = (d as i32 - from as i32).rem_euclid(8); if (3..=5).contains(&turn) { continue } }
                    let (a, b) = (x as i32 + DX[d], y as i32 + DY[d]); if a < t.only[0] || b < t.only[1] || a > t.only[2] || b > t.only[3] || a >= self.nx as i32 || b >= self.ny as i32 { continue } let m = l * n + b as usize * self.nx + a as usize;
                    let s = st[m]; if s != FREE && s != ids { continue }
                    let step = match d { 0 | 4 => dp[0], 2 | 6 => dp[1], _ => 0.7071 * (dp[0] + dp[1]) };
                    let o = if !nk.is_empty() && nk[m] == 1 { slim[m].load(Relaxed) } else { occ[m].load(Relaxed) };
                    let f = foreign(o, id); let mut c = 1. + self.hist[m].load(Relaxed) as f32 * 0.0625 + f as f32 * pres;
                    if !self.soft.is_empty() { c += 1.5 * foreign(self.soft[m].load(Relaxed), id) as f32 } if !self.bias.is_empty() { c += self.bias[m] as f32 * 0.125 }
                    if near2 && u.pull.contains(&(m as u32)) { c *= 0.4 } if area && f == 0 && o > 0 { c *= 0.3 } let ng = g + step * c + if from < 8 && from as usize != d { 0.15 } else { 0. };
                    if t.st[m] != cur || ng < t.g[m] - 1e-4 { t.st[m] = cur; t.g[m] = ng; t.par[m] = d as u8; t.heap.push((std::cmp::Reverse(((ng + h(m % n)) * 256.) as u32), m as u32)) }
                }
                if from >= 8 && from != 255 || dear == f32::INFINITY { continue }
                let s = sv[k]; if s != FREE && s != ids { continue }
                let near_own = |k: usize| { let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); vias.iter().any(|&v| { let v = v as usize; let (a, b) = ((v % self.nx) as i32 - x, (v / self.nx) as i32 - y); (a, b) != (0, 0) && a.abs() < 40 && b.abs() < 40 && hh > 1 && dvh.contains(&(a, b)) }) };
                let ow = self.own[k].load(Relaxed); let shared = ow > 0 && foreign(ow, id) == 0; let fv = foreign(ov[k].load(Relaxed), id).max(oh[k].load(Relaxed).saturating_sub(ow >> 24)); let vc = dear * if shared && fv == 0 { 2. } else { self.via * (1. + self.hv[k].load(Relaxed) as f32 * 0.0625 + fv as f32 * pres) + self.vbias[k] as f32 };
                if u.plane { if u.any || self.land.iter().enumerate().any(|(j, m)| m[k] == ids || (u.loose >> j & 1 == 1 && m[k] == self.gnd)) { let m = total + k; let ng = g + vc; if t.st[m] != cur || ng < t.g[m] { t.st[m] = cur; t.g[m] = ng; t.par[m] = 8 + l as u8; t.heap.push((std::cmp::Reverse((ng * 256.) as u32), m as u32)) } } }
                if nl > 1 && !near_own(k) { for j in 0..nl { if j == l || (u.lay != 0 && u.lay >> j & 1 == 0) { continue } let m = j * n + k; let s = st[m]; if s != FREE && s != ids { continue } let ng = g + vc * if u.plane { 2. } else { 1. }; if t.st[m] != cur || ng < t.g[m] - 1e-4 { t.st[m] = cur; t.g[m] = ng; t.par[m] = 8 + l as u8; t.heap.push((std::cmp::Reverse(((ng + h(k)) * 256.) as u32), m as u32)) } } }
            }
            if end == usize::MAX { if area && t.lax { t.missed += 1; continue } return None }
            len += t.g[end]; let mut path = vec![]; let mut q = end;
            loop { let p = t.par[q]; let k = q % n; if q < total { path.push(q as u32) } if p == 255 { break }
                if p >= 8 { vias.push(k as u32); q = (p as usize - 8) * n + k } else { q = (q as i64 - (DY[p as usize] as i64 * self.nx as i64 + DX[p as usize] as i64)) as usize } }
            path.reverse(); if u.plane { paths.push(path); break }
            for &q in &path { let k = q as usize % n; let r = [(k % self.nx) as i32, (k / self.nx) as i32, (k % self.nx) as i32, (k / self.nx) as i32]; for &j in &left { near[j] = near[j].min(gap(r, tb[j])) } }
            tree.extend(&path); tree.extend(&u.terms[goal]); if path.len() > 1 || u.terms.len() == 2 { paths.push(path) } else if spot.is_empty() { spot = path }
            for &j in &left { near[j] = near[j].min(gap(tb[goal], tb[j])) }
        }
        // points of an area that all touch are one spot: it still stands for the copper around it
        if area && paths.is_empty() && !spot.is_empty() { paths.push(spot) }
        vias.sort(); vias.dedup(); Some((paths, vias, len))
    }
    fn stamp(&self, t: &mut Thr, u: &mut Unit) { self.shape(t, u); self.count(u, true) }
    fn shape(&self, t: &mut Thr, u: &mut Unit) {      // which nodes this unit's copper blocks, per class; then count it in
        let nc = self.cls.len(); let (nv, vk) = (self.vcl.len(), self.vk(u.net)); u.cells = vec![vec![]; nc]; u.vc = vec![vec![]; nv]; u.hc = vec![vec![]; nv]; u.sc.clear(); let n = self.n; let (nx, ny) = (self.nx as i32, self.ny as i32);
        let mut nodes: Vec<u32> = u.paths.iter().flatten().copied().collect(); nodes.sort(); nodes.dedup();
        let fill = |t: &mut Thr, out: &mut Vec<u32>, l: usize, k: usize, d: &Vec<(i32, i32)>| { let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); for &(a, b) in d { let (p, q) = (x + a, y + b); if p >= 0 && q >= 0 && p < nx && q < ny { let m = l * n + (q * nx + p) as usize; if t.mark[m] != t.mk { t.mark[m] = t.mk; out.push(m as u32) } } } };
        let as_laid = |q: u32| self.laid(u.cls, q as usize);
        for b in 0..nc { t.mk += 1; let mut out = vec![]; for &q in &nodes { fill(t, &mut out, q as usize / n, q as usize % n, &self.dt[as_laid(q)][b]) } for &v in &u.vias { for l in 0..self.nl { fill(t, &mut out, l, v as usize, &self.dtv[vk][b]) } } u.cells[b] = out }
        for w in 0..nv {      // where a via of each size may no longer stand
            t.mk += 1; let mut out = vec![]; for &q in &nodes { fill(t, &mut out, 0, q as usize % n, &self.dtv[w][u.cls]) } for &v in &u.vias { fill(t, &mut out, 0, v as usize, &self.dvv[vk][w]) } u.vc[w] = out;
            for &v in &u.vias { t.mk += 1; fill(t, &mut u.hc[w], 0, v as usize, &self.dvh[vk][w]) } }
        if !self.soft.is_empty() && u.want > 0. { t.mk += 1; let d = disc(u.want, self.p); let mut out = vec![]; for &q in &nodes { fill(t, &mut out, q as usize / n, q as usize % n, &d) } u.sc = out }
    }
    fn count(&self, u: &Unit, add: bool) { let v = (1 << 24) + tag((u.net + 1) as u32); let f = |a: &AtomicU32| { if add { a.fetch_add(v, Relaxed); } else { a.fetch_sub(v, Relaxed); } };
        for (b, c) in u.cells.iter().enumerate() { for &m in c { f(&self.occ[b][m as usize]) } } for (w, c) in u.vc.iter().enumerate() { for &m in c { f(&self.ov[w][m as usize]) } } for &m in &u.sc { f(&self.soft[m as usize]) } for &m in &u.vias { f(&self.own[m as usize]) } for (w, c) in u.hc.iter().enumerate() { for &m in c { if add { self.oh[w][m as usize].fetch_add(1, Relaxed); } else { self.oh[w][m as usize].fetch_sub(1, Relaxed); } } } }
    fn clash(&self, u: &Unit, mark: bool) -> usize { let id = (u.net + 1) as u32; let mut c = 0;
        for p in &u.paths { for &q in p { if foreign(self.seen(u.cls, q as usize), id) > 0 { c += 1; if mark { let h = &self.hist[q as usize]; if h.load(Relaxed) < 60000 { h.fetch_add(12, Relaxed); } } } } }
        let vk = self.vk(u.net); for &v in &u.vias { if foreign(self.ov[vk][v as usize].load(Relaxed), id) > 0 || self.oh[vk][v as usize].load(Relaxed) > self.own[v as usize].load(Relaxed) >> 24 { c += 1; if mark { let h = &self.hv[v as usize]; if h.load(Relaxed) < 60000 { h.fetch_add(8, Relaxed); } } } } c }
    /// Every unit of `order` that overlaps, has no way or was asked to move is laid anew, by at most `busy` threads. -> (laid, steps)
    fn lay_all(&self, us: &mut [Unit], order: &[usize], th: &mut [Thr], busy: usize, first: bool) -> (usize, u64) {
        let next = AtomicUsize::new(0); let done = AtomicUsize::new(0); let pops = AtomicU64::new(0); let busy = busy.min(order.len()).clamp(1, th.len());
        { let slots: Vec<std::sync::Mutex<&mut Unit>> = us.iter_mut().map(std::sync::Mutex::new).collect(); let e: &Eng = self; let (next, slots, done, pops) = (&next, &slots, &done, &pops);
          std::thread::scope(|s| { for t in th.iter_mut().take(busy) { s.spawn(move || { t.pops = 0; loop { let i = next.fetch_add(1, Relaxed); if i >= order.len() { break } let mut u = slots[order[i]].lock().unwrap();
            if !first { if !std::mem::take(&mut u.shove) && u.sealed == 0 && e.clash(&u, false) == 0 { continue } e.count(&u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear() }
            // a net laid as planned is on the maps already; a plan that only leads does so for this one search
            let led = if first { std::mem::take(&mut u.warm) } else { 0 }; if led == 1 { continue }
            done.fetch_add(1, Relaxed);
            // without a way a unit is tried again one step narrower; the tries are counted anew at every step, so the last step gets its own
            match e.route(t, &u) { Some((p, v, l)) => { u.paths = p; u.vias = v; u.len = l; u.sealed = 0; u.rows = false } None => { u.paths.clear(); u.vias.clear(); u.sealed += 1; if let Some(a) = u.alt.take() { u.cls = a; u.alt = e.lower.get(a).copied().filter(|&b| b != a && !u.plane); u.sealed = 1 } } } if led == 2 { u.pull.clear() } e.stamp(t, &mut u) } pops.fetch_add(t.pops, Relaxed); }); } }); }
        (done.into_inner(), pops.into_inner())
    }
    /// The units of `order` that overlap now, by jam: two that overlap in the same or in neighbouring squares of 16 grid steps are one jam.
    fn jammed(&self, us: &[Unit], order: &[usize]) -> Vec<Vec<usize>> {
        let mut at: HashMap<(usize, usize), Vec<usize>> = HashMap::new(); let mut hit = vec![];
        for &i in order { let u = &us[i]; if u.sealed > 0 { continue } let id = (u.net + 1) as u32; let vk = self.vk(u.net); let n = hit.len(); let mut any = false;
            for m in u.paths.iter().flatten().filter(|&&m| foreign(self.seen(u.cls, m as usize), id) > 0).map(|&m| m as usize % self.n).chain(u.vias.iter().filter(|&&v| foreign(self.ov[vk][v as usize].load(Relaxed), id) > 0 || self.oh[vk][v as usize].load(Relaxed) > self.own[v as usize].load(Relaxed) >> 24).map(|&v| v as usize)) {
                any = true; let v = at.entry((m % self.nx / 16, m / self.nx / 16)).or_default(); if v.last() != Some(&n) { v.push(n) } }
            if any { hit.push(i) } }
        let mut up: Vec<usize> = (0..hit.len()).collect(); fn top(up: &mut [usize], mut i: usize) -> usize { while up[i] != i { up[i] = up[up[i]]; i = up[i] } i }
        for (&(x, y), v) in &at { for (a, b) in [(0, 0), (1, 0), (0, 1), (1, 1)] { if let Some(w) = at.get(&(x + a, y + b)) { for &z in v.iter().chain(w) { let (p, q) = (top(&mut up, v[0]), top(&mut up, z)); let (p, q) = (p.min(q), p.max(q)); up[q] = p } } } }
        let mut by: HashMap<usize, Vec<usize>> = HashMap::new(); for n in 0..hit.len() { let r = top(&mut up, n); by.entry(r).or_default().push(hit[n]) }
        let mut out: Vec<(usize, Vec<usize>)> = by.into_iter().collect(); out.sort(); out.into_iter().map(|w| w.1).collect()
    }
    /// The nodes where `u` runs at the distance of a pair along `m`, its twin.
    fn beside(&self, u: &Unit, m: &Unit) -> std::collections::HashSet<u32> {
        let (r0, r1) = (u.want, u.want + 1.45 * self.p); let k = (r1 / self.p).ceil() as i32; let mut far = std::collections::HashSet::new(); let mut bad = std::collections::HashSet::new();
        for y in -k..=k { for x in -k..=k { let d = ((x * x + y * y) as f32).sqrt() * self.p; if d > r1 { continue } let t = if d < r0 - 0.001 { &mut bad } else { &mut far }; for &q in m.paths.iter().flatten() { let k = q as usize % self.n; let (a, b) = ((k % self.nx) as i32 + x, (k / self.nx) as i32 + y); if a >= 0 && b >= 0 && a < self.nx as i32 && b < self.ny as i32 { t.insert((q as usize / self.n * self.n) as u32 + (b * self.nx as i32 + a) as u32); } } } }
        for b in bad { far.remove(&b); } far
    }
    /// Another state of all units in place of this one, on the maps too.
    fn swap(&self, us: &mut Vec<Unit>, old: Vec<Unit>) { for u in us.iter().filter(|u| !u.fixed) { self.count(u, false) } *us = old; for u in us.iter().filter(|u| !u.fixed) { self.count(u, true) } }
    /// Overlapping units and overlapping places of the whole board.
    fn faults(&self, us: &[Unit]) -> (usize, usize) { us.iter().filter(|u| !u.fixed).map(|u| self.clash(u, false)).filter(|&k| k > 0).fold((0, 0), |a, k| (a.0 + 1, a.1 + k)) }
    /// What of a unit lies in the square `w` (grid steps), taken out of it: the unit without it, and per connected piece a unit that asks
    /// for the same connections again (to the cut ends and to the pads the piece touched). None = nothing in there that can be laid again.
    fn cut(&self, u: &Unit, w: [i32; 4], only: [i32; 4]) -> Option<(Unit, Vec<Unit>)> {
        let n = self.n; let at = |b: [i32; 4], m: u32| { let k = m as usize % n; let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); x >= b[0] && y >= b[1] && x <= b[2] && y <= b[3] };
        let part = |terms: Vec<Vec<u32>>, cap: Option<usize>| Unit { net: u.net, cls: u.cls, terms, plane: u.plane, any: u.any, want: u.want, loose: u.loose, lay: u.lay, cap, mate: usize::MAX, ..Default::default() };
        let mut rest = part(vec![], None); if !u.paths.iter().flatten().chain(u.vias.iter()).any(|&m| at(w, m)) { return None }
        if u.plane { if !u.terms[0].iter().any(|&m| at(only, m)) || !u.paths.iter().flatten().chain(u.vias.iter()).all(|&m| at(only, m)) { return None } return Some((rest, vec![part(vec![u.terms[0].iter().copied().filter(|&m| at(only, m)).collect()], u.cap)])) }
        let mut runs: Vec<(Vec<u32>, Vec<u32>)> = vec![];      // nodes inside, cut ends
        for p in &u.paths { let mut i = 0; while i < p.len() { let a = i; let inside = at(w, p[i]); while i < p.len() && at(w, p[i]) == inside { i += 1 }
            if inside { let mut ends = vec![]; if a > 0 { ends.push(p[a - 1]) } if i < p.len() { ends.push(p[i]) } runs.push((p[a..i].to_vec(), ends)) } else if i - a > 1 { rest.paths.push(p[a..i].to_vec()) } } }
        rest.vias = u.vias.iter().copied().filter(|&v| !at(w, v)).collect(); let cap = u.cap.map(|c| c.saturating_sub(rest.vias.len()));
        let mut up: Vec<usize> = (0..runs.len() + u.terms.len()).collect(); fn top(up: &mut [usize], mut i: usize) -> usize { while up[i] != i { up[i] = up[up[i]]; i = up[i] } i }
        let mut who: HashMap<u32, usize> = HashMap::new(); for (i, r) in runs.iter().enumerate() { for &m in &r.0 { let o = *who.entry(m).or_insert(i); let (a, b) = (top(&mut up, o), top(&mut up, i)); up[a] = b } }
        let mut met = vec![false; u.terms.len()]; for (j, v) in u.terms.iter().enumerate() { for m in v { if let Some(&o) = who.get(m) { met[j] = true; let (a, b) = (top(&mut up, o), top(&mut up, runs.len() + j)); up[a] = b } } }
        let mut by: HashMap<usize, Vec<Vec<u32>>> = HashMap::new();
        for (i, r) in runs.iter().enumerate() { let g = top(&mut up, i); let v = by.entry(g).or_default(); for &e in &r.1 { if !v.iter().any(|t| t[..] == [e]) { v.push(vec![e]) } } }
        for (j, v) in u.terms.iter().enumerate() { if met[j] { let g = top(&mut up, runs.len() + j); by.entry(g).or_default().push(v.iter().copied().filter(|&m| at(only, m)).collect()) } }
        let mut k: Vec<_> = by.into_iter().filter(|g| g.1.len() > 1).collect(); k.sort(); let parts: Vec<Unit> = k.into_iter().map(|g| part(g.1, cap)).collect(); if parts.is_empty() { None } else { Some((rest, parts)) }
    }
    /// The last jams: a few lanes in the wrong order, which no unit leaves alone. All copper in a square round a place of a jam is taken up
    /// and laid again between the ends the square cuts, in another order; the outcome stays when no more units overlap in the square than
    /// before, else the old copper comes back. Outcomes as good as before stay too: that is how the search leaves a dead end. Every thread
    /// has a square of its own at any time, and no two of them share room. A net laid first (RF) may move too, within its limit of vias
    /// and little longer than it was.
    fn mend(&mut self, us: &mut Vec<Unit>, th: &mut [Thr], until: Instant, tag: &str) -> usize {
        struct Pool { us: Vec<Unit>, busy: Vec<[i32; 4]>, new: Vec<bool>, sd: u32, tries: usize, took: usize, last: usize, low: usize, end: bool }
        let first = self.faults(us); if first.0 == 0 { return 0 } let t0 = Instant::now(); let before = us.clone(); println!("{tag} mend: {} units in conflict", first.0);
        let all: Vec<usize> = (0..us.len()).filter(|&i| !us[i].fixed).collect(); let far = |d: &Vec<Vec<Vec<(i32, i32)>>>| d.iter().flatten().flatten().map(|o| o.0.abs().max(o.1.abs())).max().unwrap_or(0); let reach = far(&self.dt).max(far(&self.dtv)).max(far(&self.dvv)).max(far(&self.dvh));
        let n_ = us.len(); let pool = std::sync::Mutex::new(Pool { us: std::mem::take(us), busy: vec![], new: vec![false; n_], sd: self.seed.wrapping_mul(7919).wrapping_add(2), tries: 0, took: 0, last: 0, low: first.0, end: false });
        let (me, pool_, all_, first_): (&Eng, _, &Vec<usize>, &Vec<Unit>) = (self, &pool, &all, &before); let wide = |b: [i32; 4], m: i32| [b[0] - m, b[1] - m, b[2] + m, b[3] + m];
        let inside = |b: &[i32; 4], k: usize| { let (x, y) = ((k % me.nx) as i32, (k / me.nx) as i32); x >= b[0] && y >= b[1] && x <= b[2] && y <= b[3] };
        std::thread::scope(|s| { for t in th.iter_mut() { s.spawn(move || { let nap = || std::thread::sleep(std::time::Duration::from_millis(1)); loop {
            let mut g = pool_.lock().unwrap(); let patience = (PATIENCE * g.low / 8).max(PATIENCE).min(60.max(4 * all_.len()));
            if g.end || g.tries >= g.last + patience || Instant::now() > until { g.end = true; break }
            // every unit in conflict has the same chance, however long its jam is
            let mut spots: Vec<Vec<usize>> = vec![]; for &i in all_ { let u = &g.us[i]; let id = (u.net + 1) as u32; let vk = me.vk(u.net); let mut v: Vec<usize> = u.paths.iter().flatten().filter(|&&m| foreign(me.seen(u.cls, m as usize), id) > 0).map(|&m| m as usize % me.n).collect(); v.extend(u.vias.iter().filter(|&&v| foreign(me.ov[vk][v as usize].load(Relaxed), id) > 0 || me.oh[vk][v as usize].load(Relaxed) > me.own[v as usize].load(Relaxed) >> 24).map(|&v| v as usize)); if !v.is_empty() { spots.push(v) } }
            if !g.busy.is_empty() { for v in spots.iter_mut() { v.retain(|&k| !g.busy.iter().any(|b| inside(&wide(*b, reach), k))) } spots.retain(|v| !v.is_empty()) } if spots.is_empty() { if g.busy.is_empty() { g.end = true; break } drop(g); nap(); continue }
            g.sd = g.sd.wrapping_add(1); let sd = g.sd; let rad = ([0.8f32, 1.4, 2.2, 3.5, 5.][(jitter(sd, 3) * 5.) as usize] / me.p) as i32; let v = &spots[(jitter(sd, 2) * spots.len() as f32) as usize]; let c = v[(jitter(sd, 6) * v.len() as f32) as usize];
            let (cx, cy) = ((c % me.nx) as i32 + ((jitter(sd, 4) - 0.5) * rad as f32) as i32, (c / me.nx) as i32 + ((jitter(sd, 5) - 0.5) * rad as f32) as i32); let w = [cx - rad, cy - rad, cx + rad, cy + rad]; let only = wide(w, 4); let a = wide(only, 2 * reach);
            if g.busy.iter().any(|b| a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3]) { drop(g); nap(); continue }
            let mut out = vec![]; let mut ps: Vec<Unit> = vec![]; let mut old = vec![]; for &i in all_ { if let Some((rest, v)) = me.cut(&g.us[i], w, only) { let a = ps.len(); ps.extend(v); old.push(me.part(&g.us[i], &wide(w, 2 * reach))); out.push((i, me.part(&rest, &wide(w, 2 * reach)), a, ps.len())) } }
            g.tries += 1; if ps.is_empty() { continue } let ids: Vec<usize> = out.iter().map(|o| o.0).collect(); g.busy.push(only); drop(g);
            let hits = |u: &Unit| { let id = (u.net + 1) as u32; let vk = me.vk(u.net); u.paths.iter().flatten().any(|&m| inside(&only, m as usize % me.n) && foreign(me.seen(u.cls, m as usize), id) > 0) || u.vias.iter().any(|&v| inside(&only, v as usize) && (foreign(me.ov[vk][v as usize].load(Relaxed), id) > 0 || me.oh[vk][v as usize].load(Relaxed) > me.own[v as usize].load(Relaxed) >> 24)) };
            let was = old.iter().filter(|u| hits(u)).count();
            // only the copper that goes is taken off the maps: a unit may be at work in another square at the same time
            for u in old.iter_mut() { me.shape(t, u) } for o in out.iter_mut() { me.shape(t, &mut o.1) } let gone: Vec<Unit> = old.iter().zip(&out).map(|(u, o)| me.less(t, u, &o.1)).collect(); for u in &gone { me.count(u, false) }
            let won = me.again(sd, only, &out, &mut ps, &old, t, until); let mut come: Vec<Unit> = vec![]; let mut now = usize::MAX;
            if won { let new: Vec<Unit> = out.iter().map(|(_, rest, a, b)| { let mut u = Unit { net: rest.net, cls: rest.cls, want: rest.want, paths: rest.paths.clone(), vias: rest.vias.clone(), ..Default::default() }; for p in &ps[*a..*b] { u.paths.extend(p.paths.iter().cloned()); u.vias.extend(&p.vias) } u.vias.sort(); u.vias.dedup(); me.shape(t, &mut u); u }).collect();
                come = new.iter().zip(&out).map(|(u, o)| me.less(t, u, &o.1)).collect(); for u in &come { me.count(u, true) } now = new.iter().filter(|u| hits(u)).count() }
            let mut g = pool_.lock().unwrap(); let mut good = false;
            if now <= was { let whole: Vec<(usize, Unit)> = out.iter().map(|(i, _, a, b)| { let mut u = Unit { mate: g.us[*i].mate, even: g.us[*i].even, ..Default::default() }; if let Some((rest, _)) = me.cut(&g.us[*i], w, only) { u.paths = rest.paths; u.vias = rest.vias } for p in &ps[*a..*b] { u.paths.extend(p.paths.iter().cloned()); u.vias.extend(&p.vias) } u.vias.sort(); u.vias.dedup(); (*i, u) }).collect();
                good = whole.iter().all(|(i, u)| { let o = &first_[*i]; if o.cap.map_or(false, |c| u.vias.len() > c) || (o.stay && me.long(u) > me.long(&g.us[*i]).max(1.1 * me.long(o) + 1.)) { return false } if u.mate == usize::MAX { return true } let m = whole.iter().find(|q| q.0 == u.mate).map_or(&g.us[u.mate], |q| &q.1); (me.long(u) - me.long(m)).abs() <= (me.long(&g.us[*i]) - me.long(&g.us[u.mate])).abs().max(u.even) });
                if good { g.took += 1; for (i, u) in whole { g.us[i].paths = u.paths; g.us[i].vias = u.vias; g.new[i] = true } } }
            if !good { for u in &come { me.count(u, false) } for u in &gone { me.count(u, true) } }
            let k = g.busy.iter().position(|b| *b == only).unwrap(); g.busy.swap_remove(k); let _ = &ids;
            if good && now < was { g.last = g.tries; let left = me.faults(&g.us).0; if left < g.low { if left * 20 < g.low * 19 || left < 10 { println!("{tag} mend: about {left} in conflict after {} tries {:.1} s", g.tries, t0.elapsed().as_secs_f32()); g.low = left } } }
        } t.pres = None; t.only = [0, 0, i32::MAX, i32::MAX] }); } });
        let mut p = pool.into_inner().unwrap(); for i in 0..n_ { if p.new[i] { self.shape(&mut th[0], &mut p.us[i]) } } *us = p.us; let mut now = self.faults(us); if now.0 > first.0 { self.swap(us, before); now = first }
        println!("{tag} mend: {} units in conflict after {} tries, {} taken, {:.1} s", now.0, p.tries, p.took, t0.elapsed().as_secs_f32()); now.0
    }
    /// What of a unit lies in the square `b`: its nodes and vias there, without its maps.
    fn part(&self, u: &Unit, b: &[i32; 4]) -> Unit { let ok = |m: u32| { let k = m as usize % self.n; let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); x >= b[0] && y >= b[1] && x <= b[2] && y <= b[3] };
        Unit { net: u.net, cls: u.cls, want: u.want, mate: u.mate, even: u.even, paths: vec![u.paths.iter().flatten().copied().filter(|&m| ok(m)).collect()], vias: u.vias.iter().copied().filter(|&v| ok(v)).collect(), ..Default::default() } }
    /// The maps of `u` without what `r`, the same unit with less copper, covers too.
    fn less(&self, t: &mut Thr, u: &Unit, r: &Unit) -> Unit { let mut sub = |a: &[Vec<u32>], b: &[Vec<u32>]| -> Vec<Vec<u32>> { a.iter().zip(b).map(|(a, b)| { t.mk += 1; for &m in b { t.mark[m as usize] = t.mk } a.iter().copied().filter(|&m| t.mark[m as usize] != t.mk).collect() }).collect() };
        let (cells, vc) = (sub(&u.cells, &r.cells), sub(&u.vc, &r.vc)); let kept: Vec<bool> = u.vias.iter().map(|v| r.vias.contains(v)).collect();
        // one disc of holes after the other, in the order of the vias
        let hc = (0..u.hc.len()).map(|w| { let vk = self.vk(u.net); let mut out = vec![]; for (&v, _) in u.vias.iter().zip(&kept).filter(|q| !q.1) { let (x, y) = ((v as usize % self.nx) as i32, (v as usize / self.nx) as i32); for &(a, b) in &self.dvh[vk][w] { let (p, q) = (x + a, y + b); if p >= 0 && q >= 0 && p < self.nx as i32 && q < self.ny as i32 { out.push((q * self.nx as i32 + p) as u32) } } } out }).collect();
        Unit { net: u.net, cls: u.cls, cells, vc, hc, vias: u.vias.iter().zip(&kept).filter(|q| !q.1).map(|q| *q.0).collect(), ..Default::default() } }
    fn long(&self, u: &Unit) -> f32 { u.paths.iter().flat_map(|p| p.windows(2)).map(|w| { let (a, b) = (w[0] as usize % self.n, w[1] as usize % self.n); let (x, y) = ((a % self.nx) as f32 - (b % self.nx) as f32, (a / self.nx) as f32 - (b / self.nx) as f32); x.hypot(y) }).sum::<f32>() * self.p }
    /// One square of `mend`: its pieces are laid until none overlaps. Leaves nothing of them on the maps.
    /// -> whether every piece found a way.
    fn again(&self, sd: u32, only: [i32; 4], out: &[(usize, Unit, usize, usize)], ps: &mut [Unit], old: &[Unit], t: &mut Thr, until: Instant) -> bool {
        t.pops = 0; let mut won = true;
        let of: Vec<usize> = out.iter().enumerate().flat_map(|(o, v)| (v.2..v.3).map(move |_| o)).collect(); let twin: Vec<usize> = old.iter().map(|u| out.iter().position(|q| q.0 == u.mate).unwrap_or(usize::MAX)).collect();
        for y in only[1].max(0)..=only[3].min(self.ny as i32 - 1) { for x in only[0].max(0)..=only[2].min(self.nx as i32 - 1) { let k = y as usize * self.nx + x as usize; self.hv[k].store(0, Relaxed); for l in 0..self.nl { self.hist[l * self.n + k].store(0, Relaxed) } } }
        let mut s: Vec<usize> = (0..ps.len()).collect(); s.sort_by(|&a, &b| jitter(sd, a + 10).partial_cmp(&jitter(sd, b + 10)).unwrap()); let mut pres = 1.; t.only = only;
        'rounds: for round in 0..25 { let mut hit = 0; for &a in &s { if round > 0 { if self.clash(&ps[a], true) == 0 { continue } self.count(&ps[a], false) } hit += 1; t.pres = Some(pres);
                let m = twin[of[a]]; ps[a].pull.clear(); if m != usize::MAX { let v = Unit { paths: (out[m].2..out[m].3).flat_map(|b| ps[b].paths.iter().cloned()).collect(), ..Default::default() }; if !v.paths.is_empty() { ps[a].pull = self.beside(&ps[a], &v) } }
                match self.route(t, &ps[a]) { Some((p, v, _)) => { ps[a].paths = p; ps[a].vias = v; self.stamp(t, &mut ps[a]) } None => { ps[a].cells.clear(); ps[a].vc.clear(); ps[a].hc.clear(); ps[a].sc.clear(); ps[a].vias.clear(); won = false; break 'rounds } } }
            if hit == 0 || Instant::now() > until || t.pops > 1_500_000 { break } pres *= 1.35; let k = (jitter(sd, 50 + round) * s.len() as f32) as usize; s.rotate_left(k) }
        for p in ps.iter() { self.count(p, false) } won
    }
    // all units at once: copper may overlap at first, overlap gets dearer until none is left
    fn negotiate(&mut self, us: &mut Vec<Unit>, threads: usize, iters: usize, steps: u64, until: Instant, tag: &str, again: Option<Vec<usize>>) -> usize {
        let mut order: Vec<usize> = (0..us.len()).filter(|&i| !us[i].fixed && !us[i].stay).collect(); let seed = self.seed; let key = |i: usize| us[i].len * (1. + 0.3 * jitter(seed, i)); order.sort_by(|&a, &b| key(a).partial_cmp(&key(b)).unwrap());
        let mut th: Vec<Thr> = (0..threads).map(|_| { let mut t = Thr::new(self); t.lax = true; t }).collect(); let on = again.is_some(); match again { Some(v) => { for &i in &v { us[i].shove = true } order = v; self.pres = 2. } None => for u in us.iter_mut() { if u.fixed || u.warm == 1 { self.stamp(&mut th[0], u) } } }
        let mut left = usize::MAX; let mut best = usize::MAX; let mut since = 0; let mut spent = 0u64; let t0 = Instant::now(); let mut kept: Option<(usize, Vec<Unit>)> = None; let mut starts = 0u32; let mut held: Option<(usize, Vec<Unit>)> = None; let mut from = if us.iter().any(|u| u.warm == 1) { 0 } else { 12 };
        for it in 0..iters { self.rounds += 1;
            if it > 0 && !on { let mut twin = vec![]; for i in 0..us.len() { let m = us[i].mate; if m == usize::MAX || us[i].fixed || (it > 1 && !order.contains(&i)) || (it == 1 && m > i) { continue } if it == 1 { us[i].shove = true; if !order.contains(&i) { order.push(i) } } twin.push((i, m)) }
                for (i, m) in twin { us[i].pull = self.beside(&us[i], &us[m]) } }
            // few units left: fewer threads, since units laid at the same moment do not see each other and swap places for ever
            let (mut done, mut pops) = self.lay_all(us, &order, &mut th, (order.len() / 8).max(1), it == 0 && !on);
            // twins with the same ends took the same way even so, round after round. Those that overlap now are laid once more: of the
            // units of one jam one after the other, each with the others in place; jams apart from each other at the same time
            if it > 2 { let jams = self.jammed(us, &order); if jams.iter().map(|j| j.len()).sum::<usize>() <= TWINS { for r in 0..jams.iter().map(|j| j.len()).max().unwrap_or(0) {
                let row: Vec<usize> = jams.iter().filter_map(|j| j.get(r).copied()).collect(); let (d, p) = self.lay_all(us, &row, &mut th, usize::MAX, false); done += d; pops += p } } }
            let mut bad = vec![]; let mut c = 0; let mut moved = vec![false; us.len()]; for &i in &order { moved[i] = true }
            // every unit, not only those just laid: three overlapping nets can hide one overlap from one of them (the sum of the ids fits), and it shows when the third has left
            for i in order.iter().copied().chain((0..us.len()).filter(|&i| !moved[i] && !us[i].fixed)) { let k = self.clash(&us[i], true); c += k; if k > 0 && !(us[i].stay && us[i].sealed == 0) { bad.push(i) } }
            // a wide track that stays in conflict round after round takes the next narrower class, as it does where no way exists at all:
            // a track that is too narrow is counted and said, a conflict is a board that cannot be made
            let mut hit = vec![false; us.len()]; for &i in &bad { hit[i] = true }
            for i in 0..us.len() { let u = &mut us[i]; if !hit[i] { u.stuck = 0; continue } u.stuck += 1;
                if u.stuck >= STUCK && !u.fixed { if let Some(a) = u.alt.take() { u.cls = a; u.alt = self.lower.get(a).copied().filter(|&b| b != a && !u.plane); u.stuck = 0; u.shove = true; best = usize::MAX } } }
            left = bad.len(); let sealed = us.iter().filter(|u| u.sealed > 0).count(); if it % 5 == 0 || left == 0 { println!("{tag} {it}: laid {} in conflict {left} ({c} places) sealed {sealed} pres {:.1} {:.1}M steps {:.1} s", done, self.pres, pops as f32 / 1e6, t0.elapsed().as_secs_f32()) }
            if left == 0 && it > 0 && !us.iter().any(|u| u.sealed > 0 && u.sealed < 3) { break } if left < best { best = left; since = 0 } else { since += 1 }
            // the best round of all starts is what counts in the end, also when the time runs out in a worse one
            if left > 0 && it > 0 && kept.as_ref().map_or(true, |k| worth(left, us) < k.0) { kept = Some((worth(left, us), us.clone())) }
            if Instant::now() > until { if left > 0 { CUT.store(true, Relaxed) } break } spent += pops; if spent > steps { break }
            // no fewer conflicts for sixty rounds: the search goes round in a circle. The first laying starts again twice, with nothing laid,
            // no memory of the jams and the units in another order; the best of the starts is what counts in the end
            // few enough left, and at most a quarter that would still take a narrower class: jam by jam from the best round; with what that leaves the rounds go on
            if it >= from && tag == "route" && left <= MEND && !us.iter().any(|u| !u.fixed && !u.stay && (1..3).contains(&u.sealed)) && 4 * bad.iter().filter(|&&i| us[i].alt.is_some() && us[i].sealed == 0).count() <= bad.len() { if let Some((n, old)) = kept.take() { if n < worth(left, us) { self.swap(us, old) } }
                left = self.mend(us, &mut th, until, tag); if left == 0 { break } if held.as_ref().map_or(true, |k| worth(left, us) < k.0) { held = Some((worth(left, us), us.clone())) } bad = (0..us.len()).filter(|&i| !us[i].fixed && !us[i].stay && self.clash(&us[i], false) > 0).collect(); from = it + 25 }
            if since > 60 { if on || starts >= 2 { break } starts += 1;
                for u in us.iter_mut().filter(|u| !u.fixed && !u.stay) { self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); u.shove = true; u.stuck = 0 }
                for h in self.hist.iter().chain(self.hv.iter()) { h.store(0, Relaxed) } self.pres = 0.5; best = usize::MAX; since = 0; let sd = self.seed + 1 + starts;
                order = (0..us.len()).filter(|&i| !us[i].fixed && !us[i].stay).collect(); order.sort_by(|&a, &b| jitter(sd, a).partial_cmp(&jitter(sd, b)).unwrap());
                println!("{tag} {it}: {left} left in conflict, start {starts} in another order"); continue }
            // every third round the price of an overlap is let down so that the neighbours of a jam can move; after thirty rounds only every
            // ninth: held low for ever, the last overlaps never get dear enough to be given up
            let k = it % bad.len().max(1); order = bad; if it >= 6 && it % 3 == 0 { let bin = |m: u32| { let k = m as usize % self.n; (k % self.nx / 24, k / self.nx / 24) }; let mut hot = std::collections::HashSet::new(); for &i in &order { let u = &us[i]; let id = (u.net + 1) as u32; for &m in u.paths.iter().flatten().filter(|&&m| foreign(self.seen(u.cls, m as usize), id) > 0).chain(u.vias.iter()) { let b = bin(m); for y in 0..3 { for x in 0..3 { hot.insert((b.0 + x, b.1 + y)); } } } }
                for i in 0..us.len() { if !us[i].fixed && !us[i].stay && !order.contains(&i) && us[i].paths.iter().flatten().chain(us[i].vias.iter()).any(|&m| { let b = bin(m); hot.contains(&(b.0 + 1, b.1 + 1)) }) { us[i].shove = true; order.push(i) } } if it < 30 { self.pres = self.pres.min(LET) } } order.rotate_left(k); for i in 0..us.len() { if us[i].sealed > 0 && us[i].sealed < 3 && !order.contains(&i) { order.push(i) } }
            self.pres = (self.pres * 1.3).min(30.)
        }
        for k in [kept, held] { if let Some((n, old)) = k { if n < worth(left, us) { self.swap(us, old); left = n % UNLAID } } } if left == 0 { CUT.store(false, Relaxed) }
        left
    }
}
/// Where the nets left in conflict overlap: one line per square of JAM mm and layer, the worst first, with the nets that meet there.
const JAM: f32 = 2.5;
fn jams(e: &Eng, us: &[Unit], q: &Input, sl: &[usize]) {
    let mut at: HashMap<(usize, usize, usize), (usize, std::collections::BTreeSet<&str>)> = HashMap::new();
    let bin = |k: usize| (((k % e.nx) as f32 * e.p / JAM) as usize, ((k / e.nx) as f32 * e.p / JAM) as usize);
    for u in us.iter().filter(|u| u.net < q.nets.len()) { let id = (u.net + 1) as u32; let vk = e.vk(u.net);
        for &m in u.paths.iter().flatten().filter(|&&m| foreign(e.seen(u.cls, m as usize), id) > 0) { let (x, y) = bin(m as usize % e.n); let d = at.entry((m as usize / e.n, x, y)).or_default(); d.0 += 1; d.1.insert(&q.nets[u.net].name); }
        for &v in u.vias.iter().filter(|&&v| foreign(e.ov[vk][v as usize].load(Relaxed), id) > 0) { let (x, y) = bin(v as usize); let d = at.entry((e.nl, x, y)).or_default(); d.0 += 1; d.1.insert(&q.nets[u.net].name); } }
    let mut rows: Vec<_> = at.into_iter().collect(); rows.sort_by(|a, b| b.1.0.cmp(&a.1.0).then(a.0.cmp(&b.0)));
    for ((l, x, y), (c, nets)) in rows { println!("jam {:.1} {:.1} {} {c} {}", e.o[0] + (x as f32 + 0.5) * JAM, e.o[1] + (y as f32 + 0.5) * JAM, if l < e.nl { q.layers[sl[l]].name.as_str() } else { "via" }, nets.into_iter().collect::<Vec<_>>().join(" ")) }
}
// ------------------------------------------------------------------ outlines of a cell mask
fn outlines(e: &Eng, m: &dyn Fn(usize) -> bool) -> Vec<Vec<P2>> {
    let (nx, ny) = (e.nx as i32, e.ny as i32); let on = |x: i32, y: i32| x >= 0 && y >= 0 && x < nx && y < ny && m((y * nx + x) as usize); let mut es: HashMap<(i32, i32), Vec<(i32, i32)>> = HashMap::new();
    for y in 0..ny { for x in 0..nx { if on(x, y) { if !on(x, y - 1) { es.entry((x, y)).or_default().push((x + 1, y)) } if !on(x + 1, y) { es.entry((x + 1, y)).or_default().push((x + 1, y + 1)) } if !on(x, y + 1) { es.entry((x + 1, y + 1)).or_default().push((x, y + 1)) } if !on(x - 1, y) { es.entry((x, y + 1)).or_default().push((x, y)) } } } }
    let mut keys: Vec<_> = es.keys().copied().collect(); keys.sort(); let mut r = vec![];
    for s in keys { while es.get(&s).map_or(false, |v| !v.is_empty()) { let mut lp = vec![s]; let mut c = s; let mut d = (0, 0);
        loop { let v = es.get_mut(&c).unwrap(); let i = if v.len() > 1 { v.iter().position(|q| { let f = (q.0 - c.0, q.1 - c.1); d.0 * f.1 - d.1 * f.0 > 0 }).unwrap_or(0) } else { 0 }; let q = v.swap_remove(i); let f = (q.0 - c.0, q.1 - c.1); if f == d { lp.pop(); } lp.push(q); d = f; c = q; if c == s { break } }
        lp.pop(); let ar: i64 = (0..lp.len()).map(|i| { let (a, b) = (lp[i], lp[(i + 1) % lp.len()]); a.0 as i64 * b.1 as i64 - b.0 as i64 * a.1 as i64 }).sum(); if ar > 0 { r.push(lp.iter().map(|q| [e.o[0] + (q.0 as f32 - 0.5) * e.p, e.o[1] + (q.1 as f32 - 0.5) * e.p]).collect()) } } }
    r
}
fn perimeter(p: &[P2]) -> f32 { (0..p.len()).map(|a| { let (u, v) = (p[a], p[(a + 1) % p.len()]); (u[0] - v[0]).hypot(u[1] - v[1]) }).sum() }
fn parea(p: &[P2]) -> f32 { (0..p.len()).map(|i| { let (a, b) = (p[i], p[(i + 1) % p.len()]); a[0] * b[1] - b[0] * a[1] }).sum::<f32>().abs() / 2. }

/// Nets with layers of their own or a limit of vias (RF) are laid first, among themselves, and stay: the others go around them.
/// One that cannot be laid beside the others of its kind is left open.
fn ruled_first(e: &mut Eng, us: &mut [Unit], threads: usize, iters: usize, until: Instant) {
    let ruled = |u: &Unit| !u.plane && !u.fixed && u.mate == usize::MAX && (u.cap.is_some() || u.lay != 0);
    let at: Vec<usize> = (0..us.len()).filter(|&i| ruled(&us[i])).collect(); if at.is_empty() { return }
    let pres = e.pres; let mut first: Vec<Unit> = at.iter().map(|&i| us[i].clone()).collect();
    e.negotiate(&mut first, threads, iters, u64::MAX, until, "ruled", None); e.pres = pres;
    // two of them that cannot both be laid within their rules: the one with the most places in conflict is taken up and stays open,
    // counted and named with the nets without a way, until the rest lies free. A conflict left here would stand to the end.
    while let Some((_, i)) = (0..first.len()).map(|i| (e.clash(&first[i], false), i)).max().filter(|w| w.0 > 0) {
        let u = &mut first[i]; e.count(u, false);
        u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); u.sealed = 3;
    }
    for h in e.hist.iter().chain(e.hv.iter()) { h.store(0, Relaxed) }
    for (i, u) in at.into_iter().zip(first) { us[i] = Unit { stay: true, ..u } }
}

/// the price of an overlap that a jam is let down to
const LET: f32 = 3.;
/// The planned traces (TRACE rows) as the first laying. A net whose plan joins all its pads over free ground is laid as planned, in
/// the class of its widest planned width, and is from then on a track like any other: where it lies across another net it is
/// searched anew, and nothing of it is locked. A plan that does not (a gap, a wall in its way, a via too many) leads the first
/// search of its net along its points and is forgotten after it. Nets of areas, fixed nets and nets that are laid first keep no plan.
/// -> the share of the nets that are laid as planned.
/// What was reached, unit by unit in grid points: a run that goes on from it has every net exactly as it lay, ground included. Read
/// back only on the same grid; a unit whose pads or whose rules changed since is laid anew.
fn state_head(e: &Eng) -> String { format!("GRID {:.3} {:.3} {} {} {} {}", e.o[0], e.o[1], e.p, e.nx, e.ny, e.nl) }
fn state_pads(u: &Unit) -> u64 { u.terms.iter().flatten().fold(u.terms.len() as u64, |h, &m| h.wrapping_mul(0x100000001b3) ^ m as u64) }
fn save(q: &Input, e: &Eng, us: &[Unit], file: &str) {
    let list = |v: &[u32]| v.iter().map(|m| m.to_string()).collect::<Vec<_>>().join(","); let mut o = state_head(e) + "\n";
    for u in us.iter().filter(|u| !u.fixed && u.net < q.nets.len() && !(u.paths.is_empty() && u.vias.is_empty())) { let _ = writeln!(o, "U {} {} {} {:.4} v{} {}", q.nets[u.net].name, if u.label.is_empty() { "-" } else { &u.label }, state_pads(u), e.cls[u.cls].0, list(&u.vias), u.paths.iter().map(|p| list(p)).collect::<Vec<_>>().join(" ")); }
    let _ = fs::write(file, o);
}
fn restore(q: &Input, e: &Eng, us: &mut [Unit], file: &str) -> usize {
    let Ok(text) = fs::read_to_string(file) else { return 0 }; let mut rows = text.lines(); if rows.next() != Some(&state_head(e)) { println!("state: made on another grid, not used"); return 0 }
    let nums = |s: &str| s.split(',').filter_map(|v| v.parse::<u32>().ok()).collect::<Vec<u32>>(); let mut of: HashMap<String, Vec<Vec<&str>>> = HashMap::new();
    for w in rows.map(|l| l.split_whitespace().collect::<Vec<_>>()).filter(|w| w.len() > 5) { of.entry(format!("{} {}", w[1], w[2])).or_default().push(w) }
    let mut t = Thr::new(e); let (mut got, mut all) = (0, 0); let top = e.n * e.nl;
    for u in us.iter_mut().filter(|u| !u.fixed && u.net < q.nets.len()) { all += 1; let key = state_pads(u).to_string(); let label = if u.label.is_empty() { "-".to_string() } else { u.label.clone() };
        let Some(v) = of.get_mut(&format!("{} {label}", q.nets[u.net].name)) else { continue }; // the same pads, or, after a change of a clearance, a way that still touches every one of them
        let meets = |w: &Vec<&str>| { let on: std::collections::HashSet<u32> = w[6..].iter().flat_map(|s| nums(s)).chain(nums(&w[5][1..]).into_iter().flat_map(|k| (0..e.nl as u32).map(move |l| l * e.n as u32 + k))).collect(); u.terms.iter().all(|g| g.iter().any(|m| on.contains(m))) };
        let Some(k) = v.iter().position(|w| w[3] == key).or_else(|| v.iter().position(|w| meets(w))) else { continue }; let w = v.remove(k);
        let half: f32 = w[4].parse().unwrap_or(0.); let (mut cls, mut alt) = (u.cls, u.alt); while half + EPS < e.cls[cls].0 { let Some(a) = alt.take() else { break }; cls = a; alt = e.lower.get(a).copied().filter(|&b| b != a && !u.plane) } if (e.cls[cls].0 - half).abs() > EPS { continue }
        let vias = nums(&w[5][1..]); let paths: Vec<Vec<u32>> = w[6..].iter().map(|s| nums(s)).collect(); let id = (u.net + 1) as u16; let free = |s: u16| s == FREE || s == id; let vk = e.vk(u.net);
        if !(paths.iter().flatten().all(|&m| (m as usize) < top && free(e.st[cls][m as usize])) && vias.iter().all(|&k| (k as usize) < e.n && free(e.sv[vk][k as usize]))) { continue }
        if u.stay { e.count(u, false) } u.cls = cls; u.alt = alt; u.paths = paths; u.vias = vias; if u.stay { e.stamp(&mut t, u); u.warm = 3 } else { u.warm = 1 } got += 1 }
    println!("state: {got} of {all} units as they lay"); got
}

fn planned(q: &Input, e: &Eng, us: &mut [Unit], sl: &[usize], resume: bool) -> f32 {
    if q.traces.is_empty() { return 0. }
    let (n, nx, ny) = (e.n, e.nx as i64, e.ny as i64); let (mut laid, mut led, mut all) = (0, 0, 0);
    let cell = |p: P2| (((p[0] - e.o[0]) / e.p).round() as i64, ((p[1] - e.o[1]) / e.p).round() as i64);
    let mut of: HashMap<usize, Vec<&Trace>> = HashMap::new(); for t in &q.traces { of.entry(t.net).or_default().push(t) }
    for u in us.iter_mut().filter(|u| !u.plane && !u.fixed && (!u.stay || resume) && u.warm != 1 && u.warm != 3) { all += 1;
        let Some(rows) = of.get(&u.net) else { continue };
        // every row as a path over the grid points nearest to its line, a change of layer as a via; a row that leaves the track
        // layers or the board is no path, and its net is not laid as planned
        let mut paths: Vec<Vec<u32>> = vec![]; let mut vias: Vec<u32> = vec![]; let mut whole = true;
        for t in rows {
            let mut path: Vec<u32> = vec![]; let mut from: Option<(usize, i64, i64)> = None; let mut holes = vec![];
            for &(g, p) in &t.pts {
                let (x, y) = cell(p); let Some(l) = sl.iter().position(|&s| s == g).filter(|_| x >= 0 && y >= 0 && x < nx && y < ny) else { path.clear(); break };
                let (l0, x0, y0) = from.unwrap_or((l, x, y)); let k0 = (y0 * nx + x0) as usize;
                if from.is_none() { path.push((l * n + k0) as u32) } else if l != l0 { holes.push(k0 as u32); path.push((l * n + k0) as u32) }
                let steps = (x - x0).abs().max((y - y0).abs()); let on = |d: i64, i: i64| (d as f64 * i as f64 / steps as f64).round() as i64;
                for i in 1..=steps { path.push((l as i64 * n as i64 + (y0 + on(y - y0, i)) * nx + x0 + on(x - x0, i)) as u32) }
                from = Some((l, x, y));
            }
            if path.is_empty() { whole = false } else { paths.push(path); vias.extend(holes) }
        }
        if paths.is_empty() { continue }
        vias.sort(); vias.dedup();
        // a row that ends one grid point beside another row or a pad of its net ends on it
        let mut pad: HashMap<u32, usize> = HashMap::new(); for (i, t) in u.terms.iter().enumerate() { for &m in t { pad.insert(m, i); } }
        let mut rows_at: HashMap<u32, Vec<usize>> = HashMap::new(); for (i, p) in paths.iter().enumerate() { for &m in p { rows_at.entry(m).or_default().push(i) } }
        for i in 0..paths.len() { for last in [false, true] {
            let m = if last { paths[i][paths[i].len() - 1] } else { paths[i][0] }; let joined = |m: u32| pad.contains_key(&m) || rows_at.get(&m).map_or(false, |v| v.iter().any(|&j| j != i));
            if joined(m) { continue } let (l, k) = (m as usize / n, m as usize % n); let (x, y) = ((k % e.nx) as i64, (k / e.nx) as i64);
            let near = (0..8).map(|d| (x + DX[d] as i64, y + DY[d] as i64)).filter(|&(a, b)| a >= 0 && b >= 0 && a < nx && b < ny).map(|(a, b)| (l * n) as u32 + (b * nx + a) as u32).find(|&m| joined(m));
            if let Some(m) = near { rows_at.entry(m).or_default().push(i); if last { paths[i].push(m) } else { paths[i].insert(0, m) } }
        } }
        // ends that reach no pad are cut off (a part that moved onto its old way, a change of layer beyond the pad): what is laid
        // has no loose end. The whole plan still leads where it is not laid.
        let lead: std::collections::HashSet<u32> = paths.iter().flatten().copied().collect();
        let mut nb: HashMap<u32, Vec<u32>> = HashMap::new();
        for w in paths.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] != w[1]) { for (a, b) in [(w[0], w[1]), (w[1], w[0])] { let v = nb.entry(a).or_default(); if !v.contains(&b) { v.push(b) } } }
        let mut loose: Vec<u32> = nb.iter().filter(|(m, v)| v.len() < 2 && !pad.contains_key(m)).map(|(&m, _)| m).collect();
        let mut gone = std::collections::HashSet::new();
        while let Some(m) = loose.pop() {
            if !gone.insert(m) { continue }
            for b in nb.remove(&m).unwrap_or_default() { if let Some(v) = nb.get_mut(&b) { v.retain(|&x| x != m); if v.len() < 2 && !pad.contains_key(&b) { loose.push(b) } } }
        }
        if !gone.is_empty() {
            for p in paths.iter_mut() { p.retain(|m| !gone.contains(m)); p.dedup() }
            paths.retain(|p| p.len() > 1);
            vias = paths.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] as usize % n == w[1] as usize % n).map(|w| (w[0] as usize % n) as u32).collect(); vias.sort(); vias.dedup();
            rows_at.clear(); for (i, p) in paths.iter().enumerate() { for &m in p { rows_at.entry(m).or_default().push(i) } }
        }
        // a loop: more joints between pads and grid points than a tree has. Such a plan only leads.
        let key = |m: u32| pad.get(&m).map_or(m as u64, |&i| 1 << 40 | i as u64);
        let (mut vs, mut es) = (std::collections::HashSet::new(), std::collections::HashSet::new());
        for w in paths.iter().flat_map(|p| p.windows(2)) { let (a, b) = (key(w[0]), key(w[1])); vs.insert(a); vs.insert(b); if a != b { es.insert((a.min(b), a.max(b))); } }
        let ring = es.len() >= vs.len();
        // a plan narrower than the class of its net was made for other rules: it leads, and the search lays the width asked for now
        let wide = rows.iter().fold(0f32, |m, t| m.max(t.w)); // a run that goes on from an earlier one keeps the narrower class a net had come down to there
        while resume && wide + EPS < e.cls[u.cls].0 * 2. { let Some(a) = u.alt.take() else { break }; u.cls = a; u.alt = e.lower.get(a).copied().filter(|&b| b != a) }
        let c = u.cls; let narrow = wide + EPS < e.cls[c].0 * 2.;
        // free ground: the same questions the search asks at every step and at every via
        let id = (u.net + 1) as u16; let free = |s: u16| s == FREE || s == id; let vk = e.vk(u.net); let dvh = &e.dvh[vk][vk];
        let apart = |a: u32, b: u32| { let (a, b) = (a as i64, b as i64); a == b || dvh.len() < 2 || !dvh.contains(&((a % nx - b % nx) as i32, (a / nx - b / nx) as i32)) };
        let legal = whole && paths.iter().flatten().all(|&m| free(e.st[c][m as usize]) && (u.lay == 0 || u.lay >> (m as usize / n) & 1 == 1))
            && vias.iter().all(|&k| free(e.sv[vk][k as usize]) && vias.iter().all(|&j| apart(k, j))) && u.cap.map_or(true, |cap| vias.len() <= cap);
        // one piece: every pad and every row hangs together through grid points they share
        let np = u.terms.len(); let mut up: Vec<usize> = (0..np + paths.len()).collect();
        fn root(up: &mut [usize], mut a: usize) -> usize { while up[a] != a { up[a] = up[up[a]]; a = up[a] } a }
        for (i, p) in paths.iter().enumerate() { for &m in p {
            for j in pad.get(&m).copied().into_iter().chain(rows_at[&m].iter().map(|&j| np + j)) { let (a, b) = (root(&mut up, np + i), root(&mut up, j)); up[a] = b }
        } }
        let one = (1..up.len()).all(|i| root(&mut up, i) == root(&mut up, 0));
        if u.stay { if legal && one && !narrow { let mut t = Thr::new(e); e.count(u, false); u.paths = paths; u.vias = vias; e.stamp(&mut t, u); laid += 1 } }
        else if legal && one && (!ring || resume) && !narrow { u.paths = paths; u.vias = vias; u.warm = 1; laid += 1 }
        else { u.pull = lead; u.warm = 2; led += 1 }
    }
    let mut nets: Vec<usize> = q.traces.iter().map(|t| t.net).collect(); nets.sort(); nets.dedup();
    println!("planned {} nets: {laid} laid as planned, {led} lead the first search, {} not used", nets.len(), nets.len() - laid - led);
    laid as f32 / all.max(1) as f32
}

fn main() {
    let av: Vec<String> = env::args().collect(); let opt = |k: &str, d: f64| av.iter().find_map(|a| a.strip_prefix(&format!("{k}=")).and_then(|v| v.parse().ok())).unwrap_or(d);
    if av.len() < 3 { refuse("use: autoroute INPUT OUTPUT [threads=N] [secs=N] [seed=N]") }
    let t0 = Instant::now(); let q = load(&av[1]);
    if q.loops.is_empty() { refuse("the input has no outline") }
    if q.loops[0].len() < 3 { refuse("the outline of the input has fewer than three corners") }
    if !q.layers.iter().any(|l| l.kind == b'S') { refuse("the input has no layer for tracks") }
    let cores = std::thread::available_parallelism().map(|v| v.get()).unwrap_or(4); let threads = opt("threads", (cores * 5 / 8) as f64).max(1.) as usize; let secs = opt("secs", 300.); let until = t0 + std::time::Duration::from_secs_f64(secs); let iters = opt("iters", 400.) as usize;
    // nothing to lay: with no net at all (a scope whose nets are all left out) the narrowest track would be endlessly wide
    if q.nets.iter().all(|n| n.kind == b'F') { std::fs::write(&av[2], "").unwrap(); println!("result conflicts 0 sealed 0 blind 0 rule_errors 0 open 0 width_short 0 tracks 0 vias 0 length 0 mm areas 0 time 0.0 s stopped 0"); return }
    let bb = bbox(&q.loops[0]); let nn = q.nets.len(); let sl: Vec<usize> = (0..q.layers.len()).filter(|&i| q.layers[i].kind == b'S').collect(); let pl: Vec<usize> = (0..q.layers.len()).filter(|&i| q.layers[i].kind == b'P').collect(); let last = q.layers.len() - 1; let inner = |l: usize| l != 0 && l != last;
    // which nets get an area on the planes, and the track width of the others
    let ground = (0..nn).filter(|&i| q.nets[i].kind == b'G').max_by_key(|&i| q.nets[i].pads.len());
    let role: Vec<u8> = q.nets.iter().enumerate().map(|(i, n)| match n.kind { b'E' => b'E', b'G' if !pl.is_empty() => if Some(i) == ground { b'0' } else { b'G' }, b'P' if n.amps >= 0.3 && pl.len() > 2 => b'P', b'P' if n.amps == 0. => b'O', b'F' => b'F', _ => b'S' }).collect();
    let need = |i: usize| -> f32 { let n = &q.nets[i]; let w = sl.iter().map(|&l| width(n.amps, q.layers[l].oz, inner(l), q.rise)).fold(n.w, f32::max); if role[i] == b'O' { w.max(0.5) } else { w } };
    let mut ws: Vec<(f32, f32)> = vec![]; 
    // track widths come in steps; above the last step every whole mm is one, so no width is cut off
    // a net with layers of its own or a limit of vias (RF) has its width from its impedance: no step, that very width
    let very: Vec<f32> = q.nets.iter().filter(|n| n.kind != b'F' && (n.cap.is_some() || n.lay != 0)).map(|n| n.w).collect();
    let snap = |w: f32| if very.iter().any(|v| (v - w).abs() < 1e-4) { w } else { STEPS.iter().copied().find(|v| *v >= w - 1e-3).unwrap_or((w - 1e-3).ceil()) };
    let base = q.nets.iter().filter(|n| n.kind != b'F').fold((f32::MAX, 0f32), |b, n| (b.0.min(n.w), b.1.max(n.cl)));
    let mut class = |w: f32, cl: f32| -> usize { let w = if w <= base.0 + 1e-3 { base.0 } else { snap(w) }; match ws.iter().position(|c| (c.0 - w / 2.).abs() < 1e-4 && (c.1 - cl).abs() < 1e-4) { Some(i) => i, None => { ws.push((w / 2., cl)); ws.len() - 1 } } };
    let thin = class(base.0, base.1); class(0.3f32.max(base.0), base.1);        // the last step above thin of every ladder
    // only nets laid as tracks get a class of their own: every class is one more map to keep
    // the thin track of a net has the net's own clearance: with the widest clearance of the board, one net that asks for a wide gap
    // left the small pads of every area net without a grid point. A net laid as areas leaves its pads thin or, at a large pad, wide
    let pt: Vec<usize> = (0..nn).map(|i| if role[i] == b'F' { thin } else { class(base.0, q.nets[i].cl) }).collect();
    let pw: Vec<usize> = (0..nn).map(|i| if matches!(role[i], b'0' | b'G' | b'P') { class(0.3f32.max(base.0), q.nets[i].cl) } else { pt[i] }).collect();
    let ncls: Vec<usize> = (0..nn).map(|i| if matches!(role[i], b'S' | b'O') { class(need(i), q.nets[i].cl) } else { pt[i] }).collect();
    // below every wide class the steps down to the thin one, with its clearance: a track that finds no way at its width, or stays in
    // conflict, gives up one step at a time and not all of its width at once
    let tops: Vec<(f32, f32)> = (0..nn).filter(|&i| matches!(role[i], b'S' | b'O')).map(|i| (need(i), q.nets[i].cl)).collect();
    for (w, cl) in tops { for &s in STEPS.iter().rev() { if s < snap(w) - 1e-3 && s > 0.3f32.max(base.0) + 1e-3 { class(s, cl); } } }
    let lower: Vec<usize> = (0..ws.len()).map(|c| (0..ws.len()).filter(|&k| ws[k].0 < ws[c].0 - 1e-4 && ws[k].1 >= ws[c].1 - 1e-4)
        .max_by(|&a, &b| ws[a].0.total_cmp(&ws[b].0).then(ws[b].1.total_cmp(&ws[a].1))).unwrap_or(c)).collect();
    // the thin class of each class's clearance: what a wide track is at a neck
    let slim: Vec<usize> = ws.iter().map(|c| ws.iter().position(|k| (k.0 - base.0 / 2.).abs() < 1e-4 && (k.1 - c.1).abs() < 1e-4).unwrap_or(thin)).collect();
    // every via size and clearance is one more via map: the board's own with the widest clearance first, then each other a net asks
    // for. A via keeps its own net's clearance, or the wider one of the net it stands beside: never the widest of the board
    let mut vs = vec![(q.vd / 2., q.vh / 2., base.1)]; let nvk: Vec<usize> = (0..nn).map(|i| { let v = (q.rv(i), q.rh(i), if role[i] == b'F' { base.1 } else { q.nets[i].cl }); vs.iter().position(|c| (c.0 - v.0).abs() < 1e-4 && (c.1 - v.1).abs() < 1e-4 && (c.2 - v.2).abs() < 1e-4).unwrap_or_else(|| { vs.push(v); vs.len() - 1 }) }).collect();
    let mut e = Eng::new(bb, q.grid, sl.len(), ws, vs, q.hh, opt("via", 14.) as f32); e.nvk = nvk; e.seed = opt("seed", 1.) as u32; e.lower = lower; e.slim = slim;
    let diag = q.grid * q.grid / 2.; let (n, nx) = (e.n, e.nx);
    // 1 static maps
    let seen = AtomicU64::new(0);
    { let cls = e.cls.clone(); let seen = &seen;
      let mut st = std::mem::take(&mut e.st); let mut sv = std::mem::take(&mut e.sv); let er: &Eng = &e; let (qr, slr) = (&q, &sl);
      let each = |b: [f32; 4], r: f32, f: &mut dyn FnMut(usize, P2)| { let (x0, y0, x1, y1) = er.window(b, r); for y in y0..=y1 { for x in x0..=x1 { let k = y * nx + x; f(k, er.xy(k)) } } };
      // a drilled pad keeps the whole box: its hole counts from its middle, whatever the outline
      let over = |d: &Pad, r: f32, f: &mut dyn FnMut(usize, P2, f32)| { let mut c = 0u64;
          if d.hole > 0. { each(d.bb, r, &mut |k, p| { c += 1; f(k, p, dist(&d.poly, p)) }) } else { nearby(er, &d.poly, d.bb, r, &mut |k, p, dd| { c += 1; f(k, p, dd) }) } seen.fetch_add(c, Relaxed); };
      let plain = upright(qr);
      let edge = |p: P2, r: f32| -> bool { !inside(&qr.loops[0], p) || qr.loops.iter().any(|l| rim(l, p) < r - EPS) || qr.loops[1..].iter().any(|l| inside(l, p)) };
      std::thread::scope(|s| { for (c, m) in st.iter_mut().enumerate() { let cls = &cls; s.spawn(move || { let (h, cl) = cls[c];
            for k in 0..n { let p = er.xy(k); let far = plain && p[0] > bb[0] + 3. && p[0] < bb[2] - 3. && p[1] > bb[1] + 3. && p[1] < bb[3] - 3.; if !far && edge(p, qr.edge + h) { for l in 0..slr.len() { m[l * n + k] = WALL } } }
            for d in &qr.pads { let id = if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 }; let cl = qr.nets.get(d.net).map_or(cl, |t| t.cl.max(cl));      // the larger clearance of the two nets counts
                // The clearance is exact, as between two tracks of the engine: a node that keeps it is free. Only in the thin shell
                // behind it a step to a free neighbour can still pass a corner too closely: there the step itself is measured.
                let (r0, r) = (h + cl, ((h + cl).powi(2) + diag).sqrt()); let rh2 = ((d.hole / 2. + qr.hc + h).powi(2) + diag).sqrt();
                let pinch = |p: P2| (0..8).any(|i| { let t = [p[0] + DX[i] as f32 * qr.grid, p[1] + DY[i] as f32 * qr.grid]; dist(&d.poly, t) >= r0 - EPS && poly_seg(&d.poly, p, t) < r0 - EPS });
                over(d, r.max(rh2), &mut |k, p, dd| { let hole = d.hole > 0. && d.mask == 0 && dd + d.hole / 2. < rh2; let near = dd < r0 - EPS || dd < r - EPS && pinch(p);
                    for (l, &g) in slr.iter().enumerate() { if (d.mask >> g & 1 == 1 && near) || hole { Eng::put(&mut m[l * n + k], id) } } }) }
            for a in &qr.areas { if a.notrack { each(a.bb, h, &mut |k, p| if dist(&a.poly, p) < h { for (l, &g) in slr.iter().enumerate() { if a.mask >> g & 1 == 1 { m[l * n + k] = WALL } } }) } }
            // a window in the mask: no copper of another net may lie bare in it, so no track of another net reaches into it
            for o in &qr.opens { let id = if o.net == usize::MAX { WALL } else { (o.net + 1) as u16 }; let r = (h * h + diag).sqrt();
                let pinch = |p: P2| (0..8).any(|i| { let t = [p[0] + DX[i] as f32 * qr.grid, p[1] + DY[i] as f32 * qr.grid]; dist(&o.poly, t) >= h - EPS && poly_seg(&o.poly, p, t) < h - EPS });
                each(o.bb, r, &mut |k, p| { let dd = dist(&o.poly, p); if dd < h - EPS || dd < r - EPS && pinch(p) { for (l, &g) in slr.iter().enumerate() { if o.mask >> g & 1 == 1 { Eng::put(&mut m[l * n + k], id) } } } }) } }); }
        for (v, sv) in sv.iter_mut().enumerate() { let (rv, rh, clv) = er.vcl[v]; s.spawn(move || { for k in 0..n { let p = er.xy(k); let far = plain && p[0] > bb[0] + 3. && p[0] < bb[2] - 3. && p[1] > bb[1] + 3. && p[1] < bb[3] - 3.; if !far && edge(p, qr.edge + rv) { sv[k] = WALL } }
            for d in &qr.pads { let id = if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 }; let r = rv + qr.nets.get(d.net).map_or(clv, |t| t.cl.max(clv)); let own = rv + 0.1; over(d, r.max(rh + qr.hc).max(rh + qr.hh) + 0.1, &mut |k, p, dd| {
                if d.hole > 0. { let c = ((p[0] - d.c[0]).powi(2) + (p[1] - d.c[1]).powi(2)).sqrt(); if c < d.hole / 2. + rh + qr.hh - EPS || (d.mask == 0 && dd < rv + qr.hc - EPS) { sv[k] = WALL; return } }
                if dd < own && !d.big && d.hole == 0. { sv[k] = WALL } else if dd < r - EPS || dd < rh + qr.hc - EPS { Eng::put(&mut sv[k], id) } }) }
            for a in &qr.areas { if a.novia { each(a.bb, rv, &mut |k, p| if dist(&a.poly, p) < rv { sv[k] = WALL }) } }
            for o in &qr.opens { let id = if o.net == usize::MAX { WALL } else { (o.net + 1) as u16 }; each(o.bb, rv, &mut |k, p| if dist(&o.poly, p) < rv - EPS { Eng::put(&mut sv[k], id) }) }      // nor a via
            for b in &qr.bars { each(b.0, rh + qr.hc, &mut |k, p| if dist(&b.1, p) < rh + qr.hc - EPS { sv[k] = WALL }) } }); } });
      let mut neck = vec![vec![]; st.len()]; for c in 0..st.len() { let t = er.slim[c]; if cls[c].0 <= cls[t].0 + 1e-4 { continue } let (a, b) = if c > t { let (x, y) = st.split_at_mut(c); (&x[t], &mut y[0]) } else { let (x, y) = st.split_at_mut(t); (&y[0], &mut x[c]) }; let mut m = vec![0u8; sl.len() * n]; let nr = 1.2f32.max(cls[c].0 + cls[c].1 + 0.3);
          for d in &q.pads { if d.net == usize::MAX || (role[d.net] == b'S' || role[d.net] == b'O') && ncls[d.net] != c { continue } let id = (d.net + 1) as u16; each(d.bb, nr, &mut |k, p| if dist(&d.poly, p) < nr { for l in 0..slr.len() { if d.mask >> slr[l] & 1 == 0 && d.hole == 0. { continue } let i = l * n + k; if b[i] != FREE && b[i] != id && (a[i] == FREE || a[i] == id) { b[i] = id; m[i] = 1 } } }) } neck[c] = m }
      e.st = st; e.sv = sv; e.neck = neck; }
    // how the area of a net joins its pads: 0 spokes at all pads, 1 solid, 2 spokes at drilled pads only
    let joint = |i: usize| -> u8 { if role[i] == b'0' { 0 } else if pl.iter().all(|&l| 4. * SPOKE >= width(q.nets[i].amps, q.layers[l].oz, inner(l), q.rise)) { 2 } else { 1 } };
    // A drilled pad that takes its copper from an area lives on its spokes: as many as the board asks for are kept free of the holes
    // of other nets.
    // Tracks may pass: on a layer with tracks a pad that loses its spokes is taken out of the area and stays joined on the planes.
    let spare: Vec<Vec<(P2, P2)>> = q.pads.iter().map(|d| if d.hole > 0. && d.spoke >= 0. && d.net != usize::MAX && matches!(role[d.net], b'0' | b'G' | b'P') && joint(d.net) != 1 { spare_lanes(&q, d) } else { vec![] }).collect();
    for (d, l) in q.pads.iter().zip(&spare) {
        let id = (d.net + 1) as u16;
        for &(a, t) in l {
            let b = bbox(&[a, t]);
            for v in 0..e.vcl.len() {
                let r = THIN / 2. + 0.1 + e.vcl[v].0 + e.vcl[v].2.max(q.keep(d.net));
                let (x0, y0, x1, y1) = e.window(b, r);
                for y in y0..=y1 { for x in x0..=x1 { let k = y * nx + x; if seg_pt(a, t, e.xy(k)) < r - EPS { Eng::put(&mut e.sv[v][k], id) } } } }
        }
    }
    let mut flip = false; for (i, &l) in sl.iter().enumerate() { if inner(l) { e.dir[i] = if flip { [1.35, 1.] } else { [1., 1.35] }; flip = !flip } }
    println!("grid {}x{}x{} classes {:?} static {:.1} s, {} nodes measured at pads", e.nx, e.ny, e.nl, e.cls.iter().map(|c| c.0 * 2.).collect::<Vec<_>>(), t0.elapsed().as_secs_f32(), seen.load(Relaxed));
    // a supply pin may also drop on free plane of the layers its areas are laid on: the area comes to the via afterwards
    let loose = |i: usize| -> u32 { match role[i] { b'G' if !pl.is_empty() => 1, b'P' => (1..pl.len().saturating_sub(1)).fold(0, |m, l| m | 1 << l), _ => 0 } };
    // 2 copper areas on the planes: coarse grid, narrow corridors that must not touch, wanted width as a soft distance, then growth
    let cp = 0.25f32; let mut regions: Vec<(usize, Vec<u16>)> = vec![]; let mut coarse: Option<Eng> = None; let mut zones: Vec<(usize, usize, Vec<P2>)> = vec![]; let mut spine: Vec<(usize, P2, f32)> = vec![]; let mut sv0: Vec<Vec<u16>> = vec![]; let mut kept: Vec<Vec<Unit>> = vec![]; let mut outer: Vec<(usize, Vec<u16>)> = vec![];
    if let (Some(g0), false) = (ground, pl.is_empty()) {
        let pn = plan(&q, &e, &role, &pl, threads, until, None); e.gnd = (g0 + 1) as u16;
        for &(i, p) in &pn.change { let nv = (q.nets[i].amps / q.per_via(i)).ceil().clamp(1., 24.) as usize; ties(&mut e, p, nv, i) }
        regions = pn.regions; spine = pn.spine; coarse = Some(pn.c); kept = pn.heavy;
        let c = coarse.as_ref().unwrap(); for r in regions.iter_mut() { if r.1.is_empty() { r.1 = vec![0; c.n] } for v in r.1.iter_mut() { if *v == 0 { *v = (g0 + 1) as u16 } } }
        // landing map: a via of net i may drop here when its whole ring lies on the area of net i
        e.land = landing(&e, c, &regions); sv0 = e.sv.clone(); guard(&q, &mut e, &spine.iter().copied().filter(|s| q.nets[s.0].amps >= 1.5).collect::<Vec<_>>());
        for &(i, p, h) in &spine { if q.nets[i].amps < 3. { continue } let (x0, y0, x1, y1) = e.window([p[0], p[1], p[0], p[1]], h); for y in y0..=y1 { for x in x0..=x1 { e.vbias[y * nx + x] = 10 } } }
        let heavy = |i: usize| role[i] == b'G' || role[i] == b'O' || (role[i] == b'P' && q.nets[i].amps >= 1.5); let osz = [0usize, last];
        for &l in &osz { let mut m = vec![0u16; c.n]; let mut d0 = vec![f32::MAX; c.n]; for d in &q.pads { if d.mask >> l & 1 == 0 { continue } let hv = d.net != usize::MAX && heavy(d.net); let lim = if hv { if role[d.net] == b'P' { (width(q.nets[d.net].amps, q.layers[l].oz, false, q.rise) / 2.).clamp(1.5, 5.) } else { 2.5 } } else { 5. }; let id = if hv { (d.net + 1) as u16 } else { 0 };
                let (x0, y0, x1, y1) = c.window(d.bb, lim); for y in y0..=y1 { for x in x0..=x1 { let k = y * c.nx + x; let p = c.xy(k); let a = dist(&d.poly, p); if a < lim && a < d0[k] && inside(&q.loops[0], p) { d0[k] = a; m[k] = id } } } } outer.push((l, m)) }
        if let Some(s0) = sl.iter().position(|&l| l == 0) { e.bias = vec![0; sl.len() * n]; for (l, m) in &outer { let s = if *l == 0 { s0 } else { match sl.iter().position(|x| x == l) { Some(s) => s, None => continue } }; for i in 0..n { let p = e.xy(i); let k = ((p[1] - c.o[1]) / cp).round() as usize * c.nx + ((p[0] - c.o[0]) / cp).round() as usize; if k < c.n && m[k] > 0 { e.bias[s * n + i] = 12 } } } }
        // via groups, sized from the current: a pad of a main part of a heavy supply takes its share of the whole current,
        // as far as its rim can hand it to the outer copper the vias stand on; an exposed pad as many as fit in it
        let mains: Vec<Vec<Vec<usize>>> = q.nets.iter().enumerate().map(|(i, t)| if role[i] == b'P' && t.amps >= HEAVY_A { main_parts(&q, t).into_iter().map(|p| p.1).collect() } else { vec![] }).collect();
        let (mut got, mut ask, mut poor) = (0, 0, vec![]);
        for d in &q.pads {
            if d.net == usize::MAX || d.hole > 0. || role[d.net] == b'S' || role[d.net] == b'O' { continue }
            let (ar, nt) = (parea(&d.poly), &q.nets[d.net]);
            let supply = role[d.net] == b'P' && nt.amps >= HEAVY_A && ar >= MAIN_PAD;
            let amps = if !supply { 0. } else if let Some(part) = mains[d.net].iter().find(|m| m.iter().any(|&p| std::ptr::eq(&q.pads[p], d))) {
                let all: f32 = part.iter().map(|&p| parea(&q.pads[p].poly)).sum();
                let side = if d.mask & 1 == 1 { 0 } else { last };
                let edge = perimeter(&d.poly) / width(nt.amps, q.layers[side].oz, false, q.rise) * nt.amps;
                (nt.amps * ar / all).min(if d.big { f32::MAX } else { edge })
            } else { (2. * nt.amps / nt.pads.iter().filter(|&&p| parea(&q.pads[p].poly) >= MAIN_PAD).count().max(2) as f32).min(nt.amps) };
            let by_amps = (amps / q.per_via(d.net)).ceil();
            let want = if d.big { (ar / 1.0).ceil().clamp(2., 16.).max(by_amps.min((ar / (VIA_PITCH * VIA_PITCH)).floor())) } else if supply { by_amps.clamp(1., 24.) } else if role[d.net] == b'G' && ar >= MAIN_PAD { (ar / 1.2).ceil().clamp(1., 6.) } else { continue } as usize;
            let holes = nt.pads.iter().filter(|&&p| q.pads[p].grp == d.grp && q.pads[p].hole > 0.).count();
            if holes >= want { continue }
            let want = want - holes;
            let g = pads_ties(&mut e, d, want, d.net, c, &outer, cp, loose(d.net));
            ask += want; got += g;
            if g * 2 < want { poor.push(format!("{}.{} {} {g}/{want}", d.part, d.num, nt.name)) }
        }
        for i in 0..nn { if role[i] != b'P' || q.nets[i].amps < 3. { continue } let id = (i + 1) as u16; let mut c0 = 0; let lim = (q.nets[i].amps * 1.5) as usize; let mut t = TIES.lock().unwrap(); let st = (3.0 / e.p) as usize; for y in (st / 2..e.ny).step_by(st) { for x in (st / 2..nx).step_by(st) { if c0 >= lim { break } let k = y * nx + x; if e.land.iter().filter(|m| m[k] == id).count() < 2 || (e.sv[e.vk(i)][k] != FREE && e.sv[e.vk(i)][k] != id) { continue } if t.iter().any(|&(_, m)| { let m = m as usize; ((m % nx) as i32 - x as i32).pow(2) + ((m / nx) as i32 - y as i32).pow(2) < 144 }) { continue } t.push((i, k as u32)); c0 += 1 } } }
        println!("via groups: {got} of {ask} vias, thin at {}: {}", poor.len(), poor.iter().take(12).cloned().collect::<Vec<_>>().join(", "));
        for (l, m) in &outer { let mut v = m.clone(); v.sort(); v.dedup(); for id in v { if id == 0 { continue } for p in outlines(c, &|k| m[k] == id) { if parea(&p) > 0.6 { zones.push((*l, id as usize - 1, p)) } } } zones.push((*l, g0, q.loops[0].clone())) }
        e.land0 = e.land.clone(); println!("areas ready {:.1} s", t0.elapsed().as_secs_f32());
    }
    // 4 units: one per track net, one per pad of a net that has an area
    let mut us: Vec<Unit> = vec![]; let fixed: Vec<(usize, u32)> = TIES.lock().unwrap().clone();
    { let mut by: HashMap<usize, Vec<u32>> = HashMap::new(); for (i, v) in fixed { by.entry(i).or_default().push(v) } let mut k: Vec<_> = by.into_iter().collect(); k.sort(); for (i, v) in k { us.push(Unit { net: i, vias: v, fixed: true, ..Default::default() }) } }
    let nodes = |p: usize, c: usize| -> Vec<u32> { let d = &q.pads[p]; let id = (d.net + 1) as u16; let lay = q.nets.get(d.net).map_or(0, |t| t.lay); let (x0, y0, x1, y1) = e.window(d.bb, 0.); let mut v = vec![]; for pass in 0..2 { for y in y0..=y1 { for x in x0..=x1 { let k = y * nx + x; let r = e.xy(k); if inside(&d.poly, r) && (pass == 1 || rim(&d.poly, r) >= 0.06) { for (l, &g) in sl.iter().enumerate() { if d.mask >> g & 1 == 1 && (lay == 0 || lay >> g & 1 == 1) { let s = e.st[c][l * n + k]; if s == FREE || s == id { v.push((l * n + k) as u32) } } } } } } if !v.is_empty() { break } } v };
    let mut blind = 0;
    // a net of kind E asks for nothing but a way out: a short track from each of its pads to any place where a via may stand, so that
    // what is laid with it leaves the pad reachable
    for i in (0..nn).filter(|&i| role[i] == b'E') { for &p in &q.nets[i].pads { let v = nodes(p, pt[i]); let d = &q.pads[p]; if d.hole > 0. || v.is_empty() { continue }
        us.push(Unit { net: i, cls: pt[i], terms: vec![v], plane: true, any: true, len: 1., label: format!("{}.{}", d.part, d.num), ..Default::default() }) } }
    for i in 0..nn { let net = &q.nets[i]; if role[i] == b'F' || role[i] == b'E' { continue } if matches!(role[i], b'0' | b'G' | b'P') { for &p in &net.pads { let d = &q.pads[p]; if d.hole > 0. && d.spoke > -1.5 { let at = |p: P2| ((((p[1] - e.o[1]) / e.p).round() as usize).min(e.ny - 1)) * nx + (((p[0] - e.o[0]) / e.p).round() as usize).min(nx - 1); let (k, id, solid) = (at(d.c), (i + 1) as u16, d.spoke < 0. || joint(i) == 1);
                    // on its area: the copper is under the pad and, where spokes join it, at the far end of the two that are kept free
                    if e.land.iter().any(|m| m[k] == id && (solid || (!spare[p].is_empty() && spare[p].iter().all(|s| m[at(s.1)] == id)))) { continue } }
                let m = (d.bb[2] - d.bb[0]).min(d.bb[3] - d.bb[1]); let mut c = if m >= 0.29 { pw[i] } else { pt[i] }; let mut v = nodes(p, c); if v.is_empty() { c = pt[i]; v = nodes(p, c) } if v.is_empty() { blind += 1; println!("no grid point on {}.{} {}", d.part, d.num, net.name); continue } us.push(Unit { net: i, cls: c, alt: if c != pt[i] { Some(pt[i]) } else { None }, terms: vec![v], plane: true, len: 1., label: format!("{}.{}", d.part, d.num), loose: loose(i), ..Default::default() }) } }
        else { if net.pads.len() < 2 { continue } let mut gone = vec![]; let mut c = ncls[i]; let mut t: Vec<Vec<u32>>;
            // a net with layers of its own or a limit of vias has its width for a reason: no narrower class for it
            let ruled = net.cap.is_some() || net.lay != 0; loop { t = net.pads.iter().map(|&p| nodes(p, c)).collect(); if t.iter().all(|v| !v.is_empty()) || e.lower[c] == c || ruled { break } c = e.lower[c] } for a in (0..t.len()).rev() { let g = q.pads[net.pads[a]].grp; if let Some(b) = net.pads.iter().position(|&p| q.pads[p].grp == g) { if b < a { let v = t.remove(a); t[b].extend(v); gone.push(a) } } } let own: Vec<usize> = net.pads.iter().enumerate().filter(|(a, _)| !gone.contains(a)).map(|(_, &p)| p).collect(); let bad = t.iter().filter(|v| v.is_empty()).count(); blind += bad; for (&p, v) in own.iter().zip(&t) { if v.is_empty() { println!("no grid point on {}.{} {}", q.pads[p].part, q.pads[p].num, net.name) } } t.retain(|v| !v.is_empty()); if t.len() < 2 { continue }
            let b = net.pads.iter().fold([1e9f32, 1e9, -1e9, -1e9], |b, &p| { let c = q.pads[p].c; [b[0].min(c[0]), b[1].min(c[1]), b[2].max(c[0]), b[3].max(c[1])] }); us.push(Unit { net: i, cls: c, alt: Some(e.lower[c]).filter(|&b| b != c && !ruled), terms: t, cap: net.cap, lay: sl.iter().enumerate().filter(|(_, &g)| net.lay >> g & 1 == 1).fold(0, |m, (l, _)| m | 1 << l), len: 10. * (b[2] - b[0] + b[3] - b[1]), label: net.name.clone(), want: if net.mate != usize::MAX { net.w + net.pg.max(net.cl) } else { 0. }, ..Default::default() }) } }
    for i in 0..us.len() { us[i].even = q.nets[us[i].net].even.unwrap_or(EVEN); us[i].mate = usize::MAX; let m = q.nets[us[i].net].mate; if m != usize::MAX && !us[i].plane && !us[i].fixed { if let Some(j) = us.iter().position(|v| v.net == m && !v.plane && !v.fixed) { us[i].mate = j } } }
    println!("units {} blind pads {blind}", us.len());
    ruled_first(&mut e, &mut us, threads, if opt("probe", 0.) > 0. { 400 } else { iters }, until);
    // a board that is laid already starts at the price the search lets a jam down to: what is new goes round what lies
    let resume = opt("resume", 0.) > 0.; if resume { restore(&q, &e, &mut us, &format!("{}.state", av[1])); }
    let share = planned(&q, &e, &mut us, &sl, resume); if resume { e.pres = GO_ON } else { e.pres += (LET - e.pres) * share }
    let left = e.negotiate(&mut us, threads, iters, u64::MAX, until, "route", None);
    if left > 0 { jams(&e, &us, &q, &sl) } save(&q, &e, &us, &format!("{}.state", av[2]));
    if opt("probe", 0.) > 0. {      // the question was only which nets the fixed copper leaves no way
        for u in us.iter().filter(|u| u.sealed > 0) { println!("sealed {} {}", q.nets[u.net].name, u.label) }
        println!("result conflicts 0 sealed {} blind {blind} rule_errors 0 open 0 width_short 0 tracks 0 vias 0 length 0 mm areas 0 time {:.1} s stopped 0", us.iter().filter(|u| u.sealed > 0).count(), t0.elapsed().as_secs_f32()); return
    }
    via_rows(&q, &e, &mut us, &role);
    return_vias(&q, &e, &mut us, ground, &sl, &pl, true);
    // supplies whose areas were cut in pieces by vias: only the main piece counts, pins on the others look for a new way down
    let mut left = left; let mut pcs: Vec<Vec<u32>> = vec![]; let mut npc = 0; let mut pnet: Vec<u16> = vec![];
    if let (Some(c), Some(g0)) = (coarse.as_ref(), ground) {
        let mut last = usize::MAX;
        let mut stuck = true;
        for round in 0..12 {
            if round > 0 { via_rows(&q, &e, &mut us, &role); return_vias(&q, &e, &mut us, ground, &sl, &pl, true); }
            // the areas are laid through the vias that stand now; the wide corridors of the first plan stay.
            // Once is enough as a rule: pins laid again stand on the main piece and their vias keep off every corridor.
            if stuck {
                e.sv = sv0.clone();
                let pn = plan(&q, &e, &role, &pl, threads, until, Some((&us, &kept)));
                regions = pn.regions;
                for r in regions.iter_mut() { if r.1.is_empty() { r.1 = vec![0; c.n] } for v in r.1.iter_mut() { if *v == 0 { *v = (g0 + 1) as u16 } } }
                guard(&q, &mut e, &pn.spine);
                e.land = landing(&e, c, &regions);
                e.land0 = e.land.clone();
                // where a corridor changes layer: vias that stand on the net's own area on both layers and on no other corridor
                let mut t = Thr::new(&e);
                for (i, p) in pn.change {
                    let nv = (q.nets[i].amps / q.per_via(i)).ceil().clamp(1., 24.) as usize;
                    let mut u = Unit { net: i, vias: spots(&e, p, nv, i), fixed: true, mate: usize::MAX, ..Default::default() };
                    if u.vias.is_empty() { println!("areas: no room for the layer change of {} at {:.1},{:.1}", q.nets[i].name, p[0], p[1]); continue }
                    e.stamp(&mut t, &mut u);
                    us.push(u)
                }
                println!("areas {round}: planned through the vias, {:.1} s", t0.elapsed().as_secs_f32());
            }
            let gone = lone(&q, &e, c, &mut regions, &us, (g0 + 1) as u16);
            if gone > 0 { e.land = landing(&e, c, &regions); println!("areas {round}: {gone} outlines without a via or pad of their net go to ground") }
            let (mut cutoff, mut w) = cut_off(&q, &e, c, &regions, &us);
            println!("areas {round}: {} pieces, {} pins cut off, {:.1} s", w.1, cutoff.len(), t0.elapsed().as_secs_f32());
            // first on the planes themselves: a bridge of copper from the cut pin to the main piece of its net
            if !cutoff.is_empty() {
                let done = bridge(&q, &e, c, &mut regions, &us, &w, &cutoff, (g0 + 1) as u16);
                if done > 0 { (cutoff, w) = cut_off(&q, &e, c, &regions, &us); println!("areas {round}: {done} bridges, {} pieces, {} pins cut off, {:.1} s", w.1, cutoff.len(), t0.elapsed().as_secs_f32()) }
            }
            pcs = w.0; npc = w.1; pnet = w.3;
            if cutoff.is_empty() { break } if Instant::now() > until { CUT.store(true, Relaxed); break }
            stuck = cutoff.len() >= last;
            last = cutoff.len();
            // what is still cut looks for a new way down, to the main piece of its net only
            for u in us.iter_mut() { u.loose = 0 }
            e.land = landing(&e, c, &regions);
            for (l, m) in e.land.iter_mut().enumerate() { for k in 0..n { if m[k] > 0 && !w.2.contains(&pcs[l][k]) { m[k] = 0 } } }
            left = e.negotiate(&mut us, threads, iters, u64::MAX, until, "again", Some(cutoff));
        }
        for (l, r) in &regions { let mut v: Vec<u16> = r.clone(); v.sort(); v.dedup(); for id in v { if id == 0 || id as usize == g0 + 1 { continue } for p in outlines(c, &|k| r[k] == id) { if parea(&p) > 1. { zones.push((*l, id as usize - 1, p)) } } } zones.push((*l, g0, q.loops[0].clone())) }
    }
    for u in &us { if u.sealed > 0 { let why = match u.cap { Some(c) => format!(" (no way with at most {c} vias on its layers)"), None if u.lay != 0 => " (no way on its layers)".into(), None => String::new() }; println!("sealed {} {}{why}", q.nets[u.net].name, u.label) } } let mut show = 0; for u in &us { if !u.fixed && u.sealed == 0 && e.clash(u, false) > 0 && show < 25 { show += 1; let id = (u.net + 1) as u32; let w = u.paths.iter().flatten().find(|&&m| foreign(e.seen(u.cls, m as usize), id) > 0).copied().or(u.vias.first().copied()).unwrap_or(0) as usize; let p = e.xy(w % n); println!("conflict {} {} at {:.1},{:.1} {}", q.nets[u.net].name, u.label, p[0], p[1], q.layers[sl[w / n]].name) } }
    // 5 output, straight runs merged
    let mut segs: Vec<(usize, usize, P2, P2, f32)> = vec![]; let mut vias: Vec<(usize, P2)> = vec![]; let mut at = std::collections::HashSet::new();
    for u in &us { let nk = &e.neck[u.cls]; let wd = |m: u32| if !nk.is_empty() && nk[m as usize] == 1 { e.cls[thin].0 * 2. } else { e.cls[u.cls].0 * 2. }; for p in &u.paths { let mut i = 0; while i + 1 < p.len() { let (a, b) = (p[i] as i64, p[i + 1] as i64); if a / n as i64 != b / n as i64 { i += 1; continue } let d = b - a; let w = wd(p[i]).min(wd(p[i + 1])); let mut j = i + 1; while j + 1 < p.len() && p[j + 1] as i64 - p[j] as i64 == d && p[j + 1] as usize / n == p[j] as usize / n && wd(p[j]).min(wd(p[j + 1])) == w { j += 1 } segs.push((u.net, sl[a as usize / n], e.xy(a as usize % n), e.xy(p[j] as usize % n), w)); i = j } } for &v in &u.vias { if at.insert(v) { vias.push((u.net, e.xy(v as usize))) } } }
    for u in &us { if u.mate == usize::MAX || q.nets[u.net].mate < u.net { continue } let v = &us[u.mate]; let l = |u: &Unit| -> f32 { segs.iter().filter(|s| s.0 == u.net).map(|s| ((s.2[0] - s.3[0]).powi(2) + (s.2[1] - s.3[1]).powi(2)).sqrt()).sum() };
        let k = ((v.want + 2.5 * e.p) / e.p) as i64; let set: std::collections::HashSet<i64> = u.paths.iter().flatten().map(|&m| m as i64).collect(); let all: Vec<i64> = v.paths.iter().flatten().map(|&m| m as i64).collect(); let near = all.iter().filter(|&&m| (-k..=k).any(|y| (-k..=k).any(|x| set.contains(&(m + y * nx as i64 + x))))).count();
        println!("pair {} {}: {:.1} / {:.1} mm, together {:.0} %, vias {} / {}", q.nets[u.net].name, q.nets[v.net].name, l(u), l(v), 100. * near as f32 / all.len().max(1) as f32, u.vias.len(), v.vias.len()) }
    let supplies = match &coarse { Some(c) => widths(&q, &e, c, &Copper { regions: &regions, outer: &outer, pcs: &pcs }, &role, &vias, &sl, &pt), None => vec![] };
    for s in &supplies {
        let why = if !s.short() { "" } else if s.pads < s.need - 0.05 { ": SHORT, not possible at these pads" } else { ": SHORT" };
        let cut = if s.short() { format!(", narrowest around {:.1},{:.1} on {}: {} vias and {:.1} mm of copper", s.at[0], s.at[1], q.layers[s.layer].name, s.cut_vias, s.cut_mm) } else { String::new() };
        println!("width {} {:.1} A: needs {:.1} mm, reaches {:.1} mm from {} to {}{cut}, pads allow {:.1} mm{why}", q.nets[s.net].name, q.nets[s.net].amps, s.need, s.got, s.from, s.to, s.pads);
    }
    // a net laid as a track narrower than its current or its class asks for is short as well
    let mut short = supplies.iter().filter(|s| s.short()).count();
    for (i, p) in return_vias(&q, &e, &mut us, ground, &sl, &pl, false) {
        println!("return {} at {:.1},{:.1}: no ground via within {:.1} mm of the layer change", q.nets[i].name, p[0], p[1], q.nets[i].ret);
    }
    for u in us.iter().filter(|u| !u.plane && !u.fixed && !u.paths.is_empty() && matches!(role[u.net], b'S' | b'O')) {
        let (w, laid, amps) = (need(u.net), e.cls[u.cls].0 * 2., q.nets[u.net].amps);
        // the vias the current needs, not the number the rows are laid for; a unit laid again after the last rows has one via per change
        let (nv, got) = (via_full(amps, q.per_via(u.net)), if u.vias.is_empty() { 0 } else if u.rows { u.fewest } else { 1 });
        let few = if got > 0 && got < nv { format!(", {got} of {nv} vias at a layer change") } else { String::new() };
        if laid < w - 0.05 || !few.is_empty() { short += 1; println!("width {} {:.1} A: needs {:.2} mm, reaches {:.2} mm as a track{few}: SHORT", q.nets[u.net].name, amps, w, laid) }
    }
    // how pads join an area: 0 spokes (main ground), 1 solid, 2 spokes at drilled pads only, where four of them carry the net's current
    // a pad that would get fewer spokes on a layer than the board asks for is kept out of the area there: KiCad calls that a fault
    let how: Vec<u8> = (0..nn).map(|i| if zones.iter().any(|z| z.1 == i) { joint(i) } else { 1 }).collect();
    let mut bare: Vec<(usize, usize)> = vec![];
    let mut keep_out: Vec<(usize, usize)> = vec![];
    for (k, d) in q.pads.iter().enumerate() { if d.spoke < -1.5 { for l in 0..q.layers.len() { bare.push((k, l)) } } }
    if let (Some(c), Some(g0)) = (&coarse, ground) {
        for (j, (l, _)) in regions.iter().enumerate() { let mut m: Vec<u16> = pcs[j].iter().map(|&z| pnet[z as usize]).collect(); for (k, beside) in starved(&q, &e, *l, &mut m, &segs, &vias, &how) { bare.push((k, *l)); if beside { keep_out.push((k, *l)) } } }
        for (l, own) in &outer { let mut m = outer_fill(&q, &e, c, *l, own, g0, &segs, &vias); for (k, beside) in starved(&q, &e, *l, &mut m, &segs, &vias, &how) { bare.push((k, *l)); if beside { keep_out.push((k, *l)) } } }
        if !keep_out.is_empty() { println!("spokes: {} pads kept out of the area of their net on one layer, fewer than {} spokes fit there", keep_out.len(), q.spokes) }
    }
    let lay: Vec<usize> = regions.iter().map(|r| r.0).collect();
    let (errs, open) = check(&q, &segs, &vias, &e, &role, &pcs, npc, &pnet, &lay, &bare);
    let mut o = String::new(); for s in &segs { let _ = writeln!(o, "SEG {} {} {:.4} {:.4} {:.4} {:.4} {:.4}", q.nets[s.0].name, q.layers[s.1].name, s.2[0], s.2[1], s.3[0], s.3[1], s.4); } for v in &vias { let _ = writeln!(o, "VIA {} {:.4} {:.4} {:.4} {:.4}", q.nets[v.0].name, v.1[0], v.1[1], 2. * q.rv(v.0), 2. * q.rh(v.0)); }
    for (k, l) in &keep_out { let r = no_pour(&q.pads[*k]); let _ = writeln!(o, "NOFILL {} {} {}", q.layers[*l].name, r.len(), r.iter().map(|p| format!("{:.3} {:.3}", p[0], p[1])).collect::<Vec<_>>().join(" ")); }
    // nor may an area of another net lie bare in the window of a pad: no area is filled there, unless the pad's own net has one there
    for w in &q.opens { if !w.sole { continue } for l in 0..q.layers.len() {
        let meets = |z: &(usize, usize, Vec<P2>)| z.0 == l && (w.poly.iter().any(|&p| inside(&z.2, p)) || z.2.iter().any(|&p| inside(&w.poly, p)));
        if w.mask >> l & 1 == 1 && !zones.iter().any(|z| z.1 == w.net && meets(z)) && zones.iter().any(|z| meets(z)) { let _ = writeln!(o, "NOFILL {} {} {}", q.layers[l].name, w.poly.len(), w.poly.iter().map(|p| format!("{:.3} {:.3}", p[0], p[1])).collect::<Vec<_>>().join(" ")); } } }
    zones.sort_by(|a, b| parea(&b.2).partial_cmp(&parea(&a.2)).unwrap()); for (i, z) in zones.iter().enumerate() { let _ = writeln!(o, "ZONE {} {} {} {} {} {} {}", q.nets[z.1].name, q.layers[z.0].name, i + 1, q.keep_on(z.1, z.0), joint(z.1), z.2.len(), z.2.iter().map(|p| format!("{:.3} {:.3}", p[0], p[1])).collect::<Vec<_>>().join(" ")); }
    fs::write(&av[2], o).unwrap(); let len: f32 = segs.iter().map(|s| ((s.2[0] - s.3[0]).powi(2) + (s.2[1] - s.3[1]).powi(2)).sqrt()).sum(); let sealed = us.iter().filter(|u| u.sealed > 0).count();
    let cut = CUT.load(Relaxed);
    if cut { println!("stopped on the time limit of {secs:.0} s before the search had settled: this is what stood then, not what the engine reaches with more time") }
    println!("result conflicts {left} sealed {sealed} blind {blind} rule_errors {errs} open {open} width_short {short} tracks {} vias {} length {:.0} mm areas {} time {:.1} s stopped {} rounds {}", segs.len(), vias.len(), len, zones.len(), t0.elapsed().as_secs_f32(), cut as u8, e.rounds);
}
// ------------------------------------------------------------------ copper areas on the plane layers
const CELL: f32 = 0.25;
const PLAN_STEPS: u64 = 8_000_000;    // steps of the search the corridors may take to settle at once; then one after the other
const HEAVY_A: f32 = 1.5;     // a pour supply from this current on gets wide corridors, via groups and a measured width
const VIA_PITCH: f32 = 0.7;   // mm between the vias of one group
const BRANCH: f32 = 0.8;       // half width of the branch from a supply's corridor to a large pad that is no main part
const HALF: [f32; 8] = [0.1, 0.3, 0.8, 1.6, 2.0, 3.0, 4.0, 6.0]; // half widths a supply corridor may have
struct Plan { c: Eng, regions: Vec<(usize, Vec<u16>)>, spine: Vec<(usize, P2, f32)>, change: Vec<(usize, P2)>, heavy: Vec<Vec<Unit>> }

/// Corridors that must not touch, each as wide as fits, then growth into the free room. Two calls:
/// before routing (`laid` is None) only the wide corridors between the large pads of the heavy supplies are laid,
/// the heaviest first, and each is a wall from then on. A pin may then drop its via on such a corridor or on free plane.
/// After routing (`laid` holds the units and the heavy corridors of the first call) every supply gets its narrow
/// corridors through the vias that exist, so no via of another net can stand in them.
fn plan(q: &Input, e: &Eng, role: &[u8], pl: &[usize], threads: usize, until: Instant, laid: Option<(&[Unit], &[Vec<Unit>])>) -> Plan {
    let before = laid.is_none();
    let (laid, wide) = match laid { Some((u, h)) => (Some(u), h), None => (None, &[][..]) };
    let nn = q.nets.len();
    let bb = bbox(&q.loops[0]);
    let mut outerp = vec![pl[0]];
    if pl.len() > 1 { outerp.push(pl[pl.len() - 1]) }
    let inp: Vec<usize> = pl.iter().copied().filter(|l| !outerp.contains(l)).collect();
    let of = |r: u8| (0..nn).filter(|&i| role[i] == r).collect::<Vec<_>>();
    let mut groups = vec![(outerp[..1].to_vec(), of(b'G'))];
    if !inp.is_empty() { groups.push((inp, of(b'P'))) }
    let mut regions: Vec<(usize, Vec<u16>)> = pl.iter().map(|&l| (l, vec![])).collect();
    let mut spine: Vec<(usize, P2, f32)> = vec![];
    let (mut change, mut grid, mut heavy) = (vec![], None, vec![]);
    for (gi, (ls, ids)) in groups.into_iter().enumerate() {
        let mut c = Eng::new(bb, CELL, ls.len(), HALF.iter().map(|&h| (h, q.gap)).collect(), vec![(0.4, 0., q.gap)], 0.4, 24.);
        c.soft = atoms(c.nl * c.n);
        let (cn, nl) = (c.n, c.nl);
        // walls: board edge, holes, vias of other nets
        for k in 0..cn {
            let p = c.xy(k);
            let d = if !inside(&q.loops[0], p) || q.loops[1..].iter().any(|l| inside(l, p)) { -1. } else { q.loops.iter().map(|l| rim(l, p)).fold(f32::MAX, f32::min) };
            for (h, &half) in HALF.iter().enumerate() { if d < q.edge + half { for l in 0..nl { c.st[h][l * cn + k] = WALL } } }
            c.sv[0][k] = WALL;
            if d < q.edge + 0.3 { continue }
            let (fx, fy) = (((p[0] - e.o[0]) / e.p).round() as i32, ((p[1] - e.o[1]) / e.p).round() as i32);
            // a layer change needs a via place: anywhere near before routing, in the cell itself once the board is routed
            let r = if before { 4 } else { 1 };
            for y in (fy - r).max(0)..=(fy + r).min(e.ny as i32 - 1) { for x in (fx - r).max(0)..=(fx + r).min(e.nx as i32 - 1) {
                let m = y as usize * e.nx + x as usize;
                let s = e.sv[0][m];
                if laid.is_some() && (e.ov[0][m].load(Relaxed) > 0 || e.oh[0][m].load(Relaxed) > 0) { continue }
                if s == FREE { c.sv[0][k] = FREE } else if s != WALL && c.sv[0][k] == WALL { c.sv[0][k] = s }
            } }
        }
        // a via goes through every layer: no layer change where a corridor of a group planned before runs
        for &(i, p, _) in &spine {
            let (x0, y0, x1, y1) = c.window([p[0], p[1], p[0], p[1]], q.rv(i) + q.keep(i) + CELL);
            for y in y0..=y1 { for x in x0..=x1 { Eng::put(&mut c.sv[0][y * c.nx + x], (i + 1) as u16) } }
        }
        let block = |c: &mut Eng, b: [f32; 4], r: f32, id: u16, on: u32, far: &dyn Fn(P2) -> f32| {
            let (x0, y0, x1, y1) = c.window(b, r + HALF[HALF.len() - 1]);
            for y in y0..=y1 { for x in x0..=x1 {
                let k = y * c.nx + x;
                let d = far(c.xy(k));
                for (h, &half) in HALF.iter().enumerate() { if d < r + half { for l in (0..nl).filter(|l| on >> l & 1 == 1) { Eng::put(&mut c.st[h][l * cn + k], id) } } }
            } }
        };
        // one fine step more than the fill cuts: the fill is judged on the fine grid, and a corridor that only just
        // passes on the coarse one would be opened by the rounding
        // copper without a hole lies on its own layers only: on a plane it is a wall there, for the areas of every other net
        for d in &q.pads {
            let on = if d.hole > 0. { u32::MAX } else { (0..nl).filter(|&l| d.mask >> ls[l] & 1 == 1).fold(0, |m, l| m | 1 << l) };
            if on != 0 { block(&mut c, d.bb, q.keep(d.net) + e.p, if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 }, on, &|p| dist(&d.poly, p)) }
        }
        for u in laid.unwrap_or(&[]) { for &v in &u.vias {
            let a = e.xy(v as usize);
            let far = |p: P2| ((p[0] - a[0]).powi(2) + (p[1] - a[1]).powi(2)).sqrt();
            block(&mut c, [a[0], a[1], a[0], a[1]], q.rv(u.net) + q.keep(u.net) + e.p, (u.net + 1) as u16, u32::MAX, &far);
            let (x0, y0, x1, y1) = c.window([a[0], a[1], a[0], a[1]], 0.3);
            for y in y0..=y1 { for x in x0..=x1 { let k = y * c.nx + x; if far(c.xy(k)) < 0.3 { c.sv[0][k] = (u.net + 1) as u16 } } }
        } }
        if laid.is_none() {
            c.bias = vec![0; nl * cn];
            for d in q.pads.iter().filter(|d| d.hole == 0.) { let (x0, y0, x1, y1) = c.window(d.bb, 0.7); for y in y0..=y1 { for x in x0..=x1 { let k = y * c.nx + x; if dist(&d.poly, c.xy(k)) < 0.7 { for l in 0..nl { let b = &mut c.bias[l * cn + k]; *b = (*b + 6).min(30) } } } } }
        }
        // what has to be joined: pads of the net before routing, its vias afterwards
        let want = |i: usize| width(q.nets[i].amps, q.layers[ls[0]].oz, true, q.rise).clamp(0.6, 12.);
        let room = |c: &Eng, b: [f32; 4], id: u16, radii: &[f32], via: bool, far: &dyn Fn(P2) -> f32| -> Vec<u32> {
            let mut v = vec![];
            for &r in radii {
                v.clear();
                let (x0, y0, x1, y1) = c.window(b, r);
                for y in y0..=y1 { for x in x0..=x1 {
                    let k = y * c.nx + x;
                    if far(c.xy(k)) >= r || (via && c.sv[0][k] != FREE && c.sv[0][k] != id) { continue }
                    for l in 0..nl { let s = c.st[0][l * cn + k]; if s == FREE || s == id { v.push((l * cn + k) as u32) } }
                } }
                if v.len() >= 4 { break }
            }
            v
        };
        const WIDEN: [f32; 4] = [0.8, 1.4, 2.2, 3.2];
        let mut us: Vec<Unit> = wide.get(gi).cloned().unwrap_or_default();
        let mut tight = 0;
        for &i in &ids {
            let id = (i + 1) as u16;
            let mut terms: Vec<(Vec<u32>, bool)> = vec![];
            let mut of_pad: Vec<usize> = vec![];
            for &p in &q.nets[i].pads {
                let d = &q.pads[p];
                if laid.is_some() && d.hole == 0. { continue }
                let v = room(&c, d.bb, id, &WIDEN, d.hole == 0., &|p| dist(&d.poly, p));
                if v.is_empty() { println!("plan: {} {}.{} has no room for its area", q.nets[i].name, d.part, d.num) } else { terms.push((v, d.hole > 0. || d.big || parea(&d.poly) >= MAIN_PAD)); of_pad.push(p) }
            }
            for u in laid.unwrap_or(&[]).iter().filter(|u| u.net == i) {
                let mut seen: Vec<P2> = vec![];
                for &v in &u.vias {
                    let a = e.xy(v as usize);
                    let far = |p: P2| ((p[0] - a[0]).powi(2) + (p[1] - a[1]).powi(2)).sqrt();
                    if seen.iter().any(|&s| far(s) < 1.) { continue }
                    seen.push(a);
                    let t = room(&c, [a[0], a[1], a[0], a[1]], id, &[0.36, 0.6], false, &far);
                    if t.is_empty() { tight += 1 } else { terms.push((t, u.fixed)) }
                }
                if u.vias.is_empty() && u.plane {
                    let a = e.xy(u.terms[0][0] as usize % e.n);
                    let t = room(&c, [a[0], a[1], a[0], a[1]], id, &WIDEN, true, &|p| ((p[0] - a[0]).powi(2) + (p[1] - a[1]).powi(2)).sqrt());
                    if !t.is_empty() { terms.push((t, false)) }
                }
            }
            if terms.is_empty() { continue }
            // a wide corridor may narrow close to what it joins
            for (t, _) in &terms { let k0 = t[t.len() / 2] as usize % cn; let a = c.xy(k0); let (x0, y0, x1, y1) = c.window([a[0], a[1], a[0], a[1]], 1.2); for h in 1..HALF.len() { for y in y0..=y1 { for x in x0..=x1 { for l in 0..nl { let m = l * cn + y * c.nx + x; let s = c.st[0][m]; if s == FREE || s == id { c.st[h][m] = id } } } } } }
            let main: Vec<Vec<u32>> = terms.iter().filter(|t| t.1).map(|t| t.0.clone()).collect();
            if before && main.len() > 1 && q.nets[i].amps >= HEAVY_A {
                // the current flows between the main parts: their corridor gets the whole width. The other large pads
                // (capacitors, diodes) hang on it with a branch of moderate width, so the board is not walled up.
                let parts: Vec<usize> = main_parts(q, &q.nets[i]).into_iter().flat_map(|p| p.1).collect();
                let path: Vec<Vec<u32>> = terms.iter().zip(&of_pad).filter(|(t, p)| t.1 && parts.contains(p)).map(|(t, _)| t.0.clone()).collect();
                // a net with a wider clearance than the planes plans its corridor wider by the difference on each side: the classes
                // of the corridors stand the gap of the planes apart, and what its own clearance takes must not come out of its width
                let more = q.keep(i) - q.gap;
                let all = if path.len() > 1 { us.push(Unit { net: i, terms: path, want: want(i) / 2. + more, mate: usize::MAX, ..Default::default() }); BRANCH.min(want(i) / 2.) } else { want(i) / 2. };
                us.push(Unit { net: i, terms: main, want: all + more, mate: usize::MAX, ..Default::default() })
            }
            else if before {}
            else { us.push(Unit { net: i, terms: terms.into_iter().map(|t| t.0).collect(), want: 0.3, mate: usize::MAX, len: 1e6, ..Default::default() }) }
        }
        if tight > 0 { println!("areas: {tight} vias stand too close to other nets for an area to reach them") }
        if us.is_empty() { heavy.push(vec![]); continue }
        // a corridor that stands becomes a wall for every other net
        let wall = |c: &mut Eng, u: &Unit| { let id = (u.net + 1) as u16; for b in 0..HALF.len() { for &m in &u.cells[b] { Eng::put(&mut c.st[b][m as usize], id) } } };
        // heavy corridors, the heaviest first: each takes the widest class that still exists and then stands
        // as a wall for all that is laid later, so it keeps that width
        let mut t = Thr::new(&c);
        let mut order: Vec<usize> = (0..us.len()).filter(|&i| before || us[i].fixed).collect();
        order.sort_by(|&a, &b| q.nets[us[b].net].amps.partial_cmp(&q.nets[us[a].net].amps).unwrap());
        for &i in &order {
            if before {
                let top = (1..HALF.len()).find(|&h| HALF[h] >= 0.95 * us[i].want).unwrap_or(HALF.len() - 1);
                let mut got = None;
                for h in (0..=top).rev() { us[i].cls = h; got = c.route(&mut t, &us[i]); if got.is_some() { break } }
                if got.is_none() { t.lax = true; t.missed = 0; got = c.route(&mut t, &us[i]); t.lax = false; println!("corridor {}: {} of {} large pads walled in", q.nets[us[i].net].name, t.missed, us[i].terms.len()) }
                let Some((paths, vias, _)) = got else { continue };
                us[i].paths = paths; us[i].vias = vias; us[i].fixed = true;
            }
            c.stamp(&mut t, &mut us[i]);
            c.count(&us[i], false);
            wall(&mut c, &us[i]);
        }
        // the vias of the parts that stand on a corridor will cut holes into it. Once every heavy corridor has its place,
        // each may take a wider class to make up for that, where the others leave the room: none is squeezed by it
        for &i in order.iter().filter(|_| before) {
            let fits = |need: f32| (1..HALF.len()).find(|&h| HALF[h] >= 0.95 * need).unwrap_or(HALF.len() - 1);
            let now = us[i].cls;
            if us[i].paths.is_empty() || now != fits(us[i].want) { continue }
            let lost = holes(q, &c, role, us[i].net, &us[i].paths, HALF[now]);
            for h in (now + 1..=fits(us[i].want + lost / 2.)).rev() {
                us[i].cls = h;
                let Some((paths, vias, _)) = c.route(&mut t, &us[i]) else { us[i].cls = now; continue };
                us[i].paths = paths; us[i].vias = vias;
                c.stamp(&mut t, &mut us[i]);
                c.count(&us[i], false);
                wall(&mut c, &us[i]);
                break
            }
        }
        us.retain(|u| !u.paths.is_empty() || !u.fixed && !before);
        heavy.push(us.iter().filter(|u| u.fixed).cloned().collect());
        // narrow corridors: all at once, narrower where they cross
        for u in us.iter_mut().filter(|u| !u.fixed) { u.cls = 1 }
        let mut left = 0;
        if !before {
            let nt = threads.min(us.len());
            // a few rounds only, counted in steps of the search and not by the clock: a busy machine gives the same plan
            left = c.negotiate(&mut us, nt, 40, PLAN_STEPS, until, "corridors", None);
        }
        if left > 0 {
            // corridors that still cross are laid again one after the other, the one with the most points first,
            // and each is a wall for the next: none can cross. A point that is walled in stays cut and gets a track.
            let mut bad: Vec<usize> = (0..us.len()).filter(|&i| !us[i].fixed && c.clash(&us[i], false) > 0).collect();
            bad.sort_by_key(|&i| std::cmp::Reverse(us[i].terms.len()));
            for &i in &bad { c.count(&us[i], false) }
            for i in 0..us.len() { if !us[i].fixed && !bad.contains(&i) { wall(&mut c, &us[i]) } }
            let mut lost = 0;
            for &i in &bad {
                t.lax = true; t.missed = 0;
                let got = c.route(&mut t, &us[i]);
                t.lax = false;
                let (paths, vias, _) = got.unwrap_or_default();
                if paths.is_empty() { lost += us[i].terms.len() } else { lost += t.missed }
                us[i].paths = paths; us[i].vias = vias;
                c.stamp(&mut t, &mut us[i]);
                c.count(&us[i], false);
                wall(&mut c, &us[i]);
            }
            println!("areas: {} corridors crossed and were laid again, {lost} points walled in", bad.len());
        }
        // growth: every free cell goes to the net that needs it most, measured in its own width
        let mut own = vec![0u16; nl * cn];
        let mut cost = vec![f32::MAX; nl * cn];
        // room beside every corridor (its half width and the gap) belongs to the nearest corridor:
        // an area that grew up to a foreign spine would make that spine step back and cut itself
        let mut keep = vec![(f32::MAX, 0u16); nl * cn];
        for u in &us {
            let id = (u.net + 1) as u16;
            let r = HALF[u.cls] + q.widest() + CELL / 2.;
            for &m in u.paths.iter().flatten() {
                let (l, a) = (m as usize / cn, c.xy(m as usize % cn));
                let (x0, y0, x1, y1) = c.window([a[0], a[1], a[0], a[1]], r);
                for y in y0..=y1 { for x in x0..=x1 {
                    let k = y * c.nx + x;
                    let b = c.xy(k);
                    let d = (b[0] - a[0]).hypot(b[1] - a[1]);
                    let t = &mut keep[l * cn + k];
                    if d <= r && d - HALF[u.cls] < t.0 { *t = (d - HALF[u.cls], id) }
                } }
            }
        }
        let mut reach = vec![0f32; nn];
        for u in us.iter().filter(|u| u.fixed) { reach[u.net] = reach[u.net].max(HALF[u.cls]) }
        let mut hp: BinaryHeap<(std::cmp::Reverse<u32>, u32)> = BinaryHeap::new();
        for u in &us {
            let id = (u.net + 1) as u16;
            let mut put = |m: usize| if own[m] == 0 { own[m] = id; cost[m] = 0.; hp.push((std::cmp::Reverse(0), m as u32)) };
            for &m in u.paths.iter().flatten() { put(m as usize) }
            if u.paths.is_empty() { for t in &u.terms { put(t[0] as usize) } }
        }
        while let Some((std::cmp::Reverse(f), m)) = hp.pop() {
            let m = m as usize;
            if f as f32 > cost[m] * 4096. + 1. { continue }
            let (id, i) = (own[m], own[m] as usize - 1);
            let w = want(i);
            let lim = if before { (reach[i] + 1.5) / w } else { 0.5f32.max(if role[i] == b'G' { 6. / w } else { 1.0 + 3.0 / w }) };
            let (l, k) = (m / cn, m % cn);
            let (x, y) = (k % c.nx, k / c.nx);
            let here = cost[m];
            let mut go = |j: usize, ng: f32| { let s = c.st[0][j]; if ng < lim && ng < cost[j] - 1e-5 && (s == FREE || s == id) && (keep[j].1 == 0 || keep[j].1 == id || keep[j].0 > q.gap + (q.keep(i) - q.keep(keep[j].1 as usize - 1)).max(0.) + CELL / 2.) { cost[j] = ng; own[j] = id; hp.push((std::cmp::Reverse((ng * 4096.) as u32), j as u32)) } };
            if q.nets[i].amps >= 3. { for o in 0..nl { if o != l { go(o * cn + k, here + 0.1) } } }
            for d in 0..8 { let (a, b) = (x as i32 + DX[d], y as i32 + DY[d]); if a >= 0 && b >= 0 && a < c.nx as i32 && b < c.ny as i32 { go(l * cn + b as usize * c.nx + a as usize, here + CELL * if d % 2 == 1 { 1.414 } else { 1. } / w) } }
        }
        // cells under walls join the area beside them, so outlines stay simple; the fill cuts the holes
        for _ in 0..4 { let old = own.clone(); for l in 0..nl { for y in 1..c.ny - 1 { for x in 1..c.nx - 1 { let m = l * cn + y * c.nx + x; if old[m] != 0 || c.st[0][m] == FREE { continue } let near = [old[m - 1], old[m + 1], old[m - c.nx], old[m + c.nx]]; if let Some(&v) = near.iter().find(|&&v| v > 0 && near.iter().filter(|&&w| w == v).count() >= 2) { own[m] = v } } } } }
        for u in &us {
            for &m in u.paths.iter().flatten() { spine.push((u.net, c.xy(m as usize % cn), HALF[u.cls])) }
            println!("corridor {} {:.1} A: {:.1} mm wide of {:.1} wanted, {} points, {} layer changes", q.nets[u.net].name, q.nets[u.net].amps, HALF[u.cls] * 2., want(u.net), u.terms.len(), u.vias.len());
            if u.fixed && !before { continue }
            for &v in &u.vias { let p = c.xy(v as usize); if c.sv[0][v as usize] != (u.net + 1) as u16 || before { change.push((u.net, p)) } }
        }
        for (j, &l) in ls.iter().enumerate() { regions.iter_mut().find(|r| r.0 == l).unwrap().1 = own[j * cn..(j + 1) * cn].to_vec() }
        grid = Some(c);
    }
    let c = grid.unwrap_or_else(|| Eng::new(bb, CELL, 1, vec![(0.3, q.gap)], vec![(0.4, 0., q.gap)], 0.4, 24.));
    Plan { c, regions, spine, change, heavy }
}

/// Width in mm that the vias of the parts on a corridor are expected to take from it: every pad of another net inside the
/// corridor gets a via through all layers (a pad of a track net every second time), and its hole in the area is `hole` wide
/// and long. Averaged over the length of the corridor.
fn holes(q: &Input, c: &Eng, role: &[u8], net: usize, paths: &[Vec<u32>], half: f32) -> f32 {
    let hole = 2. * q.rv(net) + 2. * q.keep(net) + CELL;
    let spine: Vec<P2> = paths.iter().flatten().map(|&m| c.xy(m as usize % c.n)).collect();
    if spine.len() < 2 { return 0. }
    let bb = spine.iter().fold([1e9, 1e9, -1e9, -1e9f32], |b, p| [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])]);
    let on = |d: &&Pad| d.c[0] > bb[0] - half && d.c[0] < bb[2] + half && d.c[1] > bb[1] - half && d.c[1] < bb[3] + half
        && spine.iter().any(|p| (p[0] - d.c[0]).hypot(p[1] - d.c[1]) < half);
    let n: f32 = q.pads.iter().filter(|d| d.hole == 0. && d.net != net && d.net != usize::MAX).filter(on).map(|d| if role[d.net] == b'S' { 0.5 } else { 1. }).sum();
    n * hole * hole / (spine.len() as f32 * CELL)
}

/// Area copper that holds no via and no drilled pad of its net joins nothing: KiCad keeps such an outline filled and calls it
/// isolated copper. Its cells go to ground. Returns how many outlines went.
fn lone(q: &Input, e: &Eng, c: &Eng, regions: &mut [(usize, Vec<u16>)], us: &[Unit], ground: u16) -> usize {
    let cell = |p: P2| -> usize { let (x, y) = (((p[0] - c.o[0]) / c.p).round(), ((p[1] - c.o[1]) / c.p).round()); if x < 0. || y < 0. || x >= c.nx as f32 || y >= c.ny as f32 { usize::MAX } else { y as usize * c.nx + x as usize } };
    let mut at: Vec<(usize, u16)> = us.iter().flat_map(|u| u.vias.iter().map(|&v| (cell(e.xy(v as usize)), (u.net + 1) as u16))).collect();
    at.extend(q.pads.iter().filter(|d| d.hole > 0. && d.net != usize::MAX && d.spoke > -1.5).map(|d| (cell(d.c), (d.net + 1) as u16)));
    let mut gone = 0;
    for (_, r) in regions.iter_mut() {
        let mut z = vec![0u32; c.n]; let mut num = 0u32; let mut st = vec![];
        for k in 0..c.n { if r[k] == ground || r[k] == 0 || z[k] > 0 { continue } num += 1; z[k] = num; st.push(k);
            while let Some(a) = st.pop() { for j in [a + 1, a.wrapping_sub(1), a + c.nx, a.wrapping_sub(c.nx)] { if j < c.n && r[j] == r[k] && z[j] == 0 && (j / c.nx == a / c.nx || j % c.nx == a % c.nx) { z[j] = num; st.push(j) } } } }
        let mut held = vec![false; num as usize + 1]; for &(k, id) in &at { if k < c.n && r[k] == id { held[z[k] as usize] = true } }
        for k in 0..c.n { if z[k] > 0 && !held[z[k] as usize] { r[k] = ground } }
        gone += held.iter().skip(1).filter(|h| !**h).count();
    }
    gone
}

/// Where a via of a net may drop: one cell inside its own area (areas of other nets step back from the ring in the fill).
fn landing(e: &Eng, c: &Eng, regions: &[(usize, Vec<u16>)]) -> Vec<Vec<u16>> {
    let k = 1;
    regions.iter().map(|(_, r)| (0..e.n).map(|i| {
        let p = e.xy(i);
        let (x, y) = (((p[0] - c.o[0]) / c.p).round() as i32, ((p[1] - c.o[1]) / c.p).round() as i32);
        let at = |x: i32, y: i32| if x < 0 || y < 0 || x >= c.nx as i32 || y >= c.ny as i32 { 0 } else { r[(y * c.nx as i32 + x) as usize] };
        let v = at(x, y);
        if at(x + k, y) == v && at(x - k, y) == v && at(x, y + k) == v && at(x, y - k) == v { v } else { 0 }
    }).collect()).collect()
}

/// Vias of other nets keep off the corridors.
fn guard(q: &Input, e: &mut Eng, spine: &[(usize, P2, f32)]) {
    for v in 0..e.vcl.len() {
        let mut m = vec![FREE; e.n];
        for &(i, p, _) in spine {
            let r = e.vcl[v].0 + q.keep(i) + 0.12;
            let (x0, y0, x1, y1) = e.window([p[0], p[1], p[0], p[1]], r);
            for y in y0..=y1 { for x in x0..=x1 { let k = y * e.nx + x; let s = e.xy(k); if (s[0] - p[0]).powi(2) + (s[1] - p[1]).powi(2) < r * r { Eng::put(&mut m[k], (i + 1) as u16) } } }
        }
        for k in 0..e.n { if m[k] != FREE { Eng::put(&mut e.sv[v][k], m[k]) } }
    }
}

/// Copper pieces: number per node and plane layer, count, pieces that belong to the main part of their net, net + 1 of every piece.
type Pieces = (Vec<Vec<u32>>, usize, std::collections::HashSet<u32>, Vec<u16>);

/// Joins cut pins on the planes themselves: a narrow bridge of copper from the pin's via to the main piece of its net,
/// through ground only and clear of every hole of another net. The cells under a bridge change their owner.
/// Returns the number of pins joined; the caller counts the pieces again, that count is what holds.
fn bridge(q: &Input, e: &Eng, c: &Eng, regions: &mut [(usize, Vec<u16>)], us: &[Unit], w: &Pieces, cutoff: &[usize], ground: u16) -> usize {
    const KEPT: f32 = 0.1;              // half of the narrowest copper the fill keeps, as in pieces()
    const WIDER: [f32; 2] = [0.2, 0.];  // extra half width of a bridge: the wide one is tried first
    const REACH: f32 = 80.;             // longest bridge, in nodes of new copper
    const TRIES: usize = 60000;         // nodes looked at for one pin
    let (n, nx, nl) = (e.n, e.nx, regions.len());
    // holes in the planes: FREE, the one net that may stay, or WALL
    let holes = |extra: f32| -> Vec<u16> {
        let mut m = vec![FREE; n];
        let mut cut = |b: [f32; 4], r: f32, id: u16, far: &dyn Fn(P2) -> f32| {
            let (x0, y0, x1, y1) = e.window(b, r);
            for y in y0..=y1 { for x in x0..=x1 { let k = y * nx + x; if far(e.xy(k)) < r { Eng::put(&mut m[k], id) } } }
        };
        for u in us { for &v in &u.vias {
            let p = e.xy(v as usize);
            cut([p[0], p[1], p[0], p[1]], q.rv(u.net) + q.keep(u.net) + KEPT + extra, (u.net + 1) as u16, &|s| (s[0] - p[0]).hypot(s[1] - p[1]));
        } }
        for d in q.pads.iter().filter(|d| d.hole > 0.) {
            let r = if d.mask == 0 { q.hc.max(q.gap) } else { q.keep(d.net) } + KEPT + extra;
            cut(d.bb, r, if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 }, &|s| dist(&d.poly, s));
        }
        for l in &q.loops { for i in 0..l.len() {
            let (a, b) = (l[i], l[(i + 1) % l.len()]);
            cut(bbox(&[a, b]), q.edge + KEPT + extra, WALL, &|s| seg_pt(a, b, s));
        } }
        m
    };
    // per clearance of the net that is bridged: the holes of the others are wider for a net with a wider clearance
    let mut maps: HashMap<u32, Vec<Vec<u16>>> = HashMap::new();
    let mut main = w.2.clone();
    let mut fresh: HashMap<u32, u16> = HashMap::new();
    let mut layers_of: HashMap<u16, Vec<usize>> = HashMap::new();
    let (mut g, mut seen, mut par, mut round) = (vec![0f32; nl * n], vec![0u32; nl * n], vec![0u8; nl * n], 0u32);
    let step = [1i64, -1, nx as i64, -(nx as i64)];
    let mut done = 0;
    for &ui in cutoff {
        let u = &us[ui];
        let id = (u.net + 1) as u16;
        if id == ground || u.vias.is_empty() { continue }
        let layers = layers_of.entry(id).or_insert_with(|| (0..nl).filter(|&l| regions[l].1.contains(&id)).collect()).clone();
        let own = |l: usize, k: usize| { let z = w.0[l][k]; z > 0 && w.3[z as usize] == id };
        let mut path: Vec<usize> = vec![];
        let mut wide = 0.;
        let more = q.keep(u.net) - q.gap;
        let between = q.pair(u.net, (ground as usize).wrapping_sub(1));
        for (hole, &extra) in maps.entry(more.to_bits()).or_insert_with(|| WIDER.iter().map(|&x| holes(x + more)).collect()).iter().zip(&WIDER) {
            // copper of the bridge is kept by the fill when all cells around it belong to the net
            let reach = between + KEPT + c.p / 2. + 0.005 + extra;
            let span = |v: f32, o: f32| (((v - reach - o) / c.p).ceil() as i64, ((v + reach - o) / c.p).floor() as i64);
            let free = |l: usize, k: usize| -> bool {
                if hole[k] != FREE && hole[k] != id { return false }
                let p = e.xy(k);
                let ((x0, x1), (y0, y1)) = (span(p[0], c.o[0]), span(p[1], c.o[1]));
                if x0 < 0 || y0 < 0 || x1 >= c.nx as i64 || y1 >= c.ny as i64 { return false }
                (y0..=y1).all(|y| (x0..=x1).all(|x| { let o = regions[l].1[y as usize * c.nx + x as usize]; o == id || o == ground }))
            };
            let known = |l: usize, k: usize| own(l, k) || fresh.get(&((l * n + k) as u32)) == Some(&id);
            let joined = |l: usize, k: usize| (own(l, k) && main.contains(&w.0[l][k])) || fresh.get(&((l * n + k) as u32)) == Some(&id);
            round += 1;
            let mut heap: BinaryHeap<(std::cmp::Reverse<u32>, u32)> = BinaryHeap::new();
            for &v in &u.vias { for &l in &layers {
                let m = l * n + v as usize;
                if known(l, v as usize) || free(l, v as usize) { seen[m] = round; g[m] = 0.; par[m] = 255; heap.push((std::cmp::Reverse(0), m as u32)) }
            } }
            let (mut end, mut tries) = (usize::MAX, 0);
            while let Some((std::cmp::Reverse(f), m)) = heap.pop() {
                let m = m as usize;
                if f as f32 > g[m] * 16. + 1. { continue }
                let (l, k) = (m / n, m % n);
                if joined(l, k) { end = m; break }
                tries += 1;
                if tries > TRIES { break }
                for d in 0..4 {
                    let j = k as i64 + step[d];
                    if j < 0 || j >= n as i64 || (d < 2 && j as usize / nx != k / nx) { continue }
                    let j = j as usize;
                    let old = known(l, j);
                    if !old && !free(l, j) { continue }
                    let ng = g[m] + if old { 0.1 } else { 1. };
                    let mj = l * n + j;
                    if ng <= REACH && (seen[mj] != round || ng < g[mj] - 1e-4) { seen[mj] = round; g[mj] = ng; par[mj] = d as u8; heap.push((std::cmp::Reverse((ng * 16.) as u32), mj as u32)) }
                }
            }
            if end == usize::MAX { continue }
            let mut m = end;
            loop { path.push(m); let d = par[m]; if d == 255 { break } m = (m as i64 - step[d as usize]) as usize }
            wide = extra;
            break
        }
        if path.is_empty() { continue }
        done += 1;
        let reach = q.pair(u.net, (ground as usize).wrapping_sub(1)) + KEPT + c.p / 2. + 0.005 + wide;
        for &m in &path {
            let (l, k) = (m / n, m % n);
            if own(l, k) { main.insert(w.0[l][k]); continue }
            fresh.insert(m as u32, id);
            let p = e.xy(k);
            let span = |v: f32, o: f32| (((v - reach - o) / c.p).ceil() as usize, ((v + reach - o) / c.p).floor() as usize);
            let ((x0, x1), (y0, y1)) = (span(p[0], c.o[0]), span(p[1], c.o[1]));
            for y in y0..=y1 { for x in x0..=x1 { regions[l].1[y * c.nx + x] = id } }
        }
    }
    done
}

/// Plane pins without a via on the main piece of their area, and the pieces themselves.
fn cut_off(q: &Input, e: &Eng, c: &Eng, regions: &[(usize, Vec<u16>)], us: &[Unit]) -> (Vec<usize>, Pieces) {
    let w = pieces(q, e, c, regions, us);
    // joined means: the centre of the via stands on copper of its own net after all cuts, and that copper is the main part
    let on = |u: &Unit, v: usize| (0..regions.len()).any(|l| { let z = w.0[l][v]; z > 0 && w.3[z as usize] == (u.net + 1) as u16 && w.2.contains(&z) });
    ((0..us.len()).filter(|&i| us[i].plane && (us[i].sealed > 0 || !us[i].vias.iter().any(|&v| on(&us[i], v as usize)))).collect(), w)
}

/// Up to `want` free via places near p on a board that is already routed, each on the net's own area on two layers.
fn spots(e: &Eng, p: P2, want: usize, net: usize) -> Vec<u32> {
    let id = (net + 1) as u16; let (sv, ov, oh) = (&e.sv[e.vk(net)], &e.ov[e.vk(net)], &e.oh[e.vk(net)]);
    let (x0, y0, x1, y1) = e.window([p[0], p[1], p[0], p[1]], 1.5);
    let mut v: Vec<(i32, usize)> = vec![];
    for y in y0..=y1 { for x in x0..=x1 {
        let k = y * e.nx + x;
        if e.land.iter().filter(|m| m[k] == id).count() < 2 { continue }
        if (sv[k] == FREE || sv[k] == id) && ov[k].load(Relaxed) == 0 && oh[k].load(Relaxed) == 0 { let a = e.xy(k); v.push((((a[0] - p[0]).hypot(a[1] - p[1]) * 1000.) as i32, k)) }
    } }
    v.sort();
    let gap = (0.7 / e.p).round() as i32;
    let mut got: Vec<u32> = vec![];
    for (_, k) in v {
        if got.len() >= want { break }
        let far = |g: u32| ((g as usize % e.nx) as i32 - (k % e.nx) as i32).pow(2) + ((g as usize / e.nx) as i32 - (k / e.nx) as i32).pow(2);
        if got.iter().all(|&g| far(g) >= gap * gap) { got.push(k as u32) }
    }
    got
}

// vias of one pad: inside an exposed pad, else beside it on the pad's own copper area; each must drop onto the area of its net
fn pads_ties(e: &mut Eng, d: &Pad, want: usize, net: usize, c: &Eng, outer: &[(usize, Vec<u16>)], cp: f32, loose: u32) -> usize {
    let id = (net + 1) as u16; let (x0, y0, x1, y1) = e.window(d.bb, if d.big { 0. } else { 3. }); let mut v = vec![]; for y in y0..=y1 { for x in x0..=x1 { let k = y * e.nx + x; let p = e.xy(k); let a = dist(&d.poly, p); if d.big != (a == 0. && rim(&d.poly, p) > 0.2) { continue } if !d.big { let j = ((p[1] - c.o[1]) / cp).round() as usize * c.nx + ((p[0] - c.o[0]) / cp).round() as usize; if j >= c.n || !outer.iter().any(|(l, m)| d.mask >> l & 1 == 1 && m[j] == id) { continue } }
        if (e.sv[e.vk(net)][k] == FREE || e.sv[e.vk(net)][k] == id) && e.land.iter().enumerate().any(|(j, m)| m[k] == id || (loose >> j & 1 == 1 && m[k] == e.gnd)) { v.push(((if d.big { ((p[0] - d.c[0]).powi(2) + (p[1] - d.c[1]).powi(2)).sqrt() } else { a } * 1000.) as i32, k)) } } }
    v.sort(); let sp = (0.7 / e.p).round() as i32; let mut got = 0; let mut t = TIES.lock().unwrap(); for (_, m) in v { if got >= want { break } if t.iter().any(|&(o, k)| { let k = k as usize; let (a, b) = ((k % e.nx) as i32 - (m % e.nx) as i32, (k / e.nx) as i32 - (m / e.nx) as i32); let s = if o == net { sp } else { sp + 3 }; a * a + b * b < s * s }) { continue } got += 1; t.push((net, m as u32)) } got }
/// A hole of net `o` (usize::MAX: none) in the area copper of every other net on a layer: `r0` and the gap of the two nets that
/// meet there.
fn hole_in(q: &Input, e: &Eng, m: &mut [u16], layer: usize, b: [f32; 4], r0: f32, o: usize, bare: bool, far: f32, f: &dyn Fn(P2) -> f32) {
    let own = q.keep_on(o, layer);
    let (x0, y0, x1, y1) = e.window(b, r0 + far.max(own).max(if bare { q.hc } else { 0. }));
    let id = if o == usize::MAX { 0 } else { (o + 1) as u16 };
    for y in y0..=y1 { for x in x0..=x1 {
        let k = y * e.nx + x;
        if m[k] == 0 || m[k] == id { continue }
        let g = own.max(q.keep_on(m[k] as usize - 1, layer));
        if f(e.xy(k)) < r0 + if bare { q.hc.max(g) } else { g } - EPS { m[k] = 0 }
    } }
}

/// The area copper of an outer layer as KiCad fills it: every area inside its outline and ground in the rest, cut back from the
/// board edge, from the other areas and from the pads, tracks and vias of other nets by the gap of each pair of nets. Net number + 1
/// per node, 0 for none.
fn outer_fill(q: &Input, e: &Eng, c: &Eng, layer: usize, own: &[u16], g0: usize, segs: &[(usize, usize, P2, P2, f32)], vias: &[(usize, P2)]) -> Vec<u16> {
    let (half, far, plain) = (0.1f32, q.widest(), upright(q));
    let mut gaps: Vec<f32> = own.iter().filter(|&&v| v != 0).map(|&v| q.keep_on(v as usize - 1, layer)).chain([q.keep_on(g0, layer)]).collect();
    gaps.sort_by(|a, b| a.partial_cmp(b).unwrap());
    gaps.dedup();
    let at = |p: P2| -> u16 {
        let (x, y) = (((p[0] - c.o[0]) / c.p).round(), ((p[1] - c.o[1]) / c.p).round());
        if x < 0. || y < 0. || x >= c.nx as f32 || y >= c.ny as f32 { 0 } else { let v = own[y as usize * c.nx + x as usize]; if v == 0 { (g0 + 1) as u16 } else { v } }
    };
    let dirs = [[1., 0.], [-1., 0.], [0., 1.], [0., -1.], [0.7071, 0.7071], [-0.7071, 0.7071], [0.7071, -0.7071], [-0.7071, -0.7071f32]];
    let mixed = own.iter().any(|&v| v != 0);
    let (lo, hi) = (e.xy(0), e.xy(e.n - 1));
    let mut m: Vec<u16> = (0..e.n).map(|k| {
        let p = e.xy(k);
        let z = at(p);
        // two areas that meet: both step back here, which is never more copper than KiCad leaves
        if z == 0 || (mixed && dirs.iter().any(|d| gaps.iter().any(|&g| { let b = at([p[0] + d[0] * (g + half), p[1] + d[1] * (g + half)]); b != z && b != 0 && q.pair_on(z as usize - 1, b as usize - 1, layer) > g - EPS }))) { return 0 }
        if plain && p[0] > lo[0] + 3. && p[1] > lo[1] + 3. && p[0] < hi[0] - 3. && p[1] < hi[1] - 3. { return z }
        if q.loops.iter().any(|l| rim(l, p) < q.edge + half) || !inside(&q.loops[0], p) { 0 } else { z }
    }).collect();
    for v in vias { let p = v.1; hole_in(q, e, &mut m, layer, [p[0], p[1], p[0], p[1]], q.rv(v.0) + half, v.0, false, far, &|s| (s[0] - p[0]).hypot(s[1] - p[1])) }
    for d in &q.pads { if d.mask >> layer & 1 == 1 || (d.hole > 0. && d.mask == 0) { hole_in(q, e, &mut m, layer, d.bb, half, d.net, d.mask == 0, far, &|s| dist(&d.poly, s)) } }
    for s in segs.iter().filter(|s| s.1 == layer) { hole_in(q, e, &mut m, layer, bbox(&[s.2, s.3]), s.4 / 2. + half, s.0, false, far, &|p| seg_pt(s.2, s.3, p)) }
    m
}

/// The spokes of a pad, each as the point where it leaves the pad and the point where KiCad looks whether it reaches the area:
/// beyond the relief gap by half the narrowest copper the area keeps. They run along the sides of the pad's box in its own frame;
/// a pad narrower than the narrowest area copper gets none.
fn spokes(d: &Pad) -> Vec<(P2, P2)> {
    let a = d.spoke.to_radians();
    let (c, s) = (a.cos(), a.sin());
    let b = bbox(&d.poly.iter().map(|p| [p[0] * c + p[1] * s, p[1] * c - p[0] * s]).collect::<Vec<_>>());
    let (m, h, out) = ([(b[0] + b[2]) / 2., (b[1] + b[3]) / 2.], [(b[2] - b[0]) / 2., (b[3] - b[1]) / 2.], RELIEF + THIN / 2. + 0.005);
    if h[0].min(h[1]) * 2. < THIN - EPS { return vec![] }
    let turn = |p: P2| [p[0] * c - p[1] * s, p[0] * s + p[1] * c];
    [[1., 0.], [0., 1.], [-1., 0.], [0., -1.]].iter().map(|v: &P2| (turn([m[0] + v[0] * h[0], m[1] + v[1] * h[1]]), turn([m[0] + v[0] * (h[0] + out), m[1] + v[1] * (h[1] + out)]))).collect()
}

/// Distance between an outline and a line.
fn poly_seg(poly: &[P2], a: P2, b: P2) -> f32 { if inside(poly, a) { 0. } else { (0..poly.len()).fold(f32::MAX, |m, i| m.min(seg_seg(poly[i], poly[(i + 1) % poly.len()], a, b))) } }

/// The spokes of a drilled pad to keep free: those that nothing fixed on the board shuts, the ones with the most room first; none
/// if fewer are open than the board asks for (the last word of RULE, KiCad's least number of spokes; 2 where it is not given).
fn spare_lanes(q: &Input, d: &Pad) -> Vec<(P2, P2)> {
    let room = |t: P2| -> f32 {
        if !inside(&q.loops[0], t) { return -1. }
        let mut r = q.loops.iter().fold(f32::MAX, |m, l| m.min(rim(l, t) - q.edge));
        for f in &q.pads {
            let bare = f.hole > 0. && f.mask == 0;
            if std::ptr::eq(f, d) || (f.mask & d.mask == 0 && !bare) || f.bb[0] - 3. > t[0] || f.bb[2] + 3. < t[0] || f.bb[1] - 3. > t[1] || f.bb[3] + 3. < t[1] { continue }
            // a neighbour on the outer layers only keeps the gap of those layers, any other the gap of the layers inside
            let g = q.pair_on(d.net, f.net, if bare || f.mask & d.mask & !(1 | 1 << (q.layers.len() - 1)) != 0 { 1 } else { 0 });
            r = r.min(dist(&f.poly, t) - if f.net == d.net { RELIEF } else if bare { q.hc.max(g) } else { g });
        }
        r - THIN / 2.
    };
    let mut l: Vec<(f32, (P2, P2))> = spokes(d).into_iter().map(|s| (room(s.1), s)).filter(|s| s.0 >= 0.).collect();
    if l.len() < q.spokes { return vec![] }
    l.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap());
    l.truncate(q.spokes);
    l.into_iter().map(|s| s.1).collect()
}

/// The outline no area may enter around a pad that is kept out of the area of its net: KiCad then makes no relief there.
fn no_pour(d: &Pad) -> Vec<P2> { around(&d.poly, RELIEF + 0.1) }

/// A convex outline around a pad, `g` away from it.
fn around(p: &[P2], g: f32) -> Vec<P2> {
    let mut v = p.to_vec();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap()); v.dedup();
    let turn = |o: P2, a: P2, b: P2| (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    let mut h: Vec<P2> = vec![];
    for &s in &v { while h.len() >= 2 && turn(h[h.len() - 2], h[h.len() - 1], s) <= 1e-7 { h.pop(); } h.push(s) }
    let low = h.len() + 1;
    for &s in v.iter().rev().skip(1) { while h.len() >= low && turn(h[h.len() - 2], h[h.len() - 1], s) <= 1e-7 { h.pop(); } h.push(s) }
    h.pop();
    let n = h.len();
    // every side moves out by g; two neighbours meet in the new corner
    let side = |i: usize| { let (a, b) = (h[i], h[(i + 1) % n]); let l = (b[0] - a[0]).hypot(b[1] - a[1]); ([a[0] + (b[1] - a[1]) / l * g, a[1] - (b[0] - a[0]) / l * g], [b[0] - a[0], b[1] - a[1]]) };
    (0..n).map(|i| {
        let ((p0, d0), (p1, d1)) = (side((i + n - 1) % n), side(i));
        let den = d0[0] * d1[1] - d0[1] * d1[0];
        if den.abs() < 1e-9 { p1 } else { let t = ((p1[0] - p0[0]) * d1[1] - (p1[1] - p0[1]) * d1[0]) / den; [p0[0] + d0[0] * t, p0[1] + d0[1] * t] }
    }).collect()
}

/// The pads an area must not join on this layer, as KiCad counts their spokes: a spoke counts where area copper stands at its far
/// point, clear of the pads of other nets, and no track or via of another net, with its gap, narrows the way there below the
/// narrowest area copper; the piece it reaches must hold something else of the net (a via, the end of a track, a pad joined solid
/// or another pad that counts): KiCad wants that of one spoke, and so does this for a pad with a track of its own, but a drilled
/// pad lives on its spokes and needs it of as many as the board asks for. A track from the pad to the area is not counted: KiCad
/// counts it on one piece of an area only. A pad with fewer spokes than the board asks for is kept out, and the outline that keeps
/// it out takes that copper from its neighbours too, so the count is repeated until it stands. `fill` is net + 1 of the area copper
/// per node after every cut;
/// `how` per net: 0 spokes at every pad, 2 at drilled pads only, 1 none. The flag says that area copper of the net is near the pad.
fn starved(q: &Input, e: &Eng, layer: usize, fill: &mut [u16], segs: &[(usize, usize, P2, P2, f32)], vias: &[(usize, P2)], how: &[u8]) -> Vec<(usize, bool)> {
    let (n, nx) = (e.n, e.nx);
    let pair = |a: usize, b: usize| q.pair_on(a, b, layer);
    let here = |d: &Pad| d.mask >> layer & 1 == 1;
    let relief = |d: &Pad| d.net != usize::MAX && d.spoke >= 0. && here(d) && (how[d.net] == 0 || (how[d.net] == 2 && d.hole > 0.));
    let pads: Vec<usize> = (0..q.pads.len()).filter(|&k| relief(&q.pads[k])).collect();
    if pads.is_empty() { return vec![] }
    // the relief gap itself is no copper, and the area keeps no copper narrower than THIN
    for &k in &pads {
        let d = &q.pads[k];
        let (x0, y0, x1, y1) = e.window(d.bb, RELIEF + THIN);
        for y in y0..=y1 { for x in x0..=x1 { let i = y * nx + x; if fill[i] == (d.net + 1) as u16 && dist(&d.poly, e.xy(i)) < RELIEF + THIN / 2. - 4. * EPS { fill[i] = 0 } } }
    }
    let mut z = vec![0u32; n];
    let mut num = 0usize;
    let mut st = vec![];
    for k in 0..n {
        if fill[k] == 0 || z[k] > 0 { continue }
        num += 1; z[k] = num as u32; st.push(k);
        while let Some(a) = st.pop() { for j in [a + 1, a.wrapping_sub(1), a + nx, a.wrapping_sub(nx)] { if j < n && fill[j] == fill[k] && z[j] == 0 { z[j] = num as u32; st.push(j) } } }
    }
    // the piece of a net's area copper at a point: that of the nearest node, 0 for none
    let piece = |net: usize, t: P2| -> u32 {
        let (x, y) = ((t[0] - e.o[0]) / e.p, (t[1] - e.o[1]) / e.p);
        let mut best = (1.5f32, 0u32);
        for yy in (y - 1.5).ceil().max(0.) as usize..=((y + 1.5).max(0.) as usize).min(e.ny - 1) { for xx in (x - 1.5).ceil().max(0.) as usize..=((x + 1.5).max(0.) as usize).min(nx - 1) {
            let (k, r) = (yy * nx + xx, (xx as f32 - x).hypot(yy as f32 - y));
            if r <= best.0 && fill[k] == (net + 1) as u16 { best = (r, z[k]) }
        } }
        best.1
    };
    // what holds a piece besides the pads with a relief
    let mut held = vec![false; num + 1];
    for v in vias { held[piece(v.0, v.1) as usize] = true }
    let on: Vec<&(usize, usize, P2, P2, f32)> = segs.iter().filter(|s| s.1 == layer).collect();
    for s in &on { for p in [s.2, s.3] { held[piece(s.0, p) as usize] = true } }
    for d in q.pads.iter().filter(|d| d.net != usize::MAX && here(d) && !relief(d) && d.spoke > -1.5) {
        let (x0, y0, x1, y1) = e.window(d.bb, 0.);
        for y in y0..=y1 { for x in x0..=x1 { let i = y * nx + x; if fill[i] == (d.net + 1) as u16 && inside(&d.poly, e.xy(i)) { held[z[i] as usize] = true } } }
    }
    let reach = q.widest().max(q.hc) + THIN;
    let lanes: Vec<Vec<(P2, P2)>> = pads.iter().map(|&k| spokes(&q.pads[k])).collect();
    let slot: HashMap<usize, usize> = pads.iter().enumerate().map(|(a, &k)| (k, a)).collect();
    // a far point inside a spoke of another pad of the net: KiCad joins the two pads there
    let meets = |f: usize, t: P2| -> bool {
        let (c, l) = (q.pads[f].c, &lanes[slot[&f]]);
        if l.is_empty() { return false }
        let half = SPOKE.min((l[0].0[0] - l[2].0[0]).hypot(l[0].0[1] - l[2].0[1])).min((l[1].0[0] - l[3].0[0]).hypot(l[1].0[1] - l[3].0[1])) / 2.;
        l.iter().any(|s| { let (u, v) = ([s.1[0] - c[0], s.1[1] - c[1]], [t[0] - c[0], t[1] - c[1]]); let len = u[0].hypot(u[1]); let (along, across) = ((v[0] * u[0] + v[1] * u[1]) / len, (v[0] * u[1] - v[1] * u[0]).abs() / len); along >= 0. && along <= len && across <= half })
    };
    // the way of a spoke from the pad to its far point is free of everything that cuts the area: 0 no, 1 yes, from 2 on the pad it meets
    let free = |d: &Pad, a: P2, t: P2| -> usize {
        let mut way = 1;
        if !inside(&q.loops[0], t) || q.loops.iter().any(|l| rim(l, t) < q.edge + THIN / 2.) { return 0 }
        let bb = bbox(&[a, t]);
        let near = |b: [f32; 4], r: f32| b[0] - r < bb[2] && b[2] + r > bb[0] && b[1] - r < bb[3] && b[3] + r > bb[1];
        for (k, f) in q.pads.iter().enumerate() {
            let bare = f.hole > 0. && f.mask == 0;
            if std::ptr::eq(f, d) || !near(f.bb, reach) || !(here(f) || bare) { continue }
            let need = if f.net != d.net { if bare { q.hc.max(pair(d.net, f.net)) } else { pair(d.net, f.net) } } else if relief(f) { RELIEF } else { continue };
            if dist(&f.poly, t) >= need + THIN / 2. - EPS { continue }
            if f.net == d.net && meets(k, t) { way = 2 + slot[&k] } else { return 0 }
        }
        for s in on.iter().filter(|s| s.0 != d.net) { if near(bbox(&[s.2, s.3]), reach + s.4 / 2.) && seg_seg(s.2, s.3, a, t) < s.4 / 2. + pair(d.net, s.0) + THIN / 2. - EPS { return 0 } }
        if vias.iter().filter(|v| v.0 != d.net).all(|v| !near([v.1[0], v.1[1], v.1[0], v.1[1]], reach + q.rv(v.0)) || seg_pt(a, t, v.1) >= q.rv(v.0) + pair(d.net, v.0) + THIN / 2. - EPS) { way } else { 0 }
    };
    // per spoke: 0 for none, the piece it reaches, or beyond the pieces the pad it meets
    let mut into: Vec<Vec<u32>> = pads.iter().zip(&lanes).map(|(&k, l)| l.iter().map(|&(a, t)| match free(&q.pads[k], a, t) { 0 => 0, 1 => piece(q.pads[k].net, t), b => (num + b - 1) as u32 }).collect()).collect();
    let mut out = vec![false; pads.len()];
    loop {
        let mut others = vec![0u32; num + 1];
        for (a, t) in into.iter().enumerate() { if !out[a] { let mut s = t.clone(); s.sort(); s.dedup(); for c in s { if c as usize <= num { others[c as usize] += 1 } } } }
        let gone: Vec<usize> = (0..pads.len()).filter(|&a| !out[a] && {
            let all = into[a].iter().map(|&c| c as usize).filter(|&c| c > 0 && (c <= num || !out[c - num - 1])).count();
            let real = into[a].iter().map(|&c| c as usize).filter(|&c| c > 0 && if c > num { !out[c - num - 1] } else { held[c] || others[c] > 1 }).count();
            all < q.spokes || real < if q.pads[pads[a]].hole > 0. { q.spokes } else { q.spokes.min(1) }
        }).collect();
        if gone.is_empty() { break }
        for &a in &gone {
            out[a] = true;
            let ring = no_pour(&q.pads[pads[a]]);
            let rb = bbox(&ring);
            for b in (0..pads.len()).filter(|&b| !out[b]) {
                let bb = q.pads[pads[b]].bb;
                if bb[0] - 1. > rb[2] || bb[2] + 1. < rb[0] || bb[1] - 1. > rb[3] || bb[3] + 1. < rb[1] { continue }
                for (i, &(s, t)) in lanes[b].iter().enumerate() { if into[b][i] > 0 && poly_seg(&ring, s, t) < THIN / 2. { into[b][i] = 0 } }
            }
        }
    }
    (0..pads.len()).filter(|&a| out[a]).map(|a| {
        let d = &q.pads[pads[a]];
        let (x0, y0, x1, y1) = e.window(d.bb, RELIEF + 0.6);
        (pads[a], (y0..=y1).any(|y| (x0..=x1).any(|x| fill[y * nx + x] == (d.net + 1) as u16 && dist(&d.poly, e.xy(y * nx + x)) < RELIEF + 0.6)))
    }).collect()
}

// copper pieces of every plane layer after all holes are cut: number per node (0 = none), count, main piece of every net
fn pieces(q: &Input, e: &Eng, c: &Eng, regions: &[(usize, Vec<u16>)], us: &[Unit]) -> Pieces {
    let half = 0.1f32; let (n, nx) = (e.n, e.nx); let mut num = 0u32; let plain = upright(q); let mut out = vec![]; let mut size = vec![0usize]; let mut net = vec![0u16];
    let mut has = vec![false; q.nets.len() + 1]; for r in regions { for &v in &r.1 { has[v as usize] = true } }
    let mut gaps: Vec<f32> = (1..has.len()).filter(|&v| has[v]).map(|v| q.keep(v - 1)).collect();
    gaps.push(q.gap); gaps.sort_by(|a, b| a.partial_cmp(b).unwrap()); gaps.dedup();
    let far = gaps[gaps.len() - 1];
    let cut = |m: &mut Vec<u16>, l: usize, b: [f32; 4], r0: f32, o: usize, bare: bool, f: &dyn Fn(P2) -> f32| hole_in(q, e, m, l, b, r0, o, bare, far, f);

    for (l, reg) in regions { let mut m = vec![0u16; n]; let at = |p: P2| -> u16 { let (x, y) = (((p[0] - c.o[0]) / c.p).round(), ((p[1] - c.o[1]) / c.p).round()); if x < 0. || y < 0. || x >= c.nx as f32 || y >= c.ny as f32 { 0 } else { reg[y as usize * c.nx + x as usize] } };
// the smaller of two areas that meet keeps its outline, the larger one steps back by the gap (that is the priority they are written with)
        let mut comp = vec![0u32; c.n]; let mut big = vec![0usize]; let mut of = vec![0usize]; let mut st = vec![]; for k in 0..c.n { if reg[k] == 0 || comp[k] > 0 { continue } let z = big.len() as u32; of.push(reg[k] as usize - 1); comp[k] = z; st.push(k); let mut s = 0; while let Some(a) = st.pop() { s += 1; for j in [a + 1, a.wrapping_sub(1), a + c.nx, a.wrapping_sub(c.nx)] { if j < c.n && reg[j] == reg[k] && comp[j] == 0 { comp[j] = z; st.push(j) } } } big.push(s) }
        let zone = |p: P2| -> usize { let (x, y) = (((p[0] - c.o[0]) / c.p).round(), ((p[1] - c.o[1]) / c.p).round()); if x < 0. || y < 0. || x >= c.nx as f32 || y >= c.ny as f32 { 0 } else { comp[y as usize * c.nx + x as usize] as usize } };
        let dirs = [[1., 0.], [-1., 0.], [0., 1.], [0., -1.], [0.7071, 0.7071], [-0.7071, 0.7071], [0.7071, -0.7071], [-0.7071, -0.7071f32]];
        // deep inside an area no probe can leave it: most of the board, and nothing to measure there
        let mut deep: Vec<bool> = (0..c.n).map(|k| { let (x, y) = (k % c.nx, k / c.nx); x > 0 && y > 0 && x + 1 < c.nx && y + 1 < c.ny && comp[k] > 0 }).collect();
        for _ in 0..((far + half) / c.p) as usize + 2 { let old = deep.clone(); for k in 0..c.n { if old[k] { let near = [k - 1, k + 1, k - c.nx, k + c.nx, k - c.nx - 1, k - c.nx + 1, k + c.nx - 1, k + c.nx + 1]; deep[k] = near.iter().all(|&j| old[j] && comp[j] == comp[k]) } } }
        let cell = |p: P2| -> usize { let (x, y) = (((p[0] - c.o[0]) / c.p).round(), ((p[1] - c.o[1]) / c.p).round()); if x < 0. || y < 0. || x >= c.nx as f32 || y >= c.ny as f32 { usize::MAX } else { y as usize * c.nx + x as usize } };
        for k in 0..n { let p = e.xy(k); let ck = cell(p); if ck == usize::MAX { continue } if deep[ck] { m[k] = reg[ck]; continue } let z = comp[ck] as usize; if z == 0 { continue } if dirs.iter().enumerate().all(|(i, d)| { let a = zone([p[0] + d[0] * half * 0.9, p[1] + d[1] * half * 0.9]); (i > 3 || a == z || a == 0) && gaps.iter().all(|&g| { let b = zone([p[0] + d[0] * (g + half), p[1] + d[1] * (g + half)]); b == z || b == 0 || big[b] >= big[z] || q.pair(of[z], of[b]) < g - EPS }) }) { m[k] = at(p) } }
        for k in 0..n { let p = e.xy(k); if plain && p[0] > e.xy(0)[0] + 3. && p[1] > e.xy(0)[1] + 3. && p[0] < e.xy(n - 1)[0] - 3. && p[1] < e.xy(n - 1)[1] - 3. { continue } if q.loops.iter().any(|l| rim(l, p) < q.edge + half) || !inside(&q.loops[0], p) { m[k] = 0 } }
        for u in us { for &v in &u.vias { let p = e.xy(v as usize); cut(&mut m, *l, [p[0], p[1], p[0], p[1]], q.rv(u.net) + half, u.net, false, &|s| ((s[0] - p[0]).powi(2) + (s[1] - p[1]).powi(2)).sqrt()) } }
        for d in &q.pads { if d.hole > 0. || d.mask >> *l & 1 == 1 { cut(&mut m, *l, d.bb, half, d.net, d.hole > 0. && d.mask == 0, &|s| dist(&d.poly, s)) } }
        let mut z = vec![0u32; n]; let mut st = vec![]; for k in 0..n { if m[k] == 0 || z[k] > 0 { continue } num += 1; z[k] = num; st.push(k); let mut c = 0; while let Some(a) = st.pop() { c += 1; for j in [a + 1, a.wrapping_sub(1), a + nx, a.wrapping_sub(nx)] { if j < n && m[j] == m[k] && z[j] == 0 { z[j] = num; st.push(j) } } } size.push(c); net.push(m[k]) } out.push(z) }
    // pieces joined through vias of the net and through-hole pads
    let mut up: Vec<usize> = (0..=num as usize).collect(); fn find(u: &mut Vec<usize>, mut a: usize) -> usize { while u[a] != a { u[a] = u[u[a]]; a = u[a] } a }
    let mut join = |k: usize, id: u16| { let v: Vec<usize> = out.iter().map(|z: &Vec<u32>| z[k] as usize).filter(|&z| z > 0 && net[z] == id).collect(); for w in v.windows(2) { let (a, b) = (find(&mut up, w[0]), find(&mut up, w[1])); up[a] = b } };
    for u in us { for &v in &u.vias { join(v as usize, (u.net + 1) as u16) } } for d in &q.pads { if d.hole > 0. && d.net != usize::MAX { let k = ((d.c[1] - e.o[1]) / e.p).round() as usize * nx + ((d.c[0] - e.o[0]) / e.p).round() as usize; if k < n { join(k, (d.net + 1) as u16) } } }
    let mut tot: HashMap<usize, usize> = HashMap::new(); for z in 1..=num as usize { *tot.entry(find(&mut up, z)).or_default() += size[z] } let mut top: HashMap<u16, (usize, usize)> = HashMap::new(); let mut ks: Vec<_> = tot.into_iter().collect(); ks.sort(); for (z, c) in ks { let t = top.entry(net[z]).or_insert((0, 0)); if c > t.0 { *t = (c, z) } }
    let main = (1..=num as usize).filter(|&z| { let r = find(&mut up, z); top[&net[z]].1 == r }).map(|z| z as u32).collect(); (out, num as usize, main, net) }
// ------------------------------------------------------------------ width of the heavy supplies
/// Vias a current needs side by side.
fn via_full(amps: f32, per_via: f32) -> usize { (amps / per_via - 0.01).ceil().max(1.) as usize }
/// the vias of one row: more than twelve are not laid, and the row then counts as short
fn via_need(amps: f32, per_via: f32) -> usize { via_full(amps, per_via).min(12) }

/// A track that carries more than one via can: every layer change gets the vias its current needs, in a row a via pitch apart and
/// joined by the track on both layers. A unit laid again loses its rows and gets them anew; `fewest` is the worst layer change.
fn via_rows(q: &Input, e: &Eng, us: &mut [Unit], role: &[u8]) {
    let todo = |u: &Unit| !u.plane && !u.fixed && !u.rows && role[u.net] == b'S' && !u.vias.is_empty() && via_need(q.nets[u.net].amps, q.per_via(u.net)) > 1;
    if !us.iter().any(todo) { return }
    let mut t = Thr::new(e);
    let (n, nx, ny) = (e.n, e.nx as i64, e.ny as i64);
    for u in us.iter_mut().filter(|u| todo(u)) {
        let (want, id) = (via_need(q.nets[u.net].amps, q.per_via(u.net)), (u.net + 1) as u32); let vk = e.vk(u.net);
        let free = |l: usize, k: usize| { let s = e.st[u.cls][l * n + k]; (s == FREE || s == id as u16) && foreign(e.occ[u.cls][l * n + k].load(Relaxed), id) == 0 };
        let site = |k: usize| { let s = e.sv[vk][k]; (s == FREE || s == id as u16) && foreign(e.ov[vk][k].load(Relaxed), id) == 0 && e.oh[vk][k].load(Relaxed) == 0 };
        let first = u.vias.clone();
        let (mut vias, mut stubs) = (u.vias.clone(), vec![]);
        u.fewest = usize::MAX;
        for &v in &first {
            let v = v as usize;
            let layers: Vec<usize> = (0..e.nl).filter(|&l| u.paths.iter().flatten().any(|&m| m as usize == l * n + v)).collect();
            let mut got = 1;
            for ring in 1..=3i64 {
                for d in 0..8 {
                    if got >= want { break }
                    let step = (VIA_PITCH / (e.p * if d % 2 == 1 { 1.4142 } else { 1. })).ceil() as i64 * ring;
                    let at = |i: i64| ((v % e.nx) as i64 + DX[d] as i64 * i, (v / e.nx) as i64 + DY[d] as i64 * i);
                    let (x, y) = at(step);
                    if x < 0 || y < 0 || x >= nx || y >= ny { continue }
                    let line: Vec<usize> = (0..=step).map(|i| { let (x, y) = at(i); (y * nx + x) as usize }).collect();
                    let c = line[step as usize];
                    let apart = |&o: &u32| { let (a, b) = ((o as i64 % nx - x) as f32 * e.p, (o as i64 / nx - y) as f32 * e.p); a * a + b * b >= VIA_PITCH * VIA_PITCH - EPS };
                    if !site(c) || !vias.iter().all(apart) || !layers.iter().all(|&l| line.iter().all(|&k| free(l, k))) { continue }
                    vias.push(c as u32);
                    for &l in &layers { stubs.push(line.iter().map(|&k| (l * n + k) as u32).collect::<Vec<u32>>()) }
                    got += 1;
                }
            }
            u.fewest = u.fewest.min(got);
        }
        u.rows = true;
        if stubs.is_empty() { continue }
        e.count(u, false);
        u.vias = vias; u.paths.extend(stubs);
        e.stamp(&mut t, u);
    }
}

/// A net with a return distance (`ret` in its NET row) that changes between layers with different reference planes gets a via of
/// the main ground within that distance of the change. -> the changes left without one: [(net, place)].
fn return_vias(q: &Input, e: &Eng, us: &mut Vec<Unit>, ground: Option<usize>, sl: &[usize], pl: &[usize], place: bool) -> Vec<(usize, P2)> {
    let wanted = |u: &Unit| !u.plane && !u.fixed && q.nets[u.net].ret > 0. && !u.vias.is_empty();
    let Some(g) = ground else { return vec![] };
    if pl.is_empty() || !us.iter().any(wanted) { return vec![] }
    let (n, nx, gid) = (e.n, e.nx, (g + 1) as u32);
    // the planes next to a signal layer: where its return current flows
    let refs = |l: usize| -> Vec<usize> {
        let near = pl.iter().map(|&p| p.abs_diff(sl[l])).min().unwrap();
        pl.iter().copied().filter(|&p| p.abs_diff(sl[l]) == near).collect()
    };
    let mut have: Vec<P2> = us.iter().filter(|u| u.net == g).flat_map(|u| u.vias.iter().map(|&v| e.xy(v as usize))).collect();
    have.extend(q.pads.iter().filter(|d| d.net == g && d.hole > 0.).map(|d| d.c));
    let site = |k: usize| {
        let s = e.sv[e.vk(g)][k];
        (s == FREE || s == gid as u16) && foreign(e.ov[e.vk(g)][k].load(Relaxed), gid) == 0 && e.oh[e.vk(g)][k].load(Relaxed) == 0
            && (e.land.is_empty() || e.land.iter().any(|m| m[k] == gid as u16))
    };
    let (mut new, mut left) = (vec![], vec![]);
    for u in us.iter().filter(|u| wanted(u)) {
        let ret = q.nets[u.net].ret;
        for &v in &u.vias {
            let (v, p) = (v as usize, e.xy(v as usize));
            let on: Vec<Vec<usize>> = (0..e.nl).filter(|&l| u.paths.iter().flatten().any(|&m| m as usize == l * n + v)).map(refs).collect();
            let near = |o: &P2, r: f32| (o[0] - p[0]).hypot(o[1] - p[1]) <= r;
            if on.windows(2).all(|w| w[0] == w[1]) || have.iter().any(|o| near(o, ret)) { continue }
            let (x0, y0, x1, y1) = e.window([p[0], p[1], p[0], p[1]], ret);
            let mut cand: Vec<(f32, usize)> = (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * nx + x))
                .map(|k| { let o = e.xy(k); ((o[0] - p[0]).hypot(o[1] - p[1]), k) }).filter(|c| c.0 <= ret && c.0 >= VIA_PITCH).collect();
            cand.sort_by(|a, b| a.0.total_cmp(&b.0));
            let apart = |k: usize| new.iter().all(|&o: &u32| { let (a, b) = (e.xy(o as usize), e.xy(k)); (a[0] - b[0]).hypot(a[1] - b[1]) >= VIA_PITCH });
            match cand.iter().find(|c| place && site(c.1) && apart(c.1)) {
                Some(c) => { new.push(c.1 as u32); have.push(e.xy(c.1)) }
                None => left.push((u.net, p)),
            }
        }
    }
    if !new.is_empty() {
        let mut t = Thr::new(e);
        let mut u = Unit { net: g, vias: new, fixed: true, mate: usize::MAX, ..Default::default() };
        e.stamp(&mut t, &mut u);
        us.push(u);
    }
    left
}

/// Current one via carries at the board's temperature rise: IPC-2221 inner conductor, cross-section of the plated barrel.
fn via_amps(drill: f32, plating: f32, rise: f32) -> f32 {
    let mil2 = std::f32::consts::PI / 4. * ((drill + 2. * plating).powi(2) - drill * drill) / (0.0254 * 0.0254);
    0.024 * rise.powf(0.44) * mil2.powf(0.725)
}

/// Maximum flow on a small graph. Every link carries `cap` in either direction.
struct Flow { first: Vec<u32>, next: Vec<u32>, to: Vec<u32>, left: Vec<i32> }
const NONE: u32 = u32::MAX;
impl Flow {
    fn new(nodes: usize) -> Flow { Flow { first: vec![NONE; nodes], next: vec![], to: vec![], left: vec![] } }
    fn arc(&mut self, a: usize, b: usize, cap: i32) {
        self.next.push(self.first[a]);
        self.first[a] = self.to.len() as u32;
        self.to.push(b as u32);
        self.left.push(cap);
    }
    fn link(&mut self, a: usize, b: usize, cap: i32) { self.arc(a, b, cap); self.arc(b, a, cap) }
    /// Flow from s to t, not more than `limit`: shortest path after shortest path, each filled to its narrowest link.
    fn run(&mut self, s: usize, t: usize, limit: i64) -> i64 {
        let mut by = vec![NONE; self.first.len()];
        let mut seen = vec![0u32; self.first.len()];
        let (mut sum, mut round) = (0i64, 0u32);
        let mut todo = std::collections::VecDeque::new();
        while sum < limit {
            round += 1;
            todo.clear();
            todo.push_back(s as u32);
            seen[s] = round;
            while let Some(a) = todo.pop_front() {
                if a as usize == t { break }
                let mut i = self.first[a as usize];
                while i != NONE {
                    let b = self.to[i as usize] as usize;
                    if self.left[i as usize] > 0 && seen[b] != round { seen[b] = round; by[b] = i; todo.push_back(b as u32) }
                    i = self.next[i as usize];
                }
            }
            if seen[t] != round { break }
            let mut add = (limit - sum).min(i32::MAX as i64) as i32;
            let mut a = t;
            while a != s { let i = by[a] as usize; add = add.min(self.left[i]); a = self.to[i ^ 1] as usize }
            a = t;
            while a != s { let i = by[a] as usize; self.left[i] -= add; self.left[i ^ 1] += add; a = self.to[i ^ 1] as usize }
            sum += add as i64;
        }
        sum
    }
    /// After run(): the nodes the source still reaches. The links that leave this set are the narrowest cut.
    fn reach(&self, s: usize) -> Vec<bool> {
        let mut on = vec![false; self.first.len()];
        let mut todo = vec![s];
        on[s] = true;
        while let Some(a) = todo.pop() {
            let mut i = self.first[a];
            while i != NONE {
                let b = self.to[i as usize] as usize;
                if self.left[i as usize] > 0 && !on[b] { on[b] = true; todo.push(b) }
                i = self.next[i as usize];
            }
        }
        on
    }
}

/// One supply: the width its current needs, the narrowest cut of all copper between its main parts, and what its pads allow at most.
/// All three in mm of the reference copper (the heaviest inner plane layer).
struct Supply { net: usize, need: f32, got: f32, pads: f32, from: String, to: String, at: P2, layer: usize, cut_vias: usize, cut_mm: f32 }
impl Supply { fn short(&self) -> bool { self.got < self.need - 0.05 } }

/// Layers a supply may lie on, as the measure sees them: the plane layers, then the outer areas around its pads.
struct Copper<'a> { regions: &'a [(usize, Vec<u16>)], outer: &'a [(usize, Vec<u16>)], pcs: &'a [Vec<u32>] }

const MAIN_PAD: f32 = 1.2;      // mm2: a pad from this size on carries a share of the supply's current
const CUT_UNIT: f32 = 16.;      // flow units of one coarse cell of reference copper

/// The parts a supply's current flows between: those with the most pad copper on the net. First the largest; the others are
/// parts with at least a quarter of the second largest. Parts with one pad only (test points) are no part of the path.
fn main_parts<'a>(q: &'a Input, t: &Net) -> Vec<(&'a str, Vec<usize>)> {
    let mut parts: HashMap<&str, (f32, Vec<usize>)> = HashMap::new();
    for &p in &t.pads {
        let a = parea(&q.pads[p].poly);
        if a >= MAIN_PAD { let v = parts.entry(q.pads[p].part.as_str()).or_insert((0., vec![])); v.0 += a; v.1.push(p) }
    }
    let mut ps: Vec<_> = parts.into_iter().filter(|p| q.pads.iter().filter(|x| x.part == p.0).count() > 1).collect();
    ps.sort_by(|a, b| b.1.0.partial_cmp(&a.1.0).unwrap().then(a.0.cmp(b.0)));
    if ps.len() < 2 { return vec![] }
    let least = 0.25 * ps[1].1.0;
    ps.into_iter().enumerate().filter(|(i, p)| *i == 0 || p.1.0 >= least).take(4).map(|(_, p)| (p.0, p.1.1)).collect()
}

/// Narrowest cut on the current path of every heavy supply (pour nets from HEAVY_A on): maximum flow from its largest part to each
/// of its other main parts through all copper it has. A cell of copper counts by the current its layer carries (weight, inner or
/// outer), a via by the current of its barrel; both as shares of the supply's current, so the sum is a width in reference copper.
fn widths(q: &Input, e: &Eng, c: &Eng, cu: &Copper, role: &[u8], vias: &[(usize, P2)], sl: &[usize], thin: &[usize]) -> Vec<Supply> {
    let last = q.layers.len() - 1;
    let layers: Vec<usize> = cu.regions.iter().chain(cu.outer).map(|r| r.0).collect();
    let np = cu.regions.len();
    let ref_oz = cu.regions.iter().map(|r| q.layers[r.0].oz).fold(0f32, f32::max);
    let fine = |k: usize| { let p = c.xy(k); (((p[1] - e.o[1]) / e.p).round() as usize).min(e.ny - 1) * e.nx + (((p[0] - e.o[0]) / e.p).round() as usize).min(e.nx - 1) };
    let kc = |p: P2| ((p[1] - c.o[1]) / c.p).round() as usize * c.nx + ((p[0] - c.o[0]) / c.p).round() as usize;
    let mut node = vec![0u32; layers.len() * c.n];      // number + 1 of the cell in the graph of the net at hand
    let mut out = vec![];
    for (i, t) in q.nets.iter().enumerate() {
        if role[i] != b'P' || t.amps < HEAVY_A { continue }
        let parts = main_parts(q, t);
        if parts.len() < 2 { println!("width {} {:.1} A: not measured, fewer than two parts with a pad of {MAIN_PAD} mm2 or more carry it", t.name, t.amps); continue }
        let id = (i + 1) as u16;
        let need = width(t.amps, ref_oz, true, q.rise);
        let weight: Vec<f32> = layers.iter().map(|&l| need / width(t.amps, q.layers[l].oz, l != 0 && l != last, q.rise)).collect();
        // the copper of the net: plane cells that are left after all cuts, outer cells no other net's track runs through
        let mut cells: Vec<u32> = vec![];
        for k in 0..c.n {
            for (l, r) in cu.regions.iter().enumerate() {
                if r.1[k] == id && cu.pcs[l][fine(k)] > 0 { cells.push((l * c.n + k) as u32) }
            }
            for (j, r) in cu.outer.iter().enumerate() {
                if r.1[k] != id { continue }
                let Some(s) = sl.iter().position(|&x| x == r.0) else { continue };
                let m = s * e.n + fine(k);
                let t = thin[id as usize - 1];
                let a = e.st[t][m];
                if (a == FREE || a == id) && foreign(e.occ[t][m].load(Relaxed), id as u32) == 0 { cells.push(((np + j) * c.n + k) as u32) }
            }
        }
        for (n, &m) in cells.iter().enumerate() { node[m as usize] = n as u32 + 1 }
        let own: Vec<usize> = vias.iter().filter(|v| v.0 == i).map(|v| kc(v.1)).collect();
        let mut g = Flow::new(cells.len() + own.len() + 2);
        let (src, dst) = (cells.len() + own.len(), cells.len() + own.len() + 1);
        for (n, &m) in cells.iter().enumerate() {
            let (l, k) = (m as usize / c.n, m as usize % c.n);
            let cap = (CUT_UNIT * weight[l]).round() as i32;
            if k % c.nx + 1 < c.nx && node[m as usize + 1] > 0 { g.link(n, node[m as usize + 1] as usize - 1, cap) }
            if k + c.nx < c.n && node[m as usize + c.nx] > 0 { g.link(n, node[m as usize + c.nx] as usize - 1, cap) }
        }
        let via_cap = (CUT_UNIT * q.per_via(i) / t.amps * need / c.p).round().max(1.) as i32;
        for (v, &k) in own.iter().enumerate() {
            for l in 0..layers.len() { if k < c.n && node[l * c.n + k] > 0 { g.link(cells.len() + v, node[l * c.n + k] as usize - 1, via_cap) } }
        }
        // where a part meets its copper: the cells on its pads, on every layer a pad is on
        let at = |pads: &[usize]| -> Vec<usize> {
            let mut r = vec![];
            for &p in pads {
                let d = &q.pads[p];
                let (x0, y0, x1, y1) = c.window(d.bb, 0.3);
                for y in y0..=y1 { for x in x0..=x1 {
                    let k = y * c.nx + x;
                    if dist(&d.poly, c.xy(k)) >= 0.3 { continue }
                    for (l, &layer) in layers.iter().enumerate() {
                        if (d.mask >> layer & 1 == 1 || d.hole > 0.) && node[l * c.n + k] > 0 { r.push(node[l * c.n + k] as usize - 1) }
                    }
                } }
            }
            r
        };
        // what the pads themselves allow: their rim on every layer they are on, and for an exposed pad the vias that fit in it
        let allow = |pads: &[usize]| -> f32 {
            pads.iter().map(|&p| {
                let d = &q.pads[p];
                let rim = perimeter(&d.poly);
                let on: f32 = layers.iter().zip(&weight).filter(|(&l, _)| d.mask >> l & 1 == 1 || d.hole > 0.).map(|(_, w)| w).sum();
                let inside = if d.big { (parea(&d.poly) / (VIA_PITCH * VIA_PITCH)).floor() * q.per_via(i) / t.amps * need } else { 0. };
                rim * on + inside
            }).sum()
        };
        let from = at(&parts[0].1);
        for &n in &from { g.arc(src, n, i32::MAX); g.arc(n, src, 0) }
        let fresh = (g.first.clone(), g.next.len(), g.left.clone());
        let limit = (CUT_UNIT * need / c.p).ceil() as i64;
        let mut s = Supply { net: i, need, got: f32::MAX, pads: allow(&parts[0].1), from: parts[0].0.to_string(), to: String::new(), at: [0.; 2], layer: 0, cut_vias: 0, cut_mm: 0. };
        for (name, pads) in &parts[1..] {
            g.first = fresh.0.clone(); g.next.truncate(fresh.1); g.to.truncate(fresh.1); g.left = fresh.2.clone();
            for n in at(pads) { g.arc(n, dst, i32::MAX); g.arc(dst, n, 0) }
            // the rims of the pads at both ends are known exactly: the cells of the grid must not count more than they allow
            let ends = allow(&parts[0].1).min(allow(pads));
            let got = (g.run(src, dst, limit) as f32 * c.p / CUT_UNIT).min(ends);
            if got < s.got {
                s.got = got;
                s.pads = ends;
                s.to = name.to_string();
                // the cut itself: how many vias and how much copper it goes through, and where most of it lies
                let side = g.reach(src);
                let mut by = vec![([0f32; 2], 0usize); layers.len()];
                (s.cut_vias, s.cut_mm) = (0, 0.);
                for (n, &m) in cells.iter().enumerate() {
                    let mut i = g.first[n];
                    while i != NONE {
                        let b = g.to[i as usize] as usize;
                        if side[n] != side[b] && b < cells.len() + own.len() {
                            let (p, l) = (c.xy(m as usize % c.n), &mut by[m as usize / c.n]);
                            *l = ([l.0[0] + p[0], l.0[1] + p[1]], l.1 + 1);
                            if b >= cells.len() { s.cut_vias += 1 } else if side[n] { s.cut_mm += c.p }
                        }
                        i = g.next[i as usize];
                    }
                }
                let top = (0..layers.len()).max_by_key(|&l| by[l].1).unwrap_or(0);
                let count = by[top].1.max(1) as f32;
                (s.at, s.layer) = ([by[top].0[0] / count, by[top].0[1] / count], layers[top]);
            }
            s.pads = s.pads.min(allow(pads));
        }
        for &m in &cells { node[m as usize] = 0 }
        out.push(s)
    }
    out
}
static TIES: std::sync::Mutex<Vec<(usize, u32)>> = std::sync::Mutex::new(vec![]);
fn ties(e: &mut Eng, p: P2, want: usize, net: usize) { // up to `want` vias of one net near p, apart enough to leave copper between them
    let c = ((p[1] - e.o[1]) / e.p).round() as i32 * e.nx as i32 + ((p[0] - e.o[0]) / e.p).round() as i32; let r = (2.5 / e.p) as i32; let mut v = vec![]; for y in -r..=r { for x in -r..=r { v.push((x * x + y * y, x, y)) } } v.sort(); let mut got: Vec<(i32, i32)> = vec![]; let sp = (0.8 / e.p) as i32; let mut t = TIES.lock().unwrap();
    for (_, x, y) in v { if got.len() >= want { break } let m = c + y * e.nx as i32 + x; if m < 0 || m as usize >= e.n { continue } if e.sv[e.vk(net)][m as usize] != FREE || got.iter().any(|g| (g.0 - x).pow(2) + (g.1 - y).pow(2) < sp * sp) { continue } if t.iter().any(|&(_, k)| { let (a, b) = (k as i32 % e.nx as i32 - m % e.nx as i32, k as i32 / e.nx as i32 - m / e.nx as i32); a * a + b * b < sp * sp }) { continue } got.push((x, y)); t.push((net, m as u32)) } }
// exact check without the grid: distances between all copper, holes and edges; and whether every net is one piece
fn check(q: &Input, segs: &[(usize, usize, P2, P2, f32)], vias: &[(usize, P2)], e: &Eng, role: &[u8], pcs: &[Vec<u32>], npc: usize, pnet: &[u16], lay: &[usize], bare: &[(usize, usize)]) -> (usize, usize) {
    let (ns, nv) = (segs.len(), vias.len()); let tot = ns + nv + q.pads.len(); let b = |i: usize| -> [f32; 4] { if i < ns { let s = &segs[i]; let h = s.4 / 2.; [s.2[0].min(s.3[0]) - h, s.2[1].min(s.3[1]) - h, s.2[0].max(s.3[0]) + h, s.2[1].max(s.3[1]) + h] } else if i < ns + nv { let p = vias[i - ns].1; let r = q.rv(vias[i - ns].0); [p[0] - r, p[1] - r, p[0] + r, p[1] + r] } else { q.pads[i - ns - nv].bb } };
    let net = |i: usize| if i < ns { segs[i].0 } else if i < ns + nv { vias[i - ns].0 } else { q.pads[i - ns - nv].net }; let mask = |i: usize| -> u32 { if i < ns { 1 << segs[i].1 } else if i < ns + nv { u32::MAX } else { q.pads[i - ns - nv].mask } };
    let gap = |i: usize, j: usize| -> f32 { let (i, j) = (i.min(j), i.max(j)); if i < ns { let s = &segs[i]; if j < ns { let t = &segs[j]; seg_seg(s.2, s.3, t.2, t.3) - (s.4 + t.4) / 2. } else if j < ns + nv { seg_pt(s.2, s.3, vias[j - ns].1) - s.4 / 2. - q.rv(vias[j - ns].0) } else { seg_poly(&q.pads[j - ns - nv].poly, s.2, s.3) - s.4 / 2. } } else if i < ns + nv { let p = vias[i - ns].1; if j < ns + nv { let r = vias[j - ns].1; ((p[0] - r[0]).powi(2) + (p[1] - r[1]).powi(2)).sqrt() - q.rv(vias[i - ns].0) - q.rv(vias[j - ns].0) } else { dist(&q.pads[j - ns - nv].poly, p) - q.rv(vias[i - ns].0) } } else { 9. } };
    let hole = |i: usize| -> Option<(P2, f32)> { if i < ns { None } else if i < ns + nv { Some((vias[i - ns].1, q.rh(vias[i - ns].0))) } else { let d = &q.pads[i - ns - nv]; if d.hole > 0. { Some((d.c, d.hole / 2.)) } else { None } } };
    let mut grid: HashMap<(i32, i32), Vec<u32>> = HashMap::new(); let mut errs = 0; let mut up: Vec<usize> = (0..tot + npc + 1).collect(); fn find(u: &mut Vec<usize>, mut a: usize) -> usize { while u[a] != a { u[a] = u[u[a]]; a = u[a] } a }
    let mut seen: Vec<u32> = vec![u32::MAX; tot]; let mut kinds: HashMap<&str, usize> = HashMap::new(); let mut say = |k: &'static str, i: usize, j: usize, g: f32| { let c = kinds.entry(k).or_insert(0); *c += 1; if *c <= 5 { let v = |i: usize| if i < tot && net(i) != usize::MAX { q.nets[net(i)].name.as_str() } else { "-" }; let p = b(i); println!("check {k} {} / {} gap {:.3} at {:.2},{:.2}", v(i), v(j), g, p[0], p[1]) } };
    for i in 0..tot { let r = b(i); let (x0, y0, x1, y1) = ((r[0] - 0.5).floor() as i32, (r[1] - 0.5).floor() as i32, (r[2] + 0.5).floor() as i32, (r[3] + 0.5).floor() as i32);
        for y in y0..=y1 { for x in x0..=x1 { let c = grid.entry((x, y)).or_default(); for &j in c.iter() { let j = j as usize; if seen[j] == i as u32 { continue } seen[j] = i as u32; if i >= ns + nv && j >= ns + nv { continue } let same = net(i) == net(j) && net(i) != usize::MAX;
                if mask(i) & mask(j) != 0 { let g = gap(i, j); if same { if g < 0. { let (a, b) = (find(&mut up, i), find(&mut up, j)); up[a] = b } } else { let cl = [i, j].iter().map(|&k| if net(k) == usize::MAX { 0. } else { q.nets[net(k)].cl }).fold(0., f32::max); if g < cl - 0.0011 { errs += 1; say("clearance", i, j, g) } } }
                if let (Some(a), Some(b)) = (hole(i), hole(j)) { let d = ((a.0[0] - b.0[0]).powi(2) + (a.0[1] - b.0[1]).powi(2)).sqrt() - a.1 - b.1; if d < q.hh - 0.0011 { errs += 1; say("hole-hole", i, j, d) } }
                for (a, b) in [(i, j), (j, i)] { if let Some(h) = hole(a) { if !same && b < ns { let d = seg_pt(segs[b].2, segs[b].3, h.0) - segs[b].4 / 2. - h.1; if d < q.hc - 0.0011 { errs += 1; say("hole-copper", b, a, d) } }
                    if !same && a < ns + nv && b >= ns + nv && q.pads[b - ns - nv].mask != 0 { let d = dist(&q.pads[b - ns - nv].poly, h.0) - h.1; if d < q.hc - 0.0011 { errs += 1; say("hole-pad", b, a, d) } } } } } c.push(i as u32) } } }
    // a drill beside copper without a net for holes: the own net is no excuse
    for i in ns..ns + nv { for b in &q.bars { let d = dist(&b.1, vias[i - ns].1) - q.rh(vias[i - ns].0); if d < q.hc - 0.0011 { errs += 1; say("hole-bar", i, i, d) } } }
    // nothing of another net bare in a window of the mask
    for o in &q.opens { for i in 0..ns + nv { if net(i) == o.net || mask(i) & o.mask == 0 { continue } let d = if i < ns { seg_poly(&o.poly, segs[i].2, segs[i].3) - segs[i].4 / 2. } else { dist(&o.poly, vias[i - ns].1) - q.rv(vias[i - ns].0) }; if d < -0.0011 { errs += 1; say("mask", i, i, d) } } }
    for i in 0..ns + nv { for l in &q.loops { for k in 0..l.len() { let (a, b) = (l[k], l[(k + 1) % l.len()]); let g = if i < ns { seg_seg(segs[i].2, segs[i].3, a, b) - segs[i].4 / 2. } else { seg_pt(a, b, vias[i - ns].1) - q.rv(vias[i - ns].0) }; if g < q.edge - 0.0011 { errs += 1; say("edge", i, i, g) } } } }
    let off = |p: P2| !inside(&q.loops[0], p) || q.loops[1..].iter().any(|l| inside(l, p));
    for i in 0..ns + nv { if if i < ns { off(segs[i].2) || off(segs[i].3) } else { off(vias[i - ns].1) } { errs += 1; say("outside", i, i, 0.) } }
    let at = |p: P2| (((p[1] - e.o[1]) / e.p).round() as usize).min(e.ny - 1) * e.nx + (((p[0] - e.o[0]) / e.p).round() as usize).min(e.nx - 1);
    for i in ns..tot { let m = net(i); if m == usize::MAX { continue } if let Some(h) = hole(i) { if matches!(role[m], b'0' | b'G' | b'P') { for l in 0..pcs.len() { let z = pcs[l][at(h.0)]; if z > 0 && pnet[z as usize] == (m + 1) as u16 && !(i >= ns + nv && bare.contains(&(i - ns - nv, lay[l]))) { let (a, b) = (find(&mut up, i), find(&mut up, tot + z as usize)); up[a] = b } } } } }
    for (k, d) in q.pads.iter().enumerate() { let (a, b) = (find(&mut up, ns + nv + k), find(&mut up, ns + nv + d.grp)); up[a] = b }
    let mut open = 0; for t in q.nets.iter().filter(|t| t.kind != b'F' && t.kind != b'E') { let mut r: Vec<usize> = t.pads.iter().map(|&p| find(&mut up, ns + nv + p)).collect(); r.sort(); r.dedup(); if r.len() > 1 { open += r.len() - 1; if open < 40 { println!("open {} {} pieces", t.name, r.len()) } } }
    println!("check {kinds:?}"); (errs, open) }
