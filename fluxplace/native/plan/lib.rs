//! Inner loops of the checks and planners that run before routing, as a library that fluxplace/nativeplan.py loads.
//! Every function gives the same bits as the numpy code it stands in for (tests/test_nativeplan.py).
mod cells;
mod corridor;
mod field;
mod flood;
mod gap;
mod path;
mod rats;
mod sexpr;

use std::panic::{catch_unwind, AssertUnwindSafe};
use std::slice::{from_raw_parts, from_raw_parts_mut};

/// A panic must not unwind into Python: the caller gets -1 and raises.
fn guard(work: impl FnOnce() -> i64) -> i64 {
    catch_unwind(AssertUnwindSafe(work)).unwrap_or(-1)
}

unsafe fn view<'a, T>(p: *const T, n: usize) -> &'a [T] {
    if n == 0 { &[] } else { from_raw_parts(p, n) }
}

unsafe fn view_mut<'a, T>(p: *mut T, n: usize) -> &'a mut [T] {
    if n == 0 { &mut [] } else { from_raw_parts_mut(p, n) }
}

/// Bytes for the caller, who frees them with `plan_free`; their number.
unsafe fn give(bytes: Vec<u8>, out: *mut *mut u8) -> i64 {
    let n = bytes.len();
    *out = Box::into_raw(bytes.into_boxed_slice()) as *mut u8;
    n as i64
}

/// # Safety
/// `mask`, `seeds` and `out` hold ny * nx cells.
#[no_mangle]
pub unsafe extern "C" fn plan_dist(ny: usize, nx: usize, mask: *const u8, seeds: *const u8, step: f64, limit: f64, out: *mut f32) -> i64 {
    guard(|| {
        let n = ny * nx;
        flood::dist(ny, nx, view(mask, n), view(seeds, n), step, limit, view_mut(out, n));
        0
    })
}

/// # Safety
/// The pointers in `items` cover their counts; `dist` and `owner` hold layers * ny * nx cells, `mask_dist` ny * nx and
/// `used` one entry per item of the pack.  Returns the number of entries written to `used`.
#[no_mangle]
pub unsafe extern "C" fn plan_field(win: *const field::Window, items: *const field::Pack, dist: *mut f32, owner: *mut i32, mask_dist: *mut f32, used: *mut i64) -> i64 {
    guard(|| {
        let (win, pack) = (&*win, &*items);
        let n = win.ny * win.nx;
        let total = pack.pads + pack.segs + pack.vias + pack.keepouts + pack.openings + pack.edges;
        let mut f = field::Field { win, dist: view_mut(dist, n * win.layers), owner: view_mut(owner, n * win.layers), used: view_mut(used, total), count: 0 };
        f.build(&pack.items(), view_mut(mask_dist, n));
        f.count as i64
    })
}

/// One more track (ax, ay, bx, by, w; `count` 5) or via (x, y, d; `count` 3) in a field of one layer, owned by `id`.
/// # Safety
/// `item` holds `count` numbers, `dist` and `owner` ny * nx cells; the window says one layer.
#[no_mangle]
pub unsafe extern "C" fn plan_block(win: *const field::Window, item: *const f64, count: usize, id: i32, dist: *mut f32, owner: *mut i32) -> i64 {
    guard(|| {
        let win = &*win;
        let n = win.ny * win.nx;
        field::Field { win, dist: view_mut(dist, n), owner: view_mut(owner, n), used: &mut [], count: 0 }.block(view(item, count), id);
        0
    })
}

/// The JSON of an S-expression text; its length, or 0 when the Python parser has to look at the text.  Free it with `plan_free`.
/// # Safety
/// `text` holds `n` bytes.
#[no_mangle]
pub unsafe extern "C" fn plan_sexpr(text: *const u8, n: usize, out: *mut *mut u8) -> i64 {
    guard(|| match sexpr::to_json(view(text, n)) {
        Some(json) => give(json.into(), out),
        None => 0,
    })
}

