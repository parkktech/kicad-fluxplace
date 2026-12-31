// autoroute: whole-board router with negotiated congestion, any number of signal and plane layers, no crates.
// autoroute IN OUT [threads=N] [secs=S] [iters=N] [seed=N]      input and output: see fluxplace/autoroute.py
// Steps: 1 static maps  2 copper areas of the supplies on the plane layers  3 via groups of heavy pads  4 all nets at once  5 own exact check
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicU16, AtomicU32, AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::{collections::{BinaryHeap, HashMap}, env, collections::BTreeMap, fmt::Write as _, fs, time::Instant};
type P2 = [f32; 2];
const STEPS: [f32; 14] = [0.15, 0.2, 0.3, 0.4, 0.5, 0.8, 1.2, 1.6, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0]; // track widths, mm
const SPOKE: f32 = 0.3;     // mm, width of one spoke of a thermal relief (autoroute.py writes the same)
const RELIEF: f32 = 0.2;    // mm, gap of a thermal relief around its pad (autoroute.py writes the same)
const THIN: f32 = 0.2;      // mm, the narrowest copper an area keeps (autoroute.py writes the same)
const PAD_WEB: f32 = 0.05;      // `INPAD`, holes filled and capped: a via may stand in a pad of its own net, its hole this far inside the pad's edge
const FREE: u16 = 0; const WALL: u16 = u16::MAX; const EPS: f32 = 0.0002;
/// A net without a pad there pays for a via under a ball package what this many steps cost it
const YARD_VIA: f32 = 4.;
/// The ball packages: parts with at least BALLS surface pads of which a quarter or more stand further inside than one and a half pitches.
/// (The pins of the other packages stand along their edges.) -> the room of each, one pitch round its outer balls
const BALLS: usize = 64;
fn yards(q: &Input) -> Vec<[f32; 4]> {
    let mut of: std::collections::BTreeMap<&str, Vec<P2>> = Default::default();
    for d in q.pads.iter().filter(|d| d.hole == 0. && !d.part.starts_with('@')) { of.entry(&d.part).or_default().push(d.c) }
    of.values().filter(|v| v.len() >= BALLS).filter_map(|v| {
        let b = v.iter().fold([f32::MAX, f32::MAX, f32::MIN, f32::MIN], |b, c| [b[0].min(c[0]), b[1].min(c[1]), b[2].max(c[0]), b[3].max(c[1])]);
        let near = |a: &P2| v.iter().map(|c| (c[0] - a[0]).hypot(c[1] - a[1])).filter(|&d| d > 0.05).fold(f32::MAX, f32::min);
        let mut p: Vec<f32> = v.iter().map(near).collect(); p.sort_by(f32::total_cmp); let p = p[p.len() / 2];
        let deep = v.iter().filter(|c| (c[0] - b[0]).min(b[2] - c[0]).min(c[1] - b[1]).min(b[3] - c[1]) > 1.5 * p).count();
        if deep * 4 >= v.len() { Some([b[0] - p, b[1] - p, b[2] + p, b[3] + p]) } else { None } }).take(64).collect()
}
fn within(r: &[f32; 4], c: P2) -> bool { c[0] >= r[0] && c[0] <= r[2] && c[1] >= r[1] && c[1] <= r[3] }
/// by net: a bit for each of the rooms in which it has a pad
fn calls(q: &Input, rooms: &[[f32; 4]]) -> Vec<u64> {
    let mut v = vec![0u64; q.nets.len()];
    for d in q.pads.iter().filter(|d| d.net != usize::MAX && !d.part.starts_with('@')) { for (i, r) in rooms.iter().enumerate() { if within(r, d.c) { v[d.net] |= 1 << i } } }
    v
}
impl Input {
    /// Of an earlier board: the ways of a signal that only passes under a ball package are forgotten, it is laid anew. A supply, a pair and a
    /// matched net keep theirs.
    fn passing(&mut self) {
        let rooms = yards(self); if rooms.is_empty() || self.traces.is_empty() { return } let calls = calls(self, &rooms); let mut under = vec![0f32; self.nets.len()];
        for t in &self.traces { for w in t.pts.windows(2) { let (a, b) = (w[0].1, w[1].1); let len = (b[0] - a[0]).hypot(b[1] - a[1]); let parts = (len / 0.5).ceil().max(1.) as usize;
            for j in 0..parts { let f = (j as f32 + 0.5) / parts as f32; let c = [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
                if rooms.iter().enumerate().any(|(i, r)| within(r, c) && calls[t.net] >> i & 1 == 0) { under[t.net] += len / parts as f32 } } } }
        let passes: Vec<bool> = self.nets.iter().enumerate().map(|(i, n)| under[i] > 1. && n.kind == b'S' && n.amps == 0. && n.mate == usize::MAX && !self.matched.iter().any(|m| m.contains(&i))).collect();
        self.traces.retain(|t| !passes[t.net]);
        println!("under ball packages: {} signals only passed there and are laid anew", passes.iter().filter(|x| **x).count());
    }
}
struct Pad { /** it carries next to no current, see `LIGHT` */ light: bool, grp: usize, part: String, num: String, net: usize, mask: u32, hole: f32, slot: Option<(P2, P2, f32)>, big: bool, c: P2, poly: Vec<P2>, bb: [f32; 4], spoke: f32 }
struct Net { /** the width of the branches to its light pads; 0: it has none */ side: f32, name: String, kind: u8, w: f32, cl: f32, amps: f32, mate: usize, pg: f32, ret: f32, vd: f32, vh: f32, cap: Option<usize>, lay: u32, least: f32, pads: Vec<usize> }
struct Layer { name: String, kind: u8, oz: f32 }
struct Area { novia: bool, notrack: bool, mask: u32, poly: Vec<P2>, bb: [f32; 4] }
/// A window in the solder mask over an outer layer: what lies bare in one window must be one net. `net`: the net of its pad (none:
/// shut for every net); `sole`: false for a drawn window with nothing fixed under it, which an area may cross.
struct Open { net: usize, sole: bool, mask: u32, poly: Vec<P2>, bb: [f32; 4] }
/// a planned way of a net: its width and its points, each on a layer of the input
struct Trace { net: usize, w: f32, pts: Vec<(usize, P2)> }
/// What a net carries from where to where, as the constraints say it: groups of pads, each `REF` or `REF.PAD`
struct Ends { net: usize, amps: f32, from: String, to: String }
struct Input { /** `STOOD net x y`: a via of the earlier board that no track needs: it joined the areas of its net */ stood: Vec<(usize, P2)>, /** `INPAD [w]`: how far the hole of a via in a pad of its own net stays inside the edge of the pad; less than 0: it may cross it */ in_pad: Option<f32>, mtol: Vec<f32>, mvia: f32, mz: Vec<(f32, f32)>, matched: Vec<Vec<usize>>, grid: f32, vd: f32, vh: f32, hc: f32, hh: f32, edge: f32, gap: f32, rise: f32, plate: f32, spokes: usize, layers: Vec<Layer>, loops: Vec<Vec<P2>>, nets: Vec<Net>, pads: Vec<Pad>, areas: Vec<Area>, opens: Vec<Open>, bars: Vec<([f32; 4], Vec<P2>)>, traces: Vec<Trace>, ends: Vec<Ends>, /** `MORE net layer`: (net, layer), a further plane layer that gets an area of the net */ more: Vec<(usize, usize)> }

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
/// from a stretch of track (or a point, a = b) to the edge of the pad's hole; an oval hole is its middle line with half its width around
fn drill(d: &Pad, a: P2, b: P2) -> f32 { match d.slot { Some((u, v, r)) => seg_seg(a, b, u, v) - r, None => seg_pt(a, b, d.c) - d.hole / 2. } }
fn dist(poly: &[P2], p: P2) -> f32 { if inside(poly, p) { 0. } else { rim(poly, p) } }
fn cross(a: P2, b: P2, c: P2, d: P2) -> bool { let o = |p: P2, q: P2, r: P2| (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]); o(a, b, c) * o(a, b, d) < 0. && o(c, d, a) * o(c, d, b) < 0. }
fn seg_seg(a: P2, b: P2, c: P2, d: P2) -> f32 { if cross(a, b, c, d) { 0. } else { seg_pt(a, b, c).min(seg_pt(a, b, d)).min(seg_pt(c, d, a)).min(seg_pt(c, d, b)) } }
fn seg_poly(poly: &[P2], a: P2, b: P2) -> f32 { if inside(poly, a) || inside(poly, b) { return 0. } let mut d = f32::MAX; let mut j = poly.len() - 1; for i in 0..poly.len() { d = d.min(seg_seg(poly[j], poly[i], a, b)); j = i } d }

/// An input the engine cannot work on ends the run with a sentence and exit code 2, never with a crash.
fn refuse(why: &str) -> ! { eprintln!("autoroute: {why}"); std::process::exit(2) }
/// Something the user stated that cannot be done: the sentence reaches them as the result of the run.
fn stated(why: &str) -> ! { println!("refused: {why}"); std::process::exit(2) }

/// A whole number of the input, or the sentence that it is none.
fn whole<T: std::str::FromStr>(s: &str) -> T { s.parse().unwrap_or_else(|_| refuse(&format!("\"{s}\" in the input is not a whole number"))) }
/// The fewest words a row of this kind has: a shorter one is a broken input.
fn fewest(kind: &str) -> usize { match kind { "RULE" => 9, "PAD" => 10, "NET" => 7, "AREA" => 5, "TRACE" => 9, "STOOD" => 4, "ENDS" => 5, "LAYER" | "OPEN" => 4, "MORE" | "LIGHT" => 3, "LOOP" | "NOHOLE" => 2, _ => 0 } }

fn load(path: &str) -> Input {
    let t = fs::read_to_string(path).unwrap_or_else(|e| refuse(&format!("cannot read {path}: {e}")));
    let f = |s: &str| s.parse::<f32>().unwrap_or_else(|_| refuse(&format!("\"{s}\" in the input is not a number")));
    let mut q = Input { in_pad: None, mtol: vec![], mvia: 0., mz: vec![], matched: vec![], grid: 0.1, vd: 0., vh: 0., hc: 0., hh: 0., edge: 0., gap: 0.2, rise: 10., plate: 0.02, spokes: 2, layers: vec![], loops: vec![], nets: vec![], pads: vec![], areas: vec![], opens: vec![], bars: vec![], traces: vec![], stood: vec![], ends: vec![], more: vec![] };
    let mut id: HashMap<String, usize> = HashMap::new(); let mut mates = vec![]; let mut light: std::collections::HashSet<(usize, String)> = Default::default();
    let poly = |w: &[&str]| -> Vec<P2> {
        let n: usize = whole(w[0]); if w.len() < 1 + 2 * n { refuse(&format!("a row of the input says {n} points and has fewer: {}", w.join(" "))) }
        (0..n).map(|i| [f(w[1 + 2 * i]), f(w[2 + 2 * i])]).collect() };
    let kind = |s: &str| s.bytes().next().unwrap_or_else(|| refuse("a row of the input has an empty word where its kind belongs"));
    for l in t.lines() { let w: Vec<&str> = l.split(' ').collect(); if w.len() < fewest(w[0]) { refuse(&format!("this row of the input is cut short: {l}")) } match w[0] {
        "INPAD" => q.in_pad = Some(w.get(1).map_or(PAD_WEB, |x| f(x))),
        "RULE" => { q.grid = f(w[1]); q.vd = f(w[2]); q.vh = f(w[3]); q.hc = f(w[4]); q.hh = f(w[5]); q.edge = f(w[6]); q.gap = f(w[7]); q.rise = f(w[8]); q.plate = w.get(9).map_or(0.02, |v| f(v)); q.spokes = w.get(10).map_or(2, |v| whole(v)) }
        "LAYER" => q.layers.push(Layer { name: w[1].into(), kind: kind(w[2]), oz: f(w[3]) }),
        "LOOP" => q.loops.push(poly(&w[1..])),
        // NET name kind width clearance amps mate pair-gap [return-via limit [via drill [most-vias layers]]]: via and drill where the net's class has
        // a via of its own (0 0: the board's); most-vias (-1: any number) and layers (a mask, 0: all) for a net that has to keep them.
        // Kind F is a net that is not laid and never counts as open: its pads and fixed copper only stand in the way, with its clearance
        "NET" => { id.insert(w[1].into(), q.nets.len()); mates.push(w[6].to_string()); q.nets.push(Net { side: 0., name: w[1].into(), kind: kind(w[2]), w: f(w[3]), cl: f(w[4]), amps: f(w[5]), mate: usize::MAX, pg: w.get(7).map_or(0., |v| f(v)), ret: w.get(8).map_or(0., |v| f(v)), vd: w.get(9).map_or(0., |v| f(v)), vh: w.get(10).map_or(0., |v| f(v)), cap: w.get(11).and_then(|v| v.parse().ok()), lay: w.get(12).and_then(|v| v.parse().ok()).unwrap_or(0), least: 0., pads: vec![] }) }
        // the narrowest a custom rule lets this net be: no neck and no step down goes below it
        "LEAST" => { if let Some(&n) = id.get(w[1]) { q.nets[n].least = f(w[2]) } }
        // ENDS net amps from to: a stated current path of the net; from and to are lists `REF[.PAD],...`
        "MORE" => { if let Some(&n) = id.get(w[1]) { q.more.push((n, q.layers.iter().position(|l| l.name == w[2]).unwrap_or_else(|| stated(&format!("[power] area_layers of {}: the board has no copper layer {}", w[1], w[2]))))) } }
        "ENDS" => { if let Some(&n) = id.get(w[1]) { q.ends.push(Ends { net: n, amps: f(w[2]), from: w[3].into(), to: w[4].into() }) } }
        "MATCH" => { let v = |k: &str| w.iter().find_map(|a| a.strip_prefix(k).and_then(|v| v.parse::<f32>().ok())); q.mtol.push(v("tol=").unwrap_or(0.)); if let Some(h) = v("via=") { q.mvia = h } if let Some(z) = w.iter().find_map(|a| a.strip_prefix("zs=")) { q.mz = z.split(',').filter_map(|r| { let mut k = r.split(':').filter_map(|x| x.parse::<f32>().ok()); Some((k.next()?, k.next()?)) }).collect() } q.matched.push(w[1..].iter().filter_map(|n| id.get(*n).copied()).collect()) }
        "PAD" => { let p = poly(&w[9..]); let n = id.get(w[3]).copied().unwrap_or(usize::MAX); if n != usize::MAX { let k = q.pads.len(); q.nets[n].pads.push(k) }
            let o: Vec<f32> = w[5].split(':').map(|s| f(s)).collect(); let c = [f(w[7]), f(w[8])];
            let slot = if o.len() == 4 { let h = (o[0] - o[1]) / 2.; Some(([c[0] - h * o[2], c[1] - h * o[3]], [c[0] + h * o[2], c[1] + h * o[3]], o[1] / 2.)) } else { None };
            q.pads.push(Pad { light: false, grp: q.pads.len(), part: w[1].into(), num: w[2].into(), net: n, mask: whole(w[4]), hole: f(w[5].split(':').next().unwrap()), slot, big: w[6] == "1", c: [f(w[7]), f(w[8])], bb: bbox(&p), spoke: if w[1].starts_with('@') { -1. } else { w.get(10 + 2 * p.len()).map_or_else(|| axis(&p, [f(w[7]), f(w[8])]), |s| f(s)) }, poly: p }) }
        // copper that has no net for KiCad's hole check (the bar of a net tie): no drill of any net nearer than the hole clearance
        "NOHOLE" => { let p = poly(&w[1..]); q.bars.push((bbox(&p), p)) }
        "AREA" => { let p = poly(&w[4..]); q.areas.push(Area { novia: w[1] == "1", notrack: w[2] == "1", mask: whole(w[3]), bb: bbox(&p), poly: p }) }
        // OPEN net mask poly: a window in the solder mask; net `-` for none, `*` for a drawn one that takes the net it lies on
        "OPEN" => { let p = poly(&w[3..]); q.opens.push(Open { net: id.get(w[1]).copied().unwrap_or(usize::MAX), sole: w[1] != "*", mask: whole(w[2]), bb: bbox(&p), poly: p }) }
        // TRACE net width layer x y [layer x y ...]: a planned way of the net, to start from. A point on another layer than the one
        // before it is a via at the point before. A net without a NET row has nothing to lay: its rows are left out
        // LIGHT net width REF.PAD ...: pads that take next to no current (a small capacitor, a sense resistor). The others of the net are
        // joined at the net's own width, and only branches of this width lead from there to these
        "LIGHT" => { if let Some(&n) = id.get(w[1]) { q.nets[n].side = f(w[2]); light.extend(w[3..].iter().map(|x| (n, x.to_string()))) } }
        "STOOD" => { if let Some(&n) = id.get(w[1]) { q.stood.push((n, [f(w[2]), f(w[3])])) } }
        "TRACE" => { if w.len() % 3 != 0 { refuse(&format!("this row of the input is cut short: {l}")) }
            let layer = |s: &str| q.layers.iter().position(|y| y.name == s).unwrap_or_else(|| refuse(&format!("a planned way lies on {s}, which is no layer of the input")));
            let pts: Vec<(usize, P2)> = w[3..].chunks(3).map(|c| (layer(c[0]), [f(c[1]), f(c[2])])).collect();
            if let Some(&n) = id.get(w[1]) { q.traces.push(Trace { net: n, w: f(w[2]), pts }) } }
        _ => {} } }
    if !light.is_empty() { for d in q.pads.iter_mut().filter(|d| d.net != usize::MAX) { d.light = light.contains(&(d.net, format!("{}.{}", d.part, d.num))) } }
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
/// the stages that ran out of time: 1 the search, 2 the repair, 4 the pins cut off by areas
static CUT: AtomicU8 = AtomicU8::new(0);
/// everything a run has to say at its end; the log gets the first ones of each kind, the file beside the board all of them
static FULL: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(vec![]);
fn note(show: bool, s: String) { if show { println!("{s}") } FULL.lock().unwrap().push(s) }
/// the file: how many of each kind on each net, most first, then every line
fn full() -> String {
    let v = FULL.lock().unwrap(); let mut by: BTreeMap<(&str, &str), usize> = BTreeMap::new();
    for s in v.iter() { let mut w = s.split(' '); let a = w.next().unwrap_or(""); let k = if a == "check" { w.next().unwrap_or("") } else { a }; *by.entry((k, w.next().unwrap_or(""))).or_default() += 1 }
    let mut c: Vec<_> = by.into_iter().collect(); c.sort_by_key(|&((k, n), m)| (k, std::cmp::Reverse(m), n));
    let mut o = String::from("# KIND NET COUNT\n"); for ((k, n), m) in c { o += &format!("{k} {n} {m}\n") } o += "\n# every one of them\n"; for s in v.iter() { o += s; o.push('\n') } o
}
/// a round is told when the last line is this many seconds old
const SAY: f32 = 10.;
/// the highest price of an overlap: well above that of the two vias that lead under a track
const TOP: f32 = 30.;
/// ms: on a large board a search that takes this long is a slow one, see negotiate()
const SLUG: u32 = 300;
/// on a board of WIDE pads and more the search heads for its goal AHEAD times as hard while overlap is still allowed: as overlap gets
/// dearer an exact search spreads over the whole board for every net in a jam. What is laid in the end is laid again exactly. A small
/// board can afford the exact search all along, and is 1 to 2 % neater for it.
/// The first search of the whole board heads less hard, see `close`: there the jams it makes cost more than the time it saves.
const AHEAD: f32 = 3.; const WIDE: usize = 2000;
/// mm around its partner in which one net of a pair searches; rounds without gain before a jam on such a board gets room again; steps of
/// the first round (millions) from which a smaller board is searched like a large one: at that size a round takes ten seconds soon after
const BESIDE: f32 = 2.; const CALM: usize = 6; const CHAIN: usize = 4; const PAIR: usize = 3; const SLOW: f32 = 5.; const TURNS: usize = 6; const IDLE: usize = 3; const WIDER: usize = 2;
/// and a pin that looks for a way down to its area looks no farther than this (mm): hundreds of cut-off pins
/// that each search the whole board take longer than the board
const FAR: f32 = 15.;
/// and no track is wider than this: what a supply needs beyond it is an area, and the width that is missing is reported
const BROAD: f32 = 3.;
const STUCK: u16 = 40;        // rounds in a row a wide track may stay in conflict before it gets narrower (a tight fit can take 30)
/// Pack count, sums of the two bytes of the net ID, and sum of squared
/// distances to (128,128). If all three sums match a single repeated ID,
/// the sum of squared distances to *that* ID is zero. This works for
/// overlapping stamps from one net as well as mixtures, without hashing.
/// 255 stamps fit in fields of 8, 16, 16 and 24 bits respectively.
fn stamp_id(id: u32) -> u64 {
    let (x, y) = ((id & 255) as i32, (id >> 8) as i32);
    let r = (x - 128).pow(2) + (y - 128).pow(2);
    (1 << 56) | ((r as u64) << 32) | ((y as u64) << 16) | x as u64
}
fn foreign(v: u64, id: u32) -> u32 {
    let count = v >> 56;
    if v == 0 || v == count * stamp_id(id) { 0 } else { count as u32 }
}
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
/// The place kept for the via of one pin: its unit, the nodes a track of another net would shut it from, and those a via would
struct Hold { unit: usize, id: u16, pin: usize, via: usize, at: Vec<u32>, near: Vec<u32> }
/// The via places while they are handed out: how many hold each point of a layer (`on`) and each place for a via (`at`).
struct Places { on: Vec<u16>, at: Vec<u16>, held: Vec<Option<Hold>>, by: HashMap<u16, Vec<usize>>, tile: HashMap<(usize, usize), Vec<usize>>, nx: usize, step: usize }
impl Places {
    fn cell(&self, k: usize) -> (usize, usize) { (k % self.nx / self.step, k / self.nx / self.step) }
    fn add(&mut self, h: Hold) -> usize { self.held.push(None); let i = self.held.len() - 1; self.put(i, h); i }
    /// one taken out goes back under its old number: others still know it by that
    fn put(&mut self, i: usize, h: Hold) { for &m in &h.at { self.on[m as usize] += 1 } for &k in &h.near { self.at[k as usize] += 1 }
        self.by.entry(h.id).or_default().push(i); let c = self.cell(h.via); self.tile.entry(c).or_default().push(i); self.held[i] = Some(h) }
    fn drop(&mut self, i: usize) -> Hold { let h = self.held[i].take().unwrap(); for &m in &h.at { self.on[m as usize] -= 1 } for &k in &h.near { self.at[k as usize] -= 1 }
        self.by.get_mut(&h.id).unwrap().retain(|&x| x != i); let c = self.cell(h.via); self.tile.get_mut(&c).unwrap().retain(|&x| x != i); h }
    /// no other net holds this point of a layer, or this place for a via
    fn free(&self, id: u16, track: Option<u32>, via: u32) -> bool { let c = track.map_or_else(|| self.at[via as usize], |m| self.on[m as usize]);
        c == 0 || self.by.get(&id).map_or(0, |v| v.iter().filter_map(|&i| self.held[i].as_ref()).filter(|h| match track { Some(m) => h.at.binary_search(&m), None => h.near.binary_search(&via) }.is_ok()).count()) == c as usize }
    /// the places of other nets that a via at `k` with its way would lie on
    fn across(&self, id: usize, k: usize, way: &[u32]) -> Vec<usize> { let c = self.cell(k); let r = REACH as usize * 2 + 1; let mut v = vec![];
        if self.at[k] == 0 && way.iter().all(|&m| self.on[m as usize] == 0) { return v }
        for y in c.1.saturating_sub(r)..=c.1 + r { for x in c.0.saturating_sub(r)..=c.0 + r { for &i in self.tile.get(&(x, y)).into_iter().flatten() { let h = self.held[i].as_ref().unwrap();
            if h.id as usize != id && (h.near.binary_search(&(k as u32)).is_ok() || way.iter().any(|m| h.at.binary_search(m).is_ok())) { v.push(i) } } } } v }
}
struct Eng { /** the repair opens a shut-in pin as a step of its own, see way_out() */ outs: bool, /** the ball package a place lies under, counted from 1; empty without a price for that, see yards() */ yard: Vec<u8>, /** by net: a bit for every ball package under which it has a pad */ calls: Vec<u64>, /** what a net without a pad there pays for each step under it */ rent: f32, /** a board with the ways of an earlier one goes on from there */ goes: bool, /** the places where a via would lie on a track or via of the earlier board: net + 1 of that, FREE where none does, empty without such a board */ taken: Vec<u16>, /** net and place of the vias that joined the areas on it */ stood: std::collections::HashSet<(usize, u32)>, /** the corridors of the supplies as the earlier board had them planned, see corridor_rows() */ lines: Vec<Line>, /** the search lays a supply with all the vias its layer changes need, so that the others make room for them in time */ early: bool, /** per net laid as a track that carries a current: the width it needs on each layer, the vias at a layer change, and the class of its full width and that of the side way to one more via */ asks: Vec<(Vec<f32>, usize, usize, usize)>, /** the least distance between two vias of one layer change */ pitch: f32, /** a via place for every pin that has to leave its layer, see places() */ holds: Vec<Hold>, spot: Vec<u16>, toll: f32, /** > 0: a kept place is worth this share of the pressure on overlaps, and comes back when its pin is open again */ guard: f32, /** repair(): how often each net was tried in vain; empty: an open net is never traded for another */ vain: Vec<AtomicU64>, trade: bool, /** the two lines of a pair go before single nets, see lift() and push() */ pairs: bool, /** nets search in the corridors of a plan of the whole board, see Coarse */ coarse: bool, calm: usize, /** ms, 0 = off: from here on a search is a slow one, and the last ones of a round are called off */ slug: u32, near: f32, hold: std::collections::HashSet<usize>, late: bool, jog: f32, bows: bool, lanes: Vec<[AtomicU16; 4]>, bus: f32, escape: Vec<u16>, demand: Vec<u8>, reserve: f32, bend: f32, hug: f32, hard: bool, seed: u32, nx: usize, ny: usize, nl: usize, n: usize, p: f32, o: P2, cls: Vec<(f32, f32)>, st: Vec<Vec<u16>>, sv: Vec<Vec<u16>>, occ: Vec<Vec<AtomicU64>>, ov: Vec<Vec<AtomicU64>>, oh: Vec<Vec<AtomicU64>>, own: Vec<AtomicU64>,
    hist: Vec<AtomicU16>, hv: Vec<AtomicU16>, soft: Vec<AtomicU64>, bias: Vec<u8>, vbias: Vec<u8>, dir: Vec<[f32; 2]>, via: f32, pres: f32, rounds: usize, dive: f32, land: Vec<Vec<u16>>, neck: Vec<Vec<u16>>, neck_cls: Vec<usize>, shared_neck: std::collections::HashSet<(usize,usize,u16)>, land0: Vec<Vec<u16>>, lower: Vec<usize>, least: Vec<f32>, thin: usize, turn: Option<Instant>, ahead: f32, /** the aim of the whole-board search, see negotiate() */ close: f32, far: f32, names: Vec<String>, gnd: u16,
    /// `on[c][l]` the half width of class c on layer l: `cls` has the widest of them. A current needs more copper inside than outside.
    /// `lg` the layers in groups that have one width in every class; `dt[g][a][b]` and `dtv[g][v][b]` are kept per group
    on: Vec<Vec<f32>>, lg: Vec<usize>, dt: Vec<Vec<Vec<Vec<(i32, i32)>>>>,
    /// the via sizes on the board (half via, half drill), the size each net takes, and per size the maps `sv`, `ov`, `oh` and the
    /// discs: `dtv[v][b]` a via of size v against a track of class b, `dvv[a][b]` and `dvh[a][b]` via against via and hole against hole
    vcl: Vec<(f32, f32, f32)>, nvk: Vec<usize>, dtv: Vec<Vec<Vec<Vec<(i32, i32)>>>>, dvv: Vec<Vec<Vec<(i32, i32)>>>, dvh: Vec<Vec<Vec<(i32, i32)>>>,
    /// where the nets lay that a thread of repair() is moving, stamped with the thread: no other one may build there, or the way back
    /// is gone when the try comes to nothing. As `occ`, `ov` and `oh`; empty outside repair()
    kept: [Vec<Vec<AtomicU64>>; 3] }
type Slot<'a> = std::sync::RwLock<&'a mut Unit>;
#[derive(Default, Clone)] struct Unit { /** a further track of a supply beside its first one, see twins(): not a connection of its own */ twin: bool, /** the thin branches of a net to its light pads, beside the unit that joins the others at full width: it has no current to carry. Its first pin is all the copper of the others */ limb: bool, /** the share of the current it is laid for; 0: all of it */ part: f32, /** a bit for every node it keeps off, for it is on its own copper there */ bar: Vec<u64>, /** a supply pin that uses the via it came with: `vias` names it, nothing is laid or written for it */ rest: bool, /** joins two pieces of a supply, see seams() */ seam: bool, room: Vec<bool>, /** pins the search leaves out, see walled() */ shut: Vec<Vec<u32>>, /** a narrow corridor of plan(), laid together with the others */ light: bool, track_only: bool, crowded: Option<usize>, via_bias: f32, net: usize, cls: usize, terms: Vec<Vec<u32>>, plane: bool, /** a pad that asks for nothing but a way out to any place where a via may stand */ any: bool, want: f32, fixed: bool, paths: Vec<Vec<u32>>, vias: Vec<u32>, cells: Vec<Vec<u32>>, vc: Vec<Vec<u32>>, hc: Vec<Vec<u32>>, sc: Vec<u32>, sealed: usize, shove: bool, alt: Option<usize>, mate: usize, pull: std::collections::HashSet<u32>, len: f32, label: String, loose: u32, rows: bool, fewest: usize, /** the nodes only the side ways to its further vias run over: they carry a share of the current, see beside a layer change in add_rows() */ slim: Vec<u32>, stuck: u16, /** rounds running in which its search was called off */ off: u16, cap: Option<usize>, lay: u32, stay: bool, /** the pad it starts from */ pin: Option<usize>, /** the current it has to carry where it stands in for the area of a supply, see joins() */ amps: f32,
    /// 1: laid as planned and not yet searched; 2: its plan leads its first search
    warm: u8,
    /// laid as planned, or led by its plan, and not searched since: no later step draws it another way; and: this search is led by a plan
    plan: bool, lead: bool }
impl Unit { fn barred(&self, m: usize) -> bool { !self.bar.is_empty() && self.bar[m >> 6] >> (m & 63) & 1 == 1 } }
/// What a search knows of one node, in one piece: the price so far, the search it is from, whether it is done with, and where it was
/// entered from (0..7 a direction, 8 + layer a via, START). The search reads all of it at every neighbour; kept in four maps that was
/// four ways to the memory instead of one, and on a large board the threads wait for the memory more than they reckon.
#[derive(Clone, Copy, Default)] struct Spot { g: f32, tag: u32 }
const START: u8 = 63; const DONE: u32 = 64; const LAST: u32 = u32::MAX >> 7;
impl Spot { fn par(self) -> u8 { (self.tag & 63) as u8 } fn done(self) -> bool { self.tag & DONE > 0 } }
struct Thr { at: Vec<Spot>, goal: Vec<u32>, mark: Vec<u32>, cur: u32, mk: u32, heap: BinaryHeap<(std::cmp::Reverse<u32>, u32)>, pops: u64, part: bool, lax: bool, missed: usize, most: u64, end: Option<Instant>, late: bool,
    /// when the last searches of a round are called off, in ms since `born`
    shut: std::sync::Arc<AtomicU64>, born: Instant,
    /// this thread lays on free ground only, whatever the others do
    hard: bool,
    /// its number in repair(), from 1: the stamp of the ground it holds; 0 elsewhere
    who: u32,
    /// the same few steps for every gap: the short ones first
    near: bool,
    /// a search ended because it had looked as far as it may, not because there was nothing left to look at
    short: bool, met: bool,
    /// with `part`: how many pins may be joined at most, and which end of the net the search sets out from
    only: usize, from: usize,
    /// in whole(): whether the vias of its layer changes push others aside (1) or stand on free ground (2), or it stays as it is and only gets its vias (3; 0: as ever), and the class the net it is all about is laid in
    rows: usize, full: usize,
    /// in renew(): the only part of the board it searches, and the price of an overlap in place of the board's
    win: Option<[i32; 4]>, price: Option<f32>,
    /// it may leave `win`, but every overlap out there has the full price
    free: bool,
    /// in push(): the net only gets a way out for one of its shut-in pins, see way_out()
    out: bool }
impl Thr { fn new(e: &Eng) -> Thr { let k = (e.nl + 1) * e.n; Thr { at: vec![Spot::default(); k], goal: vec![0; k], mark: vec![0; k], cur: 0, mk: 0, heap: BinaryHeap::new(), pops: 0, part: false, lax: false, missed: 0, most: u64::MAX, end: None, late: false, shut: std::sync::Arc::new(AtomicU64::new(u64::MAX)), born: Instant::now(), hard: false, who: 0, near: false, short: false, met: false, only: usize::MAX, from: 0, win: None, price: None, free: false, out: false, rows: 0, full: 0 } }
    /// The number of the next search. It has 25 bits beside the node's own; when they are used up the maps start afresh.
    fn next(&mut self) { self.cur += 1; if self.cur > LAST { self.at.fill(Spot::default()); self.goal.fill(0); self.cur = 1 } } }
/// Large maps on huge pages: the search jumps between layers and rows, and with pages of 4 kB nearly every step of it misses the page table.
struct Pages;
unsafe extern "C" { fn madvise(p: *mut u8, n: usize, what: i32) -> i32; }
const HUGE: usize = 1 << 21;
impl Pages { fn at(l: std::alloc::Layout) -> std::alloc::Layout { if l.size() >= 2 * HUGE { std::alloc::Layout::from_size_align(l.size(), HUGE).unwrap() } else { l } } }
unsafe impl std::alloc::GlobalAlloc for Pages {
    unsafe fn alloc(&self, l: std::alloc::Layout) -> *mut u8 { unsafe { let p = std::alloc::System.alloc(Self::at(l)); if l.size() >= 2 * HUGE && !p.is_null() { madvise(p, l.size(), 14); } p } }
    unsafe fn alloc_zeroed(&self, l: std::alloc::Layout) -> *mut u8 { unsafe { if l.size() < 2 * HUGE { return std::alloc::System.alloc_zeroed(l) } let p = self.alloc(l); if !p.is_null() { std::ptr::write_bytes(p, 0, l.size()) } p } }
    unsafe fn dealloc(&self, p: *mut u8, l: std::alloc::Layout) { unsafe { std::alloc::System.dealloc(p, Self::at(l)) } }
}
#[global_allocator] static PAGES: Pages = Pages;

const DX: [i32; 8] = [1, 1, 0, -1, -1, -1, 0, 1]; const DY: [i32; 8] = [0, 1, 1, 1, 0, -1, -1, -1];
fn atoms(n: usize) -> Vec<AtomicU64> { (0..n).map(|_| AtomicU64::new(0)).collect() }
impl Eng {
    // the next narrower class, while a custom rule lets the net be that narrow
    fn down(&self, c: usize, net: usize) -> Option<usize> { self.lower.get(c).copied().filter(|&b| b != c && self.cls[b].0 * 2. >= self.least.get(net).map_or(0., |x| *x) - EPS) }
    fn new(bb: [f32; 4], p: f32, nl: usize, cls: Vec<(f32, f32)>, vcl: Vec<(f32, f32, f32)>, hh: f32, via: f32) -> Eng {
        let on = cls.iter().map(|c| vec![c.0; nl]).collect(); Self::layered(bb, p, cls, on, vec![0; nl], vcl, hh, via)
    }
    /// With a width per layer for every class, see `on` and `lg`.
    fn layered(bb: [f32; 4], p: f32, cls: Vec<(f32, f32)>, on: Vec<Vec<f32>>, lg: Vec<usize>, vcl: Vec<(f32, f32, f32)>, hh: f32, via: f32) -> Eng {
        let nl = lg.len();
        let o = [(bb[0] / p).floor() * p, (bb[1] / p).floor() * p]; let (nx, ny) = (((bb[2] - o[0]) / p).ceil() as usize + 1, ((bb[3] - o[1]) / p).ceil() as usize + 1); let n = nx * ny;
        let nc = cls.len(); let first: Vec<usize> = (0..lg.iter().max().map_or(0, |g| g + 1)).map(|g| lg.iter().position(|&x| x == g).unwrap()).collect();
        let dt = first.iter().map(|&l| (0..nc).map(|a| (0..nc).map(|b| reach(on[a][l] + on[b][l] + cls[a].1.max(cls[b].1), p)).collect()).collect()).collect();
        let dtv = first.iter().map(|&l| vcl.iter().map(|v| (0..nc).map(|a| reach(on[a][l] + v.0 + cls[a].1.max(v.2), p)).collect()).collect()).collect(); let per = |f: &dyn Fn((f32, f32, f32), (f32, f32, f32)) -> f32| vcl.iter().map(|a| vcl.iter().map(|b| disc(f(*a, *b), p)).collect()).collect();
        let (dvv, dvh) = (per(&|a, b| (a.0 + b.0 + a.2.max(b.2)).max(a.1 + b.1 + hh)), per(&|a, b| a.1 + b.1 + hh)); let nv = vcl.len();
        Eng { outs: false, yard: vec![], calls: vec![], rent: 0., goes: false, early: false, asks: vec![], pitch: VIA_PITCH, holds: vec![], spot: vec![], toll: 0., guard: 0., vain: vec![], trade: false, pairs: false, coarse: false, close: 0., calm: 0, slug: 0, near: 0., hold: Default::default(), late: false, jog: 0., bows: true, lanes: vec![], bus: 1., escape: vec![], demand: vec![], reserve: 0., bend: 0.15, hug: 1., hard: false, seed: 1, nx, ny, nl, n, p, o, st: vec![vec![FREE; nl * n]; cls.len()], sv: vec![vec![FREE; n]; nv], occ: cls.iter().map(|_| atoms(nl * n)).collect(), ov: (0..nv).map(|_| atoms(n)).collect(), oh: (0..nv).map(|_| atoms(n)).collect(), own: atoms(n), hist: (0..nl * n).map(|_| AtomicU16::new(0)).collect(), hv: (0..n).map(|_| AtomicU16::new(0)).collect(),
            soft: vec![], bias: vec![], taken: vec![], stood: Default::default(), lines: vec![], vbias: vec![0; n], dir: vec![[1., 1.]; nl], via, pres: 0.5, rounds: 0, dive: 1., land: vec![], neck: vec![], neck_cls: vec![], shared_neck: Default::default(), land0: vec![], lower: vec![], least: vec![], thin: 0, turn: None, kept: Default::default(), ahead: 1., far: f32::INFINITY, names: vec![], gnd: 0, on, lg, dt, vcl, nvk: vec![], dtv, dvv, dvh, cls }
    }
    /// One track class more on a board that is laid: `st` its static map, `neck` where it leaves a pad as class `escape`. Every class is a
    /// map to keep and to stamp, so the wide ones for the few joins of heavy supplies come only when one of them is needed.
    /// None: too many nets lie within its reach somewhere.
    fn add_class(&mut self, w: (f32, f32), on: Vec<f32>, st: Vec<u16>, neck: Vec<u16>, escape: usize, us: &mut [Unit]) -> Option<usize> {
        let c = self.cls.len(); self.cls.push(w); self.on.push(on); let (cls, on, p) = (&self.cls, &self.on, self.p);
        for (g, dt) in self.dt.iter_mut().enumerate() { let l = self.lg.iter().position(|&x| x == g).unwrap(); let gap = |a: usize| reach(on[a][l] + on[c][l] + cls[a].1.max(w.1), p);
            for (a, row) in dt.iter_mut().enumerate() { row.push(gap(a)) } dt.push((0..=c).map(gap).collect());
            for (v, row) in self.dtv[g].iter_mut().enumerate() { let v = self.vcl[v]; row.push(reach(on[c][l] + v.0 + w.1.max(v.2), p)) } }
        self.st.push(st); self.occ.push(atoms(self.nl * self.n)); self.neck.push(neck); self.neck_cls.push(escape);
        self.lower.push(next_down(&self.cls, &self.on, c));
        let (n, nx, ny) = (self.n, self.nx as i32, self.ny as i32); let mut mark = vec![0u32; self.nl * n]; let mut full = false;
        for (i, u) in us.iter_mut().enumerate().filter(|(_, u)| u.cells.len() == c) {
            let mut out = vec![]; let mut fill = |l: usize, k: usize, d: &[(i32, i32)]| { let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32);
                for &(a, b) in d { let (p, q) = (x + a, y + b); if p >= 0 && q >= 0 && p < nx && q < ny { let m = l * n + (q * nx + p) as usize; if mark[m] != i as u32 + 1 { mark[m] = i as u32 + 1; out.push(m as u32) } } } };
            let id = (u.net + 1) as u16; let vk = self.vk(u.net);
            for &q in u.paths.iter().flatten() { let q = q as usize; fill(q / n, q % n, &self.dt[self.lg[q / n]][self.lc(u, q)][c]) }
            for &v in &u.vias { for l in 0..self.nl { fill(l, v as usize, &self.dtv[self.lg[l]][vk][c]) } }
            let v = stamp_id(id as u32); for &m in &out { full |= self.occ[c][m as usize].fetch_add(v, Relaxed) >> 56 >= 200 } u.cells.push(out);
        }
        if full { self.drop_class(us); return None } Some(c)
    }
    /// Takes the last class away again; no unit may have it.
    fn drop_class(&mut self, us: &mut [Unit]) {
        let c = self.cls.len(); for u in us.iter_mut().filter(|u| u.cells.len() == c) { u.cells.pop(); }
        self.cls.pop(); self.on.pop(); for t in self.dt.iter_mut() { t.pop(); } for r in self.dt.iter_mut().chain(self.dtv.iter_mut()).flatten() { r.pop(); } self.st.pop(); self.occ.pop(); self.neck.pop(); self.neck_cls.pop(); self.lower.pop();
        self.shared_neck.retain(|s| s.0 + 1 < c);
    }
    /// the via size of a net (the board's where nothing else is said)
    fn vk(&self, net: usize) -> usize { self.nvk.get(net).copied().unwrap_or(0) }
    fn xy(&self, i: usize) -> P2 { [self.o[0] + (i % self.nx) as f32 * self.p, self.o[1] + (i / self.nx) as f32 * self.p] }
    fn window(&self, b: [f32; 4], r: f32) -> (usize, usize, usize, usize) { let f = |v: f32, o: f32, m: usize| (((v - o) / self.p).max(0.) as usize).min(m - 1); (f(b[0] - r, self.o[0], self.nx), f(b[1] - r, self.o[1], self.ny), f(b[2] + r + self.p, self.o[0], self.nx), f(b[3] + r + self.p, self.o[1], self.ny)) }
    /// the class a track of class `c` really has at node `m`: a wide track leaves its pad as a thin one where only that fits (neck),
    /// and there it takes the room of a thin one and meets what a thin one meets, as it is drawn
    fn narrow(&self, c: usize, m: usize, id: u16) -> bool {
        let Some(mask) = self.neck.get(c) else { return false };
        if mask.is_empty() { return false }
        mask[m] == id || mask[m] == WALL && self.shared_neck.contains(&(c,m,id))
    }
    fn laid(&self, c: usize, m: usize, id: u16) -> usize {
        if self.narrow(c,m,id) { self.neck_cls[c] } else { c }
    }
    /// the class a unit is laid in at a node
    fn lc(&self, u: &Unit, m: usize) -> usize { let c = if !u.slim.is_empty() && u.slim.binary_search(&(m as u32)).is_ok() { self.asks[u.net].3 } else { u.cls }; self.laid(c, m, (u.net + 1) as u16) }
    fn seen(&self, c: usize, m: usize, id: u32) -> u64 { self.occ[self.laid(c,m,id as u16)][m].load(Relaxed) }
    fn put(m: &mut u16, id: u16) { if *m == FREE { *m = id } else if *m != id { *m = WALL } }
    /// Project short, unobstructed exits from surface pads before allocating any
    /// fixed via farms. Each candidate via pays for the distinct exits it would
    /// obstruct, including exits on the far face. With only one direction out,
    /// the exit gets a larger vote. Reservations affect cost, never legality.
    fn reserve_pins(&mut self, q: &Input, sl: &[usize], role: &[u8]) {
        self.escape = vec![FREE; self.n * self.nl];
        self.demand = vec![0; self.n];
        let mut marked = vec![0usize; self.n];
        let mut serial = 0;
        let reach = disc(self.vcl[0].0 + self.cls[self.thin].0 + self.cls[self.thin].1 + self.p, self.p);
        for pad in &q.pads {
            if pad.hole > 0. || pad.net == usize::MAX || role[pad.net] == b'F' { continue }
            let id = (pad.net + 1) as u16;
            let (w,h) = (pad.bb[2] - pad.bb[0], pad.bb[3] - pad.bb[1]);
            if w.min(h) > 0.85 { continue }
            let at = |i:usize| ((pad.c[i] - self.o[i]) / self.p).round() as i32;
            for (l,&layer) in sl.iter().enumerate() {
                if pad.mask >> layer & 1 == 0 { continue }
                let mut exits = Vec::new();
                for d in (0..8).step_by(2) {
                    let half = if DX[d] == 0 { h } else { w } / 2.;
                    let mut ray = Vec::new();
                    for j in (half/self.p).round() as i32..=((half+1.15)/self.p) as i32 {
                        let (x,y) = (at(0)+j*DX[d], at(1)+j*DY[d]);
                        if x < 0 || y < 0 || x >= self.nx as i32 || y >= self.ny as i32 { break }
                        let k = y as usize*self.nx+x as usize;
                        let st = self.st[self.thin][l*self.n+k];
                        if st != FREE && st != id { break }
                        ray.push(k);
                    }
                    if ray.len() as f32*self.p >= 0.4 { exits.push(ray) }
                }
                let vote = if exits.len()==1 { 5 } else if exits.len()==2 { 2 } else { 1 };
                for ray in exits {
                    serial += 1;
                    for k in ray {
                        Self::put(&mut self.escape[l*self.n+k], id);
                        for &(dx,dy) in &reach {
                            let (x,y) = ((k%self.nx) as i32+dx,(k/self.nx) as i32+dy);
                            if x < 0 || y < 0 || x >= self.nx as i32 || y >= self.ny as i32 { continue }
                            let v = y as usize*self.nx+x as usize;
                            if marked[v] != serial {
                                marked[v] = serial;
                                self.demand[v] = self.demand[v].saturating_add(vote);
                            }
                        }
                    }
                }
            }
        }
    }
    /// The ends of the unit that are not walled in on free ground: a small look around each, which allows more than the search does. The
    /// search itself starts at the other end and would find that out only after it has seen the whole board.
    fn reachable(&self, u: &Unit) -> Vec<usize> {
        if u.plane { return (0..u.terms.len()).collect() } let (n, id) = (self.n, (u.net + 1) as u32); let ids = id as u16; let vk = self.vk(u.net);
        let nk = self.neck.get(u.cls).map_or(false, |v| !v.is_empty()); let slim = &self.occ[if nk { self.neck_cls[u.cls] } else { u.cls }];
        let of: HashMap<u32, usize> = u.terms.iter().enumerate().flat_map(|(i, t)| t.iter().map(move |&m| (m, i))).collect();
        (0..u.terms.len()).filter(|&i| {
            let mut seen: std::collections::HashSet<u32> = u.terms[i].iter().copied().collect(); let mut todo = u.terms[i].clone();
            while let Some(q) = todo.pop() {
                if of.get(&q).map_or(false, |&j| j != i) || seen.len() > AROUND { return true }
                let (l, k) = (q as usize / n, q as usize % n); let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32);
                for d in 0..8 { let (a, b) = (x + DX[d], y + DY[d]); if a < 0 || b < 0 || a >= self.nx as i32 || b >= self.ny as i32 { continue }
                    let m = l * n + b as usize * self.nx + a as usize; let s = self.st[u.cls][m]; let own = s == FREE || s == ids;
                    if !own && !self.narrow(u.cls, m, ids) || foreign(if own { &self.occ[u.cls] } else { slim }[m].load(Relaxed), id) > 0 { continue }
                    if seen.insert(m as u32) { todo.push(m as u32) } }
                let s = self.sv[vk][k]; if u.track_only || s != FREE && s != ids { continue } let ow = self.own[k].load(Relaxed);
                if !(ow > 0 && foreign(ow, id) == 0) && (foreign(self.ov[vk][k].load(Relaxed), id) > 0 || self.oh[vk][k].load(Relaxed) > ow >> 56) { continue }
                for j in 0..self.nl { let m = (j * n + k) as u32; if seen.insert(m) { todo.push(m) } }
            }
            false }).collect()
    }
    /// On free ground: the whole unit, or as many of its ends as can be joined. -> its way, and how many ends are left out
    fn most(&self, t: &mut Thr, u: &Unit) -> Option<(Vec<Vec<u32>>, Vec<u32>, f32, usize)> {
        if u.plane || u.terms.len() < 3 { return self.route(t, u).map(|(p, v, l)| (p, v, l, 0)) }
        let ends = self.reachable(u); let shut = u.terms.len() - ends.len(); if ends.len() < 2 { return None }
        let part = Unit { terms: ends.iter().map(|&i| u.terms[i].clone()).collect(), ..u.clone() }; t.lax = true; t.missed = 0; let r = self.route(t, &part); t.lax = false;
        r.filter(|x| !x.0.is_empty()).map(|(p, v, l)| (p, v, l, shut + t.missed))
    }
    /// Places for `more` vias round the one at `v`, a via pitch apart, and the way to each of them on every one of `layers`: a track that
    /// carries its share of the current. With `hard` on free ground only, else where the least lies in the way.
    fn row(&self, u: &Unit, v: usize, layers: &[usize], more: usize, hard: bool, there: &[u32]) -> Vec<Vec<Vec<u32>>> {
        let (n, id, vk, c) = (self.n, (u.net + 1) as u16, self.vk(u.net), self.asks[u.net].3); let ok = |s: u16| s == FREE || s == id;
        let r = (SIDE / self.p) as i64; let side = (2 * r + 1) as usize; let (x0, y0) = ((v % self.nx) as i64 - r, (v / self.nx) as i64 - r); let mid = (r as usize) * side + r as usize;
        let node = |q: usize| { let (x, y) = (x0 + (q % side) as i64, y0 + (q / side) as i64); if x < 0 || y < 0 || x >= self.nx as i64 || y >= self.ny as i64 { None } else { Some((y * self.nx as i64 + x) as usize) } };
        // how far every node round it is on each layer, in tenths of a step; what lies in the way counts as a detour
        let far: Vec<(Vec<u32>, Vec<u32>)> = layers.iter().map(|&l| { let (mut d, mut from) = (vec![u32::MAX; side * side], vec![0u32; side * side]); let mut heap = BinaryHeap::from([(std::cmp::Reverse(0u32), mid as u32)]); d[mid] = 0;
            while let Some((std::cmp::Reverse(a), q)) = heap.pop() { let q = q as usize; if a > d[q] { continue } let (x, y) = ((q % side) as i64, (q / side) as i64);
                for k in 0..8 { let (x, y) = (x + DX[k] as i64, y + DY[k] as i64); if x < 0 || y < 0 || x >= side as i64 || y >= side as i64 { continue } let to = y as usize * side + x as usize; let Some(m) = node(to).map(|m| l * n + m) else { continue };
                    if !ok(self.st[c][m]) { continue } let lies = foreign(self.occ[c][m].load(Relaxed), id as u32); if hard && lies > 0 { continue }
                    let b = a + if k % 2 == 1 { 14 } else { 10 } + 40 * lies; if b < d[to] && b as f32 <= SIDE / self.p * 15. { d[to] = b; from[to] = q as u32; heap.push((std::cmp::Reverse(b), to as u32)) } } }
            (d, from) }).collect();
        let mut can: Vec<(u32, usize)> = (0..side * side).filter(|&q| q != mid && far.iter().all(|f| f.0[q] < u32::MAX)).filter_map(|q| { let k = node(q)?; if !ok(self.sv[vk][k]) { return None }
            let lies = foreign(self.ov[vk][k].load(Relaxed), id as u32) + (self.oh[vk][k].load(Relaxed) > 0) as u32; if hard && lies > 0 { return None } Some((far.iter().map(|f| f.0[q]).sum::<u32>() + 80 * lies, q)) }).collect(); can.sort();
        let apart = |a: usize, b: usize| { let (a, b) = (self.xy(a), self.xy(b)); (a[0] - b[0]).powi(2) + (a[1] - b[1]).powi(2) >= self.pitch * self.pitch - EPS };
        // the nearest first, or in rows and columns, which wastes less ground: whichever finds places for more, and then the nearer ones
        let mut got: Vec<usize> = vec![]; for order in 0..5 { let mut w = can.clone(); match order { 1 => w.sort_by_key(|&(d, q)| (q / side, q % side, d)), 2 => w.sort_by_key(|&(d, q)| (q % side, q / side, d)), 3 => w.sort_by_key(|&(d, q)| (std::cmp::Reverse(q / side), q % side, d)), 4 => w.sort_by_key(|&(d, q)| (std::cmp::Reverse(q % side), q / side, d)), _ => {} }
            let mut now: Vec<usize> = vec![]; for &(d, q) in &w { if !hard && order > 0 && d > 2 * 14 * r as u32 { continue } let k = node(q).unwrap(); if apart(k, v) && there.iter().all(|&o| apart(k, o as usize)) && now.iter().all(|&o| apart(k, node(o).unwrap())) { now.push(q); if order == 0 && now.len() >= more { break } } }
            if now.len() > more { now.sort_by_key(|&q| (far.iter().map(|f| f.0[q]).sum::<u32>(), q)); now.truncate(more) }
            if now.len() > got.len() { got = now } if got.len() >= more { break } }
        got.iter().map(|&q| far.iter().zip(layers).map(|(f, &l)| { let mut w = vec![]; let mut q = q; while q != mid { w.push((l * n + node(q).unwrap()) as u32); q = f.1[q] as usize } w.push((l * n + v) as u32); w.reverse(); w }).collect()).collect()
    }
    /// whether a way is the side of a row: out to one more via on one layer and back on the other
    fn aside(&self, p: &[u32]) -> bool { p.len() > 3 && p[0] as usize % self.n == p[p.len() - 1] as usize % self.n && p[0] != p[p.len() - 1] }
    /// Gives every layer change of the unit the vias its current needs, as far as there is room, before it is stamped.
    fn add_rows(&self, u: &mut Unit, hard: bool) {
        let want = self.asks.get(u.net).filter(|_| !u.limb).map_or(1, |a| if u.part > 0. { (a.1 as f32 * u.part - 0.01).ceil() as usize } else { a.1 }); if want < 2 || u.plane { return }
        let mut at: Vec<u32> = u.paths.iter().filter(|p| !self.aside(p)).flat_map(|p| self.changes(p)).collect(); at.sort(); at.dedup();
        for v in at { let v = v as usize; let has = self.more_at(u, v); if has + 1 >= want { continue }
            let layers: Vec<usize> = (0..self.nl).filter(|&l| u.paths.iter().filter(|p| !self.aside(p)).flatten().any(|&m| m as usize == l * self.n + v)).collect(); if layers.len() < 2 { continue }
            for w in self.row(u, v, &layers, want - 1 - has, hard, &u.vias) { u.vias.push((w[0][w[0].len() - 1] as usize % self.n) as u32);
                for l in &w[1..] { let mut p = w[0].clone(); p.extend(l.iter().rev()); u.paths.push(p) } } }
        u.vias.sort(); u.vias.dedup(); u.rows = true; u.fewest = self.fewest(u)
    }
    /// how many further vias a layer change of the unit has
    fn more_at(&self, u: &Unit, v: usize) -> usize { u.paths.iter().filter(|p| self.aside(p) && p[0] as usize % self.n == v).flat_map(|p| self.changes(p)).collect::<std::collections::HashSet<_>>().len() }
    /// the vias at the worst layer change of a unit
    fn fewest(&self, u: &Unit) -> usize { u.paths.iter().filter(|p| !self.aside(p)).flat_map(|p| self.changes(p)).map(|v| 1 + self.more_at(u, v as usize)).min().unwrap_or(usize::MAX) }
    /// What a supply laid as a track lacks of its width and of its vias, each 0 to 30; 0: it carries its current.
    fn lack(&self, u: &Unit) -> usize {
        let Some((need, vias, ..)) = self.asks.get(u.net).filter(|a| a.1 > 0) else { return 0 }; if u.plane || u.fixed || u.twin || u.limb || u.paths.is_empty() { return 0 }
        let mut on: Vec<usize> = u.paths.iter().filter(|p| !self.aside(p)).flat_map(|p| p.windows(2)).filter(|w| w[0] as usize / self.n == w[1] as usize / self.n).map(|w| w[0] as usize / self.n).collect(); on.sort(); on.dedup();
        let thin = on.into_iter().map(|l| if need[l] - self.on[u.cls][l] * 2. > 0.05 { 1. - self.on[u.cls][l] * 2. / need[l] } else { 0. }).fold(0f32, f32::max);
        let few = 1. - self.fewest(u).min(*vias) as f32 / *vias as f32; (thin * 30.).ceil() as usize + (few * 30.).ceil() as usize
    }
    /// What is left of earlier rows is taken off, and every layer change gets its vias anew on free ground.
    fn new_rows(&self, t: &mut Thr, u: &mut Unit) { self.count(u, false); u.paths.retain(|p| !self.aside(p)); u.vias = u.paths.iter().flat_map(|p| self.changes(p)).collect(); u.vias.sort(); u.vias.dedup(); self.add_rows(u, true); self.stamp(t, u) }
    /// The supplies laid as tracks that gave up width in the search, or change their layer through fewer vias than their current needs, are
    /// laid anew once everything is joined: at full width and with all vias at every layer change, and thinner nets make way.
    /// Each try stays only if no connection is lost for it and the nets it moved lack less in all. -> (how many lacked something, how many do now)
    fn whole(&mut self, us: &mut Vec<Unit>, threads: usize, until: Instant) -> (usize, usize) {
        let poor = |e: &Eng, us: &[Unit]| (0..us.len()).filter(|&i| us[i].sealed == 0 && !us[i].stay && us[i].mate == usize::MAX && !us[i].seam && e.lack(&us[i]) > 0).collect::<Vec<_>>();
        let v = poor(self, us); let first = v.len(); if first == 0 { return (0, 0) } let mut t = Thr::new(self); for i in v { self.new_rows(&mut t, &mut us[i]) } drop(t);
        let (was, pairs) = (self.pres, std::mem::replace(&mut self.pairs, false)); let trade = std::mem::replace(&mut self.trade, false); self.hurry();
        let mut th: Vec<Thr> = (0..threads.min(8)).map(|k| { let mut t = Thr::new(self); t.who = k as u32 + 1; t.end = Some(until); t }).collect();
        self.kept = [&self.occ, &self.ov, &self.oh].map(|m| m.iter().map(|v| atoms(v.len())).collect()); let (mut turn, mut idle) = (0usize, 0);
        while Instant::now() < until && idle < 6 {
            let mut v = poor(self, us); if v.is_empty() { break } self.pres = [30., 10., 3.][turn % 3]; let chain = [12usize, 24, 40][turn.min(2)];
            // the heaviest first: it finds the least room
            v.sort_by(|&a, &b| self.asks[us[b].net].1.cmp(&self.asks[us[a].net].1).then(us[a].len.total_cmp(&us[b].len)));
            let work = std::sync::Mutex::new(v.into_iter().map(|i| (i, 0u8)).collect::<std::collections::VecDeque<_>>()); let gain = AtomicUsize::new(0);
            { let slots: Vec<Slot> = us.iter_mut().map(std::sync::RwLock::new).collect(); let (e, slots, work, gain) = (&*self, &slots, &work, &gain);
              std::thread::scope(|s| for t in th.iter_mut() { s.spawn(move || while Instant::now() < until {
                  let Some((i, met)) = ({ let mut w = work.lock().unwrap(); w.pop_front() }) else { break }; let Some((net, now)) = slots[i].try_read().ok().map(|u| (u.net, u.cls)) else { if met < 9 { work.lock().unwrap().push_back((i, met + 1)) } continue };
                  let (_, _, top, _) = e.asks[net]; let mut ways = vec![(now, 3), (top, 1), (top, 2)]; let mut c = top;
                  while c != now { let Some(d) = e.down(c, net) else { break }; if e.cls[d].0 <= e.cls[now].0 + 1e-4 { break } c = d; ways.push((c, 1)); }
                  let mut hit = false; for (c, rows) in ways { t.pops = 0; t.late = false; t.most = (LOOK * 0.2 * (0.1 / e.p).powi(2)) as u64; t.near = false; t.from = turn; (t.full, t.rows) = (c, rows); let ok = e.push(t, slots, i, chain); (t.full, t.rows) = (0, 0); if ok { gain.fetch_add(1, Relaxed); hit = true; break } if t.late || t.met { break } }
                  if !hit && t.met && met < 9 { work.lock().unwrap().push_back((i, met + 1)) } }); }) }
            for i in 0..us.len() { if us[i].fixed || us[i].stay || us[i].plane || us[i].paths.is_empty() || self.amiss(&us[i]) == 0 { continue }
                let u = &mut us[i]; let good = self.sound(u); self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.vias.clear();
                for k in &good { let c = self.changes(k); u.vias.extend(c) } u.vias.sort(); u.vias.dedup(); u.paths = good; u.sealed = u.sealed.max(3); if !u.paths.is_empty() { self.stamp(&mut th[0], u) } }
            turn += 1; let won = gain.load(Relaxed); idle = if won == 0 { idle + 1 } else { 0 };
            println!("supplies {turn}: {won} of them laid wider or with more vias, {} still lack some, up to {chain} nets moved for each", poor(self, us).len())
        }
        self.kept = Default::default(); self.pres = was; self.pairs = pairs; self.trade = trade; (first, poor(self, us).len())
    }
    /// The branches of a net with many pins that lie well, and what is left to join: the pins they join already count as one end
    fn rest(&self, u: &Unit, keep: Vec<Vec<u32>>) -> (Vec<Vec<u32>>, Unit) {
        let nt = u.terms.len(); let mut up: Vec<usize> = (0..nt + keep.len()).collect(); let mut at: HashMap<u32, usize> = HashMap::new();
        fn top(up: &mut [usize], mut i: usize) -> usize { while up[i] != i { up[i] = up[up[i]]; i = up[i] } i }
        for (i, v) in u.terms.iter().chain(&keep).enumerate() { for &m in v { if let Some(&j) = at.get(&m) { let (a, b) = (top(&mut up, i), top(&mut up, j)); up[a.max(b)] = a.min(b) } else { at.insert(m, i); } } }
        let mut ends: std::collections::BTreeMap<usize, Vec<u32>> = Default::default(); for i in 0..nt { ends.entry(top(&mut up, i)).or_default().extend(&u.terms[i]) }
        let mut kept = vec![]; for (i, p) in keep.into_iter().enumerate() { if let Some(e) = ends.get_mut(&top(&mut up, nt + i)) { e.extend(&p); kept.push(p) } }
        (kept, Unit { terms: ends.into_values().collect(), paths: vec![], vias: vec![], cells: vec![], vc: vec![], hc: vec![], sc: vec![], ..u.clone() })
    }
    /// the branches of a unit that are not in the way of anything
    fn sound(&self, u: &Unit) -> Vec<Vec<u32>> { u.paths.iter().filter(|p| u.slim.is_empty() || !self.aside(p)).filter(|p| self.amiss(&Unit { paths: vec![p.to_vec()], vias: self.changes(p), ..self.bare(u) }) == 0).cloned().collect() }
    fn with(&self, kept: Vec<Vec<u32>>, (mut p, mut v): (Vec<Vec<u32>>, Vec<u32>)) -> (Vec<Vec<u32>>, Vec<u32>) {
        for k in &kept { v.extend(self.changes(k)) } v.sort(); v.dedup(); p.extend(kept); (p, v)
    }
    /// mm across the ends of the unit
    fn span(&self, u: &Unit) -> f32 { let b = u.terms.iter().filter_map(|t| t.first()).fold([usize::MAX, usize::MAX, 0, 0], |b, &q| { let k = q as usize % self.n; let (x, y) = (k % self.nx, k / self.nx); [b[0].min(x), b[1].min(y), b[2].max(x), b[3].max(y)] }); if b[0] > b[2] { 0. } else { (b[2] - b[0] + b[3] - b[1]) as f32 * self.p } }
    /// Connections of the unit that are not made. The branches cannot be counted for it: what hung on a branch that was taken out is
    /// still there and joins nothing any more
    fn missing(&self, u: &Unit) -> usize { if u.sealed == 0 { 0 } else if u.plane { (u.terms.len() - 1).saturating_sub(u.paths.len()).max(1) } else { (split(&u.terms, &u.paths) - 1).max(1) } }
    /// Connects all terminals of the unit; None = no way at all. A net with a limit of vias that came out with more is searched again
    /// with dear vias, then without any: it is laid within its limit or not at all.
    fn route(&self, t: &mut Thr, u: &Unit) -> Option<(Vec<Vec<u32>>, Vec<u32>, f32)> {
        let hard = self.hard || t.hard; if hard && !t.lax && self.reachable(u).len() < u.terms.len() { return None }
        // from the pin that is shut in: past the copper around it first, then over free ground. The other way round all free ground is
        // seen before the search pays for the first crossing
        let turned; let mut u = u;
        if !hard && !u.plane && u.pull.is_empty() && !u.lead { let out = self.reachable(u);
            if out.len() < u.terms.len() && out.contains(&0) { let k = (0..u.terms.len()).find(|k| !out.contains(k)).unwrap(); let mut w = u.clone(); w.terms.swap(0, k); turned = w; u = &turned } }
        let close = !u.room.is_empty() && !hard; let mut r = self.search(t, u, 1., close); if close && r.is_none() { r = self.search(t, u, 1., false) } let Some(cap) = u.cap else { return r };
        for dear in [64., f32::INFINITY] { if matches!(&r, Some(x) if x.1.len() <= cap) { break } r = self.search(t, u, dear, false) }
        r.filter(|x| x.1.len() <= cap)
    }
    /// How many steps a limited search may take over a gap (in tenths of a node): the ground it has to look at grows with the square of the way.
    /// One limit for all let every long connection give up half way, however much free ground there was.
    fn look(&self, most: u64, gap: i32) -> u64 { let far = (gap as f32 * 0.1 * self.p / NEAR).max(1.); (most as f32 * far * far).min((self.nl * self.n) as f32) as u64 }
    /// The part of the board a unit is searched in, in nodes. A pin on its way down to its area looks FAR around it, by distance and
    /// not by price: priced, the memory of a jam shuts in pins that have a way.
    fn window_of(&self, u: &Unit, b: [i32; 4]) -> [i32; 4] {
        let all = [0, 0, self.nx as i32 - 1, self.ny as i32 - 1];
        if !u.plane || self.far >= (self.nx + self.ny) as f32 { return all } let r = self.far as i32;
        [(b[0] - r).max(0), (b[1] - r).max(0), (b[2] + r).min(all[2]), (b[3] + r).min(all[3])]
    }
    /// What the rest of the way costs at least, from each layer: along this layer, or down to another one, along there and up again. Out on
    /// a dear layer the way past the pins looks short but is not: told only the distance, the search sees all the ground around the pin
    /// before it takes the via that every good way begins with.
    fn aims(&self, u: &Unit, on: u32, via: f32) -> Vec<Vec<(f32, [f32; 2], f32)>> {
        let ends = |l: usize| if on >> l & 1 == 1 { 0. } else { via };
        (0..self.nl).map(|l| { let mut w: Vec<(f32, [f32; 2], f32)> = vec![];
            for j in 0..self.nl { if j != l && (on == u32::MAX || u.lay != 0 && u.lay >> j & 1 == 0) { continue }
                let (d, base) = (self.dir[j], ends(j) + if j == l { 0. } else { via }); let one = (base, d, 0.7071 * (d[0] + d[1]));
                if let Some(o) = w.iter_mut().find(|o| o.1 == d) { if base < o.0 { *o = one } } else { w.push(one) } }
            w }).collect()
    }
    /// `close`: only in the room beside the partner of the pair. `dear`: times the cost of a via; infinite = no via at all
    fn search(&self, t: &mut Thr, u: &Unit, dear: f32, close: bool) -> Option<(Vec<Vec<u32>>, Vec<u32>, f32)> {
        let hard = self.hard || t.hard; let who = if self.kept[0].is_empty() { 0 } else { t.who }; let held = !self.spot.is_empty(); let rents = !self.yard.is_empty();
        // a supply pays for every via that its current needs at a layer change
        let many = self.asks.get(u.net).filter(|_| !u.limb).map_or(1., |a| a.1.max(1) as f32); let via = self.via*(1.+u.via_bias)*(many.sqrt()); let id = (u.net + 1) as u32; let ids = id as u16; let near2 = !u.pull.is_empty(); let area = !self.soft.is_empty(); let tidy = !self.lanes.is_empty() && !near2; let hs = (if u.lead { 0.15f32 } else if near2 { 0.52f32 } else if tidy { self.hug.max(0.86) } else if area { 0.5 } else { 1. }) * if hard { 1. } else { self.ahead }; let once = self.ahead > 1. && !hard; let sq = self.square(); let gx = self.nx / sq + 1; let room = &u.room[..]; let st = &self.st[u.cls]; let occ = &self.occ[u.cls]; let nk: &[u16] = self.neck.get(u.cls).map_or(&[], |v| v); let slim = &self.occ[if nk.is_empty() { u.cls } else { self.neck_cls[u.cls] }]; let n = self.n; let nl = self.nl; let total = nl * n;
        let mut left: Vec<usize> = (1..u.terms.len()).collect(); let mut tree: Vec<u32> = u.terms[0].clone(); let mut paths = vec![]; let mut spot: Vec<u32> = vec![]; let mut vias: Vec<u32> = vec![]; let mut len = 0f32;
        let bb = |v: &Vec<u32>| v.iter().fold([i32::MAX, i32::MAX, i32::MIN, i32::MIN], |b, &q| { let k = q as usize % n; let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); [b[0].min(x), b[1].min(y), b[2].max(x), b[3].max(y)] });
        let tb: Vec<[i32; 4]> = u.terms.iter().map(bb).collect(); let gap = |a: [i32; 4], b: [i32; 4]| { let dx = (a[0] - b[2]).max(b[0] - a[2]).max(0); let dy = (a[1] - b[3]).max(b[1] - a[3]).max(0); dx.max(dy) * 10 + dx.min(dy) * 4 };
        let mut near: Vec<i32> = tb.iter().map(|b| gap(tb[0], *b)).collect(); let vk = self.vk(u.net); let (sv, ov, oh, dvh) = (&self.sv[vk], &self.ov[vk], &self.oh[vk], &self.dvh[vk][vk]); let hh = dvh.len(); let (mut joined, mut vain) = (0, 0);
        loop {
            if t.part && t.only < usize::MAX && (joined >= t.only || vain >= 3) { t.missed += left.len(); break }
            let goal = if u.plane { usize::MAX } else { match left.iter().enumerate().min_by_key(|(_, &k)| near[k]) { None => break, Some((i, _)) => left.swap_remove(i) } };
            t.next(); let cur = t.cur; let now = cur << 7; let began = t.pops; t.heap.clear(); let gb = if u.plane { [0; 4] } else { for &q in &u.terms[goal] { t.goal[q as usize] = cur } tb[goal] };
            // on a layer where the pin it looks for has no copper at least one via is still to come
            let on = if u.plane || u.track_only || dear == f32::INFINITY { u32::MAX } else { u.terms[goal].iter().fold(0u32, |b, &q| b | 1 << (q as usize / n)) };
            let aims = self.aims(u, on, dear * via * self.dive);
            let h = |m: usize| -> f32 { if u.plane { return 0. } let k = m % n; let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); let dx = (gb[0] - x).max(x - gb[2]).max(0) as f32; let dy = (gb[1] - y).max(y - gb[3]).max(0) as f32; let (a, both) = (dx.max(dy) - dx.min(dy), dx.min(dy)); let flat = (dx <= dy) as usize;
                aims[m / n].iter().fold(f32::INFINITY, |b, w| b.min(w.0 + (w.1[flat] * a + w.2 * both) * hs)) };
            for &q in &tree { let q = q as usize; t.at[q] = Spot { g: 0., tag: now | START as u32 }; t.heap.push((std::cmp::Reverse((h(q) * 256.) as u32), q as u32)) }
            let mut end = usize::MAX; let toll = self.toll.max(self.guard * self.pres); let home = t.win.filter(|_| t.free); let win = t.win.filter(|_| !t.free).unwrap_or_else(|| self.window_of(u, tb[0])); let pres = t.price.unwrap_or(self.pres); let enough = t.pops.saturating_add(if u.plane || t.near || t.most == u64::MAX { t.most } else { self.look(t.most, near[goal]) });
            while let Some((std::cmp::Reverse(fq), q)) = t.heap.pop() { if t.pops > enough { t.short = true; break } if t.pops & 0xfff == 0xfff && (t.end.map_or(false, |x| Instant::now() > x) || t.born.elapsed().as_millis() as u64 > t.shut.load(Relaxed)) { t.late = true; break }
                let q = q as usize; let was = t.at[q]; let g = was.g; if q >= total { end = q; break } let k = q % n; if fq as f32 > (g + h(q)) * 256. + 1. { continue } t.pops += 1; if once { if was.done() { continue } t.at[q].tag |= DONE }
                let l = q / n; let (x, y) = (k % self.nx, k / self.nx);
                if !u.plane && x as i32 >= gb[0] && x as i32 <= gb[2] && y as i32 >= gb[1] && y as i32 <= gb[3] && t.goal[q] == cur { end = q; break }
                let from = was.par(); let dp = self.dir[l];
                for d in 0..8usize { if from < 8 { let turn = (d as i32 - from as i32).rem_euclid(8); if (3..=5).contains(&turn) { continue } }
                    let (a, b) = (x as i32 + DX[d], y as i32 + DY[d]); if a < win[0] || b < win[1] || a > win[2] || b > win[3] { continue } let m = l * n + b as usize * self.nx + a as usize;
                    let s = st[m]; if s != FREE && s != ids && !self.narrow(u.cls,m,ids) || u.barred(m) { continue }
                    // aimed that hard, the search would come back to most places several times for a gain that hardly shows: once is enough
                    let old = t.at[m]; let seen = old.tag >> 7 == cur; if once && seen && old.done() { continue }
                    if close && !room[b as usize / sq * gx + a as usize / sq] { continue }
                    let step = match d { 0 | 4 => dp[0], 2 | 6 => dp[1], _ => 0.7071 * (dp[0] + dp[1]) };
                    let o = if s != FREE && s != ids { slim[m].load(Relaxed) } else { occ[m].load(Relaxed) };
                    if who > 0 && foreign(self.kept[0][if s != FREE && s != ids { self.neck_cls[u.cls] } else { u.cls }][m].load(Relaxed), who) > 0 { continue }
                    let f = foreign(o, id); if hard && f > 0 { continue } let pres = if f > 0 && home.map_or(false, |w| a < w[0] || b < w[1] || a > w[2] || b > w[3]) { 60. } else { pres }; let mut c = if hard { 1. } else { 1. + self.hist[m].load(Relaxed) as f32 * 0.0625 + f as f32 * pres }; if tidy { c -= self.discount(q, m, d) }
                    if !self.soft.is_empty() { c += 1.5 * foreign(self.soft[m].load(Relaxed), id) as f32 } if !self.bias.is_empty() && !(ids == self.gnd && self.land.is_empty()) { c += self.bias[m] as f32 * 0.125 }
                    if u.crowded == Some(l) { c += self.reserve*1.4 }
                    if !hard && !self.escape.is_empty() && self.escape[m] != FREE && self.escape[m] != ids { c += self.reserve * 1.5 }
                    if held && self.spot[m] != FREE && self.spot[m] != ids { c += toll }
                    if rents { c += self.rent_at(u.net, m % n) }
                    if near2 { c -= self.pair_discount(u,q,m,d) } if area && f == 0 && o > 0 { c *= 0.3 } let mut ng = g + step * c + if from < 8 { self.turn(from as usize, d) * if u.lead { 0.1 } else { 1. } } else { 0. };
                    if hard && self.jog > 0. && from < 8 && d != from as usize {      // turning again too soon after the last turn or a via
                        let need = if from % 2 == 0 { (0.5 / self.p - 0.01).ceil() as usize } else { (0.5 / (self.p * 1.414214) - 0.01).ceil() as usize };
                        let back = DY[from as usize] as i64 * self.nx as i64 + DX[from as usize] as i64; let (mut r, mut c, mut free) = (q as i64 - back, 1, false);
                        while c < need { let pr = t.at[r as usize].par(); if pr == from { c += 1; r -= back } else { free = pr == START && st[r as usize] == ids; break } }
                        if c < need && !free { ng += self.jog } }
                    if !seen || ng < old.g - 1e-4 { t.at[m] = Spot { g: ng, tag: now | d as u32 }; t.heap.push((std::cmp::Reverse(((ng + h(m)) * 256.) as u32), m as u32)) }
                }
                if u.track_only || from >= 8 && from != START || dear == f32::INFINITY { continue }
                let s = sv[k]; if s != FREE && s != ids || who > 0 && (foreign(self.kept[1][vk][k].load(Relaxed), who) > 0 || foreign(self.kept[2][vk][k].load(Relaxed), who) > 0) { continue }
                let near_own = |k: usize| { let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); vias.iter().any(|&v| { let v = v as usize; let (a, b) = ((v % self.nx) as i32 - x, (v / self.nx) as i32 - y); (a, b) != (0, 0) && a.abs() < 40 && b.abs() < 40 && hh > 1 && dvh.contains(&(a, b)) }) };
                let ow = self.own[k].load(Relaxed); let shared = ow > 0 && foreign(ow, id) == 0; let fv = (foreign(ov[k].load(Relaxed), id) as u64).max(oh[k].load(Relaxed).saturating_sub(ow >> 56)); let vc = dear * if shared && fv == 0 { 2. } else if hard { if fv > 0 { continue } via + self.vbias[k] as f32 } else { via * (1. + self.hv[k].load(Relaxed) as f32 * 0.0625 + fv as f32 * pres) + self.vbias[k] as f32 + if self.demand.is_empty() { 0. } else { self.reserve * self.demand[k] as f32 * 1.5 } };
                let vc = if held && self.spot[total + k] != FREE && self.spot[total + k] != ids { vc + toll * 8. } else { vc };
                let vc = if rents { vc + self.rent_at(u.net, k) * YARD_VIA } else { vc };
                if u.plane { if u.any || self.land.iter().enumerate().any(|(j, m)| m[k] == ids || (u.loose >> j & 1 == 1 && m[k] == self.gnd)) { let m = total + k; let ng = g + vc; let old = t.at[m]; if old.tag >> 7 != cur || ng < old.g { t.at[m] = Spot { g: ng, tag: now | 8 + l as u32 }; t.heap.push((std::cmp::Reverse((ng * 256.) as u32), m as u32)) } } }
                let short = if hard && self.jog > 0. && from < 8 { let need = if from % 2 == 0 { (0.5 / self.p - 0.01).ceil() as usize } else { (0.5 / (self.p * 1.414214) - 0.01).ceil() as usize };
                    let back = DY[from as usize] as i64 * self.nx as i64 + DX[from as usize] as i64; let (mut r, mut c, mut free) = (q as i64 - back, 1, false);
                    while c < need { let pr = t.at[r as usize].par(); if pr == from { c += 1; r -= back } else { free = pr == START && st[r as usize] == ids; break } }
                    if c < need && !free { self.jog } else { 0. } } else { 0. };
                if nl > 1 && !near_own(k) { for j in 0..nl { if j == l || (u.lay != 0 && u.lay >> j & 1 == 0) { continue } let m = j * n + k; let s = st[m]; if s != FREE && s != ids && !self.narrow(u.cls,m,ids) || u.barred(m) { continue } let old = t.at[m]; let seen = old.tag >> 7 == cur; if once && seen && old.done() { continue } let ng = g + short + vc * if u.plane { 2. } else { 1. }; if !seen || ng < old.g - 1e-4 { t.at[m] = Spot { g: ng, tag: now | 8 + l as u32 }; t.heap.push((std::cmp::Reverse(((ng + h(m)) * 256.) as u32), m as u32)) } } }
            }
            if end == usize::MAX { if (area || hard) && t.lax || t.part { t.missed += 1; vain += 1;
                // it is the start that is walled in, not the pin it looked for: the others are joined without it
                if t.part && paths.is_empty() && spot.is_empty() && t.pops - began < AROUND as u64 { tree = u.terms[goal].clone(); for &j in &left { near[j] = gap(tb[goal], tb[j]) } }
                continue } return None }
            joined += 1; len += t.at[end].g; let mut path = vec![]; let mut q = end;
            loop { let p = t.at[q].par(); let k = q % n; if q < total { path.push(q as u32) } if p == START { break }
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
    fn stamp(&self, t: &mut Thr, u: &mut Unit) {      // which nodes this unit's copper blocks, per class; then count it in
        let nc = self.cls.len(); let (nv, vk) = (self.vcl.len(), self.vk(u.net)); u.cells = vec![vec![]; nc]; u.vc = vec![vec![]; nv]; u.hc = vec![vec![]; nv]; u.sc.clear(); let n = self.n; let (nx, ny) = (self.nx as i32, self.ny as i32);
        let mut nodes: Vec<u32> = u.paths.iter().flatten().copied().collect(); nodes.sort(); nodes.dedup();
        let fill = |t: &mut Thr, out: &mut Vec<u32>, l: usize, k: usize, d: &Vec<(i32, i32)>| { let (x, y) = ((k % self.nx) as i32, (k / self.nx) as i32); for &(a, b) in d { let (p, q) = (x + a, y + b); if p >= 0 && q >= 0 && p < nx && q < ny { let m = l * n + (q * nx + p) as usize; if t.mark[m] != t.mk { t.mark[m] = t.mk; out.push(m as u32) } } } };
        let mut slim = vec![]; if !u.limb && self.asks.get(u.net).map_or(false, |a| a.1 > 1) && u.paths.iter().any(|p| self.aside(p)) {
            let full: std::collections::HashSet<u32> = u.paths.iter().filter(|p| !self.aside(p)).flatten().copied().collect(); slim = u.paths.iter().filter(|p| self.aside(p)).flatten().copied().filter(|m| !full.contains(m)).collect(); slim.sort(); slim.dedup() }
        u.slim = slim; let u = &mut *u; let laid: HashMap<u32, usize> = u.slim.iter().map(|&m| (m, self.lc(u, m as usize))).collect(); let (cls, net) = (u.cls, (u.net + 1) as u16);
        let as_laid = |q: u32| laid.get(&q).copied().unwrap_or_else(|| self.laid(cls, q as usize, net));
        for b in 0..nc { t.mk += 1; let mut out = vec![]; for &q in &nodes { fill(t, &mut out, q as usize / n, q as usize % n, &self.dt[self.lg[q as usize / n]][as_laid(q)][b]) } for &v in &u.vias { for l in 0..self.nl { fill(t, &mut out, l, v as usize, &self.dtv[self.lg[l]][vk][b]) } } u.cells[b] = out }
        for w in 0..nv {      // where a via of each size may no longer stand
            t.mk += 1; let mut out = vec![]; for &q in &nodes { fill(t, &mut out, 0, q as usize % n, &self.dtv[self.lg[q as usize / n]][w][as_laid(q)]) } for &v in &u.vias { fill(t, &mut out, 0, v as usize, &self.dvv[vk][w]) } u.vc[w] = out;
            for &v in &u.vias { t.mk += 1; fill(t, &mut u.hc[w], 0, v as usize, &self.dvh[vk][w]) } }
        if !self.soft.is_empty() && u.want > 0. { t.mk += 1; let d = disc(u.want, self.p); let mut out = vec![]; for &q in &nodes { fill(t, &mut out, q as usize / n, q as usize % n, &d) } u.sc = out }
        self.count(u, true)
    }
    fn count(&self, u: &Unit, add: bool) { self.guide(u, add); let v = stamp_id((u.net + 1) as u32); let f = |a: &AtomicU64| { if add { if a.fetch_add(v, Relaxed) >> 56 >= 255 { println!("refused: more than 255 nets want the same place; the widest track is {:.1} mm: give heavy supplies a plane or a drawn area", self.cls.iter().fold(0f32, |m, c| m.max(c.0 * 2.))); std::process::exit(3) } } else { a.fetch_sub(v, Relaxed); } };
        for (b, c) in u.cells.iter().enumerate() { for &m in c { f(&self.occ[b][m as usize]) } } for (w, c) in u.vc.iter().enumerate() { for &m in c { f(&self.ov[w][m as usize]) } } for &m in &u.sc { f(&self.soft[m as usize]) } for &m in &u.vias { f(&self.own[m as usize]) } for (w, c) in u.hc.iter().enumerate() { for &m in c { if add { self.oh[w][m as usize].fetch_add(1, Relaxed); } else { self.oh[w][m as usize].fetch_sub(1, Relaxed); } } } }
    /// Holds the ground a net lay on for thread `who`, or gives it back.
    /// A via of `net` here would take out what the earlier board has laid.
    fn on_earlier(&self, k: usize, net: usize) -> bool { self.taken.get(k).map_or(false, |&t| t != FREE && t != (net + 1) as u16) }
    /// The order of the places for a via between the areas of `net`: where one stood, on free ground, where it takes out others.
    /// The last only for the first via of a group: the others are asked for by the width later, and tracks taken out here seldom come back.
    fn rank(&self, k: usize, net: usize) -> u8 { if self.stood.contains(&(net, k as u32)) { 0 } else { 1 + self.on_earlier(k, net) as u8 } }
    fn keep(&self, u: &Unit, who: u32, add: bool) { let v = stamp_id(who);
        for (map, cells) in self.kept.iter().zip([&u.cells, &u.vc, &u.hc]) { for (m, c) in map.iter().zip(cells) { for &q in c { if add { m[q as usize].fetch_add(v, Relaxed); } else { m[q as usize].fetch_sub(v, Relaxed); } } } } }
    /// Whether the unit lies on ground that another thread holds.
    fn trespass(&self, u: &Unit, who: u32) -> bool { let vk = self.vk(u.net); let id = (u.net + 1) as u16;
        u.paths.iter().flatten().any(|&q| foreign(self.kept[0][self.lc(u, q as usize)][q as usize].load(Relaxed), who) > 0)
            || u.vias.iter().any(|&k| foreign(self.kept[1][vk][k as usize].load(Relaxed), who) > 0 || foreign(self.kept[2][vk][k as usize].load(Relaxed), who) > 0) }
    /// Free of the others' copper and of the ground they hold. A net moved by another thread is in the one or in the other at any time:
    /// it is held before it is lifted and laid before it is given up, so the copper is looked at before and after.
    fn settled(&self, u: &Unit, who: u32) -> bool { let sync = || std::sync::atomic::fence(std::sync::atomic::Ordering::SeqCst);
        sync(); if self.amiss(u) > 0 { return false } sync(); if self.trespass(u, who) { return false } sync(); self.amiss(u) == 0 }
    fn clash(&self, u: &Unit, mark: bool) -> usize { let id = (u.net + 1) as u32; let mut c = 0;
        for p in &u.paths { for &q in p { if foreign(self.occ[self.lc(u, q as usize)][q as usize].load(Relaxed), id) > 0 { c += 1; if mark { let h = &self.hist[q as usize]; if h.load(Relaxed) < 60000 { h.fetch_add(12, Relaxed); } } } } }
        let vk = self.vk(u.net); for &v in &u.vias { if foreign(self.ov[vk][v as usize].load(Relaxed), id) > 0 || self.oh[vk][v as usize].load(Relaxed) > self.own[v as usize].load(Relaxed) >> 56 { c += 1; if mark { let h = &self.hv[v as usize]; if h.load(Relaxed) < 60000 { h.fetch_add(8, Relaxed); } } } } c }
    /// what a change of direction costs: a right angle costs more than two halves of it
    /// How a large or slow board is searched: aimed at the goal, the nets of a pair beside each other, no way back while it goes forward.
    fn hurry(&mut self) { self.ahead = AHEAD; self.near = BESIDE; self.calm = CALM }
    fn square(&self) -> usize { ((self.near / self.p) as usize).max(1) }
    /// Where one net of a pair may search: the squares its partner runs through and those around them, and those around its own pads.
    fn beside(&self, u: &Unit, mate: &Unit) -> Vec<bool> {
        let sq = self.square(); let (gx, gy) = (self.nx / sq + 1, self.ny / sq + 1); let mut r = vec![false; gx * gy];
        for &m in mate.paths.iter().flatten().chain(u.terms.iter().flatten()) { let k = m as usize % self.n; let (x, y) = (k % self.nx / sq, k / self.nx / sq);
            for b in y.saturating_sub(1)..(y + 2).min(gy) { for a in x.saturating_sub(1)..(x + 2).min(gx) { r[b * gx + a] = true } } }
        r
    }
    fn turn(&self, a: usize, b: usize) -> f32 { match (b as i32 - a as i32).rem_euclid(8) { 0 => 0., 1 | 7 => self.bend, _ if self.bend <= 0.15 => self.bend, _ => 2.5 * self.bend } }
    fn pair_lane(&self, mate: &Unit, want: f32) -> std::collections::HashSet<u32> {
         let (r0, r1) = (want, want + 1.45 * self.p); let k = (r1 / self.p).ceil() as i32; let mut far = std::collections::HashSet::new(); let mut bad = std::collections::HashSet::new(); let nodes: Vec<u32> = mate.paths.iter().flatten().copied().collect();
                    for y in -k..=k { for x in -k..=k { let d = ((x * x + y * y) as f32).sqrt() * self.p; if d > r1 { continue } let t = if d < r0 - 0.001 { &mut bad } else { &mut far }; for &q in &nodes { let k = q as usize % self.n; let (a, b) = ((k % self.nx) as i32 + x, (k / self.nx) as i32 + y); if a >= 0 && b >= 0 && a < self.nx as i32 && b < self.ny as i32 { t.insert((q as usize / self.n * self.n) as u32 + (b * self.nx as i32 + a) as u32); } } } }
                    for b in bad { far.remove(&b); } far
    }

    /// Project parallel lanes from straight runs. Score edges, not grid points:
    /// the reverse move indexes the same edge. At 45 degrees adjacent lanes
    /// are pitch/sqrt(2) apart, including those offset by an odd half-step.
    fn guide(&self, u: &Unit, add: bool) {
        if self.lanes.is_empty() || u.plane { return }
        let n = self.n;
        for path in &u.paths {
            let mut i = 0;
            while i + 1 < path.len() {
                let (a,b) = (path[i] as usize, path[i+1] as usize);
                if a/n != b/n { i += 1; continue }
                let delta = b as i64 - a as i64;
                let mut j = i+1;
                while j+1 < path.len() && path[j+1] as i64 - path[j] as i64 == delta && path[j+1] as usize/n == a/n { j+=1 }
                let start = i;
                i = j;
                let Some(dir) = (0..8).find(|&d| delta == DX[d] as i64 + self.nx as i64 * DY[d] as i64) else { continue };
                let d = dir%4;
                let scale = if d%2==0 { 1. } else { 2f32.sqrt() };
                if (j-start) as f32 * self.p * scale < 0.6 { continue }
                let pitch = self.on[u.cls][a/n] + self.cls[self.thin].0 + self.cls[u.cls].1;
                let extent = ((pitch+0.52)*scale/self.p).ceil() as i32;
                for offset in 1..=extent {
                    let dist = offset as f32*self.p/scale;
                    let weight = (100. - (dist-pitch).max(0.)*140.) as u16;
                    let dx = -DY[d] * if d%2==0 { offset } else { offset/2 };
                    let dy = DX[d] * if d%2==0 { offset } else { (offset+1)/2 };
                    for side in [-1,1] {
                        for &m in &path[start+usize::from(dir>=4)..j+usize::from(dir>=4)] {
                            let k = m as usize % n;
                            let x = (k%self.nx) as i32 + dx*side;
                            let y = (k/self.nx) as i32 + dy*side;
                            if x<0 || y<0 || x>=self.nx as i32 || y>=self.ny as i32 { continue }
                            let v = &self.lanes[a/n*n+y as usize*self.nx+x as usize][d];
                            if add { v.fetch_add(weight, Relaxed); } else { v.fetch_sub(weight, Relaxed); }
                        }
                    }
                }
            }
        }
    }
    fn discount(&self, a: usize, b: usize, d: usize) -> f32 {
        let support = self.lanes[if d < 4 { a } else { b }][d%4].load(Relaxed);
        (1. - self.hug) * (support.min(100) as f32 * 0.01)
    }
    fn pair_discount(&self, u: &Unit, a: usize, b: usize, d: usize) -> f32 {
        let beside = if self.lanes.is_empty() { 0. } else { self.discount(a,b,d) };
        if u.lead && u.pull.contains(&(b as u32)) { 0.85 } else if u.pull.contains(&(b as u32)) { 0.6 + 0.35*beside } else { 0.5*beside }
    }
    fn run_cost(&self, u: &Unit, path: &[u32]) -> f32 {
        let mut cost = 0.;
        let mut prev = 8;
        // a piece under half a millimetre between two turns, or between a via and a turn, reads as a jog and costs extra
        let (mut run, mut open) = (0f32, true);
        for w in path.windows(2) {
            let (a,b) = (w[0] as usize,w[1] as usize);
            if a/self.n != b/self.n { if prev < 8 && !open && run < 0.5 - 1e-3 { cost += self.jog } prev = 8; run = 0.; open = false; continue }
            let delta = b as i64 - a as i64;
            let d = (0..8).find(|&d| delta == DX[d] as i64 + DY[d] as i64*self.nx as i64).unwrap();
            let dp = self.dir[b/self.n];
            let step = match d { 0 | 4 => dp[0], 2 | 6 => dp[1], _ => 0.7071 * (dp[0] + dp[1]) };
            let mut k = 1.;
            if !u.pull.is_empty() {
                k -= self.pair_discount(u,a,b,d)
            } else if !self.lanes.is_empty() { k -= self.discount(a,b,d) }
            if !self.bias.is_empty() && !(u.net + 1 == self.gnd as usize && self.land.is_empty()) { k += self.bias[b] as f32 * 0.125 }
            if u.crowded == Some(b/self.n) { k += self.reserve*1.4 }
            if !self.yard.is_empty() { k += self.rent_at(u.net, b % self.n) }
            cost += step*k;
            if prev < 8 { cost += self.turn(prev,d) }
            if prev != d { if prev < 8 && !open && run < 0.5 - 1e-3 { cost += self.jog } if prev < 8 { open = false } run = 0. }
            run += self.p * if d % 2 == 0 { 1. } else { 1.414214 };
            prev = d;
        }
        cost
    }

    /// A* keeps one incoming direction at a grid point. A slightly dearer
    /// approach can save a corner, or put the entire next run alongside a
    /// neighbour. Try moving both bends of a dogleg together, fixing its
    /// terminals. Includes straight paths and single bends as limiting cases.
    fn slide(&self, u: &Unit, path: &[u32], t: &Thr) -> Vec<u32> {
        let start = path[0] as usize;
        let end = *path.last().unwrap() as usize;
        let (sx,sy) = ((start%self.n%self.nx) as i32, (start%self.n/self.nx) as i32);
        let (dx,dy) = ((end%self.n%self.nx) as i32-sx, (end%self.n/self.nx) as i32-sy);
        let mut best = self.run_cost(u,path);
        let mut out = path.to_vec();
        let mut trial = Vec::new();
        let id = (u.net+1) as u16;
        let mut limit = 0.;
        for w in path.windows(2) {
            let delta = w[1].abs_diff(w[0]) as usize;
            limit += if delta == 1 || delta == self.nx { 1. } else { std::f32::consts::SQRT_2 };
        }
        if limit*self.p < 0.65 { return out }
        // Adjacent directions have determinant +/-1. Once the first run
        // length is chosen the other two are fixed integer grid distances.
        for b in 0..8 {
            if dx*DX[b]+dy*DY[b] < 0 { continue }
            for a in [(b+7)%8,(b+1)%8] {
                for c in [(b+7)%8,(b+1)%8] {
                    let det = DX[b]*DY[c]-DY[b]*DX[c];
                    'candidate: for i in 0..path.len() as i32 {
                        let (x,y) = (dx-i*DX[a],dy-i*DY[a]);
                        let (j,k) = ((x*DY[c]-y*DX[c])*det,(y*DX[b]-x*DY[b])*det);
                        if j<0 || k<0 || j==0 && i>0 && k>0 { continue }
                        let length = if b%2==0 { j as f32 + (i+k) as f32*1.414214 } else { (i+k) as f32 + j as f32*1.414214 };
                        if length > limit*1.04 + 0.01 { continue }
                        trial.clear();
                        trial.push(start as u32);
                        let (mut x,mut y) = (sx,sy);
                        for (d,len) in [(a,i),(b,j),(c,k)] {
                            for _ in 0..len {
                                x+=DX[d]; y+=DY[d];
                                if x<0 || y<0 || x>=self.nx as i32 || y>=self.ny as i32 { continue 'candidate }
                                let m = start/self.n*self.n+y as usize*self.nx+x as usize;
                                let s = self.st[u.cls][m];
                                if s!=FREE && s!=id && !self.narrow(u.cls,m,id) { continue 'candidate }
                                if m!=end && t.mark[m]==t.mk { continue 'candidate }
                                if foreign(self.seen(u.cls,m,id as u32),id as u32)>0 { continue 'candidate }
                                trial.push(m as u32);
                            }
                        }
                        debug_assert_eq!(trial.last(),path.last());
                        let cost = self.run_cost(u,&trial);
                        if cost < best-0.05 {
                            best = cost;
                            out.clone_from(&trial);
                        }
                    }
                }
            }
        }
        out
    }

    fn align(&self, t: &mut Thr, u: &mut Unit) {
        if u.plane { return }
        // Split at every layer change and every junction of the routing tree.
        // While testing a section, keep the rest of this net out of its way.
        t.mk+=1;
        let mut taps = std::collections::HashSet::new();
        for &m in u.paths.iter().flatten() {
            if t.mark[m as usize] == t.mk { taps.insert(m); }
            t.mark[m as usize] = t.mk;
        }
        for index in 0..u.paths.len() {
            let p = &u.paths[index];
            let mut out = vec![];
            let mut i=0;
            while i < p.len() {
                let mut j = i;
                while j+1<p.len() && p[j+1] as usize/self.n==p[i] as usize/self.n {
                    j+=1;
                    if taps.contains(&p[j]) { break }
                }
                if j==i { out.push(p[i]); i+=1; continue }
                for &m in &p[i+1..j] { t.mark[m as usize] = 0; }
                let line = self.slide(u,&p[i..=j],t);
                for &m in &line { t.mark[m as usize]=t.mk; }
                out.extend_from_slice(&line[..line.len()-1]);
                i=j;
            }
            u.paths[index]=out;
        }
    }
    /// the length KiCad will count for a net: its tracks and, per change of layer, the share of the board's height
    fn ulen(&self, u: &Unit, via: f32, zl: &[(f32, f32)]) -> f32 {
        let mut s = 0.; let mut seen = 0;
        for p in &u.paths { for w in p.windows(2) { let (a, b) = (w[0] as usize, w[1] as usize);
            if a / self.n != b / self.n { seen += 1; let (la, lb) = ((a / self.n).min(b / self.n), (a / self.n).max(b / self.n)); s += if zl.len() == self.nl { zl[lb].1 - zl[la].0 } else { via * (lb - la) as f32 / (self.nl.max(2) - 1) as f32 } }
            else { let d = a.abs_diff(b); s += if d == 1 || d == self.nx { self.p } else { self.p * 1.414214 } } } }
        s + via * u.vias.len().saturating_sub(seen) as f32      // a via the ways only meet at still counts in full
    }
    fn dir8(&self, a: u32, b: u32) -> Option<usize> {
        let (a, b) = (a as usize, b as usize); if a / self.n != b / self.n { return None }
        let (dx, dy) = ((b % self.n % self.nx) as i32 - (a % self.n % self.nx) as i32, (b % self.n / self.nx) as i32 - (a % self.n / self.nx) as i32);
        (0..8).find(|&d| DX[d] == dx && DY[d] == dy)
    }
    /// One tuning bump on a straight piece of this unit, at most `need` mm longer: the largest that fits.
    /// Every piece of it is long enough to read as a line (no step under half a millimetre), all turns are 45 degrees.
    /// The unit's own stamp must be out of the count. Returns the length gained.
    fn bump(&self, t: &mut Thr, u: &mut Unit, need: f32, mode: u8) -> f32 {
        let (n, nx, ny) = (self.n, self.nx as i32, self.ny as i32); let id = (u.net + 1) as u16; let needc = need / self.p;
        let mut cnt: HashMap<u32, u8> = HashMap::new(); for &m in u.paths.iter().flatten() { *cnt.entry(m).or_default() += 1 }
        let ends: std::collections::HashSet<u32> = u.terms.iter().flatten().copied().collect();
        t.mk += 1; for &m in u.paths.iter().flatten() { t.mark[m as usize] = t.mk }
        let sl = |d: usize| if d % 2 == 0 { 1f32 } else { 1.414214 };
        // steps that make a piece long enough: half a millimetre, or when `fine` the small square bump of a tuning meander
        // mode 1 is in between: long legs and corners, only the top between two close legs is short
        let least = |d: usize, top: bool| ((if mode == 2 { if top { 0.2 } else { 0.1 } } else if mode == 1 && top { 0.2 } else { 0.5 }) / (self.p * sl(d)) - 0.01).ceil().max(1.) as usize;
        let scale = 0.1 / self.p;
        let mut best: Option<(f32, usize, usize, usize, Vec<u32>)> = None; let mut trial: Vec<u32> = vec![];
        for (pi, p) in u.paths.iter().enumerate() {
            let mut a = 0;
            while a + 1 < p.len() {
                let Some(d) = self.dir8(p[a], p[a + 1]) else { a += 1; continue };
                let mut b = a + 1; while b + 1 < p.len() && self.dir8(p[b], p[b + 1]) == Some(d) { b += 1 }
                let layer = p[a] as usize / n; let diag = d % 2 == 1;
                let edge = if mode == 1 { ((0.5 / (self.p * sl(d))) - 0.01).ceil() as usize } else { least(d, true) }; let prev = if a > 0 { self.dir8(p[a - 1], p[a]) } else { None }; let next = if b + 1 < p.len() { self.dir8(p[b], p[b + 1]) } else { None };
                if b - a >= 3 {
                    for &m in &p[a..=b] { t.mark[m as usize] = 0 }
                    for side in [1usize, 7] {
                        let (c1, pp, c2, pm) = ((d + side) % 8, (d + 2 * side) % 8, (d + 8 - side) % 8, (d + 16 - 2 * side) % 8);
                        let top = least(d, true); let kmin = least(c1, false); let mmin = least(pp, false);
                        // at the end of the piece a bump may start right in the corner when the turn into it stays gentle
                        let ea = if prev == Some(c1) || prev == Some(pp) { 0 } else { edge }; let eb = if next == Some(c2) || next == Some(pm) { 0 } else { edge };
                        // shape, steps replaced, gain in grid steps
                        let ushape = |k: usize, m: usize| { let r = if diag { 2 * k } else { 4 * k } + top; (r, 4. * k as f32 * sl(c1) + 2. * m as f32 * sl(pp) - (r - top) as f32 * sl(d)) };
                        let trap = |k: usize| { let r = if diag { k } else { 2 * k } + top; (r, 2. * k as f32 * sl(c1) - (r - top) as f32 * sl(d)) };
                        let mut shapes: Vec<(usize, usize, usize, f32)> = vec![];      // k, m, replaced, gain
                        { let (_, g0) = ushape(kmin, 0); let mw = ((needc - g0) / (2. * sl(pp))).floor(); if mw >= mmin as f32 { for m in (mmin..=(mw as usize).min((60. * scale) as usize)).rev() { let (r, g) = ushape(kmin, m); shapes.push((kmin, m, r, g)) } } }
                        { let per = trap(1).1; let kw = (needc / per).floor(); if kw >= kmin as f32 { for k in (kmin..=(kw as usize).min((40. * scale) as usize)).rev() { let (r, g) = trap(k); shapes.push((k, 0, r, g)) } } }
                        shapes.sort_by(|x, y| y.3.total_cmp(&x.3));
                        for &(k, m, r, g) in &shapes {
                            if best.as_ref().map_or(false, |b| b.0 >= g - 0.01) { break }
                            if a + ea + r + eb > b - a + a { continue }
                            'at: for s0 in a + ea..=b - eb - r {
                                if p[s0 + 1..s0 + r].iter().any(|v| cnt[v] != 1 || ends.contains(v)) { continue }
                                let (mut x, mut y) = ((p[s0] as usize % n % self.nx) as i32, (p[s0] as usize % n / self.nx) as i32); trial.clear();
                                let legs: Vec<(usize, usize)> = if m > 0 { vec![(c1, k), (pp, m), (c1, k), (d, top), (c2, k), (pm, m), (c2, k)] } else { vec![(c1, k), (d, top), (c2, k)] };
                                let total: usize = legs.iter().map(|v| v.1).sum(); let mut step = 0;
                                for (dir, len) in legs { for _ in 0..len { step += 1;
                                    x += DX[dir]; y += DY[dir]; if x < 3 || y < 3 || x >= nx - 3 || y >= ny - 3 { continue 'at }
                                    let c = y as usize * self.nx + x as usize; let q = layer * n + c;
                                    if q as u32 == p[s0 + r] { trial.push(q as u32); continue }
                                    if self.st[u.cls][q] != FREE { continue 'at }
                                    if foreign(self.seen(u.cls, q, id as u32), id as u32) > 0 { continue 'at }
                                    if step > 4 && step + 4 < total { for yy in -3i32..=3 { for xx in -3i32..=3 { if t.mark[(q as i32 + yy * nx + xx) as usize] == t.mk { continue 'at } } } }
                                    trial.push(q as u32) } }
                                if trial.last() != Some(&p[s0 + r]) { continue }
                                best = Some((g, pi, s0, r, trial.clone())); break
                            }
                        }
                    }
                    for &m in &p[a..=b] { t.mark[m as usize] = t.mk }
                }
                a = b;
            }
        }
        let Some((g, pi, s0, r, new)) = best else { return 0. };
        let p = &u.paths[pi]; let mut out = p[..=s0].to_vec(); out.extend_from_slice(&new); out.extend_from_slice(&p[s0 + r + 1..]); u.paths[pi] = out;
        g * self.p
    }
    /// One large bow for a short matched net of two pads: it is laid again through a free point off its middle,
    /// the farthest one that does not make it longer than `target`. Free ground only; the caller stamps and checks.
    fn bow(&mut self, t: &mut Thr, u: &Unit, target: f32, via: f32, zl: &[(f32, f32)]) -> Option<Unit> {
        if u.terms.len() != 2 || u.paths.len() != 1 || u.mate != usize::MAX || u.paths[0].len() < 6 { return None }
        let (n, nx, ny) = (self.n, self.nx as i32, self.ny as i32); let p = &u.paths[0]; let id = (u.net + 1) as u32;
        let at = |m: u32| ((m as usize % n % self.nx) as i32, (m as usize % n / self.nx) as i32);
        let mid = p[p.len() / 2]; let l = mid as usize / n; let ((ax, ay), (bx, by), (mx, my)) = (at(p[0]), at(p[p.len() - 1]), at(mid));
        let (cx, cy) = ((bx - ax) as f32, (by - ay) as f32); let c = cx.hypot(cy); if c < 3. { return None }
        let (px, py) = (-cy / c, cx / c); let base = self.ulen(u, via, zl); let hmax = (((target - base) / 2. + 1.) / self.p) as i32;
        let blank = |v: &Unit, terms: Vec<Vec<u32>>| { let mut w = v.clone(); w.paths.clear(); w.vias.clear(); w.cells.clear(); w.vc.clear(); w.hc.clear(); w.sc.clear(); w.terms = terms; w };
        let mut best: Option<(f32, Unit)> = None; let dear = self.via; self.via *= 8.;
        for side in [1f32, -1.] { let mut h = 5; let mut step = 5; let mut hmax_now = i32::MAX;
            while h <= hmax.min(hmax_now) { let (wx, wy) = (mx + (px * side * h as f32).round() as i32, my + (py * side * h as f32).round() as i32); let here = h; h += step;
                if wx < 4 || wy < 4 || wx >= nx - 4 || wy >= ny - 4 { break }
                let w = l * n + wy as usize * self.nx + wx as usize;
                if self.st[u.cls][w] != FREE || foreign(self.seen(u.cls, w, id), id) > 0 { continue }
                let u1 = blank(u, vec![u.terms[0].clone(), vec![w as u32]]);
                let Some((p1, v1, _)) = self.route(t, &u1) else { continue };
                // the second half keeps off the first, except where they meet
                let mut saved: Vec<(usize, u16)> = vec![];
                for &m in p1.iter().flatten() { let (x, y) = at(m); if (x - wx).abs().max((y - wy).abs()) <= 5 { continue }
                    for dy in -3i32..=3 { for dx in -3i32..=3 { let (xx, yy) = (x + dx, y + dy); if xx < 0 || yy < 0 || xx >= nx || yy >= ny { continue }
                        for ll in 0..self.nl { let q = ll * n + yy as usize * self.nx + xx as usize; if self.st[u.cls][q] != WALL { saved.push((q, self.st[u.cls][q])); self.st[u.cls][q] = WALL } } } } }
                let u2 = blank(u, vec![u.terms[1].clone(), vec![w as u32]]); let r2 = self.route(t, &u2);
                for &(q, v) in saved.iter().rev() { self.st[u.cls][q] = v }
                let Some((p2, v2, _)) = r2 else { continue };
                if p1.len() != 1 || p2.len() != 1 || v1.len() + v2.len() > u.vias.len() { continue }
                // one way from pad to pad; where the halves meet the turn stays gentle
                let mut one = p1[0].clone(); if one[0] == w as u32 { one.reverse() } let mut two = p2[0].clone(); if two[0] != w as u32 { two.reverse() }
                if one.last() != Some(&(w as u32)) || two[0] != w as u32 || one.len() < 2 || two.len() < 2 { continue }
                let (Some(d1), Some(d2)) = (self.dir8(one[one.len() - 2], one[one.len() - 1]), self.dir8(two[0], two[1])) else { continue };
                let iw = one.len() - 1; one.extend_from_slice(&two[1..]);
                if !matches!((d2 + 8 - d1) % 8, 0 | 1 | 7) {      // a sharp meeting: the corner is cut by the same shortcut polish uses
                    let (a, b) = (iw.saturating_sub(14), (iw + 14).min(one.len() - 1));
                    if one[a..=b].iter().any(|&m| m as usize / n != l) { continue }
                    t.mk += 1; for &m in one[..a].iter().chain(&one[b + 1..]) { t.mark[m as usize] = t.mk }
                    let line = self.slide(u, &one[a..=b], t); let ok = line.windows(3).all(|v| match (self.dir8(v[0], v[1]), self.dir8(v[1], v[2])) { (Some(x), Some(y)) => matches!((y + 8 - x) % 8, 0 | 1 | 7), _ => false });
                    if !ok { continue }
                    let mut cut = one[..a].to_vec(); cut.extend_from_slice(&line); cut.extend_from_slice(&one[b + 1..]); one = cut } let (p1, p2): (Vec<Vec<u32>>, Vec<Vec<u32>>) = (vec![one], vec![]);
                let mut nu = blank(u, u.terms.clone()); nu.paths = p1; nu.paths.extend(p2); nu.vias = v1; nu.vias.extend(v2); nu.vias.sort(); nu.vias.dedup();
                let len = self.ulen(&nu, via, zl);
                if len > target + 0.02 { if step == 1 || here < 6 { break } h = here - 4; step = 1; hmax_now = here - 1; continue }
                if len > base + 0.3 && best.as_ref().map_or(true, |b| len > b.0) { best = Some((len, nu)) } } }
        self.via = dear;
        best.map(|b| b.1)
    }
    /// Matched nets are brought to the length of the longest of their group with a few large bumps,
    /// so that little or nothing is left for a later tuning step to add as small squiggles.
    fn tune(&mut self, us: &mut Vec<Unit>, groups: &[Vec<usize>], tols: &[f32], via: f32, zl: &[(f32, f32)], cost: (f32, f32, f32)) {
        let mut t = Thr::new(self); let was_cost = (self.bend, self.via, self.hug, self.hard); (self.bend, self.via, self.hug) = cost; self.hard = true;
        for (gi, g) in groups.iter().enumerate() {
            let tol = tols.get(gi).copied().unwrap_or(0.); if tol <= 0. { continue }
            let ids: Vec<usize> = (0..us.len()).filter(|&i| g.contains(&us[i].net) && !us[i].plane && !us[i].fixed && us[i].sealed == 0 && !us[i].paths.is_empty()).collect();
            if ids.iter().any(|&i| ids.iter().any(|&j| j != i && us[j].net == us[i].net)) { continue }
            let target = ids.iter().map(|&i| self.ulen(&us[i], via, zl)).fold(0f32, f32::max);
            for &i in &ids {
                let was = self.ulen(&us[i], via, zl); let mut bumps = 0;
                if target - was < 0.85 * tol { continue }      // near enough: leave the line alone
                if target - was >= 1.2 && self.bows && self.clash(&us[i], false) == 0 {
                    let old = us[i].clone(); self.count(&old, false);
                    if let Some(nu) = self.bow(&mut t, &old, target, via, zl) { us[i] = nu; self.stamp(&mut t, &mut us[i]); if self.clash(&us[i], false) > 0 { self.count(&us[i], false); self.count(&old, true); us[i] = old } else { bumps += 100 } }
                    else { self.count(&old, true) } }
                for _ in 0..40 {
                    let need = target - self.ulen(&us[i], via, zl); if need < (0.3 * tol).max(0.1) { break }
                    if self.clash(&us[i], false) > 0 { break }
                    let old = us[i].clone(); self.count(&us[i], false);
                    // of a long-legged bump, one with a short top and a small square one: the most length for the least clutter
                    let clutter = |e: &Eng, u: &Unit| { let (mut turns, mut short) = (0f32, 0f32); for p in &u.paths { let mut a = 0; while a + 1 < p.len() { let d = e.dir8(p[a], p[a + 1]); let mut b = a + 1; while b + 1 < p.len() && e.dir8(p[b], p[b + 1]) == d { b += 1 } if let Some(d) = d { turns += 1.; if ((b - a) as f32) * e.p * (if d % 2 == 0 { 1. } else { 1.414214 }) < 0.5 { short += 1. } } a = b } } 0.25 * turns + short };
                    let base = clutter(self, &us[i]); let mut got = 0.; let mut pick: Option<(f32, Unit)> = None;
                    for mode in 0..3 { let mut v = us[i].clone(); let g = self.bump(&mut t, &mut v, need, mode); if g > 0. { let worth = g / (0.3 + (clutter(self, &v) - base).max(0.)); if pick.as_ref().map_or(true, |b| worth > b.0) { got = g; pick = Some((worth, v)) } } }
                    if let Some((_, v)) = pick { us[i] = v }
                    if got <= 0. { self.count(&old, true); us[i] = old; break }
                    let u = &mut us[i]; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); self.stamp(&mut t, u);
                    if self.clash(u, false) > 0 { self.count(u, false); self.count(&old, true); us[i] = old; break }
                    bumps += 1;
                }
                println!("tune {}: {:.2} -> {:.2} of {:.2} mm, {}{} bumps", us[i].label, was, self.ulen(&us[i], via, zl), target, if bumps >= 100 { "a bow and " } else { "" }, bumps % 100);
            }
        }
        (self.bend, self.via, self.hug, self.hard) = was_cost;
    }
    /// what net `net` pays at place `k` for being under a ball package that has no pad of it
    #[inline] fn rent_at(&self, net: usize, k: usize) -> f32 {
        match self.yard.get(k) { Some(&y) if y > 0 && self.calls[net] >> (y - 1) & 1 == 0 => self.rent, _ => 0. }
    }
    /// the price of a way as it is laid, by the same count route() uses when it is hard
    fn price(&self, u: &Unit) -> f32 {
        let id = (u.net + 1) as u32;
        let c: f32 = u.vias.iter().map(|&v| {
            let own = self.own[v as usize].load(Relaxed);
            if own != 0 && foreign(own, id) == 0 { 2. } else { self.via*(1.+u.via_bias) + self.vbias[v as usize] as f32 + self.rent_at(u.net, v as usize) * YARD_VIA }
        }).sum();
        c + u.paths.iter().map(|p| self.run_cost(u,p)).sum::<f32>()
    }
    /// a finished board is laid again, one unit at a time, over free ground only: a new way stays where it is cheaper than the old one.
    /// Accept a local improvement only after stamping and checking it.
    fn polish(&mut self, us: &mut Vec<Unit>, rounds: usize, bend: f32, via: f32, hug: f32, until: Instant) {
        if rounds == 0 { return }
        if hug < 1. {
            self.lanes = (0..self.nl*self.n).map(|_|Default::default()).collect();
            for u in us.iter() { self.guide(u, true) }
        }
        let was = (self.bend, self.via, self.hug); self.bend = bend; self.via = via; self.hug = hug; self.hard = true; let t0 = Instant::now(); let mut t = Thr::new(self);
        for round in 0..rounds {
            let mut order: Vec<usize> = (0..us.len()).filter(|&i| !us[i].fixed && !us[i].plan && us[i].sealed == 0 && !us[i].paths.is_empty() && !(self.late && (us[i].plane || self.hold.contains(&us[i].net)))).collect();
            let sd = self.seed + 31 * round as u32; order.sort_by(|&a, &b| (us[b].len * (1. + 0.6 * jitter(sd, b))).partial_cmp(&(us[a].len * (1. + 0.6 * jitter(sd, a)))).unwrap());
            let (mut n, mut gain, mut v) = (0, 0f32, 0i32);
            for i in order { if Instant::now() > until { break } if self.clash(&us[i], false) > 0 { continue }
                let mate = us[i].mate;
                if mate != usize::MAX { us[i].pull = self.pair_lane(&us[mate], us[i].want) }
                let old = us[i].clone(); let u = &mut us[i]; self.count(u, false); let a = self.price(u);
                u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); let mut won = false;
                if round%2==1 && !u.plane { u.terms.reverse() }
                if let Some((p, w, l)) = self.route(&mut t, u) {
                    u.paths = p; u.vias = w; u.len = l; u.rows = false;
                }
                // once the areas stand, a way may be drawn better but its vias stay where the areas were planned round them
                let moved = self.late && { let (mut x, mut y) = (u.vias.clone(), old.vias.clone()); x.sort(); y.sort(); x != y };
                if moved || self.price(u) >= a {
                    u.paths.clone_from(&old.paths);
                    u.vias.clone_from(&old.vias);
                    u.len = old.len;
                }
                self.align(&mut t, u);
                let b = self.price(u);
                if b < a - 0.05 {
                    self.stamp(&mut t, u);
                    if self.clash(u, false) == 0 {
                        won = true; n += 1; gain += a - b; v += u.vias.len() as i32 - old.vias.len() as i32
                    } else { self.count(u, false) }
                }
                if !won { self.count(&old, true); us[i] = old }
            }
            println!("polish {round}: {n} laid anew, {gain:.0} cheaper, {v} vias, {:.1} s", t0.elapsed().as_secs_f32()); if n == 0 && round>0 { break }
        }
        self.lanes = vec![];
        self.hard = false; (self.bend, self.via, self.hug) = was
    }
    /// A track may end anywhere inside its pad. Where a way leaves the pad with a small offset before its first long
    /// piece, that piece is drawn straight back into the pad instead: the offset and its bends go.
    fn pad_ends(&mut self, us: &mut [Unit], leave: &std::collections::HashSet<usize>) {
        let mut t = Thr::new(self); let n = self.n; let (mut done, mut tried, mut moved) = (0, 0, 0);
        for i in 0..us.len() {
            if us[i].fixed || us[i].plan || us[i].sealed > 0 || us[i].paths.is_empty() || us[i].mate != usize::MAX || leave.contains(&us[i].net) || self.clash(&us[i], false) > 0 { continue }
            for pi in 0..us[i].paths.len() { for tail in [false, true] {
                let old = us[i].clone(); let id = (old.net + 1) as u16;
                let p: Vec<u32> = if tail { old.paths[pi].iter().rev().copied().collect() } else { old.paths[pi].clone() }; if p.len() < 4 { continue }
                let Some(ti) = old.terms.iter().position(|v| v.contains(&p[0])) else { continue };
                let pad: std::collections::HashSet<u32> = old.terms[ti].iter().copied().collect(); let l = p[0] as usize / n;
                let mut x = 0; while x + 1 < p.len() && x < 40 && pad.contains(&p[x + 1]) { x += 1 }
                if x + 3 >= p.len() { continue }
                let mut mult: HashMap<u32, u8> = HashMap::new(); for &m in old.paths.iter().flatten() { *mult.entry(m).or_default() += 1 }
                // the pieces after the pad: (start, direction, steps)
                let mut runs: Vec<(usize, usize, usize)> = vec![]; let mut a = x;
                while a + 1 < p.len() && runs.len() < 4 { let Some(d) = self.dir8(p[a], p[a + 1]) else { break }; let mut b = a + 1; while b + 1 < p.len() && self.dir8(p[b], p[b + 1]) == Some(d) { b += 1 } runs.push((a, d, b - a)); a = b }
                if runs.len() < 2 { continue }
                let (cx, cy) = { let k = pad.len() as f32; (pad.iter().map(|&m| (m as usize % n % self.nx) as f32).sum::<f32>() / k, pad.iter().map(|&m| (m as usize % n / self.nx) as f32).sum::<f32>() / k) };
                let far = |x: i32, y: i32| (x as f32 - cx).hypot(y as f32 - cy);
                let mut counted = false; let mut won = false;
                for k in (1..runs.len().min(3)).rev() {
                    let (s, d, len) = runs[k]; let least = if d % 2 == 0 { 5 } else { 4 };
                    if s - x > 15 || len < least || p[x + 1..s].iter().any(|m| mult[m] != 1) { continue }
                    if !counted { counted = true; tried += 1; self.count(&old, false) }
                    t.mk += 1; for &m in old.paths.iter().flatten() { t.mark[m as usize] = t.mk } for &m in &p[..s] { t.mark[m as usize] = 0 } for &m in &pad { t.mark[m as usize] = 0 }
                    let back = (d + 4) % 8; let (mut xx, mut yy) = ((p[s] as usize % n % self.nx) as i32, (p[s] as usize % n / self.nx) as i32); let mut ext: Vec<u32> = vec![]; let mut hit = false;
                    for _ in 0..s + 6 { xx += DX[back]; yy += DY[back]; if xx < 0 || yy < 0 || xx >= self.nx as i32 || yy >= self.ny as i32 { break }
                        let m = l * n + yy as usize * self.nx + xx as usize;
                        if pad.contains(&(m as u32)) { ext.push(m as u32); hit = true; break }
                        let st = self.st[old.cls][m];
                        if (st != FREE && st != id && !self.narrow(old.cls, m, id)) || foreign(self.seen(old.cls, m, id as u32), id as u32) > 0 || t.mark[m] == t.mk { break }
                        ext.push(m as u32) }
                    if !hit { continue }
                    // deeper into the pad while that comes nearer to its middle
                    loop { let (nx2, ny2) = (xx + DX[back], yy + DY[back]); if nx2 < 0 || ny2 < 0 || nx2 >= self.nx as i32 || ny2 >= self.ny as i32 { break } let m = (l * n + ny2 as usize * self.nx + nx2 as usize) as u32; if !pad.contains(&m) || far(nx2, ny2) >= far(xx, yy) { break } ext.push(m); xx = nx2; yy = ny2 }
                    let mut np: Vec<u32> = ext.iter().rev().copied().collect(); np.extend_from_slice(&p[s..]); if tail { np.reverse() }
                    let u = &mut us[i]; u.paths[pi] = np; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); self.stamp(&mut t, u);
                    if self.clash(u, false) == 0 { won = true; done += 1; break }
                    self.count(u, false); us[i] = old.clone();
                }
                // a short step between two parallel pieces moves back until it starts inside the pad
                if !won && runs.len() >= 3 && runs[2].1 == runs[0].1 && runs[0].2 >= 1 && runs[0].2 <= 15 && runs[1].2 < (if runs[1].1 % 2 == 0 { 5 } else { 4 }) && runs[2].2 >= 3 && p[x + 1..=runs[2].0].iter().all(|m| mult[m] == 1) {
                    if !counted { counted = true; tried += 1; self.count(&old, false) }
                    t.mk += 1; for &m in old.paths.iter().flatten() { t.mark[m as usize] = t.mk } for &m in &p[..=runs[2].0] { t.mark[m as usize] = 0 } for &m in &pad { t.mark[m as usize] = 0 }
                    let (mut xx, mut yy) = ((p[x] as usize % n % self.nx) as i32, (p[x] as usize % n / self.nx) as i32); let mut add: Vec<u32> = vec![]; let mut ok = true;
                    'walk: for (d, len) in [(runs[1].1, runs[1].2), (runs[0].1, runs[0].2)] { for _ in 0..len { xx += DX[d]; yy += DY[d]; if xx < 0 || yy < 0 || xx >= self.nx as i32 || yy >= self.ny as i32 { ok = false; break 'walk }
                        let m = l * n + yy as usize * self.nx + xx as usize; let st = self.st[old.cls][m];
                        if !pad.contains(&(m as u32)) && ((st != FREE && st != id && !self.narrow(old.cls, m, id)) || foreign(self.seen(old.cls, m, id as u32), id as u32) > 0 || t.mark[m] == t.mk) { ok = false; break 'walk }
                        add.push(m as u32) } }
                    if ok && add.last() == Some(&p[runs[2].0]) {
                        let mut np = p[..=x].to_vec(); np.extend_from_slice(&add); np.extend_from_slice(&p[runs[2].0 + 1..]); if tail { np.reverse() }
                        let u = &mut us[i]; u.paths[pi] = np; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); self.stamp(&mut t, u);
                        if self.clash(u, false) == 0 { won = true; done += 1; moved += 1 } else { self.count(u, false); us[i] = old.clone() } }
                }
                if counted && !won { self.count(&old, true); us[i] = old }
            } }
        }
        println!("pad ends: {done} of {tried} offsets at a pad drawn straight into it, {moved} of them by a step moved into the pad");
    }
    /// A pad's short way to its via is one straight line where one fits: from the via in each of the eight
    /// directions to the first point of the pad. Bent stubs of a few tenths of a millimetre go.
    fn straight_drops(&mut self, us: &mut [Unit]) {
        let mut t = Thr::new(self); let n = self.n; let (mut done, mut tried) = (0, 0);
        for i in 0..us.len() {
            { let u = &us[i]; if !u.plane || u.fixed || u.sealed > 0 || u.paths.len() != 1 || u.vias.len() != 1 || u.terms.len() != 1 || u.paths[0].len() < 3 { continue }
              let p = &u.paths[0]; let l = p[0] as usize / n; if p.iter().any(|&m| m as usize / n != l) { continue }
              let d0 = self.dir8(p[0], p[1]); if p.windows(2).all(|w| self.dir8(w[0], w[1]) == d0) { continue } }
            if self.clash(&us[i], false) > 0 { continue }
            let old = us[i].clone(); let u = &mut us[i]; let p = old.paths[0].clone(); let l = p[0] as usize / n; let id = (u.net + 1) as u16;
            let pad: std::collections::HashSet<u32> = u.terms[0].iter().copied().collect();
            let (e, flip) = if p[p.len() - 1] as usize % n == u.vias[0] as usize && pad.contains(&p[0]) { (p[p.len() - 1], false) } else if p[0] as usize % n == u.vias[0] as usize && pad.contains(&p[p.len() - 1]) { (p[0], true) } else { continue };
            let was: f32 = p.windows(2).map(|w| { let d = w[0].abs_diff(w[1]) as usize; if d == 1 || d == self.nx { 1. } else { 1.414214 } }).sum();
            tried += 1; self.count(u, false);
            let mut best: Option<(f32, Vec<u32>)> = None;
            for d in 0..8 { let step = if d % 2 == 0 { 1. } else { 1.414214 }; let (mut x, mut y) = ((e as usize % n % self.nx) as i32, (e as usize % n / self.nx) as i32); let mut v = vec![e]; let mut len = 0.;
                loop { x += DX[d]; y += DY[d]; len += step; if x < 0 || y < 0 || x >= self.nx as i32 || y >= self.ny as i32 || len > was + 2.5 || best.as_ref().map_or(false, |b| b.0 <= len) { break }
                    let m = l * n + y as usize * self.nx + x as usize; let st = self.st[u.cls][m];
                    if st != FREE && st != id && !self.narrow(u.cls, m, id) { break }
                    if foreign(self.seen(u.cls, m, id as u32), id as u32) > 0 { break }
                    v.push(m as u32); if pad.contains(&(m as u32)) { best = Some((len, v)); break } } }
            let mut won = false;
            if let Some((_, mut v)) = best { if !flip { v.reverse() } u.paths[0] = v; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); self.stamp(&mut t, u);
                if self.clash(u, false) == 0 { won = true; done += 1 } else { self.count(u, false) } }
            if !won { self.count(&old, true); us[i] = old }
        }
        println!("drops: {done} of {tried} bent stubs made straight");
    }
    /// Where a branch meets a line of its own net the line often has a small notch, because it was laid through the
    /// branch's end. The line is drawn again without the notch and the branch made longer or shorter to meet it.
    fn tees(&mut self, us: &mut [Unit]) {
        let mut t = Thr::new(self); let n = self.n; let (mut done, mut tried) = (0, 0);
        let mut why = [0; 3]; let turns = |e: &Eng, v: &[u32]| v.windows(3).filter(|w| e.dir8(w[0], w[1]) != e.dir8(w[1], w[2])).count();
        for i in 0..us.len() {
            if us[i].plane || us[i].fixed || us[i].sealed > 0 || us[i].paths.len() < 2 || self.clash(&us[i], false) > 0 { continue }
            // three ways that end in one point: the two longest become one line, the third is the branch
            if us[i].vias.iter().all(|&v| us[i].paths.iter().flatten().filter(|&&m| m as usize % n == v as usize).count() > 0) { let kept = us[i].paths.clone(); let mut ok = true;
                for _ in 0..40 { let u = &us[i]; let ends: std::collections::HashSet<u32> = u.terms.iter().flatten().copied().collect();
                    let mut mult: HashMap<u32, u8> = HashMap::new(); for &m in u.paths.iter().flatten() { *mult.entry(m).or_default() += 1 }
                    let mut at: HashMap<u32, Vec<(usize, bool)>> = HashMap::new(); for (pi, p) in u.paths.iter().enumerate() { if p.len() < 2 { continue } at.entry(p[0]).or_default().push((pi, false)); at.entry(p[p.len() - 1]).or_default().push((pi, true)) }
                    let mut pick: Vec<(u32, Vec<(usize, bool)>)> = at.into_iter().filter(|(m, v)| v.len() == 3 && mult[m] == 3 && !ends.contains(m) && !u.vias.contains(&((*m as usize % n) as u32)) && v[0].0 != v[1].0 && v[1].0 != v[2].0 && v[0].0 != v[2].0).collect();
                    pick.sort(); let Some((_, mut v)) = pick.into_iter().next() else { break };
                    v.sort_by_key(|&(pi, _)| std::cmp::Reverse(u.paths[pi].len())); let ((x, xt), (y, yt)) = (v[0], v[1]);
                    let mut np: Vec<u32> = if xt { u.paths[x].clone() } else { u.paths[x].iter().rev().copied().collect() };
                    let tail: Vec<u32> = if yt { u.paths[y].iter().rev().copied().collect() } else { u.paths[y].clone() }; np.extend_from_slice(&tail[1..]);
                    let u = &mut us[i]; u.paths[x] = np; u.paths.remove(y); if u.paths.len() < 2 { ok = false; break } }
                if !ok { us[i].paths = kept } }
            if us[i].paths.len() < 2 { continue }
            let mut skip: std::collections::HashSet<u32> = std::collections::HashSet::new();
            for _ in 0..24 {
                let old = us[i].clone(); let id = (old.net + 1) as u16;
                let ends: std::collections::HashSet<u32> = old.terms.iter().flatten().copied().collect();
                let mut mult: HashMap<u32, u8> = HashMap::new(); for &m in old.paths.iter().flatten() { *mult.entry(m).or_default() += 1 }
                let mut cand = None;
                'find: for qi in 0..old.paths.len() { let q = &old.paths[qi]; if q.len() < 2 { continue }
                    for tail in [false, true] {
                        let (tn, pv) = if tail { (q[q.len() - 1], q[q.len() - 2]) } else { (q[0], q[1]) };
                        let Some(dq) = self.dir8(pv, tn) else { continue };
                        if skip.contains(&tn) || mult[&tn] != 2 || ends.contains(&tn) || old.vias.contains(&((tn as usize % n) as u32)) { continue }
                        let mut hit = None;
                        for (pi, p) in old.paths.iter().enumerate() { if pi == qi { continue } for j in 1..p.len().saturating_sub(1) { if p[j] == tn { hit = Some((pi, j)) } } }
                        let Some((pi, j)) = hit else { continue }; let p = &old.paths[pi];
                        if self.dir8(p[j - 1], p[j]).is_none() || self.dir8(p[j], p[j + 1]).is_none() { continue }
                        cand = Some((qi, tail, pi, j, tn)); break 'find } }
                let Some((qi, tail, pi, j, tn)) = cand else { break }; skip.insert(tn); tried += 1;
                let p0 = old.paths[pi].clone(); let qe: Vec<u32> = if tail { old.paths[qi].clone() } else { old.paths[qi].iter().rev().copied().collect() };      // ends at the meeting point
                let free = |m: u32| mult[&m] == 1 && !ends.contains(&m);
                // any of the three arms may be the branch: the other two are the line
                let rev = |v: &[u32]| v.iter().rev().copied().collect::<Vec<u32>>();
                let vars: Vec<(Vec<u32>, usize, Vec<u32>)> = vec![(p0.clone(), j, qe.clone()), ([&p0[..=j], &rev(&qe)[1..]].concat(), j, rev(&p0[j..])), ([&qe[..], &p0[j + 1..]].concat(), qe.len() - 1, p0[..=j].to_vec())];
                let mut won = false;
                for (p, j, qe) in vars {
                    if qe.len() < 2 || j == 0 || j + 1 >= p.len() { continue }
                    let (Some(din), Some(dout), Some(dq)) = (self.dir8(p[j - 1], p[j]), self.dir8(p[j], p[j + 1]), self.dir8(qe[qe.len() - 2], qe[qe.len() - 1])) else { continue };
                    if din == dout { continue }
                    let (mut a, mut cur, mut ch) = (j, din, 0);
                    while a > 0 { let Some(d) = self.dir8(p[a - 1], p[a]) else { break }; if d != cur { ch += 1; if ch > 1 { break } cur = d } a -= 1; if !free(p[a]) || j - a >= 80 { break } }
                    let (mut b, mut cur, mut ch) = (j, dout, 0);
                    while b + 1 < p.len() { let Some(d) = self.dir8(p[b], p[b + 1]) else { break }; if d != cur { ch += 1; if ch > 1 { break } cur = d } b += 1; if !free(p[b]) || b - j >= 80 { break } }
                    if a + 2 > j || j + 2 > b { why[0] += 1; continue }
                    let qn = rev(&qe);      // qn[0] is the meeting point
                    self.count(&old, false);
                    t.mk += 1; for &m in old.paths.iter().flatten() { t.mark[m as usize] = t.mk } for &m in &p[a + 1..b] { t.mark[m as usize] = 0 } for &m in qn.iter().take(9.min(qn.len() - 1)) { t.mark[m as usize] = 0 }
                    let line = self.slide(&old, &p[a..=b], &t);
                    let mut newq: Option<Vec<u32>> = None; if turns(self, &line) >= turns(self, &p[a..=b]) { why[1] += 1 }
                    if turns(self, &line) < turns(self, &p[a..=b]) {
                        if let Some(k) = (0..9.min(qn.len() - 1)).rev().find(|&k| line.contains(&qn[k])) { newq = Some(qn[k..].to_vec()) }
                        else { let (mut x, mut y) = ((tn as usize % n % self.nx) as i32, (tn as usize % n / self.nx) as i32); let l = tn as usize / n; let mut add: Vec<u32> = vec![];
                            for _ in 0..8 { x += DX[dq]; y += DY[dq]; if x < 0 || y < 0 || x >= self.nx as i32 || y >= self.ny as i32 { break }
                                let m = l * n + y as usize * self.nx + x as usize; let st = self.st[old.cls][m];
                                if (st != FREE && st != id && !self.narrow(old.cls, m, id)) || foreign(self.seen(old.cls, m, id as u32), id as u32) > 0 { break }
                                add.push(m as u32); if line.contains(&(m as u32)) { add.reverse(); add.extend_from_slice(&qn); newq = Some(add); break }
                                if t.mark[m] == t.mk { break } } } }
                    if let Some(nq) = newq { if nq.len() >= 2 {
                        let u = &mut us[i]; let mut np = p[..a].to_vec(); np.extend_from_slice(&line); np.extend_from_slice(&p[b + 1..]); u.paths[pi] = np; u.paths[qi] = nq;
                        u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); self.stamp(&mut t, u);
                        if self.clash(u, false) == 0 { won = true; done += 1 } else { self.count(u, false) } } }
                    if won { break }
                    why[2] += 1; self.count(&old, true); us[i] = old.clone();
                }
            }
        }
        println!("tees: {done} of {tried} notched junctions drawn straight {why:?}");
    }
    /// Several ground pads can escape to one via. Once the planes are
    /// settled, join the longer branches to the shorter ones. The via and
    /// its layer connections stay fixed. Never borrow a narrower branch.
    fn join_drops(&mut self, us: &mut [Unit], ground: usize, until: Instant) {
        let mut order: Vec<_> = (0..us.len()).filter(|&i| {
            let u = &us[i];
            u.net == ground && u.plane && !u.fixed && u.paths.len()==1 &&
                u.vias.len()==1 && u.sealed==0 && !u.paths[0].is_empty()
        }).collect();
        if order.is_empty() { return }
        order.sort_by_key(|&i| us[i].paths[0].len());
        let mut trees: HashMap<(u32,usize), Vec<u32>> = HashMap::new();
        let mut t = Thr::new(self);
        let mut joined = 0;
        self.hard = true;
        for i in order {
            if Instant::now() >= until { break }
            let u = &mut us[i];
            let targets = trees.entry((u.vias[0],u.cls)).or_default();
            if !targets.is_empty() && self.clash(u,false)==0 {
                self.count(u,false);
                let branch = Unit { net:u.net, cls:u.cls, terms:vec![u.terms[0].clone(),targets.clone()],
                    track_only:true, ..Default::default() };
                let mut accepted = false;
                if let Some((path,_,_)) = self.route(&mut t,&branch) {
                    if path[0].len() < u.paths[0].len() && self.run_cost(u,&path[0]) < self.run_cost(u,&u.paths[0]) {
                        let old = u.clone();
                        u.paths = path;
                        self.stamp(&mut t,u);
                        if self.clash(u,false)==0 { accepted = true; joined+=1 }
                        else { self.count(u,false); *u=old }
                    }
                }
                if !accepted { self.count(u,true) }
            }
            targets.extend_from_slice(&u.terms[0]);
            targets.extend_from_slice(&u.paths[0]);
        }
        self.hard = false;
        println!("ground: {joined} branches joined before their shared via");
    }
    /// The three squares of 5 mm that hold most of the overlap, with the nets in it: what to look at when a run gets no further.
    fn jams(&self, us: &[Unit], bad: &[usize]) -> String {
        let mut at: HashMap<(usize, i32, i32), (usize, Vec<usize>)> = HashMap::new();
        for &i in bad { let u = &us[i]; let id = (u.net + 1) as u32; for &m in u.paths.iter().flatten() {
            if foreign(self.occ[self.lc(u, m as usize)][m as usize].load(Relaxed), id) == 0 { continue } let r = self.xy(m as usize % self.n);
            let e = at.entry((m as usize / self.n, (r[0] / 5.).floor() as i32, (r[1] / 5.).floor() as i32)).or_default(); e.0 += 1; if !e.1.contains(&i) { e.1.push(i) } } }
        let mut v: Vec<_> = at.into_iter().collect(); v.sort_by_key(|(k, e)| (std::cmp::Reverse(e.0), *k));
        v.iter().take(3).map(|((l, x, y), (_, w))| { let mut n: Vec<&str> = w.iter().map(|&i| us[i].label.as_str()).filter(|s| !s.is_empty()).collect(); n.sort(); n.dedup();
            format!("{} {},{} ({} nets: {}{})", self.names[*l], x * 5, y * 5, w.len(), n.iter().take(6).cloned().collect::<Vec<_>>().join(" "), if n.len() > 6 { " ..." } else { "" }) }).collect::<Vec<_>>().join("; ")
    }
    /// Places where the unit overlaps another or stands on ground its class may not use: a unit that took a narrower class when the time ran
    /// out still has the way of the wider one, which may have been a neck between two pins there.
    fn amiss(&self, u: &Unit) -> usize {
        let ids = (u.net + 1) as u16; let free = |s: u16| s == FREE || s == ids; let sv = &self.sv[self.vk(u.net)];
        self.clash(u, false) + u.paths.iter().flatten().filter(|&&m| !free(self.st[self.lc(u, m as usize)][m as usize]) && !self.narrow(u.cls, m as usize, ids)).count() + u.vias.iter().filter(|&&k| !free(sv[k as usize])).count()
    }
    /// where a way changes its layer
    fn changes(&self, p: &[u32]) -> Vec<u32> { p.windows(2).filter(|w| w[0] as usize / self.n != w[1] as usize / self.n).map(|w| (w[0] as usize % self.n) as u32).collect() }
    fn bare(&self, u: &Unit) -> Unit { Unit { net: u.net, cls: u.cls, ..Default::default() } }
    /// What is still in conflict when the search has ended: units are taken out until nothing overlaps, the ones with the most overlap
    /// first, and each looks for a way on free ground only. One that finds none stays open and is named with the nets without a way:
    /// a clean board a few connections short is of use, one with overlaps is not.
    /// The more of a net's pins can be joined, the better, also when one of them cannot.
    fn lift(&mut self, us: &mut [Unit], first: &std::collections::HashSet<usize>, threads: usize, until: Instant) {
        let mut out = vec![]; let mut sound: HashMap<usize, Vec<Vec<u32>>> = HashMap::new();
        for stay in [false, true] {
            let mut bad: Vec<(usize, usize)> = (0..us.len()).filter(|&i| !us[i].fixed && us[i].stay == stay).map(|i| (self.amiss(&us[i]), i)).filter(|w| w.0 > 0).collect();
            // the long lines of a pair cross the most others: they went first, and the short single nets kept the only lane wide enough for two
            bad.sort_by_key(|w| (!first.contains(&w.1), self.pairs && us[w.1].mate != usize::MAX, std::cmp::Reverse(w.0), w.1));
            for (_, i) in bad { if self.amiss(&us[i]) == 0 { continue }
                if !us[i].plane { sound.insert(i, self.sound(&us[i])); }
                self.count(&us[i], false); let u = &mut us[i];
                u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); u.sealed = 3; out.push(i) }
        }
        if out.is_empty() { return }
        let all = out.len(); out.sort_by(|&a, &b| us[a].len.total_cmp(&us[b].len)); if self.pairs { out.sort_by_key(|&i| us[i].mate == usize::MAX) } self.hard = true;
        let mut th: Vec<Thr> = (0..threads).map(|_| { let mut t = Thr::new(self); t.most = (LOOK * (0.1 / self.p).powi(2)) as u64; t }).collect(); let mut todo: std::collections::VecDeque<(usize, u8)> = out.into_iter().map(|i| (i, 0)).collect(); let mut laid = 0;
        while !todo.is_empty() && Instant::now() < until {
            // searched side by side, taken one after the other: a way that another has just closed is searched once more
            let now: Vec<(usize, u8)> = todo.drain(..todo.len().min(if self.slug > 0 { threads * 4 } else { threads })).collect(); let me = &*self; let seen = &*us; let fine = &sound;
            // on a large board several for each thread, and the last ones are called off after a quarter of the time: one long search
            // would let all the other threads wait
            let shut = std::sync::Arc::new(AtomicU64::new(u64::MAX)); let born = Instant::now(); for t in th.iter_mut() { t.shut = shut.clone(); t.born = born; t.late = false }
            let one = |t: &mut Thr, i: usize| { t.pops = 0; let u = &seen[i];
                let Some(good) = fine.get(&i).filter(|g| u.terms.len() > 2 && u.cap.is_none() && !g.is_empty()) else { return me.most(t, u) };
                let good = me.sound(&Unit { paths: good.clone(), ..me.bare(u) }); let (kept, rest) = me.rest(u, good);
                me.most(t, &rest).map(|(p, v, l, out)| { let (p, v) = me.with(kept, (p, v)); (p, v, l, out) }) };
            let next = AtomicUsize::new(0); let mut got: Vec<_> = (0..now.len()).map(|_| None).collect();
            { let (next, now, shut, one) = (&next, &now, &shut, &one); let slug = self.slug as u64;
              let all: Vec<Vec<_>> = std::thread::scope(|s| { let h: Vec<_> = th.iter_mut().map(|t| s.spawn(move || { let mut v = vec![]; loop { let k = next.fetch_add(1, Relaxed); if k >= now.len() { if slug > 0 { shut.fetch_min(born.elapsed().as_millis() as u64 * 5 / 4 + slug, Relaxed); } break v }
                  let r = one(t, now[k].0); if !t.late { v.push((k, r)) } } })).collect(); h.into_iter().map(|h| h.join().unwrap()).collect() });
              for (k, r) in all.into_iter().flatten() { got[k] = r } }
            for ((i, tries), r) in now.into_iter().zip(got) { let Some((p, v, l, out)) = r else { continue }; if out > 0 && sound.get(&i).map_or(false, |s| s.len() >= p.len()) { continue } let u = &mut us[i]; u.paths = p; u.vias = v; u.len = l; self.stamp(&mut th[0], u);
                if self.amiss(u) == 0 { sound.remove(&i); if out == 0 { u.sealed = 0; laid += 1 } continue }
                self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); if tries < 3 { todo.push_back((i, tries + 1)) } }
        }
        // of a net that stays open the branches that were never in the way are put back
        let mut left: Vec<usize> = us.iter().enumerate().filter(|(i, u)| u.sealed > 0 && sound.contains_key(i)).map(|w| w.0).collect(); left.sort_by(|&a, &b| us[a].len.total_cmp(&us[b].len));
        for i in left { for p in sound.remove(&i).unwrap() {
            let u = &mut us[i]; let was = (u.paths.clone(), u.vias.clone()); if !u.paths.is_empty() { self.count(u, false) }
            u.vias.extend(self.changes(&p)); u.vias.sort(); u.vias.dedup(); u.paths.push(p); self.stamp(&mut th[0], u); if self.amiss(u) == 0 { continue }
            self.count(u, false); (u.paths, u.vias) = was; if u.paths.is_empty() { u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear() } else { self.stamp(&mut th[0], u) } } }
        self.hard = false; println!("lifted: {all} connections taken out so that nothing overlaps, {laid} of them laid again on free ground, {} left open", all - laid)
    }
    /// Units that were never searched, on free ground only, short ones first. Returns how many were laid; the others stay open.
    fn fresh(&mut self, us: &mut [Unit], mut new: Vec<usize>, threads: usize, until: Instant) -> usize {
        new.sort_by(|&a, &b| us[a].len.total_cmp(&us[b].len)); let hard = std::mem::replace(&mut self.hard, true); let mut laid = 0;
        let mut th: Vec<Thr> = (0..threads).map(|_| { let mut t = Thr::new(self); t.most = (LOOK * (0.1 / self.p).powi(2)) as u64; t }).collect();
        let mut todo: std::collections::VecDeque<(usize, u8)> = new.into_iter().map(|i| (i, 0)).collect();
        while !todo.is_empty() && Instant::now() < until {
            // searched side by side, taken one after the other: a way that another has just closed is searched once more
            let now: Vec<(usize, u8)> = todo.drain(..todo.len().min(threads)).collect(); let (me, seen) = (&*self, &*us);
            let got: Vec<_> = std::thread::scope(|s| { let h: Vec<_> = th.iter_mut().zip(&now).map(|(t, &(i, _))| s.spawn(move || { t.pops = 0; me.route(t, &seen[i]) })).collect(); h.into_iter().map(|h| h.join().unwrap()).collect() });
            for ((i, tries), r) in now.into_iter().zip(got) { let Some((p, v, l)) = r else { continue }; let u = &mut us[i]; u.paths = p; u.vias = v; u.len = l; self.stamp(&mut th[0], u);
                if self.amiss(u) == 0 { u.sealed = 0; laid += 1; continue }
                self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); if tries < 3 { todo.push_back((i, tries + 1)) } }
        }
        self.hard = hard; laid
    }
    /// Pins that hang on a cut off piece of their area, on free ground only, each judged for itself: one that finds a way to the land
    /// that counts takes it, one that finds none keeps the copper it has. No other net is moved, so nothing is lost. Returns those that found none.
    fn rejoin(&mut self, us: &mut [Unit], mut cut: Vec<usize>, threads: usize, until: Instant) -> Vec<usize> {
        cut.sort_by(|&a, &b| us[a].len.total_cmp(&us[b].len).then(a.cmp(&b))); let hard = std::mem::replace(&mut self.hard, true); let mut laid = std::collections::HashSet::new();
        let mut th: Vec<Thr> = (0..threads).map(|_| { let mut t = Thr::new(self); t.most = (LOOK * (0.1 / self.p).powi(2)) as u64; t }).collect();
        let mut todo: std::collections::VecDeque<(usize, u8)> = cut.iter().copied().map(|i| (i, 0)).collect();
        while !todo.is_empty() && Instant::now() < until {
            // searched side by side, taken one after the other: a way that another has just closed is searched once more
            let now: Vec<(usize, u8)> = todo.drain(..todo.len().min(threads * 4)).collect(); let (me, seen, next) = (&*self, &*us, AtomicUsize::new(0));
            let mut got: Vec<_> = (0..now.len()).map(|_| None).collect();
            let all: Vec<Vec<_>> = std::thread::scope(|s| { let h: Vec<_> = th.iter_mut().map(|t| { let (next, now) = (&next, &now); s.spawn(move || { let mut v = vec![]; loop { let k = next.fetch_add(1, Relaxed); if k >= now.len() { break v } t.pops = 0; v.push((k, me.route(t, &seen[now[k].0]))) } }) }).collect(); h.into_iter().map(|h| h.join().unwrap()).collect() });
            for (k, r) in all.into_iter().flatten() { got[k] = r }
            for ((i, tries), r) in now.into_iter().zip(got) { let Some((p, v, l)) = r else { continue }; let old = us[i].clone(); if !old.cells.is_empty() { self.count(&old, false) }
                let u = &mut us[i]; u.paths = p; u.vias = v; u.len = l; u.sealed = 0; u.rows = false; self.stamp(&mut th[0], u);
                if self.amiss(u) == 0 { laid.insert(i); continue }
                self.count(u, false); *u = old; if !u.cells.is_empty() { self.count(u, true) } if tries < 3 { todo.push_back((i, tries + 1)) } }
        }
        self.hard = hard; cut.retain(|i| !laid.contains(i)); cut
    }
    /// The connections that lift() left open, each for itself: it may push others aside, those are laid again at once and may push in
    /// their turn, and what comes out stays only if nothing overlaps and fewer connections are open than before. Judged together, the
    /// gains of a few nets are lost with the losses of the rest. The threads work side by side; a net one of them holds is a wall to the others.
    fn repair(&mut self, us: &mut Vec<Unit>, threads: usize, until: Instant) {
        let open = |us: &[Unit]| (0..us.len()).filter(|&i| us[i].sealed > 0 && !us[i].fixed && !us[i].stay).collect::<Vec<_>>();
        let first = open(us).len(); if first == 0 { return } self.hurry(); self.pres = 30.; let t0 = Instant::now(); let (mut turns, mut tried, mut won) = (0, 0, 0); 
        let all = |e: &Eng, us: &[Unit]| us.iter().map(|u| e.missing(u)).sum::<usize>(); let start = all(self, us); let mut now = start;
        let mut th: Vec<Thr> = (0..threads).map(|k| { let mut t = Thr::new(self); t.who = k as u32 + 1; t.end = Some(until); t }).collect();
        self.vain = if self.trade { atoms(us.len()) } else { vec![] };
        self.kept = [&self.occ, &self.ov, &self.oh].map(|m| m.iter().map(|v| atoms(v.len())).collect());
        let full = self.pres; let (mut idle, mut wide) = (0, 0); let (mut anew, mut squares, mut took) = (false, 0, u64::MAX); let mut was_out = false;
        while Instant::now() < until && idle < IDLE {
            let mut v = open(us); if v.is_empty() { break } if !self.holds.is_empty() { self.draw(|i| us[i].sealed > 0) } v.sort_by(|&a, &b| us[a].len.total_cmp(&us[b].len));
            // a few long searches must not use up the time of many short ones: each turn may look four times as far as the one before,
            // and from the fourth on the more the longer the way is
            let out = self.outs && turns > 0 && !was_out; was_out = out; let far = (LOOK * (0.02 * 4f32.powi(turns.min(TURNS + 1) as i32)).min(if turns > TURNS { 8. } else { 1. }) * (0.1 / self.p).powi(2)) as u64; let far = if out { far.max(60_000) } else { far }; for t in th.iter_mut() { t.most = far; t.near = turns < 3; t.out = out }
            let chain = (CHAIN << turns.min(TURNS)).min(32) << wide; turns += !out as usize; let before = now; let squared = anew && !out;
            // the same try fails the same way: later turns take the nets in another order and let them push for another price
            if turns > TURNS { let sd = self.seed + turns as u32; v.sort_by(|&a, &b| (us[a].len * (1. + jitter(sd, a))).total_cmp(&(us[b].len * (1. + jitter(sd, b))))); self.pres = full * [1., 0.3, 0.1][turns % 3]; }
            // pairs before all others, and with the whole of the steps from the first turn on: their ways are long, and room for two is scarce
            let two: Vec<bool> = us.iter().map(|u| self.pairs && u.mate != usize::MAX).collect(); v.sort_by_key(|&i| !two[i]);
            // traded for one another the open nets wander over the board, and short chains, of which there are many more in the same time, find the gap
            let chain = if self.trade && turns > TURNS { [8, 16, 32][turns / 3 % 3] } else { chain }; let chain = if out { chain.clamp(8, 16) } else { chain };
            let size = ([1.5, 2.5, 4.][squares % 3] / self.p) as i32; if squared { squares += 1; self.pres = full }
            for w in &WHY { w.store(0, Relaxed) }
            let (gain, done) = (AtomicUsize::new(0), AtomicUsize::new(0));
            // a try holds every net it moves, and one that needs a net another thread holds is given up: with 32 threads that move up to 32 nets
            // each that was more than half of all tries. So a thread takes a net whose open pin is well away from where the others are at work
            let seat = |i: usize| { let u = &us[i]; let k = if u.plane || u.paths.is_empty() { u.terms.iter().min_by_key(|t| t.len()).map_or(0, |t| t[0]) } else { self.rest(u, u.paths.clone()).1.terms.iter().min_by_key(|t| t.len()).map_or(0, |t| t[0]) } as usize % self.n; ((k % self.nx) as i64, (k / self.nx) as i64) };
            let seats: Vec<(i64, i64)> = v.iter().map(|&i| seat(i)).collect(); let away = (self.n as f64 / threads.max(1) as f64 / 4.) as i64;
            let work = std::sync::Mutex::new(((0..v.len()).map(|k| (k, 0u8)).collect::<std::collections::VecDeque<_>>(), vec![None::<(i64, i64)>; threads]));
            // when none waits any more the last searches are called off after a quarter of the turn: the next turn has work for all threads
            // laying squares anew takes ten times as long for each net: it gets no more time than the last turn of the other way took
            let shut = std::sync::Arc::new(AtomicU64::new(if squared { took } else { u64::MAX })); let born = Instant::now(); for t in th.iter_mut() { t.shut = shut.clone(); t.born = born }
            { let slots: Vec<Slot> = us.iter_mut().map(std::sync::RwLock::new).collect(); let (e, v, slots, gain, done, shut, seats, work, two) = (&*self, &v, &slots, &gain, &done, &shut, &seats, &work, &two);
              let pick = move |me: usize| { let mut w = work.lock().unwrap(); let (todo, at) = &mut *w; at[me] = None;
                  let far = |k: usize| at.iter().flatten().map(|a| (a.0 - seats[k].0).pow(2) + (a.1 - seats[k].1).pow(2)).min().unwrap_or(i64::MAX);
                  let mut best = (-1, 0); for (j, &(k, _)) in todo.iter().enumerate().take(600) { let d = far(k); if d > best.0 { best = (d, j) } if d >= away { break } }
                  let got = todo.remove(best.1); if let Some((k, _)) = got { at[me] = Some(seats[k]) } got };
              std::thread::scope(|s| for t in th.iter_mut() { s.spawn(move || while Instant::now() < until && (born.elapsed().as_millis() as u64) < shut.load(Relaxed) {
                  // a net that met one another thread was at work on is tried again when all have had their turn
                  let Some((k, met)) = pick(t.who as usize - 1) else { if e.slug > 0 { shut.fetch_min(born.elapsed().as_millis() as u64 * 5 / 4 + e.slug as u64, Relaxed); } break };
                  // one pin more at a time, for as long as it goes
                  if two[v[k]] { (t.most, t.near) = (far.max((LOOK * (0.1 / e.p).powi(2)) as u64), false) } else { (t.most, t.near) = (far, turns <= 3) }
                  for n in 0.. { t.pops = 0; t.late = false; t.from = turns + n; let more = if squared { e.renew(t, slots, v[k], size) } else { e.push(t, slots, v[k], chain) }; done.fetch_add(1, Relaxed); if !more { if t.met && met < 3 { work.lock().unwrap().0.push_back((k, met + 1)) } break }
                      gain.fetch_add(1, Relaxed); if Instant::now() >= until || slots[v[k]].try_read().map_or(true, |u| u.sealed == 0) { break } } }); }) }
            // no thread at work: should two nets lie on each other all the same, one is taken out and counts as open, and no overlap is left behind
            for i in 0..us.len() { if us[i].fixed || us[i].stay || us[i].plane || us[i].paths.is_empty() || self.amiss(&us[i]) == 0 { continue } WHY[6].fetch_add(1, Relaxed);
                let u = &mut us[i]; let good = self.sound(u); self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.vias.clear();
                for k in &good { let c = self.changes(k); u.vias.extend(c) } u.vias.sort(); u.vias.dedup(); u.paths = good; u.sealed = u.sealed.max(3); if !u.paths.is_empty() { self.stamp(&mut th[0], u) } }
            if self.outs { for i in 0..us.len() { if us[i].sealed == 0 && self.signal(&us[i]) && us[i].paths.iter().any(|p| self.changes(p).windows(2).any(|w| w[0] == w[1])) { self.tidy(&mut th[0], &mut us[i]) } } }
            if out { println!("repair {turns}: ways out: {} tries, {} pins opened, {} connections open, {:.0} s", done.load(Relaxed), gain.load(Relaxed), all(self, us), t0.elapsed().as_secs_f32()); continue }
            if !anew { took = born.elapsed().as_millis() as u64 }
            now = all(self, us); won += gain.load(Relaxed); tried += done.load(Relaxed); let t = t0.elapsed().as_secs_f32();
            { let how = if squared { format!("all copper within {:.1} mm laid anew", size as f32 * self.p) } else { format!("up to {chain} moved") }; println!("repair {turns}: {} nets tried with {how} for each, {} better, {now} connections open, {t:.0} s", done.load(Relaxed), gain.load(Relaxed)) }
            { let w: Vec<usize> = WHY.iter().map(|w| w.load(Relaxed)).collect(); println!("repair {turns}: given up: {} without a way, {} not found within the steps of this turn, {} at the time limit, {} lost more than they gained, {} would move too many, {} met a net in work, {} no better at the end; {} nets lay on each other", w[0], w[7], w[1], w[2], w[3], w[4], w[5], w[6]); if self.trade { println!("repair {turns}: {} open nets traded for others that were tried less often", w[8]) } }
            // one way of doing it gains hardly anything any more: the other one's turn
            if turns >= TURNS && now * 100 >= before * 99 { anew = !anew }
            idle = if turns > TURNS && now * 1000 >= before * 997 && WHY[8].load(Relaxed) * 100 < now { idle + 1 } else { 0 };
            // where the board is full a way moves more nets than that: while there is time left it may move twice as many, and then twice again
            if idle == IDLE && wide < WIDER { wide += 1; idle = 0 }
        }
        if self.outs { for i in 0..us.len() { if self.signal(&us[i]) && us[i].paths.iter().any(|p| self.way_out(p)) { self.tidy(&mut th[0], &mut us[i]) } } now = all(self, us) }
        self.pres = full; self.kept = Default::default();
        if now > 0 && Instant::now() >= until { CUT.fetch_or(2, Relaxed); }
        println!("repair: {first} nets with {start} open connections, {} with {now} after {turns} turns ({won} of {tried} tries kept), {:.0} s", open(us).len(), t0.elapsed().as_secs_f32());
    }
    /// A way that ends in a via and leads nowhere yet: the last node once more on every other layer, so that any of them can be reached from it.
    /// A pin shut in by tracks needs others to move at its own end, on the way and at the far end: all in one try that is too many, and nothing
    /// of it was kept. Its way out alone moves few, and is kept for the next try though it joins nothing yet. What still leads nowhere at the
    /// end of the repair is taken out again, see tidy().
    fn way_out(&self, p: &[u32]) -> bool { p.len() >= self.nl && self.nl > 1 && { let k = p[p.len() - 1] as usize % self.n; p[p.len() - self.nl..].iter().all(|&m| m as usize % self.n == k) } }
    /// The cheapest way from end `j` of the unit to a place for a via, past other nets if need be
    fn open_up(&self, t: &mut Thr, u: &Unit, j: usize) -> Option<Vec<u32>> {
        let w = Unit { terms: vec![u.terms[j].clone()], plane: true, any: true, ..u.clone() }; let (mut p, _, _) = self.search(t, &w, 1., false)?; let mut p = p.pop()?;
        let last = *p.last()? as usize; for l in 0..self.nl { if l != last / self.n { p.push((l * self.n + last % self.n) as u32) } } Some(p)
    }
    fn signal(&self, u: &Unit) -> bool { !u.fixed && !u.stay && !u.plane && !u.track_only && u.mate == usize::MAX && (u.limb || self.asks.get(u.net).map_or(true, |a| a.1 < 2)) }
    /// Has it copper that joins no pins?  What lies in a pad of its own is no loose end.
    fn loose(&self, u: &Unit) -> bool { let pad: HashMap<u32, usize> = u.terms.iter().enumerate().flat_map(|(i, t)| t.iter().map(move |&m| (m, i))).collect();
        let n = |v: &[Vec<u32>]| v.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] != w[1] && (pad.get(&w[0]).is_none() || pad.get(&w[0]) != pad.get(&w[1]))).map(edge).collect::<std::collections::HashSet<_>>().len(); !u.paths.is_empty() && n(&branches(&u.terms, &u.paths)) < n(&u.paths) }
    /// Only what joins pins stays, and a change of layer goes straight from the one to the other
    fn tidy(&self, t: &mut Thr, u: &mut Unit) {
        let mut v = branches(&u.terms, &u.paths); let mut seen: HashMap<u32, usize> = HashMap::new(); for &m in v.iter().flatten().chain(u.terms.iter().flatten()) { *seen.entry(m).or_default() += 1 }
        for p in &mut v { let k = |m: u32| m as usize % self.n; let q: Vec<u32> = (0..p.len()).filter(|&i| i == 0 || i + 1 == p.len() || k(p[i - 1]) != k(p[i]) || k(p[i + 1]) != k(p[i]) || seen[&p[i]] > 1).map(|i| p[i]).collect(); *p = q; p.dedup() }
        self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.vias = v.iter().flat_map(|k| self.changes(k)).collect(); u.vias.sort(); u.vias.dedup(); u.paths = v; if !u.paths.is_empty() { self.stamp(t, u) }
    }
    /// One open net of repair(), which may move up to `chain` nets: true if it leaves fewer connections open, else everything is as it was.
    fn push(&self, t: &mut Thr, slots: &[Slot], first: usize, chain: usize) -> bool {
        let take = |i: usize| (0..200).find_map(|_| slots[i].try_write().ok().or_else(|| { std::hint::spin_loop(); None })); let whole = t.rows > 0;      // a supply for its width and its vias, see whole()
        let clear = |u: &mut Unit| { u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear() };
        // a line of a pair weighs more than one single net: it may cost one, and is not given up for one
        let short = |u: &Unit| if whole && u.twin { if u.sealed > 0 { TWIN } else { 0 } } else if whole { self.missing(u) * 100 + self.lack(u) } else { self.missing(u) * if self.pairs && u.mate != usize::MAX { PAIR } else { 1 } };
        t.met = false; let Some(g) = take(first) else { t.met = true; return false }; let was = Unit::clone(&g); let outs = |u: &Unit| u.paths.iter().filter(|p| self.way_out(p)).count();
        if t.out && (was.cap.is_some() || !self.signal(&was)) { return false }
        self.keep(&was, t.who, true); let mut held = vec![(first, g, was, 0u8)]; let mut gate = u32::MAX;      // the pin that is to be opened
        let mut todo = std::collections::VecDeque::from([0usize]); let mut steps = 0; let mut fine = true;
        while let Some(h) = todo.pop_front() { steps += 1; let before: usize = held.iter().map(|x| short(&x.2)).sum();
            let (_, u, was, tries) = &mut held[h]; let lacked = self.missing(was); *tries += 1; let pushes = h == 0 && *tries == 1 || steps <= chain && *tries < 3; t.short = false;
            let good = if u.plane || whole && t.rows < 3 && h == 0 && *tries == 1 { vec![] } else { self.sound(u) }; self.count(u, false); clear(u); if whole && h == 0 { u.cls = t.full }
            let (kept, rest) = if good.is_empty() { (good, Unit::clone(u)) } else { self.rest(u, good) };
            let ways = |r: Option<(Vec<Vec<u32>>, Vec<u32>, f32, usize)>, kept: &Vec<Vec<u32>>| r.map(|(p, v, l, out)| { let (p, v) = self.with(kept.clone(), (p, v)); (p, v, l, out) });
            // a net that has many pins open is helped by one of them: all at once they push so many others that nothing of it is kept. And a
            // net that was moved needs no more pins joined than it had
            let mut opened = None; let mut kept = kept; let mut rest = rest;
            if t.out && h == 0 { if gate == u32::MAX { let ok = self.reachable(&rest); let shut: Vec<usize> = (0..rest.terms.len()).filter(|j| !ok.contains(j)).collect(); if !shut.is_empty() { gate = rest.terms[shut[t.from % shut.len()]][0] } }
                let at = |r: &Unit| r.terms.iter().position(|e| e.contains(&gate)); if let Some(j) = at(&rest) {
                    // a way out it had that others have shut since makes room for the new one
                    let own: std::collections::HashSet<u32> = rest.terms[j].iter().copied().collect(); if kept.iter().any(|p| self.way_out(p) && own.contains(&p[0])) { let k = kept.into_iter().filter(|p| !(self.way_out(p) && own.contains(&p[0]))).collect(); (kept, rest) = self.rest(u, k) }
                    opened = at(&rest).and_then(|j| self.open_up(t, &rest, j)) } }
            let (kept, rest) = (kept, rest);
            let ends = rest.terms.len().max(1) - 1; let spare = if u.plane { 0 } else { lacked.saturating_sub((h == 0) as usize).min(ends) }; let due = ends - spare;
            // free ground first; the net it is all about has none, or lift() had found it
            let mut r = None; if whole && t.rows == 3 && h == 0 && *tries == 1 && rest.terms.len() < 2 { let v = kept.iter().flat_map(|k| self.changes(k)).collect(); r = Some((kept.clone(), v, was.len, 0)) } else if t.out && h == 0 { r = opened.take().map(|p| { let v = self.changes(&p); let (p, v) = self.with(kept.clone(), (vec![p], v)); (p, v, was.len, ends) }) } else if h > 0 || *tries > 1 { t.hard = true; r = ways(self.most(t, &rest), &kept); t.hard = false }
            if pushes && !(t.out && h == 0) && !t.late && r.as_ref().map_or(true, |x| x.3 > spare) { // one pin without a way must not keep the others apart: as many as can be are joined
                t.part = !rest.plane && !rest.twin && rest.cap.is_none() && rest.terms.len() > 2; t.missed = 0; let mut rest = rest; if t.part { t.only = due.max(1); let k = (t.from + *tries as usize) % rest.terms.len(); rest.terms.swap(0, k) }
                let got = self.route(t, &rest); t.part = false; t.only = usize::MAX; let out = if rest.plane { 0 } else { t.missed };
                if let Some((p, v, l)) = got.filter(|x| out == 0 || !x.0.is_empty()) { if r.as_ref().map_or(true, |x| x.3 > out) { r = ways(Some((p, v, l, out)), &kept) } } }
            if t.late { fine = gave_up(1); break } if t.out && h == 0 && r.is_none() { fine = false }
            match r { Some((p, v, l, out)) => { u.paths = p; u.vias = v; u.len = l; u.rows = false; u.sealed = if out == 0 { 0 } else { u.sealed.max(1) } } None => { u.paths = kept.clone(); for k in &kept { let c = self.changes(k); u.vias.extend(c) } u.vias.sort(); u.vias.dedup(); u.sealed = u.sealed.max(3) } }
            if whole { self.add_rows(u, t.rows == 2) } if !u.paths.is_empty() { self.stamp(t, u) }
            let lost: usize = held.iter().map(|x| short(&x.1)).sum(); if !fine { break } if !t.out && h == 0 && steps == 1 && short(&held[0].1) >= short(&held[0].2) { fine = gave_up(if t.short { 7 } else { 0 }); break }
            if lost >= before + if whole { 300 } else { 3 } { fine = gave_up(2); break }
            let u = &held[h].1; if u.paths.is_empty() || self.clash(u, true) == 0 { continue }
            // whom it lies on: those are laid again after it
            let bin = |m: u32| { let k = m as usize % self.n; k / self.nx / 24 * (self.nx / 24 + 1) + k % self.nx / 24 }; let mut hot = vec![false; (self.nx / 24 + 1) * (self.ny / 24 + 1)];
            for &m in u.paths.iter().flatten().chain(&u.vias) { let b = bin(m) as isize; let w = (self.nx / 24 + 1) as isize; for d in [-w - 1, -w, -w + 1, -1, 0, 1, w - 1, w, w + 1] { if let Some(x) = hot.get_mut((b + d) as usize) { *x = true } } }
            let touches = |u: &Unit| !u.fixed && !u.stay && u.paths.iter().flatten().chain(&u.vias).any(|&m| hot[bin(m)]) && self.clash(u, false) > 0;
            for k in 0..held.len() { if k != h && touches(&held[k].1) && !todo.contains(&k) { todo.push_back(k) } }
            let more: Vec<usize> = (0..slots.len()).filter(|&i| slots[i].try_read().map_or(false, |u| touches(&u))).collect();
            // the one it lies on is being moved by another thread: a try for later
            if whole && more.is_empty() && todo.is_empty() { t.met = true; fine = gave_up(4); break }
            if held.len() + more.len() > chain || steps > 3 * chain { fine = gave_up(3); break }
            for i in more { let Some(g) = take(i) else { t.met = true; fine = gave_up(4); break }; let was = Unit::clone(&g); self.keep(&was, t.who, true); todo.push_back(held.len()); held.push((i, g, was, 0)) } if !fine { break }
        }
        let before: usize = held.iter().map(|x| short(&x.2)).sum(); let lost: usize = held.iter().map(|x| short(&x.1)).sum();
        if t.out { let open = |u: &Unit| { let r = self.rest(u, u.paths.clone()).1; let ok = self.reachable(&r); r.terms.iter().position(|e| e.contains(&gate)).map_or(false, |j| ok.contains(&j)) };
            let held_on = |now: bool| held.iter().skip(1).map(|x| outs(if now { &x.1 } else { &x.2 })).sum::<usize>();
            if fine && lost <= before && held_on(true) >= held_on(false) && open(&held[0].1) && held.iter().all(|x| self.settled(&x.1, t.who)) { for x in &held { self.keep(&x.2, t.who, false) } return true } fine = false }
        // as many open as before, but shorter ones: those find a way sooner. The sum of the open ways only falls, so no swap comes back
        let way = |u: &Unit| self.missing(u) as f32 * self.span(u); let (old, new): (f32, f32) = (held.iter().map(|x| way(&x.2)).sum(), held.iter().map(|x| way(&x.1)).sum());
        // or as many open, but others: nets that were tried in vain less often. The one that never finds a way gets one at last, and the open one
        // moves on to where there may be room. Every try in vain counts, so the same two nets do not change places for ever
        let load = |now: bool| held.iter().map(|x| self.missing(if now { &x.1 } else { &x.2 }) * (1 + self.vain[x.0].load(Relaxed) as usize)).sum::<usize>();
        let swap = self.trade && !whole && fine && lost == before && load(true) < load(false);
        if fine && (lost < before || swap || lost == before && !self.trade && !whole && new < old * 0.8) && held.iter().all(|x| self.settled(&x.1, t.who)) { for x in &held { self.keep(&x.2, t.who, false) } if swap { WHY[8].fetch_add(1, Relaxed); } return lost < before }
        if self.trade && !t.out && !t.met { self.vain[first].fetch_add(1, Relaxed); }
        if fine { gave_up(5); }
        for (_, u, was, _) in &mut held { self.count(u, false); ***u = was.clone(); self.count(u, true) }
        // their ground was held for them: copper that another thread has on it for the moment is not settled and goes away again
        std::sync::atomic::fence(std::sync::atomic::Ordering::SeqCst); for x in &held { self.keep(&x.2, t.who, false) }
        false
    }
    /// One open net of repair(), when moving one net after the other gains no more: all copper of `size` nodes round one of its open pins is
    /// taken out and laid anew together, with an overlap cheap at first and dearer every round, as the search does it with the whole board.
    /// What lies outside stays. True if fewer connections are open, else everything is as it was.
    fn renew(&self, t: &mut Thr, slots: &[Slot], first: usize, size: i32) -> bool {
        const ROUNDS: usize = 14; const MANY: usize = 160;
        let take = |i: usize| (0..200).find_map(|_| slots[i].try_write().ok().or_else(|| { std::hint::spin_loop(); None }));
        t.met = false; let Some(g) = take(first) else { t.met = true; return false }; let was = Unit::clone(&g); if was.plane { return false }
        let mut ends = self.rest(&was, was.paths.clone()).1.terms; if ends.len() < 2 { return false }
        ends.sort_by_key(|e| e.len()); let at = ends[t.from % (ends.len() - 1)][0] as usize % self.n; let (x, y) = ((at % self.nx) as i32, (at / self.nx) as i32);
        let inside = |m: u32, r: i32| { let k = m as usize % self.n; ((k % self.nx) as i32 - x).abs() <= r && ((k / self.nx) as i32 - y).abs() <= r };
        let mut size = size; let mut who: Vec<usize>;
        loop { who = (0..slots.len()).filter(|&i| i != first && slots[i].try_read().map_or(false, |u| !u.fixed && !u.stay && !u.plane && u.mate == usize::MAX && u.paths.iter().flatten().any(|&m| inside(m, size)))).collect();
            if who.len() < MANY || size < 4 { break } size = size * 3 / 4 }
        let wide = size + size / 2 + 4; let win = [(x - wide).max(0), (y - wide).max(0), (x + wide).min(self.nx as i32 - 1), (y + wide).min(self.ny as i32 - 1)];
        // a net and what of it stays: its ways outside the square
        self.keep(&was, t.who, true); let mut held = vec![(first, g, was)]; let mut stays: Vec<Vec<Vec<u32>>> = vec![];
        for i in who { if let Some(g) = take(i) { let was = Unit::clone(&g); self.keep(&was, t.who, true); held.push((i, g, was)) } }
        for h in &held { stays.push(h.1.paths.iter().flat_map(|p| p.split(|&m| inside(m, size)).filter(|q| q.len() > 1).map(|q| q.to_vec()).collect::<Vec<_>>()).collect()) }
        let set = |u: &mut Unit, paths: Vec<Vec<u32>>| { u.vias = paths.iter().flat_map(|k| self.changes(k)).collect(); u.vias.sort(); u.vias.dedup(); u.paths = paths; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.rows = false;
            u.sealed = if split(&u.terms, &u.paths) == 1 { 0 } else { u.sealed.max(1) } };
        for (h, (_, u, _)) in held.iter_mut().enumerate() { self.count(u, false); let (kept, _) = self.rest(u, stays[h].clone()); stays[h] = kept.clone(); set(u, kept); if !u.paths.is_empty() { self.stamp(t, u) } }
        let mut todo: Vec<usize> = (0..held.len()).collect(); let mut fine = true;
        'rounds: for round in 0..ROUNDS { t.price = Some((0.7 * 1.5f32.powi(round as i32)).min(60.));
            for &h in &todo { let (_, u, was) = &mut held[h]; self.count(u, false); let (kept, rest) = self.rest(u, stays[h].clone()); let ends = rest.terms.len() - 1;
                let due = ends - self.missing(was).saturating_sub((h == 0) as usize).min(ends); let mut paths = kept;
                if due > 0 { let mut rest = rest; t.part = rest.cap.is_none() && rest.terms.len() > 2; t.missed = 0; t.only = due; let k = (t.from + round) % rest.terms.len(); rest.terms.swap(0, k);
                    t.win = Some(win); t.free = h == 0; let r = self.route(t, &rest); t.part = false; t.only = usize::MAX; t.win = None; t.free = false; if let Some((p, _, _)) = r { paths.extend(p) } }
                set(u, paths); if !u.paths.is_empty() { self.stamp(t, u) } if t.late { fine = gave_up(1); break 'rounds } }
            todo = (0..held.len()).filter(|&h| !held[h].1.paths.is_empty() && self.clash(&held[h].1, true) > 0).collect(); if todo.is_empty() { break } }
        t.price = None;
        // what still lies on another is taken out, the worst first, and looks for free ground; only ways that lead from pin to pin stay
        if fine {
            while let Some((_, h)) = (0..held.len()).filter(|&h| !held[h].1.paths.is_empty()).map(|h| (self.amiss(&held[h].1), h)).filter(|x| x.0 > 0).max() { let u = &mut held[h].1; let good = self.sound(u); self.count(u, false); set(u, good); if !u.paths.is_empty() { self.stamp(t, u) } }
            let mut open: Vec<usize> = (0..held.len()).filter(|&h| held[h].1.sealed > 0).collect(); open.sort_by_key(|&h| (self.missing(&held[h].1) <= self.missing(&held[h].2).saturating_sub((h == 0) as usize), h));
            for h in open { let u = &mut held[h].1; let (kept, rest) = self.rest(u, u.paths.clone()); if rest.terms.len() < 2 { continue } t.hard = true; let r = self.most(t, &rest); t.hard = false;
                if let Some((p, _, _, _)) = r { self.count(u, false); let mut paths = kept; paths.extend(p); set(u, paths); self.stamp(t, u) } }
            for (_, u, _) in &mut held { self.count(u, false); let mut good = branches(&u.terms, &u.paths); if self.outs && u.sealed > 0 { good.extend(u.paths.iter().filter(|p| self.way_out(p) && u.terms.iter().any(|e| e.contains(&p[0]))).cloned()) } set(u, good); if !u.paths.is_empty() { self.stamp(t, u) } } }
        let before: usize = held.iter().map(|x| self.missing(&x.2)).sum(); let lost: usize = held.iter().map(|x| self.missing(&x.1)).sum();
        // another way with as many open is kept as well: the ground lies differently for the next one
        if fine && lost <= before && held.iter().all(|x| self.settled(&x.1, t.who)) { for x in &held { self.keep(&x.2, t.who, false) } return lost < before }
        if fine { gave_up(5); }
        for (_, u, was) in &mut held { self.count(u, false); ***u = was.clone(); self.count(u, true) }
        std::sync::atomic::fence(std::sync::atomic::Ordering::SeqCst); for x in &held { self.keep(&x.2, t.who, false) }
        false
    }
    /// A track shuts the ground beside it for vias six times as wide as it is itself, on every layer it is on: a board with an eighth of
    /// its layers filled can have hardly a place left where a via still goes through all of them, and a pin that finds none is shut in.
    /// So before anything is laid every pin of a net that has to change layer gets a via place it can reach, no two in each other's way,
    /// those with the least choice first. The others pay for lying there, also in the repair; they may, so nothing is shut by it.
    fn places(&mut self, us: &[Unit]) -> (usize, usize) {
        let far = (REACH / self.p) as i32; let (nx, ny, n) = (self.nx as i32, self.ny as i32, self.n);
        let side = |t: &[u32]| t.iter().fold(0u32, |b, &m| b | 1 << (m as usize / n));
        let mut pins: Vec<(usize, usize, usize)> = vec![];
        for (i, u) in us.iter().enumerate() { if u.plane || u.fixed || u.track_only || u.warm == 1 || u.terms.len() < 2 || u.cap == Some(0) { continue }
            for (j, t) in u.terms.iter().enumerate() { if t.is_empty() || side(t).count_ones() != 1 { continue }
                // two pins that face each other on one layer are joined there
                let c = |t: &[u32]| { let k = t[t.len() / 2] as usize % n; ((k % self.nx) as f32, (k / self.nx) as f32) }; let a = c(t);
                if u.terms.iter().enumerate().any(|(h, o)| h != j && !o.is_empty() && side(o) & side(t) > 0 && { let b = c(o); (a.0 - b.0).hypot(a.1 - b.1) * self.p < REACH }) && u.terms.len() == 2 { continue }
                pins.push((0, i, j)) } }
        let mut seen: HashMap<u32, u32> = HashMap::new(); let mut book = Places { on: vec![0; self.nl * n], at: vec![0; n], held: vec![], by: HashMap::new(), tile: HashMap::new(), nx: self.nx, step: (1. / self.p) as usize };
        // the places a pin can reach on its own layer, the nearest first: up to `most` of them, each with the way there. With `all` also
        // those that others hold. Where holes are filled and capped the nearest one is the pin's own pad: it takes the least ground
        let mut look = |e: &Eng, i: usize, j: usize, book: &Places, all: bool, most: usize| -> Vec<(usize, Vec<u32>)> {
            let u = &us[i]; let id = (u.net + 1) as u16; let vk = e.vk(u.net); let l = u.terms[j][0] as usize / n; seen.clear(); let mut out = vec![];
            let mut now: Vec<u32> = u.terms[j].clone(); for &m in &now { seen.insert(m, m); }
            for _ in 0..=far { let mut next = vec![];
                for &m in &now { let k = m as usize % n; let s = e.sv[vk][k];
                    if (s == FREE || s == id) && (0..e.nl).all(|g| u.lay != 0 && u.lay >> g & 1 == 0 || { let s = e.st[u.cls][g * n + k]; s == FREE || s == id }) && (all || book.free(id, None, k as u32)) {
                        let mut way = vec![m]; let mut q = m; while seen[&q] != q { q = seen[&q]; way.push(q) } out.push((k, way)); if out.len() >= most { return out } }
                    let (x, y) = ((k % e.nx) as i32, (k / e.nx) as i32);
                    for d in 0..8 { let (a, b) = (x + DX[d], y + DY[d]); if a < 0 || b < 0 || a >= nx || b >= ny { continue } let w = (l * n + (b * nx + a) as usize) as u32; let s = e.st[u.cls][w as usize];
                        if s != FREE && s != id && !e.narrow(u.cls, w as usize, id) || seen.contains_key(&w) || !all && !book.free(id, Some(w), 0) { continue } seen.insert(w, m); next.push(w) } }
                if next.is_empty() { break } now = next }
            out };
        for p in pins.iter_mut() { p.0 = look(self, p.1, p.2, &book, true, 200).len() }
        pins.sort();
        let make = |e: &Eng, i: usize, j: usize, k: usize, way: &[u32]| { let u = &us[i]; let vk = e.vk(u.net); let mut h = Hold { unit: i, id: (u.net + 1) as u16, pin: j, via: k, at: vec![], near: vec![] };
            let round = |k: usize, d: &[(i32, i32)], f: &mut dyn FnMut(usize)| { let (x, y) = ((k % e.nx) as i32, (k / e.nx) as i32); for &(a, b) in d { let (a, b) = (x + a, y + b); if a >= 0 && b >= 0 && a < nx && b < ny { f((b * nx + a) as usize) } } };
            for l in 0..e.nl { round(k, &e.dtv[e.lg[l]][vk][e.thin], &mut |q| h.at.push((l * n + q) as u32)) }
            for &m in way { let l = m as usize / n; round(m as usize % n, &e.dt[e.lg[l]][e.lc(u, m as usize)][e.thin], &mut |q| h.at.push((l * n + q) as u32)); round(m as usize % n, &e.dtv[e.lg[l]][vk][u.cls], &mut |q| h.near.push(q as u32)) }
            round(k, &e.dvv[vk][vk], &mut |q| h.near.push(q as u32));
            h.at.sort(); h.at.dedup(); h.near.sort(); h.near.dedup(); h };
        let mut left = vec![];
        for &(_, i, j) in &pins { match look(self, i, j, &book, false, 1).pop() { Some((k, way)) => { book.add(make(self, i, j, k, &way)); } None => left.push((i, j)) } }
        // the first come took the nearest place, which can be the only one another pin has: it goes on to its next one, if all find one
        let (first, t0) = (left.len(), Instant::now());
        for _ in 0..4 { let was = left.len(); let mut still = vec![];
            for (i, j) in left { if t0.elapsed().as_secs() > 20 { still.push((i, j)); continue }
                let mut c: Vec<(usize, usize, Vec<u32>, Vec<usize>)> = look(self, i, j, &book, true, 80).into_iter().enumerate().map(|(a, (k, way))| { let b = book.across(us[i].net + 1, k, &way); (a, k, way, b) }).filter(|c| c.3.len() < 4).collect();
                c.sort_by_key(|c| (c.3.len(), c.0)); let mut done = false;
                for (_, k, way, b) in c.into_iter().take(16) { let old: Vec<Hold> = b.iter().map(|&h| book.drop(h)).collect(); let me = book.add(make(self, i, j, k, &way)); let mut new = vec![me];
                    for h in &old { let Some((k, way)) = look(self, h.unit, h.pin, &book, false, 1).pop() else { break }; new.push(book.add(make(self, h.unit, h.pin, k, &way))) }
                    if new.len() == old.len() + 1 { done = true; break }
                    for h in new { book.drop(h); } for (h, &i) in old.into_iter().zip(&b) { book.put(i, h) } }
                if !done { still.push((i, j)) } }
            left = still; if left.len() == was || left.is_empty() { break } }
        if first > left.len() { println!("via places: {} pins got one after others had moved on to their next", first - left.len()) }
        self.holds = book.held.into_iter().flatten().collect(); self.draw(|_| true); (self.holds.len(), left.len())
    }
    /// Draws the places still kept; the others are free again.
    fn draw(&mut self, still: impl Fn(usize) -> bool) {
        if self.guard == 0. { self.holds.retain(|h| still(h.unit)) } self.spot = if !self.holds.iter().any(|h| still(h.unit)) { vec![] } else { vec![FREE; (self.nl + 1) * self.n] };
        for h in self.holds.iter().filter(|h| still(h.unit)) { for &m in &h.at { Self::put(&mut self.spot[m as usize], h.id) } for &k in &h.near { Self::put(&mut self.spot[self.nl * self.n + k as usize], h.id) } }
    }
    /// A pin that its own pads, areas and fixed tracks wall in finds no way whatever the others do, but the search only knows after it has
    /// seen the whole board, for each such pin, round after round. They are found once, by a look around each pin, before anything is laid:
    /// the other pins of the net are joined without it. -> the pins left out
    fn walled(&self, us: &mut [Unit]) -> usize {
        let mut gone = 0;
        for u in us.iter_mut().filter(|u| !u.plane && !u.fixed && !u.stay && u.warm == 0 && u.mate == usize::MAX && u.terms.len() > 1) {
            let mut thin = Unit { terms: u.terms.clone(), track_only: u.track_only, ..self.bare(u) }; while let Some(b) = self.down(thin.cls, u.net) { if u.alt.is_none() { break } thin.cls = b }
            let ends = self.reachable(&thin); if ends.len() == u.terms.len() { continue } gone += u.terms.len() - ends.len();
            if ends.len() < 2 { u.sealed = 3; u.stay = true; continue }
            let (mut on, mut off) = (vec![], vec![]); for (i, t) in std::mem::take(&mut u.terms).into_iter().enumerate() { if ends.contains(&i) { on.push(t) } else { off.push(t) } } u.terms = on; u.shut = off
        }
        gone
    }
    // all units at once: copper may overlap at first, overlap gets dearer until none is left
    fn negotiate(&mut self, us: &mut Vec<Unit>, threads: usize, iters: usize, steps: u64, until: Instant, tag: &str, again: Option<Vec<usize>>) -> usize {
        let ready = Instant::now();
        let mut order: Vec<usize> = (0..us.len()).filter(|&i| !us[i].fixed && !us[i].stay).collect(); let seed = self.seed; let key = |i: usize| us[i].len * (1. + 0.3 * jitter(seed, i)); order.sort_by(|&a, &b| key(a).partial_cmp(&key(b)).unwrap());
        let mut th: Vec<Thr> = (0..threads).map(|_| { let mut t = Thr::new(self); t.lax = true; t }).collect(); let on = again.is_some(); match again { Some(v) => { for &i in &v { us[i].shove = true } order = v; self.pres = if self.calm > 0 { 30. } else { 2. } } None => for u in us.iter_mut() { if u.fixed || u.warm == 1 { self.stamp(&mut th[0], u) } } }
        let mut squares = if self.coarse && !on { let mut c = Coarse::new(self, us.len()); c.plan(self, us); Some(c) } else { None };
        let mut left = usize::MAX; let mut best = usize::MAX; let mut since = 0; let mut spent = 0u64; let t0 = Instant::now(); let mut kept: Option<(usize, Vec<Unit>)> = None; let mut good: Option<(usize, Vec<Unit>)> = None; let (mut low, mut rest) = (usize::MAX, 0); let mut starts = 0u32; let mut said = 0f32; let mut gains: Vec<(f32, usize, usize)> = vec![]; let aim = self.ahead; let took: Vec<AtomicU32> = (0..us.len()).map(|_| AtomicU32::new(0)).collect(); let mut cut = 0;
        // Aimed too hard, a net crosses the others where a way round was free: on a board with half its copper still empty the search ended
        // with as many jams as the hard aim had made, and took no less time
        if self.coarse && !on && self.close > 0. { self.ahead = self.ahead.min(self.close) }
        if self.bus < 1. {
            self.hug = self.bus;
            self.lanes = (0..self.nl*self.n).map(|_|Default::default()).collect();
            for u in us.iter() { self.guide(u, true) }
        }
        // the maps of all threads take many seconds to set up on a large board: a short share of the time is for the work, not for them
        let until = if on { until + ready.elapsed() } else { until };
        // what stands is the first best: a repair that makes it no better changes nothing
        if on && self.calm > 0 { best = us.iter().filter(|u| u.sealed > 0).count(); good = Some((best, us.clone())) }
        for it in 0..iters { self.rounds += 1; let until = self.turn.filter(|_| !on).map_or(until, |t| until.min(t));
            // a pin that lies clean needs its place no more: only the others keep theirs
            if self.guard > 0. && it > 0 && !self.holds.is_empty() { let need: Vec<bool> = us.iter().map(|u| u.sealed > 0 || u.paths.is_empty() || self.clash(u, false) > 0).collect(); self.draw(|i| need[i]) }
            if it > 0 && !on { let mut twin = vec![]; for i in 0..us.len() { let m = us[i].mate; if m == usize::MAX || us[i].fixed || (it > 1 && !order.contains(&i)) || (it == 1 && m > i) { continue } if it == 1 { us[i].shove = true; if !order.contains(&i) { order.push(i) } } twin.push((i, m)) }
                for (i, m) in twin { us[i].pull = self.pair_lane(&us[m], us[i].want); us[i].room = if self.near > 0. && !us[m].paths.is_empty() { self.beside(&us[i], &us[m]) } else { vec![] } } }
            // A net of many pins, or one that finds no way, can take longer than all the others of a round together: with one thread at work
            // and the rest idle a round lasts minutes. The slow ones go first, and once no unit waits any more the round is called off
            // after a quarter of its time: what is not found by then keeps its old way for this round.
            let slug = self.slug; let calm = slug > 0 && (it > 0 || on); let shut = std::sync::Arc::new(AtomicU64::new(u64::MAX)); let born = Instant::now(); for t in th.iter_mut() { t.shut = shut.clone(); t.born = born }
            if calm { order.sort_by_key(|&i| std::cmp::Reverse(match took[i].load(Relaxed) { t if t >= slug => t, _ => 0 })) }
            let next = AtomicUsize::new(0); let done = AtomicUsize::new(0); let pops = AtomicU64::new(0); let late = AtomicUsize::new(0);
            { let slots: Vec<std::sync::Mutex<&mut Unit>> = us.iter_mut().map(std::sync::Mutex::new).collect(); let e: &Eng = self; let (order, next, slots, done, pops, took, shut, late) = (&order, &next, &slots, &done, &pops, &took, &shut, &late);
              // few units left: fewer threads, since units laid at the same moment do not see each other and swap places for ever
              let busy = (order.len() / 8).clamp(1, th.len());
              std::thread::scope(|s| { for t in th.iter_mut().take(busy) { s.spawn(move || { t.pops = 0; t.late = false; t.end = if it > 0 || on { Some(until) } else { None }; loop { let i = next.fetch_add(1, Relaxed); if i >= order.len() { if calm { shut.fetch_min(born.elapsed().as_millis() as u64 * 5 / 4 + slug as u64, Relaxed); } break }
                // a round can last minutes on a large board: from the second one on the limit counts inside it too, and what is not yet searched anew keeps its way
                if (it > 0 || on) && Instant::now() > until { break }
                let mut u = slots[order[i]].lock().unwrap(); let mut stay = vec![]; let mut old: Option<Unit> = None;
                if it > 0 || on { if !std::mem::take(&mut u.shove) && u.sealed == 0 && e.clash(&u, false) == 0 { continue } if (on && e.calm > 0 || calm && took[order[i]].load(Relaxed) >= slug) && !u.plane && u.terms.len() > 2 && u.cap.is_none() { stay = e.sound(&u) } old = Some(u.clone()); e.count(&u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear() }
                // a net laid as planned is on the maps already; a plan that only leads does so for this one search
                let led = if it == 0 && !on { std::mem::take(&mut u.warm) } else { 0 }; if led == 1 { continue } u.plan = false; u.lead = led == 2;
                done.fetch_add(1, Relaxed); let go = Instant::now();
                // without a way a unit is tried again one step narrower; the tries are counted anew at every step, so the last step gets its own
                let (kept, found) = if stay.is_empty() { (stay, e.route(t, &u)) } else { let (k, rest) = e.rest(&u, stay); let f = e.route(t, &rest).map(|(p, v, l)| { let (p, v) = e.with(k.clone(), (p, v)); (p, v, l) }); (k, f) };
                took[order[i]].store(go.elapsed().as_millis() as u32, Relaxed);
                // out of time in the middle of a net: it keeps the way it had, and the others keep theirs
                if t.late { late.fetch_add(1, Relaxed); u.shove = true; if let Some(o) = old { **u = o; e.count(&u, true); u.shove = true } u.off += 1; break } u.off = 0;
                // a pin that finds no way to the main piece of its area keeps the one it has, while that lies free: it still joins the pins around it
                if found.is_none() && on && u.plane && e.far < f32::INFINITY && !u.paths.is_empty() && e.clash(&u, false) == 0 { u.sealed = 0; e.stamp(t, &mut u); continue }
                match found { Some((p, v, l)) => { u.paths = p; u.vias = v; u.len = l; u.sealed = 0; u.rows = false; if e.early { e.add_rows(&mut u, false) } } None => { (u.paths, u.vias) = e.with(kept, (vec![], vec![])); u.sealed += 1; if let Some(a) = u.alt.take() { u.cls = a; u.alt = e.down(a, u.net).filter(|_| !u.plane); u.sealed = 1 } } } if led == 2 { u.pull.clear(); u.lead = false; u.plan = u.sealed == 0 } e.stamp(t, &mut u) } pops.fetch_add(t.pops, Relaxed); }); } }); }
            cut += late.load(Relaxed);
            let mut bad = vec![]; let mut sealed = 0; let mut c = 0; let mut moved = vec![false; us.len()]; for &i in &order { moved[i] = true }
            // every unit, not only those just laid: a route laid this round may have hit a previously clear neighbour
            for i in order.iter().copied().chain((0..us.len()).filter(|&i| !moved[i] && !us[i].fixed)) { let k = self.clash(&us[i], true); c += k; if us[i].sealed > 0 { sealed += 1 } if k > 0 && !(us[i].stay && us[i].sealed == 0) { bad.push(i) } }
            // a wide track that stays in conflict round after round takes the next narrower class, as it does where no way exists at all:
            // a track that is too narrow is counted and said, a conflict is a board that cannot be made
            let mut hit = vec![false; us.len()]; for &i in &bad { hit[i] = true }
            for i in 0..us.len() { let u = &mut us[i];
                // called off twice running it would be so every round: like one that finds no way it takes the next narrower track
                if u.off > 1 && !u.fixed { u.off = 0; if let Some(a) = u.alt.take() { u.cls = a; u.alt = self.down(a, u.net).filter(|_| !u.plane); u.stuck = 0; u.shove = true; best = usize::MAX } }
                if !hit[i] { u.stuck = 0; continue } u.stuck += 1;
                if u.stuck >= STUCK && !u.fixed { if let Some(a) = u.alt.take() { u.cls = a; u.alt = self.down(a, u.net).filter(|_| !u.plane); u.stuck = 0; u.shove = true; best = usize::MAX } } }
            let begun = done.load(Relaxed); if it > 0 && begun < order.len() && Instant::now() > until { println!("{tag} {it}: the time limit fell inside this round, {begun} of {} searched anew", order.len()) }
            if it == 0 && !on && self.calm == 0 && !self.names.is_empty() && pops.load(Relaxed) as f32 > SLOW * 1e6 { self.hurry() }
            left = bad.len(); let mark = if on && self.calm > 0 { left.div_ceil(2) } else { left } + sealed; let now = t0.elapsed().as_secs_f32(); if it % 5 == 0 || left == 0 || now - said > SAY { said = now;
                println!("{tag} {it}: laid {} in conflict {left} ({c} places) shut in {sealed} pres {:.1} {:.1}M steps {now:.1} s, {:.0} s left", done.load(Relaxed), self.pres, pops.load(Relaxed) as f32 / 1e6, until.saturating_duration_since(Instant::now()).as_secs_f32());
                if (it >= 10 || self.calm > 0 && it > 3) && left > 0 && !self.names.is_empty() { println!("{tag} {it}: most overlap in the 5 mm squares from {}", self.jams(us, &bad)) }
                let mut slow: Vec<(u32, usize)> = order.iter().map(|&i| (took[i].load(Relaxed), i)).filter(|w| slug > 0 && w.0 >= slug).collect(); slow.sort_by(|a, b| b.cmp(a));
                if !slow.is_empty() { println!("{tag} {it}: {} slow searches, {cut} called off so far, the longest: {}", slow.len(), slow.iter().take(5).map(|&(t, i)| format!("{} {:.1} s ({} pins)", us[i].label, t as f32 / 1e3, us[i].terms.len())).collect::<Vec<_>>().join(", ")) }
                // who is shut in, while there is still time to stop the run and move a part
                if sealed > 0 { let shut: Vec<&str> = us.iter().filter(|u| u.sealed > 0).map(|u| u.label.as_str()).collect(); println!("{tag} {it}: shut in: {}{}", shut.iter().take(12).cloned().collect::<Vec<_>>().join(", "), if shut.len() > 12 { format!(" and {} more", shut.len() - 12) } else { String::new() }) } }
            // a large board that gains nothing worth its time any more ends here: what is left has no room as the parts stand
            // (not while an overlap still gets dearer from round to round: until it costs its full price the search has not said its last word)
            gains.push((now, mark.min(gains.last().map_or(mark, |g| g.1)), c.min(gains.last().map_or(c, |g| g.2))));
            if self.calm > 0 && !on && it >= 8 && mark > 0 && self.pres >= TOP { let b = gains[it].1; if let Some(g) = gains[..it - 2].iter().rev().find(|g| g.0 <= now * 0.75) { if b as f32 > g.1 as f32 * 0.9 && gains[it].2 as f32 > g.2 as f32 * 0.8 {
                println!("{tag} {it}: settled: the last quarter of {now:.0} s brought {} to {b} in conflict or shut in, the search ends here", g.1); break } } }
            if left == 0 && it > 0 && !us.iter().any(|u| u.sealed > 0 && u.sealed < 3) { break } if mark < best { best = mark; since = 0; if self.calm > 0 && (it >= 10 || on) { good = Some((mark, us.clone())) } } else { since += 1 } if mark < low.saturating_sub(low / 100) { low = mark; rest = 0 } else { rest += 1 } if Instant::now() > until { if left > 0 { CUT.fetch_or(if on { 4 } else { 1 }, Relaxed); } break } spent += pops.load(Relaxed); if spent > steps { break }
            // no fewer conflicts for sixty rounds: the search goes round in a circle. The first laying starts again twice, with nothing laid,
            // no memory of the jams and the units in another order; the best of the starts is what counts in the end
            if since > 60 { if on || starts >= 2 { break } starts += 1; if kept.as_ref().map_or(true, |k| mark < k.0) { kept = Some((mark, us.clone())) }
                for u in us.iter_mut().filter(|u| !u.fixed && !u.stay) { self.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); u.shove = true; u.stuck = 0 }
                for h in self.hist.iter().chain(self.hv.iter()) { h.store(0, Relaxed) } self.pres = 0.5; best = usize::MAX; since = 0; let sd = self.seed + 1 + starts;
                order = (0..us.len()).filter(|&i| !us[i].fixed && !us[i].stay).collect(); order.sort_by(|&a, &b| jitter(sd, a).partial_cmp(&jitter(sd, b)).unwrap());
                println!("{tag} {it}: {left} left in conflict, start {starts} in another order"); continue }
            // every third round the price of an overlap is let down so that the neighbours of a jam can move; after thirty rounds only every
            // ninth: held low for ever, the last overlaps never get dear enough to be given up
            // on a large board a jam that has settled gets room from the best state so far: the nets around it are laid anew at the full price
            if self.calm > 0 && on && rest >= self.calm { break }
            if self.calm > 0 && rest >= self.calm { low = usize::MAX;
                if let Some((n, old)) = good.as_ref().filter(|g| g.0 < mark) { let _ = n; for u in us.iter().filter(|u| !u.fixed) { self.count(u, false) } *us = old.clone(); for u in us.iter().filter(|u| !u.fixed) { self.count(u, true) }
                    bad = (0..us.len()).filter(|&i| !us[i].fixed && self.clash(&us[i], false) > 0).collect() } }
            if let Some(c) = &mut squares { c.again(self, us, &bad) }
            let k = it % bad.len().max(1); order = bad; if if self.calm == 0 { it >= 6 && it % 3 == 0 } else { rest >= self.calm } { let bin = |m: u32| { let k = m as usize % self.n; (k % self.nx / 24, k / self.nx / 24) }; let mut hot = std::collections::HashSet::new(); for &i in &order { let u = &us[i]; let id = (u.net + 1) as u32; for &m in u.paths.iter().flatten().filter(|&&m| foreign(self.seen(u.cls, m as usize, id), id) > 0).chain(u.vias.iter().filter(|_| self.calm == 0)) { let b = bin(m); for y in 0..3 { for x in 0..3 { hot.insert((b.0 + x, b.1 + y)); } } } }
                for i in 0..us.len() { if !us[i].fixed && !us[i].stay && !order.contains(&i) && us[i].paths.iter().flatten().chain(us[i].vias.iter()).any(|&m| { let b = bin(m); hot.contains(&(b.0 + 1, b.1 + 1)) }) { us[i].shove = true; order.push(i) } } if self.calm > 0 { rest = 0 } else if it < 30 || it % 9 == 0 { self.pres = self.pres.min(LET) } } order.rotate_left(k); for i in 0..us.len() { if us[i].sealed > 0 && (us[i].sealed < 3 || self.calm > 0 && !on && it % 5 == 4 && !us[i].stay && !us[i].fixed) && !order.contains(&i) { order.push(i) } }
            // on a large board a round takes so long that the time allows ten of them, and at a fixed rate an overlap stays cheaper than the
            // two vias under it to the end: the rate is the one that reaches the full price after half of the rounds still to come
            let rate = if self.calm > 0 && !on { let one = now / (it + 1) as f32; let more = until.saturating_duration_since(Instant::now()).as_secs_f32() / one.max(1e-3); steeper(self.pres, more) } else { 1.3 };
            self.pres = (self.pres * rate).min(TOP)
        }
        // the time can end in a round that gave a jam room: the best round counts
        if good.as_ref().map_or(false, |g| kept.as_ref().map_or(true, |k| g.0 < k.0)) { kept = good }
        let shut = |us: &[Unit]| us.iter().filter(|u| u.sealed > 0).count(); let half = on && self.calm > 0;
        if let Some((n, old)) = kept { if n < if half { left.div_ceil(2) } else { left } + shut(us) { for u in us.iter().filter(|u| !u.fixed) { self.count(u, false) } *us = old; for u in us.iter().filter(|u| !u.fixed) { self.count(u, true) } left = if half { us.iter().filter(|u| !u.fixed && self.clash(u, false) > 0).count() } else { n - shut(us) } } }
        self.lanes = vec![]; self.hug = 1.; self.ahead = aim;
        left
    }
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
/// The board in squares of a few tracks each: what fits across their sides, what the corridors of the nets take of it, and where the
/// tracks met. A large board is first planned on these squares, all nets together, and each net then searches in its corridor only: it
/// sees a small part of the board, and the nets are spread over it before the first track is laid.
struct Coarse { gx: usize, gy: usize, sq: usize, cap: [Vec<f32>; 2], used: [Vec<f32>; 2], hist: [Vec<f32>; 2], hot: Vec<f32>, way: Vec<Vec<u32>>, g: Vec<f32>, tag: Vec<u32>, from: Vec<u32>, cur: u32 }
impl Coarse {
    fn new(e: &Eng, nu: usize) -> Coarse {
        let sq = e.square(); let (gx, gy) = (e.nx / sq + 1, e.ny / sq + 1); let k = gx * gy; let c = e.thin; let (w, gap) = e.cls[c]; let lane = ((2. * w + gap) / e.p).max(1.);
        // the free points on the right (0) and lower (1) side of each square, over all layers; a layer counts less across its direction
        let low = e.dir.iter().flatten().fold(f32::MAX, |m, &v| m.min(v)); let mut cap = [vec![0f32; k], vec![0f32; k]];
        for ty in 0..gy { for tx in 0..gx { let (x1, y1) = (((tx + 1) * sq).min(e.nx - 1), ((ty + 1) * sq).min(e.ny - 1));
            for l in 0..e.nl { let part = |d: f32| (low / d).powi(3); let st = &e.st[c][l * e.n..(l + 1) * e.n];
                let a = (ty * sq..y1).filter(|&y| st[y * e.nx + x1] == FREE).count(); let b = (tx * sq..x1).filter(|&x| st[y1 * e.nx + x] == FREE).count();
                cap[0][ty * gx + tx] += a as f32 / lane * part(e.dir[l][0]); cap[1][ty * gx + tx] += b as f32 / lane * part(e.dir[l][1]) } } }
        Coarse { gx, gy, sq, cap, used: [vec![0.; k], vec![0.; k]], hist: [vec![0.; k], vec![0.; k]], hot: vec![0.; k], way: vec![vec![]; nu], g: vec![0.; k], tag: vec![0; k], from: vec![0; k], cur: 0 }
    }
    /// the sides a step from square a to a neighbour b goes over
    fn sides(&self, a: usize, b: usize) -> [Option<(usize, usize)>; 2] {
        let (ax, ay, bx, by) = (a % self.gx, a / self.gx, b % self.gx, b / self.gx);
        [(ax != bx).then(|| (0, ay * self.gx + ax.min(bx))), (ay != by).then(|| (1, ay.min(by) * self.gx + bx))]
    }
    fn count(&mut self, i: usize, by: f32) { let w = std::mem::take(&mut self.way[i]); for v in w.chunks(2) { for (d, k) in self.sides(v[0] as usize, v[1] as usize).into_iter().flatten() { self.used[d][k] += by } } self.way[i] = w }
    fn full(&self, i: usize) -> bool { self.way[i].chunks(2).any(|v| self.sides(v[0] as usize, v[1] as usize).into_iter().flatten().any(|(d, k)| self.used[d][k] > self.cap[d][k])) }
    fn price(&self, a: usize, b: usize) -> f32 {
        let s = self.sides(a, b); let long = if s[0].is_some() && s[1].is_some() { 1.4142 } else { 1. };
        long + self.hot[b] + s.into_iter().flatten().map(|(d, k)| { let (u, c) = (self.used[d][k] + 1., self.cap[d][k].max(0.5)); self.hist[d][k] + if u > c { 2. + 4. * (u - c) / c } else { u / c * 0.5 } }).sum::<f32>()
    }
    /// The way of unit i over the squares, pin after pin, the nearest one first; it replaces the one it had
    fn lead(&mut self, e: &Eng, i: usize, u: &Unit) {
        self.count(i, -1.); self.way[i].clear(); let (gx, gy, sq) = (self.gx, self.gy, self.sq);
        let mut pins: Vec<usize> = u.terms.iter().filter_map(|t| t.first()).map(|&m| { let k = m as usize % e.n; k / e.nx / sq * gx + k % e.nx / sq }).collect(); if pins.is_empty() { return }
        let mut tree = vec![pins.swap_remove(0)]; pins.sort(); pins.dedup();
        let far = |a: usize, b: usize| { let (dx, dy) = ((a % gx).abs_diff(b % gx) as f32, (a / gx).abs_diff(b / gx) as f32); dx.max(dy) + 0.4142 * dx.min(dy) };
        loop {
            pins.retain(|p| !tree.contains(p)); let Some((j, _)) = pins.iter().enumerate().map(|(j, &p)| (j, tree.iter().map(|&t| far(t, p)).fold(f32::MAX, f32::min))).min_by(|a, b| a.1.total_cmp(&b.1)) else { break };
            let goal = pins.swap_remove(j); self.cur += 1; let mut heap = BinaryHeap::new();
            for &t in &tree { self.g[t] = 0.; self.tag[t] = self.cur; self.from[t] = t as u32; heap.push((std::cmp::Reverse((far(t, goal) * 1024.) as u32), t)) }
            while let Some((std::cmp::Reverse(f), a)) = heap.pop() { if a == goal { break } let g = self.g[a]; if f as f32 > (g + far(a, goal)) * 1024. + 1. { continue } let (x, y) = ((a % gx) as i32, (a / gx) as i32);
                for d in 0..8 { let (p, q) = (x + DX[d], y + DY[d]); if p < 0 || q < 0 || p >= gx as i32 || q >= gy as i32 { continue } let b = q as usize * gx + p as usize; let ng = g + self.price(a, b);
                    if self.tag[b] != self.cur || ng < self.g[b] - 1e-4 { self.g[b] = ng; self.tag[b] = self.cur; self.from[b] = a as u32; heap.push((std::cmp::Reverse(((ng + far(b, goal)) * 1024.) as u32), b)) } } }
            let mut b = goal; while self.from[b] as usize != b { let a = self.from[b] as usize; self.way[i].extend([a as u32, b as u32]); tree.push(b); b = a }
        }
        self.count(i, 1.);
    }
    /// the squares of the corridor with `wide` more on every side, and those around the pins
    fn room(&self, e: &Eng, i: usize, u: &Unit, wide: usize) -> Vec<bool> {
        let mut r = vec![false; self.gx * self.gy]; let pins = u.terms.iter().flatten().map(|&m| { let k = m as usize % e.n; k / e.nx / self.sq * self.gx + k % e.nx / self.sq }); let mut last = usize::MAX;
        for t in self.way[i].iter().map(|&t| t as usize).chain(pins) { if t == last { continue } last = t; let (x, y) = (t % self.gx, t / self.gx);
            for b in y.saturating_sub(wide)..(y + wide + 1).min(self.gy) { for a in x.saturating_sub(wide)..(x + wide + 1).min(self.gx) { r[b * self.gx + a] = true } } }
        r
    }
    /// all units together: those that go over a side that is too full are led again at a higher price
    fn plan(&mut self, e: &Eng, us: &mut [Unit]) {
        let t0 = Instant::now(); let mut v: Vec<usize> = (0..us.len()).filter(|&i| Self::takes(&us[i])).collect(); v.sort_by(|&a, &b| us[a].len.total_cmp(&us[b].len)); let all = v.len(); let mut first = 0;
        for turn in 0..12 { for &i in &v { self.lead(e, i, &us[i]) }
            let mut over = 0; for d in 0..2 { for k in 0..self.hot.len() { if self.used[d][k] > self.cap[d][k] { over += 1; self.hist[d][k] += 0.5 } } } if turn == 0 { first = over }
            v = (0..us.len()).filter(|&i| Self::takes(&us[i]) && self.full(i)).collect(); if v.is_empty() || turn == 11 { println!("search corridors: {all} nets over squares of {:.1} mm, {first} sides too full at first, {over} after {} turns, {:.1} s", self.sq as f32 * e.p, turn + 1, t0.elapsed().as_secs_f32()); break } }
        for i in 0..us.len() { if Self::takes(&us[i]) { us[i].room = self.room(e, i, &us[i], 1) } }
    }
    fn takes(u: &Unit) -> bool { !u.plane && !u.fixed && !u.stay && u.mate == usize::MAX && u.warm == 0 }
    /// After a round: where the tracks met the way gets dearer, and the units in conflict get a new corridor, wider the longer they are in
    /// conflict. It is never the whole board: that is three times the work, and the search opens the board itself where a corridor has no way
    fn again(&mut self, e: &Eng, us: &mut [Unit], bad: &[usize]) {
        let mut met = vec![0f32; self.hot.len()];
        for &i in bad { let u = &us[i]; let id = (u.net + 1) as u32; for &m in u.paths.iter().flatten() { if foreign(e.seen(u.cls, m as usize, id), id) > 0 { let k = m as usize % e.n; met[k / e.nx / self.sq * self.gx + k % e.nx / self.sq] += 1. } } }
        for (h, m) in self.hot.iter_mut().zip(&met) { *h = *h * 0.7 + 0.3 * (m / (4 * self.sq) as f32).min(8.) }
        for &i in bad { if !Self::takes(&us[i]) { continue } let wide = (1 + us[i].stuck as usize / 4).min(3); self.lead(e, i, &us[i]); us[i].room = self.room(e, i, &us[i], wide) }
    }
}
/// Where the nets left in conflict overlap: one line per square of JAM mm and layer, the worst first, with the nets that meet there.
const JAM: f32 = 2.5;
fn jam_rows(e: &Eng, us: &[Unit], q: &Input, sl: &[usize]) {
    let mut at: HashMap<(usize, usize, usize), (usize, std::collections::BTreeSet<&str>)> = HashMap::new();
    let bin = |k: usize| (((k % e.nx) as f32 * e.p / JAM) as usize, ((k / e.nx) as f32 * e.p / JAM) as usize);
    for u in us.iter().filter(|u| u.net < q.nets.len()) { let id = (u.net + 1) as u32; let vk = e.vk(u.net);
        for &m in u.paths.iter().flatten().filter(|&&m| foreign(e.seen(u.cls, m as usize, id), id) > 0) { let (x, y) = bin(m as usize % e.n); let d = at.entry((m as usize / e.n, x, y)).or_default(); d.0 += 1; d.1.insert(&q.nets[u.net].name); }
        for &v in u.vias.iter().filter(|&&v| foreign(e.ov[vk][v as usize].load(Relaxed), id) > 0) { let (x, y) = bin(v as usize); let d = at.entry((e.nl, x, y)).or_default(); d.0 += 1; d.1.insert(&q.nets[u.net].name); } }
    let mut rows: Vec<_> = at.into_iter().collect(); rows.sort_by(|a, b| b.1.0.cmp(&a.1.0).then(a.0.cmp(&b.0)));
    for ((l, x, y), (c, nets)) in rows { println!("jam {:.1} {:.1} {} {c} {}", e.o[0] + (x as f32 + 0.5) * JAM, e.o[1] + (y as f32 + 0.5) * JAM, if l < e.nl { q.layers[sl[l]].name.as_str() } else { "via" }, nets.into_iter().collect::<Vec<_>>().join(" ")) }
}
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
/// The price of an overlap a run starts with that goes on from an earlier one: what is new finds its way round what lies. At the price
/// of a first search it went through: 55 nets of a dense board in conflict after the first round, 20 at this one.
const GO_ON: f32 = 20.;
/// What was reached, unit by unit in grid points: a run that goes on from it has every net exactly as it lay, ground included. Read
/// back only on the same grid; a unit whose pads or whose rules changed since is laid anew.
fn state_head(e: &Eng) -> String { format!("GRID {:.3} {:.3} {} {} {} {}", e.o[0], e.o[1], e.p, e.nx, e.ny, e.nl) }
fn state_pads(u: &Unit) -> u64 { u.terms.iter().flatten().fold(u.terms.len() as u64, |h, &m| h.wrapping_mul(0x100000001b3) ^ m as u64) }
fn save(q: &Input, e: &Eng, us: &[Unit], file: &str) {
    let list = |v: &[u32]| v.iter().map(|m| m.to_string()).collect::<Vec<_>>().join(","); let mut o = state_head(e) + "\n";
    for u in us.iter().filter(|u| !u.fixed && !u.twin && !u.seam && u.net < q.nets.len() && !(u.paths.is_empty() && u.vias.is_empty())) { let _ = writeln!(o, "U {} {} {} {:.4} v{} {}", q.nets[u.net].name, if u.label.is_empty() { "-" } else { &u.label }, state_pads(u), e.cls[u.cls].0, list(&u.vias), u.paths.iter().map(|p| list(p)).collect::<Vec<_>>().join(" ")); }
    for u in us.iter().filter(|u| u.fixed && u.paths.is_empty() && !u.vias.is_empty() && u.net < q.nets.len()) { let _ = writeln!(o, "F {} - 0 0 v{}", q.nets[u.net].name, list(&u.vias)); }
    // a joint between two pieces of a supply has no pads to be known by: its two ends and its current are written with it
    for u in us.iter().filter(|u| u.seam && u.sealed == 0 && !u.paths.is_empty() && u.net < q.nets.len()) { let _ = writeln!(o, "S {} {} {} {:.4} v{} {}", q.nets[u.net].name, u.terms.iter().map(|t| list(t)).collect::<Vec<_>>().join("/"), u.amps, e.cls[u.cls].0, list(&u.vias), u.paths.iter().map(|p| list(p)).collect::<Vec<_>>().join(" ")); }
    let _ = fs::write(file, o); save_twins(q, e, us, file);
}
/// The corridors of the supplies as the first plan laid them, added to the state. The areas of the next run follow them: planned anew they
/// came out elsewhere, and the vias of their layer changes fell on finished tracks.
fn corridor_rows(q: &Input, lines: &[Line], file: &str) {
    let list = |v: &[u32]| v.iter().map(|m| m.to_string()).collect::<Vec<_>>().join(","); let Ok(mut o) = fs::read_to_string(file) else { return };
    for l in lines { let _ = writeln!(o, "C {} {}:{}:{} 0 {:.4} v{} {}", q.nets[l.net].name, l.group, l.key, l.light as u8, l.half, list(&l.vias), l.paths.iter().map(|p| list(p)).collect::<Vec<_>>().join(" ")); }
    let _ = fs::write(file, o);
}
/// The further tracks of the supplies as they lie now, in place of those the state had. They are laid after the rest of it is written.
fn save_twins(q: &Input, e: &Eng, us: &[Unit], file: &str) {
    let list = |v: &[u32]| v.iter().map(|m| m.to_string()).collect::<Vec<_>>().join(","); let Ok(text) = fs::read_to_string(file) else { return };
    let mut o: String = text.lines().filter(|l| !l.starts_with("T ")).map(|l| format!("{l}\n")).collect();
    for u in us.iter().filter(|u| u.twin && u.sealed == 0 && !u.paths.is_empty()) { let _ = writeln!(o, "T {} - 0 {:.4} v{} {}", q.nets[u.net].name, e.cls[u.cls].0, list(&u.vias), u.paths.iter().map(|p| list(p)).collect::<Vec<_>>().join(" ")); }
    let _ = fs::write(file, o);
}
/// The same file for the start of the next run, whose areas are planned before its ways are laid again: the ways as traces on the engine's
/// own layers, the places of their vias, and the vias (net, place) that joined the areas of a supply.
fn earlier(q: &Input, e: &Eng, file: &str) -> (Vec<Trace>, Vec<usize>, Vec<(usize, u32)>, Vec<Line>) {
    let (mut ways, mut vias, mut joins, mut lines) = (vec![], vec![], vec![], vec![]); let text = fs::read_to_string(file).unwrap_or_default(); let mut rows = text.lines(); if rows.next() != Some(&state_head(e)) { return (ways, vias, joins, lines) }
    let of: HashMap<&str, usize> = q.nets.iter().enumerate().map(|(i, n)| (n.name.as_str(), i)).collect(); let nums = |s: &str, most: usize| s.split(',').filter_map(|v| v.parse::<usize>().ok()).filter(|&m| m < most).collect::<Vec<usize>>();
    for w in rows.map(|l| l.split_whitespace().collect::<Vec<_>>()).filter(|w| w.len() > 5) { let (Some(&net), Ok(half)) = (of.get(w[1]), w[4].parse::<f32>()) else { continue }; let at = nums(&w[5][1..], e.n);
        if w[0] == "C" { let k: Vec<u64> = w[2].split(':').filter_map(|v| v.parse().ok()).collect(); let all = |s: &str| nums(s, u32::MAX as usize).into_iter().map(|m| m as u32).collect::<Vec<u32>>();
            if k.len() == 3 { lines.push(Line { group: k[0] as usize, net, key: k[1], light: k[2] == 1, half, vias: all(&w[5][1..]), paths: w[6..].iter().map(|s| all(s)).collect() }) } continue }
        if w[0] == "F" { joins.extend(at.into_iter().map(|k| (net, k as u32))); continue }
        // a pin of a supply goes down to its area through a via no track changes layer at: a step of its own
        ways.extend(at.iter().map(|&k| Trace { net, w: half * 2., pts: vec![(0, e.xy(k)), (e.nl - 1, e.xy(k))] })); vias.extend(at); ways.extend(w[6..].iter().map(|p| Trace { net, w: half * 2., pts: nums(p, e.n * e.nl).into_iter().map(|m| (m / e.n, e.xy(m % e.n))).collect() })) }
    (ways, vias, joins, lines)
}
fn restore(q: &Input, e: &Eng, us: &mut Vec<Unit>, file: &str) -> usize {
    let Ok(text) = fs::read_to_string(file) else { println!("state: there is none for this grid, not used"); return 0 }; let mut rows = text.lines(); if rows.next() != Some(&state_head(e)) { println!("state: made on another grid, not used"); return 0 }
    let nums = |s: &str| s.split(',').filter_map(|v| v.parse::<u32>().ok()).collect::<Vec<u32>>(); let mut of: HashMap<String, Vec<Vec<&str>>> = HashMap::new();
    let (more, rows): (Vec<Vec<&str>>, Vec<Vec<&str>>) = rows.map(|l| l.split_whitespace().collect::<Vec<_>>()).filter(|w| w.len() > 5 && w[0] != "F" && w[0] != "C").partition(|w| w[0] == "T");
    let (joints, rows): (Vec<Vec<&str>>, Vec<Vec<&str>>) = rows.into_iter().partition(|w| w[0] == "S");
    for w in rows { of.entry(format!("{} {}", w[1], w[2])).or_default().push(w) }
    let mut t = Thr::new(e); let (mut got, mut all) = (0, 0); let top = e.n * e.nl;
    for u in us.iter_mut().filter(|u| !u.fixed && u.net < q.nets.len()) { all += 1; let key = state_pads(u).to_string(); let label = if u.label.is_empty() { "-".to_string() } else { u.label.clone() };
        let Some(v) = of.get_mut(&format!("{} {label}", q.nets[u.net].name)) else { continue }; // the same pads, or, after a change of a clearance, a way that still touches every one of them
        let meets = |w: &Vec<&str>| { let on: std::collections::HashSet<u32> = w[6..].iter().flat_map(|s| nums(s)).chain(nums(&w[5][1..]).into_iter().flat_map(|k| (0..e.nl as u32).map(move |l| l * e.n as u32 + k))).collect(); u.terms.iter().all(|g| g.iter().any(|m| on.contains(m))) };
        let Some(k) = v.iter().position(|w| w[3] == key).or_else(|| v.iter().position(|w| meets(w))) else { continue }; let w = v.remove(k);
        let half: f32 = w[4].parse().unwrap_or(0.); let (mut cls, mut alt) = (u.cls, u.alt); while half + EPS < e.cls[cls].0 { let Some(a) = alt.take() else { break }; cls = a; alt = e.down(a, u.net).filter(|_| !u.plane) } if (e.cls[cls].0 - half).abs() > EPS { continue }
        let vias = nums(&w[5][1..]); let paths: Vec<Vec<u32>> = w[6..].iter().map(|s| nums(s)).collect(); let id = (u.net + 1) as u16; let free = |s: u16| s == FREE || s == id; let vk = e.vk(u.net);
        let of = |p: &[u32]| if e.aside(p) { e.asks.get(u.net).filter(|a| a.1 > 1 && !u.limb).map_or(cls, |a| a.3) } else { cls }; // a side way to a further via is as wide as its share
        if !(paths.iter().all(|p| p.iter().all(|&m| (m as usize) < top && (free(e.st[of(p)][m as usize]) || e.narrow(cls, m as usize, id)))) && vias.iter().all(|&k| (k as usize) < e.n && free(e.sv[vk][k as usize]))) { continue }
        if u.stay { e.count(u, false) } u.cls = cls; u.alt = alt; u.paths = paths; u.vias = vias; u.rows = u.paths.iter().any(|p| e.aside(p)); if u.rows { u.fewest = e.fewest(u) } u.sealed = (!u.plane && split(&u.terms, &u.paths) > 1) as usize; if u.stay { e.stamp(&mut t, u) } else { u.warm = 1 } got += 1 }
    // the joints between the pieces of the supplies: the repair had moved others for them, and without them it did so anew in every run
    let names: HashMap<&str, usize> = q.nets.iter().enumerate().map(|(i, n)| (n.name.as_str(), i)).collect(); let mut joined = 0;
    for w in &joints { let (Some(&net), Ok(amps), Ok(half)) = (names.get(w[1]), w[3].parse::<f32>(), w[4].parse::<f32>()) else { continue }; let id = (net + 1) as u16; let free = |s: u16| s == FREE || s == id; let vk = e.vk(net);
        let Some(cls) = (0..e.cls.len()).find(|&c| (e.cls[c].0 - half).abs() <= EPS && (e.cls[c].1 - q.nets[net].cl).abs() < 1e-4) else { continue };
        let (terms, vias, paths): (Vec<Vec<u32>>, Vec<u32>, Vec<Vec<u32>>) = (w[2].split('/').map(|t| nums(t)).collect(), nums(&w[5][1..]), w[6..].iter().map(|s| nums(s)).collect());
        if terms.len() != 2 || terms.iter().chain(&paths).flatten().any(|&m| m as usize >= top) || paths.iter().any(|p| e.aside(p)) || split(&terms, &paths) > 1 { continue }
        if !(paths.iter().flatten().all(|&m| free(e.st[cls][m as usize]) || e.narrow(cls, m as usize, id)) && vias.iter().all(|&k| (k as usize) < e.n && free(e.sv[vk][k as usize]))) { continue }
        let xy = e.xy(terms[0].first().map_or(0, |&m| m as usize % e.n)); us.push(Unit { net, cls, len: 0., terms, vias, paths, amps, seam: true, warm: 1, mate: usize::MAX, label: format!("{} at {:.1},{:.1}", w[1], xy[0], xy[1]), ..Default::default() }); joined += 1 }
    if !joints.is_empty() { println!("state: {joined} of {} joints between the pieces of supplies as they lay", joints.len()) }
    // a supply that lies as it did keeps its further tracks, and all of them stay until the supplies are looked at again, as in planned()
    let (mut held, mut kept) = (std::collections::HashSet::new(), 0);
    for w in &more { let Some(i) = us.iter().position(|u| q.nets.get(u.net).map_or(false, |n| n.name == w[1]) && !u.plane && !u.fixed && !u.seam && !u.twin && u.warm == 1 && u.sealed == 0 && u.terms.len() > 1 && (!u.stay || held.contains(&u.net))) else { continue };
        let (net, half) = (us[i].net, w[4].parse::<f32>().unwrap_or(0.)); let Some(a) = e.asks.get(net).filter(|a| !a.0.is_empty()) else { continue }; let mut c = a.2; while half + EPS < e.cls[c].0 { let Some(d) = e.down(c, net) else { break }; c = d } if (e.cls[c].0 - half).abs() > EPS { continue }
        let g: Vec<&Unit> = us.iter().filter(|u| u.net == net && !u.plane && !u.fixed && !u.limb && u.sealed == 0 && !u.paths.is_empty()).collect(); let has: f32 = g.iter().map(|u| e.cls[u.cls].0).sum();
        let mut v = Unit { net, cls: c, terms: heavy_ends(q, e, &us[i]), len: us[i].len, twin: true, part: e.cls[c].0 / (e.cls[c].0 + has), mate: usize::MAX, label: format!("{} track {}", q.nets[net].name, g.len() + 1), warm: 1, plan: true, stay: true, vias: nums(&w[5][1..]), paths: w[6..].iter().map(|s| nums(s)).collect(), ..Default::default() };
        if v.paths.iter().flatten().any(|&m| m as usize >= top) || v.vias.iter().any(|&k| k as usize >= e.n) || split(&v.terms, &v.paths) > 1 || e.amiss(&v) > 0 { continue }
        v.rows = v.paths.iter().any(|p| e.aside(p)); if v.rows { v.fewest = e.fewest(&v) } held.insert(net); us[i].stay = true; us[i].plan = true; kept += 1; us.push(v) }
    println!("state: {got} of {all} units as they lay{}", if kept > 0 { format!(", {kept} further tracks beside them") } else { String::new() }); got
}

/// The tracks of a supply that an earlier result laid beside each other are taken over by one width each, though a stretch of them was
/// narrower there. Where one now lies on another net it takes the next narrower width, and a further track that still does so is left out.
fn fitted(e: &Eng, us: &mut Vec<Unit>) {
    if !us.iter().any(|u| u.twin) { return } let mut t = Thr::new(e); let off = |u: &mut Unit| { e.count(u, false); u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear() };
    let on: Vec<usize> = (0..us.len()).filter(|&i| us[i].warm == 1 && !us[i].paths.is_empty()).collect(); for &i in &on { e.stamp(&mut t, &mut us[i]) }
    let mut out = vec![false; us.len()]; let mut order: Vec<usize> = on.iter().copied().filter(|&i| us[i].stay).collect(); order.sort_by_key(|&i| !us[i].twin);
    for i in order { while e.clash(&us[i], false) > 0 { let Some(c) = e.down(us[i].cls, us[i].net) else { break }; off(&mut us[i]); us[i].cls = c; e.stamp(&mut t, &mut us[i]) }
        if us[i].twin && e.clash(&us[i], false) > 0 { off(&mut us[i]); out[i] = true } }
    // the vias their layer changes lack are laid while the room beside them is still free
    for &i in &on { if out[i] || !us[i].stay || us[i].rows { continue } let was = us[i].clone(); e.new_rows(&mut t, &mut us[i]); if e.clash(&us[i], false) > 0 { off(&mut us[i]); us[i] = was; e.stamp(&mut t, &mut us[i]) } }
    for &i in &on { if !out[i] { off(&mut us[i]) } } let mut i = 0; us.retain(|_| { i += 1; !out[i - 1] });
}
/// how many grid points around an end of a connection are looked at before it counts as not walled in
const AROUND: usize = 4000;
/// mm from a pin within which its via place is looked for, see places()
const REACH: f32 = 2.;
/// how many steps the search of one end may take when what was taken out looks for free ground, on a grid of 0.1 mm
const LOOK: f32 = 500_000.;
/// mm: up to this gap LOOK is enough; beyond it the steps grow with the square of the gap
const NEAR: f32 = 20.;
/// why a try of the repair was given up: no way at all, time, more nets lost, too many nets to move, a net held by another thread, no gain at the end;
/// and nets found on each other after the turn
static WHY: [AtomicUsize; 9] = [const { AtomicUsize::new(0) }; 9];
fn gave_up(k: usize) -> bool { WHY[k].fetch_add(1, Relaxed); false }
/// By how much the price of an overlap rises after a round when about `more` rounds can still follow
fn steeper(pres: f32, more: f32) -> f32 { (TOP / pres).max(1.).powf(1. / (more * 0.5).max(1.)).clamp(1.3, 2.5) }
/// the price of an overlap that a jam is let down to
const LET: f32 = 3.;
/// The planned traces (TRACE rows) as the first laying. A net whose plan joins all its pads over free ground is laid as planned, in
/// the class of its widest planned width, and is from then on a track like any other: where it lies across another net it is
/// searched anew, and nothing of it is locked. A plan that does not (a gap, a wall in its way, a via too many) leads the first
/// search of its net along its points and is forgotten after it. Nets of areas, fixed nets and nets that are laid first keep no plan.
/// -> the share of the nets that are laid as planned.
///
/// With `on` a plan of which more than half of the nets are laid is a board to go on with: then a net whose plan joins some of its pads
/// is laid that far, the rest of it is open, and the search is left out (the second value is true). Searched anew, all those nets would
/// push the others apart again.
fn planned(q: &Input, e: &Eng, us: &mut Vec<Unit>, sl: &[usize], on: bool) -> (f32, bool) {
    if q.traces.is_empty() { return (0., false) } let mut parts: Vec<(usize, Vec<Vec<u32>>, Vec<Vec<u32>>)> = vec![]; let mut more: Vec<(usize, Unit)> = vec![];
    let (n, nx, ny) = (e.n, e.nx as i64, e.ny as i64); let (mut laid, mut led, mut all) = (0, 0, 0); let mut why = [0usize; 5];
    let cell = |p: P2| (((p[0] - e.o[0]) / e.p).round() as i64, ((p[1] - e.o[1]) / e.p).round() as i64);
    let mut of: HashMap<usize, Vec<&Trace>> = HashMap::new(); for t in &q.traces { of.entry(t.net).or_default().push(t) }
    for (i, u) in us.iter_mut().enumerate().filter(|(_, u)| !u.plane && !u.fixed && !u.stay && u.warm != 1) { all += 1; let nr = i;
        let Some(rows) = of.get(&u.net) else { continue };
        // every row as a path over the grid points nearest to its line, a change of layer as a via; a row that leaves the track
        // layers or the board is no path, and its net is not laid as planned
        let mut paths: Vec<Vec<u32>> = vec![]; let mut vias: Vec<u32> = vec![]; let mut whole = true; let mut drawn: HashMap<(u32, u32), f32> = HashMap::new();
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
            if path.is_empty() { whole = false } else { for w in path.windows(2) { let d = drawn.entry(edge(w)).or_insert(t.w); *d = d.max(t.w) } paths.push(path); vias.extend(holes) }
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
        // a supply was laid with rows of vias, or a further track beside the first: loops on purpose. One way to each pad is taken over
        // from it, and the vias of its rows with it. It was laid as wide as there was room, which is as wide as it goes on
        let mut beside: Vec<Vec<u32>> = vec![]; let heavy = !u.limb && e.asks[u.net].0.iter().any(|&w| w > 0.);
        // the way between the other pads of the net is no part of its thin branches: one way from there to each light pad
        if u.limb { paths = branches(&u.terms, &paths); vias = paths.iter().flat_map(|p| e.changes(p)).collect(); vias.sort(); vias.dedup(); rows_at.clear(); for (i, p) in paths.iter().enumerate() { for &m in p { rows_at.entry(m).or_default().push(i) } } }
        if heavy && whole {
            // the class of a way: the widest one it has anywhere, or that of most of its length. The stubs of its vias are wider or narrower
            let (c0, net) = (u.cls, u.net); let mut all = vec![c0]; while let Some(d) = e.down(all[all.len() - 1], net) { all.push(d) }
            let fits = |l: usize, w: f32| all.iter().position(|&c| w + EPS >= e.on[c][l] * 2.).unwrap_or(all.len() - 1); let widest = |ways: &[(usize, f32)]| all[ways.iter().map(|&(l, w)| fits(l, w)).min().unwrap_or(0)];
            let most = |ways: &[(usize, f32)]| { let mut m = vec![0; all.len()]; for &(l, w) in ways { m[fits(l, w)] += 1 } all[(0..all.len()).max_by_key(|&i| (m[i], all.len() - i)).unwrap()] };
            let laid = |ways: &[Vec<u32>]| ways.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] as usize / n == w[1] as usize / n).filter_map(|w| drawn.get(&edge(w)).map(|&d| (w[0] as usize / n, d))).collect::<Vec<_>>();
            let top = widest(&laid(&paths)); let own = |m: u32| all.iter().any(|&c| e.st[c][m as usize] == (net + 1) as u16);
            // the first track is the wide one: a narrow one beside it is a detour for the way that is looked for
            let thin = |a: u32, b: u32| { let l = a as usize / n; if l == b as usize / n && drawn.get(&edge(&[a, b])).map_or(false, |&d| d + EPS < e.on[top][l] * 2.) { if own(a) && own(b) { 4 } else { 20 } } else { 1 } };
            let tree = branches_by(&u.terms, &paths, &thin); beside = row_ways(e, &paths, &tree); u.cls = most(&laid(&tree));
            let mut used: std::collections::HashSet<(u32, u32)> = tree.iter().chain(&beside).flat_map(|p| p.windows(2)).map(|w| edge(w)).collect();
            // what is left runs from one main part to the other once more: a further track, see twins(). Near its pads it may share the first one's copper, but no via
            let ends = heavy_ends(q, e, u); let mut has = e.cls[u.cls].0; for _ in 0..3 { if tree.len() + 1 < u.terms.len() { break }
                let rest: Vec<Vec<u32>> = paths.iter().flat_map(|p| p.windows(2)).map(|w| w.to_vec()).collect();
                let way = branches_by(&ends, &rest, &|a, b| if used.contains(&edge(&[a, b])) && !(own(a) && own(b)) { 20 } else { 1 }); let shared = way.iter().flat_map(|p| p.windows(2)).filter(|w| used.contains(&edge(w)) && !(own(w[0]) && own(w[1]))).count(); if way.len() + 1 < ends.len() || shared as f32 * e.p > SHARED { break }
                let rows = row_ways(e, &rest, &way); let c = most(&laid(&way)); used.extend(way.iter().chain(&rows).flat_map(|p| p.windows(2)).map(|w| edge(w)));
                let mut v = Unit { net: u.net, cls: c, terms: ends.clone(), len: u.len, twin: true, part: e.cls[c].0 / (e.cls[c].0 + has), mate: usize::MAX, label: format!("{} track {}", q.nets[u.net].name, more.iter().filter(|m| m.0 == nr).count() + 2), warm: 1, plan: true, stay: true, ..Default::default() };
                has += e.cls[c].0; v.vias = way.iter().flat_map(|p| e.changes(p)).collect(); v.vias.sort(); v.vias.dedup(); v.paths = way; if !rows.is_empty() { v.lead_rows(e, rows) } more.push((nr, v)) }
            paths = tree; vias = paths.iter().flat_map(|p| e.changes(p)).collect(); vias.sort(); vias.dedup();
            rows_at.clear(); for (i, p) in paths.iter().enumerate() { for &m in p { rows_at.entry(m).or_default().push(i) } } }
        // a loop: more joints between pads and grid points than a tree has. Such a plan only leads.
        let key = |m: u32| pad.get(&m).map_or(m as u64, |&i| 1 << 40 | i as u64);
        let (mut vs, mut es) = (std::collections::HashSet::new(), std::collections::HashSet::new());
        for w in paths.iter().flat_map(|p| p.windows(2)) { let (a, b) = (key(w[0]), key(w[1])); vs.insert(a); vs.insert(b); if a != b { es.insert((a.min(b), a.max(b))); } }
        let ring = es.len() >= vs.len();
        // a plan narrower than the class of its net was made for other rules: it leads, and the search lays the width asked for now
        let c = u.cls; let narrow = rows.iter().any(|t| t.w > 0.) && !rows.iter().any(|t| t.pts.iter().any(|x| t.w + EPS >= sl.iter().position(|&s| s == x.0).map_or(e.cls[c].0, |l| e.on[c][l]) * 2.));
        // free ground: the same questions the search asks at every step and at every via
        let id = (u.net + 1) as u16; let free = |s: u16| s == FREE || s == id; let vk = e.vk(u.net); let dvh = &e.dvh[vk][vk];
        let apart = |a: u32, b: u32| { let (a, b) = (a as i64, b as i64); a == b || dvh.len() < 2 || !dvh.contains(&((a % nx - b % nx) as i32, (a / nx - b / nx) as i32)) };
        // between the pads of a part a wide track may be narrow (see necks()): what was laid so is taken over so
        let open = |m: usize| free(e.st[c][m]) || e.neck.get(c).and_then(|v| v.get(m)).map_or(false, |&s| s == id);
        let legal = whole && paths.iter().flatten().all(|&m| open(m as usize) && (u.lay == 0 || u.lay >> (m as usize / n) & 1 == 1))
            && vias.iter().all(|&k| free(e.sv[vk][k as usize]) && vias.iter().all(|&j| apart(k, j))) && u.cap.map_or(true, |cap| vias.len() <= cap);
        // one piece: every pad and every row hangs together through grid points they share
        let np = u.terms.len(); let mut up: Vec<usize> = (0..np + paths.len()).collect();
        fn root(up: &mut [usize], mut a: usize) -> usize { while up[a] != a { up[a] = up[up[a]]; a = up[a] } a }
        for (i, p) in paths.iter().enumerate() { for &m in p {
            for j in pad.get(&m).copied().into_iter().chain(rows_at[&m].iter().map(|&j| np + j)) { let (a, b) = (root(&mut up, np + i), root(&mut up, j)); up[a] = b }
        } }
        let one = (1..up.len()).all(|i| root(&mut up, i) == root(&mut up, 0));
        if on && !narrow { // the ways that lie on free ground, the others are laid anew
            let ok = |p: &&Vec<u32>| p.iter().all(|&m| open(m as usize) && (u.lay == 0 || u.lay >> (m as usize / n) & 1 == 1)) && e.changes(p).iter().all(|&k| free(e.sv[vk][k as usize]));
            if u.cap.map_or(true, |cap| vias.len() <= cap) { { let v = branches(&u.terms, &paths.iter().filter(ok).cloned().collect::<Vec<_>>()); let at: Vec<u32> = v.iter().flat_map(|p| e.changes(p)).collect(); parts.push((nr, v, beside.iter().filter(|p| ok(p) && at.contains(&(p[0] % n as u32))).cloned().collect::<Vec<_>>())) } } }
        if legal && one && !ring && !narrow { u.paths = paths; u.vias = vias; if !beside.is_empty() { beside.retain(|p| p.iter().all(|&m| free(e.st[c][m as usize])) && e.changes(p).iter().all(|&k| free(e.sv[vk][k as usize]))); u.lead_rows(e, beside) } u.warm = 1; u.plan = true; laid += 1 }
        else { for (k, no) in [!whole, whole && !legal, !one, ring, narrow].into_iter().enumerate() { why[k] += no as usize } u.pull = lead; u.warm = 2; led += 1 }
    }
    let mut nets: Vec<usize> = q.traces.iter().map(|t| t.net).collect(); nets.sort(); nets.dedup();
    println!("planned {} nets: {laid} laid as planned, {led} lead the first search, {} not used", nets.len(), nets.len() - laid - led);
    if led > 0 { println!("planned, but not laid: {} with a way that is none on this grid, {} not free, {} not in one piece, {} with a loop, {} narrower than asked for", why[0], why[1], why[2], why[3], why[4]) }
    // a supply that is taken over whole keeps its further tracks, and all of them stay where they are until the supplies are looked at again
    let hold = |us: &mut Vec<Unit>, more: Vec<(usize, Unit)>| { let mut nets = std::collections::HashSet::new(); for (i, mut u) in more { while e.amiss(&u) > 0 { let Some(c) = e.down(u.cls, u.net) else { break }; u.cls = c } if us[i].paths.is_empty() || us[i].sealed > 0 || us[i].warm == 2 || e.amiss(&u) > 0 { continue } nets.insert(i); us[i].stay = true; us[i].plan = true; us.push(u) }
        if !nets.is_empty() { println!("planned: {} supplies keep the further tracks beside their first one", nets.len()) } };
    let share = laid as f32 / all.max(1) as f32; let many = us.iter().filter(|u| !u.plane && !u.fixed && !u.stay && u.terms.len() > 1).count(); if !on || laid <= led || (laid + led) * 2 <= many { hold(us, more); return (share, false) }
    for u in us.iter_mut().filter(|u| !u.plane && !u.fixed && !u.stay) { u.warm = 0; u.plan = false; u.pull.clear(); u.paths.clear(); u.vias.clear(); u.sealed = if u.terms.len() > 1 { 1 } else { 0 } }
    for (i, v, beside) in parts { let u = &mut us[i]; u.vias = v.iter().flat_map(|p| e.changes(p)).collect(); u.vias.sort(); u.vias.dedup(); u.sealed = (v.len() + 1 < u.terms.len()) as _; u.paths = v; if !beside.is_empty() { u.lead_rows(e, beside) } }
    println!("the earlier board goes on: {} connections open in it, the search is left out", us.iter().filter(|u| !u.plane && !u.fixed && !u.stay).map(|u| e.missing(u)).sum::<usize>()); hold(us, more); (share, true)
}
impl Unit {
    /// Takes over the further vias an earlier result has at the layer changes of this supply.
    fn lead_rows(&mut self, e: &Eng, beside: Vec<Vec<u32>>) { for p in beside { self.vias.extend(e.changes(&p)); self.paths.push(p) } self.vias.sort(); self.vias.dedup(); self.rows = true; self.fewest = e.fewest(self) }
}
/// The further vias of an earlier result, as Eng::add_rows() writes them: from a layer change of the tree to the via on one layer and back
/// on the other. `all` are the ways of the earlier result, `tree` those that join the pads.
fn row_ways(e: &Eng, all: &[Vec<u32>], tree: &[Vec<u32>]) -> Vec<Vec<u32>> {
    let n = e.n as u32; let mut nb: HashMap<u32, Vec<u32>> = HashMap::new(); for w in all.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] / n == w[1] / n && w[0] != w[1]) { nb.entry(w[0]).or_default().push(w[1]); nb.entry(w[1]).or_default().push(w[0]) }
    let mut main: Vec<(u32, Vec<u32>)> = vec![]; for p in tree { for w in p.windows(2).filter(|w| w[0] / n != w[1] / n) { let (k, mut l) = (w[0] % n, vec![w[0] / n, w[1] / n]); if let Some(m) = main.iter_mut().find(|m| m.0 == k) { m.1.append(&mut l) } else { main.push((k, l)) } } } for m in main.iter_mut() { m.1.sort(); m.1.dedup() }
    let mut rest: Vec<u32> = all.iter().flat_map(|p| e.changes(p)).filter(|k| !main.iter().any(|m| m.0 == *k)).collect(); rest.sort(); rest.dedup();
    // the way between two vias over the tracks of one layer, no longer than a row reaches
    let way = |l: u32, a: u32, b: u32| -> Option<Vec<u32>> { let (a, b) = (l * n + a, l * n + b); let mut from = HashMap::from([(a, a)]); let mut edge = vec![a]; for _ in 0..(4. / e.p) as usize { let mut next = vec![];
            for m in edge { for &x in nb.get(&m).map_or(&[][..], |v| v) { if !from.contains_key(&x) { from.insert(x, m); next.push(x) } } }
            if from.contains_key(&b) { let (mut m, mut w) = (b, vec![b]); while m != a { m = from[&m]; w.push(m) } w.reverse(); return Some(w) } edge = next } None };
    let far = |a: u32, b: u32| { let (p, q) = (e.xy(a as usize), e.xy(b as usize)); (p[0] - q[0]).hypot(p[1] - q[1]) }; let mut out = vec![];
    for k in rest { let mut near: Vec<&(u32, Vec<u32>)> = main.iter().collect(); near.sort_by(|a, b| far(a.0, k).total_cmp(&far(b.0, k)));
        for (v, layers) in near { if far(*v, k) > 4. { break } let ways: Vec<Vec<u32>> = layers.iter().filter_map(|&l| way(l, *v, k)).collect(); if ways.len() < layers.len() || ways.len() < 2 { continue }
            for l in &ways[1..] { let mut p = ways[0].clone(); p.extend(l.iter().rev()); out.push(p) } break } }
    out
}
/// how many pieces the pads of a net are in with these ways
fn split(terms: &[Vec<u32>], paths: &[Vec<u32>]) -> usize {
    let mut up: Vec<usize> = (0..terms.len() + paths.len()).collect(); let mut at: HashMap<u32, usize> = HashMap::new();
    fn top(up: &mut [usize], mut i: usize) -> usize { while up[i] != i { up[i] = up[up[i]]; i = up[i] } i }
    for (i, v) in terms.iter().chain(paths).enumerate() { for &m in v { if let Some(&j) = at.get(&m) { let (a, b) = (top(&mut up, i), top(&mut up, j)); up[a.max(b)] = a.min(b) } else { at.insert(m, i); } } }
    let mut v: Vec<usize> = (0..terms.len()).map(|i| top(&mut up, i)).collect(); v.sort(); v.dedup(); v.len().max(1)
}
/// Laid ways as one path for each pad that joins the others, which is how the search lays them and how open connections are counted:
/// from the pads joined so far along the ways to the nearest pad that is not
fn branches(terms: &[Vec<u32>], paths: &[Vec<u32>]) -> Vec<Vec<u32>> { branches_by(terms, paths, &|_, _| 1) }
fn edge(w: &[u32]) -> (u32, u32) { (w[0].min(w[1]), w[0].max(w[1])) }
/// As branches(), where a step from one node to the next may count as more than one.
fn branches_by(terms: &[Vec<u32>], paths: &[Vec<u32>], steps: &dyn Fn(u32, u32) -> u32) -> Vec<Vec<u32>> {
    let mut nb: HashMap<u32, Vec<u32>> = HashMap::new();
    for w in paths.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] != w[1]) { nb.entry(w[0]).or_default().push(w[1]); nb.entry(w[1]).or_default().push(w[0]) }
    let pad: HashMap<u32, usize> = terms.iter().enumerate().flat_map(|(i, t)| t.iter().map(move |&m| (m, i))).collect();
    let (mut joined, mut out) = (vec![false; terms.len()], vec![]);
    for s in 0..terms.len() { if joined[s] { continue } joined[s] = true; let mut tree: Vec<u32> = terms[s].clone();
        loop { let mut from: HashMap<u32, (u32, u32)> = tree.iter().map(|&m| (m, (0, m))).collect(); let mut hit = None; let mut nr = 0u32;
            let mut todo: std::collections::BinaryHeap<std::cmp::Reverse<(u32, u32, u32)>> = tree.iter().filter(|m| nb.contains_key(m)).map(|&m| { nr += 1; std::cmp::Reverse((0, nr, m)) }).collect();
            while let Some(std::cmp::Reverse((d, _, m))) = todo.pop() { if from[&m].0 < d { continue } if let Some(&i) = pad.get(&m) { if !joined[i] { hit = Some((m, i)); break } }
                for &b in nb.get(&m).map_or(&[][..], |v| v) { let d = d + steps(m, b); if from.get(&b).map_or(true, |f| d < f.0) { from.insert(b, (d, m)); nr += 1; todo.push(std::cmp::Reverse((d, nr, b))) } } }
            let Some((mut m, i)) = hit else { break }; let mut way = vec![m]; while from[&m].1 != m { m = from[&m].1; way.push(m) } way.reverse();
            joined[i] = true; tree.extend(&way); tree.extend(&terms[i]); out.push(way) } }
    out
}

/// The nodes within `r` of a box.
fn every(e: &Eng, b: [f32; 4], r: f32, f: &mut dyn FnMut(usize, P2)) { let (x0, y0, x1, y1) = e.window(b, r); for y in y0..=y1 { for x in x0..=x1 { let k = y * e.nx + x; f(k, e.xy(k)) } } }
/// The nodes around a pad with their distance from it. -> how many
fn near_pad(e: &Eng, d: &Pad, r: f32, f: &mut dyn FnMut(usize, P2, f32)) -> u64 { let mut c = 0u64;
    // a drilled pad keeps the whole box: its hole counts from its middle, whatever the outline
    if d.hole > 0. { every(e, d.bb, r, &mut |k, p| { c += 1; f(k, p, dist(&d.poly, p)) }) } else { nearby(e, &d.poly, d.bb, r, &mut |k, p, dd| { c += 1; f(k, p, dd) }) } c }
/// Nearer than `r` to an edge of the board, or outside it.
fn off_board(q: &Input, p: P2, r: f32) -> bool { !inside(&q.loops[0], p) || q.loops.iter().any(|l| rim(l, p) < r - EPS) || q.loops[1..].iter().any(|l| inside(l, p)) }
/// What stands on the board before a track is laid, for tracks of half width `hs` (per layer) and clearance `cl`: which net each node is left to.
fn still(qr: &Input, er: &Eng, slr: &[usize], (hs, cl): (&[f32], f32), m: &mut [u16]) -> u64 {
    let mut each: Vec<f32> = vec![]; for &h in hs { if !each.contains(&h) { each.push(h) } }
    each.iter().map(|&h| still_on(qr, er, &(0..slr.len()).filter(|&l| hs[l] == h).map(|l| (l, slr[l])).collect::<Vec<_>>(), (h, cl), m)).sum()
}
/// The same for one half width, on the layers (place in the maps, layer of the board) that have it.
fn still_on(qr: &Input, er: &Eng, ls: &[(usize, usize)], (h, cl): (f32, f32), m: &mut [u16]) -> u64 {
    let (n, nx, bb, plain, mut count) = (er.n, er.nx, bbox(&qr.loops[0]), upright(qr), 0u64); let diag = qr.grid * qr.grid / 2.; let _ = nx;
    let each = |b: [f32; 4], r: f32, f: &mut dyn FnMut(usize, P2)| every(er, b, r, f); // a slanting track passes a corner of the board between two nodes, there it is nearer than at either
    let edge = |p: P2, r: f32| off_board(qr, p, r) || qr.loops.iter().flatten().any(|c| { let (x, y) = (c[0] - p[0], c[1] - p[1]); x * x + y * y < r * r + diag - EPS });
    for k in 0..n { let p = er.xy(k); let far = plain && p[0] > bb[0] + 3. && p[0] < bb[2] - 3. && p[1] > bb[1] + 3. && p[1] < bb[3] - 3.; if !far && edge(p, qr.edge + h) { for &(l, _) in ls { m[l * n + k] = WALL } } }
    for d in &qr.pads { let id = if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 }; let cl = qr.nets.get(d.net).map_or(cl, |t| t.cl.max(cl));      // the larger clearance of the two nets counts
        // The clearance is exact, as between two tracks of the engine: a node that keeps it is free. Only in the thin shell
        // behind it a step to a free neighbour can still pass a corner too closely: there the step itself is measured.
        let (r0, r) = (h + cl, ((h + cl).powi(2) + diag).sqrt()); let rh2 = ((d.hole / 2. + qr.hc + h).powi(2) + diag).sqrt();
        let pinch = |p: P2| (0..8).any(|i| { let t = [p[0] + DX[i] as f32 * qr.grid, p[1] + DY[i] as f32 * qr.grid]; dist(&d.poly, t) >= r0 - EPS && poly_seg(&d.poly, p, t) < r0 - EPS });
        count += near_pad(er, d, r.max(rh2), &mut |k, p, dd| { let hole = d.hole > 0. && {      // a thin ring does not keep a track off the hole in it
            let (lim, w) = (qr.hc + h - EPS, drill(d, p, p)); w < lim || w < lim + qr.grid && (0..8).any(|i| { let t = [p[0] + DX[i] as f32 * qr.grid, p[1] + DY[i] as f32 * qr.grid]; drill(d, t, t) >= lim && drill(d, p, t) < lim }) }; let near = dd < r0 - EPS || dd < r - EPS && pinch(p);
            for &(l, g) in ls { if (d.mask >> g & 1 == 1 && near) || hole { Eng::put(&mut m[l * n + k], id) } } }) }
    for a in &qr.areas { if a.notrack { let c = h.hypot(0.7072 * qr.grid); /* a slanted step cuts a corner between two points */ each(a.bb, c, &mut |k, p| if dist(&a.poly, p) < h || a.poly.iter().any(|v| (v[0] - p[0]).hypot(v[1] - p[1]) < c) { for &(l, g) in ls { if a.mask >> g & 1 == 1 { m[l * n + k] = WALL } } }) } }
    // a window in the mask: no copper of another net may lie bare in it, so no track of another net reaches into it
    for o in &qr.opens { let id = if o.net == usize::MAX { WALL } else { (o.net + 1) as u16 }; let r = (h * h + diag).sqrt();
        let pinch = |p: P2| (0..8).any(|i| { let t = [p[0] + DX[i] as f32 * qr.grid, p[1] + DY[i] as f32 * qr.grid]; dist(&o.poly, t) >= h - EPS && poly_seg(&o.poly, p, t) < h - EPS });
        each(o.bb, r, &mut |k, p| { let dd = dist(&o.poly, p); if dd < h - EPS || dd < r - EPS && pinch(p) { for &(l, g) in ls { if o.mask >> g & 1 == 1 { Eng::put(&mut m[l * n + k], id) } } } }) }
    count
}
/// Where a track of class `c` may leave a pad as one of class `escape`. The full-width static map stays as it is.
fn necks(q: &Input, e: &Eng, sl: &[usize], (st, slim): (&[u16], &[u16]), (r, cl): (f32, f32), c: usize, pads: &dyn Fn(&Pad) -> bool, shared: &mut std::collections::HashSet<(usize, usize, u16)>) -> Vec<u16> {
    let mut mask = vec![FREE; sl.len() * e.n];
    let nr = 1.2f32.max(r + cl + 0.3);
    for d in q.pads.iter().filter(|d| d.net != usize::MAX && pads(d)) {
        let id = (d.net + 1) as u16;
        every(e, d.bb, nr, &mut |k, p| if dist(&d.poly, p) < nr {
            for (l, &g) in sl.iter().enumerate() {
                if d.mask >> g & 1 == 0 && d.hole == 0. { continue }
                let i = l * e.n + k;
                if st[i] == FREE || st[i] == id { continue }
                if slim[i] != FREE && slim[i] != id { continue }
                if mask[i] == FREE || mask[i] == id {
                    mask[i] = id;
                } else {
                    if mask[i] != WALL { shared.insert((c, i, mask[i])); }
                    shared.insert((c, i, id));
                    mask[i] = WALL;
                }
            }
        })
    }
    mask
}
/// The step of track width that carries what `w` mm do.
fn snap(w: f32) -> f32 { STEPS.iter().copied().find(|v| *v >= w - 1e-3).unwrap_or((w - 1e-3).ceil()) }
/// The current a pad of a supply takes: a pad of a main part its share of the whole, any other its share of what all pads but those of
/// the first main part take, by their copper.
fn pin_amps(q: &Input, t: &Net, p: usize) -> f32 { let area = |v: &[usize]| v.iter().map(|&p| parea(&q.pads[p].poly)).sum::<f32>(); let mains = main_parts(q, t);
    match mains.iter().find(|m| m.1.contains(&p)) { Some(m) => t.amps * area(&[p]) / area(&m.1),
        None => t.amps * (area(&[p]) / (area(&t.pads) - mains.first().map_or(0., |m| area(&m.1))).max(area(&[p]))).min(1.) } }
/// The track a current needs on a layer: inside a board and in thin copper more than outside.
fn track_need(q: &Input, l: usize, amps: f32) -> f32 { width(amps, q.layers[l].oz, l != 0 && l + 1 != q.layers.len(), q.rise) }
/// The next narrower class: on no layer wider, on one at least narrower, with no less clearance. `c` itself where there is none.
fn next_down(ws: &[(f32, f32)], on: &[Vec<f32>], c: usize) -> usize {
    let all = |k: usize| on[k].iter().sum::<f32>();
    (0..ws.len()).filter(|&k| on[k].iter().zip(&on[c]).all(|(a, b)| *a < b + 1e-4) && on[k].iter().zip(&on[c]).any(|(a, b)| *a < b - 1e-4) && ws[k].1 >= ws[c].1 - 1e-4)
        .max_by(|&a, &b| ws[a].0.total_cmp(&ws[b].0).then(all(a).total_cmp(&all(b))).then(ws[b].1.total_cmp(&ws[a].1))).unwrap_or(c)
}
/// Of the layers a track runs on the one where it lacks the most: (what it needs there, what it has).
fn weakest(e: &Eng, u: &Unit, need: &dyn Fn(usize) -> f32) -> (f32, f32) {
    let mut on: Vec<usize> = u.paths.iter().flat_map(|p| p.windows(2)).filter(|w| w[0] as usize / e.n == w[1] as usize / e.n).map(|w| w[0] as usize / e.n).collect(); on.sort(); on.dedup();
    if on.is_empty() { on = (0..e.nl).collect() }
    on.into_iter().map(|l| (need(l), e.on[u.cls][l] * 2.)).max_by(|a, b| (a.0 / a.1).total_cmp(&(b.0 / b.1))).unwrap()
}
/// How the current splits over tracks that run beside each other from end to end: by what each conducts, which is its width and copper over
/// its length on every layer it uses. A net of many pins counts with the whole of its tree.
fn shares(q: &Input, e: &Eng, sl: &[usize], g: &[&Unit]) -> Vec<f32> {
    let good: Vec<f32> = g.iter().map(|u| { let r: f32 = u.paths.iter().filter(|p| !e.aside(p)).flat_map(|p| p.windows(2)).filter(|w| w[0] as usize / e.n == w[1] as usize / e.n).map(|w| { let l = w[0] as usize / e.n; let (a, b) = (e.xy(w[0] as usize % e.n), e.xy(w[1] as usize % e.n)); (a[0] - b[0]).hypot(a[1] - b[1]) / (e.on[u.cls][l] * q.layers[sl[l]].oz).max(1e-6) }).sum(); 1. / r.max(1e-6) }).collect();
    let all: f32 = good.iter().sum(); good.iter().map(|x| x / all).collect()
}
/// Whether these tracks carry `amps` together: they have the width of one track that would, for tracks close to each other heat each other
/// (IPC-2221 counts them as one), and each has its share in width on its layers and in vias at each layer change.
fn carried(q: &Input, e: &Eng, sl: &[usize], g: &[&Unit], amps: f32) -> bool {
    let need = &e.asks[g[0].net].0; if (0..e.nl).any(|l| g.iter().map(|u| e.on[u.cls][l] * 2.).sum::<f32>() < need[l] - 0.05) { return false }
    g.iter().zip(shares(q, e, sl, g)).all(|(u, s)| { let (need, has) = weakest(e, u, &|l| track_need(q, sl[l], amps * s)); has > need - 0.05 && (u.vias.is_empty() || e.fewest(u) >= via_full(amps * s, q.per_via(u.net))) })
}
/// A supply that finds no way at its full width, as between the pins of a plug that stand closer than that, gets further tracks from end to
/// end beside the first, on other layers or other ground. Each is as wide as is still lacking or as fits, thinner nets make way, and
/// none costs a connection. What cannot be laid whole is left out. -> (how many supplies lacked something, how many carry their current now)
fn twins(q: &Input, e: &mut Eng, us: &mut Vec<Unit>, sl: &[usize], threads: usize, until: Instant) -> (usize, usize) {
    let every = |us: &[Unit], i: usize| us[i..=i].iter().chain(us.iter().filter(|u| u.twin && u.net == us[i].net)).cloned().collect::<Vec<Unit>>();
    let holds = |e: &Eng, us: &[Unit], i: usize| { let g = every(us, i); g.len() > 1 && carried(q, e, sl, &g.iter().collect::<Vec<_>>(), q.nets[us[i].net].amps) };
    let mut poor: Vec<usize> = (0..us.len()).filter(|&i| { let u = &us[i]; u.sealed == 0 && !u.stay && !u.seam && !u.twin && !u.limb && u.mate == usize::MAX && u.lay == 0 && u.cap.is_none() && u.terms.len() > 1 && e.lack(u) > 0 && !holds(e, us, i) }).collect(); let all = poor.len(); if all == 0 { return (0, 0) }
    // the lightest first: what it lacks fits soonest
    poor.sort_by(|&a, &b| q.nets[us[a].net].amps.total_cmp(&q.nets[us[b].net].amps).then(us[a].len.total_cmp(&us[b].len)));
    let (was, pairs, trade) = (e.pres, std::mem::replace(&mut e.pairs, false), std::mem::replace(&mut e.trade, false)); e.hurry(); e.kept = [&e.occ, &e.ov, &e.oh].map(|m| m.iter().map(|v| atoms(v.len())).collect());
    let mut th: Vec<Thr> = (0..threads.min(8)).map(|k| { let mut t = Thr::new(e); t.who = k as u32 + 1; t.end = Some(until); t }).collect(); let mut done = 0;
    for _ in 0..3 { if Instant::now() > until || poor.is_empty() { break } let first = us.len();
        // the further track of each: its class if all of them were as long as each other, and the narrower ones after it
        let mut plan: Vec<(usize, Vec<usize>)> = vec![];
        for &i in &poor { let net = us[i].net; let amps = q.nets[net].amps; let g: Vec<&Unit> = us.iter().filter(|u| u.net == net && !u.plane && !u.limb && u.sealed == 0).collect(); let top = e.asks[net].2; let mut all = vec![top]; let mut c = top; while let Some(d) = e.down(c, net) { all.push(d); c = d }
            let has: f32 = g.iter().map(|u| e.cls[u.cls].0).sum(); let first = all.iter().rposition(|&c| (0..e.nl).all(|l| (e.on[c][l] + g.iter().map(|u| e.on[u.cls][l]).sum::<f32>()) * 2. > e.asks[net].0[l] - 0.05)).unwrap_or(0);
            let part = (e.cls[all[first]].0 / (e.cls[all[first]].0 + has)).clamp(0.1, 1.); let terms = heavy_ends(q, e, &us[i]); let len = us[i].len; let ways: Vec<usize> = all[first..].iter().copied().take(6).collect();
            plan.push((us.len(), ways.clone())); us.push(Unit { net, cls: ways[0], terms, len, sealed: 1, twin: true, part, mate: usize::MAX, label: format!("{} track {}", q.nets[net].name, g.len() + 1), ..Default::default() }) }
        // where the supply's own copper lies already it would add nothing: from the middle of one track to the middle of the other it takes half of both
        let own: Vec<Vec<(u32, f32)>> = plan.iter().map(|&(i, _)| us.iter().filter(|u| u.net == us[i].net && u.sealed == 0 && !u.plane && !u.limb).flat_map(|u| u.paths.iter().flatten().map(|&m| (m, e.on[u.cls][m as usize / e.n])).collect::<Vec<_>>()).collect()).collect();
        for pres in [30f32, 10., 3.] { if Instant::now() > until { break } e.pres = pres; let next = AtomicUsize::new(0);
            let slots: Vec<Slot> = us.iter_mut().map(std::sync::RwLock::new).collect(); let (e, slots, plan, own, next) = (&*e, &slots, &plan, &own, &next);
            std::thread::scope(|s| for t in th.iter_mut() { s.spawn(move || while Instant::now() < until { let j = next.fetch_add(1, Relaxed); let Some((i, ways)) = plan.get(j) else { break };
                for &c in ways { { let mut u = slots[*i].write().unwrap(); if u.sealed == 0 { break } u.bar = off(e, &own[j], c, u.net, &u.terms); u.cls = c }
                    t.pops = 0; t.late = false; t.most = (LOOK * 0.5 * (0.1 / e.p).powi(2)) as u64; t.near = false; (t.full, t.rows) = (c, 1); let ok = e.push(t, slots, *i, 24); (t.full, t.rows) = (0, 0); if ok || t.late { break } } }); }) }
        // two threads can lay copper on each other at the same moment: a further track gives way before a connection does
        for &(i, _) in &plan { us[i].bar = vec![]; if us[i].sealed == 0 && e.amiss(&us[i]) > 0 { us[i].sealed = 1 } if us[i].sealed > 0 && !us[i].paths.is_empty() { e.count(&us[i], false); let u = &mut us[i]; u.paths.clear(); u.vias.clear() } }
        us.retain(|u| !u.twin || u.sealed == 0);
        let got: std::collections::HashSet<usize> = us.get(first..).unwrap_or(&[]).iter().filter(|u| u.twin).map(|u| u.net).collect(); poor.retain(|&i| { let ok = holds(e, us, i); done += ok as usize; !ok && got.contains(&us[i].net) && every(us, i).len() < 5 });
    }
    e.kept = Default::default(); (e.pres, e.pairs, e.trade) = (was, pairs, trade); (all, done)
}
/// The ends of a supply between which its current runs: those at the pads of its main parts. The others, a sense line or a clamp, hang on
/// the first track. All of them where fewer than two parts are main ones.
fn heavy_ends(q: &Input, e: &Eng, u: &Unit) -> Vec<Vec<u32>> {
    let mains = main_parts(q, &q.nets[u.net]); if mains.len() < 2 { return u.terms.clone() } let pads: Vec<usize> = mains.into_iter().flat_map(|m| m.1).collect();
    let at: Vec<Vec<u32>> = u.terms.iter().filter(|t| t.iter().any(|&m| { let p = e.xy(m as usize % e.n); pads.iter().any(|&i| inside(&q.pads[i].poly, p)) })).cloned().collect(); if at.len() < 2 { u.terms.clone() } else { at }
}
/// The nodes a further track of class `c` keeps off, see Unit::bar. The ground at the net's own pads is free: there the tracks meet.
fn off(e: &Eng, own: &[(u32, f32)], c: usize, net: usize, terms: &[Vec<u32>]) -> Vec<u64> {
    let mut bar = vec![0u64; e.nl * e.n / 64 + 1]; let mut discs: HashMap<(usize, u32), Vec<(i32, i32)>> = HashMap::new();
    for &(m, half) in own { let (l, k) = (m as usize / e.n, m as usize % e.n); let (x, y) = ((k % e.nx) as i32, (k / e.nx) as i32); let d = discs.entry((l, (half * 1e3) as u32)).or_insert_with(|| disc(half + e.on[c][l], e.p));
        for &(a, b) in d.iter() { let (a, b) = (x + a, y + b); if a >= 0 && b >= 0 && a < e.nx as i32 && b < e.ny as i32 { let m = l * e.n + b as usize * e.nx + a as usize; if e.st[c][m] == (net + 1) as u16 { continue } bar[m >> 6] |= 1 << (m & 63) } } }
    for &m in terms.iter().flatten() { bar[m as usize >> 6] &= !(1u64 << (m & 63)) } bar
}
/// The tracks that carry the current of a supply in place of an area (`amps` of their unit) are laid as wide as it needs, or one step of
/// width less after the other, on ground that is free: no other net gives way. Where nothing wider fits the track stays as it is, and
/// widths() tells what it lacks. -> (how many, how many got wider, the widest)
fn widen(q: &Input, e: &mut Eng, us: &mut Vec<Unit>, sl: &[usize], base: &[usize], most: f32, until: Instant) -> (usize, usize, f32) {
    let want = |u: &Unit| -> Vec<f32> { sl.iter().map(|&l| snap(track_need(q, l, u.amps).min(most))).collect() }; let max = |v: &[f32]| v.iter().copied().fold(0f32, f32::max);
    // what a track may become: on no layer narrower than it is, on one at least wider, and one step after the other below what it needs
    let ways = |e: &Eng, u: &Unit| -> Vec<Vec<f32>> { let (w, now) = (want(u), &e.on[u.cls]); let top = max(&w); let mut v: Vec<Vec<f32>> = vec![];
        for s in STEPS.iter().copied().filter(|&s| s < top).chain([top]) { let x: Vec<f32> = w.iter().zip(now).map(|(&w, &h)| w.min(s).max(2. * h)).collect(); if x.iter().zip(now).any(|(&x, &h)| x > 2. * h + 1e-3) && !v.contains(&x) { v.push(x) } } v };
    let mut todo: Vec<usize> = (0..us.len()).filter(|&i| us[i].amps > 0. && us[i].sealed == 0).collect(); let (all, mut wider, mut top) = (todo.len(), 0, 0f32);
    todo.retain(|&i| !ways(e, &us[i]).is_empty()); todo.sort_by(|&a, &b| us[b].amps.total_cmp(&us[a].amps).then(a.cmp(&b)));
    let mut steps: Vec<(Vec<f32>, f32)> = vec![];
    for &i in &todo { let cl = q.nets[us[i].net].cl; for w in ways(e, &us[i]) { if !steps.contains(&(w.clone(), cl)) { steps.push((w, cl)) } } }
    steps.sort_by(|a, b| max(&b.0).total_cmp(&max(&a.0)).then(b.0.iter().sum::<f32>().total_cmp(&a.0.iter().sum::<f32>())).then(a.1.total_cmp(&b.1)));
    for (on, cl) in steps {
        if todo.is_empty() || Instant::now() > until { break }
        let now: Vec<usize> = todo.iter().copied().filter(|&i| (q.nets[us[i].net].cl - cl).abs() < 1e-4 && ways(e, &us[i]).contains(&on)).collect(); let Some(&one) = now.first() else { continue };
        let nets: std::collections::HashSet<usize> = now.iter().map(|&i| us[i].net).collect(); let (c, slim) = (e.cls.len(), base[us[one].net]); let w = max(&on); let half: Vec<f32> = on.iter().map(|w| w / 2.).collect();
        let mut st = vec![FREE; e.nl * e.n]; still(q, e, sl, (&half, cl), &mut st);
        let mut shared = Default::default(); let neck = necks(q, e, sl, (&st, &e.st[slim]), (w / 2., cl), c, &|d| nets.contains(&d.net), &mut shared); e.shared_neck.extend(shared);
        if e.add_class((w / 2., cl), half, st, neck, slim, us).is_none() { continue }
        let mut used = false;
        for i in now {
            let was = us[i].clone(); e.count(&was, false); let u = &mut us[i];
            u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear(); u.cls = c; u.alt = None; u.sealed = 1; u.rows = false;
            if e.fresh(us, vec![i], 1, until) == 1 { used = true; wider += 1; top = top.max(w); todo.retain(|&k| k != i) } else { us[i] = was; e.count(&us[i], true) }
        }
        if !used { e.drop_class(us) }
    }
    (all, wider, top)
}

fn main() {
    let av: Vec<String> = env::args().collect(); let opt = |k: &str, d: f64| av.iter().find_map(|a| a.strip_prefix(&format!("{k}=")).and_then(|v| v.parse().ok())).unwrap_or(d);
    if av.len() < 3 { refuse("use: autoroute INPUT OUTPUT [threads=N] [secs=N] [seed=N]") }
    let t0 = Instant::now(); let mut q = load(&av[1]); if opt("yard", 0.) > 0. { q.passing() }
    if q.loops.is_empty() { refuse("the input has no outline") }
    if q.loops[0].len() < 3 { refuse("the outline of the input has fewer than three corners") }
    if !q.layers.iter().any(|l| l.kind == b'S') { refuse("the input has no layer for tracks") }
    let cores = std::thread::available_parallelism().map(|v| v.get()).unwrap_or(4); let threads = opt("threads", (cores * 5 / 8) as f64).max(1.) as usize; let secs = opt("secs", 300.); let until = t0 + std::time::Duration::from_secs_f64(secs); let iters = opt("iters", 400.) as usize;
    // nothing to lay: with no net at all (a scope whose nets are all left out) the narrowest track would be endlessly wide
    if q.nets.iter().all(|n| n.kind == b'F') { std::fs::write(&av[2], "").unwrap(); println!("result conflicts 0 sealed 0 blind 0 rule_errors 0 open 0 width_short 0 tracks 0 vias 0 length 0 mm areas 0 time 0.0 s stopped 0"); return }
    let bb = bbox(&q.loops[0]); let nn = q.nets.len(); let sl: Vec<usize> = (0..q.layers.len()).filter(|&i| q.layers[i].kind == b'S').collect(); let pl: Vec<usize> = (0..q.layers.len()).filter(|&i| q.layers[i].kind == b'P').collect(); let last = q.layers.len() - 1; let inner = |l: usize| l != 0 && l != last;
    // which nets get an area on the planes, and the track width of the others
    let ground = (0..nn).filter(|&i| q.nets[i].kind == b'G').max_by_key(|&i| q.nets[i].pads.len());
    let role: Vec<u8> = q.nets.iter().enumerate().map(|(i, n)| match n.kind { b'E' => b'E', b'G' if !pl.is_empty() => if Some(i) == ground { b'0' } else { b'G' }, b'P' if n.amps >= 0.3 && pl.len() > 1 => b'P', b'P' if n.amps == 0. => b'O', b'F' => b'F', _ => b'S' }).collect();
    let wide_board = q.pads.len() >= WIDE;
    // a further layer of a net is a plane that no other group of areas uses, and the net has an area already
    let free: Vec<&str> = (1..pl.len()).filter(|&j| !supplies_on(&pl, j)).map(|j| q.layers[pl[j]].name.as_str()).collect();
    for &(i, l) in &q.more {
        if !matches!(role[i], b'G' | b'P') { stated(&format!("[power] area_layers of {}: the net has no area of its own that a further layer could widen (pour = true)", q.nets[i].name)) }
        if !free.contains(&q.layers[l].name.as_str()) { stated(&format!("[power] area_layers of {}: {} is not a free plane layer (not a plane, or the areas of the supplies or the grounds lie there); free: {}", q.nets[i].name, q.layers[l].name, if free.is_empty() { "none".into() } else { free.join(", ") })) }
    }
    // per layer: an inner layer or thin copper needs a wider track, and that is no reason to lay it as wide everywhere
    let need_on = |i: usize, l: usize| -> f32 { let n = &q.nets[i]; let w = track_need(&q, sl[l], n.amps).max(n.w); let w = if role[i] == b'O' { w.max(0.5) } else { w }; if wide_board { w.min(BROAD.max(n.w)) } else { w } };
    let need = |i: usize| -> f32 { (0..sl.len()).map(|l| need_on(i, l)).fold(0., f32::max) };
    let heavy: Vec<String> = (0..nn).filter(|&i| q.nets[i].kind == b'P' && role[i] == b'S').map(|i| (width(q.nets[i].amps, 1., false, q.rise), need(i), i)).filter(|w| w.0 > 1.).map(|w| format!("{} {:.1} mm of {:.1}", q.nets[w.2].name, w.1, w.0)).collect();
    if !heavy.is_empty() { println!("CHECK: {} planes, so these supplies are laid as tracks and not as areas: {}", pl.len(), heavy.join(", ")) }
    let mut ws: Vec<(f32, f32)> = vec![]; let mut on: Vec<Vec<f32>> = vec![];
    // track widths come in steps; above the last step every whole mm is one, so no width is cut off
    // A net with layers of its own or a limit of vias has its width for a reason, a resistance or a current: it keeps it to the letter
    let very: Vec<f32> = q.nets.iter().filter(|n| n.kind != b'F' && (n.cap.is_some() || n.lay != 0)).map(|n| n.w).chain(q.nets.iter().filter(|n| n.side > 0.).map(|n| n.side.max(n.least))).collect();
    let snap = |w: f32| if very.iter().any(|v| (v - w).abs() < 1e-4) { w } else { snap(w) };
    let base = q.nets.iter().filter(|n| n.kind != b'F').fold((f32::MAX, 0f32), |b, n| (b.0.min(n.w), b.1.max(n.cl)));
    let step = |w: f32| -> f32 { if w <= base.0 + 1e-3 { base.0 } else { snap(w) } };
    let mut shape = |w: Vec<f32>, cl: f32| -> usize { let h: Vec<f32> = w.iter().map(|&w| step(w) / 2.).collect();
        (0..ws.len()).find(|&c| on[c].iter().zip(&h).all(|(a, b)| (a - b).abs() < 1e-4) && (ws[c].1 - cl).abs() < 1e-4).unwrap_or_else(|| { ws.push((h.iter().copied().fold(0., f32::max), cl)); on.push(h); ws.len() - 1 }) };
    let mut class = |w: f32, cl: f32| -> usize { shape(vec![w; sl.len()], cl) };
    let thin = class(base.0, base.1); class(0.3f32.max(base.0), base.1);        // the last step above thin of every ladder
    // only nets laid as tracks get a class of their own: every class is one more map to keep
    // the thin track of a net has the net's own clearance: with the widest clearance of the board, one net that asks for a wide gap
    // left the small pads of every area net without a grid point. A net laid as areas leaves its pads thin or, at a large pad, wide
    // and never thinner than a custom rule lets the net be
    let pt: Vec<usize> = (0..nn).map(|i| if role[i] == b'F' { thin } else { class(base.0.max(q.nets[i].least), q.nets[i].cl) }).collect();
    let pw: Vec<usize> = (0..nn).map(|i| if matches!(role[i], b'0' | b'G' | b'P') { class(0.3f32.max(base.0).max(q.nets[i].least), q.nets[i].cl) } else { pt[i] }).collect();
    let ps: Vec<usize> = (0..nn).map(|i| if q.nets[i].side > 0. && matches!(role[i], b'S' | b'O') { class(q.nets[i].side.max(q.nets[i].least), q.nets[i].cl) } else { usize::MAX }).collect();
    let wants = |i: usize| -> Vec<f32> { (0..sl.len()).map(|l| step(need_on(i, l))).collect() };
    let ncls: Vec<usize> = (0..nn).map(|i| if matches!(role[i], b'S' | b'O') { shape(wants(i), q.nets[i].cl) } else { pt[i] }).collect();
    // below every wide class the steps down to the thin one, with its clearance: a track that finds no way at its width, or stays in
    // conflict, gives up one step at a time and not all of its width at once
    for i in (0..nn).filter(|&i| matches!(role[i], b'S' | b'O')) { for &s in STEPS.iter().rev() { if s < snap(need(i)) - 1e-3 && s > 0.3f32.max(base.0) + 1e-3 { shape(wants(i).iter().map(|w| w.min(s)).collect(), q.nets[i].cl); } } }
    // Keep more copper at wide-track escapes. A neck keeps the clearance of its class.
    let fraction = opt("neck", 0.34).clamp(0.,1.) as f32;
    if fraction > 0. { let mut gaps: Vec<f32> = vec![base.1]; for n in q.nets.iter().filter(|n| n.kind != b'F') { if !gaps.iter().any(|g| (g - n.cl).abs() < 1e-4) { gaps.push(n.cl) } } for g in gaps { shape(vec![0.2; sl.len()], g); } }
    let neck_cls: Vec<usize> = ws.iter().enumerate().map(|(c, &(r, cl))| {
        let asked = (0..nn).filter(|&i| q.nets[i].least <= 2.*r + EPS && (pt[i] == c || pw[i] == c || need(i) >= 2.*r - EPS)).map(|i| q.nets[i].least).fold(0f32, f32::max);
        let floor = (2.*r*fraction).min(0.3).max(base.0).max(asked);
        (0..ws.len()).filter(|&k| on[k].iter().zip(&on[c]).all(|(a, b)| a*2. >= floor - EPS && *a < b + 1e-4) && ws[k].1 >= cl - EPS)
            .min_by(|&a,&b| ws[a].0.total_cmp(&ws[b].0).then(ws[a].1.total_cmp(&ws[b].1))).unwrap_or(c)
    }).collect();
    let lower: Vec<usize> = (0..ws.len()).map(|c| next_down(&ws, &on, c)).collect();
    // the layers a current needs one width on: outside and inside, and per weight of the copper
    let mut kinds: Vec<(bool, f32)> = vec![]; let mut lg: Vec<usize> = sl.iter().map(|&l| { let k = (inner(l), q.layers[l].oz); kinds.iter().position(|x| *x == k).unwrap_or_else(|| { kinds.push(k); kinds.len() - 1 }) }).collect();
    let uneven = on.iter().any(|v| v.iter().any(|w| (w - v[0]).abs() > 1e-4)); if !uneven && !q.nets.iter().any(|n| n.amps > 0.) { lg.fill(0) }
    // every via size and clearance is one more via map: the board's own with the widest clearance first, then each other a net asks
    // for. A via keeps its own net's clearance, or the wider one of the net it stands beside: never the widest of the board
    let mut vs = vec![(q.vd / 2., q.vh / 2., base.1)]; let nvk: Vec<usize> = (0..nn).map(|i| { let v = (q.rv(i), q.rh(i), if role[i] == b'F' { base.1 } else { q.nets[i].cl }); vs.iter().position(|c| (c.0 - v.0).abs() < 1e-4 && (c.1 - v.1).abs() < 1e-4 && (c.2 - v.2).abs() < 1e-4).unwrap_or_else(|| { vs.push(v); vs.len() - 1 }) }).collect();
    let mut e = Eng::layered(bb, q.grid, ws, on, lg, vs, q.hh, opt("via", 45.) as f32); e.nvk = nvk; e.seed = opt("seed", 1.) as u32; e.lower = lower; e.least = q.nets.iter().map(|n| n.least).collect(); e.thin = thin; if q.pads.len() >= WIDE { e.hurry() } if q.pads.len() >= WIDE { e.far = FAR / q.grid } e.names = sl.iter().map(|&g| q.layers[g].name.clone()).collect(); e.neck_cls = neck_cls;
    e.asks = (0..nn).map(|i| if matches!(role[i], b'S' | b'O') && q.nets[i].amps > 0. { ((0..sl.len()).map(|l| need_on(i, l)).collect(), via_need(q.nets[i].amps, q.per_via(i)), ncls[i], 0) } else { (vec![], 0, 0, 0) }).collect();
    for i in 0..nn { let a = &e.asks[i]; if a.1 < 2 { continue } let (mut c, share) = (a.2, a.0.iter().map(|w| w / a.1 as f32).collect::<Vec<_>>()); while let Some(d) = e.down(c, i) { if (0..sl.len()).any(|l| e.on[d][l] * 2. < share[l] - EPS) { break } c = d } e.asks[i].3 = c }
    e.pitch = q.nets.iter().enumerate().map(|(i, _)| (2. * q.rh(i) + q.hh).max(2. * q.rv(i) + 0.05)).fold(0f32, f32::max).min(VIA_PITCH).max(q.nets.iter().enumerate().map(|(i, _)| 2. * q.rh(i) + q.hh).fold(0f32, f32::max));
    let (n, nx) = (e.n, e.nx);
    // 1 static maps
    let seen = AtomicU64::new(0);
    { let (cls, on) = (e.cls.clone(), e.on.clone()); let seen = &seen;
      let mut st = std::mem::take(&mut e.st); let mut sv = std::mem::take(&mut e.sv); let er: &Eng = &e; let (qr, slr) = (&q, &sl);
      let each = |b: [f32; 4], r: f32, f: &mut dyn FnMut(usize, P2)| every(er, b, r, f);
      let over = |d: &Pad, r: f32, f: &mut dyn FnMut(usize, P2, f32)| { seen.fetch_add(near_pad(er, d, r, f), Relaxed); };
      let plain = upright(qr);
      let edge = |p: P2, r: f32| -> bool { off_board(qr, p, r) };
      std::thread::scope(|s| { for (c, m) in st.iter_mut().enumerate() { let (cls, on) = (&cls, &on); s.spawn(move || { seen.fetch_add(still(qr, er, slr, (&on[c], cls[c].1), m), Relaxed); }); }
        for (v, sv) in sv.iter_mut().enumerate() { let (rv, rh, clv) = er.vcl[v]; s.spawn(move || { for k in 0..n { let p = er.xy(k); let far = plain && p[0] > bb[0] + 3. && p[0] < bb[2] - 3. && p[1] > bb[1] + 3. && p[1] < bb[3] - 3.; if !far && edge(p, qr.edge + rv) { sv[k] = WALL } }
            for d in &qr.pads { let id = if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 }; let r = rv + qr.nets.get(d.net).map_or(clv, |t| t.cl.max(clv)); let own = rv + 0.1; over(d, r.max(rh + qr.hc).max(rh + qr.hh) + 0.1, &mut |k, p, dd| {
                if d.hole > 0. { let c = ((p[0] - d.c[0]).powi(2) + (p[1] - d.c[1]).powi(2)).sqrt(); if c < d.hole / 2. + rh + qr.hh - EPS || (d.mask == 0 && dd < rv + qr.hc - EPS) { sv[k] = WALL; return } }
                if dd < own && (!d.big || d.hole > 0.) && !qr.in_pad.is_some_and(|w| { let r = rim(&d.poly, p); if inside(&d.poly, p) { r >= rh + w - EPS } else { -r >= rh + w - EPS } }) { sv[k] = WALL } else if dd < r - EPS || dd < rh + qr.hc - EPS { Eng::put(&mut sv[k], id) } }) }
            for a in &qr.areas { if a.novia { each(a.bb, rv, &mut |k, p| if dist(&a.poly, p) < rv { sv[k] = WALL }) } }
            for o in &qr.opens { let id = if o.net == usize::MAX { WALL } else { (o.net + 1) as u16 }; each(o.bb, rv, &mut |k, p| if dist(&o.poly, p) < rv - EPS { Eng::put(&mut sv[k], id) }) }      // nor a via
            for b in &qr.bars { each(b.0, rh + qr.hc, &mut |k, p| if dist(&b.1, p) < rh + qr.hc - EPS { sv[k] = WALL }) } }); } });
      // Keep the full-width static map intact. Several nets can be eligible
      // to neck down in one gap. The last pad visited must not erase the
      // other exits, or turn a legal full-width exit into a thin one.
      let mut shared_neck = std::collections::HashSet::new(); let mut neck = vec![vec![]; st.len()];
      for c in 0..st.len() {
          let escape = e.neck_cls[c];
          if cls[c].0 <= cls[escape].0 + 1e-4 { continue }
          neck[c] = necks(&q, er, &sl, (&st[c], &st[escape]), cls[c], c, &|d| !matches!(role[d.net], b'S' | b'O') || ncls[d.net] == c, &mut shared_neck)
      }
      e.st = st; e.sv = sv; e.neck = neck; }
    e.bus = opt("bus", 0.5).clamp(0.25, 1.) as f32;
    e.reserve = opt("reserve", 0.65) as f32;
    if e.reserve > 0. { e.reserve_pins(&q, &sl, &role); }
    // With no dedicated planes a later ground pour needs room to make
    // thermal reliefs. Discourage boxing in small ground pads with other
    // nets. This is a preference only, so narrow fanouts remain available.
    if pl.is_empty() && e.reserve > 0. {
        if let Some(g) = ground {
            e.gnd = (g+1) as u16;
            let mut halo = vec![0; sl.len()*n];
            let margin = RELIEF + SPOKE + THIN + 0.3f32.max(base.0) / 2.;
            for &pin in &q.nets[g].pads {
                let d = &q.pads[pin];
                nearby(&e,&d.poly,d.bb,margin,&mut |k,_,distance| {
                    if distance < margin {
                        for (l,&layer) in sl.iter().enumerate() {
                            if d.mask>>layer&1==1 { halo[l*n+k]=16; }
                        }
                    }
                });
            }
            e.bias = halo;
        }
    }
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
    // the way out of a pin leads over an outer layer. Where there is room inside, a track that only passes by costs more out there, the
    // more so the more layers there are inside: else the outer ones fill up, and the pins between their tracks are shut in
    let room = sl.iter().filter(|&&l| inner(l)).count(); let face = opt("face", if room > 1 { (1. + 0.75 * room as f64).min(4.) } else { 1. }) as f32;
    for (i, &l) in sl.iter().enumerate() { if !inner(l) { e.dir[i] = [face, face] } }
    // what a track and its gap take on this grid against what they need: the rest is lost for good on every track of the board
    if let Some((w, c)) = { let mut n: HashMap<(u32, u32), usize> = HashMap::new(); for t in q.nets.iter().filter(|t| t.amps <= 0.) { *n.entry(((t.w * 1e4) as u32, (t.cl * 1e4) as u32)).or_insert(0) += 1 } n.into_iter().max_by_key(|x| (x.1, x.0)).map(|x| (x.0.0 as f32 / 1e4, x.0.1 as f32 / 1e4)) } {
        let (need, has) = (w + c, ((w + c) / q.grid - 0.01).ceil() * q.grid); if has > need * 1.08 { println!("CHECK: grid_mm {} gives a track of {w} mm with its gap {has:.3} mm where {need:.3} are needed; grid_mm {} wastes nothing and is faster", q.grid, ((need / (need / 0.15).ceil()) * 1e4).round() / 1e4) } }
    println!("grid {}x{}x{} classes {:?} static {:.1} s, {} nodes measured at pads", e.nx, e.ny, e.nl, e.cls.iter().map(|c| c.0 * 2.).collect::<Vec<_>>(), t0.elapsed().as_secs_f32(), seen.load(Relaxed));
    if uneven { let mut said: Vec<String> = vec![]; for i in (0..nn).filter(|&i| matches!(role[i], b'S' | b'O')) { let w = &e.on[ncls[i]]; if w.iter().all(|x| (x - w[0]).abs() < 1e-4) { continue }
            let mut v: Vec<f32> = w.clone(); v.sort_by(f32::total_cmp); v.dedup(); said.push(format!("{} {}", q.nets[i].name, v.iter().map(|x| format!("{:.2} mm on {}", x * 2., (0..sl.len()).filter(|&l| w[l] == *x).map(|l| q.layers[sl[l]].name.as_str()).collect::<Vec<_>>().join(" "))).collect::<Vec<_>>().join(", "))) }
        println!("track widths by layer, as the current needs them: {}{}", said.iter().take(6).cloned().collect::<Vec<_>>().join("; "), if said.len() > 6 { format!("; and {} more", said.len() - 6) } else { String::new() }) }
    // a supply pin may also drop on free plane of the layers its areas are laid on: the area comes to the via afterwards
    let loose = |i: usize| -> u32 { match role[i] { b'G' if !pl.is_empty() => 1, b'P' => (0..pl.len()).filter(|&l| supplies_on(&pl, l)).fold(0, |m, l| m | 1 << l), _ => 0 } };
    let rent = opt("yard", 0.) as f32;
    if rent > 0. {
        let rooms = yards(&q);
        if !rooms.is_empty() {
            e.rent = rent; e.yard = (0..n).map(|k| { let c = e.xy(k); rooms.iter().position(|r| within(r, c)).map_or(0, |i| i as u8 + 1) }).collect();
            e.calls = calls(&q, &rooms); println!("ball packages: {}", rooms.len());
        }
    }
    let on0 = opt("on", if q.pads.len() >= WIDE { 1. } else { 0. }) > 0.;
    // 2 copper areas on the planes: coarse grid, narrow corridors that must not touch, wanted width as a soft distance, then growth
    let cp = 0.25f32; let mut regions: Vec<(usize, Vec<u16>)> = vec![]; let mut coarse: Option<Eng> = None; let mut lines: Vec<Line> = vec![]; let mut zones: Vec<(usize, usize, Vec<P2>)> = vec![]; let mut spine: Vec<(usize, P2, f32)> = vec![]; let mut sv0: Vec<Vec<u16>> = vec![]; let mut kept: Vec<Vec<Unit>> = vec![]; let mut outer: Vec<(usize, Vec<u16>)> = vec![];
    if let (Some(g0), false) = (ground, pl.is_empty()) {
        e.goes = on0 && !q.traces.is_empty(); let (ways, stand, joins, drawn) = if e.goes && opt("resume", 0.) > 0. { earlier(&q, &e, &format!("{}.state", av[1])) } else { Default::default() };
        if e.goes { e.taken = taken(&q, &e, if ways.is_empty() { &q.traces } else { &ways }); let at = |p: P2| ((p[1] - e.o[1]) / e.p).round().max(0.) as u32 * e.nx as u32 + ((p[0] - e.o[0]) / e.p).round().max(0.) as u32; e.stood = q.stood.iter().map(|&(i, p)| (i, at(p))).collect();
            // the drawn board was made neat after its state was kept: a place counts where the ways of the state leave it free
            if !ways.is_empty() { let mut own: HashMap<usize, Vec<P2>> = HashMap::new(); for t in &ways { own.entry(t.net).or_default().extend(t.pts.windows(2).filter(|w| w[0].0 != w[1].0).map(|w| w[1].1)) }
                let clear = |i: usize, k: u32| !e.on_earlier(k as usize, i) && { let r = q.rh(i) * 2. + q.hh; let p = e.xy(k as usize); own.get(&i).map_or(true, |v| v.iter().all(|o| (o[0] - p[0]).hypot(o[1] - p[1]) >= r - EPS)) };
                e.stood = e.stood.iter().copied().filter(|&(i, k)| clear(i, k)).collect() }
            e.stood.extend(joins); e.lines = drawn } let pn = plan(&q, &e, &role, &pl, threads, until, None); lines = pn.lines; e.gnd = (g0 + 1) as u16;
        for &(i, p) in &pn.change { let nv = (q.nets[i].amps / q.per_via(i)).ceil().clamp(1., 24.) as usize; ties(&mut e, p, nv, i) }
        regions = pn.regions; spine = pn.spine; coarse = Some(pn.c); kept = pn.heavy;
        let c = coarse.as_ref().unwrap(); for r in regions.iter_mut() { if r.1.is_empty() { r.1 = vec![0; c.n] } for v in r.1.iter_mut() { if *v == 0 { *v = (g0 + 1) as u16 } } }
        // landing map: a via of net i may drop here when its whole ring lies on the area of net i
        e.land = landing(&e, c, &regions); sv0 = e.sv.clone(); guard(&q, &mut e, &spine);
        // a board that goes on: the narrow corridors are planned again later, through the vias that stand then. A via of the earlier board gives way to a wide one only
        if e.goes { let wide: std::collections::HashSet<usize> = kept.iter().flatten().filter(|u| !u.paths.is_empty()).map(|u| u.net).collect(); let few: Vec<(usize, P2, f32)> = spine.iter().filter(|s| wide.contains(&s.0)).copied().collect();
            let full = std::mem::replace(&mut e.sv, sv0.clone()); guard(&q, &mut e, &few); let part = std::mem::replace(&mut e.sv, full);
            for w in q.traces.iter().flat_map(|t| t.pts.windows(2)).filter(|w| w[0].0 != w[1].0) { let p = w[1].1; let (x, y) = (((p[0] - e.o[0]) / e.p).round() as i64, ((p[1] - e.o[1]) / e.p).round() as i64); if x < 0 || y < 0 || x >= e.nx as i64 || y >= e.ny as i64 { continue }
                let k = y as usize * e.nx + x as usize; for (sv, part) in e.sv.iter_mut().zip(&part) { sv[k] = part[k] } }
            // the vias of its exact state stood beside every corridor there was: they stay where they are
            for &k in &stand { for (sv, s0) in e.sv.iter_mut().zip(&sv0) { sv[k] = s0[k] } } }
        for &(i, p, h) in &spine { if q.nets[i].amps < 3. { continue } let (x0, y0, x1, y1) = e.window([p[0], p[1], p[0], p[1]], h); for y in y0..=y1 { for x in x0..=x1 { e.vbias[y * nx + x] = 10 } } }
        let heavy = |i: usize| role[i] == b'G' || role[i] == b'O' || (role[i] == b'P' && q.nets[i].amps >= 1.5); let osz = [0usize, last];
        for &l in &osz { let mut m = vec![0u16; c.n]; let mut d0 = vec![f32::MAX; c.n]; for d in &q.pads { if d.mask >> l & 1 == 0 { continue } let hv = d.net != usize::MAX && heavy(d.net); let lim = if hv { if role[d.net] == b'P' { (width(q.nets[d.net].amps, q.layers[l].oz, false, q.rise) / 2.).clamp(1.5, 5.) } else { 2.5 } } else { 5. }; let id = if hv { (d.net + 1) as u16 } else { 0 };
                let (x0, y0, x1, y1) = c.window(d.bb, lim); for y in y0..=y1 { for x in x0..=x1 { let k = y * c.nx + x; let p = c.xy(k); let a = dist(&d.poly, p); if a < lim && a < d0[k] && inside(&q.loops[0], p) { d0[k] = a; m[k] = id } } } }
            // where the net of a mask window has an area, the whole window is its: the end of another area beside it, or the ground, lay bare in it
            for w in &q.opens { if !w.sole || w.net == usize::MAX || w.mask >> l & 1 == 0 { continue } let id = (w.net + 1) as u16; let (x0, y0, x1, y1) = c.window(w.bb, cp);
                let ks: Vec<usize> = (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * c.nx + x)).filter(|&k| dist(&w.poly, c.xy(k)) < cp * 0.71 && inside(&q.loops[0], c.xy(k))).collect();
                if ks.iter().any(|&k| m[k] == id) { for k in ks { m[k] = id } } }
            outer.push((l, m)) }
        if let Some(s0) = sl.iter().position(|&l| l == 0) { e.bias = vec![0; sl.len() * n]; for (l, m) in &outer { let s = if *l == 0 { s0 } else { match sl.iter().position(|x| x == l) { Some(s) => s, None => continue } }; for i in 0..n { let p = e.xy(i); let k = ((p[1] - c.o[1]) / cp).round() as usize * c.nx + ((p[0] - c.o[0]) / cp).round() as usize; if k < c.n && m[k] > 0 { e.bias[s * n + i] = 12 } } } }
        // via groups, sized from the current: a pad of a main part of a heavy supply takes its share of the whole current,
        // as far as its rim can hand it to the outer copper the vias stand on; an exposed pad as many as fit in it
        let mains: Vec<Vec<Vec<usize>>> = q.nets.iter().enumerate().map(|(i, t)| if role[i] == b'P' && t.amps >= HEAVY_A { main_parts(&q, t).into_iter().map(|p| p.1).collect() } else { vec![] }).collect();
        let (mut got, mut ask, mut poor) = (0, 0, vec![]);
        // locked vias count too: they belong to no pad of the net, but to the piece the pad is in
        let mut given: HashMap<usize, usize> = HashMap::new(); for d in q.pads.iter().filter(|d| d.hole > 0. && d.net != usize::MAX) { *given.entry(d.grp).or_default() += 1 }
        let mut shared: HashMap<(usize, &str), f32> = HashMap::new();
        for d in &q.pads {
            if d.net == usize::MAX || d.hole > 0. || role[d.net] == b'S' || role[d.net] == b'O' { continue }
            let (ar, nt) = (parea(&d.poly), &q.nets[d.net]);
            let supply = role[d.net] == b'P' && nt.amps >= HEAVY_A && (ar >= MAIN_PAD || mains[d.net].iter().any(|m| m.len() > 1 && m.iter().any(|&p| std::ptr::eq(&q.pads[p], d))));
            let amps = if !supply { 0. } else if let Some(part) = mains[d.net].iter().find(|m| m.iter().any(|&p| std::ptr::eq(&q.pads[p], d))) {
                let all: f32 = part.iter().map(|&p| parea(&q.pads[p].poly)).sum();
                let side = if d.mask & 1 == 1 { 0 } else { last };
                let edge = perimeter(&d.poly) / width(nt.amps, q.layers[side].oz, false, q.rise) * nt.amps;
                (nt.amps * ar / all).min(if d.big { f32::MAX } else { edge })
            } else { (2. * nt.amps / nt.pads.iter().filter(|&&p| parea(&q.pads[p].poly) >= MAIN_PAD).count().max(2) as f32).min(nt.amps) };
            let mut by_amps = (amps / q.per_via(d.net)).ceil();
            // small pads that carry the current together share the vias it needs, each gets the next ones of the row
            if supply && ar < MAIN_PAD { let sum = shared.entry((d.net, d.part.as_str())).or_insert(0f32); let was = (*sum - 1e-3).max(0.).ceil(); *sum += amps / q.per_via(d.net); by_amps = (*sum - 1e-3).ceil() - was; if by_amps < 1. { continue } }
            let want = if d.big { (ar / 1.0).ceil().clamp(2., 16.).max(by_amps.min((ar / (VIA_PITCH * VIA_PITCH)).floor())) } else if supply { by_amps.clamp(1., 24.) } else if role[d.net] == b'G' && ar >= MAIN_PAD { (ar / 1.2).ceil().clamp(1., 6.) } else { continue } as usize;
            let holes = given.get(&d.grp).copied().unwrap_or(0);
            if holes >= want { continue }
            let want = want - holes;
            let g = pads_ties(&mut e, d, want, d.net, c, &outer, cp, loose(d.net));
            ask += want; got += g;
            if g * 2 < want { poor.push(format!("{}.{} {} {g}/{want}", d.part, d.num, nt.name)) }
        }
        for i in 0..nn { if role[i] != b'P' || q.nets[i].amps < 3. { continue } let id = (i + 1) as u16; let mut c0 = 0; let lim = (q.nets[i].amps * 1.5) as usize; let mut t = TIES.lock().unwrap(); let st = (3.0 / e.p) as usize;
            // where they stood first: on a raster of their own they would come to stand on what was laid beside them
            let mut at: Vec<usize> = e.stood.iter().filter(|w| w.0 == i && (w.1 as usize) < e.n).map(|w| w.1 as usize).collect(); at.sort(); for y in (st / 2..e.ny).step_by(st) { at.extend((st / 2..nx).step_by(st).map(|x| y * nx + x)) }
            for k in at { let (x, y) = (k % nx, k / nx); { if c0 >= lim { break } if e.land.iter().filter(|m| m[k] == id).count() < 2 || (e.sv[e.vk(i)][k] != FREE && e.sv[e.vk(i)][k] != id) || e.on_earlier(k, i) { continue } if t.iter().any(|&(_, m)| { let m = m as usize; ((m % nx) as i32 - x as i32).pow(2) + ((m / nx) as i32 - y as i32).pow(2) < 144 }) { continue } t.push((i, k as u32)); c0 += 1 } } }
        println!("via groups: {got} of {ask} vias, thin at {}: {}", poor.len(), poor.iter().take(12).cloned().collect::<Vec<_>>().join(", "));
        for (l, m) in &outer { let mut v = m.clone(); v.sort(); v.dedup(); for id in v { if id == 0 { continue } for p in outlines(c, &|k| m[k] == id) { if parea(&p) > 0.6 { zones.push((*l, id as usize - 1, p)) } } } zones.push((*l, g0, q.loops[0].clone())) }
        e.land0 = e.land.clone(); println!("areas ready {:.1} s", t0.elapsed().as_secs_f32());
    }
    // 4 units: one per track net, one per pad of a net that has an area
    let mut us: Vec<Unit> = vec![]; let fixed: Vec<(usize, u32)> = TIES.lock().unwrap().clone();
    { let mut by: HashMap<usize, Vec<u32>> = HashMap::new(); for (i, v) in fixed { by.entry(i).or_default().push(v) } let mut k: Vec<_> = by.into_iter().collect(); k.sort(); for (i, v) in k { us.push(Unit { net: i, vias: v, fixed: true, ..Default::default() }) } }
    let nodes = |p: usize, c: usize| -> Vec<u32> { let d = &q.pads[p]; let id = (d.net + 1) as u16; let lay = q.nets.get(d.net).map_or(0, |t| t.lay); let (x0, y0, x1, y1) = e.window(d.bb, 0.); let mut v = vec![]; for pass in 0..2 { for y in y0..=y1 { for x in x0..=x1 { let k = y * nx + x; let r = e.xy(k); if inside(&d.poly, r) && (pass == 1 || rim(&d.poly, r) >= 0.06) { for (l, &g) in sl.iter().enumerate() { if d.mask >> g & 1 == 1 && (lay == 0 || lay >> g & 1 == 1) { let s = e.st[c][l * n + k]; if s == FREE || s == id || e.narrow(c,l*n+k,id) { v.push((l * n + k) as u32) } } } } } } if !v.is_empty() { break } } v };
    // the locked copper a pin came with is a place to go on from, on every layer it is on: a pin whose locked way ends at a via needs no
    // second way out of its pad
    let mut along: HashMap<usize, Vec<usize>> = HashMap::new(); for (p, d) in q.pads.iter().enumerate() { if d.net != usize::MAX && d.grp != p && d.part == "@lock" { along.entry(d.grp).or_default().push(p) } }
    let nodes = |p: usize, c: usize| -> Vec<u32> { let mut v = nodes(p, c); if let Some(w) = along.get(&q.pads[p].grp) { for &m in w { v.extend(nodes(m, c)) } v.sort_unstable(); v.dedup() } v };
    let mut blind = 0; let mut rests = 0; let (mut limbs, mut stay) = (0, Vec::<&str>::new());
    // the vias a supply pin came with, by the piece of copper it is in
    let mut given: HashMap<usize, Vec<u32>> = HashMap::new(); for d in q.pads.iter().filter(|d| d.hole > 0. && d.net != usize::MAX && d.part.starts_with('@')) { let (x, y) = (((d.c[0] - e.o[0]) / e.p).round(), ((d.c[1] - e.o[1]) / e.p).round()); if x >= 0. && y >= 0. && x < nx as f32 && y < e.ny as f32 { given.entry(d.grp).or_default().push((y as usize * nx + x as usize) as u32) } }
    // a net of kind E asks for nothing but a way out: a short track from each of its pads to any place where a via may stand, so that
    // what is laid with it leaves the pad reachable
    for i in (0..nn).filter(|&i| role[i] == b'E') { for &p in &q.nets[i].pads { let v = nodes(p, pt[i]); let d = &q.pads[p]; if d.hole > 0. || v.is_empty() { continue }
        us.push(Unit { net: i, cls: pt[i], terms: vec![v], plane: true, any: true, len: 1., label: format!("{}.{}", d.part, d.num), ..Default::default() }) } }
    for i in 0..nn { let net = &q.nets[i]; if role[i] == b'F' || role[i] == b'E' { continue } if matches!(role[i], b'0' | b'G' | b'P') { for &p in &net.pads { let d = &q.pads[p]; if d.hole > 0. && d.spoke > -1.5 { let at = |p: P2| ((((p[1] - e.o[1]) / e.p).round() as usize).min(e.ny - 1)) * nx + (((p[0] - e.o[0]) / e.p).round() as usize).min(nx - 1); let (k, id, solid) = (at(d.c), (i + 1) as u16, d.spoke < 0. || joint(i) == 1);
                    // on its area: the copper is under the pad and, where spokes join it, at the far end of the two that are kept free
                    if e.land.iter().any(|m| m[k] == id && (solid || (!spare[p].is_empty() && spare[p].iter().all(|s| m[at(s.1)] == id)))) { continue } }
                let m = (d.bb[2] - d.bb[0]).min(d.bb[3] - d.bb[1]); let slim = pt[i]; let mut c = if m >= 0.29 && e.cls[pw[i]].0 > e.cls[slim].0 { pw[i] } else { slim }; let mut v = nodes(p, c); if v.is_empty() { c = slim; v = nodes(p, c) } if v.is_empty() { blind += 1; println!("no grid point on {}.{} {}", d.part, d.num, net.name); continue } // a pin whose own via stands on its area is joined: a second one beside it only takes a place from others
                let own: Vec<u32> = given.get(&d.grp).map_or(vec![], |g| g.iter().copied().filter(|&k| e.land.iter().any(|m| m[k as usize] == (i + 1) as u16)).collect()); let rest = !own.is_empty(); rests += rest as usize;
                us.push(Unit { net: i, cls: c, alt: if c != slim { Some(slim) } else { None }, terms: vec![v], plane: true, len: 1., label: format!("{}.{}", d.part, d.num), loose: loose(i), rest, fixed: rest, vias: own, pin: Some(p), ..Default::default() }) } }
        else { if net.pads.len() < 2 { continue }
            // its light pads are left to thin branches where two others remain to be joined at full width: what the current needs never
            // hangs on a branch. A piece of locked copper is as light as the pads on it
            let free = net.cap.is_none() && net.lay == 0 && net.mate == usize::MAX && !q.matched.iter().any(|g| g.contains(&i)) && ps[i] != usize::MAX && e.cls[ps[i]].0 + EPS < e.cls[ncls[i]].0;
            let slight = |p: usize| { let g = q.pads[p].grp; let mut on = net.pads.iter().map(|&k| &q.pads[k]).filter(|d| d.grp == g && !d.part.starts_with('@')).peekable(); on.peek().is_some() && on.all(|d| d.light) };
            let (side, main): (Vec<usize>, Vec<usize>) = if free { net.pads.iter().partition(|&&p| slight(p)) } else { (vec![], net.pads.clone()) };
            let pieces = main.iter().map(|&p| q.pads[p].grp).collect::<std::collections::HashSet<_>>().len(); let (main, side) = if pieces < 2 { if !side.is_empty() { stay.push(net.name.as_str()) } (net.pads.clone(), vec![]) } else { (main, side) };
            let mut gone = vec![]; let mut c = ncls[i]; let mut t: Vec<Vec<u32>>;
            // a net with layers of its own or a limit of vias has its width for a reason: no narrower class for it
            let ruled = net.cap.is_some() || net.lay != 0; loop { t = main.iter().map(|&p| nodes(p, c)).collect(); if t.iter().all(|v| !v.is_empty()) || e.lower[c] == c || ruled { break } match e.down(c, i) { Some(b) => c = b, None => break } } for a in (0..t.len()).rev() { let g = q.pads[main[a]].grp; if let Some(b) = main.iter().position(|&p| q.pads[p].grp == g) { if b < a { let v = t.remove(a); t[b].extend(v); gone.push(a) } } } let own: Vec<usize> = main.iter().enumerate().filter(|(a, _)| !gone.contains(a)).map(|(_, &p)| p).collect(); let bad = t.iter().filter(|v| v.is_empty()).count(); blind += bad; for (&p, v) in own.iter().zip(&t) { if v.is_empty() { println!("no grid point on {}.{} {}", q.pads[p].part, q.pads[p].num, net.name) } } t.retain(|v| !v.is_empty()); let two = t.len() > 1;
            if !two && side.is_empty() { continue }
            let b = net.pads.iter().fold([1e9f32, 1e9, -1e9, -1e9], |b, &p| { let c = q.pads[p].c; [b[0].min(c[0]), b[1].min(c[1]), b[2].max(c[0]), b[3].max(c[1])] }); let len = 10. * (b[2] - b[0] + b[3] - b[1]); if two { us.push(Unit { net: i, cls: c, alt: e.down(c, i).filter(|_| !ruled), terms: t, cap: net.cap, lay: sl.iter().enumerate().filter(|(_, &g)| net.lay >> g & 1 == 1).fold(0, |m, (l, _)| m | 1 << l), len, label: net.name.clone(), want: if net.mate != usize::MAX { net.w + net.pg.max(net.cl) } else { 0. }, ..Default::default() }) }
            if !side.is_empty() { let c = ps[i]; let mut root: Vec<u32> = main.iter().flat_map(|&p| nodes(p, c)).collect(); root.sort_unstable(); root.dedup(); let mut t = vec![root]; let mut seen: Vec<usize> = vec![];
                for &p in &side { let v = nodes(p, c); if v.is_empty() { blind += 1; println!("no grid point on {}.{} {}", q.pads[p].part, q.pads[p].num, net.name); continue }
                    if let Some(k) = seen.iter().position(|&g| g == q.pads[p].grp) { t[k + 1].extend(v) } else { seen.push(q.pads[p].grp); t.push(v) } }
                if t.len() > 1 && !t[0].is_empty() { limbs += t.len() - 1; us.push(Unit { net: i, cls: c, alt: e.down(c, i), terms: t, len, limb: true, mate: usize::MAX, label: format!("{}@light", net.name), ..Default::default() }) } } } }
    if limbs > 0 || !stay.is_empty() { println!("light pads: {limbs} on thin branches{}", if stay.is_empty() { String::new() } else { format!(", not for {} nets with fewer than two others: {}", stay.len(), stay.join(" ")) }) }
    for i in 0..us.len() { us[i].mate = usize::MAX; let m = q.nets[us[i].net].mate; if m != usize::MAX && !us[i].plane && !us[i].fixed { if let Some(j) = us.iter().position(|v| v.net == m && !v.plane && !v.fixed && !v.limb) { us[i].mate = j } } }
    println!("units {} blind pads {blind}", us.len()); if rests > 0 { println!("supply pins: {rests} stay on the via they came with") }
    // On a matched bus two short neighbours will need space to tune.
    // Alternate which of them gets first choice of the component side.
    // Estimate span before negotiation, since Unit.len becomes a search cost.
    if e.reserve > 0. && e.nl>1 {
        for group in &q.matched {
            let mut members: Vec<_> = us.iter_mut().filter(|u| !u.plane && !u.fixed &&
                u.mate==usize::MAX && group.contains(&u.net)).collect();
            members.sort_by(|a,b| a.len.total_cmp(&b.len));
            let Some(longest) = members.last().map(|u| u.len) else { continue };
            for (i,u) in members.into_iter().enumerate() {
                let layer = u.terms[0][0] as usize / e.n;
                if u.len >= 0.8*longest {
                    u.via_bias = 0.6;
                } else if i%2==0 && u.terms.iter().flatten().all(|&m| m as usize/e.n==layer) {
                    u.crowded = Some(layer);
                    u.via_bias = -0.6;
                }
            }
        }
    }
    e.bend = opt("bend", 1.8) as f32; e.dive = opt("dive", 1.) as f32; e.jog = opt("jog", 5.) as f32;
    let probe = opt("probe", 0.) > 0.;
    ruled_first(&mut e, &mut us, threads, if probe { 400 } else { iters }, until);
    // a board that is laid already starts at the price the search lets a jam down to: what is new goes round what lies
    // a run that goes on from its own state has every unit as it lay: where that is most of them the search is left out like for a laid board
    let resume = opt("resume", 0.) > 0.; let back = if resume { restore(&q, &e, &mut us, &format!("{}.state", av[1])) } else { 0 }; let whole = on0 && back * 2 > us.len();
    let (share, on) = planned(&q, &e, &mut us, &sl, on0 && back == 0); let on = on || whole; if resume && back == 0 { println!("state: nothing of the earlier run is taken over, the search starts at its usual price") } if back > 0 { e.pres = GO_ON } else { e.pres += (LET - e.pres) * share }
    fitted(&e, &mut us); // a net laid after its drawn way goes before one that lies as it did: that way was drawn when the others had moved
    let late: std::collections::HashSet<usize> = if back > 0 { (0..us.len()).filter(|&i| us[i].plan && !us[i].stay && !us[i].fixed && !us[i].paths.is_empty()).collect() } else { Default::default() };
    if whole { for u in us.iter_mut().filter(|u| !u.plane && !u.fixed && (!u.stay || u.warm == 1)) { u.warm = 0; if u.paths.is_empty() && u.terms.len() > 1 { u.sealed = 1 } } }
    // a large board keeps part of its time for what comes after the search: the areas and the supplies they leave in pieces. A board that
    // goes on has no search before its repair, which gains less and less; the supplies then need the larger share
    let after = opt("after", if q.pads.len() < WIDE { 0. } else if on { 0.4 } else { 0.15 }) as f32;
    if after > 0. { println!("time: the last {:.0} % are kept for the areas and what they leave in pieces", after * 100.) }
    let search = until - until.saturating_duration_since(Instant::now()).mul_f32(after);
    // on a large or slow board it goes on only while a quarter of its time still brings a tenth of the nets or a fifth of the places in conflict.
    // On every board it leaves nearly half of the time if it does not get there: what does not get untangled is better repaired net by net
    e.turn = Some(search - search.saturating_duration_since(Instant::now()).mul_f32(opt("mend", 0.45) as f32));
    let stood: Vec<bool> = us.iter().map(|u| u.stay).collect(); let held: std::collections::HashSet<usize> = us.iter().filter(|u| u.twin).map(|u| u.net).collect();
    if !on && !probe && opt("walled", if q.pads.len() >= WIDE { 1. } else { 0. }) > 0. { let shut = e.walled(&mut us); if shut > 0 { println!("walled in by pads and fixed copper, left out of the search: {shut} pins") } }
    if opt("places", if q.pads.len() >= WIDE && !e.dir.is_empty() && e.nl > 2 { 1. } else { 0. }) > 0. { let t = Instant::now(); e.toll = opt("toll", 2.) as f32; e.guard = opt("guard", 0.) as f32; let (kept, none) = e.places(&us); println!("via places kept for {kept} pins, {none} have none within {REACH} mm, {:.1} s", t.elapsed().as_secs_f32()) }
    e.close = opt("close", 1.5) as f32;
    e.trade = opt("trade", 0.) > 0.; e.outs = opt("outs", 0.) > 0. && e.nl > 1; e.pairs = opt("pairs", 1.) > 0.;
    e.slug = opt("slug", if q.pads.len() >= WIDE { SLUG as f64 } else { 0. }) as u32;
    // (on a large board the search ends with thousands of overlaps as it is)
    e.early = opt("early", if q.pads.len() >= WIDE { 0. } else { 1. }) > 0. && !e.asks.is_empty();
    e.coarse = opt("coarse", if q.pads.len() >= WIDE { 1. } else { 0. }) > 0.;
    let mut left = if on { let mut t = Thr::new(&e); for u in us.iter_mut().filter(|u| u.fixed && !u.rest || !u.paths.is_empty()) { e.stamp(&mut t, u) } drop(t);
        // the plan holds no way for the pins of the areas: each goes down to its area on the ground the earlier board left it, before
        // the repair gives that ground to others
        let down: Vec<usize> = (0..us.len()).filter(|&i| us[i].plane && !us[i].fixed && !us[i].stay && us[i].paths.is_empty() && us[i].vias.is_empty()).collect();
        if !down.is_empty() { let all = down.len(); for &i in &down { us[i].sealed = 1 } let laid = e.fresh(&mut us, down, threads, search);
            println!("the earlier board goes on: {laid} of {all} supply pins joined to their areas again on free ground, {:.1} s", t0.elapsed().as_secs_f32()) }
        1 } else { e.negotiate(&mut us, threads, iters, u64::MAX, search, "route", None) }; let mend = search; e.turn = None; e.coarse = false;
    if probe {      // the question was only which nets the fixed copper leaves no way
        for u in us.iter().filter(|u| u.sealed > 0) { println!("sealed {} {}", q.nets[u.net].name, u.label) }
        println!("result conflicts 0 sealed {} blind {blind} rule_errors 0 open 0 width_short 0 tracks 0 vias 0 length 0 mm areas 0 time {:.1} s stopped 0", us.iter().filter(|u| u.sealed > 0).count(), t0.elapsed().as_secs_f32()); return
    }
    // the corridors were for the search; what repairs it may look everywhere, and the pins left out are open connections again
    for (u, was) in us.iter_mut().zip(&stood) { if u.mate == usize::MAX { u.room = vec![] } if !u.shut.is_empty() { u.terms.append(&mut u.shut); u.sealed = u.sealed.max(1) } if u.stay && !was { u.stay = false } }
    if left > 0 && !on { jam_rows(&e, &us, &q, &sl) }
    let spare = |u: Instant| u.max(Instant::now() + std::time::Duration::from_secs_f64(secs as f64 * 0.03));
    // the further vias of a supply that lie on something are given back first: no connection is taken out for them
    if std::mem::take(&mut e.early) { let mut t = Thr::new(&e); for u in us.iter_mut().filter(|u| u.rows && !u.fixed) { if e.amiss(u) > 0 { e.count(u, false); u.paths.retain(|p| !e.aside(p)); u.vias = u.paths.iter().flat_map(|p| e.changes(p)).collect(); u.vias.sort(); u.vias.dedup(); u.rows = false; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); e.stamp(&mut t, u) } } }
    if left > 0 || us.iter().any(|u| u.sealed > 0) { let part = Instant::now() + mend.saturating_duration_since(Instant::now()).mul_f32(0.2); let open: Vec<bool> = us.iter().map(|u| u.sealed > 0 || e.clash(u, false) > 0).collect(); if !e.holds.is_empty() { e.draw(|i| open[i]) } e.lift(&mut us, &late, threads, spare(part)); e.repair(&mut us, threads, mend); left = 0;
        // a connection comes before a further track: where one is still open those of the earlier board are taken up, and come back if that was no help
        let open = |us: &[Unit]| us.iter().filter(|u| u.sealed > 0 && !u.fixed && !u.stay).count(); let was = open(&us);
        if was > 0 && !held.is_empty() && Instant::now() < mend { let mut up: Vec<(usize, Unit)> = vec![]; for (i, u) in us.iter_mut().enumerate().filter(|(_, u)| held.contains(&u.net)) { if u.twin { if u.paths.is_empty() { continue } e.count(u, false); up.push((i, u.clone())); u.sealed = 1; u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias.clear() } else { u.stay = false } }
            e.repair(&mut us, threads, mend); let mut t = Thr::new(&e); let mut back = 0; for (i, mut u) in up.into_iter() { u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); if e.amiss(&u) == 0 { e.stamp(&mut t, &mut u); back += 1; us[i] = u } }
            println!("supplies: further tracks taken up for {was} open nets, {} are open now, {back} tracks came back", open(&us)) } }
    e.holds.clear(); e.draw(|_| false); save(&q, &e, &us, &format!("{}.state", av[2])); corridor_rows(&q, &lines, &format!("{}.state", av[2]));
    // on a large board the areas and the pins they cut off need their share of the time: neatness gets two fifths of what is left
    let neat = if q.pads.len() < WIDE { until } else { until.min(Instant::now() + until.saturating_duration_since(Instant::now()).mul_f32(0.4)) };
    if left == 0 { e.polish(&mut us, opt("polish", 6.) as usize, opt("pbend", 6.) as f32, opt("pvia", 85.) as f32, opt("hug", 0.26) as f32, neat); if opt("ends", 1.) > 0. { e.pad_ends(&mut us, &Default::default()) } if opt("tune", 1.) > 0. { { let zl: Vec<(f32, f32)> = if q.mz.len() == q.layers.len() { sl.iter().map(|&g| q.mz[g]).collect() } else { vec![] }; e.bows = opt("bow", 1.) > 0.; e.tune(&mut us, &q.matched, &q.mtol, q.mvia, &zl, (opt("pbend", 6.) as f32, opt("pvia", 85.) as f32, opt("hug", 0.26) as f32)) } } }
    // a supply that gave up width or vias in the search takes them back while thinner nets can still make way
    let whole = |e: &mut Eng, us: &mut Vec<Unit>, share: f64| { let end = Instant::now() + std::time::Duration::from_secs_f64(secs as f64 * share); let shut = |us: &[Unit]| us.iter().filter(|u| u.sealed > 0).count(); let was = shut(us); let (a, b) = e.whole(us, threads, end);
        // two threads can lay copper on each other at the same moment: what had to give way is joined again
        if shut(us) > was { println!("supplies: {} nets gave way and are joined again", shut(us) - was); e.repair(us, threads, spare(Instant::now() + std::time::Duration::from_secs_f64(secs as f64 * 0.05)));
            let mut t = Thr::new(e); for u in us.iter_mut().filter(|u| u.sealed == 0 && !u.stay && !u.rows && u.mate == usize::MAX) { if e.lack(u) > 0 { e.new_rows(&mut t, u) } } }
        if a > 0 { println!("supplies: {a} tracks lacked width or vias, {b} still do, {:.1} s", t0.elapsed().as_secs_f32()) } };
    if left == 0 && opt("whole", 1.) > 0. { whole(&mut e, &mut us, 0.15) }
    via_rows(&q, &e, &mut us, &role);
    return_vias(&q, &e, &mut us, ground, &sl, &pl, true);
    // supplies whose areas were cut in pieces by vias: only the main piece counts, pins on the others look for a new way down
    let mut again: std::collections::BTreeSet<usize> = Default::default();
    let mut pcs: Vec<Vec<u32>> = vec![]; let mut npc = 0; let mut pnet: Vec<u16> = vec![];
    if let (Some(c), Some(g0)) = (coarse.as_ref(), ground) {
        let mut last = usize::MAX;
        let mut stuck = true;
        // a large board leaves these rounds when one of them gains less than 5 %: the rest of the time goes to the pieces and the open nets
        let wide = q.pads.len() >= WIDE;
        let open = |us: &[Unit]| us.iter().filter(|u| u.sealed > 0 && !u.fixed && !u.stay).count();
        let part = |until: Instant, f: f32| Instant::now() + until.saturating_duration_since(Instant::now()).mul_f32(f);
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
                // the plan went round the vias that stand: the strip beside a corridor keeps new vias out, it is no reason to take one of them away
                for &v in us.iter().flat_map(|u| &u.vias) { let k = v as usize; for (sv, s0) in e.sv.iter_mut().zip(&sv0) { sv[k] = s0[k] } }
                let shut = us.iter().filter(|u| !u.fixed && u.vias.iter().any(|&v| { let s = e.sv[e.vk(u.net)][v as usize]; s != FREE && s != (u.net + 1) as u16 })).count();
                if shut > 0 { println!("areas {round}: {shut} connections with a via where the areas leave no room for it") }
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
            let all = cutoff.len();
            if cutoff.is_empty() { break } if Instant::now() > until { CUT.fetch_or(4, Relaxed); break }
            if wide && round > 0 && all * 100 >= last * 95 { break }
            stuck = all >= last; again.extend(cutoff.iter().copied());
            last = all;
            // what is still cut looks for a new way down, to the main piece of its net only
            for u in us.iter_mut() { u.loose = 0 }
            e.land = landing(&e, c, &regions);
            for (l, m) in e.land.iter_mut().enumerate() { for k in 0..n { if m[k] > 0 && !w.2.contains(&pcs[l][k]) { m[k] = 0 } } }
            let woken: Vec<usize> = cutoff.iter().copied().filter(|&i| us[i].rest).collect(); let woken: Vec<(usize, Vec<u32>)> = woken.into_iter().map(|i| { let u = &mut us[i]; u.rest = false; u.fixed = false; (i, std::mem::take(&mut u.vias)) }).collect();
            // on a large board each pin is judged for itself first: laid all at once, one jam gave back what the others had gained. The
            // negotiation, which may push others aside, is left with those that found no free ground
            let mut cutoff = cutoff; if wide { let n = cutoff.len(); cutoff = e.rejoin(&mut us, cutoff, threads, spare(part(until, 0.2)));
                println!("areas {round}: {} of {n} cut off pins joined to the main piece of their net on free ground, {:.1} s", n - cutoff.len(), t0.elapsed().as_secs_f32()) }
            left = if cutoff.is_empty() { 0 } else { e.negotiate(&mut us, threads, iters, u64::MAX, if wide { part(until, 0.1) } else { until }, "again", Some(cutoff)) };
            if left > 0 { e.lift(&mut us, &Default::default(), threads, spare(until)); left = 0 }
            for (i, v) in woken { let u = &mut us[i]; if u.sealed == 0 && !u.vias.is_empty() { continue } if !u.paths.is_empty() { e.count(u, false) } u.cells.clear(); u.vc.clear(); u.hc.clear(); u.sc.clear(); u.paths.clear(); u.vias = v; u.sealed = 0; u.rest = true; u.fixed = true }
        }
        // supplies still in pieces: joined by tracks between the pieces, which the repair may push for. What it moves can cut others off, so
        // the pieces are counted anew after it
        for turn in 0..4 {
            if turn > 0 && Instant::now() > until { break }
            if turn == 0 && us.iter().any(|u| u.seam) { let gone = loose_joints(&q, &e, &mut us); println!("seams: {} joints of the earlier board stand, {gone} ended nowhere", us.iter().filter(|u| u.seam && u.sealed == 0).count()) }
            let w = pieces(&q, &e, c, &regions, &us); us.retain(|u| !(u.seam && u.sealed > 0)); let from = us.len(); us.extend(seams(&q, &e, &regions, &us, &w, &pw)); let new = us.len() - from; if new == 0 { break }
            let most = part(until, if wide { 0.7 } else { 0.5 });
            let a = e.fresh(&mut us, (from..from + new).collect(), threads, spare(part(until, 0.3))); for u in us[from..].iter_mut() { if u.sealed > 0 { u.cls = pt[u.net] } }
            let slim: Vec<usize> = (from..us.len()).filter(|&i| us[i].sealed > 0 && pt[us[i].net] != pw[us[i].net]).collect(); let b = e.fresh(&mut us, slim, threads, spare(part(until, 0.3)));
            println!("seams {turn}: supplies are {new} connections short of one piece each, {a} joined by a track on free ground and {b} by a narrow one, {:.1} s", t0.elapsed().as_secs_f32());
            // the vias of the joints cut areas too: counted once more, also when every joint was laid
            if a + b < new || open(&us) > 0 && wide { e.repair(&mut us, threads, spare(most)) }
        }
        // what the repair moved for the joints is work done: a run that goes on from here starts with the joints and with what gave way
        if us.iter().any(|u| u.seam && u.sealed == 0) { let file = format!("{}.state", av[2]); save(&q, &e, &us, &file); corridor_rows(&q, &lines, &file) }
        // a track that stands in for the area of a supply carries its current: as wide, and with as many vias, as fit on free ground
        for i in again { let u = &us[i]; if role[u.net] == b'P' && !u.fixed && u.sealed == 0 { us[i].amps = pin_amps(&q, &q.nets[u.net], u.pin.unwrap()) } }
        if us.iter().any(|u| u.amps > 0.) {
            let w = pieces(&q, &e, c, &regions, &us);
            e.land = landing(&e, c, &regions); for (l, m) in e.land.iter_mut().enumerate() { for k in 0..n { if m[k] > 0 && !w.2.contains(&w.0[l][k]) { m[k] = 0 } } }
            let (all, wider, most) = widen(&q, &mut e, &mut us, &sl, &pw, if wide_board { BROAD } else { f32::MAX }, spare(part(until, 0.5)));
            if all > 0 { println!("joins: {all} tracks carry the current of a supply that has no area there, {wider} of them made wider, up to {most:.1} mm, {:.1} s", t0.elapsed().as_secs_f32()) }
            e.land = landing(&e, c, &regions); via_rows(&q, &e, &mut us, &role);
        }
        let w = pieces(&q, &e, c, &regions, &us); pcs = w.0; npc = w.1; pnet = w.3;
        // the vias of the last layer changes may stand on what was laid before them
        if us.iter().any(|u| !u.fixed && u.sealed == 0 && e.clash(u, false) > 0) { e.lift(&mut us, &Default::default(), threads, spare(until)) }
        for (l, r) in &regions { let mut v: Vec<u16> = r.clone(); v.sort(); v.dedup(); for id in v { if id == 0 || id as usize == g0 + 1 { continue } for p in outlines(c, &|k| r[k] == id) { if parea(&p) > 1. { zones.push((*l, id as usize - 1, p)) } } } zones.push((*l, g0, q.loops[0].clone())) }
    }
    // nets the areas' rounds laid again came out of the negotiation raw: they are polished like the rest, vias left alone
    if left == 0 && opt("polish", 6.) > 0. && opt("late", 1.) > 0. { e.late = true; e.hold = q.matched.iter().flatten().copied().collect(); e.polish(&mut us, 3, opt("pbend", 6.) as f32, opt("pvia", 85.) as f32, opt("hug", 0.26) as f32, until); e.late = false }
    if left == 0 && opt("ends", 1.) > 0. { let tuned: std::collections::HashSet<usize> = q.matched.iter().flatten().copied().collect(); e.pad_ends(&mut us, &tuned) }
    if left == 0 && opt("drops", 1.) > 0. { e.straight_drops(&mut us) }
    // the areas' rounds may have laid a matched net again: its length is made good once more at the very end
    if left == 0 && opt("tune", 1.) > 0. { let zl: Vec<(f32, f32)> = if q.mz.len() == q.layers.len() { sl.iter().map(|&g| q.mz[g]).collect() } else { vec![] }; e.tune(&mut us, &q.matched, &q.mtol, q.mvia, &zl, (opt("pbend", 6.) as f32, opt("pvia", 85.) as f32, opt("hug", 0.26) as f32)) }
    let tees = left == 0 && opt("tees", 0.) > 0.; if tees { e.tees(&mut us) }      // off: after the later smoothing it gained nothing on three boards
    if left == 0 && opt("polish", 6.)>0. && !pl.is_empty() {
        if let Some(g) = ground { e.join_drops(&mut us,g,until) }
    }
    // what the last steps laid again has one via at every layer change until its rows are laid anew
    via_rows(&q, &e, &mut us, &role);
    if left == 0 && opt("whole", 1.) > 0. { whole(&mut e, &mut us, 0.1) }
    // Whatever was laid after the areas' last count (polish, lift, rows of vias) may have cut a piece off a supply: the pieces are counted at the
    // very end, joined on free ground, and what finds no way is told as open.
    if let Some(c) = coarse.as_ref().filter(|_| !regions.is_empty()) {
        for turn in 0..4 {
            let w = pieces(&q, &e, c, &regions, &us); let more = left == 0 && turn < 3; if more { us.retain(|u| !(u.seam && u.sealed > 0)) }
            let from = us.len(); if more { us.extend(seams(&q, &e, &regions, &us, &w, &pw)) } let new = us.len() - from; (pcs, npc, pnet) = (w.0, w.1, w.3);
            if new == 0 { break }
            let laid = e.fresh(&mut us, (from..from + new).collect(), threads, spare(until)); for u in us[from..].iter_mut() { if u.sealed > 0 { u.cls = pt[u.net] } }
            let slim: Vec<usize> = (from..us.len()).filter(|&i| us[i].sealed > 0 && pt[us[i].net] != pw[us[i].net]).collect(); let slim = e.fresh(&mut us, slim, threads, spare(until));
            println!("last count {turn}: supplies are {new} connections short of one piece each, {laid} joined by a track on free ground and {slim} by a narrow one, {:.1} s", t0.elapsed().as_secs_f32());
            if laid + slim == 0 { break }
            via_rows(&q, &e, &mut us, &role);
        }
    }
    // the further tracks of the earlier board count as long as they lie free and beside the supply's other copper
    { let bad: Vec<bool> = us.iter().enumerate().map(|(i, u)| u.twin && (u.sealed > 0 || e.amiss(u) > 0 || { let own: Vec<(u32, f32)> = us.iter().enumerate().filter(|(j, v)| *j != i && v.net == u.net && !v.plane && !v.limb && v.sealed == 0 && (!v.twin || *j < i)).flat_map(|(_, v)| v.paths.iter().flatten().map(|&m| (m, e.on[v.cls][m as usize / n])).collect::<Vec<_>>()).collect();
            let bar = off(&e, &own, u.cls, u.net, &u.terms); u.paths.iter().filter(|p| !e.aside(p)).flatten().filter(|&&m| bar[m as usize >> 6] >> (m & 63) & 1 == 1).count() as f32 * e.p > SHARED * 2. })).collect();
        for (u, _) in us.iter().zip(&bad).filter(|w| *w.1 && !w.0.paths.is_empty()) { e.count(u, false) } let mut k = bad.iter(); us.retain(|_| !*k.next().unwrap());
        let with: std::collections::HashSet<usize> = us.iter().filter(|u| u.twin).map(|u| u.net).collect(); for u in us.iter_mut().filter(|u| u.twin || held.contains(&u.net)) { u.stay = false } if !held.is_empty() { println!("supplies: {} of {} kept the further tracks of the earlier board", with.len(), held.len()) } }
    if left == 0 && opt("twins", 1.) > 0. { let (a, b) = twins(&q, &mut e, &mut us, &sl, threads, Instant::now() + std::time::Duration::from_secs_f64(secs as f64 * 0.1)); save_twins(&q, &e, &us, &format!("{}.state", av[2])); if a > 0 { println!("supplies: {a} are laid too thin, further tracks beside them carry the current of {b}, {:.1} s", t0.elapsed().as_secs_f32()) } }
    for u in &us { if u.sealed > 0 { let why = match u.cap { Some(c) => format!(" (no way with at most {c} vias on its layers)"), None if u.lay != 0 => " (no way on its layers)".into(), None => String::new() }; let m = u.terms[0].first().copied().unwrap_or(0) as usize; let p = e.xy(m % n); note(true, format!("sealed {} {}{why} at {:.1},{:.1} {}", q.nets[u.net].name, u.label, p[0], p[1], q.layers[sl[m / n]].name)) } } let mut show = 0; for u in &us { if !u.fixed && u.sealed == 0 && e.clash(u, false) > 0 { show += 1; let id = (u.net + 1) as u32; let w = u.paths.iter().flatten().find(|&&m| foreign(e.seen(u.cls, m as usize, id), id) > 0).copied().or(u.vias.first().copied()).unwrap_or(0) as usize; let p = e.xy(w % n); note(show <= 25, format!("conflict {} {} at {:.1},{:.1} {}", q.nets[u.net].name, u.label, p[0], p[1], q.layers[sl[w / n]].name)) } }
    // a signal keeps no track or via that joins nothing: what a step left behind when it laid the rest of the net another way
    { let mut of = vec![0usize; q.nets.len()]; for u in &us { of[u.net] += 1 } let mut t = Thr::new(&e); let mut n = 0;
      for u in us.iter_mut().filter(|u| e.signal(u) && !u.twin && of[u.net] == 1) { if e.loose(u) { e.tidy(&mut t, u); n += 1 } }
      if n > 0 { println!("loose ends: {n} nets had a track or via that joined nothing, taken out") } }
    // 5 output, straight runs merged
    let mut segs: Vec<(usize, usize, P2, P2, f32)> = vec![]; let mut vias: Vec<(usize, P2)> = vec![]; let mut at = std::collections::HashSet::new();
    // a stretch that two ways of one net share is drawn once, by the wider of them
    let mut widest: Vec<usize> = (0..us.len()).collect(); let all = |i: usize| e.on[us[i].cls].iter().sum::<f32>(); widest.sort_by(|&a, &b| e.cls[us[b].cls].0.total_cmp(&e.cls[us[a].cls].0).then(all(b).total_cmp(&all(a))));
    let mut drawn: std::collections::HashSet<(usize, u32, u32)> = Default::default(); let mut parts: Vec<Vec<Vec<u32>>> = vec![vec![]; us.len()];
    for &i in &widest { let u = &us[i]; for p in &u.paths { let mut cur: Vec<u32> = vec![];
        for w in p.windows(2) { let same = w[0] as usize / n == w[1] as usize / n; if same && !drawn.insert((u.net, w[0].min(w[1]), w[0].max(w[1]))) { if cur.len() > 1 { parts[i].push(std::mem::take(&mut cur)) } else { cur.clear() } continue }
            if cur.is_empty() { cur.push(w[0]) } cur.push(w[1]) }
        if cur.len() > 1 { parts[i].push(cur) } } }
    for (ui, u) in us.iter().enumerate() { let wd = |m: u32| e.on[e.lc(u, m as usize)][m as usize/n]*2.; let tips: std::collections::HashSet<u32> = u.paths.iter().filter(|p| tees && p.len() > 1).flat_map(|p| [p[0], p[p.len() - 1]]).collect(); for p in &parts[ui] { let mut i = 0; while i + 1 < p.len() { let (a, b) = (p[i] as i64, p[i + 1] as i64); if a / n as i64 != b / n as i64 { i += 1; continue } let d = b - a; let w = wd(p[i]).min(wd(p[i + 1])); let mut j = i + 1; while j + 1 < p.len() && !tips.contains(&p[j]) && p[j + 1] as i64 - p[j] as i64 == d && p[j + 1] as usize / n == p[j] as usize / n && wd(p[j]).min(wd(p[j + 1])) == w { j += 1 } segs.push((u.net, sl[a as usize / n], e.xy(a as usize % n), e.xy(p[j] as usize % n), w)); i = j } } if u.rest { continue } for &v in &u.vias { if at.insert(v) { vias.push((u.net, e.xy(v as usize))) } } }
    for u in &us { if u.mate == usize::MAX || q.nets[u.net].mate < u.net { continue } let v = &us[u.mate]; let l = |u: &Unit| -> f32 { segs.iter().filter(|s| s.0 == u.net).map(|s| ((s.2[0] - s.3[0]).powi(2) + (s.2[1] - s.3[1]).powi(2)).sqrt()).sum() };
        let k = ((v.want + 2.5 * e.p) / e.p) as i64; let set: std::collections::HashSet<i64> = u.paths.iter().flatten().map(|&m| m as i64).collect(); let all: Vec<i64> = v.paths.iter().flatten().map(|&m| m as i64).collect(); let near = all.iter().filter(|&&m| (-k..=k).any(|y| (-k..=k).any(|x| set.contains(&(m + y * nx as i64 + x))))).count();
        println!("pair {} {}: {:.1} / {:.1} mm, together {:.0} %, vias {} / {}", q.nets[u.net].name, q.nets[v.net].name, l(u), l(v), 100. * near as f32 / all.len().max(1) as f32, u.vias.len(), v.vias.len()) }
    let supplies = match &coarse { Some(c) => widths(&q, &e, c, &Copper { regions: &regions, outer: &outer, pcs: &pcs }, &role, &segs, &vias, &sl, &pt), None => vec![] };
    for s in &supplies {
        let why = if !s.short() { "" } else if s.pads < s.need - 0.05 && s.spokes { ": SHORT, not possible at these pads (their spokes: join them solid)" } else if s.pads < s.need - 0.05 { ": SHORT, not possible at these pads" } else { ": SHORT" };
        let cut = if s.short() && !s.torn.is_empty() { s.torn.clone() } else if s.short() && s.cut_vias == 0 && s.cut_mm < 0.05 && s.thin.is_empty() { String::new() } else if s.short() { format!(", narrowest around {:.1},{:.1} on {}: {} vias and {:.1} mm of copper{}", s.at[0], s.at[1], q.layers[s.layer].name, s.cut_vias, s.cut_mm, if s.thin.is_empty() { String::new() } else { format!(" and a track of {}", s.thin.iter().map(|w| format!("{w:.2}")).collect::<Vec<_>>().join(" + ") + " mm") }) } else { String::new() };
        println!("width {} {:.1} A: needs {:.1} mm, reaches {:.1} mm from {} to {}{cut}, pads allow {:.1} mm{why}", q.nets[s.net].name, s.amps, s.need, s.got, s.from, s.to, s.pads);
    }
    // a net laid as a track narrower than its current or its class asks for is short as well
    let mut short = supplies.iter().filter(|s| s.short()).map(|s| s.net).collect::<std::collections::BTreeSet<_>>().len();
    // a supply that could not be measured is not shown to be wide enough: it is named and counts with them
    let blank: Vec<usize> = (0..nn).filter(|&i| measured(&q, &role, i) && q.nets[i].pads.len() > 1 && !supplies.iter().any(|s| s.net == i)).collect();
    for &i in &blank { println!("width {} {:.1} A: not measured, fewer than two parts with {MAIN_PAD} mm2 of pads carry it (state its ends in [[dcdrop]] from/to): counts as SHORT", q.nets[i].name, q.nets[i].amps) }
    short += blank.len();
    for (i, p) in return_vias(&q, &e, &mut us, ground, &sl, &pl, false) {
        println!("return {} at {:.1},{:.1}: no ground via within {:.1} mm of the layer change", q.nets[i].name, p[0], p[1], q.nets[i].ret);
    }
    for u in us.iter().filter(|u| !u.plane && !u.fixed && !u.twin && !u.limb && !u.paths.is_empty() && matches!(role[u.net], b'S' | b'O')) {
        let amps = q.nets[u.net].amps; let g: Vec<&Unit> = std::iter::once(u).chain(us.iter().filter(|v| v.twin && v.net == u.net && v.sealed == 0)).collect(); let beside = if g.len() > 1 { format!(" beside {} mm", g[1..].iter().map(|v| format!("{:.2}", e.cls[v.cls].0 * 2.)).collect::<Vec<_>>().join(" and ")) } else { String::new() };
        if g.len() > 1 && carried(&q, &e, &sl, &g, amps) { println!("width {} {amps:.1} A: {} tracks beside each other carry it, {:.2} mm{beside}", q.nets[u.net].name, g.len(), e.cls[u.cls].0 * 2.); continue } let (w, laid) = weakest(&e, u, &|l| need_on(u.net, l));
        // the vias the current needs, not the number the rows are laid for; a unit laid again after the last rows has one via per change
        let (nv, got) = (via_full(amps, q.per_via(u.net)), if u.vias.is_empty() { 0 } else if u.rows { u.fewest } else { 1 });
        let few = if got > 0 && got < nv { format!(", {got} of {nv} vias at a layer change") } else { String::new() };
        if laid < w - 0.05 || !few.is_empty() { short += 1; println!("width {} {:.1} A: needs {:.2} mm, reaches {:.2} mm as a track{beside}{few}: SHORT", q.nets[u.net].name, amps, w, laid) }
    }
    // so is a supply too light for the measure above, where a track stands in for its area
    let mut light: BTreeMap<usize, (f32, f32, f32)> = BTreeMap::new();
    for u in us.iter().filter(|u| u.amps > 0. && u.sealed == 0 && !supplies.iter().any(|s| s.net == u.net)) { let (w, laid) = weakest(&e, u, &|l| track_need(&q, sl[l], u.amps)); if laid < w - 0.05 { let l = light.entry(u.net).or_insert((u.amps, w, laid)); if laid / w < l.2 / l.1 { *l = (u.amps, w, laid) } } }
    for (i, (a, w, laid)) in &light { short += 1; println!("width {} {a:.1} A: needs {w:.2} mm, reaches {laid:.2} mm where a track joins its areas: SHORT", q.nets[*i].name) }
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
    fs::write(&av[2], o).unwrap(); fs::write(format!("{}.report.txt", av[2]), full()).unwrap(); let len: f32 = segs.iter().map(|s| ((s.2[0] - s.3[0]).powi(2) + (s.2[1] - s.3[1]).powi(2)).sqrt()).sum(); let sealed = us.iter().filter(|u| u.sealed > 0).count();
    let cut = CUT.load(Relaxed);
    if cut > 0 { let who = [(1, "the search"), (2, "the repair"), (4, "joining the pins the areas cut off")].iter().filter(|w| cut & w.0 > 0).map(|w| w.1).collect::<Vec<_>>().join(" and ");
        println!("stopped on the time limit of {secs:.0} s, which ended {who}{}", if cut & 1 > 0 { "" } else { "; the search before it had settled, more time does not change that part" }) }
    println!("result conflicts {left} sealed {sealed} blind {blind} rule_errors {errs} open {open} width_short {short} width_unmeasured {} tracks {} vias {} length {:.0} mm areas {} time {:.1} s stopped {} rounds {}", blank.len(), segs.len(), vias.len(), len, zones.len(), t0.elapsed().as_secs_f32(), (cut > 0) as u8, e.rounds);
}
// ------------------------------------------------------------------ copper areas on the plane layers
const EARLIER: u8 = 60; // price of a via of the earlier board on the middle line of a wide corridor, in eighths of a cell
const CELL: f32 = 0.25;
const PLAN_STEPS: u64 = 8_000_000;    // steps of the search the corridors may take to settle at once; then one after the other
const HEAVY_A: f32 = 1.5;     // a pour supply from this current on gets wide corridors, via groups and a measured width
const SIDE: f32 = 3.5;        // mm, how far from a layer change its further vias may stand
/// mm of copper a further track of an earlier result may share with the supply's others, near its ends
const SHARED: f32 = 3.;
const TWIN: usize = 25;       // what a further track of a supply is worth: less than any connection, see twins()
const VIA_PITCH: f32 = 0.7;   // mm between the vias of one group
const BLOCK: f32 = 6.;
const BRANCH: f32 = 0.8;       // half width of the branch from a supply's corridor to a large pad that is no main part
const HALF: [f32; 8] = [0.1, 0.3, 0.8, 1.6, 2.0, 3.0, 4.0, 6.0]; // half widths a supply corridor may have
/// A corridor as the first plan laid it: group of supplies, net, what it joins, laid with the narrow ones, half width, vias, ways
#[derive(Clone)]
struct Line { group: usize, net: usize, key: u64, light: bool, half: f32, vias: Vec<u32>, paths: Vec<Vec<u32>> }
struct Plan { /** the corridors of the first plan */ lines: Vec<Line>, c: Eng, regions: Vec<(usize, Vec<u16>)>, spine: Vec<(usize, P2, f32)>, change: Vec<(usize, P2)>, heavy: Vec<Vec<Unit>> }

/// Does plane `j` of `pl` carry the areas of the supplies?  Those between the first and the last do, which stay ground; of two planes
/// the second does.
fn supplies_on(pl: &[usize], j: usize) -> bool { j > 0 && (j + 1 < pl.len() || pl.len() == 2) }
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
    let inp: Vec<usize> = (0..pl.len()).filter(|&j| supplies_on(pl, j)).map(|j| pl[j]).collect();
    let of = |r: u8| (0..nn).filter(|&i| role[i] == r).collect::<Vec<_>>();
    let mut groups = vec![(vec![pl[0]], of(b'G'))];
    if !inp.is_empty() { groups.push((inp, of(b'P'))) }
    // [power] area_layers: a layer of its own beside the one the role gives; the nets that share it lie side by side
    for &l in pl { let ids: Vec<usize> = (0..nn).filter(|&i| q.more.contains(&(i, l))).collect(); if !ids.is_empty() { groups.push((vec![l], ids)) } }
    let mut regions: Vec<(usize, Vec<u16>)> = pl.iter().map(|&l| (l, vec![])).collect();
    let mut lines: Vec<Line> = vec![]; let mut spine: Vec<(usize, P2, f32)> = vec![];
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
            // a corridor changes its layer where the earlier board leaves room for the vias of it
            if before && !e.taken.is_empty() && c.sv[0][k] != WALL { let r = 6i32; let (mut all, mut hit) = (0, 0);
                for y in (fy - r).max(0)..=(fy + r).min(e.ny as i32 - 1) { for x in (fx - r).max(0)..=(fx + r).min(e.nx as i32 - 1) { all += 1; hit += (e.taken[y as usize * e.nx + x as usize] != FREE) as usize } }
                c.vbias[k] = (EARLIER as usize * hit / all.max(1)) as u8 }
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
            // a board that goes on: a wide corridor looks for its way between the vias of the earlier tracks, for each of them on its
            // middle line costs a net that was laid. Only a price: where there is no way between them the corridor still comes first
            if e.goes { for t in q.traces.iter().filter(|t| q.nets[t.net].amps < HEAVY_A) { let r = q.rv(t.net) + q.keep(t.net) + 0.12 + CELL / 2.;
                for s in t.pts.windows(2).filter(|s| s[0].0 != s[1].0) { let a = s[1].1; let (x0, y0, x1, y1) = c.window([a[0], a[1], a[0], a[1]], r);
                    for y in y0..=y1 { for x in x0..=x1 { let k = y * c.nx + x; let p = c.xy(k); if (p[0] - a[0]).hypot(p[1] - a[1]) < r { for l in 0..nl { let b = &mut c.bias[l * cn + k]; *b = (*b).max(EARLIER) } } } } } } }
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
        let mut tight = 0; let mut joins: Vec<usize> = vec![];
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
                    if t.is_empty() { tight += 1 } else { terms.push((t, u.fixed && !u.rest)) }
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
            // a main part with small pads only is one end of the corridor: any of its pads will do. Where two other main parts have large pads
            // the corridor runs between those, and the small one joins it with a branch: a tight place at its pads must not make all of it narrow
            let mut small: Vec<Vec<u32>> = vec![]; let broad = if before && q.nets[i].amps >= HEAVY_A { main_parts(q, &q.nets[i]).iter().filter(|(_, m)| (0..of_pad.len()).any(|a| m.contains(&of_pad[a]) && terms[a].1)).count() } else { 0 };
            if before && q.nets[i].amps >= HEAVY_A { for (_, m) in main_parts(q, &q.nets[i]) {
                let at: Vec<usize> = (0..of_pad.len()).filter(|&a| m.contains(&of_pad[a])).collect(); if at.len() < 2 || at.iter().any(|&a| terms[a].1) { continue }
                let all = at.iter().flat_map(|&a| terms[a].0.clone()).collect(); if broad > 1 { small.push(all) } else { of_pad.push(of_pad[at[0]]); terms.push((all, true)) } } }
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
                for t in small { joins.push(us.len()); us.push(Unit { net: i, terms: vec![t, main[0].clone()], want: want(i) / 2. + more, mate: usize::MAX, ..Default::default() }) }
                us.push(Unit { net: i, terms: main, want: all + more, mate: usize::MAX, ..Default::default() })
            }
            else if before { if q.nets[i].pads.len() >= 12 {
                let mut by: std::collections::BTreeMap<(i32, i32), Vec<u32>> = Default::default();
                for (t, _) in &terms { let a = c.xy(t[0] as usize % cn); by.entry(((a[0] / BLOCK) as i32, (a[1] / BLOCK) as i32)).or_default().extend(t) }
                if by.len() > 1 { us.push(Unit { net: i, terms: by.into_values().collect(), want: 0.3, mate: usize::MAX, len: 1e6, light: true, ..Default::default() }) } } }
            else { us.push(Unit { net: i, terms: terms.into_iter().map(|t| t.0).collect(), want: 0.3, mate: usize::MAX, len: 1e6, light: true, ..Default::default() }) }
        }
        if tight > 0 { println!("areas: {tight} vias stand too close to other nets for an area to reach them") }
        if us.is_empty() { heavy.push(vec![]); continue }
        // a corridor of the earlier board that joins the same pads lies as it did, where nothing new stands in its way
        let keys: Vec<u64> = us.iter().map(state_pads).collect(); let mut same = vec![false; us.len()]; let mut used: Vec<usize> = vec![];
        if before && !e.lines.is_empty() {
            for i in 0..us.len() { let id = (us[i].net + 1) as u16; let free = |s: u16| s == FREE || s == id;
                let Some((n, l)) = e.lines.iter().enumerate().find(|(n, l)| !used.contains(n) && l.group == gi && l.net == us[i].net && l.key == keys[i] && !l.paths.is_empty()) else { continue }; let Some(h) = HALF.iter().position(|h| (h - l.half).abs() < 1e-3) else { continue };
                if !l.paths.iter().flatten().all(|&m| (m as usize) < nl * cn && free(c.st[h][m as usize])) || !l.vias.iter().all(|&k| (k as usize) < cn && free(c.sv[0][k as usize])) { continue }
                let u = &mut us[i]; u.cls = h; u.paths = l.paths.clone(); u.vias = l.vias.clone(); u.fixed = true; same[i] = true; used.push(n); if l.light { u.len = 1e6; u.light = true } }
            println!("areas: {} of {} corridors as the earlier board had them", same.iter().filter(|&&s| s).count(), us.len()) }
        if before { for (u, k) in us.iter_mut().zip(&keys) { u.label = format!("{} corridor {k}", q.nets[u.net].name) } }
        // a corridor that stands becomes a wall for every other net
        let wall = |c: &mut Eng, u: &Unit| { let id = (u.net + 1) as u16; for b in 0..HALF.len() { for &m in &u.cells[b] { Eng::put(&mut c.st[b][m as usize], id) } } };
        // heavy corridors, the heaviest first: each takes the widest class that still exists and then stands
        // as a wall for all that is laid later, so it keeps that width
        let mut t = Thr::new(&c);
        let mut order: Vec<usize> = (0..us.len()).filter(|&i| before && us[i].len < 1e6 || us[i].fixed).collect();
        order.sort_by(|&a, &b| same.get(b).cmp(&same.get(a)).then(joins.contains(&a).cmp(&joins.contains(&b))).then(q.nets[us[b].net].amps.partial_cmp(&q.nets[us[a].net].amps).unwrap()));
        for &i in &order {
            if before && !same[i] {
                if joins.contains(&i) { let on: Vec<u32> = us.iter().filter(|u| u.net == us[i].net).flat_map(|u| u.paths.iter().flatten().copied()).collect(); if !on.is_empty() { us[i].terms[1] = on } }
                let top = (1..HALF.len()).find(|&h| HALF[h] >= 0.95 * us[i].want).unwrap_or(HALF.len() - 1);
                let mut got = None;
                for h in (0..=top).rev() { us[i].cls = h; got = c.route(&mut t, &us[i]); if got.is_some() { break } }
                if got.is_none() { t.lax = true; t.missed = 0; got = c.route(&mut t, &us[i]); t.lax = false; println!("corridor {}: {} of {} large pads walled in", q.nets[us[i].net].name, t.missed, us[i].terms.len()) }
                let Some((paths, vias, _)) = got else { continue };
                // a branch that gets no more than the narrowest corridor is laid together with those
                if us[i].cls <= 1 && joins.contains(&i) { us[i].len = 1e6; us[i].light = true; continue }
                us[i].paths = paths; us[i].vias = vias; us[i].fixed = true;
            }
            c.stamp(&mut t, &mut us[i]);
            c.count(&us[i], false);
            wall(&mut c, &us[i]);
        }
        // the vias of the parts that stand on a corridor will cut holes into it. Once every heavy corridor has its place,
        // each may take a wider class to make up for that, where the others leave the room: none is squeezed by it
        for &i in order.iter().filter(|&&i| before && !same[i]) {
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
        us.retain(|u| !u.paths.is_empty() || !u.fixed && (!before || u.len >= 1e6));
        // narrow corridors: all at once, narrower where they cross
        for u in us.iter_mut().filter(|u| !u.fixed) { u.cls = 1 }
        let mut left = 0;
        if us.iter().any(|u| !u.fixed) {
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
        if before { us.retain(|u| !u.paths.is_empty()); for u in us.iter_mut() { u.fixed = true }
            lines.extend(us.iter().map(|u| Line { group: gi, net: u.net, key: u.label.rsplit(' ').next().and_then(|k| k.parse().ok()).unwrap_or(0), light: u.light, half: HALF[u.cls], vias: u.vias.clone(), paths: u.paths.clone() })) }
        // on a board that goes on the narrow ones are planned again later, through the vias that stand then
        heavy.push(us.iter().filter(|u| u.fixed && !(before && e.goes && u.light)).cloned().collect());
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
    Plan { lines, c, regions, spine, change, heavy }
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

/// Where a via of another net would lie on a track or a via of the earlier board, see Eng::taken.
fn taken(q: &Input, e: &Eng, traces: &[Trace]) -> Vec<u16> {
    let mut m = vec![FREE; e.n];
    let (rv, rh) = e.vcl.iter().fold((0f32, 0f32), |r, v| (r.0.max(v.0), r.1.max(v.1)));
    for t in traces { let (id, cl) = ((t.net + 1) as u16, q.nets[t.net].cl); for w in t.pts.windows(2) {
        let (a, b) = (w[0].1, w[1].1);
        // a change of layer is a via of that net, else it is a piece of track
        let r = if w[0].0 != w[1].0 { (q.rv(t.net) + rv + cl).max(rh * 2. + q.hh) } else { t.w / 2. + rv + cl } - EPS;
        let (x0, y0, x1, y1) = e.window([a[0].min(b[0]), a[1].min(b[1]), a[0].max(b[0]), a[1].max(b[1])], r);
        for y in y0..=y1 { for x in x0..=x1 { let k = y * e.nx + x; if m[k] != id && seg_pt(a, b, e.xy(k)) < r { Eng::put(&mut m[k], id) } } }
    } }
    m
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
        for u in us.iter().filter(|u| !u.rest) { for &v in &u.vias {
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

/// Joints taken over from an earlier run that no longer end on a via or a drilled pad of their net at both ends are given back.
fn loose_joints(q: &Input, e: &Eng, us: &mut Vec<Unit>) -> usize {
    let was = us.len();
    loop {
        let mut at: std::collections::HashSet<(usize, usize)> = us.iter().filter(|u| u.sealed == 0).flat_map(|u| u.vias.iter().map(move |&v| (u.net, v as usize))).collect();
        for d in q.pads.iter().filter(|d| d.hole > 0.) { let (x, y) = (((d.c[0] - e.o[0]) / e.p).round(), ((d.c[1] - e.o[1]) / e.p).round()); if x >= 0. && y >= 0. && x < e.nx as f32 && y < e.ny as f32 { at.insert((d.net, y as usize * e.nx + x as usize)); } }
        let keeps = |u: &Unit| !u.seam || u.sealed > 0 || { let on: std::collections::HashSet<u32> = u.paths.iter().flatten().copied().collect(); u.terms.iter().all(|t| t.iter().any(|m| on.contains(m) && !u.vias.contains(&(*m % e.n as u32)) && at.contains(&(u.net, *m as usize % e.n)))) };
        let (stay, go): (Vec<Unit>, Vec<Unit>) = std::mem::take(us).into_iter().partition(|u| keeps(u)); *us = stay; if go.is_empty() { return was - us.len() } for u in &go { e.count(u, false) }
    }
}
/// The copper of a supply that vias and tracks cut into pieces, joined by tracks. A single pin that looks for the main piece of its net
/// finds it only near by, and pieces that lie beside each other far from it never meet. So every net gets the shortest tree over its
/// pieces, from via to via, and each branch is a connection of its own: it may use every layer and the repair may move others for it.
fn seams(q: &Input, e: &Eng, regions: &[(usize, Vec<u16>)], us: &[Unit], w: &Pieces, cls: &[usize]) -> Vec<Unit> {
    fn find(u: &mut Vec<usize>, mut a: usize) -> usize { while u[a] != a { u[a] = u[u[a]]; a = u[a] } a }
    const ENDS: usize = 12;             // vias offered at either end of a branch
    let mut out = vec![]; let supply: std::collections::HashSet<usize> = us.iter().filter(|u| u.plane).map(|u| u.net).collect();
    let mut by: BTreeMap<usize, Vec<usize>> = BTreeMap::new(); for (i, u) in us.iter().enumerate() { if supply.contains(&u.net) && u.sealed == 0 { by.entry(u.net).or_default().push(i) } }
    for (net, list) in by {
        let id = (net + 1) as u16;
        // every via and plated hole of the net, joined where they share a piece of copper, a pad or a track. The vias of layer changes
        // and of large pads come in one unit for the whole net: only what they touch joins them, as in check()
        let mut at: Vec<usize> = vec![]; let mut up: Vec<usize> = vec![]; let mut pads: Vec<(usize, usize)> = vec![]; let mut first: HashMap<(u8, usize), usize> = HashMap::new();
        let mut tie = |up: &mut Vec<usize>, key: (u8, usize), i: usize| { let f = *first.entry(key).or_insert(i); let (a, b) = (find(up, f), find(up, i)); up[a] = b };
        let under = |k: usize| (0..regions.len()).filter_map(move |l| { let z = w.0[l][k]; (z > 0 && w.3[z as usize] == id).then_some(z as usize) });
        for &i in &list { if let (Some(p), false) = (us[i].pin, us[i].vias.is_empty()) { pads.push((at.len(), p)) } for &v in &us[i].vias { let k = v as usize; at.push(k); up.push(at.len() - 1); let n = at.len() - 1; if let Some(p) = us[i].pin { tie(&mut up, (3, q.pads[p].grp), n) } if us[i].pin.is_some() || !us[i].paths.is_empty() { tie(&mut up, (0, i), n) } tie(&mut up, (2, k), n); for z in under(k) { tie(&mut up, (1, z), n) } } }
        for (p, d) in q.pads.iter().enumerate().filter(|(_, d)| d.hole > 0. && d.net == net) { let (x, y) = (((d.c[0] - e.o[0]) / e.p).round(), ((d.c[1] - e.o[1]) / e.p).round()); if x < 0. || y < 0. || x >= e.nx as f32 || y >= e.ny as f32 { continue }
            let k = y as usize * e.nx + x as usize; pads.push((at.len(), p)); at.push(k); up.push(at.len() - 1); let n = at.len() - 1; tie(&mut up, (2, k), n); tie(&mut up, (3, d.grp), n); for z in under(k) { tie(&mut up, (1, z), n) } }
        let rv = q.rv(net); let own: Vec<usize> = (0..q.pads.len()).filter(|&p| q.pads[p].net == net).collect();
        for n in 0..at.len() { let v = e.xy(at[n]); for &p in &own { let d = &q.pads[p]; if v[0] > d.bb[0] - rv && v[0] < d.bb[2] + rv && v[1] > d.bb[1] - rv && v[1] < d.bb[3] + rv && dist(&d.poly, v) < rv { tie(&mut up, (3, d.grp), n); pads.push((n, p)) } } }
        // tracks of the net touch the vias they pass
        let spot: HashMap<usize, usize> = at.iter().enumerate().map(|(n, &k)| (k, n)).collect();
        for &i in list.iter().filter(|&&i| !us[i].plane || us[i].vias.is_empty()) { for &m in us[i].paths.iter().flatten() { if let Some(&n) = spot.get(&(m as usize % e.n)) { tie(&mut up, (0, i), n) } } }
        let root: Vec<usize> = (0..at.len()).map(|i| find(&mut up, i)).collect();
        // copper that no pin of the net stands on needs no track
        let held: std::collections::HashSet<usize> = pads.iter().map(|&(i, _)| root[i]).collect();
        let stay: Vec<usize> = (0..at.len()).filter(|&i| held.contains(&root[i])).collect(); let mut now = vec![0; at.len()]; for (n, &i) in stay.iter().enumerate() { now[i] = n }
        pads.iter_mut().for_each(|w| w.0 = now[w.0]); let at: Vec<usize> = stay.iter().map(|&i| at[i]).collect(); let root: Vec<usize> = stay.iter().map(|&i| root[i]).collect();
        let mut names: Vec<usize> = root.clone(); names.sort(); names.dedup(); if names.len() < 2 { continue }
        let xy: Vec<P2> = at.iter().map(|&a| e.xy(a)).collect(); let far = |a: usize, b: usize| (xy[a][0] - xy[b][0]).hypot(xy[a][1] - xy[b][1]);
        let part: Vec<usize> = root.iter().map(|r| names.binary_search(r).unwrap()).collect(); let mut of: Vec<Vec<usize>> = vec![vec![]; names.len()]; for (i, &p) in part.iter().enumerate() { of[p].push(i) }
        // the tree grows from the largest piece; `near`: distance to the tree, and the via there
        let start = (0..of.len()).max_by_key(|&p| (of[p].len(), std::cmp::Reverse(p))).unwrap(); let mut inside = vec![false; of.len()]; let mut near = vec![(f32::MAX, 0usize); at.len()]; let mut add = start; let (new, mut tree) = (out.len(), vec![]);
        loop {
            inside[add] = true; for i in 0..at.len() { if !inside[part[i]] { for &j in &of[add] { let d = far(i, j); if d < near[i].0 { near[i] = (d, j) } } } }
            let Some(i) = (0..at.len()).filter(|&i| !inside[part[i]]).min_by(|&a, &b| near[a].0.total_cmp(&near[b].0)) else { break };
            let (d, j) = near[i]; let ends = |p: usize, c: usize| -> Vec<u32> { let mut v = of[p].clone(); v.sort_by(|&a, &b| far(a, c).total_cmp(&far(b, c))); v.truncate(ENDS); let mut t: Vec<u32> = v.iter().flat_map(|&a| (0..e.nl).map(move |l| (l, a))).map(|(l, a)| (l * e.n + at[a]) as u32).collect(); t.sort(); t.dedup(); t };
            out.push(Unit { net, cls: cls[net], terms: vec![ends(part[i], j), ends(part[j], i)], len: d, sealed: 1, seam: true, mate: usize::MAX, label: format!("{} at {:.1},{:.1}", q.nets[net].name, xy[i][0], xy[i][1]), ..Default::default() });
            add = part[i]; tree.push((part[i], part[j]));
        }
        // what each branch carries: the current of the pads behind it, seen from the first main part of the supply. All of it where a
        // main part lies there, or where the first one has pads on both sides
        let t = &q.nets[net]; if q.nets[net].kind != b'P' || t.amps <= 0. { continue } let mains = main_parts(q, t); let first: &[usize] = mains.first().map_or(&[], |m| &m.1);
        for (b, u) in out[new..].iter_mut().enumerate() {
            let mut off = vec![false; of.len()]; off[tree[b].0] = true; for &(a, to) in &tree[b + 1..] { if off[to] { off[a] = true } }
            let here = |side: bool, m: &[usize]| pads.iter().any(|&(i, p)| off[part[i]] == side && m.contains(&p));
            let far = !here(true, first); let whole = if far { mains.iter().any(|m| here(true, &m.1)) } else { mains.len() > 1 && (here(false, first) || mains[1..].iter().any(|m| here(false, &m.1))) };
            let some: std::collections::BTreeSet<usize> = pads.iter().filter(|&&(i, p)| off[part[i]] == far && !first.contains(&p)).map(|w| w.1).collect();
            u.amps = if whole { t.amps } else { some.iter().map(|&p| pin_amps(q, t, p)).sum::<f32>().clamp(0.01, t.amps) };
        }
    }
    out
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
        if (e.sv[e.vk(net)][k] == FREE || e.sv[e.vk(net)][k] == id) && e.land.iter().enumerate().any(|(j, m)| m[k] == id || (loose >> j & 1 == 1 && m[k] == e.gnd)) { v.push(((if d.big { ((p[0] - d.c[0]).powi(2) + (p[1] - d.c[1]).powi(2)).sqrt() } else { a } * 1000.) as i32 + if !d.big && !e.demand.is_empty() { (e.reserve * 500. * e.demand[k] as f32) as i32 } else { 0 }, k)) } } }
    v.sort_by_key(|&(d, k)| (e.rank(k, net), d, k)); let sp = (0.7 / e.p).round() as i32; let least = VIA_PITCH.max(e.pitch); let mut got = 0; let mut t = TIES.lock().unwrap(); for (_, m) in v { if got >= want || got > 0 && e.on_earlier(m, net) { break } if t.iter().any(|&(o, k)| { let k = k as usize; let (a, b) = ((k % e.nx) as i32 - (m % e.nx) as i32, (k / e.nx) as i32 - (m / e.nx) as i32); let s = if o == net { sp } else { sp + 3 }; a * a + b * b < s * s || ((a * a + b * b) as f32).sqrt() * e.p < least - EPS }) { continue } got += 1; t.push((net, m as u32)) } got }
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
        for u in us.iter().filter(|u| !u.rest) { for &v in &u.vias { let p = e.xy(v as usize); cut(&mut m, *l, [p[0], p[1], p[0], p[1]], q.rv(u.net) + half, u.net, false, &|s| ((s[0] - p[0]).powi(2) + (s[1] - p[1]).powi(2)).sqrt()) } }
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
    // a track in place of an area ends on an area: the vias there stand on it too
    let load = |u: &Unit| if u.amps > 0. { u.amps } else if !u.plane && !u.limb && role[u.net] == b'S' { q.nets[u.net].amps } else { 0. };
    let todo = |u: &Unit| !u.fixed && !u.rows && (!u.vias.is_empty() || u.seam && !u.paths.is_empty()) && via_need(load(u), q.per_via(u.net)) > 1;
    if !us.iter().any(todo) { return }
    let mut t = Thr::new(e);
    let (n, nx, ny) = (e.n, e.nx as i64, e.ny as i64);
    let mine: Vec<(usize, u32)> = us.iter().flat_map(|u| u.vias.iter().map(move |&v| (u.net, v))).collect();
    for u in us.iter_mut().filter(|u| todo(u)) {
        // a supply that is a track from pin to pin; what is left of an earlier row does not ask for a row of its own
        if u.amps == 0. { e.new_rows(&mut t, u); continue }
        let (want, id) = (via_need(load(u), q.per_via(u.net)), (u.net + 1) as u32); let vk = e.vk(u.net); let join = u.amps > 0.;
        let free = |l: usize, k: usize| { let s = e.st[u.cls][l * n + k]; (s == FREE || s == id as u16) && foreign(e.occ[u.cls][l * n + k].load(Relaxed), id) == 0 };
        let site = |k: usize| { let s = e.sv[vk][k]; (s == FREE || s == id as u16) && foreign(e.ov[vk][k].load(Relaxed), id) == 0 && e.oh[vk][k].load(Relaxed) == 0 };
        let mut first = u.vias.clone();
        let area = |k: usize| e.land.iter().any(|m| m[k] == id as u16);
        // a via at the tip of an area gets its current through the tip: places well inside come first
        let deep = |k: usize| { let r = (VIA_PITCH / e.p).ceil() as i64; let (x, y) = (k as i64 % nx, k as i64 / nx); (0..8).all(|d| { let (x, y) = (x + DX[d] as i64 * r, y + DY[d] as i64 * r); x >= 0 && y >= 0 && x < nx && y < ny && area((y * nx + x) as usize) }) };
        if u.seam { for p in &u.paths { for &m in [p[0], p[p.len() - 1]].iter() { let k = m as usize % n;
            if !first.contains(&(k as u32)) && !q.pads.iter().any(|d| d.hole > 0. && d.net == u.net && inside(&d.poly, e.xy(k))) { first.push(k as u32) } } } }
        let (mut vias, mut stubs) = (u.vias.clone(), vec![]);
        u.fewest = usize::MAX;
        for &v in &first {
            let v = v as usize;
            let layers: Vec<usize> = (0..e.nl).filter(|&l| u.paths.iter().flatten().any(|&m| m as usize == l * n + v)).collect();
            let mut got = 1; let down = join && area(v);
            // under a wide track there is room for vias without a stub
            if join { let step = (VIA_PITCH / e.p).ceil() as i64; let half = layers.iter().map(|&l| e.on[u.cls][l]).fold(e.cls[u.cls].0, f32::min); let r = ((half - q.rv(u.net)) / e.p).max(0.);
                got += mine.iter().filter(|w| w.0 == u.net && w.1 as usize != v && !first.contains(&w.1)).filter(|w| { let (a, b) = (e.xy(w.1 as usize), e.xy(v)); (a[0] - b[0]).hypot(a[1] - b[1]) <= half }).count(); let m = (r / step as f32) as i64;
                let mut near: Vec<(i64, i64)> = (-m..=m).flat_map(|b| (-m..=m).map(move |a| (a * step, b * step))).filter(|w| ((w.0 * w.0 + w.1 * w.1) as f32).sqrt() <= r).collect(); near.sort_by_key(|w| (w.0 * w.0 + w.1 * w.1, *w));
                for (inner, (a, b)) in near.iter().map(|&w| (true, w)).chain(near.iter().map(|&w| (false, w))) { if got >= want { break } let (x, y) = ((v % e.nx) as i64 + a, (v / e.nx) as i64 + b); if x < 0 || y < 0 || x >= nx || y >= ny { continue }
                    let c = (y * nx + x) as usize; let apart = |&o: &u32| { let (a, b) = ((o as i64 % nx - x) as f32 * e.p, (o as i64 / nx - y) as f32 * e.p); a * a + b * b >= VIA_PITCH * VIA_PITCH - EPS };
                    if site(c) && vias.iter().chain(&first).all(apart) && (!down || area(c)) && (!inner || !down || deep(c)) && layers.iter().all(|&l| e.laid(u.cls, l * n + v, id as u16) == u.cls) { vias.push(c as u32); got += 1 } } }
            for ring in if down { 1..=6i64 } else { 1..=3 } {
                let (inner, ring) = (down && ring <= 3, (ring - 1) % 3 + 1);
                for d in 0..8 {
                    if got >= want { break }
                    let step = (VIA_PITCH / (e.p * if d % 2 == 1 { 1.4142 } else { 1. })).ceil() as i64 * ring;
                    let at = |i: i64| ((v % e.nx) as i64 + DX[d] as i64 * i, (v / e.nx) as i64 + DY[d] as i64 * i);
                    let (x, y) = at(step);
                    if x < 0 || y < 0 || x >= nx || y >= ny { continue }
                    let line: Vec<usize> = (0..=step).map(|i| { let (x, y) = at(i); (y * nx + x) as usize }).collect();
                    let c = line[step as usize];
                    let apart = |&o: &u32| { let (a, b) = ((o as i64 % nx - x) as f32 * e.p, (o as i64 / nx - y) as f32 * e.p); a * a + b * b >= VIA_PITCH * VIA_PITCH - EPS };
                    if !site(c) || down && !area(c) || inner && !deep(c) || !vias.iter().all(apart) || !layers.iter().all(|&l| line.iter().all(|&k| free(l, k))) { continue }
                    vias.push(c as u32);
                    let on = |l: usize| line.iter().map(move |&k| (l * n + k) as u32);for &l in &layers { stubs.push(on(l).collect::<Vec<u32>>()) }
                    got += 1;
                }
            }
            u.fewest = u.fewest.min(got);
        }
        u.rows = true;
        if stubs.is_empty() && vias.len() == u.vias.len() { continue }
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
    /// Flow from s to t, not more than `limit`. In rounds (Dinic): how far every node is from s, then every shortest way that is still open is
    /// filled in one go. One way per search took minutes on the ground of a large board.
    fn run(&mut self, s: usize, t: usize, limit: i64) -> i64 {
        let n = self.first.len(); let mut sum = 0i64;
        let (mut far, mut todo, mut way): (Vec<u32>, Vec<u32>, Vec<u32>) = (vec![NONE; n], vec![], vec![]);
        while sum < limit {
            far.fill(NONE); far[s] = 0; todo.clear(); todo.push(s as u32); let mut at = 0;
            while at < todo.len() && far[t] == NONE {
                let a = todo[at] as usize; at += 1; let mut i = self.first[a];
                while i != NONE { let b = self.to[i as usize] as usize; if self.left[i as usize] > 0 && far[b] == NONE { far[b] = far[a] + 1; todo.push(b as u32) } i = self.next[i as usize] }
            }
            if far[t] == NONE { break }
            // from s a step further each time; a node without a way on is left for good (its arc stays at the end)
            let mut arc = self.first.clone(); way.clear(); let mut a = s;
            while sum < limit {
                if a == t {
                    let add = way.iter().map(|&i| self.left[i as usize]).min().unwrap_or(0).min((limit - sum).min(i32::MAX as i64) as i32);
                    let mut full = way.len();
                    for (j, &i) in way.iter().enumerate().rev() { self.left[i as usize] -= add; self.left[i as usize ^ 1] += add; if self.left[i as usize] == 0 { full = j } }
                    sum += add as i64;
                    if full == way.len() { break }          // the limit is reached
                    a = self.to[way[full] as usize ^ 1] as usize; way.truncate(full); continue
                }
                let i = arc[a];
                if i == NONE { let Some(back) = way.pop() else { break }; a = self.to[back as usize ^ 1] as usize; arc[a] = self.next[arc[a] as usize]; continue }
                let b = self.to[i as usize] as usize;
                if self.left[i as usize] > 0 && far[b] == far[a] + 1 { way.push(i); a = b } else { arc[a] = self.next[i as usize] }
            }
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
struct Supply { net: usize, amps: f32, need: f32, got: f32, pads: f32, from: String, to: String, at: P2, layer: usize, cut_vias: usize, cut_mm: f32, /** widths of the tracks it goes through */ thin: Vec<f32>, torn: String, spokes: bool }
impl Supply { fn short(&self) -> bool { self.got < self.need - 0.05 } }

/// Layers a supply may lie on, as the measure sees them: the plane layers, then the outer areas around its pads.
struct Copper<'a> { regions: &'a [(usize, Vec<u16>)], outer: &'a [(usize, Vec<u16>)], pcs: &'a [Vec<u32>] }

const MAIN_PAD: f32 = 1.2;      // mm2: a pad from this size on carries a share of the supply's current
const CUT_UNIT: f32 = 16.;      // flow units of one coarse cell of reference copper

/// The parts a supply's current flows between: those with the most pad copper on the net, however many pads it is spread over. First
/// the largest; the others are parts with at least a quarter of the second largest. Parts with one pad only (test points) are no part of
/// the path as long as two others are there, and copper that is already on the board is no part at all.
fn main_parts<'a>(q: &'a Input, t: &Net) -> Vec<(&'a str, Vec<usize>)> {
    let mut parts: HashMap<&str, (f32, Vec<usize>)> = HashMap::new();
    for &p in t.pads.iter().filter(|&&p| !q.pads[p].part.starts_with('@')) { let v = parts.entry(q.pads[p].part.as_str()).or_insert((0., vec![])); v.0 += parea(&q.pads[p].poly); v.1.push(p) }
    // a part with a large pad carries by its large pads; its small ones are senses and corners
    for v in parts.values_mut() { if v.1.iter().any(|&p| parea(&q.pads[p].poly) >= MAIN_PAD) { v.1.retain(|&p| parea(&q.pads[p].poly) >= MAIN_PAD); v.0 = v.1.iter().map(|&p| parea(&q.pads[p].poly)).sum() } }
    let mut ps: Vec<_> = parts.into_iter().filter(|p| p.1.0 >= MAIN_PAD).collect();
    let many = |p: &(&str, (f32, Vec<usize>))| q.pads.iter().filter(|x| x.part == p.0).count() > 1;
    if ps.iter().filter(|p| many(p)).count() > 1 { ps.retain(many) }
    ps.sort_by(|a, b| b.1.0.partial_cmp(&a.1.0).unwrap().then(a.0.cmp(b.0)));
    if ps.len() < 2 { return vec![] }
    let least = 0.25 * ps[1].1.0;
    ps.into_iter().enumerate().filter(|(i, p)| *i == 0 || p.1.0 >= least).take(4).map(|(_, p)| (p.0, p.1.1)).collect()
}

/// One measure of widths(): a net, the current, the pads it comes from and the groups it goes to, each with a name.
struct Path { net: usize, amps: f32, from: (String, Vec<usize>), to: Vec<(String, Vec<usize>)> }
/// The nets whose copper is measured: supplies with an area and grounds, from HEAVY_A on.
fn measured(q: &Input, role: &[u8], i: usize) -> bool { matches!(role[i], b'P' | b'0' | b'G') && q.nets[i].amps >= HEAVY_A }
/// The current paths of a heavy net: the stated ones, else from its largest part to each other main part. Empty: nothing to measure between.
/// The return current of a board comes together from many parts, and how much each gives is not known: for a ground it is one measure, from
/// the largest of the parts that also carry a heavy supply to all others of them together.
fn current_paths(q: &Input, i: usize) -> Vec<Path> {
    let t = &q.nets[i]; let mut v: Vec<Path> = vec![];
    let group = |s: &str| -> Vec<usize> { s.split(',').flat_map(|one| { let (part, num) = one.split_once('.').map_or((one, None), |w| (w.0, Some(w.1))); t.pads.iter().copied().filter(move |&p| q.pads[p].part == part && num.map_or(true, |n| q.pads[p].num == n)) }).collect() };
    for w in q.ends.iter().filter(|w| w.net == i) {
        let (a, b) = (group(&w.from), group(&w.to)); if a.is_empty() || b.is_empty() || a.iter().any(|p| b.contains(p)) { continue }
        match v.iter_mut().find(|p| p.from.0 == w.from && p.amps == w.amps) { Some(p) => p.to.push((w.to.clone(), b)), None => v.push(Path { net: i, amps: w.amps, from: (w.from.clone(), a), to: vec![(w.to.clone(), b)] }) }
    }
    if !v.is_empty() { return v }
    if t.kind == b'G' {
        let mut by: BTreeMap<&str, Vec<usize>> = BTreeMap::new(); for &p in t.pads.iter().filter(|&&p| !q.pads[p].part.starts_with('@')) { by.entry(&q.pads[p].part).or_default().push(p) }
        let feeds = |part: &str| { let (mut all, mut fed) = (0, false); for d in q.pads.iter().filter(|d| d.part == part) { all += 1; fed |= q.nets.get(d.net).map_or(false, |n| n.kind == b'P' && n.amps >= HEAVY_A) } fed && all > 2 };
        let some: Vec<&str> = by.keys().copied().filter(|p| feeds(p)).collect(); if some.len() > 1 { by.retain(|p, _| some.contains(p)) }
        let area = |v: &Vec<usize>| v.iter().map(|&p| parea(&q.pads[p].poly)).sum::<f32>();
        if by.values().filter(|v| area(v) >= MAIN_PAD).count() < 2 { return v }
        let first = *by.iter().max_by(|a, b| area(a.1).total_cmp(&area(b.1)).then(b.0.cmp(a.0))).unwrap().0; let from = by.remove(first).unwrap();
        let name = if by.len() == 1 { by.keys().next().unwrap().to_string() } else { format!("{} parts", by.len()) };
        return vec![Path { net: i, amps: t.amps, from: (first.to_string(), from), to: vec![(name, by.into_values().flatten().collect())] }]
    }
    let mut parts = main_parts(q, t).into_iter().map(|p| (p.0.to_string(), p.1));
    match parts.next() { Some(from) => vec![Path { net: i, amps: t.amps, from, to: parts.collect() }], None => vec![] }
}

/// Narrowest cut on the current paths of every heavy supply and ground (pour nets from HEAVY_A on): maximum flow from where its current comes
/// from to each place it goes to, through all copper it has. A cell of copper counts by the current its layer carries (weight, inner or
/// outer), a track by its width, a via by the current of its barrel; all as shares of the supply's current, so the sum is a width in
/// reference copper.
fn widths(q: &Input, e: &Eng, c: &Eng, cu: &Copper, role: &[u8], segs: &[(usize, usize, P2, P2, f32)], vias: &[(usize, P2)], sl: &[usize], thin: &[usize]) -> Vec<Supply> {
    let last = q.layers.len() - 1;
    let layers: Vec<usize> = cu.regions.iter().chain(cu.outer).map(|r| r.0).collect();
    let np = cu.regions.len();
    let ref_oz = cu.regions.iter().map(|r| q.layers[r.0].oz).fold(0f32, f32::max);
    let fine = |k: usize| { let p = c.xy(k); (((p[1] - e.o[1]) / e.p).round() as usize).min(e.ny - 1) * e.nx + (((p[0] - e.o[0]) / e.p).round() as usize).min(e.nx - 1) };
    let kc = |p: P2| ((p[1] - c.o[1]) / c.p).round() as usize * c.nx + ((p[0] - c.o[0]) / c.p).round() as usize;
    let mut node = vec![0u32; layers.len() * c.n];      // number + 1 of the cell in the graph of the net at hand
    let mut rest: Vec<Vec<u16>> = vec![];               // what the main ground gets of the outer layers
    let mut out = vec![];
    for job in (0..q.nets.len()).filter(|&i| measured(q, role, i)).flat_map(|i| current_paths(q, i)) {
        let (i, amps) = (job.net, job.amps); let t = &q.nets[i];
        let id = (i + 1) as u16;
        let need = width(amps, ref_oz, true, q.rise);
        let weight: Vec<f32> = layers.iter().map(|&l| need / width(amps, q.layers[l].oz, l != 0 && l != last, q.rise)).collect();
        // the copper of the net: plane cells that are left after all cuts, outer cells no other net's track runs through; the main ground
        // has what the other areas leave of an outer layer
        let main = role[i] == b'0'; if main && rest.is_empty() { rest = cu.outer.iter().map(|r| outer_fill(q, e, c, r.0, &r.1, i, segs, vias)).collect() }
        let mut cells: Vec<u32> = vec![];
        for k in 0..c.n {
            for (l, r) in cu.regions.iter().enumerate() {
                if r.1[k] == id && cu.pcs[l][fine(k)] > 0 { cells.push((l * c.n + k) as u32) }
            }
            for (j, r) in cu.outer.iter().enumerate() {
                if main { if rest[j][fine(k)] == id { cells.push(((np + j) * c.n + k) as u32) } continue }
                if r.1[k] != id { continue }
                let Some(s) = sl.iter().position(|&x| x == r.0) else { continue };
                let m = s * e.n + fine(k);
                let t = thin[id as usize - 1];
                let a = e.st[t][m];
                if (a == FREE || a == id) && foreign(e.occ[t][m].load(Relaxed), id as u32) == 0 { cells.push(((np + j) * c.n + k) as u32) }
            }
        }
        for (n, &m) in cells.iter().enumerate() { node[m as usize] = n as u32 + 1 }
        let spots: Vec<P2> = vias.iter().filter(|v| v.0 == i).map(|v| v.1).collect();
        let own: Vec<usize> = spots.iter().map(|&p| kc(p)).collect();
        // its tracks: a node on every point of the grid they pass. Where one lies on an area of its net the area carries the current
        let runs: Vec<&(usize, usize, P2, P2, f32)> = segs.iter().filter(|s| s.0 == i).collect();
        let mut points: Vec<(usize, P2)> = vec![]; let mut known: HashMap<(usize, i32, i32), usize> = HashMap::new();
        let ways: Vec<Vec<usize>> = runs.iter().map(|s| { let (dx, dy) = (s.3[0] - s.2[0], s.3[1] - s.2[1]); let m = (dx.abs().max(dy.abs()) / e.p).round().max(1.) as usize;
            (0..=m).map(|j| { let p = [s.2[0] + dx * j as f32 / m as f32, s.2[1] + dy * j as f32 / m as f32];
                *known.entry((s.1, (p[0] / e.p).round() as i32, (p[1] / e.p).round() as i32)).or_insert_with(|| { points.push((s.1, p)); points.len() - 1 }) }).collect() }).collect();
        let first = cells.len() + own.len(); let pad0 = first + points.len();
        // the pads of the net a track runs onto join what meets there
        let touched: Vec<(usize, Vec<(usize, f32)>)> = t.pads.iter().map(|&p| { let d = &q.pads[p]; (p, runs.iter().zip(&ways).filter(|(s, _)| d.mask >> s.1 & 1 == 1 || d.hole > 0.)
            .flat_map(|(s, w)| w.iter().map(move |&n| (n, s.4))).filter(|&(n, _)| inside(&d.poly, points[n].1)).collect::<Vec<_>>()) }).filter(|w| !w.1.is_empty()).collect();
        let mut g = Flow::new(pad0 + touched.len() + 2);
        let (src, dst) = (pad0 + touched.len(), pad0 + touched.len() + 1);
        for (n, &m) in cells.iter().enumerate() {
            let (l, k) = (m as usize / c.n, m as usize % c.n);
            let cap = (CUT_UNIT * weight[l]).round() as i32;
            if k % c.nx + 1 < c.nx && node[m as usize + 1] > 0 { g.link(n, node[m as usize + 1] as usize - 1, cap) }
            if k + c.nx < c.n && node[m as usize + c.nx] > 0 { g.link(n, node[m as usize + c.nx] as usize - 1, cap) }
        }
        let via_cap = (CUT_UNIT * q.per_via(i) / amps * need / c.p).round().max(1.) as i32;
        for (v, &k) in own.iter().enumerate() {
            for l in 0..layers.len() { if k < c.n && node[l * c.n + k] > 0 { g.link(cells.len() + v, node[l * c.n + k] as usize - 1, via_cap) } }
        }
        let cell = |n: usize| { let (l, p) = points[n]; let k = kc(p); layers.iter().enumerate().find(|w| *w.1 == l && k < c.n && node[w.0 * c.n + k] > 0).map(|w| node[w.0 * c.n + k] as usize - 1) };
        let on: Vec<Option<usize>> = (0..points.len()).map(|n| cell(n)).collect();
        let cap = |s: &(usize, usize, P2, P2, f32), w: f32| (CUT_UNIT / c.p * w * need / width(amps, q.layers[s.1].oz, s.1 != 0 && s.1 != last, q.rise)).round().max(1.) as i32;
        let mut links: Vec<(usize, usize, f32)> = vec![];       // the pieces of track: from a point, to a node, width
        let mut done: std::collections::HashSet<(usize, usize)> = Default::default();
        for (s, w) in runs.iter().zip(&ways) {
            for p in w.windows(2) { let (a, b) = (p[0].min(p[1]), p[0].max(p[1])); if a == b || on[a].is_some() && on[b].is_some() || !done.insert((a, b)) { continue }
                g.link(first + a, first + b, cap(s, s.4)); links.push((a, first + b, s.4)) }
            for &n in w { if let Some(z) = on[n] { if done.insert((n, n)) { g.link(first + n, z, cap(s, s.4)); links.push((n, z, s.4)) } } }
        }
        let mut feet: Vec<(usize, usize)> = vec![];             // via, point of a track over it: the nearest one on each layer
        for (v, &p) in spots.iter().enumerate() { let mut by: BTreeMap<usize, (f32, usize)> = BTreeMap::new();
            for (s, w) in runs.iter().zip(&ways) { if seg_pt(s.2, s.3, p) >= s.4 / 2. + q.rv(i) - EPS { continue }
                for &n in w { let a = points[n].1; let d = (a[0] - p[0]).hypot(a[1] - p[1]); let b = by.entry(s.1).or_insert((f32::MAX, n)); if d < b.0 { *b = (d, n) } } }
            for (_, n) in by.into_values() { if on[n].is_none() { g.link(cells.len() + v, first + n, via_cap); feet.push((v, n)) } } }
        // where a part meets its copper: the cells on its pads, on every layer a pad is on
        let at = |pads: &[usize]| -> Vec<usize> {
            let mut r: Vec<usize> = touched.iter().enumerate().filter(|w| pads.contains(&w.1.0)).map(|w| pad0 + w.0).collect();
            for &p in pads {
                let d = &q.pads[p]; if d.spoke < -1.5 { continue }        // no area joins this one, only a track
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
        let spoked = |p: usize| { let d = &q.pads[p]; d.spoke >= 0. && (main || role[i] == b'G' && d.hole > 0. && layers.iter().all(|&l| 4. * SPOKE >= width(t.amps, q.layers[l].oz, l != 0 && l != last, q.rise))) };
        // what the pads themselves allow: their rim on every layer they are on, and for an exposed pad the vias that fit in it
        let allow = |pads: &[usize]| -> f32 {
            pads.iter().map(|&p| {
                let d = &q.pads[p];
                // spokes carry no more than their width, four of them at most
                let rim = if spoked(p) { perimeter(&d.poly).min(4. * SPOKE) } else { perimeter(&d.poly) };
                let on: f32 = layers.iter().zip(&weight).filter(|(&l, _)| d.mask >> l & 1 == 1 || d.hole > 0.).map(|(_, w)| w).sum();
                let inside = if d.big { (parea(&d.poly) / (VIA_PITCH * VIA_PITCH)).floor() * q.per_via(i) / amps * need } else { 0. };
                rim * on + inside
            }).sum()
        };
        for (j, (p, w)) in touched.iter().enumerate() {
            for &(n, mm) in w { g.link(pad0 + j, first + n, cap(&(i, points[n].0, [0.; 2], [0.; 2], mm), mm)); links.push((n, pad0 + j, mm)) }
            for n in at(&[*p]) { if n < cells.len() { g.link(pad0 + j, n, 1 << 28) } }
        }
        let from = at(&job.from.1);
        for &n in &from { g.arc(src, n, i32::MAX); g.arc(n, src, 0) }
        let fresh = (g.first.clone(), g.next.len(), g.left.clone());
        let limit = (CUT_UNIT * need / c.p).ceil() as i64;
        let mut s = Supply { net: i, need, got: f32::MAX, amps, pads: allow(&job.from.1), from: job.from.0.clone(), to: String::new(), at: [0.; 2], layer: 0, cut_vias: 0, cut_mm: 0., thin: vec![], torn: String::new(), spokes: false };
        for (name, pads) in &job.to {
            g.first = fresh.0.clone(); g.next.truncate(fresh.1); g.to.truncate(fresh.1); g.left = fresh.2.clone();
            for n in at(pads) { g.arc(n, dst, i32::MAX); g.arc(dst, n, 0) }
            // the rims of the pads at both ends are known exactly: the cells of the grid must not count more than they allow
            let ends = allow(&job.from.1).min(allow(pads));
            let got = (g.run(src, dst, limit) as f32 * c.p / CUT_UNIT).min(ends);
            if got < s.got {
                s.got = got;
                s.pads = ends;
                s.spokes = job.from.1.iter().chain(pads).any(|&p| spoked(p));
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
                let ends = |v: &[usize]| v.iter().copied().filter(|&n| n < cells.len()).collect::<Vec<_>>();
                if got <= 0. { s.torn = torn(&g, c, &cells, &ends(&from), &ends(&at(pads)), &q.layers, &layers, (&job.from.0, name)) }
                s.cut_vias += feet.iter().filter(|w| side[cells.len() + w.0] != side[first + w.1]).count();
                let cut: Vec<&(usize, usize, f32)> = links.iter().filter(|w| side[first + w.0] != side[w.1]).collect();
                s.thin = cut.iter().map(|w| w.2).collect();
                let top = (0..layers.len()).max_by_key(|&l| by[l].1).unwrap_or(0);
                let count = by[top].1.max(1) as f32;
                (s.at, s.layer) = ([by[top].0[0] / count, by[top].0[1] / count], layers[top]);
                if by[top].1 == 0 { if let Some(n) = cut.first().map(|w| w.0).or(feet.iter().find(|w| side[cells.len() + w.0] != side[first + w.1]).map(|w| w.1)) { (s.layer, s.at) = points[n] } }
            }
            s.pads = s.pads.min(allow(pads));
        }
        for &m in &cells { node[m as usize] = 0 }
        out.push(s)
    }
    out
}
/// A supply whose copper does not hang together between two of its parts: where the two pieces come closest. `cells`: layer and place
/// of the nodes of the graph.
fn torn(g: &Flow, c: &Eng, cells: &[u32], from: &[usize], to: &[usize], all: &[Layer], layers: &[usize], names: (&str, &str)) -> String {
    let lone: Vec<&str> = [(from, names.0), (to, names.1)].iter().filter(|w| w.0.is_empty()).map(|w| w.1).collect();
    if !lone.is_empty() { return format!(", TORN: no area copper of it at {}", lone.join(" and at ")) }
    let piece = |s: &[usize]| { let mut on = vec![NONE; c.n]; for &a in s { if on[cells[a] as usize % c.n] != NONE { continue }
        for (n, &r) in g.reach(a).iter().take(cells.len()).enumerate() { if r { on[cells[n] as usize % c.n] = cells[n] / c.n as u32 } } } on };
    let (a, b) = (piece(from), piece(to)); let mut root = vec![NONE; c.n]; let mut todo = std::collections::VecDeque::new();
    for k in 0..c.n { if a[k] != NONE { root[k] = k as u32; todo.push_back(k) } }
    while let Some(k) = todo.pop_front() {
        if b[k] != NONE { let r = root[k] as usize; let (p, w) = (c.xy(r), c.xy(k));
            return format!(", TORN: the piece at {} ends at {:.1},{:.1} on {}, the piece at {} begins at {:.1},{:.1} on {}, {:.1} mm apart", names.0, p[0], p[1], all[layers[a[r] as usize]].name, names.1, w[0], w[1], all[layers[b[k] as usize]].name, (p[0] - w[0]).hypot(p[1] - w[1])) }
        let x = k % c.nx; let near = [(x > 0, k.wrapping_sub(1)), (x + 1 < c.nx, k + 1), (k >= c.nx, k.wrapping_sub(c.nx)), (k + c.nx < c.n, k + c.nx)];
        for (ok, m) in near { if ok && root[m] == NONE { root[m] = root[k]; todo.push_back(m) } }
    }
    String::new()
}
static TIES: std::sync::Mutex<Vec<(usize, u32)>> = std::sync::Mutex::new(vec![]);
/// Up to `want` vias of one net near p, apart enough to leave copper between them. The first may take out what the earlier board has laid, but
/// not where a via of the net stands in reach already: of two layer changes side by side the second found the earlier vias in use by the first.
fn ties(e: &mut Eng, p: P2, want: usize, net: usize) {
    let c = ((p[1] - e.o[1]) / e.p).round() as i32 * e.nx as i32 + ((p[0] - e.o[0]) / e.p).round() as i32; let r = (2.5 / e.p) as i32; let mut v = vec![]; for y in -r..=r { for x in -r..=r { v.push((x * x + y * y, x, y)) } } v.sort_by_key(|&(d, x, y)| (e.rank((c + y * e.nx as i32 + x).max(0) as usize, net), d, x, y)); let mut got: Vec<(i32, i32)> = vec![]; let sp = ((0.8 / e.p) as i32).max((e.pitch / e.p - 0.001).ceil() as i32); let mut t = TIES.lock().unwrap();
    let near = t.iter().any(|&(i, k)| { let (a, b) = (k as i32 % e.nx as i32 - c % e.nx as i32, k as i32 / e.nx as i32 - c / e.nx as i32); i == net && a * a + b * b <= r * r });
    for (_, x, y) in v { if got.len() >= want { break } let m = c + y * e.nx as i32 + x; if m < 0 || m as usize >= e.n { continue } if (near || !got.is_empty()) && e.on_earlier(m as usize, net) { break } if e.sv[e.vk(net)][m as usize] != FREE || got.iter().any(|g| (g.0 - x).pow(2) + (g.1 - y).pow(2) < sp * sp) { continue } if t.iter().any(|&(_, k)| { let (a, b) = (k as i32 % e.nx as i32 - m % e.nx as i32, k as i32 / e.nx as i32 - m / e.nx as i32); a * a + b * b < sp * sp }) { continue } got.push((x, y)); t.push((net, m as u32)) } }
// exact check without the grid: distances between all copper, holes and edges; and whether every net is one piece
fn check(q: &Input, segs: &[(usize, usize, P2, P2, f32)], vias: &[(usize, P2)], e: &Eng, role: &[u8], pcs: &[Vec<u32>], npc: usize, pnet: &[u16], lay: &[usize], bare: &[(usize, usize)]) -> (usize, usize) {
    FULL.lock().unwrap().retain(|s| !s.starts_with("check ") && !s.starts_with("open ")); let (ns, nv) = (segs.len(), vias.len()); let tot = ns + nv + q.pads.len(); let b = |i: usize| -> [f32; 4] { if i < ns { let s = &segs[i]; let h = s.4 / 2.; [s.2[0].min(s.3[0]) - h, s.2[1].min(s.3[1]) - h, s.2[0].max(s.3[0]) + h, s.2[1].max(s.3[1]) + h] } else if i < ns + nv { let p = vias[i - ns].1; let r = q.rv(vias[i - ns].0); [p[0] - r, p[1] - r, p[0] + r, p[1] + r] } else { q.pads[i - ns - nv].bb } };
    let net = |i: usize| if i < ns { segs[i].0 } else if i < ns + nv { vias[i - ns].0 } else { q.pads[i - ns - nv].net }; let mask = |i: usize| -> u32 { if i < ns { 1 << segs[i].1 } else if i < ns + nv { u32::MAX } else { q.pads[i - ns - nv].mask } };
    let gap = |i: usize, j: usize| -> f32 { let (i, j) = (i.min(j), i.max(j)); if i < ns { let s = &segs[i]; if j < ns { let t = &segs[j]; seg_seg(s.2, s.3, t.2, t.3) - (s.4 + t.4) / 2. } else if j < ns + nv { seg_pt(s.2, s.3, vias[j - ns].1) - s.4 / 2. - q.rv(vias[j - ns].0) } else { seg_poly(&q.pads[j - ns - nv].poly, s.2, s.3) - s.4 / 2. } } else if i < ns + nv { let p = vias[i - ns].1; if j < ns + nv { let r = vias[j - ns].1; ((p[0] - r[0]).powi(2) + (p[1] - r[1]).powi(2)).sqrt() - q.rv(vias[i - ns].0) - q.rv(vias[j - ns].0) } else { dist(&q.pads[j - ns - nv].poly, p) - q.rv(vias[i - ns].0) } } else { 9. } };
    let hole = |i: usize| -> Option<(P2, f32)> { if i < ns { None } else if i < ns + nv { Some((vias[i - ns].1, q.rh(vias[i - ns].0))) } else { let d = &q.pads[i - ns - nv]; if d.hole > 0. { Some((d.c, d.hole / 2.)) } else { None } } };
    let mut grid: HashMap<(i32, i32), Vec<u32>> = HashMap::new(); let mut errs = 0; let mut up: Vec<usize> = (0..tot + npc + 1).collect(); fn find(u: &mut Vec<usize>, mut a: usize) -> usize { while u[a] != a { u[a] = u[u[a]]; a = u[a] } a }
    let mut seen: Vec<u32> = vec![u32::MAX; tot]; let mut kinds: HashMap<&str, usize> = HashMap::new(); let mut say = |k: &'static str, i: usize, j: usize, g: f32| { let c = kinds.entry(k).or_insert(0); *c += 1; { let v = |i: usize| if i < tot && net(i) != usize::MAX { q.nets[net(i)].name.as_str() } else { "-" }; let p = b(i); note(*c <= 25, format!("check {k} {} / {} gap {:.3} at {:.2},{:.2}", v(i), v(j), g, p[0], p[1])) } };
    for i in 0..tot { let r = b(i); let (x0, y0, x1, y1) = ((r[0] - 0.5).floor() as i32, (r[1] - 0.5).floor() as i32, (r[2] + 0.5).floor() as i32, (r[3] + 0.5).floor() as i32);
        for y in y0..=y1 { for x in x0..=x1 { let c = grid.entry((x, y)).or_default(); for &j in c.iter() { let j = j as usize; if seen[j] == i as u32 { continue } seen[j] = i as u32; if i >= ns + nv && j >= ns + nv { continue } let same = net(i) == net(j) && net(i) != usize::MAX;
                if mask(i) & mask(j) != 0 { let g = gap(i, j); if same { if g < 0. { let (a, b) = (find(&mut up, i), find(&mut up, j)); up[a] = b } } else { let cl = [i, j].iter().map(|&k| if net(k) == usize::MAX { 0. } else { q.nets[net(k)].cl }).fold(0., f32::max); if g < cl - 0.0004 { errs += 1; say("clearance", i, j, g) } } }
                if let (Some(a), Some(b)) = (hole(i), hole(j)) { let d = if i.max(j) >= ns + nv { let v = if i < ns + nv { a } else { b }; drill(&q.pads[i.max(j) - ns - nv], v.0, v.0) - v.1 } else { (a.0[0] - b.0[0]).hypot(a.0[1] - b.0[1]) - a.1 - b.1 }; if d < q.hh - 0.0004 { errs += 1; say("hole-hole", i, j, d) } }
                for (a, b) in [(i, j), (j, i)] { if let Some(h) = hole(a) { if !same && b < ns { let d = if a >= ns + nv { drill(&q.pads[a - ns - nv], segs[b].2, segs[b].3) } else { seg_pt(segs[b].2, segs[b].3, h.0) - h.1 } - segs[b].4 / 2.; if d < q.hc - 0.0004 { errs += 1; say("hole-copper", b, a, d) } }
                    if !same && a < ns + nv && b >= ns + nv && q.pads[b - ns - nv].mask != 0 { let d = dist(&q.pads[b - ns - nv].poly, h.0) - h.1; if d < q.hc - 0.0004 { errs += 1; say("hole-pad", b, a, d) } } } } } c.push(i as u32) } } }
    // a drill beside copper without a net for holes: the own net is no excuse
    for i in ns..ns + nv { for b in &q.bars { let d = dist(&b.1, vias[i - ns].1) - q.rh(vias[i - ns].0); if d < q.hc - 0.0004 { errs += 1; say("hole-bar", i, i, d) } } }
    // nothing of another net bare in a window of the mask
    for o in &q.opens { for i in 0..ns + nv { if net(i) == o.net || mask(i) & o.mask == 0 { continue } let d = if i < ns { seg_poly(&o.poly, segs[i].2, segs[i].3) - segs[i].4 / 2. } else { dist(&o.poly, vias[i - ns].1) - q.rv(vias[i - ns].0) }; if d < -0.0004 { errs += 1; say("mask", i, i, d) } } }
    for i in 0..ns + nv { for l in &q.loops { for k in 0..l.len() { let (a, b) = (l[k], l[(k + 1) % l.len()]); let g = if i < ns { seg_seg(segs[i].2, segs[i].3, a, b) - segs[i].4 / 2. } else { seg_pt(a, b, vias[i - ns].1) - q.rv(vias[i - ns].0) }; if g < q.edge - 0.0004 { errs += 1; say("edge", i, i, g) } } } }
    let off = |p: P2| !inside(&q.loops[0], p) || q.loops[1..].iter().any(|l| inside(l, p));
    for i in 0..ns + nv { if if i < ns { off(segs[i].2) || off(segs[i].3) } else { off(vias[i - ns].1) } { errs += 1; say("outside", i, i, 0.) } }
    let at = |p: P2| (((p[1] - e.o[1]) / e.p).round() as usize).min(e.ny - 1) * e.nx + (((p[0] - e.o[0]) / e.p).round() as usize).min(e.nx - 1);
    for i in ns..tot { let m = net(i); if m == usize::MAX { continue } if let Some(h) = hole(i) { if matches!(role[m], b'0' | b'G' | b'P') { for l in 0..pcs.len() { let z = pcs[l][at(h.0)]; if z > 0 && pnet[z as usize] == (m + 1) as u16 && !(i >= ns + nv && bare.contains(&(i - ns - nv, lay[l]))) { let (a, b) = (find(&mut up, i), find(&mut up, tot + z as usize)); up[a] = b } } } } }
    for (k, d) in q.pads.iter().enumerate() { let (a, b) = (find(&mut up, ns + nv + k), find(&mut up, ns + nv + d.grp)); up[a] = b }
    let mut open = 0; for t in q.nets.iter().filter(|t| t.kind != b'F' && t.kind != b'E') { let mut r: Vec<usize> = t.pads.iter().map(|&p| find(&mut up, ns + nv + p)).collect(); r.sort(); r.dedup(); if r.len() > 1 { open += r.len() - 1; note(open < 40, format!("open {} {} pieces", t.name, r.len())) } }
    println!("check {kinds:?}"); (errs, open) }
