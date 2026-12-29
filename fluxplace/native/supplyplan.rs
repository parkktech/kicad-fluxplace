// supplyplan: the copper of the heavy supplies of a board, solved before any signal is routed.
// supplyplan IN OUT [cell=0.25] [rounds=3] [network=1]      IN: the router's input plus SRC / LOAD rows, see fluxplace/supplyplan.py
// WIDER net part f: the branch that ends at `part` has to reach f times its need; TIGHT net f: the via limit of the supply is f times lower.
// Both come from the measurement of an earlier plan on the filled copper (supplyplan.py, fit).
// Steps: 1 what is blocked on every layer  2 a way down for every small pad  3 the tree of each supply and the current of its branches
//        4 every branch as a flow through the free copper, the heaviest first, layer after layer  5 another order while one is short
//        6 the result as a resistor network: drop, densest place, current of every via  7 what has to move, or the last resorts
// One thread, no clock in any decision: the same input gives the same output.
use std::{collections::{HashMap, VecDeque}, env, fmt::Write as _, fs, sync::Arc as Rc, time::Instant};

type P2 = [f32; 2];
const FREE: u16 = 0;
const WALL: u16 = u16::MAX;
const NONE: u32 = u32::MAX;
const HEAVY_A: f32 = 1.5;      // a pour supply from this current on is planned here
const MARGIN: f32 = 1.1;       // copper asked for beyond the need, for what the fill rounds off
const UNIT: i64 = 1 << 20;     // flow units of the whole current of one branch
const AMP: f32 = 1e5;          // flow units of one ampere when a whole supply is checked
const BIG: i32 = 1 << 29;
const AXIS: f32 = 0.4142;      // share of a cell's width that a link to a side neighbour carries; DIAG to a corner neighbour.
const DIAG: f32 = 0.2929;      // One of the first and two of the second cross any straight cut: a cut measures as its real length
const SINGLE_MM: f32 = 20.;    // a branch this narrow on one plane tries one plane before it spreads over several
const WEB_MM: f32 = 2.;        // how far round a via's hole the ground is followed to see that it stays joined
const PAIR_MM: f32 = 1.;       // ground kept this far beside the tracks of a laid pair
const RING_MM: f32 = 3.;       // ground kept whole along the board edge on a plane that gives area to a supply
const SMALL_A: f32 = 0.3;      // a load below this is fed by the copper of the nearest larger one, and one the net's own track carries on any layer
const MAIN_PAD: f32 = 1.2;     // mm2: pads from this size on make a part a terminal when no source or load is declared
const RHO: f64 = 1.72e-5;      // ohm mm, copper at 20 C
const MM_OZ: f32 = 0.035;
const FINE_MM: f32 = 0.05;     // the step at which ground between holes is followed: a quarter of the least width of a fill
const ISLE_MM: f32 = 1.0;      // how far round a via's hole a piece of ground closed in between holes is looked for
const SHUT: usize = 32;         // free places on the via grid followed from a via: more of them joined are open ground
const FILL_MM: f32 = 0.2;          // the least width an area is filled with: a neck of ground under it is no copper
const VIA_ROUNDS: usize = 4;      // times the network is solved again after vias were added beside an overloaded one
const HEAT: f32 = 3.45e-3;      // J per mm3 and K, copper
const NODES: usize = 40_000;   // a branch is solved on blocks of cells large enough that its graph has no more nodes
const ROUGH: usize = 10_000;   // and before that roughly, on blocks for a graph this small
const FINE: usize = 4;          // blocks of more cells than this let through more than the cells in them: no final answer from them
const MESH: usize = 80_000;    // a supply's finished copper is checked on blocks for a graph of this size
const REACH_MM: f32 = 8.;       // the most room a pad keeps for its own supply
const BACK_MOST: f32 = 3.0;       // a return is never asked more than this many times the barrels of its current
const BACK_NET: &str = "@return";  // in the name the returns to a ground are measured under
const PAD_WEB: f32 = 0.05;       // a filled via in a pad keeps its hole this far inside the pad's edge
const BOARD_MM: f32 = 1.6;     // assumed for the length of a via barrel: the input has no layer heights

#[derive(Default)]
struct Pad { part: String, net: usize, mask: u32, hole: f32, big: bool, c: P2, poly: Vec<P2>, bb: [f32; 4] }
#[derive(Default)]
struct Net { name: String, kind: u8, w: f32, cl: f32, gap: f32, amps: f32, mate: usize, pads: Vec<usize> }
struct Layer { name: String, kind: u8, oz: f32 }
struct Area { novia: bool, notrack: bool, mask: u32, poly: Vec<P2>, bb: [f32; 4] }
#[derive(Default)]
struct Input { grid: f32, vd: f32, vh: f32, hc: f32, hh: f32, edge: f32, gap: f32, rise: f32, plate: f32, in_pad: bool, layers: Vec<Layer>, loops: Vec<Vec<P2>>, nets: Vec<Net>, pads: Vec<Pad>, areas: Vec<Area>,
    src: Vec<(usize, String)>, load: Vec<(usize, String, Option<f32>, Option<f32>)>, hints: Vec<(usize, P2)>, peaks: Vec<(usize, f32, f32)>, wider: Vec<(usize, String, f32)>, tight: Vec<(usize, f32)>, back: Vec<(usize, String, f32, f32, f32)>, back_tight: Vec<(usize, String, f32)>,
    planes: Vec<(usize, u8)>, plane_net: Vec<(usize, usize)>, ground: Option<usize>, gives: Vec<usize>, kept: Vec<[f32; 5]> }

fn bbox(p: &[P2]) -> [f32; 4] { p.iter().fold([1e9, 1e9, -1e9, -1e9], |b, q| [b[0].min(q[0]), b[1].min(q[1]), b[2].max(q[0]), b[3].max(q[1])]) }
fn seg_pt(a: P2, b: P2, p: P2) -> f32 {
    let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
    let l = dx * dx + dy * dy;
    let t = if l > 0. { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l).clamp(0., 1.) } else { 0. };
    (a[0] + t * dx - p[0]).hypot(a[1] + t * dy - p[1])
}
fn inside(poly: &[P2], p: P2) -> bool {
    let (mut r, mut j) = (false, poly.len() - 1);
    for i in 0..poly.len() {
        let (a, b) = (poly[i], poly[j]);
        if (a[1] > p[1]) != (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0] { r = !r }
        j = i
    }
    r
}
fn rim(poly: &[P2], p: P2) -> f32 { (0..poly.len()).map(|i| seg_pt(poly[(i + poly.len() - 1) % poly.len()], poly[i], p)).fold(f32::MAX, f32::min) }
fn dist(poly: &[P2], p: P2) -> f32 { if inside(poly, p) { 0. } else { rim(poly, p) } }
fn parea(p: &[P2]) -> f32 { (0..p.len()).map(|i| { let (a, b) = (p[i], p[(i + 1) % p.len()]); a[0] * b[1] - b[0] * a[1] }).sum::<f32>().abs() / 2. }
fn far(a: P2, b: P2) -> f32 { (a[0] - b[0]).hypot(a[1] - b[1]) }
fn put(m: &mut u16, id: u16) { if *m == FREE { *m = id } else if *m != id { *m = WALL } }

/// Width in mm a current needs (IPC-2221), and the current one via barrel carries: the rules of fluxplace/power.py.
fn width(a: f32, oz: f32, inner: bool, rise: f32) -> f32 {
    if a <= 0. { return 0. }
    (a / (if inner { 0.024 } else { 0.048 } * rise.powf(0.44))).powf(1. / 0.725) / (1.378 * oz) * 0.0254
}
/// Current per mm2 that heats copper by `rise` in `secs` when no heat leaves it (copper at 125 C: the worse case).
fn brief(rise: f32, secs: f32) -> f32 { (rise * HEAT / (1.41 * RHO as f32 * secs)).sqrt() }
/// Between a bound that fails and one that passes, the last value found to pass.
fn split(mut no: f32, mut yes: f32, ok: impl Fn(f32) -> bool) -> f32 {
    for _ in 0..40 {
        let m = (no + yes) / 2.;
        if ok(m) { yes = m } else { no = m }
    }
    yes
}
/// Width for a current that lasts with a peak on top that is over after a time.  When the peak comes the copper is as warm
/// as the lasting current makes it at that width; what the peak loses beyond that heats it with nothing cooling it.  The two
/// shares of the allowed rise together stay within one.  Never more than the width the peak asks if it lasted.
fn need_mm(a: f32, peak: (f32, f32), oz: f32, inner: bool, rise: f32) -> f32 {
    let w = width(a, oz, inner, rise);
    if peak.0 <= a { return w }
    let lasts = width(peak.0, oz, inner, rise);
    if peak.1 <= 0. { return lasts }
    let alone = (peak.0 * peak.0 - a * a).sqrt() / (brief(rise, peak.1) * oz * MM_OZ);       // the width at which the peak's part takes the whole rise
    let fits = |x: f32| (w / x).powf(0.725 / 0.44) + (alone / x).powi(2) <= 1.;
    if fits(lasts) { split(w, lasts, fits) } else { lasts }
}
/// The rise a width takes, need_mm read the other way: the lasting current's share and on top the peak's, never more than the
/// peak would warm it if it lasted.
fn rise_at(a: f32, peak: (f32, f32), w: f32, oz: f32, inner: bool) -> f32 {
    if w <= 0. { return 999.9 }
    let warm = |i: f32| (width(i, oz, inner, 1.) / w).powf(0.725 / 0.44);
    let top = if peak.0 <= a { warm(a) } else if peak.1 <= 0. { warm(peak.0) }
              else { warm(peak.0).min(warm(a) + (peak.0 * peak.0 - a * a) / (brief(1., peak.1) * w * oz * MM_OZ).powi(2)) };
    top.min(999.9)
}
/// The current vias are counted for where `amps` last and `peak` comes on top: `amps`, or more where the peak asks more
/// barrels.  A barrel is rated like a width: the lasting part of its current and the peak's part share the allowed rise.
fn via_load(q: &Input, amps: f32, peak: (f32, f32)) -> f32 {
    let per_via = via_amps(q.vh, q.plate, q.rise);
    if peak.0 <= amps { return amps }
    if peak.1 <= 0. { return peak.0 }
    let (part, alone) = (amps / peak.0, brief(q.rise, peak.1) * barrel_mm2(q.vh, q.plate));
    let fits = |i: f32| (i * part / per_via).powf(1. / 0.44) + (1. - part * part) * (i / alone).powi(2) <= 1.;       // i: one barrel's current in the peak
    let most = (alone / (1. - part * part).sqrt()).min(per_via / part.max(1e-6));
    let barrel = if fits(per_via) && most > per_via { split(most, per_via, fits) } else { per_via };
    peak.0 * per_via / barrel
}
/// What one barrel may carry of the current that lasts, with the supply's peak on top.
fn via_limit(q: &Input, j: &Job) -> f32 { via_amps(q.vh, q.plate, q.rise) * j.total / (j.tight * via_load(q, j.total, j.peak)).max(1e-6) }
/// The current a width carries: the same rule the other way round.
fn amps_of(w: f32, oz: f32, inner: bool, rise: f32) -> f32 { (if inner { 0.024 } else { 0.048 }) * rise.powf(0.44) * (w * 1.378 * oz / 0.0254).powf(0.725) }
fn perimeter(p: &[P2]) -> f32 { (0..p.len()).map(|i| far(p[i], p[(i + 1) % p.len()])).sum() }
fn barrel_mm2(drill: f32, plating: f32) -> f32 { std::f32::consts::PI / 4. * ((drill + 2. * plating).powi(2) - drill * drill) }
fn via_amps(drill: f32, plating: f32, rise: f32) -> f32 { 0.024 * rise.powf(0.44) * (barrel_mm2(drill, plating) / (0.0254 * 0.0254)).powf(0.725) }
/// Copper section in mm2 that carries a current in free air at the rise (IPC-2221 outer): a soldered bar.
fn bar_mm2(a: f32, rise: f32) -> f32 { (a / (0.048 * rise.powf(0.44))).powf(1. / 0.725) * 0.0254 * 0.0254 }

fn load(path: &str) -> Input {
    let t = fs::read_to_string(path).expect("input");
    let f = |s: &str| s.parse::<f32>().unwrap();
    let mut q = Input { grid: 0.1, gap: 0.2, rise: 10., plate: 0.02, ..Default::default() };
    let mut id: HashMap<String, usize> = HashMap::new();
    let mut mates = vec![];
    let poly = |w: &[&str]| -> Vec<P2> { let n: usize = w[0].parse().unwrap(); (0..n).map(|i| [f(w[1 + 2 * i]), f(w[2 + 2 * i])]).collect() };
    for l in t.lines() {
        let w: Vec<&str> = l.split(' ').collect();
        match w[0] {
            "RULE" => { q.grid = f(w[1]); q.vd = f(w[2]); q.vh = f(w[3]); q.hc = f(w[4]); q.hh = f(w[5]); q.edge = f(w[6]); q.gap = f(w[7]); q.rise = f(w[8]); q.plate = w.get(9).map_or(0.02, |v| f(v)) }
            "LAYER" => q.layers.push(Layer { name: w[1].into(), kind: w[2].as_bytes()[0], oz: w[3].parse().unwrap_or(0.) }),
            "INPAD" => q.in_pad = true,
            "OZ" => if let Some(y) = q.layers.iter_mut().find(|y| y.name == w[1]) { y.oz = f(w[2]) },
            "LOOP" => q.loops.push(poly(&w[1..])),
            "NET" => { id.insert(w[1].into(), q.nets.len()); mates.push(w[6].to_string()); q.nets.push(Net { name: w[1].into(), kind: w[2].as_bytes()[0], w: f(w[3]), cl: f(w[4]), gap: 0., amps: f(w[5]), mate: usize::MAX, pads: vec![] }) }
            "PAD" => {
                let p = poly(&w[9..]);
                let n = id.get(w[3]).copied().unwrap_or(usize::MAX);
                if n != usize::MAX { q.nets[n].pads.push(q.pads.len()) }
                q.pads.push(Pad { part: w[1].into(), net: n, mask: w[4].parse().unwrap(), hole: f(w[5]), big: w[6] == "1", c: [f(w[7]), f(w[8])], bb: bbox(&p), poly: p })
            }
            "AREA" => { let p = poly(&w[4..]); q.areas.push(Area { novia: w[1] == "1", notrack: w[2] == "1", mask: w[3].parse().unwrap(), bb: bbox(&p), poly: p }) }
            "SRC" => if let Some(&n) = id.get(w[1]) { q.src.push((n, w[2].into())) },
            "LOAD" => if let Some(&n) = id.get(w[1]) { q.load.push((n, w[2].into(), w[3].parse().ok(), w.get(4).and_then(|x| x.parse().ok()))) },
            "PEAK" => if let Some(&n) = id.get(w[1]) { q.peaks.push((n, f(w[2]), f(w[3]))) },
            "HINT" => if let Some(&n) = id.get(w[1]) { q.hints.push((n, [f(w[2]), f(w[3])])) },
            "WIDER" => if let Some(&n) = id.get(w[1]) { q.wider.push((n, w[2].into(), f(w[3]).max(1.))) },
            "TIGHT" if w[1].contains(BACK_NET) => if let (Some(&n), true) = (id.get(w[1].split(BACK_NET).next().unwrap()), w.len() > 3) { q.back_tight.push((n, w[2].into(), f(w[3]).clamp(1., BACK_MOST))) },
            "TIGHT" => if let Some(&n) = id.get(w[1]) { q.tight.push((n, f(w[2]).max(1.))) },
            "BACK" => if let Some(&n) = id.get(w[1]) { q.back.push((n, w[2].into(), f(w[3]), w.get(4).map_or(0., |x| f(x)), w.get(5).map_or(0., |x| f(x)))) },
            "PLANE" => if let Some(l) = q.layers.iter().position(|y| y.name == w[1]) {
                q.planes.push((l, w[2].as_bytes()[0]));
                if let Some(&n) = w.get(3).and_then(|n| id.get(*n)) { q.plane_net.push((l, n)); if w[2] == "G" { q.nets[n].kind = b'G' } }
            },
            "GNET" => if let Some(&n) = id.get(w[1]) { q.ground = Some(n); q.nets[n].kind = b'G' },
            "GIVES" => if let Some(l) = q.layers.iter().position(|y| y.name == w[1]) { q.gives.push(l) },
            "KEPT" => q.kept.push([f(w[1]), f(w[2]), f(w[3]), f(w[4]), f(w[5])]),
            _ => {}
        }
    }
    for (i, m) in mates.iter().enumerate() { if let Some(&k) = id.get(m) { q.nets[i].mate = k } }
    ground_gaps(&mut q);
    q
}

/// What every net keeps from the ground: the larger clearance of the two classes, as the fill cuts it, never under the
/// board's least.  A supply in a class with a wide clearance leaves less ground between its vias than the least gap says.
fn ground_gaps(q: &mut Input) {
    let ground = q.nets.iter().filter(|n| n.kind == b'G').fold(q.gap, |m, n| m.max(n.cl));
    for n in &mut q.nets { n.gap = ground.max(n.cl) }
}

// ------------------------------------------------------------------ the board as cells
#[derive(Clone)]
struct Grid { h: f32, o: P2, nx: usize, ny: usize, n: usize }
impl Grid {
    /// The same origin as the router's coarse grid, so a cell here is a cell (or four) there.
    fn new(bb: [f32; 4], h: f32) -> Grid {
        let o = [(bb[0] / h).floor() * h, (bb[1] / h).floor() * h];
        let (nx, ny) = (((bb[2] - o[0]) / h).ceil() as usize + 1, ((bb[3] - o[1]) / h).ceil() as usize + 1);
        Grid { h, o, nx, ny, n: nx * ny }
    }
    fn xy(&self, k: usize) -> P2 { [self.o[0] + (k % self.nx) as f32 * self.h, self.o[1] + (k / self.nx) as f32 * self.h] }
    fn at(&self, p: P2) -> usize {
        let x = (((p[0] - self.o[0]) / self.h).round().max(0.) as usize).min(self.nx - 1);
        let y = (((p[1] - self.o[1]) / self.h).round().max(0.) as usize).min(self.ny - 1);
        y * self.nx + x
    }
    fn window(&self, b: [f32; 4], r: f32) -> (usize, usize, usize, usize) {
        let lo = |v: f32, o: f32| ((v - r - o) / self.h).floor().max(0.) as usize;
        let hi = |v: f32, o: f32, n: usize| (((v + r - o) / self.h).ceil().max(0.) as usize).min(n - 1);
        (lo(b[0], self.o[0]).min(self.nx - 1), lo(b[1], self.o[1]).min(self.ny - 1), hi(b[2], self.o[0], self.nx), hi(b[3], self.o[1], self.ny))
    }
}

/// A place on the via grid: column and row.
type Site = (i32, i32);

/// `blk`: who may lay copper in a cell of a layer (FREE, one net + 1, WALL).  `via`: who may stand a via there.
/// `own` / `eid`: the supply that took the cell and the branch it was taken for.  `who`: the pad that blocks a cell.
#[derive(Clone)]
struct Board { wish: Rc<Vec<Vec<u64>>>, laid: u64, g: Grid, blk: Vec<Vec<u16>>, who: Vec<Vec<u32>>, via: Vec<u16>, own: Vec<Vec<u16>>, eid: Vec<Vec<u16>>, edge_d: Vec<f32>, take: Vec<bool>, keep: Vec<u16>, home: Vec<u32>, role: Vec<u8>,
    firm: Rc<Vec<Vec<u16>>>, vias: Vec<(usize, P2, usize)>, stood: HashMap<Site, usize>, wide: f32, pitch: f32, site_o: P2, clmax: f32 }

/// What each layer is to a supply: G a ground plane that stays whole, P a supply plane, R a ground plane that may give area,
/// O an outer layer, - anything else (inner signal layers are left to the signals).  Where the board file has areas on its
/// planes (PLANE rows), a plane with ground on it is ground and gives area only when the constraints name it (GIVES); without
/// such areas the first plane is the ground that stays whole and the last one gives.
fn roles(q: &Input) -> Vec<u8> {
    let last = q.layers.len() - 1;
    let planes: Vec<usize> = (0..=last).filter(|&l| q.layers[l].kind == b'P').collect();
    let ground = |l: usize| q.planes.contains(&(l, b'G'));
    (0..=last).map(|l| match q.layers[l].kind {
        b'P' if !q.planes.is_empty() => if !ground(l) { b'P' } else if q.gives.contains(&l) { b'R' } else { b'G' },
        b'P' if l == planes[0] => b'G',
        b'P' if l == planes[planes.len() - 1] => b'R',
        b'P' => b'P',
        b'S' if l == 0 || l == last => b'O',
        _ => b'-',
    }).collect()
}

