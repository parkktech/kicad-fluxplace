//! The clearance field of pocket.Field: per copper layer the distance from each cell to the nearest foreign item, and which one.
use std::slice::from_raw_parts;

const CAP: f64 = 3.0;
const PAD: usize = 9; // x, y, ex, ey, half w, half h, cos, sin, round (1) or rectangular (0)
const SEG: usize = 5; // ax, ay, bx, by, w
const VIA: usize = 3; // x, y, d

#[repr(C)]
pub struct Window {
    pub x0: f64,
    pub y0: f64,
    pub step: f64,
    pub edge_grow: f64,
    pub mask_margin: f32,
    pub nx: usize,
    pub ny: usize,
    pub layers: usize,
}

/// The board as arrays; one u32 per item says on which copper layers it is, one u8 whether to leave it out.
#[repr(C)]
pub struct Pack {
    pub pads: usize,
    pub segs: usize,
    pub vias: usize,
    pub keepouts: usize,
    pub openings: usize,
    pub edges: usize,
    points: usize,
    pad: *const f64,
    seg: *const f64,
    via: *const f64,
    edge: *const f64,
    point: *const f64,
    first_point: *const i64, // of each keep-out, then of each mask opening, then the end
    layers: *const u32,
    skip: *const u8,
    pad_net: *const i64,
}

pub struct Items<'a> {
    pad: &'a [f64],
    seg: &'a [f64],
    via: &'a [f64],
    edge: &'a [f64],
    point: &'a [f64],
    first_point: &'a [i64],
    layers: &'a [u32],
    skip: &'a [u8],
    pad_net: &'a [i64],
    keepouts: usize,
}

impl Pack {
    pub unsafe fn items(&self) -> Items<'_> {
        let shapes = self.keepouts + self.openings;
        let n = self.pads + self.segs + self.vias + shapes + self.edges;
        Items {
            pad: from_raw_parts(self.pad, self.pads * PAD),
            seg: from_raw_parts(self.seg, self.segs * SEG),
            via: from_raw_parts(self.via, self.vias * VIA),
            edge: from_raw_parts(self.edge, self.edges * SEG),
            point: from_raw_parts(self.point, self.points * 2),
            first_point: from_raw_parts(self.first_point, shapes + 1),
            layers: from_raw_parts(self.layers, n),
            skip: from_raw_parts(self.skip, n),
            pad_net: from_raw_parts(self.pad_net, self.pads),
            keepouts: self.keepouts,
        }
    }
}

struct Area {
    i0: usize,
    i1: usize,
    j0: usize,
    j1: usize,
}

impl Window {
    fn x(&self, i: usize) -> f64 {
        self.x0 + (i as f64 + 0.5) * self.step
    }

    fn y(&self, j: usize) -> f64 {
        self.y0 + (j as f64 + 0.5) * self.step
    }

    /// Cells within `pad` of a box.
    fn area(&self, x0: f64, y0: f64, x1: f64, y1: f64, pad: f64) -> Option<Area> {
        let low = |v: f64, o: f64| (((v - pad - o) / self.step) as i64).max(0);
        let high = |v: f64, o: f64, n: usize| (((v + pad - o) / self.step) as i64 + 1).min(n as i64);
        let (i0, i1) = (low(x0, self.x0), high(x1, self.x0, self.nx));
        let (j0, j1) = (low(y0, self.y0), high(y1, self.y0, self.ny));
        (i1 > i0 && j1 > j0).then_some(Area { i0: i0 as usize, i1: i1 as usize, j0: j0 as usize, j1: j1 as usize })
    }
}

/// Length of (a, b), or None when it is surely not below `limit`: that saves most of the hypot calls.
fn length_below(a: f64, b: f64, limit: f64) -> Option<f64> {
    let t = limit + 1e-9;
    if t <= 0.0 || a * a + b * b > t * t * (1.0 + 1e-9) {
        return None;
    }
    Some(if a == 0.0 { b.abs() } else if b == 0.0 { a.abs() } else { a.hypot(b) })
}

/// Signed distance to a pad, or None when it is surely not below `limit`.
fn pad_distance(p: &[f64], x: f64, y: f64, limit: f64) -> Option<f64> {
    let (dx, dy) = (x - p[0], y - p[1]);
    let (lx, ly) = (dx * p[6] - dy * p[7], dx * p[7] + dy * p[6]);
    let (w, h) = (p[4], p[5]);
    if p[8] != 0.0 {
        let r = w.min(h);
        let (a, b) = if w >= h { (lx - lx.max(-(w - r)).min(w - r), ly) } else { (lx, ly - ly.max(-(h - r)).min(h - r)) };
        return length_below(a, b, limit + r).map(|v| v - r);
    }
    let (qx, qy) = (lx.abs() - w, ly.abs() - h);
    let inner = qx.max(qy).min(0.0);
    length_below(qx.max(0.0), qy.max(0.0), limit - inner).map(|v| v + inner)
}

