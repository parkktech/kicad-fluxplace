//! hrgeom.ob_dist_np: the signed distance of grid points to a track, a via or an outline.

fn hypot(x: f64, y: f64) -> f64 {
    x.hypot(y)
}

struct Edge {
    a: (f64, f64),
    d: (f64, f64),
    len2: f64,
}

impl Edge {
    fn new(a: (f64, f64), b: (f64, f64)) -> Self {
        let d = (b.0 - a.0, b.1 - a.1);
        Edge { a, d, len2: d.0 * d.0 + d.1 * d.1 }
    }

    /// From the nearest point of the edge to (x, y).
    fn off(&self, x: f64, y: f64) -> (f64, f64) {
        if self.len2 == 0.0 {
            return (x - self.a.0, y - self.a.1);
        }
        let t = (((x - self.a.0) * self.d.0 + (y - self.a.1) * self.d.1) / self.len2).clamp(0.0, 1.0);
        (x - (self.a.0 + t * self.d.0), y - (self.a.1 + t * self.d.1))
    }
}

/// Points (px[k], py[k]) to the line from `a` to `b` with round ends of radius `r`.
pub fn track(points: impl Iterator<Item = (f64, f64)>, a: (f64, f64), b: (f64, f64), r: f64, out: &mut [f64]) {
    let e = Edge::new(a, b);
    for ((x, y), o) in points.zip(out) {
        let (dx, dy) = e.off(x, y);
        *o = hypot(dx, dy) - r;
    }
}

/// Negative inside the outline (even-odd).
pub fn outline(points: impl Iterator<Item = (f64, f64)>, corners: &[[f64; 2]], out: &mut [f64]) {
    let n = corners.len();
    let edges: Vec<Edge> = (0..n).map(|i| (corners[(i + n - 1) % n], corners[i])).map(|(a, b)| Edge::new((a[0], a[1]), (b[0], b[1]))).collect();
    for ((x, y), o) in points.zip(out) {
        let (mut best, mut best2, mut inside) = (f64::INFINITY, f64::INFINITY, false);
        for (i, e) in edges.iter().enumerate() {
            let (dx, dy) = e.off(x, y);
            let d2 = dx * dx + dy * dy;
            if d2 <= best2 * (1.0 + 1e-12) {
                // the square decides, the root is taken only for edges that may be the nearest
                best = best.min(hypot(dx, dy));
                best2 = best2.min(d2);
            }
            let ([xi, yi], [xj, yj]) = (corners[i], corners[(i + n - 1) % n]);
            inside ^= (yi > y) != (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi;
        }
        *o = if inside { -best } else { best };
    }
}