/// Step 1.  `only`: the board with nothing on it but this net's own parts and what never moves (edge, holes without a net,
/// rule areas): what the supply could reach in the best placement.
fn statics(q: &Input, cell: f32, only: Option<usize>) -> Board {
    let bb = bbox(&q.loops[0]);
    let g = Grid::new(bb, cell);
    let (nl, last) = (q.layers.len(), q.layers.len() - 1);
    let clmax = q.nets.iter().fold(q.gap, |m, n| m.max(n.cl));
    let (rv, rh, half) = (q.vd / 2., q.vh / 2., 0.5 * cell);
    let pitch = ((0.7f32.max(q.vd + 0.1)) / q.grid - 1e-3).ceil() * q.grid;
    let site_o = [(bb[0] / q.grid).floor() * q.grid, (bb[1] / q.grid).floor() * q.grid];
    let mut b = Board { blk: vec![vec![FREE; g.n]; nl], who: vec![vec![NONE; g.n]; nl], via: vec![FREE; g.n], own: vec![vec![0; g.n]; nl], eid: vec![vec![u16::MAX; g.n]; nl],
        wish: Rc::new(vec![]), laid: 0, edge_d: vec![0.; g.n], take: vec![], keep: vec![0; g.n], home: vec![u32::MAX; g.n], role: roles(q), firm: Rc::new(vec![]), vias: vec![], stood: HashMap::new(), wide: 0., pitch, site_o, clmax, g };
    let g = b.g.clone();
    let l0 = &q.loops[0];
    let plain = q.loops.len() == 1 && l0.len() == 4 && l0.iter().all(|p| (p[0] == bb[0] || p[0] == bb[2]) && (p[1] == bb[1] || p[1] == bb[3]));
    for k in 0..g.n {
        let p = g.xy(k);
        let d = if plain { (p[0] - bb[0]).min(bb[2] - p[0]).min(p[1] - bb[1]).min(bb[3] - p[1]) }
            else if !inside(l0, p) || q.loops[1..].iter().any(|l| inside(l, p)) { -1. }
            else { q.loops.iter().map(|l| rim(l, p)).fold(f32::MAX, f32::min) };
        b.edge_d[k] = d;
        if d < q.edge + half { for l in 0..nl { b.blk[l][k] = WALL } }
        if d < q.edge + rv { b.via[k] = WALL }
    }
    for (pi, d) in q.pads.iter().enumerate() {
        if only.map_or(false, |n| d.net != n && d.net != usize::MAX) { continue }
        let id = if d.net == usize::MAX { WALL } else { (d.net + 1) as u16 };
        let reach = (rv + clmax + half).max(d.hole / 2. + rh + q.hh).max(d.hole / 2. + q.hc + half);
        let (x0, y0, x1, y1) = g.window(d.bb, reach);
        for y in y0..=y1 { for x in x0..=x1 {
            let k = y * g.nx + x;
            let p = g.xy(k);
            let (dd, cd) = (dist(&d.poly, p), far(p, d.c));
            for l in 0..nl {
                let c = if l == 0 || l == last { clmax } else { q.gap };
                if (d.mask >> l & 1 == 1 && dd < c + half) || (d.hole > 0. && cd < d.hole / 2. + q.hc + half) { put(&mut b.blk[l][k], id); b.who[l][k] = pi as u32 }
            }
            if d.hole > 0. && cd < d.hole / 2. + rh + q.hh { b.via[k] = WALL }
            else if d.hole == 0. && dd < rv + 0.1 {       // no via in a pad, the net's own included, unless the board fills and caps them
                if q.in_pad && inside(&d.poly, p) && rim(&d.poly, p) >= rh + PAD_WEB { put(&mut b.via[k], id) } else { b.via[k] = WALL }
            }
            else if dd < rv + clmax + half { put(&mut b.via[k], id) }
        } }
    }
    for a in &q.areas {
        let (x0, y0, x1, y1) = g.window(a.bb, rv);
        for y in y0..=y1 { for x in x0..=x1 {
            let k = y * g.nx + x;
            let dd = dist(&a.poly, g.xy(k));
            if a.notrack && dd < half { for l in 0..nl { if a.mask >> l & 1 == 1 { b.blk[l][k] = WALL } } }
            if a.novia && dd < rv { b.via[k] = WALL }
        } }
    }
    // a ground plane gives no area along the edge (ground stays one piece around whatever is taken) and none where the two
    // nets of a pair run: their return path stays under them
    b.take = b.edge_d.iter().map(|&d| d >= RING_MM).collect();
    for t in q.nets.iter().filter(|t| t.mate != usize::MAX && only.is_none()) {
        let cs: Vec<P2> = t.pads.iter().map(|&p| q.pads[p].c).collect();
        if cs.is_empty() { continue }
        let (x0, y0, x1, y1) = g.window(bbox(&cs), 1.);
        for y in y0..=y1 { for x in x0..=x1 { b.take[y * g.nx + x] = false } }
    }
    for t in q.kept.iter().filter(|_| only.is_none()) {       // a pair that is laid keeps the ground under its tracks
        let ends = [[t[0], t[1]], [t[2], t[3]]];
        let (x0, y0, x1, y1) = g.window(bbox(&ends), t[4] / 2. + PAIR_MM);
        for y in y0..=y1 { for x in x0..=x1 {
            let k = y * g.nx + x;
            if seg_pt(ends[0], ends[1], g.xy(k)) < t[4] / 2. + PAIR_MM { b.take[k] = false }
        } }
    }
    b.firm = Rc::new(b.blk.clone());     // what stands on the board now, before places are kept for vias to come
    b
}

const TRIES: usize = 16;       // orders tried at the same time
const STILL: usize = 4;        // turns of them in a row that may gain nothing
const LOCAL_MM: f32 = 4.;     // a net whose pads all stand this near on one layer needs no via
const SHARE_MM: f32 = 1.6;    // pads of one net this near share a via

/// Step 2.  Every small pad keeps a place for one via beside it, open on all layers, and the strip to it on its own layer; the
/// vias in an exposed pad keep the room under the pad.  Supplies are planned around these, so a signal that goes down there
/// never cuts a supply afterwards.  `skip`: pads of the supplies' own terminals, which the plan connects itself.  `way`: a plan
/// made without the small pads; the places stand beside its copper where there is room.  `only`: the pads that keep a place in
/// the way of a supply when there is none beside it; the others then have none (None: every pad does).
fn escapes(q: &Input, b: &mut Board, skip: &[bool], way: Option<&Board>, only: Option<&[bool]>) -> usize {
    let g = b.g.clone();
    let (nl, last, rv, half) = (q.layers.len(), q.layers.len() - 1, q.vd / 2., 0.5 * b.g.h);
    let apart = q.vd + b.clmax;
    let mut centre: HashMap<&str, (f32, f32, f32)> = HashMap::new();
    for d in &q.pads { let c = centre.entry(d.part.as_str()).or_insert((0., 0., 0.)); *c = (c.0 + d.c[0], c.1 + d.c[1], c.2 + 1.) }
    let mut taken: Vec<u32> = vec![0; g.n];       // number + 1 of the place kept in a cell
    let mut places: Vec<P2> = vec![];
    let mut here: Vec<Vec<usize>> = vec![vec![]; q.nets.len()];
    for (pi, d) in q.pads.iter().enumerate() { if d.net != usize::MAX && !d.part.starts_with('@') { here[d.net].push(pi) } }
    let mut mine: Vec<Vec<(u32, P2)>> = vec![vec![]; q.nets.len()];
    // a hole of this net here would cut into the copper another supply has in the plan made without the small pads
    let r = ((rv + q.gap) / g.h).ceil() as usize;
    let in_way = |k: usize, id: u16| way.map_or(false, |w| {
        let (x, y) = (k % g.nx, k / g.nx);
        [(x, y), (x.saturating_sub(r), y), ((x + r).min(g.nx - 1), y), (x, y.saturating_sub(r)), (x, (y + r).min(g.ny - 1))].iter()
            .any(|&(x, y)| w.own.iter().any(|o| { let o = o[y * g.nx + x]; o != 0 && o != id }))
    });
    let snap = |p: P2, o: P2| [o[0] + ((p[0] - o[0]) / q.grid).round() * q.grid, o[1] + ((p[1] - o[1]) / q.grid).round() * q.grid];
    for (pi, d) in q.pads.iter().enumerate() {
        if d.net == usize::MAX || d.hole > 0. || skip[pi] || d.part.starts_with('@') || d.mask & (1 | 1 << last) == 0 { continue }
        let id = (d.net + 1) as u16;
        if d.big {
            let (x0, y0, x1, y1) = g.window(d.bb, 0.);
            for y in y0..=y1 { for x in x0..=x1 { let k = y * g.nx + x; if inside(&d.poly, g.xy(k)) { for l in 0..nl { if d.mask >> l & 1 == 0 { put(&mut b.blk[l][k], id) } } } } }
            continue
        }
        // a net that ends beside this pad on its own layer needs no via, and pads of one net side by side share one: not where the
        // supplies were seen to close that way
        let own = only.map_or(false, |o| o[pi]);
        if !own && q.nets[d.net].kind == b'S' && here[d.net].iter().all(|&o| q.pads[o].mask & d.mask != 0 && far(q.pads[o].c, d.c) < LOCAL_MM) { continue }
        if !own && mine[d.net].iter().any(|&(m, p)| m & d.mask != 0 && far(p, d.c) < SHARE_MM) { continue }
        let c = centre[d.part.as_str()];
        let (mut ux, mut uy) = (d.c[0] - c.0 / c.2, d.c[1] - c.1 / c.2);
        let n = ux.hypot(uy);
        if n < 1e-3 { (ux, uy) = (1., 0.) } else { (ux, uy) = (ux / n, uy / n) }
        let (hw, hh) = ((d.bb[2] - d.bb[0]) / 2., (d.bb[3] - d.bb[1]) / 2.);
        let mut found = None;
        if q.in_pad {           // filled holes: the pad itself is the first place looked at
            let p = snap(d.c, b.site_o);
            let k = g.at(p);
            let (x0, y0, x1, y1) = g.window([p[0], p[1], p[0], p[1]], apart);
            if far(g.xy(k), p) <= g.h && b.via[k] == id && !in_way(k, id) && inside(&d.poly, p) && !(y0..=y1).any(|y| (x0..=x1).any(|x| { let t = taken[y * g.nx + x]; t > 0 && far(places[t as usize - 1], p) < apart - 1e-3 })) { found = Some((p, k)) }
        }
        // first outside the ground around the pads of other supplies, which their own vias need; else wherever there is room
        'look: for aside in [true, false] { if !aside && only.map_or(false, |o| !o[pi]) { break } for step in 0..if found.is_some() { 0 } else if aside { 14 } else { 9 } {
            for turn in [0f32, 45., -45., 90., -90., 135., -135., 180.] {
                let (s, co) = turn.to_radians().sin_cos();
                let (vx, vy) = (ux * co - uy * s, ux * s + uy * co);
                let r = hw * vx.abs() + hh * vy.abs() + rv + b.clmax + 0.05 + 0.25 * step as f32;
                let p = snap([d.c[0] + vx * r, d.c[1] + vy * r], b.site_o);
                let k = g.at(p);
                if far(g.xy(k), p) > g.h || (b.via[k] != FREE && b.via[k] != id) || aside && (b.keep[k] != 0 && b.keep[k] != id || in_way(k, id)) { continue }
                let (x0, y0, x1, y1) = g.window([p[0], p[1], p[0], p[1]], apart);
                if (y0..=y1).any(|y| (x0..=x1).any(|x| { let t = taken[y * g.nx + x]; t > 0 && far(places[t as usize - 1], p) < apart - 1e-3 })) { continue }
                found = Some((p, k));
                break 'look
            }
        } }
        let Some((p, k)) = found else { continue };
        places.push(p);
        mine[d.net].push((d.mask, p));
        taken[k] = places.len() as u32;
        let (x0, y0, x1, y1) = g.window([p[0].min(d.c[0]), p[1].min(d.c[1]), p[0].max(d.c[0]), p[1].max(d.c[1])], apart + half);
        for y in y0..=y1 { for x in x0..=x1 {
            let m = y * g.nx + x;
            let c = g.xy(m);
            let dv = far(c, p);
            if dv < rv + q.gap + half { for l in 0..nl { put(&mut b.blk[l][m], id) } }
            if dv < apart + half { put(&mut b.via[m], id) }
            if seg_pt(d.c, p, c) < 0.3 + half { for l in 0..nl { if d.mask >> l & 1 == 1 { put(&mut b.blk[l][m], id) } } }
        } }
    }
    places.len()
}

// ------------------------------------------------------------------ flow
/// Maximum flow (Dinic) with nodes that open in stages: a node takes part once `cur` reaches its stage.
struct Flow { first: Vec<u32>, next: Vec<u32>, to: Vec<u32>, cap: Vec<i32>, level: Vec<i32>, it: Vec<u32>, stage: Vec<u8>, cur: u8, phases: usize }
impl Flow {
    fn new(nodes: usize) -> Flow { Flow { first: vec![NONE; nodes], next: vec![], to: vec![], cap: vec![], level: vec![-1; nodes], it: vec![NONE; nodes], stage: vec![0; nodes], cur: 0, phases: 0 } }
    fn arc(&mut self, a: usize, b: usize, cap: i32, back: i32) {
        for (u, v, c) in [(a, b, cap), (b, a, back)] { self.next.push(self.first[u]); self.first[u] = self.to.len() as u32; self.to.push(v as u32); self.cap.push(c) }
    }
    fn link(&mut self, a: usize, b: usize, cap: i32) { self.arc(a, b, cap, cap) }
    fn levels(&mut self, s: usize, t: usize) -> bool {
        self.level.iter_mut().for_each(|l| *l = -1);
        let mut todo = VecDeque::from([s as u32]);
        self.level[s] = 0;
        while let Some(a) = todo.pop_front() {
            if self.level[t] >= 0 { break }         // every node nearer than the sink has its level: the rest is not on a shortest path
            let mut i = self.first[a as usize];
            while i != NONE {
                let v = self.to[i as usize] as usize;
                if self.cap[i as usize] > 0 && self.level[v] < 0 && self.stage[v] <= self.cur { self.level[v] = self.level[a as usize] + 1; todo.push_back(v as u32) }
                i = self.next[i as usize];
            }
        }
        self.level[t] >= 0
    }
    /// One round over the shortest paths: a node passes on what it is asked for through one link after the other, so a
    /// link is looked at once in a round however many paths share it.
    fn round(&mut self, u: usize, t: usize, want: i64) -> i64 {
        if u == t { return want }
        let mut done = 0;
        while self.it[u] != NONE {
            let a = self.it[u] as usize;
            let v = self.to[a] as usize;
            if self.cap[a] > 0 && self.level[v] == self.level[u] + 1 {
                let f = self.round(v, t, (want - done).min(self.cap[a] as i64));
                self.cap[a] -= f as i32; self.cap[a ^ 1] += f as i32;
                done += f;
                if done == want { return done }
            }
            self.it[u] = self.next[a];
        }
        done
    }
    fn run(&mut self, s: usize, t: usize, limit: i64) -> i64 {
        let mut sum = 0;
        while sum < limit && self.levels(s, t) {
            self.it.copy_from_slice(&self.first);
            self.phases += 1;
            sum += self.round(s, t, limit - sum);
        }
        sum
    }
    /// After run(): the nodes the source still reaches.  The links that leave this set are the narrowest cut.
    fn reach(&self, s: usize) -> Vec<bool> {
        let mut on = vec![false; self.first.len()];
        let mut todo = vec![s];
        on[s] = true;
        while let Some(a) = todo.pop() {
            let mut i = self.first[a];
            while i != NONE {
                let v = self.to[i as usize] as usize;
                if self.cap[i as usize] > 0 && !on[v] && self.stage[v] <= self.cur { on[v] = true; todo.push(v) }
                i = self.next[i as usize];
            }
        }
        on
    }
    /// Flow of the link whose first arc is `a` (a link holds the same room both ways).
    fn through(&self, a: usize) -> i32 { (self.cap[a] - self.cap[a ^ 1]).abs() / 2 }
}

// ------------------------------------------------------------------ supplies, their terminals and branches
#[derive(Clone)]
struct Term { part: String, pads: Vec<usize>, amps: f32, src: bool, c: P2, thru: bool, reach: f32, own: Option<f32> }
#[derive(Default, Clone)]
struct Edge { a: usize, b: usize, amps: f32, need: f32, got: f32, margin: f32, layers: u32, vias: usize, out: Vec<f32>, into: Vec<f32>, cut: P2, cut_layer: usize, blockers: Vec<usize>, at_edge: bool, peak: (f32, f32), more: f32, tight: f32 }
#[derive(Default, Clone)]
struct Job { net: usize, terms: Vec<Term>, edges: Vec<Edge>, notes: Vec<String>, total: f32, carried: f32, drop_mv: f32, dense: f32, dense_at: P2, dense_layer: usize, dense_mm2: f32, via_max: f32, via_over: usize, vias: usize, mm2: f32, peak: (f32, f32), tight: f32 }
impl Edge {
    /// What the plan has to reach: the need, times what the measurement of an earlier plan found the fill to lose (`more`).
    fn asked(&self) -> f32 { self.need * self.more }
    fn short(&self) -> bool { self.got < self.asked() - 0.02 }
    /// The lasting current its vias are counted for; `tight`: by how much a measurement found the barrels to share worse than planned.
    fn via_amps(&self, q: &Input) -> f32 { via_load(q, self.amps, self.peak) * self.tight }
    fn wide(&self, oz: f32, inner: bool, rise: f32) -> f32 { need_mm(self.amps, self.peak, oz, inner, rise) }
}
impl Job { fn short(&self) -> bool { self.edges.iter().any(|e| e.short()) || self.carried < self.total - 0.01 } }

/// The parts a supply's current flows between when nothing is declared: those with the most pad copper on the net.
fn main_parts(q: &Input, t: &Net) -> Vec<String> {
    let mut parts: HashMap<&str, f32> = HashMap::new();
    for &p in &t.pads { let a = parea(&q.pads[p].poly); if a >= MAIN_PAD && !q.pads[p].part.starts_with('@') { *parts.entry(q.pads[p].part.as_str()).or_insert(0.) += a } }
    let mut ps: Vec<(&str, f32)> = parts.into_iter().filter(|p| q.pads.iter().filter(|x| x.part == p.0).count() > 1).collect();
    ps.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap().then(a.0.cmp(b.0)));
    if ps.len() < 2 { return vec![] }
    let least = 0.25 * ps[1].1;
    ps.into_iter().enumerate().filter(|(i, p)| *i == 0 || p.1 >= least).take(5).map(|(_, p)| p.0.to_string()).collect()
}