/// Distance to the centre line of a segment (ax, ay, bx, by, ..).
fn line_offset(s: &[f64], x: f64, y: f64) -> (f64, f64) {
    let (dx, dy) = (s[2] - s[0], s[3] - s[1]);
    let l2 = dx * dx + dy * dy;
    let t = if l2 > 1e-12 { (((x - s[0]) * dx + (y - s[1]) * dy) / l2).max(0.0).min(1.0) } else { 0.0 };
    (x - (s[0] + t * dx), y - (s[1] + t * dy))
}

fn inside(pts: &[f64], x: f64, y: f64) -> bool {
    let n = pts.len() / 2;
    let mut odd = false;
    for i in 0..n {
        let k = (i + 1) % n;
        let (x1, y1, x2, y2) = (pts[2 * i], pts[2 * i + 1], pts[2 * k], pts[2 * k + 1]);
        if y1 != y2 && (y1 > y) != (y2 > y) && x < (x2 - x1) * (y - y1) / (y2 - y1) + x1 {
            odd = !odd;
        }
    }
    odd
}

fn bounds(pts: &[f64]) -> (f64, f64, f64, f64) {
    let mut b = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for p in pts.chunks_exact(2) {
        b = (b.0.min(p[0]), b.1.min(p[1]), b.2.max(p[0]), b.3.max(p[1]));
    }
    b
}

pub struct Field<'a> {
    pub win: &'a Window,
    pub dist: &'a mut [f32],
    pub owner: &'a mut [i32],
    pub used: &'a mut [i64],
    pub count: usize,
}