/// One sweep of the global router: the paths of every net (cells::Sweep::run) as native i64; free them with `plan_free`.
/// # Safety
/// `grid` holds cap, used and hist of both directions (layers * cells each), then the vias' cap, used and hist and the width
/// factors (cells each); `sides` the preferred direction and the outer flag per layer; the nets' arrays are as in cells::Nets.
#[no_mangle]
pub unsafe extern "C" fn plan_cells(
    shape: *const cells::Shape, grid: *const *mut f64, sides: *const i64, figures: *const f64, fixed: *const i64, first: *const i64, terms: *const i64, out: *mut *mut u8,
) -> i64 {
    guard(|| {
        let shape = &*shape;
        let (n, at) = (shape.nx * shape.ny, view(grid, 10));
        let all = n * shape.layers;
        let grid = cells::Grid {
            shape,
            cap: [view(at[0], all), view(at[1], all)],
            used: [view_mut(at[2], all), view_mut(at[3], all)],
            hist: [view(at[4], all), view(at[5], all)],
            via_cap: view(at[6], n),
            via_used: view_mut(at[7], n),
            via_hist: view(at[8], n),
            mult: view(at[9], n),
            pref: view(sides, shape.layers),
            outer: view(sides.add(shape.layers), shape.layers),
        };
        let nets = cells::Nets {
            figures: view(figures, shape.nets * cells::NET),
            fixed_width: view(fixed, shape.nets),
            first_term: view(first, shape.nets + 1),
            terms: view(terms, shape.terms * cells::TERM),
        };
        let paths: Vec<u8> = cells::Sweep::new(grid).run(&nets).iter().flat_map(|v| v.to_ne_bytes()).collect();
        let len = paths.len();
        *out = Box::into_raw(paths.into_boxed_slice()) as *mut u8;
        len as i64
    })
}

/// # Safety
/// `p` and `n` are the result of one `plan_sexpr` or `plan_cells`.
#[no_mangle]
pub unsafe extern "C" fn plan_free(p: *mut u8, n: usize) {
    drop(Box::from_raw(std::ptr::slice_from_raw_parts_mut(p, n)));
}

/// The arrays of a ratsnest.Net: one entry per edge slot, per pad, per net (first_*: one more).
#[repr(C)]
pub struct Ratsnest {
    edges: usize,
    pads: usize,
    nets: usize,
    a: *mut rats::Point,
    b: *mut rats::Point,
    ia: *mut i64,
    ib: *mut i64,
    net_of_edge: *const i64,
    mute: *const u8,
    wx: *const f64,
    wy: *const f64,
    body: *const i64,
    rank: *const i64,
    first_pad: *const i64,
    first_edge: *const i64,
    still: *const u8,
}

impl Ratsnest {
    unsafe fn net<'a>(&self) -> rats::Net<'a> {
        rats::Net {
            a: view_mut(self.a, self.edges),
            b: view_mut(self.b, self.edges),
            ia: view_mut(self.ia, self.edges),
            ib: view_mut(self.ib, self.edges),
            net_of_edge: view(self.net_of_edge, self.edges),
            mute: view(self.mute, self.edges),
            wx: view(self.wx, self.pads),
            wy: view(self.wy, self.pads),
            body: view(self.body, self.pads),
            rank: view(self.rank, self.pads),
            first_pad: view(self.first_pad, self.nets + 1),
            first_edge: view(self.first_edge, self.nets + 1),
            still: view(self.still, self.nets),
        }
    }
}

/// Span the `n` listed nets afresh over the pads of active bodies (`active` null: all).
/// # Safety
/// The arrays hold their counts, `active` one entry per body.
#[no_mangle]
pub unsafe extern "C" fn plan_rats_span(r: *const Ratsnest, nets: *const i64, n: usize, active: *const u8, bodies: usize) -> i64 {
    guard(|| {
        let mut net = (*r).net();
        let active = if active.is_null() { None } else { Some(view(active, bodies)) };
        for &k in view(nets, n) {
            net.span(k as usize, active);
        }
        0
    })
}

/// Crossings of the `n` listed edge slots with every edge; `slots` null: of the whole ratsnest.
/// # Safety
/// As `plan_rats_span`.
#[no_mangle]
pub unsafe extern "C" fn plan_rats_count(r: *const Ratsnest, slots: *const i64, n: usize) -> i64 {
    guard(|| if slots.is_null() { (*r).net().total() } else { (*r).net().against(view(slots, n)) })
}