/// The peak on the way to a set of loads, by the rule of the measurement: the whole peak of the supply, since a fault can sit
/// at one load; less only where every load behind declares its own (`own`: their sum).
fn peak_of(net: (f32, f32), own: Option<f32>) -> (f32, f32) {
    match own { Some(p) if net.0 > 0. => (p.min(net.0), net.1), Some(p) => (p, net.1), None => net }
}
fn both(a: Option<f32>, b: Option<f32>) -> Option<f32> { a.zip(b).map(|(x, y)| x + y) }
/// Step 3.  Terminals from the declared source and loads, a tree from the source through the nearest terminals, and in every
/// branch the sum of the loads behind it.  A load without a figure is named; it is sized for the most it can draw: what the
/// supply's current leaves after the loads that are known, and not more than the rim of its own pads carries.
fn job(q: &Input, net: usize, ref_oz: f32) -> Job {
    let t = &q.nets[net];
    let tight = q.tight.iter().filter(|t| t.0 == net).map(|t| t.1).fold(1f32, f32::max);
    let mut j = Job { net, tight, peak: q.peaks.iter().find(|p| p.0 == net).map_or((0., 0.), |p| (p.1, p.2)), ..Default::default() };
    if j.peak.0 > 0. && j.peak.1 <= 0. { j.notes.push(format!("peak of {:.2} A has no time: it is sized as a current that lasts", j.peak.0)) }
    let mut srcs: Vec<String> = q.src.iter().filter(|s| s.0 == net).map(|s| s.1.clone()).collect();
    let mut loads: Vec<(String, Option<f32>, Option<f32>)> = q.load.iter().filter(|l| l.0 == net && !srcs.contains(&l.1)).map(|l| (l.1.clone(), l.2, l.3)).collect();
    if srcs.is_empty() || loads.is_empty() {
        let mains = main_parts(q, t);
        if srcs.is_empty() {
            j.notes.push("source not declared: the part with the most pad copper is taken".into());
            srcs.extend(mains.first().cloned());
        }
        loads.retain(|l| !srcs.contains(&l.0));
        if loads.is_empty() { loads = mains.iter().filter(|m| !srcs.contains(m)).map(|m| (m.clone(), None, None)).collect() }
    }
    let known: f32 = loads.iter().filter_map(|l| l.1).sum();
    let bound = (t.amps - known).max(0.);
    let unknown: Vec<&str> = loads.iter().filter(|l| l.1.is_none()).map(|l| l.0.as_str()).collect();
    if !unknown.is_empty() {
        let list = if unknown.len() > 12 { format!("{} and {} more", unknown[..12].join(" "), unknown.len() - 12) } else { unknown.join(" ") };
        j.notes.push(format!("load current not declared for {list}: each is sized for the most it can draw, up to the {bound:.2} A the declared loads leave of {:.2} A", t.amps))
    }
    let term = |part: &str, amps: f32, src: bool| -> Option<Term> {
        let pads: Vec<usize> = t.pads.iter().copied().filter(|&p| q.pads[p].part == part).collect();
        if pads.is_empty() { return None }
        let c = pads.iter().fold([0f32; 2], |c, &p| [c[0] + q.pads[p].c[0] / pads.len() as f32, c[1] + q.pads[p].c[1] / pads.len() as f32]);
        Some(Term { part: part.to_string(), pads, amps, src, c, thru: false, reach: 0., own: None })
    };
    for s in &srcs { match term(s, 0., true) { Some(x) => j.terms.push(x), None => j.notes.push(format!("source {s} has no pad on the net")) } }
    let mut small: Vec<Term> = vec![];
    for (l, a, own) in &loads {
        let Some(mut x) = term(l, 0., false) else { j.notes.push(format!("load {l} has no pad on the net")); continue };
        let rim: f32 = x.pads.iter().map(|&p| perimeter(&q.pads[p].poly)).sum();
        x.amps = a.unwrap_or(bound.min(amps_of(rim, q.layers[0].oz, false, q.rise)));
        x.own = *own;
        let track = need_mm(x.amps, (own.unwrap_or(0.), j.peak.1), ref_oz, true, q.rise) <= q.nets[net].w;       // the router's plain track to the area does it
        if x.amps >= SMALL_A && !track { j.terms.push(x) } else if x.amps > 0. { small.push(x) }
    }
    if !j.terms.iter().any(|t| !t.src) && !small.is_empty() {
        let i = (0..small.len()).max_by(|&a, &b| small[a].amps.partial_cmp(&small[b].amps).unwrap().then(b.cmp(&a))).unwrap();
        j.terms.push(small.remove(i));
    }
    for x in small {
        let near = (0..j.terms.len()).filter(|&i| !j.terms[i].src).min_by(|&a, &b| far(j.terms[a].c, x.c).partial_cmp(&far(j.terms[b].c, x.c)).unwrap());
        if let Some(i) = near { j.terms[i].amps += x.amps; j.terms[i].own = both(j.terms[i].own, x.own) }
    }
    if !j.terms.iter().any(|t| t.src) || !j.terms.iter().any(|t| !t.src) { j.notes.push("no source or no load with a pad: nothing is planned".into()); j.terms.clear(); return j }
    let n = j.terms.len();
    let gap = |a: &Term, b: &Term| a.pads.iter().flat_map(|&p| b.pads.iter().map(move |&r| far(q.pads[p].c, q.pads[r].c))).fold(f32::MAX, f32::min);
    let mut inn: Vec<bool> = j.terms.iter().map(|t| t.src).collect();
    let (mut parent, mut order) = (vec![usize::MAX; n], vec![]);
    loop {
        let mut best: Option<(f32, usize, usize)> = None;
        for a in (0..n).filter(|&a| inn[a]) { for c in (0..n).filter(|&c| !inn[c]) {
            let d = gap(&j.terms[a], &j.terms[c]);
            if best.map_or(true, |x| d < x.0) { best = Some((d, a, c)) }
        } }
        let Some((_, a, c)) = best else { break };
        inn[c] = true; parent[c] = a; order.push(c);
    }
    let mut flow: Vec<f32> = j.terms.iter().map(|t| t.amps).collect();
    let mut own: Vec<Option<f32>> = j.terms.iter().map(|t| t.own).collect();
    for &c in order.iter().rev() { let f = flow[c]; flow[parent[c]] += f; own[parent[c]] = both(own[parent[c]], own[c]) }
    j.total = j.terms.iter().map(|t| t.amps).sum();
    j.edges = order.iter().map(|&c| { let peak = peak_of(j.peak, own[c]); Edge { a: parent[c], b: c, amps: flow[c], need: need_mm(flow[c], peak, ref_oz, true, q.rise), margin: MARGIN, peak, more: 1., tight, ..Default::default() } }).collect();
    for w in q.wider.iter().filter(|w| w.0 == net) {
        for e in j.edges.iter_mut().filter(|e| j.terms[e.b].part == w.1) { e.more = e.more.max(w.2); e.margin = MARGIN * e.more }
    }
    j.edges.sort_by(|a, b| b.amps.partial_cmp(&a.amps).unwrap());
    for &(n, p) in &q.hints {
        if n != net { continue }
        let near = (0..j.edges.len()).min_by(|&x, &y| { let d = |i: usize| seg_pt(j.terms[j.edges[i].a].c, j.terms[j.edges[i].b].c, p); d(x).partial_cmp(&d(y)).unwrap() });
        if let Some(i) = near { j.edges[i].margin *= 1.25 }
    }
    j
}

/// How far from a pad its current needs the board to itself: the room of the vias that take it to the other layers.
fn fan_reach(amps: f32, per_via: f32) -> f32 { ((amps / per_via).sqrt() * 0.56 + 1.).clamp(2., REACH_MM) }

/// The room beside the pads of every heavy supply stays its own on all layers, whichever supply is laid first; so does the
/// room beside the ground pads that return a heavy current, for their barrels to the planes.
fn reserve(q: &Input, b: &mut Board, jobs: &[Job], backs: &[Back]) {
    let supplies = jobs.iter().flat_map(|j| j.terms.iter().map(move |t| (j.net, t.reach, &t.pads)));
    let mut near = vec![f32::MAX; b.g.n];
    for (net, reach, pads) in supplies.chain(backs.iter().filter(|k| k.need > 0).map(|k| (k.net, k.reach, &k.pads))) {
        for &p in pads {
            let d = &q.pads[p];
            let (x0, y0, x1, y1) = b.g.window(d.bb, REACH_MM);
            for y in y0..=y1 { for x in x0..=x1 {       // beyond its reach a pad still keeps the others' rooms away from its side
                let k = y * b.g.nx + x;
                let far = dist(&d.poly, b.g.xy(k));
                if far < near[k] { (near[k], b.keep[k], b.home[k]) = (far, if far < reach { (net + 1) as u16 } else { 0 }, p as u32) }
            } }
        }
    }
}

/// A current that leaves a part through its pads on a ground (BACK row) and the barrels that take it to the planes.  `why`:
/// `-`, or why nothing is asked: `no_pad`.  `whole`: the barrels its current asks; `holes`: how many plated holes its pads
/// have themselves, and `held`: how many barrels they are worth, each hole counted as a barrel of its own drill.
#[derive(Clone)]
struct Back { part: String, net: usize, layer: usize, pads: Vec<usize>, amps: f32, peak: (f32, f32), reach: f32, need: usize, vias: usize, why: &'static str, at: Vec<P2>, whole: f32, by_current: usize, holes: usize, held: f32 }

/// How many times the barrels of its current the return of `part` to `net` is asked: 1, or what a measurement of its own
/// barrels asked (TIGHT row with the part).
fn back_tight(q: &Input, net: usize, part: &str) -> f32 {
    q.back_tight.iter().filter(|k| k.0 == net && k.1 == part).map(|k| k.2).fold(1., f32::max)
}

/// The pads of a part on a ground that barrels stand beside: those on the outer layer of the first of them without a hole
/// (of the first, where each has one).
fn ground_pads(q: &Input, part: &str, net: usize) -> Result<(usize, Vec<usize>), &'static str> {
    let all: Vec<usize> = (0..q.pads.len()).filter(|&p| q.pads[p].part == part && q.pads[p].net == net).collect();
    let first = *all.iter().find(|&&p| q.pads[p].hole <= 0.).or(all.first()).ok_or("no_pad")?;
    let layer = q.pads[first].mask.trailing_zeros() as usize;
    Ok((layer, all.into_iter().filter(|&p| q.pads[p].mask >> layer & 1 == 1).collect()))
}

/// The returns the input declares, heaviest first, each with the barrels its current and its peak ask.
fn backs(q: &Input) -> Vec<Back> {
    let per_via = via_amps(q.vh, q.plate, q.rise);
    let mut all: Vec<Back> = q.back.iter().filter(|k| k.2 > 0.).map(|(net, part, amps, peak, secs)| {
        let whole = (via_load(q, *amps, (*peak, *secs)) / per_via - 1e-3).ceil();     // by the current; a measurement asks a share more of whole barrels
        let k = Back { part: part.clone(), net: *net, layer: 0, pads: vec![], amps: *amps, peak: (*peak, *secs), reach: 0., need: 0, vias: 0, why: "-", at: vec![],
                       whole, by_current: 0, holes: 0, held: 0. };
        let Ok((layer, pads)) = ground_pads(q, part, *net) else { return Back { why: "no_pad", ..k } };
        let drills: Vec<f32> = pads.iter().map(|&p| q.pads[p].hole).filter(|&h| h > 0.).collect();
        let held = drills.iter().map(|&h| via_amps(h, q.plate, q.rise)).sum::<f32>() / per_via;
        let ask = |tight: f32| (whole * tight - held - 1e-3).ceil().max(0.);        // what the holes of the pads carry asks no barrel
        let need = ask(back_tight(q, *net, part));
        Back { layer, pads, need: need as usize, by_current: ask(1.) as usize, holes: drills.len(), held, reach: fan_reach(need * per_via, per_via), ..k }
    }).collect();
    all.sort_by(|a, c| c.amps.total_cmp(&a.amps).then(a.part.cmp(&c.part)));
    all
}

/// Step 4b, before any supply is laid: the barrels of every return stand in the room kept beside its ground pads, nearest
/// the pads first, with ground on the pads' layer from the pads to the farthest of them.  The supplies go round both.
fn returns(q: &Input, b: &mut Board, backs: &mut [Back]) {
    for k in backs.iter_mut().filter(|k| k.need > 0) {
        let (id, g) = ((k.net + 1) as u16, b.g.clone());
        let bb = k.pads.iter().map(|&p| q.pads[p].bb).reduce(|a, c| [a[0].min(c[0]), a[1].min(c[1]), a[2].max(c[2]), a[3].max(c[3])]).unwrap();
        let (x0, y0, x1, y1) = g.window(bb, REACH_MM);
        let off = |at: P2| k.pads.iter().map(|&p| dist(&q.pads[p].poly, at)).fold(f32::MAX, f32::min);
        let mine = |b: &Board, c: usize| b.keep[c] == id && k.pads.contains(&(b.home[c] as usize));
        let mut sites: Vec<(f32, P2, usize)> = sites_in(b, (x0, y0, x1 - x0 + 1, y1 - y0 + 1)).into_iter().filter(|&(_, c)| mine(b, c)).map(|(p, c)| (off(p), p, c)).collect();
        sites.sort_by(|a, c| a.0.total_cmp(&c.0).then(a.2.cmp(&c.2)));
        let mut last = 0f32;
        for (d, p, c) in sites {
            if k.vias >= k.need { break }
            if !via_legal(q, b, id, p) { continue }
            stand_via(q, b, k.net, p, c);
            (k.vias, last) = (k.vias + 1, d);
            k.at.push(p);
        }
        if k.vias == 0 { continue }
        for c in (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * g.nx + x)) {
            if mine(b, c) && free_for(b, id, k.layer, c) && off(g.xy(c)) <= last + q.vd { b.own[k.layer][c] = id }
        }
    }
}

/// Whether the net may have copper in cell `k` of layer `l`.
fn free_for(b: &Board, id: u16, l: usize, k: usize) -> bool {
    let (s, o) = (b.blk[l][k], b.own[l][k]);
    (s == FREE || s == id) && (b.keep[k] == 0 || b.keep[k] == id) && (o == id || o == 0 && (b.role[l] != b'R' || b.take[k]))
}

/// The cells around the pads of a terminal that current passes on its way to others: there the branches meet.
fn zone_cells(q: &Input, b: &Board, id: u16, t: &Term) -> Vec<usize> {
    let g = &b.g;
    let mut v = vec![];
    for &p in &t.pads {
        let d = &q.pads[p];
        let (x0, y0, x1, y1) = g.window(d.bb, t.reach);
        v.extend((y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * g.nx + x)).filter(|&k| b.keep[k] == id && b.home[k] == p as u32));
    }
    v.sort(); v.dedup(); v
}

/// Would the hole a via at `p` leaves in the ground planes part ground that is joined now?  Looked at within WEB_MM round the
/// hole: ground on two sides of it that does not meet there counts as parted, so a field of vias never closes the last web
/// between itself and a pad, an edge or another field.
fn via_cuts(q: &Input, b: &Board, net: usize, p: P2) -> bool {
    let g = &b.g;
    let r = q.vd / 2. + q.nets[net].gap + 0.5 * g.h;
    let (x0, y0, x1, y1) = g.window([p[0], p[1], p[0], p[1]], r + WEB_MM);
    let (wx, wy) = (x1 - x0 + 1, y1 - y0 + 1);
    let cell = |i: usize| (y0 + i / wx) * g.nx + x0 + i % wx;
    let hole: Vec<bool> = (0..wx * wy).map(|i| far(g.xy(cell(i)), p) < r).collect();
    let near = |i: usize| [(i % wx > 0).then(|| i - 1), (i % wx + 1 < wx).then(|| i + 1), (i >= wx).then(|| i - wx), (i + wx < wx * wy).then(|| i + wx)].into_iter().flatten();
    for l in (0..q.layers.len()).filter(|&l| b.role[l] == b'G' || b.role[l] == b'R') {
        let gnd: Vec<bool> = (0..wx * wy).map(|i| is_ground(q, b, l, cell(i))).collect();
        let rim: Vec<usize> = (0..wx * wy).filter(|&i| gnd[i] && !hole[i] && near(i).any(|m| hole[m] && gnd[m])).collect();
        if rim.len() < 2 { continue }
        let (mut seen, mut todo) = (vec![false; wx * wy], vec![rim[0]]);
        seen[rim[0]] = true;
        while let Some(i) = todo.pop() {
            for m in near(i) { if gnd[m] && !hole[m] && !seen[m] { seen[m] = true; todo.push(m) } }
        }
        if rim.iter().any(|&i| !seen[i]) { return true }
    }
    false
}

/// Would a via of the net at `p`, with more of it at the places `with`, close a piece of ground in between holes that hangs
/// on no barrel?  The ground round the via is followed at FINE_MM: a piece left between three holes is smaller than a
/// cell, and the fill keeps it all the same.
fn closes(q: &Input, b: &Board, net: usize, p: P2, with: &[Site]) -> bool {
    let (g, own) = (&b.g, hole_mm(q, net));
    let n = ((own + ISLE_MM) / FINE_MM).ceil() as i32;
    let w = (2 * n + 1) as usize;
    let at = |i: usize| [p[0] + ((i % w) as i32 - n) as f32 * FINE_MM, p[1] + ((i / w) as i32 - n) as f32 * FINE_MM];
    let on_board = |x: P2| x[0] >= g.o[0] && x[1] >= g.o[1] && x[0] <= g.o[0] + (g.nx - 1) as f32 * g.h && x[1] <= g.o[1] + (g.ny - 1) as f32 * g.h;
    let near = |v: &&(usize, P2, usize)| far(v.1, p) < 2. * (own + ISLE_MM) + b.wide;
    let holes: Vec<(P2, f32)> = b.vias.iter().filter(near).filter(|v| q.nets[v.0].kind != b'G').map(|v| (v.1, hole_mm(q, v.0))).collect();
    let barrels: Vec<P2> = b.vias.iter().filter(near).filter(|v| q.nets[v.0].kind == b'G').map(|v| v.1).collect();
    let new: Vec<P2> = std::iter::once(p).chain(with.iter().map(|&s| site_p(b, s))).collect();
    for l in (0..q.layers.len()).filter(|&l| b.role[l] == b'G' || b.role[l] == b'R') {
        if !stands_ground(q, b, l, g.at(p)) { continue }
        let rims = rims(q, b, l, p, n as f32 * FINE_MM);
        let solid: Vec<bool> = (0..w * w).map(|i| at(i)).map(|x| on_board(x) && stands_ground(q, b, l, g.at(x))).collect();
        let cells: Vec<bool> = (0..w * w).map(|i| solid[i] && rims.iter().all(|&(c, r)| off_square(at(i), c, g.h / 2.) > r)).collect();
        let (mut was, lo) = (cells.clone(), [p[0] - n as f32 * FINE_MM, p[1] - n as f32 * FINE_MM]);
        for &(c, r) in &holes { punch(&mut was, w, lo, c, r) }
        let mut now = was.clone();
        for &c in &new { punch(&mut now, w, lo, c, own) }
        // a piece that ends at a pad or the edge is left to the cells: only holes and areas are known this finely
        let ends = |i: usize| [(i % w > 0).then(|| i - 1), (i % w + 1 < w).then(|| i + 1), (i >= w).then(|| i - w), (i + w < w * w).then(|| i + w)].into_iter().flatten().any(|m| !solid[m]);
        let tied: Vec<bool> = (0..w * w).map(|i| cells[i] && (ends(i) || b.firm[l][g.at(at(i))] != FREE || barrels.iter().any(|&c| far(at(i), c) < q.vd / 2.))).collect();
        let hangs = hanging(&now, &tied, w);
        let cut: Vec<usize> = (0..w * w).filter(|&i| now[i] && !hangs[i]).collect();
        if !cut.is_empty() && { let hung = hanging(&was, &tied, w); cut.iter().any(|&i| hung[i]) } { return true }
    }
    false
}

/// Takes the hole of radius `r` round `c` out of a square of `w` by `w` points of ground that starts at `lo`.
fn punch(ground: &mut [bool], w: usize, lo: P2, c: P2, r: f32) {
    let span = |v: f32, o: f32| ((((v - r - o) / FINE_MM).floor() - 1.).max(0.) as usize, ((((v + r - o) / FINE_MM).ceil() + 1.).max(0.) as usize).min(w - 1));
    let ((x0, x1), (y0, y1)) = (span(c[0], lo[0]), span(c[1], lo[1]));
    for y in y0..=y1 { for x in x0..=x1 {
        if far([lo[0] + x as f32 * FINE_MM, lo[1] + y as f32 * FINE_MM], c) <= r + 1e-3 { ground[y * w + x] = false }
    } }
}

/// The cells of supply area on plane `l` that keep ground off the square of half side `half` round `p`: the middle of
/// each and how far it keeps the ground off its own square.  Only cells at the rim of an area count.
fn rims(q: &Input, b: &Board, l: usize, p: P2, half: f32) -> Vec<(P2, f32)> {
    let g = &b.g;
    let own = |k: usize| b.own[l][k] != 0;
    let (x0, y0, x1, y1) = g.window([p[0], p[1], p[0], p[1]], half + b.clmax + FILL_MM / 2. + g.h);
    let inner = |k: usize, x: usize, y: usize| x > 0 && y > 0 && x + 1 < g.nx && y + 1 < g.ny && own(k - 1) && own(k + 1) && own(k - g.nx) && own(k + g.nx);
    let mut found = vec![];
    for y in y0..=y1 { for x in x0..=x1 {
        let k = y * g.nx + x;
        if own(k) && !inner(k, x, y) { found.push((g.xy(k), q.nets[b.own[l][k] as usize - 1].gap + FILL_MM / 2.)) }
    } }
    found
}

/// How far point `x` is from the square of half side `half` round `c`.
fn off_square(x: P2, c: P2, half: f32) -> f32 {
    let (dx, dy) = (((x[0] - c[0]).abs() - half).max(0.), ((x[1] - c[1]).abs() - half).max(0.));
    (dx * dx + dy * dy).sqrt()
}

/// The points of a square of `w` by `w` points of ground that hang on something: joined to the rim of the square, where
/// the ground goes on, or to a barrel.
fn hanging(ground: &[bool], tied: &[bool], w: usize) -> Vec<bool> {
    let rim = |i: usize| i % w == 0 || i % w + 1 == w || i < w || i + w >= w * w;
    let mut todo: Vec<usize> = (0..w * w).filter(|&i| ground[i] && (rim(i) || tied[i])).collect();
    let mut hangs = vec![false; w * w];
    for &i in &todo { hangs[i] = true }
    while let Some(i) = todo.pop() {
        // across a corner too: two points of ground this near are one piece of copper
        let (x, y) = ((i % w) as i32, (i / w) as i32);
        for (u, v) in [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)].map(|d| (x + d.0, y + d.1)) {
            if u < 0 || v < 0 || u >= w as i32 || v >= w as i32 { continue }
            let m = v as usize * w + u as usize;
            if ground[m] && !hangs[m] { hangs[m] = true; todo.push(m) }
        }
    }
    hangs
}

/// A through via of the net at `p`, with the room it takes from the others.  None is put where it would part the ground or
/// close a piece of it in between holes; where it would close a spot of ground in between vias, the spot gets a via as well.
fn put_via(q: &Input, b: &mut Board, net: usize, p: P2, c: usize) -> bool {
    if b.vias.iter().any(|v| v.0 == net && v.2 == c) || via_cuts(q, b, net, p) { return false }
    let Some(shut) = shut_in(q, b, net, p) else { return false };
    if closes(q, b, net, p, &shut) { return false }
    stand_via(q, b, net, p, c);
    for s in shut { let at = site_p(b, s); stand_via(q, b, net, at, b.g.at(at)) }
    true
}

fn site_of(b: &Board, p: P2) -> Site { (((p[0] - b.site_o[0]) / b.pitch).round() as i32, ((p[1] - b.site_o[1]) / b.pitch).round() as i32) }
fn site_p(b: &Board, s: Site) -> P2 { [b.site_o[0] + s.0 as f32 * b.pitch, b.site_o[1] + s.1 as f32 * b.pitch] }

/// The cell of a place on the via grid, when the place is on the board's grid.
fn site_cell(b: &Board, s: Site) -> Option<usize> {
    let (p, g) = (site_p(b, s), &b.g);
    let inside = p[0] >= g.o[0] && p[1] >= g.o[1] && p[0] <= g.o[0] + (g.nx - 1) as f32 * g.h && p[1] <= g.o[1] + (g.ny - 1) as f32 * g.h;
    inside.then(|| g.at(p))
}

/// How far from the middle of a via of the net the ground of a plane starts: half the via, the clearance the net keeps
/// from the ground, half the least width of a fill.
fn hole_mm(q: &Input, net: usize) -> f32 { q.vd / 2. + q.nets[net].gap + FILL_MM / 2. }