impl Field<'_> {
    /// Take the next owner number for item `k` of the pack.
    fn claim(&mut self, k: usize) -> i32 {
        self.used[self.count] = k as i64;
        self.count += 1;
        self.count as i32 - 1
    }

    /// Lower the field of every layer in `layers` to `distance(x, y, limit)`; the closure may return None at or above `limit`.
    fn put(&mut self, area: &Area, layers: u32, id: i32, distance: impl Fn(f64, f64, f64) -> Option<f64>) {
        let (n, nx) = (self.win.ny * self.win.nx, self.win.nx);
        let on: Vec<usize> = (0..self.win.layers).filter(|l| layers >> l & 1 != 0).collect();
        for j in area.j0..area.j1 {
            let y = self.win.y(j);
            for i in area.i0..area.i1 {
                let k = j * nx + i;
                let limit = on.iter().fold(f64::NEG_INFINITY, |m, l| m.max(self.dist[l * n + k] as f64));
                let Some(d) = distance(self.win.x(i), y, limit) else { continue };
                for l in &on {
                    if d < self.dist[l * n + k] as f64 {
                        self.dist[l * n + k] = d as f32;
                        self.owner[l * n + k] = id;
                    }
                }
            }
        }
    }

    /// Items in the order of the Python version: of two at the same distance the first one owns the cell.
    pub fn build(&mut self, it: &Items, mask_dist: &mut [f32]) {
        let mut k = 0;
        for p in it.pad.chunks_exact(PAD) {
            self.pad(p, k, it);
            k += 1;
        }
        for s in it.seg.chunks_exact(SEG) {
            self.line(s, k, it, s[4] / 2.0, 0.0);
            k += 1;
        }
        for v in it.via.chunks_exact(VIA) {
            self.via(v, k, it);
            k += 1;
        }
        for z in 0..it.first_point.len() - 1 {
            let pts = &it.point[2 * it.first_point[z] as usize..2 * it.first_point[z + 1] as usize];
            if z < it.keepouts {
                self.keepout(pts, k, it);
            } else {
                self.opening(pts, k, it, mask_dist);
            }
            k += 1;
        }
        for e in it.edge.chunks_exact(SEG) {
            self.line(e, k, it, 0.0, self.win.edge_grow);
            k += 1;
        }
    }

    fn pad(&mut self, p: &[f64], k: usize, it: &Items) {
        let w = self.win;
        let (x1, y1) = (w.x0 + w.nx as f64 * w.step, w.y0 + w.ny as f64 * w.step);
        let far = p[0] < w.x0 - CAP - p[2] || p[0] > x1 + CAP + p[2] || p[1] < w.y0 - CAP - p[3] || p[1] > y1 + CAP + p[3];
        if it.skip[k] != 0 || far {
            return;
        }
        if let Some(area) = w.area(p[0] - p[2], p[1] - p[3], p[0] + p[2], p[1] + p[3], CAP) {
            let id = self.claim(k);
            self.put(&area, it.layers[k], id, |x, y, limit| pad_distance(p, x, y, limit));
        }
    }

    fn line(&mut self, s: &[f64], k: usize, it: &Items, half: f64, grow: f64) {
        if it.skip[k] != 0 {
            return;
        }
        if let Some(area) = self.win.area(s[0].min(s[2]), s[1].min(s[3]), s[0].max(s[2]), s[1].max(s[3]), CAP) {
            let id = self.claim(k);
            self.put_line(&area, it.layers[k], id, s, half, grow);
        }
    }

    fn put_line(&mut self, area: &Area, layers: u32, id: i32, s: &[f64], half: f64, grow: f64) {
        self.put(area, layers, id, |x, y, limit| {
            let (a, b) = line_offset(s, x, y);
            length_below(a, b, limit + half + grow).map(|v| v - half - grow)
        });
    }

    fn put_via(&mut self, area: &Area, layers: u32, id: i32, v: &[f64]) {
        self.put(area, layers, id, |x, y, limit| length_below(x - v[0], y - v[1], limit + v[2] / 2.0).map(|d| d - v[2] / 2.0));
    }

    /// A track or a via that is not in the pack.
    pub fn block(&mut self, s: &[f64], id: i32) {
        let track = s.len() == SEG;
        let (x, y) = if track { (s[2], s[3]) } else { (s[0], s[1]) };
        let Some(area) = self.win.area(s[0].min(x), s[1].min(y), s[0].max(x), s[1].max(y), CAP) else { return };
        if track {
            self.put_line(&area, 1, id, s, s[4] / 2.0, 0.0);
        } else {
            self.put_via(&area, 1, id, s);
        }
    }

    fn via(&mut self, v: &[f64], k: usize, it: &Items) {
        if it.skip[k] != 0 {
            return;
        }
        if let Some(area) = self.win.area(v[0], v[1], v[0], v[1], CAP) {
            let id = self.claim(k);
            self.put_via(&area, it.layers[k], id, v);
        }
    }

    fn keepout(&mut self, pts: &[f64], k: usize, it: &Items) {
        let b = bounds(pts);
        if let Some(area) = self.win.area(b.0, b.1, b.2, b.3, 0.0) {
            let id = self.claim(k);
            self.put(&area, it.layers[k], id, |x, y, _| inside(pts, x, y).then_some(-1.0));
        }
    }

    fn opening(&mut self, pts: &[f64], k: usize, it: &Items, mask_dist: &mut [f32]) {
        if it.skip[k] != 0 {
            return;
        }
        let b = bounds(pts);
        let Some(area) = self.win.area(b.0, b.1, b.2, b.3, 1.0) else { return };
        let n = pts.len() / 2;
        let distance = |x: f64, y: f64| -> f32 {
            if inside(pts, x, y) {
                return -1.0;
            }
            (0..n).fold(f64::INFINITY, |m, i| {
                let p = (i + n - 1) % n;
                let (a, b) = line_offset(&[pts[2 * p], pts[2 * p + 1], pts[2 * i], pts[2 * i + 1]], x, y);
                m.min(a.hypot(b))
            }) as f32
        };
        for j in area.j0..area.j1 {
            for i in area.i0..area.i1 {
                let c = &mut mask_dist[j * self.win.nx + i];
                *c = c.min(distance(self.win.x(i), self.win.y(j)));
            }
        }
        let (id, margin) = (self.claim(k), self.win.mask_margin);
        self.put(&area, it.layers[k], id, |x, y, _| Some((distance(x, y) - margin) as f64));
    }
}

pub fn net_pads(win: &Window, it: &Items, net: i64, grow: f64, out: &mut [u8]) {
    let (reach_x, reach_y) = (win.nx as f64 * win.step + 2.0, win.ny as f64 * win.step + 2.0);
    for (p, &n) in it.pad.chunks_exact(PAD).zip(it.pad_net) {
        if n != net || (p[0] - win.x0).abs() >= reach_x || (p[1] - win.y0).abs() >= reach_y {
            continue;
        }
        let Some(a) = win.area(p[0] - p[2], p[1] - p[3], p[0] + p[2], p[1] + p[3], grow + win.step) else { continue };
        for j in a.j0..a.j1 {
            for i in a.i0..a.i1 {
                if pad_distance(p, win.x(i), win.y(j), grow + 1e-6).is_some_and(|d| d <= grow) {
                    out[j * win.nx + i] = 1;
                }
            }
        }
    }
}
