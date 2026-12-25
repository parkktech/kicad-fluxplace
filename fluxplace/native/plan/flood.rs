//! Path length through a mask, 8 neighbours.  The numpy version relaxes every cell from the previous round until nothing
//! changes; only cells that changed in the last round can change a neighbour, so this follows those.

const INF: f32 = 1e9;

/// `limit`: cells further than this are not walked on from, so only values up to `limit` are final.
pub fn dist(ny: usize, nx: usize, mask: &[u8], seeds: &[u8], step: f64, limit: f64, out: &mut [f32]) {
    let straight = step as f32;
    let diagonal = (step * std::f64::consts::SQRT_2) as f32;
    out.fill(INF);
    let mut front: Vec<(u32, f32)> = Vec::new();
    for k in 0..ny * nx {
        if seeds[k] != 0 && mask[k] != 0 {
            out[k] = 0.0;
            front.push((k as u32, 0.0));
        }
    }
    let mut changed: Vec<u32> = Vec::new();
    let mut marked = vec![false; ny * nx];
    for _ in 0..2 * ny.max(nx) {
        for &(k, v) in &front {
            let (j, i) = (k as usize / nx, k as usize % nx);
            for b in j.saturating_sub(1)..(j + 2).min(ny) {
                for a in i.saturating_sub(1)..(i + 2).min(nx) {
                    let q = b * nx + a;
                    let d = v + if b != j && a != i { diagonal } else { straight };
                    if mask[q] != 0 && d < out[q] {
                        out[q] = d;
                        if !marked[q] {
                            marked[q] = true;
                            changed.push(q as u32);
                        }
                    }
                }
            }
        }
        front.clear();
        for q in changed.drain(..) {
            marked[q as usize] = false;
            if out[q as usize] as f64 <= limit {
                front.push((q, out[q as usize]));
            }
        }
        if front.is_empty() {
            break;
        }
    }
}