/// The holes round a place on the via grid: the middle and the reach of every via that stands near enough to matter to
/// the place or to the way to a place beside it.  `more`: a via to come.
fn holes(q: &Input, b: &Board, s: Site, more: Option<(Site, usize)>) -> Vec<(P2, f32)> {
    let wide = more.map_or(b.wide, |m| b.wide.max(hole_mm(q, m.1)));
    let n = (wide / b.pitch).ceil() as i32 + 1;
    let mut found = vec![];
    for j in -n..=n { for i in -n..=n {
        let t = (s.0 + i, s.1 + j);
        let net = more.filter(|m| m.0 == t).map(|m| m.1).or_else(|| b.stood.get(&t).copied());
        if let Some(net) = net { found.push((site_p(b, t), hole_mm(q, net))) }
    } }
    found
}

/// Whether a place keeps a spot of ground between the vias: it holds no via and no hole reaches it.
fn spot(q: &Input, b: &Board, s: Site, more: Option<(Site, usize)>) -> bool {
    let p = site_p(b, s);
    holes(q, b, s, more).iter().all(|&(c, r)| far(p, c) > r + 1e-3)
}

/// The places round `s`, each with whether ground can run to it from `s` in a straight line: no hole reaches the line.
fn beside(q: &Input, b: &Board, s: Site, more: Option<(Site, usize)>) -> Vec<(Site, bool)> {
    let (p, near) = (site_p(b, s), holes(q, b, s, more));
    let way = |t: Site| near.iter().all(|&(c, r)| far(c, site_p(b, t)) < 1e-3 || seg_pt(p, site_p(b, t), c) > r);
    [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)].iter().map(|d| (s.0 + d.0, s.1 + d.1)).map(|t| (t, way(t))).collect()
}

/// The places a via of the net at `at` can take ground from: those its hole does not cover but comes near.
fn ring(q: &Input, b: &Board, at: Site, net: usize) -> Vec<Site> {
    let (p, reach) = (site_p(b, at), hole_mm(q, net) + 0.5 * b.pitch);
    let n = (reach / b.pitch).ceil() as i32;
    let mut found = vec![];
    for j in -n..=n { for i in -n..=n {
        let t = (at.0 + i, at.1 + j);
        if t != at && far(p, site_p(b, t)) < reach { found.push(t) }
    } }
    found
}

/// The free places on the via grid whose ground a via at `p` would close in between vias on a ground plane, with no barrel
/// to hang on: they get a via of the net too.  None when one of them may not hold it: then no via stands at `p` either.
fn shut_in(q: &Input, b: &Board, net: usize, p: P2) -> Option<Vec<Site>> {
    let at = site_of(b, p);
    if far(site_p(b, at), p) > 1e-3 { return Some(vec![]) }
    let more = Some((at, net));
    let mut shut: Vec<Site> = vec![];
    for l in (0..q.layers.len()).filter(|&l| b.role[l] == b'G' || b.role[l] == b'R') {
        let ground = |s: Site| site_cell(b, s).is_some_and(|k| stands_ground(q, b, l, k));
        if !ground(at) { continue }
        let via = |s: Site| s == at || b.stood.contains_key(&s);
        let open = |s: Site| ground(s) && spot(q, b, s, more);
        for s in ring(q, b, at, net) {
            if !open(s) || shut.contains(&s) { continue }
            // closed in means: holes all round.  Past a pad, an area or the edge the cells see whether the ground goes on
            let (mut part, mut n, mut closed) = (vec![s], 0, true);
            while closed && n < part.len() {
                for (t, way) in beside(q, b, part[n], more) {
                    if !way { continue }
                    if open(t) { if !part.contains(&t) { part.push(t) } } else if !via(t) && !ground(t) { closed = false }
                }
                n += 1;
                closed &= part.len() <= SHUT;
            }
            let tied = |s: &Site| b.firm[l][site_cell(b, *s).unwrap()] != FREE || b.vias.iter().any(|v| q.nets[v.0].kind == b'G' && site_of(b, v.1) == *s);
            if closed && !part.iter().any(tied) { shut.extend(part) }
        }
    }
    shut.sort();
    shut.dedup();
    shut.iter().all(|&s| via_legal(q, b, (net + 1) as u16, site_p(b, s))).then_some(shut)
}

/// The via and the room it takes from the others, on every layer.
fn stand_via(q: &Input, b: &mut Board, net: usize, p: P2, c: usize) {
    let (id, g) = ((net + 1) as u16, b.g.clone());
    b.vias.push((net, p, c));
    if q.nets[net].kind != b'G' { b.stood.insert(site_of(b, p), net); b.wide = b.wide.max(hole_mm(q, net)) }
    let (a0, c0, a1, c1) = g.window([p[0], p[1], p[0], p[1]], q.vd + b.clmax + g.h);
    for y in c0..=c1 { for x in a0..=a1 {
        let m = y * g.nx + x;
        let d = far(g.xy(m), p);
        if d < q.vd + b.clmax + 0.5 * g.h { put(&mut b.via[m], id) }
        if d < q.vd / 2. + q.nets[net].gap + 0.5 * g.h { for l in 0..q.layers.len() { put(&mut b.blk[l][m], id) } }
    } }
}

/// Where branches meet at a part, what arrives on one layer and leaves on another changes layer there: vias for that current.
fn junctions(q: &Input, b: &mut Board, j: &mut Job) {
    let (id, per_via, g) = ((j.net + 1) as u16, via_amps(q.vh, q.plate, q.rise), b.g.clone());
    for ti in (0..j.terms.len()).filter(|&ti| j.terms[ti].thru) {
        let tm = &j.terms[ti];
        let mut net = vec![0f32; q.layers.len()];
        for e in &j.edges {
            if e.b == ti { for (l, a) in e.into.iter().enumerate() { net[l] += a } }
            if e.a == ti { for (l, a) in e.out.iter().enumerate() { net[l] -= a } }
        }
        let mut on: Vec<usize> = pad_cells(q, &g, tm).into_iter().map(|x| x.0).collect();
        on.sort(); on.dedup();
        for &l in &on { net[l] -= tm.amps / on.len() as f32 }
        let change: f32 = net.iter().map(|a| a.max(0.)).sum();
        let times = j.edges.iter().filter(|e| e.a == ti || e.b == ti).map(|e| e.via_amps(q) / e.amps.max(1e-6)).fold(1f32, f32::max);
        let zone = zone_cells(q, b, id, tm);
        let have = b.vias.iter().filter(|v| v.0 == j.net && zone.binary_search(&v.2).is_ok()).count();
        let want = (1.4 * change * times / per_via).ceil() as usize;
        if want <= have || zone.is_empty() { continue }
        let (x0, y0, x1, y1) = zone.iter().fold((g.nx, g.ny, 0, 0), |w, &c| (w.0.min(c % g.nx), w.1.min(c / g.nx), w.2.max(c % g.nx), w.3.max(c / g.nx)));
        let sites: Vec<(P2, usize)> = via_sites(q, b, id, (x0, y0, x1 - x0 + 1, y1 - y0 + 1)).into_iter()
            .filter(|s| zone.binary_search(&s.1).is_ok() && b.own.iter().filter(|o| o[s.1] == id).count() >= 2).collect();
        let n = (want - have).min(sites.len());
        let parent = j.edges.iter().position(|e| e.b == ti);
        for i in 0..n { if put_via(q, b, j.net, sites[i * sites.len() / n].0, sites[i * sites.len() / n].1) { if let Some(ei) = parent { j.edges[ei].vias += 1 } } }
    }
}

/// Whether a via of the net may stand at `p`: clear of foreign copper on the outer layers, of holes, and of every other
/// supply's area on any layer.
fn via_legal(q: &Input, b: &Board, id: u16, p: P2) -> bool {
    let g = &b.g;
    let k = g.at(p);
    if far(g.xy(k), p) > g.h || (b.via[k] != FREE && b.via[k] != id) || (b.keep[k] != 0 && b.keep[k] != id) { return false }
    let gap = |o: u16| q.nets[id as usize - 1].gap.max(q.nets[o as usize - 1].gap);
    let (x0, y0, x1, y1) = g.window([p[0], p[1], p[0], p[1]], q.vd / 2. + b.clmax);
    for y in y0..=y1 { for x in x0..=x1 {
        let (m, d) = (y * g.nx + x, far(g.xy(y * g.nx + x), p));
        if b.own.iter().any(|o| o[m] != 0 && o[m] != id && d < q.vd / 2. + gap(o[m]) + 0.5 * g.h) { return false }
    } }
    true
}

/// The places in a window of cells (x0, y0, width, height) where a via of the net may stand, on the via grid.
fn via_sites(q: &Input, b: &Board, id: u16, win: (usize, usize, usize, usize)) -> Vec<(P2, usize)> {
    sites_in(b, win).into_iter().filter(|&(p, _)| via_legal(q, b, id, p)).collect()
}

/// The points of the via grid in a window of cells, each with its cell.
fn sites_in(b: &Board, (x0, y0, wx, wy): (usize, usize, usize, usize)) -> Vec<(P2, usize)> {
    let g = &b.g;
    let (px, py) = (g.o[0] + x0 as f32 * g.h, g.o[1] + y0 as f32 * g.h);
    let (i0, j0) = (((px - b.site_o[0]) / b.pitch).ceil() as i32, ((py - b.site_o[1]) / b.pitch).ceil() as i32);
    let (ni, nj) = (((wx - 1) as f32 * g.h / b.pitch) as i32, ((wy - 1) as f32 * g.h / b.pitch) as i32);
    let mut sites = vec![];
    for jj in j0..j0 + nj { for ii in i0..i0 + ni {
        let p = [b.site_o[0] + ii as f32 * b.pitch, b.site_o[1] + jj as f32 * b.pitch];
        let k = g.at(p);
        let (x, y) = (k % g.nx, k / g.nx);
        if x >= x0 && x < x0 + wx && y >= y0 && y < y0 + wy { sites.push((p, k)) }
    } }
    sites
}

/// The cells of a terminal on each layer its pads are on: where the current enters or leaves the copper.
fn pad_cells(q: &Input, g: &Grid, t: &Term) -> Vec<(usize, usize)> { near_cells(q, g, t, 0.) }

fn near_cells(q: &Input, g: &Grid, t: &Term, by: f32) -> Vec<(usize, usize)> {
    let mut v = vec![];
    for &p in &t.pads {
        let d = &q.pads[p];
        let (x0, y0, x1, y1) = g.window(d.bb, by);
        let mut cells: Vec<usize> = (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * g.nx + x)).filter(|&k| dist(&d.poly, g.xy(k)) <= by).collect();
        if cells.is_empty() { cells.push(g.at(d.c)) }
        for l in 0..q.layers.len() { if d.mask >> l & 1 == 1 { v.extend(cells.iter().map(|&k| (l, k))) } }
    }
    v
}

/// What blocks of k x k cells let through on each layer: a large branch is solved on blocks, so that its graph stays small.
/// `nx` and `ny` count the free cell crossings to the right and the lower block, no more than the half blocks beside the
/// crossing let pass.  With k = 1 a block is a cell.
struct Blocks { k: usize, x0: usize, y0: usize, wx: usize, wy: usize, free: Vec<Vec<bool>>, cnt: Vec<Vec<u16>>, nx: Vec<Vec<u16>>, ny: Vec<Vec<u16>> }

impl Blocks {
    fn block(&self, g: &Grid, c: usize) -> Option<usize> {
        let (x, y, k) = (c % g.nx, c / g.nx, self.k);
        (x >= self.x0 && y >= self.y0 && (x - self.x0) / k < self.wx && (y - self.y0) / k < self.wy).then(|| (y - self.y0) / k * self.wx + (x - self.x0) / k)
    }
    fn mid(&self, g: &Grid, i: usize) -> usize { (self.y0 + i / self.wx * self.k + self.k / 2).min(g.ny - 1) * g.nx + (self.x0 + i % self.wx * self.k + self.k / 2).min(g.nx - 1) }
}

/// What one flow of a branch found: the blocks that carry it, layer by layer, and its vias.
struct Found { m: Blocks, used: Vec<bool>, vias: Vec<(P2, usize)>, layers: Vec<usize>, full: bool, part: f32, wide: bool }

impl Found {
    /// The cells its blocks span, and how many.
    /// All the cells it looked at, and how many.
    fn all(&self, g: &Grid) -> ((usize, usize, usize, usize), usize) {
        let m = &self.m;
        let (x1, y1) = ((m.x0 + m.wx * m.k - 1).min(g.nx - 1), (m.y0 + m.wy * m.k - 1).min(g.ny - 1));
        ((m.x0, m.y0, x1, y1), (x1 - m.x0 + 1) * (y1 - m.y0 + 1))
    }
    fn span(&self, g: &Grid) -> ((usize, usize, usize, usize), usize) {
        let (m, wn) = (&self.m, self.m.wx * self.m.wy);
        let on: Vec<usize> = (0..wn).filter(|&i| (0..self.layers.len()).any(|li| self.used[li * wn + i])).collect();
        if on.is_empty() { return ((m.x0, m.y0, m.x0, m.y0), 1) }
        let w = on.iter().fold((m.wx, m.wy, 0, 0), |w, &i| (w.0.min(i % m.wx), w.1.min(i / m.wx), w.2.max(i % m.wx), w.3.max(i / m.wx)));
        let cells = (m.x0 + w.0 * m.k, m.y0 + w.1 * m.k, (m.x0 + (w.2 + 1) * m.k - 1).min(g.nx - 1), (m.y0 + (w.3 + 1) * m.k - 1).min(g.ny - 1));
        (cells, (w.2 - w.0 + 1) * (w.3 - w.1 + 1) * m.k * m.k)
    }
}

fn blocks(g: &Grid, (fx0, fy0, fx1, fy1): (usize, usize, usize, usize), layers: usize, nodes: usize, usable: &dyn Fn(usize, usize) -> bool) -> Blocks {
    let mut k = 1;
    while (fx1 - fx0 + 1) * (fy1 - fy0 + 1) * layers / (k * k) > nodes { k *= 2 }
    let (x0, y0) = (fx0 / k * k, fy0 / k * k);
    let (wx, wy) = ((fx1 - x0) / k + 1, (fy1 - y0) / k + 1);
    let (w, wn, half) = (wx * k, wx * wy, k / 2);
    let mut m = Blocks { k, x0, y0, wx, wy, free: vec![], cnt: vec![], nx: vec![], ny: vec![] };
    for li in 0..layers {
        let free: Vec<bool> = (0..w * wy * k).map(|i| { let (x, y) = (x0 + i % w, y0 + i / w); x < g.nx && y < g.ny && usable(li, y * g.nx + x) }).collect();
        let at = |c: usize, x: usize, y: usize| free[(c / wx * k + y) * w + c % wx * k + x];
        let col = |c: usize, x: usize| (0..k).filter(|&y| at(c, x, y)).count() as u16;
        let row = |c: usize, y: usize| (0..k).filter(|&x| at(c, x, y)).count() as u16;
        let least = |c: usize, r: std::ops::Range<usize>, f: &dyn Fn(usize, usize) -> u16| r.map(|i| f(c, i)).min().unwrap_or(u16::MAX);
        let (mut nx, mut ny) = (vec![0u16; wn], vec![0u16; wn]);
        for c in 0..wn {
            if c % wx + 1 < wx {
                let cross = (0..k).filter(|&y| at(c, k - 1, y) && at(c + 1, 0, y)).count() as u16;
                nx[c] = cross.min(least(c, k - half..k, &col)).min(least(c + 1, 0..half, &col));
            }
            if c / wx + 1 < wy {
                let cross = (0..k).filter(|&x| at(c, x, k - 1) && at(c + wx, x, 0)).count() as u16;
                ny[c] = cross.min(least(c, k - half..k, &row)).min(least(c + wx, 0..half, &row));
            }
        }
        m.cnt.push((0..wn).map(|c| (0..k).map(|x| col(c, x)).sum()).collect());
        m.free.push(free); m.nx.push(nx); m.ny.push(ny);
    }
    m
}

/// Step 4, one branch.  The free copper of the layers a supply may use is a graph; the branch asks for a flow of its whole
/// current from one terminal to the other.  A cell of a layer carries the share of the current that its width is of the
/// width the current needs on that layer, a via what its barrel carries.  Layers open in this order until the flow is
/// there: one supply plane, all of them, the outer layers, the ground plane that may give area.  Cells that carry flow
/// become the supply's copper and the vias that carry flow are placed; the narrowest cut is kept when the flow falls short.
/// A large branch is solved twice: roughly on large blocks, which costs little even when every layer has to be tried,
/// then finely where the rough flow went.
fn solve_edge(q: &Input, b: &mut Board, net: usize, terms: &[Term], e: &mut Edge, ei: usize, whole: bool) {
    let first = e.clone();
    if solve_once(q, b, net, terms, e, ei, whole) { return }
    // the plane that gives would be left with ground that hangs on nothing: the branch is solved without it, so that what
    // it is said to reach is what the other layers carry
    let roles = b.role.clone();
    b.role.iter_mut().filter(|r| **r == b'R').for_each(|r| *r = b'G');
    *e = first;
    solve_once(q, b, net, terms, e, ei, whole);
    b.role = roles;
}

fn solve_once(q: &Input, b: &mut Board, net: usize, terms: &[Term], e: &mut Edge, ei: usize, whole: bool) -> bool {
    let rough = flow_edge(q, b, net, terms, e, whole, ROUGH, None, 1.15);
    if rough.m.k == 1 { return settle(q, b, net, terms, e, ei, &rough) }
    let fine = flow_edge(q, b, net, terms, e, whole, NODES, Some(&rough), 1.);
    if fine.full || !rough.full { return settle(q, b, net, terms, e, ei, &fine) }
    // blocks let more through than the cells in them: the rough flow is asked for as much more as the fine one fell short
    let first = e.clone();
    // the rough way was too narrow in the fine: a small branch is solved again in all of its window, a large one with a wider rough way
    let mut rough = rough;
    if rough.all(&b.g).1 * rough.layers.len() <= 4 * NODES * FINE * FINE { rough.wide = true }
    else { rough = flow_edge(q, b, net, terms, e, whole, ROUGH, None, (1.4 / fine.part.max(0.1)).min(2.5)) }
    let again = flow_edge(q, b, net, terms, e, whole, NODES, Some(&rough), 1.);
    if again.part > fine.part { return settle(q, b, net, terms, e, ei, &again) }
    *e = first;
    settle(q, b, net, terms, e, ei, &fine)
}

