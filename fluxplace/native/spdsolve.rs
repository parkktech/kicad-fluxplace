// Voltages of a resistor network: conductances between nodes, some nodes held at 0, currents drawn at others.
// spdsolve IN OUT. IN (little endian): u64 n, m, r; m times u32 u, u32 v; m times f64 siemens; r times u32 held node; n times f64 ampere.
// OUT: n times f64 volt; NaN where no held node is reached.  Conjugate gradients with a symmetric Gauss-Seidel step.
use std::{env, fs};
fn find(p: &mut Vec<u32>, mut a: u32) -> u32 {
    while p[a as usize] != a { p[a as usize] = p[p[a as usize] as usize]; a = p[a as usize]; }
    a
}
fn main() {
    let a: Vec<String> = env::args().collect();
    let d = fs::read(&a[1]).expect("input");
    let mut at = 0usize;
    let mut take = |k: usize| { let s = &d[at..at + k]; at += k; s };
    let u64s = |s: &[u8]| u64::from_le_bytes(s.try_into().unwrap()) as usize;
    let u32s = |s: &[u8]| s.chunks(4).map(|c| u32::from_le_bytes(c.try_into().unwrap())).collect::<Vec<u32>>();
    let f64s = |s: &[u8]| s.chunks(8).map(|c| f64::from_le_bytes(c.try_into().unwrap())).collect::<Vec<f64>>();
    let (n, m, r) = (u64s(take(8)), u64s(take(8)), u64s(take(8)));
    let e = u32s(take(8 * m)); let g = f64s(take(8 * m)); let held = u32s(take(4 * r)); let cur = f64s(take(8 * n));
    let mut p: Vec<u32> = (0..n as u32).collect();
    for k in 0..m { if g[k] > 0.0 { let (x, y) = (find(&mut p, e[2 * k]), find(&mut p, e[2 * k + 1])); if x != y { p[x as usize] = y; } } }
    let mut root = vec![false; n]; let mut fix = vec![false; n];
    for &h in &held { let q = find(&mut p, h); root[q as usize] = true; fix[h as usize] = true; }
    let live: Vec<bool> = (0..n as u32).map(|i| { let q = find(&mut p, i); root[q as usize] }).collect();
    // compact rows of the free nodes
    let free = |i: usize| live[i] && !fix[i];
    let mut start = vec![0usize; n + 1]; let mut diag = vec![0f64; n];
    for k in 0..m { let (x, y) = (e[2 * k] as usize, e[2 * k + 1] as usize); if x == y || !(g[k] > 0.0) { continue; }
        diag[x] += g[k]; diag[y] += g[k]; if free(x) && free(y) { start[x + 1] += 1; start[y + 1] += 1; } }
    for i in 0..n { start[i + 1] += start[i]; }
    let mut fill = start.clone(); let mut col = vec![0u32; start[n]]; let mut val = vec![0f64; start[n]];
    for k in 0..m { let (x, y) = (e[2 * k] as usize, e[2 * k + 1] as usize); if x == y || !(g[k] > 0.0) || !free(x) || !free(y) { continue; }
        for (s, t) in [(x, y), (y, x)] { col[fill[s]] = t as u32; val[fill[s]] = g[k]; fill[s] += 1; } }
    let list: Vec<usize> = (0..n).filter(|&i| free(i) && diag[i] > 0.0).collect();
    let smooth = |r: &Vec<f64>, z: &mut Vec<f64>| {
        for &i in &list { let mut s = r[i]; for k in start[i]..start[i + 1] { let j = col[k] as usize; if j < i { s += val[k] * z[j]; } } z[i] = s / diag[i]; }
        for &i in list.iter().rev() { let mut s = 0.0; for k in start[i]..start[i + 1] { let j = col[k] as usize; if j > i { s += val[k] * z[j]; } } z[i] += s / diag[i]; }
    };
    let dot = |a: &Vec<f64>, b: &Vec<f64>| list.iter().map(|&i| a[i] * b[i]).sum::<f64>();
    let (mut x, mut res, mut z, mut q) = (vec![0f64; n], vec![0f64; n], vec![0f64; n], vec![0f64; n]);
    for &i in &list { res[i] = cur[i]; }
    smooth(&res, &mut z);
    let mut dir = z.clone(); let mut rz = dot(&res, &z); let goal = rz * 1e-13;
    let mut round = 0;
    while rz > goal && rz > 0.0 && round < 20000 {
        for &i in &list { let mut s = diag[i] * dir[i]; for k in start[i]..start[i + 1] { s -= val[k] * dir[col[k] as usize]; } q[i] = s; }
        let al = rz / dot(&dir, &q);
        for &i in &list { x[i] += al * dir[i]; res[i] -= al * q[i]; }
        smooth(&res, &mut z);
        let nw = dot(&res, &z); let be = nw / rz; rz = nw;
        for &i in &list { dir[i] = z[i] + be * dir[i]; }
        round += 1;
    }
    let ok = rz <= goal || rz <= 0.0;
    let out: Vec<u8> = (0..n).flat_map(|i| (if live[i] && ok { x[i] } else { f64::NAN }).to_le_bytes()).collect();
    fs::write(&a[2], out).expect("output");
    println!("{} nodes, {} rounds{}", list.len(), round, if ok { "" } else { ", not settled" });
}
