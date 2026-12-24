//! Inner loops of the checks and planners that run before routing, as a library that fluxplace/nativeplan.py loads.
//! Every function gives the same bits as the numpy code it stands in for (tests/test_nativeplan.py).
mod cells;
mod field;
mod flood;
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
        Some(json) => {
            let len = json.len();
            *out = Box::into_raw(json.into_boxed_slice()) as *mut u8;
            len as i64
        }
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