fn flow_edge(q: &Input, b: &Board, net: usize, terms: &[Term], e: &mut Edge, whole: bool, nodes: usize, hint: Option<&Found>, ask: f32) -> Found {
    let id = (net + 1) as u16;
    (e.blockers, e.at_edge) = (vec![], false);
    let t_edge = Instant::now();
    let g = b.g.clone();
    let last = q.layers.len() - 1;
    let (ta, tb) = (&terms[e.a], &terms[e.b]);
    let ends: Vec<&Pad> = ta.pads.iter().chain(&tb.pads).map(|&p| &q.pads[p]).collect();
    let bbx = ends.iter().fold([1e9f32, 1e9, -1e9, -1e9], |m, d| [m[0].min(d.bb[0]), m[1].min(d.bb[1]), m[2].max(d.bb[2]), m[3].max(d.bb[3])]);
    let cand: Vec<usize> = (0..=last).filter(|&l| matches!(b.role[l], b'P' | b'O' | b'R')).collect();
    let lc = cand.len();
    let per_via = via_amps(q.vh, q.plate, q.rise);
    let usable = |l: usize, k: usize| free_for(b, id, l, k);
    // the fine flow gets the cells the rough one used, and blocks as small as that many cells allow
    let wide = hint.map_or(false, |h| h.wide);
    let (window, nodes) = match hint { Some(h) => { let (w, cells) = if wide { h.all(&g) } else { h.span(&g) }; (w, nodes.max((cells * lc / (FINE * FINE)).min(8 * nodes))) } None => (g.window(bbx, if whole { 1e6 } else { (e.need + 5.).max(8.) }), nodes) };
    let m = blocks(&g, window, lc, nodes, &|li, k| usable(cand[li], k));
    let (k, x0, y0, wx, wy) = (m.k, m.x0, m.y0, m.wx, m.wy);
    let wn = wx * wy;
    let mid = |i: usize| g.xy(m.mid(&g, i));
    let block = |c: usize| m.block(&g, c);
    let last_run = hint.is_some() || k == 1;
    let hinted = |li: usize, i: usize| hint.map_or(false, |h| h.m.block(&g, m.mid(&g, i)).map_or(false, |r| h.used[li * h.m.wx * h.m.wy + r]));
    // the outer layers are open from the start where the current has to get from a pad to its vias
    let reach = fan_reach(e.via_amps(q), per_via) + 0.5 * k as f32 * g.h;
    let near: Vec<bool> = (0..wn).map(|i| { let p = mid(i); ends.iter().any(|d| p[0] > d.bb[0] - reach && p[0] < d.bb[2] + reach && p[1] > d.bb[1] - reach && p[1] < d.bb[3] + reach && dist(&d.poly, p) < reach) }).collect();
    // ground another supply, not laid yet, would take is opened after the ground nobody asks for
    let wished = |li: usize, i: usize| !b.wish.is_empty() && b.wish[cand[li]][m.mid(&g, i)] & !b.laid != 0;
    let planes: Vec<usize> = (0..lc).filter(|&li| b.role[cand[li]] == b'P').collect();
    let room = |li: usize| m.cnt[li].iter().map(|&c| c as usize).sum::<usize>();
    let single = planes.len() > 1 && planes.iter().all(|&li| e.wide(q.layers[cand[li]].oz, true, q.rise) <= SINGLE_MM);
    let best = planes.iter().copied().max_by_key(|&li| (room(li), std::cmp::Reverse(li)));
    let via_cap = ((UNIT as f32 * per_via / e.via_amps(q)).round() as i64).clamp(1, BIG as i64);
    // the via places of a block are one column of nodes, one per layer, joined by as many barrels as the block has places
    let sites = via_sites(q, b, id, (x0, y0, (wx * k).min(g.nx - x0), (wy * k).min(g.ny - y0)));
    let mut cols: Vec<(usize, Vec<usize>)> = vec![];
    let mut col_of = vec![NONE; wn];
    for (si, &(_, c)) in sites.iter().enumerate() {
        let Some(i) = block(c) else { continue };
        if col_of[i] == NONE { col_of[i] = cols.len() as u32; cols.push((i, vec![])) }
        cols[col_of[i] as usize].1.push(si);
    }
    let (base, nc) = (lc * wn, cols.len());
    let (s, t) = (base + nc * lc, base + nc * lc + 1);
    let ends_of = |tm: &Term| -> Vec<usize> {
        let mut v: Vec<usize> = if tm.thru { zone_cells(q, b, id, tm).into_iter().filter_map(|c| block(c)).flat_map(|i| (0..lc).map(move |li| li * wn + i)).collect() }
            else { pad_cells(q, &g, tm).into_iter().filter_map(|(l, c)| Some(cand.iter().position(|&x| x == l)? * wn + block(c)?)).collect() };
        v.retain(|&n| m.cnt[n / wn][n % wn] > 0);
        v.sort(); v.dedup(); v
    };
    let (from, to) = (ends_of(ta), ends_of(tb));
    // on blocks a pad would pass current over the whole rim of its block: what leaves it is held to the rim of the pad itself
    let units: Vec<f32> = cand.iter().map(|&l| UNIT as f32 * g.h / e.wide(q.layers[l].oz, l != 0 && l != last, q.rise)).collect();
    let rim_of = |tm: &Term| -> Vec<i32> {
        let mut cells = pad_cells(q, &g, tm);
        cells.sort();
        let mut sum = vec![0f32; lc];
        for &(l, c) in &cells {
            let Some(li) = cand.iter().position(|&x| x == l) else { continue };
            let (x, y) = ((c % g.nx) as i32, (c / g.nx) as i32);
            for (dx, dy) in [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)] {
                let (u, v) = (x + dx, y + dy);
                if u < 0 || v < 0 || u >= g.nx as i32 || v >= g.ny as i32 { continue }
                let n = v as usize * g.nx + u as usize;
                if usable(l, n) && cells.binary_search(&(l, n)).is_err() { sum[li] += if dx == 0 || dy == 0 { AXIS } else { DIAG } }
            }
        }
        (0..lc).map(|li| if k == 1 || tm.thru { BIG } else { (sum[li] * units[li]).clamp(0., BIG as f32) as i32 }).collect()
    };
    let (rim_a, rim_b) = (rim_of(ta), rim_of(tb));
    let target = (UNIT as f32 * e.margin * if last_run { 1. } else { ask }) as i64;
    // the flow, then again with only as many vias as its current needs: a via goes through every layer and costs the others room
    let (mut keep, mut barrels, mut first) = (vec![true; nc], 0i64, 0i64);
    let mut by: Vec<(i64, usize)> = vec![];
    let mut hubs;
    let (f, sum) = loop {
        let mut f = Flow::new(t + 1 + 2 * lc);
        for (li, &l) in cand.iter().enumerate() {
            let unit = units[li];
            let cap = |n: u16, share: f32| (unit * share * n as f32).round().clamp(1., BIG as f32) as i32;
            let open = match b.role[l] { b'P' => (single && Some(li) != best) as u8, b'O' => 2, _ => 3 };
            for i in 0..wn { f.stage[li * wn + i] = if m.cnt[li][i] == 0 || hint.is_some() && !wide && !hinted(li, i) { 255 } else if hinted(li, i) || hint.is_none() && b.role[l] == b'O' && near[i] { 0 } else { 2 * (open + wide as u8) + wished(li, i) as u8 } }
            let shut: Vec<bool> = (0..wn).map(|i| f.stage[li * wn + i] == 255).collect();
            let (nx, ny) = (&m.nx[li], &m.ny[li]);
            for i in 0..wn {
                let (a, x, y) = (li * wn + i, i % wx, i / wx);
                if shut[i] { continue }
                if nx[i] > 0 && !shut[i + 1] { f.link(a, a + 1, cap(nx[i], AXIS)) }
                if ny[i] > 0 && !shut[i + wx] { f.link(a, a + wx, cap(ny[i], AXIS)) }
                if x + 1 < wx && y + 1 < wy && !shut[i + wx + 1] { let n = nx[i].min(ny[i]).min(nx[i + wx]).min(ny[i + 1]); if n > 0 { f.link(a, a + wx + 1, cap(n, DIAG)) } }
                if x > 0 && y + 1 < wy && !shut[i + wx - 1] { let n = nx[i - 1].min(ny[i]).min(nx[i + wx - 1]).min(ny[i - 1]); if n > 0 { f.link(a, a + wx - 1, cap(n, DIAG)) } }
            }
        }
        let mut bar = vec![0usize; nc + 1];
        for (ci, (i, places)) in cols.iter().enumerate() {
            bar[ci] = f.to.len();
            if !keep[ci] { continue }
            let (col, cap) = (base + ci * lc, (via_cap * places.len() as i64).min(BIG as i64) as i32);
            for li in 0..lc {
                if li + 1 < lc { f.link(col + li, col + li + 1, cap) }
                if m.cnt[li][*i] > 0 { f.link(col + li, li * wn + i, BIG) }
            }
        }
        bar[nc] = f.to.len();
        hubs = f.to.len();
        for li in 0..lc { f.arc(s, t + 1 + li, rim_a[li], 0); f.arc(t + 1 + lc + li, t, rim_b[li], 0) }
        for &n in &from { f.arc(t + 1 + n / wn, n, BIG, 0) }
        for &n in &to { f.arc(n, t + 1 + lc + n / wn, BIG, 0) }
        let mut sum = 0;
        for stage in 0..if wide { 10 } else if hint.is_some() { 1 } else { 8 } { f.cur = stage; sum += f.run(s, t, target - sum); if sum >= target { break } }
        let kept = keep.iter().filter(|&&x| x).count();
        let fresh = first == 0;
        if fresh && (!last_run || sum < target) { break (f, sum) }
        if fresh {
            first = sum.max(1);
            let through = |ci: usize| (bar[ci]..bar[ci + 1]).step_by(2).filter(|&a| f.to[a] as usize >= base && f.to[a ^ 1] as usize >= base).map(|a| f.through(a) as i64).max().unwrap_or(0);
            by = (0..nc).map(|ci| (through(ci), ci)).filter(|x| x.0 > 0).collect();
            by.sort_by_key(|&(fl, ci)| (std::cmp::Reverse(fl), ci));
            barrels = (1.4 * by.iter().map(|x| x.0).sum::<i64>() as f32) as i64 + 2 * via_cap;
        } else if sum >= first.min(target) || kept >= by.len() { break (f, sum) }
        else { barrels = barrels * 8 / 5 }
        keep.iter_mut().for_each(|x| *x = false);
        let mut have = 0;
        for &(_, ci) in &by { if have >= barrels { break } keep[ci] = true; have += via_cap * cols[ci].1.len() as i64 }
        if fresh && keep.iter().filter(|&&x| x).count() == by.len() { break (f, sum) }
    };
    // what carried flow
    let mut used = vec![false; base];
    let mut count = vec![0usize; nc];
    for a in (0..f.to.len()).step_by(2) {
        let (u, v) = (f.to[a ^ 1] as usize, f.to[a] as usize);
        if u > t || v > t { if f.cap[a ^ 1] > 0 { for n in [u, v] { if n < base { used[n] = true } } } continue }     // where the current enters and leaves
        if u >= s || v >= s || f.through(a) == 0 { continue }
        if u >= base && v >= base { let ci = (u - base) / lc; count[ci] = count[ci].max(((1.4 * f.through(a) as f32 / via_cap as f32).ceil() as usize).clamp(1, cols[ci].1.len())) }
        for n in [u, v] { if n < base { used[n] = true } }
        if u < base && v < base && u / wn == v / wn && (u % wx != v % wx) && (u % wn / wx != v % wn / wx) {     // across a corner: both blocks beside it carry
            let (lb, ui, vi) = (u / wn * wn, u % wn, v % wn);
            used[lb + vi / wx * wx + ui % wx] = true;
            used[lb + ui / wx * wx + vi % wx] = true;
        }
    }
    if sum > 0 { for (tm, at) in [(ta, &from), (tb, &to)] { if !tm.thru { for &n in at { used[n] = true } } } }       // the copper beside a pad is whole
    for _ in 0..2 {                   // blocks that copper nearly surrounds belong to it: the outline stays simple
        let old = used.clone();
        for li in 0..lc { for y in 1..wy.max(1) - 1 { for x in 1..wx.max(1) - 1 {
            let a = li * wn + y * wx + x;
            if old[a] || f.stage[a] > f.cur { continue }
            let n = [a - 1, a + 1, a - wx, a + wx, a - wx - 1, a - wx + 1, a + wx - 1, a + wx + 1].iter().filter(|&&m| old[m]).count();
            if n >= 5 { used[a] = true }
        } } }
    }
    e.got = (sum as f32 / UNIT as f32).min(e.margin) * e.need;
    (e.out, e.into) = (vec![0.; last + 1], vec![0.; last + 1]);
    for li in 0..lc { let part = e.amps / sum.max(1) as f32; e.out[cand[li]] = part * f.cap[hubs + 4 * li + 1] as f32; e.into[cand[li]] = part * f.cap[hubs + 4 * li + 3] as f32 }
    if env::var("SUPPLYPLAN_TRACE").is_ok() { eprintln!("  edge {}->{} {:.1} A blocks {wx}x{wy}x{lc} of {k} cells, via columns {nc}, phases {} stage {} got {:.1}/{:.1} {:?}", ta.part, tb.part, e.amps, f.phases, f.cur, e.got, e.need, t_edge.elapsed()) }
    if sum < UNIT { cut_of(q, b, &f, e, s, (&cand, &m)) }
    if !last_run {                    // the fine flow may also use the blocks beside the rough one
        let old = used.clone();
        for a in 0..base {
            let (x, y) = (a % wn % wx, a % wn / wx);
            used[a] = (y.max(1) - 1..=(y + 1).min(wy - 1)).any(|v| (x.max(1) - 1..=(x + 1).min(wx - 1)).any(|u| old[a / wn * wn + v * wx + u]));
        }
    }
    let mut vias = vec![];
    for (ci, (_, places)) in cols.iter().enumerate() { for n in 0..count[ci] { vias.push(sites[places[n * places.len() / count[ci]]]) } }
    Found { m, used, vias, layers: cand, full: sum >= target, part: sum as f32 / (UNIT as f32 * e.margin), wide: false }
}

/// A solved branch goes on the board.  Ground it cuts off on the plane that gives area is mended (`mend`); where that cannot
/// be done nothing of the branch stays and the answer is false.
fn settle(q: &Input, b: &mut Board, net: usize, terms: &[Term], e: &mut Edge, ei: usize, fd: &Found) -> bool {
    let wn = fd.m.wx * fd.m.wy;
    let gives = (0..fd.layers.len()).find(|&li| b.role[fd.layers[li]] == b'R' && fd.used[li * wn..(li + 1) * wn].iter().any(|&u| u));
    let Some(r) = gives.map(|li| fd.layers[li]) else { claim(q, b, net, terms, e, ei, fd); return true };
    let old = b.clone();
    let mut was = vec![false; b.g.n];
    for &c in loose(q, b, r).iter().flatten() { was[c] = true }
    claim(q, b, net, terms, e, ei, fd);
    if mend(q, b, net, r, ei, &was) { return true }
    if std::env::var("SUPPLYPLAN_TRACE").is_ok() {
        let sizes: Vec<String> = loose(q, b, r).iter().filter(|p| !was[p[0]]).map(|p| format!("{:.2} mm2 at {:.1},{:.1}", p.len() as f32 * b.g.h * b.g.h, b.g.xy(p[0])[0], b.g.xy(p[0])[1])).collect();
        eprintln!("ground cut by {}: {}", q.nets[net].name, sizes.join("; "));
    }
    *b = old;
    false
}

/// Ground the branch has cut off on plane `l` and that hangs on nothing.  A piece smaller than the branch's own copper there
/// is given up: the supply takes it, and what it may not take is joined to the ground by a via.  A piece as large as the
/// branch is the plane cut in two: no remedy.  `was`: the cells that hung on nothing before the branch came.
/// False when a piece is left: the branch then stays off this plane.
fn mend(q: &Input, b: &mut Board, net: usize, l: usize, ei: usize, was: &[bool]) -> bool {
    let cut = |b: &Board| -> Vec<Vec<usize>> { loose(q, b, l).into_iter().filter(|p| !was[p[0]]).collect() };
    let id = (net + 1) as u16;
    let branch = (0..b.g.n).filter(|&k| b.own[l][k] == id && b.eid[l][k] == ei as u16).count();
    for part in cut(b) {
        if part.len() >= branch { return false }
        give(q, b, id, l, ei, &part);
    }
    let left = cut(b);
    left.iter().all(|part| stitch(q, b, l, part)) && (left.is_empty() || cut(b).is_empty())
}

/// A piece of ground and the strip between it and the copper around it become the supply's, where the supply may stand.
fn give(q: &Input, b: &mut Board, id: u16, l: usize, ei: usize, part: &[usize]) {
    let g = b.g.clone();
    let (rc, mut cells) = (fill_cells(q, &g, id as usize - 1), part.to_vec());
    for &k in part { near(&g, k, rc, |m| if stands_ground(q, b, l, m) { cells.push(m) }) }
    // a place kept for a via to come is no copper yet: the area covers it, and the via cuts its own room when it comes
    let may = |b: &Board, c: usize| b.own[l][c] == 0 && b.firm[l][c] == FREE && (b.keep[c] == 0 || b.keep[c] == id) && b.take[c];
    for c in cells { if may(b, c) { b.own[l][c] = id; b.eid[l][c] = ei as u16 } }
}

/// A ground via in a piece of ground on plane `l`, where one may stand: clear of every supply's copper and of every other
/// net on all layers, nearest the middle of the piece.
fn stitch(q: &Input, b: &mut Board, l: usize, part: &[usize]) -> bool {
    let (g, net) = (b.g.clone(), ground_net(q, l));
    let Some(net) = net else { return false };
    let id = (net + 1) as u16;
    let (xs, ys) = (part.iter().map(|&k| k % g.nx), part.iter().map(|&k| k / g.nx));
    let (x0, x1, y0, y1) = (xs.clone().min().unwrap(), xs.max().unwrap(), ys.clone().min().unwrap(), ys.max().unwrap());
    let mid = [g.o[0] + (x0 + x1) as f32 * g.h / 2., g.o[1] + (y0 + y1) as f32 * g.h / 2.];
    let mut inside = vec![false; g.n];
    for &k in part { inside[k] = true }
    let mut sites: Vec<(P2, usize)> = sites_in(b, (x0, y0, x1 - x0 + 1, y1 - y0 + 1)).into_iter()
        .filter(|&(p, k)| inside[k] && b.via[k] == FREE && b.keep[k] == 0 && via_legal(q, b, id, p)).collect();
    sites.sort_by(|a, c| far(a.0, mid).total_cmp(&far(c.0, mid)).then(a.1.cmp(&c.1)));
    let Some(&(p, k)) = sites.first() else { return false };
    stand_via(q, b, net, p, k);
    true
}

/// The ground net of plane `l`: the one the board file has there, else the one named for the planes without an area.
fn ground_net(q: &Input, l: usize) -> Option<usize> {
    q.plane_net.iter().find(|p| p.0 == l && q.nets[p.1].kind == b'G').map(|p| p.1).or(q.ground)
}

/// The copper and the vias of a solved branch go on the board.
fn claim(q: &Input, b: &mut Board, net: usize, terms: &[Term], e: &mut Edge, ei: usize, fd: &Found) {
    let (id, g, m) = ((net + 1) as u16, b.g.clone(), &fd.m);
    let (k, wn) = (m.k, m.wx * m.wy);
    for a in (0..fd.used.len()).filter(|&a| fd.used[a]) {
        let (li, i) = (a / wn, a % wn);
        let (l, ox, oy) = (fd.layers[li], i % m.wx * k, i / m.wx * k);
        for y in 0..k { for x in 0..k {
            if !m.free[li][(oy + y) * m.wx * k + ox + x] { continue }
            let c = (m.y0 + oy + y) * g.nx + m.x0 + ox + x;
            b.own[l][c] = id;
            if b.eid[l][c] == u16::MAX { b.eid[l][c] = ei as u16 }
        } }
        e.layers |= 1 << l;
    }
    for tm in [&terms[e.a], &terms[e.b]].into_iter().filter(|t| t.thru) {       // where branches meet the copper is whole
        for c in zone_cells(q, b, id, tm) { for l in (0..q.layers.len()).filter(|&l| e.layers >> l & 1 == 1) {
            if free_for(b, id, l, c) { b.own[l][c] = id; if b.eid[l][c] == u16::MAX { b.eid[l][c] = ei as u16 } }
        } }
    }
    for &(p, c) in &fd.vias { if put_via(q, b, net, p, c) { e.vias += 1 } }
}

/// The narrowest cut of a branch that fell short: where it lies, which parts stand in it, and whether the board edge does.
fn cut_of(q: &Input, b: &Board, f: &Flow, e: &mut Edge, s: usize, (cand, m): (&[usize], &Blocks)) {
    let g = &b.g;
    let side = f.reach(s);
    let wn = m.wx * m.wy;
    let base = cand.len() * wn;
    let cell = |a: usize| (cand[a / wn], (m.y0 + a % wn / m.wx * m.k + m.k / 2).min(g.ny - 1) * g.nx + (m.x0 + a % wn % m.wx * m.k + m.k / 2).min(g.nx - 1));
    let (mut sum, mut count, mut by) = ([0f32; 2], 0f32, vec![0usize; q.layers.len()]);
    let mut parts: Vec<usize> = vec![];
    for a in 0..f.to.len() {
        let (u, v) = (f.to[a ^ 1] as usize, f.to[a] as usize);
        if u >= base || v >= base || !side[u] || side[v] { continue }
        let (l, k) = cell(u);
        let p = g.xy(k);
        sum = [sum[0] + p[0], sum[1] + p[1]]; count += 1.; by[l] += 1;
        let (a0, c0, a1, c1) = g.window([p[0], p[1], p[0], p[1]], 1.5 + 0.5 * m.k as f32 * g.h);
        for y in c0..=c1 { for x in a0..=a1 {
            let c = y * g.nx + x;
            if b.edge_d[c] < q.edge + g.h { e.at_edge = true }
            let w = b.who[l][c];
            if w != NONE && q.pads[w as usize].net != usize::MAX && b.blk[l][c] != FREE && !parts.contains(&(w as usize)) { parts.push(w as usize) }
        } }
    }
    if count > 0. { e.cut = [sum[0] / count, sum[1] / count]; e.cut_layer = (0..by.len()).max_by_key(|&l| by[l]).unwrap_or(0) }
    e.blockers = parts;
}

/// A supply's finished copper on blocks: what the checks of the whole supply work on.
struct Mesh { m: Blocks, ls: Vec<usize>, nv: Vec<u32>, cols: Vec<usize>, amps: Vec<f32>, peak: Vec<f32> }

fn mesh(q: &Input, b: &Board, j: &Job, nodes: usize) -> Option<Mesh> {
    let (g, id) = (&b.g, (j.net + 1) as u16);
    let ls: Vec<usize> = (0..q.layers.len()).filter(|&l| b.own[l].iter().any(|&o| o == id)).collect();
    if ls.is_empty() { return None }
    let mut win = (g.nx, g.ny, 0, 0);
    for &l in &ls { for c in (0..g.n).filter(|&c| b.own[l][c] == id) { win = (win.0.min(c % g.nx), win.1.min(c / g.nx), win.2.max(c % g.nx), win.3.max(c / g.nx)) } }
    let m = blocks(g, win, ls.len(), nodes, &|li, c| b.own[ls[li]][c] == id);
    let (wx, wn, k) = (m.wx, m.wx * m.wy, m.k);
    let (amps, peak) = (0..ls.len() * wn).map(|n| {          // the current and peak a block was laid for: the largest among its branches
        let (l, i, mut most) = (ls[n / wn], n % wn, (0f32, 0f32));
        for y in 0..k { for x in 0..k {
            let (cx, cy) = (m.x0 + i % wx * k + x, m.y0 + i / wx * k + y);
            if cx >= g.nx || cy >= g.ny || b.own[l][cy * g.nx + cx] != id { continue }
            let (a, p) = j.edges.get(b.eid[l][cy * g.nx + cx] as usize).map_or((j.total, j.peak.0), |e| (e.amps, e.peak.0));
            most = (most.0.max(a), most.1.max(p));
        } }
        most
    }).unzip();
    let mut nv = vec![0u32; wn];
    for v in b.vias.iter().filter(|v| v.0 == j.net) { if let Some(i) = m.block(g, v.2) { nv[i] += 1 } }
    let cols = (0..wn).filter(|&i| nv[i] > 0).collect();
    Some(Mesh { m, ls, nv, cols, amps, peak })
}

