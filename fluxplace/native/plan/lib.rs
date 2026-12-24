//! Inner loops of the checks and planners that run before routing, as a library that fluxplace/nativeplan.py loads.
//! Every function gives the same bits as the numpy code it stands in for (tests/test_nativeplan.py).
mod field;
mod flood;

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
