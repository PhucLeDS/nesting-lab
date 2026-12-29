//! V3-D17 M7: coarse occupancy grid + chamfer distance transform -> largest empty discs of a layout.
use jagua_rs::entities::Layout;
use jagua_rs::geometry::geo_traits::CollidesWith;
use jagua_rs::geometry::primitives::Point;

/// Returns up to `n_top` (x, y, radius) empty discs (largest first, mutually mostly disjoint), cell size `cell` (mm).
pub fn build(l: &Layout, cell: f32, n_top: usize) -> Vec<(f32, f32, f32)> {
    let cb = l.container().outer_cd().bbox();
    let nx = ((cb.x_max - cb.x_min) / cell).ceil().max(1.0) as usize;
    let ny = ((cb.y_max - cb.y_min) / cell).ceil().max(1.0) as usize;
    let mut d = vec![1e9f32; nx * ny];
    for pi in l.placed_items().values() {
        let sh = pi.shape();
        let b = sh.bbox();
        let i0 = (((b.x_min - cb.x_min) / cell).floor().max(0.0)) as usize;
        let i1 = ((((b.x_max - cb.x_min) / cell).ceil()) as usize).min(nx);
        let j0 = (((b.y_min - cb.y_min) / cell).floor().max(0.0)) as usize;
        let j1 = ((((b.y_max - cb.y_min) / cell).ceil()) as usize).min(ny);
        for j in j0..j1 { for i in i0..i1 {
            let p = Point(cb.x_min + (i as f32 + 0.5) * cell, cb.y_min + (j as f32 + 0.5) * cell);
            if sh.collides_with(&p) { d[j * nx + i] = 0.0; }
        } }
    }
    let at = |d: &Vec<f32>, i: isize, j: isize| -> f32 { if i < 0 || j < 0 || i >= nx as isize || j >= ny as isize { 0.0 } else { d[j as usize * nx + i as usize] } };
    for j in 0..ny as isize { for i in 0..nx as isize {
        let v = d[j as usize * nx + i as usize];
        if v == 0.0 { continue; }
        let m = (at(&d, i - 1, j) + 1.0).min(at(&d, i, j - 1) + 1.0).min(at(&d, i - 1, j - 1) + 1.414).min(at(&d, i + 1, j - 1) + 1.414);
        d[j as usize * nx + i as usize] = v.min(m);
    } }
    for j in (0..ny as isize).rev() { for i in (0..nx as isize).rev() {
        let v = d[j as usize * nx + i as usize];
        if v == 0.0 { continue; }
        let m = (at(&d, i + 1, j) + 1.0).min(at(&d, i, j + 1) + 1.0).min(at(&d, i + 1, j + 1) + 1.414).min(at(&d, i - 1, j + 1) + 1.414);
        d[j as usize * nx + i as usize] = v.min(m);
    } }
    let mut cells: Vec<(f32, usize)> = d.iter().enumerate().filter(|(_, v)| **v >= 2.0 && **v < 1e8).map(|(k, v)| (*v, k)).collect();
    cells.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap());
    let mut out: Vec<(f32, f32, f32)> = vec![];
    for (v, k) in cells {
        let (i, j) = (k % nx, k / nx);
        let (x, y, r) = (cb.x_min + (i as f32 + 0.5) * cell, cb.y_min + (j as f32 + 0.5) * cell, v * cell);
        if out.iter().all(|(ox, oy, or)| ((x - ox).powi(2) + (y - oy).powi(2)).sqrt() >= 0.8 * (r.max(*or))) {
            out.push((x, y, r));
            if out.len() >= n_top { break; }
        }
    }
    out
}