impl Mesh {
    /// Neighbouring blocks of a layer, the cells of copper that cross between them, and whether they meet at a corner.
    fn links(&self) -> Vec<(usize, usize, u16, bool)> {
        let (m, mut v) = (&self.m, vec![]);
        let (wx, wn) = (m.wx, m.wx * m.wy);
        for li in 0..self.ls.len() { for i in 0..wn {
            let (a, x, y, nx, ny) = (li * wn + i, i % wx, i / wx, &m.nx[li], &m.ny[li]);
            if nx[i] > 0 { v.push((a, a + 1, nx[i], false)) }
            if ny[i] > 0 { v.push((a, a + wx, ny[i], false)) }
            if x + 1 < wx && y + 1 < m.wy { let n = nx[i].min(ny[i]).min(nx[i + wx]).min(ny[i + 1]); if n > 0 { v.push((a, a + wx + 1, n, true)) } }
            if x > 0 && y + 1 < m.wy { let n = nx[i - 1].min(ny[i]).min(nx[i + wx - 1]).min(ny[i - 1]); if n > 0 { v.push((a, a + wx - 1, n, true)) } }
        } }
        v
    }
    /// The blocks that hold copper at these cells of these layers.
    fn nodes(&self, g: &Grid, cells: Vec<(usize, usize)>) -> Vec<usize> {
        let wn = self.m.wx * self.m.wy;
        let mut at: Vec<usize> = cells.into_iter().filter_map(|(l, c)| Some(self.ls.iter().position(|&x| x == l)? * wn + self.m.block(g, c)?)).filter(|&n| self.m.cnt[n / wn][n % wn] > 0).collect();
        at.sort(); at.dedup(); at
    }
}

/// The whole supply at once on the copper it got: every load draws its current from the sources at the same time, each cell
/// carrying what the branch it was laid for allows.  The pads of one part on the supply are one node: what goes on to the next
/// part passes through the part's own metal.  -> amperes that arrive, and what each load misses.
fn carry(q: &Input, b: &Board, j: &Job) -> (f32, Vec<(usize, f32)>) {
    let g = &b.g;
    let Some(ms) = mesh(q, b, j, NODES) else { return (0., j.terms.iter().enumerate().filter(|t| !t.1.src).map(|(i, t)| (i, t.amps)).collect()) };
    let (lc, wn, last) = (ms.ls.len(), ms.m.wx * ms.m.wy, q.layers.len() - 1);
    let unit: Vec<f32> = (0..lc * wn).map(|n| { let (l, a) = (ms.ls[n / wn], ms.amps[n]); if a == 0. { 0. } else { AMP * a * g.h / need_mm(a, (ms.peak[n], j.peak.1), q.layers[l].oz, l != 0 && l != last, q.rise) } }).collect();
    let loads: Vec<usize> = (0..j.terms.len()).filter(|&i| !j.terms[i].src).collect();
    let (vb, lb) = (lc * wn, lc * wn + ms.cols.len() * lc);
    let (s, t) = (lb + loads.len(), lb + loads.len() + 1);
    let mut f = Flow::new(t + 1);
    for (a, o, n, diag) in ms.links() { f.link(a, o, (unit[a].min(unit[o]) * if diag { DIAG } else { AXIS } * n as f32).round().clamp(1., BIG as f32) as i32) }
    let via_cap = AMP * via_amps(q.vh, q.plate, q.rise);
    for (ci, &i) in ms.cols.iter().enumerate() {
        let on: Vec<usize> = (0..lc).filter(|&li| ms.m.cnt[li][i] > 0).collect();
        for w in on.windows(2) { f.link(vb + ci * lc + w[0], vb + ci * lc + w[1], (via_cap * ms.nv[i] as f32).min(BIG as f32) as i32) }
        for &li in &on { f.link(vb + ci * lc + li, li * wn + i, BIG) }
    }
    for (i, tm) in j.terms.iter().enumerate() {
        let at = ms.nodes(g, pad_cells(q, g, tm));
        match loads.iter().position(|&x| x == i) {
            None => for n in at { f.arc(s, n, BIG, 0) },
            Some(x) => { for n in at { f.link(n, lb + x, BIG) } f.arc(lb + x, t, (AMP * tm.amps).round() as i32, 0) }
        }
    }
    let want = (AMP * j.total).round() as i64;
    let got = f.run(s, t, want);
    if got < want && env::var("SUPPLYPLAN_TRACE").is_ok() {
        let on = f.reach(s);
        let (mut flat, mut barrels, mut at) = (vec![0f32; lc], 0f32, [0f32, 0., 0.]);
        for a in 0..f.to.len() {
            let (u, v) = (f.to[a ^ 1] as usize, f.to[a] as usize);
            if !on[u] || on[v] || u >= lb || v >= lb { continue }
            let amps = (f.cap[a] + f.cap[a ^ 1]) as f32 / 2. / AMP;
            if u < vb && v < vb { flat[u / wn] += amps; let p = g.xy(ms.m.mid(g, u % wn)); at = [at[0] + p[0] * amps, at[1] + p[1] * amps, at[2] + amps] } else if u >= vb && v >= vb { barrels += amps }
        }
        eprintln!("  carry cut: copper A per layer {:?} {flat:?}, barrels {barrels:.1} A, about {:.1},{:.1}", ms.ls, at[0] / at[2].max(1e-6), at[1] / at[2].max(1e-6));
    }
    let mut miss = vec![];
    let mut a = f.first[t];
    while a != NONE {             // the arcs into the sink: what is left in one is what its load does not get
        let back = a as usize ^ 1;
        let x = f.to[a as usize] as usize - lb;
        if f.cap[back] > (AMP * 0.01) as i32 { miss.push((loads[x], f.cap[back] as f32 / AMP)) }
        a = f.next[a as usize];
    }
    (got as f32 / AMP, miss)
}

// ------------------------------------------------------------------ the result as a resistor network
/// Step 6.  The supply's copper as resistors: a square of a layer between neighbouring cells, a barrel between the layers a
/// via joins.  The sources are held at 0 V, each load draws its current spread over its pads.  From the solved drops: the
/// drop at the worst load, the place where the current is densest against the density the rule gives the branch (outside
/// the terminals' own pads, which are solid metal), and the current of every via.  -> vias that carry more than a barrel may.
fn network(q: &Input, b: &Board, j: &mut Job) -> Vec<usize> {
    let (g, id, last) = (&b.g, (j.net + 1) as u16, q.layers.len() - 1);
    let Some(ms) = mesh(q, b, j, MESH) else { return vec![] };
    let (lc, wn, k) = (ms.ls.len(), ms.m.wx * ms.m.wy, ms.m.k);
    j.mm2 = b.own.iter().map(|o| o.iter().filter(|&&x| x == id).count()).sum::<usize>() as f32 * g.h * g.h;
    j.vias = b.vias.iter().filter(|v| v.0 == j.net).count();
    let thick = |li: usize| (q.layers[ms.ls[li]].oz * MM_OZ) as f64;
    let links: Vec<(usize, usize, u16, bool)> = ms.links().into_iter().filter(|l| !l.3).collect();
    let (mut ea, mut eb, mut eg): (Vec<u32>, Vec<u32>, Vec<f64>) = (vec![], vec![], vec![]);
    let mut join = |a: usize, c: usize, s: f64| { ea.push(a as u32); eb.push(c as u32); eg.push(s) };
    for &(a, c, n, _) in &links { join(a, c, thick(a / wn) / RHO * n as f64 / k as f64) }
    let (flat, vb) = (links.len(), lc * wn);
    let barrel = barrel_mm2(q.vh, q.plate) as f64 / RHO;
    for (ci, &i) in ms.cols.iter().enumerate() {
        let on: Vec<usize> = (0..lc).filter(|&li| ms.m.cnt[li][i] > 0).collect();
        let many = ms.nv[i] as f64 * barrel;
        for w in on.windows(2) { join(vb + ci * lc + w[0], vb + ci * lc + w[1], many / ((ms.ls[w[1]] - ms.ls[w[0]]) as f64 * (BOARD_MM / last.max(1) as f32) as f64)) }
        for &li in &on { join(vb + ci * lc + li, li * wn + i, many / 0.01) }
    }
    // a part's pads on the supply are one node (its own metal joins them): the sources at 0 V, a load draws at its node
    let hub = vb + ms.cols.len() * lc;
    let n = hub + j.terms.len();
    let (mut fixed, mut draw, mut solid) = (vec![false; n], vec![0f64; n], vec![false; n]);
    for (ti, tm) in j.terms.iter().enumerate() {
        for m in ms.nodes(g, pad_cells(q, g, tm)) { solid[m] = true; join(m, hub + ti, 1e3 * thick(0) / RHO) }
        if tm.src { fixed[hub + ti] = true } else { draw[hub + ti] = tm.amps as f64 }
    }
    // copper that no source reaches carries nothing: what would be drawn there is not carried
    let mut live = fixed.clone();
    loop {
        let mut grew = false;
        for i in (0..ea.len()).chain((0..ea.len()).rev()) { let (a, c) = (ea[i] as usize, eb[i] as usize); if live[a] != live[c] { live[a] = true; live[c] = true; grew = true } }
        if !grew { break }
    }
    let lost: f64 = (0..n).filter(|&m| !live[m]).map(|m| draw[m]).sum();
    for m in 0..n { if !live[m] { fixed[m] = true; draw[m] = 0. } }
    j.carried = j.carried.min(j.total - lost as f32);
    let v = conjugate(n, &ea, &eb, &eg, &fixed, &draw);
    j.drop_mv = (hub..n).map(|m| v[m]).fold(0., f64::max) as f32 * 1e3;
    // the densest place: the current of a link over the copper that crosses there, against what the rule allows
    (j.dense, j.dense_mm2) = (0., 0.);
    for (i, &(a, c, cross, _)) in links.iter().enumerate() {
        let (l, amps, peak) = (ms.ls[a / wn], ms.amps[a].max(ms.amps[c]), (ms.peak[a].max(ms.peak[c]), j.peak.1));
        if solid[a] && solid[c] || amps == 0. { continue }
        let allowed = amps as f64 / (need_mm(amps, peak, q.layers[l].oz, l != 0 && l != last, q.rise) as f64 * thick(a / wn));
        let ratio = ((eg[i] * (v[a] - v[c])).abs() / (cross as f64 * g.h as f64 * thick(a / wn)) / allowed) as f32;
        if ratio > 1. { j.dense_mm2 += cross as f32 * g.h * k as f32 * g.h }
        if ratio > j.dense {
            let (p, r) = (g.xy(ms.m.mid(g, a % wn)), g.xy(ms.m.mid(g, c % wn)));
            (j.dense, j.dense_at, j.dense_layer) = (ratio, [(p[0] + r[0]) / 2., (p[1] + r[1]) / 2.], l);
        }
    }
    let limit = via_limit(q, j) as f64;
    let mut over = vec![];
    j.via_max = 0.;
    for i in flat..ea.len() {
        let (a, c) = (ea[i] as usize, eb[i] as usize);
        if a < vb || c < vb || a >= hub || c >= hub { continue }
        let block = ms.cols[(a - vb) / lc];
        let amps = (eg[i] * (v[a] - v[c])).abs() / ms.nv[block] as f64;
        j.via_max = j.via_max.max(amps as f32);
        if amps > limit * 1.001 { over.extend(b.vias.iter().enumerate().filter(|w| w.1.0 == j.net && ms.m.block(g, w.1.2) == Some(block)).map(|w| w.0)) }
    }
    over.sort(); over.dedup();
    j.via_over = over.len();
    over
}

fn conjugate(n: usize, ea: &[u32], eb: &[u32], eg: &[f64], fixed: &[bool], draw: &[f64]) -> Vec<f64> {
    let mut diag = vec![1e-12f64; n];
    for i in 0..ea.len() { diag[ea[i] as usize] += eg[i]; diag[eb[i] as usize] += eg[i] }
    let times = |x: &[f64], y: &mut [f64]| {
        y.iter_mut().for_each(|v| *v = 0.);
        for i in 0..ea.len() { let (a, c) = (ea[i] as usize, eb[i] as usize); let f = eg[i] * (x[a] - x[c]); y[a] += f; y[c] -= f }
        for k in 0..n { if fixed[k] { y[k] = 0. } }
    };
    let dot = |a: &[f64], c: &[f64]| a.iter().zip(c).map(|(x, y)| x * y).sum::<f64>();
    let mut x = vec![0f64; n];
    let mut r: Vec<f64> = (0..n).map(|k| if fixed[k] { 0. } else { draw[k] }).collect();
    let mut z: Vec<f64> = (0..n).map(|k| r[k] / diag[k]).collect();
    let (mut p, mut ap) = (z.clone(), vec![0f64; n]);
    let (mut rz, stop) = (dot(&r, &z), dot(&r, &r) * 1e-12);
    for _ in 0..20000 {
        if dot(&r, &r) <= stop || rz == 0. { break }
        times(&p, &mut ap);
        let alpha = rz / dot(&p, &ap);
        for k in 0..n { x[k] += alpha * p[k]; r[k] -= alpha * ap[k]; z[k] = r[k] / diag[k] }
        let new = dot(&r, &z);
        for k in 0..n { p[k] = z[k] + new / rz * p[k] }
        rz = new;
    }
    x
}

/// Vias beside one that carries too much, wherever the supply has copper on two layers: they share its current.
fn more_vias(q: &Input, b: &mut Board, net: usize, over: &[usize]) -> usize {
    let id = (net + 1) as u16;
    let g = b.g.clone();
    let mut added = 0;
    for &v in over {
        let at = b.vias[v].1;
        for ring in 1..=3i32 {           // beside it, and further out only where nothing is free beside it
            let before = added;
            for dy in -ring..=ring { for dx in -ring..=ring {
                if dx.abs().max(dy.abs()) != ring { continue }
                let p = [at[0] + dx as f32 * b.pitch, at[1] + dy as f32 * b.pitch];
                if p[0] < g.o[0] || p[1] < g.o[1] || p[0] >= g.o[0] + g.nx as f32 * g.h || p[1] >= g.o[1] + g.ny as f32 * g.h { continue }
                let k = g.at(p);
                if !via_legal(q, b, id, p) || b.own.iter().filter(|o| o[k] == id).count() < 2 { continue }
                added += put_via(q, b, net, p, k) as usize;
            } }
            if added > before { break }
        }
    }
    added
}

// ------------------------------------------------------------------ all supplies together
/// Steps 4 to 6 for every supply in `order`.  A branch that is short in its own neighbourhood is tried on the whole board;
/// a supply whose loads together do not get their current asks for more on the branches that lead to the short ones.
fn attempt(q: &Input, base: &Board, jobs: &mut [Job], order: &[usize]) -> Board {
    let mut b = base.clone();
    for &ji in order {
        b.laid |= 1 << (ji as u64).min(63);
        let j = &mut jobs[ji];
        let mut edges = std::mem::take(&mut j.edges);
        for (ei, e) in edges.iter_mut().enumerate() {
            (e.got, e.layers, e.vias, e.blockers, e.at_edge) = (0., 0, 0, vec![], false);
            solve_edge(q, &mut b, j.net, &j.terms, e, ei, false);
            if e.got < 0.5 * e.need { solve_edge(q, &mut b, j.net, &j.terms, e, ei, true) }     // walled in: a way round on the whole board
        }
        j.edges = edges;
        for _ in 0..3 {
            junctions(q, &mut b, j);
            let t = Instant::now();
            let (got, miss) = carry(q, &b, j);
            if env::var("SUPPLYPLAN_TRACE").is_ok() { eprintln!("  carry {} {got:.1} A, {} loads short, {:?}", q.nets[j.net].name, miss.len(), t.elapsed()) }
            j.carried = got;
            if miss.is_empty() || j.edges.iter().any(|e| e.short()) { break }
            let mut edges = std::mem::take(&mut j.edges);
            for &(term, lack) in &miss {
                let mut at = term;      // every branch between the short load and the source
                while let Some(ei) = edges.iter().position(|e| e.b == at) {
                    let e = &mut edges[ei];
                    e.margin *= 1.15 + lack / e.amps;
                    solve_edge(q, &mut b, j.net, &j.terms, e, ei, false);
                    at = e.a;
                }
            }
            j.edges = edges;
        }
    }
    b
}

/// Step 6 for every supply: the copper as a resistor network; a via that carries too much gets neighbours.
fn check(q: &Input, b: &mut Board, jobs: &mut [Job]) {
    for j in jobs.iter_mut().filter(|j| j.edges.iter().any(|e| e.got > 0.)) {
        for _ in 0..VIA_ROUNDS {
            let t = Instant::now();
            let over = network(q, b, j);
            if env::var("SUPPLYPLAN_TRACE").is_ok() { eprintln!("  network {} {:?}", q.nets[j.net].name, t.elapsed()) }
            if over.is_empty() { break }
            let added = more_vias(q, b, j.net, &over);
            if env::var("SUPPLYPLAN_TRACE").is_ok() { eprintln!("  vias over {} at {:?}: {:.3} A, {added} added", over.len(), over.iter().map(|&v| b.vias[v].1).collect::<Vec<_>>(), j.via_max) }
            if added == 0 { break }
        }
    }
}

/// Copper of a supply that holds neither a pad nor a via of it carries nothing and joins nothing: it goes back to the board,
/// however small.  Left in the plan it is a loose piece of the net that the router has to reach.
fn strays(q: &Input, b: &mut Board, jobs: &[Job]) -> usize {
    let (g, mut gone) = (b.g.clone(), 0);
    for j in jobs { for l in 0..q.layers.len() {
        let id = (j.net + 1) as u16;
        let mut tied = vec![false; g.n];
        for v in b.vias.iter().filter(|v| v.0 == j.net) { near(&g, v.2, 1.5, |m| tied[m] = true) }
        for t in &j.terms { for (pl, k) in near_cells(q, &g, t, g.h) { if pl == l { tied[k] = true } } }
        let mut seen = vec![false; g.n];
        for k0 in 0..g.n {
            if seen[k0] || b.own[l][k0] != id { continue }
            let (mut part, mut at) = (vec![k0], 0);
            seen[k0] = true;
            while at < part.len() {
                let k = part[at];
                at += 1;
                let (x, y) = (k % g.nx, k / g.nx);
                for m in [(x > 0).then(|| k - 1), (x + 1 < g.nx).then(|| k + 1), (y > 0).then(|| k - g.nx), (y + 1 < g.ny).then(|| k + g.nx)].into_iter().flatten() {
                    if !seen[m] && b.own[l][m] == id { seen[m] = true; part.push(m) }
                }
            }
            if part.iter().any(|&c| tied[c]) { continue }
            gone += part.len();
            for c in part { (b.own[l][c], b.eid[l][c]) = (0, u16::MAX) }
        }
    } }
    gone
}

/// Outlines of the cells of one supply on one layer: the outer ring of every piece, corner to corner.
fn rings(g: &Grid, m: &dyn Fn(usize, usize) -> bool) -> Vec<Vec<P2>> {
    let on = |x: i64, y: i64| x >= 0 && y >= 0 && (x as usize) < g.nx && (y as usize) < g.ny && m(x as usize, y as usize);
    let mut edges: Vec<((i64, i64), (i64, i64))> = vec![];
    for y in 0..g.ny as i64 { for x in 0..g.nx as i64 {
        if !on(x, y) { continue }
        if !on(x, y - 1) { edges.push(((x, y), (x + 1, y))) }
        if !on(x + 1, y) { edges.push(((x + 1, y), (x + 1, y + 1))) }
        if !on(x, y + 1) { edges.push(((x + 1, y + 1), (x, y + 1))) }
        if !on(x - 1, y) { edges.push(((x, y + 1), (x, y))) }
    } }
    edges.sort();
    let mut done = vec![false; edges.len()];
    let mut out = vec![];
    for i in 0..edges.len() {
        if done[i] { continue }
        let (mut ring, mut at): (Vec<(i64, i64)>, usize) = (vec![], i);
        loop {
            done[at] = true;
            let (a, c) = edges[at];
            ring.push(a);
            let lo = edges.partition_point(|e| e.0 < c);
            let mut next = None;
            for k in lo..edges.len() {
                if edges[k].0 != c { break }
                if done[k] && k != i { continue }
                let (d, n) = ((c.0 - a.0, c.1 - a.1), (edges[k].1.0 - c.0, edges[k].1.1 - c.1));
                let left = d.0 * n.1 - d.1 * n.0;       // where two pieces touch at a corner each keeps to itself
                if next.map_or(true, |(_, best)| left > best) { next = Some((k, left)) }
            }
            match next { Some((k, _)) if k != i => at = k, _ => break }
        }
        let area: i64 = (0..ring.len()).map(|k| { let (a, c) = (ring[k], ring[(k + 1) % ring.len()]); a.0 * c.1 - c.0 * a.1 }).sum();
        if area <= 0 { continue }        // a hole: the fill cuts it
        let n = ring.len();
        let pts: Vec<P2> = (0..n).filter(|&k| { let (a, c, d) = (ring[(k + n - 1) % n], ring[k], ring[(k + 1) % n]); (c.0 - a.0) * (d.1 - c.1) != (c.1 - a.1) * (d.0 - c.0) })
            .map(|k| [g.o[0] + (ring[k].0 as f32 - 0.5) * g.h, g.o[1] + (ring[k].1 as f32 - 0.5) * g.h]).collect();
        if parea(&pts) >= 1. { out.push(pts) }
    }
    out
}

