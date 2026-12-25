//! Lane width that does not fit between the parts (corridor.Corridor.short), kept up to date move by move in Python's arrays.
//! Sums run in numpy's order, so the figure is the same to the last bit.

pub const LANE: usize = 6; // first cell x, y, second cell x, y, mm, row offset
pub const POSE: usize = 4; // x, y, degrees, on the board

#[repr(C)]
pub struct Shape {
    pub nx: usize,
    pub ny: usize,
    pub edges: usize,
    pub lanes: usize,
    pub blocks: usize,
    pub bodies: usize,
    pub x0: f64,
    pub y0: f64,
    pub cell: f64,
    pub full: f64,
    pub layers: f64,
}

pub struct Corridor<'a> {
    pub s: &'a Shape,
    // the ratsnest: end points and pads of every edge, body of every pad, pose of every body
    pub ends: [&'a [[f64; 2]]; 2],
    pub pads: [&'a [i64]; 2],
    pub body: &'a [i64],
    pub pose: &'a [[f64; POSE]],
    // the lanes one edge needs, and the copper areas riding on the bodies
    pub lane_edge: &'a [i64],
    pub lane_row: &'a [i64],
    pub lane_mm: &'a [f64],
    pub block_body: &'a [i64],
    pub block_x: &'a [f64],
    pub block_y: &'a [f64],
    pub block_mm2: &'a [f64],
    pub first_block: &'a [i64], // per body into `block_list`
    pub block_list: &'a [i64],
    pub free: &'a [f64],
    // what the state before this move left
    pub horizontal: &'a mut [f64],
    pub vertical: &'a mut [f64],
    pub taken: &'a mut [f64],
    pub cells: &'a mut [i64],
    pub laid: &'a mut [[f64; LANE]],
    pub laid_pose: &'a mut [[f64; POSE]],
}

impl Corridor<'_> {
    /// mm of lane x cells that does not fit at the present poses; `fresh`: nothing has been laid yet.
    pub fn short(&mut self, fresh: bool) -> f64 {
        let now = self.lanes();
        let changed: Vec<usize> = (0..now.len()).filter(|&k| fresh || now[k] != self.laid[k]).collect();
        if !fresh {
            let before: Vec<_> = changed.iter().map(|&k| self.laid[k]).collect();
            self.lay(&before, -1.0);
        }
        let after: Vec<_> = changed.iter().map(|&k| now[k]).collect();
        self.lay(&after, 1.0);
        self.laid.copy_from_slice(&now);
        self.move_blocks(fresh);
        self.laid_pose.copy_from_slice(self.pose);
        self.lacking()
    }

    fn lanes(&self) -> Vec<[f64; LANE]> {
        let s = self.s;
        let cell = |p: [f64; 2]| [floor_div(p[0] - s.x0, s.cell).clamp(0.0, s.nx as f64 - 1.0), floor_div(p[1] - s.y0, s.cell).clamp(0.0, s.ny as f64 - 1.0)];
        let edges: Vec<Option<[f64; 4]>> = (0..s.edges)
            .map(|e| {
                let (i, j) = (self.pads[0][e], self.pads[1][e]);
                (i >= 0 && self.body[i as usize] != self.body[j as usize]).then(|| {
                    let ([ax, ay], [bx, by]) = (cell(self.ends[0][e]), cell(self.ends[1][e]));
                    [ax, ay, bx, by]
                })
            })
            .collect();
        (0..s.lanes)
            .map(|k| match edges[self.lane_edge[k] as usize] {
                Some([ax, ay, bx, by]) => [ax, ay, bx, by, self.lane_mm[k], self.lane_row[k] as f64],
                None => [0.0, 0.0, 0.0, 0.0, 0.0, self.lane_row[k] as f64],
            })
            .collect()
    }

    /// Half of every lane along each of the two L-shaped ways, as steps of a running sum.
    fn lay(&mut self, lanes: &[[f64; LANE]], sign: f64) {
        for (along, field) in [(0, &mut *self.horizontal), (1, &mut *self.vertical)] {
            let across = 1 - along;
            let limit = if along == 0 { self.s.ny } else { self.s.nx } as i64;
            // [ny, nx + 1] for the horizontal runs, [ny + 1, nx] for the vertical ones
            let at = |a: i64, c: i64| if along == 0 { c as usize * (self.s.nx + 1) + a as usize } else { a as usize * self.s.nx + c as usize };
            for end in [across, across + 2] {
                for close in [false, true] {
                    for l in lanes {
                        let (p, q, c) = (l[along] as i64, l[along + 2] as i64, l[end] as i64 + l[5] as i64);
                        let (from, to) = (p.min(q), p.max(q) + 1);
                        if to - from > 1 && (0..limit).contains(&c) {
                            let w = sign * l[4] / 2.0;
                            field[at(if close { to } else { from }, c)] += if close { -w } else { w };
                        }
                    }
                }
            }
        }
    }

    fn move_blocks(&mut self, fresh: bool) {
        let moved: Vec<usize> = if fresh {
            (0..self.s.blocks).collect()
        } else {
            let bodies = (0..self.s.bodies).filter(|&b| self.pose[b] != self.laid_pose[b]);
            bodies.flat_map(|b| self.block_list[self.first_block[b] as usize..self.first_block[b + 1] as usize].iter().map(|&v| v as usize)).collect()
        };
        if !fresh {
            for &v in moved.iter().filter(|&&v| self.cells[v] >= 0) {
                self.taken[self.cells[v] as usize] += -self.block_mm2[v];
            }
        }
        for &v in &moved {
            self.cells[v] = self.block_cell(v);
            if self.cells[v] >= 0 {
                self.taken[self.cells[v] as usize] += self.block_mm2[v];
            }
        }
    }

    fn block_cell(&self, v: usize) -> i64 {
        let ([x, y, turn, on], s) = (self.pose[self.block_body[v] as usize], self.s);
        let q = (turn as i64).div_euclid(90).rem_euclid(4) as usize;
        let (cos, sin) = ([1.0, 0.0, -1.0, 0.0][q], [0.0, 1.0, 0.0, -1.0][q]);
        let (bx, by) = (self.block_x[v], self.block_y[v]);
        let i = floor_div(x + bx * cos + by * sin - s.x0, s.cell);
        let j = floor_div(y - bx * sin + by * cos - s.y0, s.cell);
        let inside = i >= 0.0 && i < s.nx as f64 && j >= 0.0 && j < s.ny as f64 && on > 0.0;
        if inside { (j * s.nx as f64 + i) as i64 } else { -1 }
    }

    fn lacking(&self) -> f64 {
        let (s, n) = (self.s, self.s.nx * self.s.ny);
        let (mut across, mut down) = (Vec::with_capacity(n), Vec::with_capacity(n));
        let mut column = vec![0.0; s.nx];
        for j in 0..s.ny {
            let mut row = 0.0;
            for i in 0..s.nx {
                let c = j * s.nx + i;
                let room = s.full * (self.free[c] - self.taken[c] / (s.cell * s.cell * s.layers)).max(0.0);
                row += self.horizontal[j * (s.nx + 1) + i];
                column[i] += self.vertical[c];
                across.push((row - room).max(0.0));
                down.push((column[i] - room).max(0.0));
            }
        }
        pairwise_sum(&across) + pairwise_sum(&down)
    }
}

/// numpy's `//` on floats.
fn floor_div(a: f64, b: f64) -> f64 {
    let rest = a % b;
    let mut div = (a - rest) / b;
    if rest != 0.0 && (b < 0.0) != (rest < 0.0) {
        div -= 1.0;
    }
    let floor = div.floor();
    if div - floor > 0.5 { floor + 1.0 } else { floor }
}

/// The order in which numpy adds up a contiguous array: halves down to 128 numbers, those in eight running sums.
fn pairwise_sum(v: &[f64]) -> f64 {
    let n = v.len();
    if n < 8 {
        return v.iter().fold(0.0, |s, x| s + x);
    }
    if n > 128 {
        let half = n / 2 - (n / 2) % 8;
        return pairwise_sum(&v[..half]) + pairwise_sum(&v[half..]);
    }
    let mut r = [0.0; 8];
    let whole = v.chunks_exact(8);
    let rest = whole.remainder();
    for eight in whole {
        for (s, x) in r.iter_mut().zip(eight) {
            *s += x;
        }
    }
    let sum = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    rest.iter().fold(sum, |s, x| s + x)
}