/// corridor.Corridor.short; the result goes to `out`.
/// # Safety
/// `at` holds the arrays in the order of corridor::Corridor, each as long as `shape` says; the last six are written.
#[no_mangle]
pub unsafe extern "C" fn plan_corridor(shape: *const corridor::Shape, pads: usize, at: *const *mut f64, fresh: i64, out: *mut f64) -> i64 {
    guard(|| {
        let s = &*shape;
        let p = view(at, 22);
        let (cells, nl) = (s.nx * s.ny, s.lanes);
        *out = corridor::Corridor {
            s,
            ends: [view(p[0].cast(), s.edges), view(p[1].cast(), s.edges)],
            pads: [view(p[2].cast(), s.edges), view(p[3].cast(), s.edges)],
            body: view(p[4].cast(), pads),
            pose: view(p[5].cast(), s.bodies),
            lane_edge: view(p[6].cast(), nl),
            lane_row: view(p[7].cast(), nl),
            lane_mm: view(p[8], nl),
            block_body: view(p[9].cast(), s.blocks),
            block_x: view(p[10], s.blocks),
            block_y: view(p[11], s.blocks),
            block_mm2: view(p[12], s.blocks),
            first_block: view(p[13].cast(), s.bodies + 1),
            block_list: view(p[14].cast(), s.blocks),
            free: view(p[15], cells),
            horizontal: view_mut(p[16], cells + s.ny),
            vertical: view_mut(p[17], cells + s.nx),
            taken: view_mut(p[18], cells),
            cells: view_mut(p[19].cast(), s.blocks),
            laid: view_mut(p[20].cast(), nl),
            laid_pose: view_mut(p[21].cast(), s.bodies),
        }
        .short(fresh != 0);
        0
    })
}

/// Cells within `grow` of any pad whose net is `net`.
/// # Safety
/// As `plan_field`; `out` holds ny * nx cells.
#[no_mangle]
pub unsafe extern "C" fn plan_net_pads(win: *const field::Window, items: *const field::Pack, net: i64, grow: f64, out: *mut u8) -> i64 {
    guard(|| {
        let win = &*win;
        field::net_pads(win, &(*items).items(), net, grow, view_mut(out, win.ny * win.nx));
        0
    })
}

/// Distances of a grid of points (rows of `x` and `y` are `stride` numbers apart) to a line with radius `r` (`corners` 2) or, with
/// `closed`, to an outline.
/// # Safety
/// `x` and `y` hold (ny - 1) * stride + nx numbers, `corners` 2 * count, `out` ny * nx.
#[no_mangle]
pub unsafe extern "C" fn plan_gap(ny: usize, nx: usize, stride: usize, x: *const f64, y: *const f64, corners: *const [f64; 2], count: usize, closed: i64, r: f64, out: *mut f64) -> i64 {
    guard(|| {
        if ny == 0 || nx == 0 {
            return 0;
        }
        let n = (ny - 1) * stride + nx;
        let (x, y, corners) = (view(x, n), view(y, n), view(corners, count));
        for (j, row) in view_mut(out, ny * nx).chunks_exact_mut(nx).enumerate() {
            let at = j * stride..j * stride + nx;
            let points = x[at.clone()].iter().copied().zip(y[at].iter().copied());
            if closed != 0 {
                gap::outline(points, corners, row);
            } else {
                gap::track(points, (corners[0][0], corners[0][1]), (corners[1][0], corners[1][1]), r, row);
            }
        }
        0
    })
}

/// The search of handroute.suggest.  `*out` receives [pops, states on the path, the path, every state reached] as u32; the result is
/// its length in bytes.  Free it with `plan_free`.
/// # Safety
/// `maps`: free, from, to (layers * ny * nx cells), via (ny * nx), soft and via_soft (the same sizes, or null); `ahead` ny * nx numbers.
#[no_mangle]
pub unsafe extern "C" fn plan_path(costs: *const path::Costs, maps: *const [*const u8; 6], ahead: *const f64, out: *mut *mut u8) -> i64 {
    guard(|| {
        let (c, m) = (&*costs, &*maps);
        let cells = c.ny * c.nx;
        let some = |p: *const u8, n| if p.is_null() { &[][..] } else { view(p, n) };
        let all = cells * c.layers;
        let s = path::Search {
            c,
            free: view(m[0], all),
            from: view(m[1], all),
            to: view(m[2], all),
            via: view(m[3], cells),
            soft: some(m[4], all),
            via_soft: some(m[5], cells),
            ahead: view(ahead, cells),
        };
        let r = s.run();
        let words = [r.pops as u32, r.path.len() as u32];
        let bytes: Vec<u8> = words.iter().chain(&r.path).chain(&r.reached).flat_map(|w| w.to_ne_bytes()).collect();
        give(bytes, out)
    })
}