/// Step 7 for one branch that is short.  On the board with nothing but the supply's own parts the same flow says whether
/// any placement could carry the current.  It could: the far part comes nearer and the parts in the cut step aside, by the
/// width that is missing.  It could not: thicker copper, a larger board and a soldered bar, each with its numbers.
fn remedy(q: &Input, b: &Board, cell: f32, j: &Job, e: &Edge, out: &mut String) {
    let name = &q.nets[j.net].name;
    let (ta, tb) = (&j.terms[e.a], &j.terms[e.b]);
    let mut empty = statics(q, cell, Some(j.net));
    reserve(q, &mut empty, std::slice::from_ref(j), &[]);
    let e = &Edge { need: e.asked(), more: 1., ..e.clone() };      // every figure below is of the width the plan has to reach
    let mut best = e.clone();
    (best.got, best.margin) = (0., 1.);
    solve_edge(q, &mut empty, j.net, &j.terms, &mut best, 0, true);
    let lack = e.need - e.got;
    let (dx, dy, len) = (ta.c[0] - tb.c[0], ta.c[1] - tb.c[1], far(ta.c, tb.c));
    if !best.short() {
        let size = |t: &Term| { let bb = t.pads.iter().fold([1e9f32, 1e9, -1e9, -1e9], |m, &p| { let d = &q.pads[p]; [m[0].min(d.bb[0]), m[1].min(d.bb[1]), m[2].max(d.bb[2]), m[3].max(d.bb[3])] }); (bb[2] - bb[0]).hypot(bb[3] - bb[1]) / 2. };
        let limit = (size(ta) + size(tb) + 2.).max(len * e.got / e.need);
        if len > limit + 0.5 {
            let k = (len - limit) / len;
            let _ = writeln!(out, "MOVE ref={} dx={:.2} dy={:.2} toward={} limit={:.2} net={name} why=nearer_its_source", tb.part, dx * k, dy * k, ta.part, limit);
        }
        let mut seen: Vec<&str> = vec![];
        for &p in &e.blockers {
            let d = &q.pads[p];
            if seen.contains(&d.part.as_str()) || d.part.starts_with('@') || j.terms.iter().any(|t| t.part == d.part) { continue }
            seen.push(&d.part);
            let side = if (d.c[0] - tb.c[0]) * dy - (d.c[1] - tb.c[1]) * dx >= 0. { 1. } else { -1. };      // away from the line between the two
            let step = (lack / 2. + 1.).min(10.) / len.max(1e-3);
            let _ = writeln!(out, "MOVE ref={} dx={:.2} dy={:.2} toward=- limit={:.2} net={name} why=stands_in_the_cut", d.part, side * dy * step, -side * dx * step, lack);
            if seen.len() >= 12 { break }
        }
        let _ = b;
        return
    }
    // no placement carries it: what would, each a whole solution
    let lack = e.need - best.got;
    let weights = [1.5f32, 2., 3., 4., 6.];
    let scale = weights.iter().copied().find(|s| best.got * s >= e.need);
    let used: Vec<String> = (0..q.layers.len()).filter(|&l| best.layers >> l & 1 == 1).map(|l| format!("{}:{}oz", q.layers[l].name, q.layers[l].oz)).collect();
    match scale {
        Some(s) => { let _ = writeln!(out, "RESORT kind=copper net={name} from={} to={} need={:.2} best={:.2} factor={s} layers={} text=copper_{s}_times_as_thick_on_these_layers_reaches_{:.1}_mm", ta.part, tb.part, e.need, best.got, used.join(","), best.got * s); }
        None => { let _ = writeln!(out, "RESORT kind=copper net={name} from={} to={} need={:.2} best={:.2} factor=- layers={} text=not_reached_with_6_times_the_copper:_the_pads_are_the_limit", ta.part, tb.part, e.need, best.got, used.join(",")); }
    }
    if best.at_edge {
        let per_mm: f32 = (0..q.layers.len()).filter(|&l| best.layers >> l & 1 == 1).map(|l| e.need / e.wide(q.layers[l].oz, l != 0 && l != q.layers.len() - 1, q.rise)).sum();
        let _ = writeln!(out, "RESORT kind=board net={name} from={} to={} need={:.2} best={:.2} grow_mm={:.1} across={:.3},{:.3} text=outline_wider_across_the_branch_at_{:.1},{:.1}", ta.part, tb.part, e.need, best.got, lack / per_mm.max(1e-3), -dy / len.max(1e-3), dx / len.max(1e-3), best.cut[0], best.cut[1]);
    }
    let amps = e.amps * lack / e.need;
    let mm2 = bar_mm2(amps, q.rise);
    let thick = if mm2 > 10. { 2. } else { 1. };
    let wide = (mm2 / thick * 2.).ceil() / 2.;
    let _ = writeln!(out, "RESORT kind=bar net={name} from={} to={} need={:.2} best={:.2} amps={:.2} section_mm2={:.2} bar_mm={:.1}x{:.1}x{:.1} at={:.2},{:.2},{:.2},{:.2} land_mm={:.1}x{:.1} text=soldered_copper_bar_between_the_two_parts_for_the_current_the_board_cannot_carry",
        ta.part, tb.part, e.need, best.got, amps, mm2, len, wide, thick, ta.c[0], ta.c[1], tb.c[0], tb.c[1], wide + 1., 3.);
}

fn lack(j: &Job) -> f32 { if j.edges.is_empty() { 0. } else { j.edges.iter().map(|e| 1. - e.got / e.asked()).fold(1. - j.carried / j.total, f32::max).max(0.) } }

/// The small pads that get neither to a place for a via nor out on their own layer past the planned copper.
fn walled(q: &Input, b: &Board, skip: &[bool]) -> Vec<usize> {
    const OUT_MM: f32 = 3.;
    let (g, last) = (&b.g, q.layers.len() - 1);
    (0..q.pads.len()).filter(|&pi| {
        let d = &q.pads[pi];
        if d.net == usize::MAX || d.hole > 0. || skip[pi] || d.part.starts_with('@') || q.nets[d.net].pads.len() < 2 { return false }
        let l = if d.mask & 1 == 1 { 0 } else if d.mask >> last & 1 == 1 { last } else { return false };
        let id = (d.net + 1) as u16;
        let clear = |k: usize| {
            let (x, y) = (k % g.nx, k / g.nx);
            (b.firm[l][k] == FREE || b.firm[l][k] == id) && [(x, y), (x.saturating_sub(1), y), ((x + 1).min(g.nx - 1), y), (x, y.saturating_sub(1)), (x, (y + 1).min(g.ny - 1))].iter().all(|&(x, y)| { let o = b.own[l][y * g.nx + x]; o == 0 || o == id })
        };
        let mut todo: Vec<usize> = { let (x0, y0, x1, y1) = g.window(d.bb, 0.); (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * g.nx + x)).filter(|&k| inside(&d.poly, g.xy(k))).chain([g.at(d.c)]).collect() };
        // no hole fits in this cell beside the planned copper: measured at the places the holes stand on, as escapes() keeps them
        let planned = |k: usize| {
            let (c, need) = (g.xy(k), q.vd / 2. + q.gap + 0.5 * g.h - 1e-3);
            let (x0, y0, x1, y1) = g.window([c[0], c[1], c[0], c[1]], need + g.h);
            let near: Vec<P2> = (y0..=y1).flat_map(|y| (x0..=x1).map(move |x| y * g.nx + x)).filter(|&m| b.own.iter().any(|o| o[m] != 0 && o[m] != id)).map(|m| g.xy(m)).collect();
            if near.is_empty() { return false }
            let n = (0.5 * g.h / q.grid).ceil() as i32;
            let o = [((c[0] - b.site_o[0]) / q.grid).round(), ((c[1] - b.site_o[1]) / q.grid).round()];
            !(-n..=n).any(|v| (-n..=n).any(|u| {
                let p = [b.site_o[0] + (o[0] + u as f32) * q.grid, b.site_o[1] + (o[1] + v as f32) * q.grid];
                g.at(p) == k && near.iter().all(|&m| far(m, p) >= need)
            }))
        };
        let mut seen: std::collections::HashSet<usize> = todo.iter().copied().collect();
        let mut by_plan = false;
        while let Some(k) = todo.pop() {
            if far(g.xy(k), d.c) > OUT_MM + (d.bb[2] - d.bb[0]).max(d.bb[3] - d.bb[1]) / 2. { return false }
            if b.via[k] == FREE || b.via[k] == id { if planned(k) { by_plan = true } else { return false } }
            let (x, y) = (k % g.nx, k / g.nx);
            for (u, v) in [(x.wrapping_sub(1), y), (x + 1, y), (x, y.wrapping_sub(1)), (x, y + 1)] {
                if u >= g.nx || v >= g.ny { continue }
                let n = v * g.nx + u;
                if clear(n) { if seen.insert(n) { todo.push(n) } } else if b.own[l][n] != 0 { by_plan = true }
            }
        }
        by_plan
    }).collect()
}

/// The via places open beside the pads of terminal `ti`, and how many its current asks; None where its pads have holes of their own.
fn places(q: &Input, b: &Board, j: &Job, ti: usize) -> Option<(usize, usize)> {
    let tm = &j.terms[ti];
    if tm.pads.iter().any(|&p| q.pads[p].hole > 0.) { return None }
    let amps = j.edges.iter().filter(|e| e.a == ti || e.b == ti).map(|e| e.via_amps(q)).fold(0f32, f32::max);
    let open = via_sites(q, b, (j.net + 1) as u16, (0, 0, b.g.nx, b.g.ny));
    Some((open.iter().filter(|s| tm.pads.iter().any(|&p| dist(&q.pads[p].poly, s.0) < tm.reach)).count(), (amps / via_amps(q.vh, q.plate, q.rise)).ceil() as usize))
}

/// Why each short supply is short, one WHY row per branch: it is laid once more alone on `base`, the board the plan was made on.
/// `via`: too few places for vias beside its pads; `room`: alone it does not reach its width either, held at `at` by the board
/// edge or the parts of `by`; `taken`: alone it does; `carry`: every branch is wide enough, their joints are not.  `takers`: the
/// supplies that lie where it would go alone.  Then what the layers have to give (LAYERROOM) and what all supplies ask (ASKED).
fn reasons(q: &Input, base: &Board, board: &Board, jobs: &[Job], out: &mut String) {
    let short: Vec<usize> = (0..jobs.len()).filter(|&i| !jobs[i].terms.is_empty() && jobs[i].short()).collect();
    if short.is_empty() { return }
    let alone: Vec<(Board, Job)> = std::thread::scope(|s| {
        let runs: Vec<_> = short.iter().map(|&i| { let mut js: Vec<Job> = jobs.to_vec(); s.spawn(move || { let b = attempt(q, base, &mut js, &[i]); (b, js.swap_remove(i)) }) }).collect();
        runs.into_iter().map(|r| r.join().unwrap()).collect()
    });
    for (&i, (own, a)) in short.iter().zip(&alone) {
        let (j, id, name) = (&jobs[i], (jobs[i].net + 1) as u16, &q.nets[jobs[i].net].name);
        if !j.edges.iter().any(|e| e.short()) { let _ = writeln!(out, "WHY net={name} from=- to=- cause=carry got={:.2} need={:.2}", j.carried, j.total); }
        for (e, f) in j.edges.iter().zip(&a.edges).filter(|(e, _)| e.short()) {
            let mut on = vec![0usize; q.nets.len() + 1];       // cells of its own way that another supply has
            for (mine, theirs) in own.own.iter().zip(&board.own) { for (&m, &o) in mine.iter().zip(theirs) { if m == id && o != 0 && o != id { on[o as usize] += 1 } } }
            let mut takers: Vec<usize> = (0..q.nets.len()).filter(|&n| on[n + 1] > 0).collect();
            takers.sort_by_key(|&n| std::cmp::Reverse(on[n + 1]));
            let takers = if takers.is_empty() { "-".to_string() } else { takers.iter().take(6).map(|&n| q.nets[n].name.as_str()).collect::<Vec<_>>().join(",") };
            let head = format!("WHY net={name} from={} to={} got={:.2} alone={:.2} need={:.2} takers={takers}", j.terms[e.a].part, j.terms[e.b].part, e.got, f.got, e.asked());
            if f.short() {
                let few = [e.a, e.b].into_iter().filter_map(|t| places(q, base, a, t).filter(|v| v.0 < v.1).map(|v| (t, v))).min_by(|x, y| (x.1.0 * y.1.1).cmp(&(y.1.0 * x.1.1)));
                if let Some((t, (got, need))) = few { let _ = writeln!(out, "{head} cause=via part={} places={got} vias={need} within={:.1}", j.terms[t].part, j.terms[t].reach); }
                let mut by: Vec<&str> = f.blockers.iter().map(|&p| q.pads[p].part.as_str()).filter(|p| !p.starts_with('@')).collect();
                by.sort();
                by.dedup();
                by.truncate(6);
                if few.map_or(true, |(_, (got, need))| f.got / f.asked() < 0.9 * got as f32 / need as f32) { let _ = writeln!(out, "{head} cause=room at={:.2},{:.2},{} edge={} by={}", f.cut[0], f.cut[1], q.layers[f.cut_layer].name, f.at_edge as u8, if by.is_empty() { "-".to_string() } else { by.join(",") }); }
                continue
            }
            let _ = writeln!(out, "{head} cause=taken");
        }
    }
    let g = &base.g;
    for l in 0..q.layers.len() {
        let free = base.blk[l].iter().filter(|&&c| c != WALL).count() as f32 * g.h * g.h;
        let used = board.own[l].iter().filter(|&&o| o != 0).count() as f32 * g.h * g.h;
        let _ = writeln!(out, "LAYERROOM layer={} role={} free_mm2={free:.0} used_mm2={used:.0}", q.layers[l].name, base.role[l] as char);
    }
    let asked: f32 = jobs.iter().flat_map(|j| j.edges.iter().map(move |e| e.asked() * far(j.terms[e.a].c, j.terms[e.b].c))).sum();
    let _ = writeln!(out, "ASKED mm2={asked:.0} oz={}", plane_oz(q));
}

/// The ground each supply would take: its copper on `boards[i]`, as one bit per supply in every cell.
fn wishes(q: &Input, jobs: &[Job], boards: &[&Board]) -> Rc<Vec<Vec<u64>>> {
    let Some(b) = boards.first() else { return Rc::new(vec![]) };
    let mut w = vec![vec![0u64; b.g.n]; q.layers.len()];
    for (i, j) in jobs.iter().enumerate() {
        let (id, bit) = ((j.net + 1) as u16, 1 << (i as u64).min(63));
        for (w, own) in w.iter_mut().zip(&boards[i].own) { for (w, &o) in w.iter_mut().zip(own) { if o == id { *w |= bit } } }
    }
    Rc::new(w)
}

/// Lays the supplies: heaviest first; while one is short, in other orders, and the best board stays.
/// An order is worth trying only while it can change something: no order gives a supply more than it gets alone on the same
/// board, and after STILL turns in a row without gain, or when every order drawn was tried already, the search ends.
fn solve(q: &Input, base: &Board, jobs: &mut Vec<Job>, rounds: usize, turns: usize) -> Board {
    let t0 = Instant::now();
    let score = |jobs: &[Job]| ((1e3 * jobs.iter().map(lack).sum::<f32>()) as i64, jobs.iter().filter(|j| j.short()).count());
    let mut order: Vec<usize> = (0..jobs.len()).collect();
    let (alone, lacks): (Vec<Board>, Vec<f32>) = std::thread::scope(|s| {
        let runs: Vec<_> = (0..jobs.len()).map(|i| { let mut js: Vec<Job> = jobs.clone(); s.spawn(move || { let b = attempt(q, base, &mut js, &[i]); (b, lack(&js[i])) }) }).collect();
        runs.into_iter().map(|r| r.join().unwrap()).unzip()
    });
    let floor = (1e3 * lacks.iter().sum::<f32>()) as i64;
    let mut base = base.clone();
    base.wish = wishes(q, jobs, &alone.iter().collect::<Vec<_>>());
    let mut board = attempt(q, &base, jobs, &order);
    let mut best = (score(jobs), board.clone(), jobs.clone());
    println!("supplyplan: first order, {} short, {:.2} s", best.0.1, t0.elapsed().as_secs_f32());
    // Copper a supply asks for, width times way: one that goes everywhere finds a way round, one between two parts side by side does not
    let area: Vec<f32> = jobs.iter().map(|j| j.edges.iter().map(|e| { let (a, b) = (j.terms[e.a].c, j.terms[e.b].c); e.asked() * (a[0] - b[0]).hypot(a[1] - b[1]).max(1.) }).sum()).collect();
    let mut best_order: Vec<usize> = vec![];
    let mut first = vec![0f32; jobs.len()];     // a supply that fell short goes before those that took its room, and stays there
    for round in 0..rounds {
        if best.0.1 == 0 || best.0.0 <= floor { break }
        let mut next: Vec<usize> = (0..jobs.len()).collect();
        next.sort_by(|&a, &c| first[c].partial_cmp(&first[a]).unwrap().then(area[a].partial_cmp(&area[c]).unwrap()).then(a.cmp(&c)));
        if next == order { break }
        order = next;
        base.wish = wishes(q, jobs, &(0..jobs.len()).map(|i| if best.2[i].short() { &alone[i] } else { &best.1 }).collect::<Vec<_>>());
        board = attempt(q, &base, jobs, &order);
        let s = score(jobs);
        println!("supplyplan: order {} {:?}, {} short, lacking {:.2}, {:.2} s", round + 2, order, s.1, s.0 as f32 / 1e3, t0.elapsed().as_secs_f32());
        if s < best.0 { best = (s, board.clone(), jobs.clone()); best_order = order.clone() }
        for (i, j) in jobs.iter().enumerate() { first[i] += lack(j) }
    }
    // Then small changes of the best order, several at the same time: always the same ones, so the result does not depend on the computer
    let mut seed = 0x9e37_79b9_7f4a_7c15u64;
    let mut dice = |n: usize| { seed ^= seed << 13; seed ^= seed >> 7; seed ^= seed << 17; (seed % n as u64) as usize };
    let mut lead = if best_order.is_empty() { (0..jobs.len()).collect() } else { best_order };
    let (mut tried, mut still) = (std::collections::HashSet::new(), 0);
    for turn in 0..turns {
        if best.0.1 == 0 || jobs.len() < 3 { break }
        if best.0.0 <= floor { println!("supplyplan: no more orders tried: {} short, lacking {:.2}, and each of them lacks as much alone on the board", best.0.1, best.0.0 as f32 / 1e3); break }
        if still == STILL { println!("supplyplan: no more orders tried: {STILL} turns in a row gained nothing, {} short, lacking {:.2}", best.0.1, best.0.0 as f32 / 1e3); break }
        still += 1;
        let short: Vec<usize> = best.2.iter().enumerate().filter(|(_, j)| j.short()).map(|(i, _)| i).collect();
        let tries: Vec<Vec<usize>> = (0..TRIES).map(|_| {
            let mut o: Vec<usize> = lead.clone();
            for _ in 0..1 + dice(3) {
                let who = if dice(3) > 0 { short[dice(short.len())] } else { dice(o.len()) };
                o.retain(|&x| x != who);
                let at = dice(o.len() + 1);
                o.insert(at, who);
            }
            o
        }).filter(|o| tried.insert(o.clone())).collect();
        if tries.is_empty() { continue }
        base.wish = wishes(q, jobs, &(0..jobs.len()).map(|i| if best.2[i].short() { &alone[i] } else { &best.1 }).collect::<Vec<_>>());
        let base = &base;
        let done: Vec<((i64, usize), Board, Vec<Job>)> = std::thread::scope(|s| {
            let runs: Vec<_> = tries.iter().map(|o| { let mut js: Vec<Job> = jobs.clone(); s.spawn(move || { let b = attempt(q, base, &mut js, o); (score(&js), b, js) }) }).collect();
            runs.into_iter().map(|r| r.join().unwrap()).collect()
        });
        for (o, d) in tries.into_iter().zip(done) { if d.0 < best.0 { best = d; lead = o; still = 0 } }
        if still == 0 { tried.clear() }      // the wishes follow the best board: an order may give more now
        println!("supplyplan: turn {turn}, {} short, lacking {:.2}, {:.2} s", best.0.1, best.0.0 as f32 / 1e3, t0.elapsed().as_secs_f32());
    }
    *jobs = best.2;
    best.1
}

fn main() {
    let av: Vec<String> = env::args().collect();
    let opt = |k: &str, d: f32| av.iter().find_map(|a| a.strip_prefix(&format!("{k}=")).and_then(|v| v.parse().ok())).unwrap_or(d);
    let t0 = Instant::now();
    let q = load(&av[1]);
    let mut out = String::new();
    let heavy: Vec<usize> = (0..q.nets.len()).filter(|&i| q.nets[i].kind == b'P' && q.nets[i].amps.max(q.peaks.iter().filter(|p| p.0 == i).map(|p| p.1).fold(0., f32::max)) >= opt("heavy", HEAVY_A)).collect();
    let asked: std::collections::BTreeSet<usize> = heavy.iter().copied().chain(q.back.iter().filter(|k| k.2 > 0.).map(|k| k.0)).collect();
    if asked.is_empty() || q.loops.is_empty() || !q.layers.iter().any(|l| l.kind == b'P') {
        let why = if q.loops.is_empty() { "the board has no outline" } else { "the board has no plane layer" };
        for &n in &asked { let _ = writeln!(out, "MISSING net={} text={}:_nothing_is_planned", q.nets[n].name, why.replace(' ', "_")); }
        fs::write(&av[2], out + "TIME secs=0\n").unwrap();
        return
    }
    let bb = bbox(&q.loops[0]);
    let cell = { let c = opt("cell", 0.25); if (bb[2] - bb[0]) * (bb[3] - bb[1]) / (c * c) > 1.5e6 { 2. * c } else { c } };
    let ref_oz = plane_oz(&q);
    let mut jobs: Vec<Job> = heavy.iter().map(|&n| job(&q, n, ref_oz)).collect();
    jobs.sort_by(|a, b| q.nets[b.net].amps.partial_cmp(&q.nets[a.net].amps).unwrap().then(a.net.cmp(&b.net)));
    let per_via = via_amps(q.vh, q.plate, q.rise);
    for j in &mut jobs { for ti in 0..j.terms.len() {
        let at = |e: &&Edge| e.a == ti || e.b == ti;
        j.terms[ti].reach = fan_reach(j.edges.iter().filter(at).map(|e| e.via_amps(&q)).fold(0f32, f32::max), per_via);
        j.terms[ti].thru = !j.terms[ti].src && j.edges.iter().any(|e| e.a == ti);
    } }
    let mut skip = vec![false; q.pads.len()];
    let mut backs = backs(&q);
    for j in &jobs { for t in &j.terms { for &p in &t.pads { skip[p] = true } } }
    for k in &backs { for &p in &k.pads { skip[p] = true } }
    // The supplies first as if no small pad needed a via: the ways they would take.  Then the places of the small pads, beside
    // those ways where there is room, and the plan again around the places.
    let mut bare = statics(&q, cell, None);
    reserve(&q, &mut bare, &jobs, &backs);
    let mut ways = bare.clone();
    returns(&q, &mut ways, &mut backs.clone());
    let ways = solve(&q, &ways, &mut jobs.clone(), 1, 0);
    let mut left: Vec<usize> = vec![];
    let (rounds, turns) = (opt("rounds", 1.) as usize, opt("turns", 10.) as usize);
    let with = |only: Option<&[bool]>| { let (mut b, mut k) = (bare.clone(), backs.clone()); let kept = escapes(&q, &mut b, &skip, Some(&ways), only); returns(&q, &mut b, &mut k); (b, k, kept) };
    let (base, mut stood, kept) = with(None);
    println!("supplyplan: {} supplies, grid {}x{} at {cell} mm, {kept} via places kept for small pads, {:.2} s", jobs.len(), base.g.nx, base.g.ny, t0.elapsed().as_secs_f32());
    if opt("alone", 0.) > 0. {
        for j in &jobs {
            for (ti, tm) in j.terms.iter().enumerate() {
                let Some((got, need)) = places(&q, &base, j, ti) else { continue };
                let bb = tm.pads.iter().fold([1e9f32, 1e9, -1e9, -1e9], |m, &p| { let d = q.pads[p].bb; [m[0].min(d[0]), m[1].min(d[1]), m[2].max(d[2]), m[3].max(d[3])] });
                if got < need { println!("vias {} {} {got} of {need} within {:.1} mm of ({:.1}, {:.1}, {:.1}, {:.1}) side {}", q.nets[j.net].name, tm.part, tm.reach, bb[0], bb[1], bb[2], bb[3], if q.pads[tm.pads[0]].mask & 1 == 1 { "F" } else { "B" }) }
            }
        }
    }
    if opt("alone", 0.) > 0. {      // each supply by itself on the empty board: what it lacks there no order can give it
        for i in 0..jobs.len() {
            let _ = attempt(&q, &base, &mut jobs, &[i]);
            let j = &jobs[i];
            println!("alone {} {:.1} of {:.1} A{}", q.nets[j.net].name, j.carried, j.total, if j.short() { " SHORT" } else { "" });
            for e in j.edges.iter().filter(|e| e.short()) {
                println!("  {} -> {}: {:.1} of {:.1} mm at ({:.1}, {:.1}) {}{} by {}", j.terms[e.a].part, j.terms[e.b].part, e.got, e.asked(), e.cut[0], e.cut[1], q.layers[e.cut_layer].name,
                         if e.at_edge { " board edge" } else { "" }, e.blockers.iter().take(6).map(|&p| q.pads[p].part.as_str()).collect::<Vec<_>>().join(","));
            }
        }
        return
    }
    // Where that leaves a supply short, only the pads the supplies would wall in keep a place in their way; the router finds the others' ways
    let empty = jobs.clone();
    let mut board = solve(&q, &base, &mut jobs, rounds, 0);
    let mut on = base;       // the board the plan that stays was made on
    if opt("aside", 1.) > 0. && jobs.iter().any(|j| j.short()) {
        const LAST: usize = 6;
        let mut only = vec![false; q.pads.len()];
        let mut same = false;       // the pass before asked for no other places: the next would be the same again, but for the last with its turns
        for pass in 0..=LAST {
            if same && pass < LAST { continue }
            let (b, k, kept) = with(Some(&only));
            let mut js = empty.clone();
            let laid = solve(&q, &b, &mut js, rounds, if pass == LAST { turns } else { 0 });
            let shut = walled(&q, &laid, &skip);
            println!("supplyplan: {kept} via places, {} small pads walled in, {} short, lacking {:.2}, {:.2} s", shut.len(), js.iter().filter(|j| j.short()).count(), js.iter().map(lack).sum::<f32>(), t0.elapsed().as_secs_f32());
            let better = js.iter().map(lack).sum::<f32>() < jobs.iter().map(lack).sum::<f32>();
            if pass == LAST { if better { (board, jobs, stood, on) = (laid, js, k, b); left = shut } break }
            same = shut.iter().all(|&p| only[p]);
            for p in shut { only[p] = true }
        }
    }
    backs = stood;
    for &p in &left { let d = &q.pads[p]; let _ = writeln!(out, "WALLED part={} net={} at={:.2},{:.2}", d.part, q.nets[d.net].name, d.c[0], d.c[1]); }
    let stray = strays(&q, &mut board, &jobs);
    if stray > 0 { println!("supplyplan: {stray} cells of copper without a pad or via of their supply given back") }
    if opt("network", 1.) > 0. { check(&q, &mut board, &mut jobs) }
    report(&q, &board, cell, &jobs, &mut out);
    reasons(&q, &on, &board, &jobs, &mut out);
    report_returns(&q, &board, &backs, &mut out);
    let _ = writeln!(out, "TIME secs={:.2}", t0.elapsed().as_secs_f32());
    fs::write(&av[2], out).unwrap();
    println!("supplyplan: {} of {} supplies carry their current, {:.2} s", jobs.iter().filter(|j| !j.terms.is_empty() && !j.short()).count(), jobs.len(), t0.elapsed().as_secs_f32());
}

/// The cells and the outlines of a net's copper on one layer.
fn copper_rows(q: &Input, b: &Board, net: usize, l: usize, out: &mut String) {
    let (g, id, name) = (&b.g, (net + 1) as u16, &q.nets[net].name);
    if !b.own[l].iter().any(|&o| o == id) { return }
    for y in 0..g.ny {
        let mut x = 0;
        while x < g.nx {
            if b.own[l][y * g.nx + x] != id { x += 1; continue }
            let x0 = x;
            while x < g.nx && b.own[l][y * g.nx + x] == id { x += 1 }
            let _ = writeln!(out, "SROW {name} {} {y} {x0} {}", q.layers[l].name, x - 1);
        }
    }
    for r in rings(g, &|x, y| b.own[l][y * g.nx + x] == id) {
        let _ = writeln!(out, "SUPPLY {name} {} {} {}", q.layers[l].name, r.len(), r.iter().map(|p| format!("{:.3} {:.3}", p[0], p[1])).collect::<Vec<_>>().join(" "));
    }
}

/// The returns as rows: the ground laid for them on the outer layers, and for each what it asks and what stands.
fn report_returns(q: &Input, b: &Board, backs: &[Back], out: &mut String) {
    let mut laid: Vec<(usize, usize)> = backs.iter().filter(|k| k.vias > 0).map(|k| (k.net, k.layer)).collect();
    laid.sort();
    laid.dedup();
    for (net, l) in laid { copper_rows(q, b, net, l, out) }
    let per_via = via_amps(q.vh, q.plate, q.rise);
    for k in backs {
        let limit = per_via * k.amps / (via_load(q, k.amps, k.peak) * back_tight(q, k.net, &k.part)).max(1e-6);
        let at = k.pads.first().map_or([0.; 2], |&p| q.pads[p].c);
        let _ = writeln!(out, "RETURN part={} net={} layer={} at={:.2},{:.2} amps={:.3} peak_a={:.3} peak_s={:.3} need={} by_current={} vias={} via_limit={:.3} short={} why={} whole={} holes={} held={:.3}",
                         k.part, q.nets[k.net].name, q.layers[k.layer].name, at[0], at[1], k.amps, k.peak.0, k.peak.1, k.need, k.by_current, k.vias, limit, (k.vias < k.need) as u8, k.why, k.whole, k.holes, k.held);
        for p in &k.at { let _ = writeln!(out, "RVIA {} {} {:.4} {:.4}", q.nets[k.net].name, k.part, p[0], p[1]); }
    }
}

/// The plan as rows: cells and outlines of the copper, vias, numbers of every branch and supply, and what to do where one is short.
/// The copper the widths of a plan are told in: the heaviest plane.
fn plane_oz(q: &Input) -> f32 { q.layers.iter().filter(|l| l.kind == b'P').map(|l| l.oz).fold(0f32, f32::max) }
fn report(q: &Input, b: &Board, cell: f32, jobs: &[Job], out: &mut String) {
    let g = &b.g;
    let _ = writeln!(out, "SGRID {} {:.4} {:.4} {} {}", g.h, g.o[0], g.o[1], g.nx, g.ny);
    for j in jobs {
        let name = &q.nets[j.net].name;
        for n in &j.notes { let _ = writeln!(out, "MISSING net={name} text={}", n.replace(' ', "_")); }
        if j.terms.is_empty() { continue }
        for l in 0..q.layers.len() { copper_rows(q, b, j.net, l, out) }
        for v in b.vias.iter().filter(|v| v.0 == j.net) { let _ = writeln!(out, "SVIA {name} {:.4} {:.4}", v.1[0], v.1[1]); }
        for e in &j.edges {
            let layers: Vec<&str> = (0..q.layers.len()).filter(|&l| e.layers >> l & 1 == 1).map(|l| q.layers[l].name.as_str()).collect();
            let _ = writeln!(out, "EDGE net={name} from={} to={} amps={:.3} need={:.2} got={:.2} rise={:.1} short={} layers={} vias={} cut={:.2},{:.2},{} asked={:.2}",
                j.terms[e.a].part, j.terms[e.b].part, e.amps, e.need, e.got, rise_at(e.amps, e.peak, e.got, plane_oz(q), true), e.short() as u8, layers.join(","), e.vias, e.cut[0], e.cut[1], q.layers[e.cut_layer].name, e.asked());
        }
        let _ = writeln!(out, "SUPPLYNET net={name} amps={:.3} carried={:.3} short={} drop_mv={:.2} dense={:.2} dense_at={:.2},{:.2},{} dense_mm2={:.1} via_max={:.3} via_limit={:.3} via_over={} vias={} mm2={:.0} peak_a={:.3} peak_s={:.3} rise_c={:.1}",
            j.total, j.carried, j.short() as u8, j.drop_mv, j.dense, j.dense_at[0], j.dense_at[1], q.layers[j.dense_layer].name, j.dense_mm2, j.via_max, via_limit(&q, j), j.via_over, j.vias, j.mm2, j.peak.0, j.peak.1, q.rise);
        for e in j.edges.iter().filter(|e| e.short()) { remedy(q, b, cell, j, e, out) }
    }
    for v in b.vias.iter().filter(|v| q.nets[v.0].kind == b'G') { let _ = writeln!(out, "SVIA {} {:.4} {:.4}", q.nets[v.0].name, v.1[0], v.1[1]); }
    for l in 0..q.layers.len() { let _ = writeln!(out, "ROLE layer={} role={}", q.layers[l].name, b.role[l] as char); }
    for l in (0..q.layers.len()).filter(|&l| b.role[l] == b'R') {
        if std::env::var("SUPPLYPLAN_TRACE").is_ok() {
            for part in loose(q, b, l) { eprintln!("loose on {}: {} cells at {:.2},{:.2}", q.layers[l].name, part.len(), g.xy(part[0])[0], g.xy(part[0])[1]) }
        }
        let taken = b.own[l].iter().filter(|&&o| o != 0).count() as f32 * g.h * g.h;
        if taken > 0. { let _ = writeln!(out, "GROUND layer={} taken_mm2={:.0} pieces={} loose={}", q.layers[l].name, taken, grounds(q, b, l).len(), loose(q, b, l).len()); }
    }
}

/// Whether ground can be the copper of a cell of plane `l` as the board stands now: no supply took it and no pad, hole, edge
/// or closed area of another net is there.  A place kept for a via to come is none of these.
fn stands_ground(q: &Input, b: &Board, l: usize, k: usize) -> bool {
    let s = b.firm[l][k];
    b.own[l][k] == 0 && b.edge_d[k] >= 0. && (s == FREE || s != WALL && q.nets[s as usize - 1].kind == b'G')
}

/// Whether a cell of plane `l` stays ground when every kept place is used: what a via must not part.
fn is_ground(q: &Input, b: &Board, l: usize, k: usize) -> bool {
    let s = b.blk[l][k];
    b.own[l][k] == 0 && b.edge_d[k] >= 0. && (s == FREE || s != WALL && q.nets[s as usize - 1].kind == b'G')
}

/// How many cells from the copper of a supply the ground starts: the clearance the net keeps from the ground and half the
/// least width a fill has.
fn fill_cells(q: &Input, g: &Grid, net: usize) -> f32 { (q.nets[net].gap + FILL_MM / 2.) / g.h + 0.5 }

/// `f` for every cell nearer than `rc` cells to cell `k`.
fn near(g: &Grid, k: usize, rc: f32, mut f: impl FnMut(usize)) {
    let (x, y, n) = ((k % g.nx) as i64, (k / g.nx) as i64, rc.ceil() as i64);
    for v in (y - n).max(0)..=(y + n).min(g.ny as i64 - 1) { for u in (x - n).max(0)..=(x + n).min(g.nx as i64 - 1) {
        if (((u - x) * (u - x) + (v - y) * (v - y)) as f32) < rc * rc { f(v as usize * g.nx + u as usize) }
    } }
}

/// The cells of plane `l` inside the outline of a supply's area.  The outline is the outer ring of the area, and an area comes
/// before the ground: what it encloses is never filled with ground, whatever stands there.
fn ringed(b: &Board, l: usize) -> Vec<bool> {
    let g = &b.g;
    let mut boxes: Vec<(u16, [usize; 4])> = vec![];
    for k in (0..g.n).filter(|&k| b.own[l][k] != 0) {
        let (x, y, id) = (k % g.nx, k / g.nx, b.own[l][k]);
        match boxes.iter_mut().find(|e| e.0 == id) {
            Some(e) => e.1 = [e.1[0].min(x), e.1[1].min(y), e.1[2].max(x), e.1[3].max(y)],
            None => boxes.push((id, [x, y, x, y])),
        }
    }
    let mut inside = vec![false; g.n];
    for (id, bb) in boxes {
        // outside is what the frame round the supply's cells reaches without crossing them, corner to corner as well
        let (x0, y0, x1, y1) = (bb[0].max(1) - 1, bb[1].max(1) - 1, (bb[2] + 1).min(g.nx - 1), (bb[3] + 1).min(g.ny - 1));
        let (wx, wy) = (x1 - x0 + 1, y1 - y0 + 1);
        let open = |i: usize| b.own[l][(y0 + i / wx) * g.nx + x0 + i % wx] != id;
        let mut out = vec![false; wx * wy];
        let mut todo: Vec<usize> = (0..wx * wy).filter(|&i| (i % wx == 0 || i % wx == wx - 1 || i / wx == 0 || i / wx == wy - 1) && open(i)).collect();
        for &i in &todo { out[i] = true }
        while let Some(i) = todo.pop() {
            let (x, y) = (i % wx, i / wx);
            for v in y.max(1) - 1..=(y + 1).min(wy - 1) { for u in x.max(1) - 1..=(x + 1).min(wx - 1) {
                let m = v * wx + u;
                if !out[m] && open(m) { out[m] = true; todo.push(m) }
            } }
        }
        for i in (0..wx * wy).filter(|&i| !out[i] && open(i)) { inside[(y0 + i / wx) * g.nx + x0 + i % wx] = true }
    }
    inside
}

/// The cells of plane `l` that the fill covers with ground: no supply took the cell or encloses it, nothing of another net
/// stands there with its clearance, and no supply's copper is nearer than its clearance and half the least width, so that
/// a channel between two areas which the fill would leave empty joins nothing here either.  Between vias on the via grid
/// the ground is narrower than a cell: there a free place beside a via is ground at its own cell, and the second value
/// names the cells of the places whose spots join.
fn ground_fill(q: &Input, b: &Board, l: usize) -> (Vec<bool>, Vec<(usize, usize)>) {
    let g = &b.g;
    let ring = ringed(b, l);
    let own = |k: usize| b.own[l][k] != 0;
    let mut fill: Vec<bool> = (0..g.n).map(|k| !ring[k] && stands_ground(q, b, l, k)).collect();
    for k in (0..g.n).filter(|&k| own(k)) {
        let (x, y) = (k % g.nx, k / g.nx);
        let rim = x == 0 || y == 0 || x + 1 == g.nx || y + 1 == g.ny || !(own(k - 1) && own(k + 1) && own(k - g.nx) && own(k + g.nx));
        if rim { near(g, k, fill_cells(q, g, b.own[l][k] as usize - 1), |m| fill[m] = false) }
    }
    let (joined, spot) = between_vias(q, b, &fill);
    for v in b.vias.iter().filter(|v| q.nets[v.0].kind != b'G') {
        let hole = hole_mm(q, v.0);
        let (x0, y0, x1, y1) = g.window([v.1[0], v.1[1], v.1[0], v.1[1]], hole);
        for y in y0..=y1 { for x in x0..=x1 { if far(g.xy(y * g.nx + x), v.1) < hole { fill[y * g.nx + x] = false } } }
    }
    for k in spot { fill[k] = true }
    (fill, joined)
}

/// The spots of ground between vias on the via grid, where `fill` has ground without them: (the cells of two places whose
/// spots join, the cells of all those places).
fn between_vias(q: &Input, b: &Board, fill: &[bool]) -> (Vec<(usize, usize)>, Vec<usize>) {
    let open = |s: Site| site_cell(b, s).filter(|&k| fill[k] && spot(q, b, s, None));
    let mut first: Vec<Site> = b.stood.iter().flat_map(|(&s, &net)| ring(q, b, s, net)).filter(|&s| open(s).is_some()).collect();
    first.sort();
    first.dedup();
    let (mut joined, mut spot) = (vec![], vec![]);
    for s in first {
        let k = open(s).unwrap();
        spot.push(k);
        for (t, way) in beside(q, b, s, None) {
            if let Some(m) = open(t).filter(|_| way) { joined.push((k, m)); spot.push(m) }
        }
    }
    spot.sort();
    spot.dedup();
    (joined, spot)
}

/// The cells where a barrel joins plane `l` to the ground of the other layers: ground pads with a hole, ground vias.
fn barrels(q: &Input, b: &Board, l: usize) -> Vec<usize> {
    let ground = |n: usize| n != usize::MAX && q.nets[n].kind == b'G';
    let pads = q.pads.iter().filter(|d| ground(d.net) && d.hole > 0. && d.mask >> l & 1 == 1).map(|d| b.g.at(d.c));
    pads.chain(b.vias.iter().filter(|v| ground(v.0)).map(|v| v.2)).collect()
}

/// The pieces of ground on plane `l` that hang on nothing: no barrel in them, and not the largest piece, which is the plane.
fn loose(q: &Input, b: &Board, l: usize) -> Vec<Vec<usize>> {
    let parts = grounds(q, b, l);
    let plane = (0..parts.len()).max_by_key(|&i| (parts[i].len(), std::cmp::Reverse(i)));
    let mut tied = vec![false; b.g.n];
    for c in barrels(q, b, l) { tied[c] = true }
    parts.into_iter().enumerate().filter(|(i, p)| Some(*i) != plane && !p.iter().any(|&c| tied[c])).map(|(_, p)| p).collect()
}

/// The connected pieces of ground on plane `l` as the fill leaves them, as cells: every one, however small.
fn grounds(q: &Input, b: &Board, l: usize) -> Vec<Vec<usize>> {
    let g = &b.g;
    let (fill, joined) = ground_fill(q, b, l);
    let mut across: HashMap<usize, Vec<usize>> = HashMap::new();
    for (a, c) in joined { across.entry(a).or_default().push(c); across.entry(c).or_default().push(a) }
    let ground = |k: usize| fill[k];
    let mut seen = vec![false; g.n];
    let mut out = vec![];
    for k0 in 0..g.n {
        if seen[k0] || !ground(k0) { continue }
        let (mut part, mut at) = (vec![k0], 0);
        seen[k0] = true;
        while at < part.len() {
            let k = part[at];
            at += 1;
            let (x, y) = (k % g.nx, k / g.nx);
            for m in [(x > 0).then(|| k - 1), (x + 1 < g.nx).then(|| k + 1), (y > 0).then(|| k - g.nx), (y + 1 < g.ny).then(|| k + g.nx)].into_iter().flatten() {
                if !seen[m] && ground(m) { seen[m] = true; part.push(m) }
            }
            for &m in across.get(&k).into_iter().flatten() { if !seen[m] { seen[m] = true; part.push(m) } }
        }
        out.push(part);
    }
    out
}
