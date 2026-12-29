//! Exact 8-angle (45-degree grid) relative No-Fit Polygon (NFP) + bilinear loss table evaluator.
//!
//! For any discrete subset of the 8 multiples of 45 degrees (`0, 45, ..., 315`), both overlap
//! and surrogate collision loss between piece type `a` at rotation `ra * 45°`, position `p`
//! and piece type `b` at rotation `rb * 45°`, position `q` depend only on:
//!   - relative rotation `r = (rb - ra) mod 8`, and
//!   - rotated offset `R(-ra) * (q - p)`.
//!
//! Each `(a <= b, r)` grid is built lazily on first use with `OnceLock`:
//!   - cell code `0`: strictly outside NFP -> zero overlap,
//!   - cell code `1`: strictly inside NFP -> bilinear interpolated loss from 4 cell corners,
//!   - cell code `>= 2`: boundary cell -> exact convex-part half-plane test, then bilinear loss.
//!
//! Strictly gated behind `--opt` (`crate::sample::opt()`). Default behavior is untouched.
use crate::eval::fast::{self, Geo};
use crate::eval::sample_eval::{SampleEval, SampleEvaluator};
use crate::quantify::quantify_collision_poly_container;
use crate::quantify::tracker::{CollisionTracker, Period};
use jagua_rs::entities::{Item, Layout, PItemKey};
use jagua_rs::geometry::geo_enums::RotationRange;
use jagua_rs::geometry::primitives::{Rect, SPolygon};
use jagua_rs::geometry::DTransformation;
use std::cell::RefCell;
use std::f32::consts::{FRAC_1_SQRT_2 as S2_32, PI};
use std::f64::consts::FRAC_1_SQRT_2 as S2_64;
use std::sync::{Arc, OnceLock};

/// Active 8-angle NFP tables for the current `--opt` CLI run (when all allowed angles lie on the 45° grid).
pub static TAB: OnceLock<Tables> = OnceLock::new();

thread_local! {
    /// Optional per-thread shared NFP table (used by long-lived in-process workers to reuse
    /// precomputed NFP tables across hundreds of jobs & threads for the same dataset!).
    static ACTIVE_TAB: RefCell<Option<Arc<Tables>>> = const { RefCell::new(None) };
}

/// RAII guard restoring the previous thread-local NFP table on drop (panic-safe).
pub struct TabGuard(Option<Arc<Tables>>);

impl Drop for TabGuard {
    fn drop(&mut self) {
        ACTIVE_TAB.with(|c| {
            *c.borrow_mut() = self.0.take();
        });
    }
}

/// Bind a shared `Arc<Tables>` to the current thread until the returned guard is dropped.
pub fn set_thread_tab(tab: Option<Arc<Tables>>) -> TabGuard {
    let prev = ACTIVE_TAB.with(|c| std::mem::replace(&mut *c.borrow_mut(), tab));
    TabGuard(prev)
}

/// Access the active NFP tables for this thread (thread-local override first, else global `TAB`).
#[inline(always)]
pub fn with_active_tab<R>(f: impl FnOnce(&Tables) -> R) -> Option<R> {
    ACTIVE_TAB.with(|c| {
        let b = c.borrow();
        if let Some(t) = b.as_ref() {
            Some(f(t.as_ref()))
        } else {
            TAB.get().map(f)
        }
    })
}

type P2 = [f64; 2];

/// Exact (cos, sin) for k * 45° (k = 0..8).
const ROT8_F64: [(f64, f64); 8] = [
    (1.0, 0.0),
    (S2_64, S2_64),
    (0.0, 1.0),
    (-S2_64, S2_64),
    (-1.0, 0.0),
    (-S2_64, -S2_64),
    (0.0, -1.0),
    (S2_64, -S2_64),
];

const ROT8_F32: [(f32, f32); 8] = [
    (1.0, 0.0),
    (S2_32, S2_32),
    (0.0, 1.0),
    (-S2_32, S2_32),
    (-1.0, 0.0),
    (-S2_32, -S2_32),
    (0.0, -1.0),
    (S2_32, -S2_32),
];

/// Map an angle (radians) to its index in `0..8` (`k * 45°`), or `None` if off-grid.
#[inline(always)]
pub fn turned8(a: f32) -> Option<usize> {
    let u = a * (4.0 / PI);
    let k = u.round();
    ((u - k).abs() < 1e-3).then_some(((k as i32) & 7) as usize)
}

/// Outward NFP inflation (mm) to absorb f32 rounding on rotated boundary queries.
const TOUCH: f64 = 5e-4;

/// Convex polygon half-planes `nx * x + ny * y <= c` and its bounding box.
struct Poly {
    e: Vec<[f64; 3]>,
    bb: [f64; 4],
}

/// Loss at the lower-left corner of a cell plus cell code:
/// `0` = outside NFP, `1` = inside NFP everywhere, `>= 2` = `2 + first index in hp`.
#[derive(Clone, Copy, Default)]
struct Cell {
    v: f32,
    c: u32,
}

pub struct Grid {
    x0: f32,
    y0: f32,
    inv: f32,
    nx: usize,
    ny: usize,
    cell: Vec<Cell>,
    /// `[nx, ny, c, flag]` where flag `1.0` ends a convex part and `2.0` ends the cell's parts.
    hp: Vec<[f32; 4]>,
}

/// Outcome of a 45-degree NFP table lookup.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Hit {
    Clear,
    Interior(u32), // f32::to_bits(loss)
    Boundary,
}

impl Grid {
    fn new(polys: &[Poly], cells: f64, loss: impl Fn(f32, f32) -> f32) -> Grid {
        let b = polys.iter().fold(
            [f64::MAX, f64::MAX, f64::MIN, f64::MIN],
            |b, p| [b[0].min(p.bb[0]), b[1].min(p.bb[1]), b[2].max(p.bb[2]), b[3].max(p.bb[3])],
        );
        let (x0, y0) = ((b[0] - 0.01) as f32, (b[1] - 0.01) as f32);
        let (w, t) = ((b[2] + 0.01 - x0 as f64).max(1.0), (b[3] + 0.01 - y0 as f64).max(1.0));
        let inv = (1.0 / (w * t / cells).sqrt().max(2.0)) as f32;
        let h = 1.0 / inv as f64;
        let (nx, ny) = ((w / h) as usize + 1, (t / h) as usize + 1);
        let s = nx + 1;
        let mut code = vec![0u32; s * (ny + 1)];
        let mut edge: Vec<(u32, u32)> = vec![];

        let e: Vec<Vec<[f64; 3]>> = polys
            .iter()
            .map(|p| {
                p.e.iter()
                    .map(|l| [l[0], l[1], l[2] + TOUCH - l[0] * x0 as f64 - l[1] * y0 as f64])
                    .collect()
            })
            .collect();

        for (k, (p, e)) in polys.iter().zip(&e).enumerate() {
            let row = |y: f64| (((y - y0 as f64) / h).floor().max(0.0) as usize).min(ny - 1);
            for j in row(p.bb[1] - 0.01)..=row(p.bb[3] + 0.01) {
                let (ya, yb) = (j as f64 * h, (j + 1) as f64 * h);
                let (mut t0, mut t1, mut f0, mut f1) = (0i64, nx as i64 - 1, 0i64, nx as i64 - 1);
                for l in e {
                    let (lo, hi) = ((l[1] * ya).min(l[1] * yb), (l[1] * ya).max(l[1] * yb));
                    if l[0].abs() < 1e-12 {
                        if lo >= l[2] { t1 = -1; }
                        if hi > l[2] { f1 = -1; }
                        continue;
                    }
                    let a = ((l[2] - lo) / l[0] / h).clamp(-1e9, 1e9);
                    let b = ((l[2] - hi) / l[0] / h).clamp(-1e9, 1e9);
                    if l[0] > 0.0 {
                        t1 = t1.min(a.ceil() as i64 - 1);
                        f1 = f1.min(b.floor() as i64 - 1);
                    } else {
                        t0 = t0.max(a.floor() as i64);
                        f0 = f0.max(b.ceil() as i64);
                    }
                }
                for i in t0..=t1 {
                    let c = j * s + i as usize;
                    if i >= f0 && i <= f1 {
                        code[c] = 1;
                    } else if code[c] != 1 {
                        edge.push((c as u32, k as u32));
                    }
                }
            }
        }
        edge.retain(|q| code[q.0 as usize] != 1);
        edge.sort_unstable();
        let mut hp: Vec<[f32; 4]> = vec![];
        for g in edge.chunk_by(|a, b| a.0 == b.0) {
            let c = g[0].0 as usize;
            let (x, y) = ((c % s) as f64 * h, (c / s) as f64 * h);
            let at = hp.len();
            for &(_, k) in g {
                let n = hp.len();
                let (mut off, mut all) = (false, true);
                for l in &e[k as usize] {
                    let (a, b) = (l[0] * x, l[0] * (x + h));
                    let (p, q) = (l[1] * y, l[1] * (y + h));
                    if a.min(b) + p.min(q) >= l[2] { off = true; break; }
                    if a.max(b) + p.max(q) > l[2] {
                        hp.push([l[0] as f32, l[1] as f32, l[2] as f32, 0.0]);
                        all = false;
                    }
                }
                if off {
                    hp.truncate(n);
                } else if all {
                    hp.truncate(at);
                    code[c] = 1;
                    break;
                } else {
                    hp.last_mut().unwrap()[3] = 1.0;
                }
            }
            if hp.len() > at {
                hp.last_mut().unwrap()[3] = 2.0;
                code[c] = at as u32 + 2;
            }
        }
        let mut cell: Vec<Cell> = code.iter().map(|&c| Cell { v: 0.0, c }).collect();
        // Only precompute corner losses for strictly interior cells (code == 1); boundary cells
        // evaluate exact `fast::quantify` so coordinate descent sees exact grazing gradients,
        // and grid build avoids quantifying all outer boundary corners.
        for j in 0..=ny {
            for i in 0..=nx {
                let interior = [(0, 0), (1, 0), (0, 1), (1, 1)]
                    .iter()
                    .any(|(a, b)| i >= *a && j >= *b && code[(j - b) * s + i - a] == 1);
                if interior {
                    cell[j * s + i].v = loss((x0 as f64 + i as f64 * h) as f32, (y0 as f64 + j as f64 * h) as f32);
                }
            }
        }
        Grid { x0, y0, inv, nx, ny, cell, hp }
    }

    /// Exact overlap test: `Clear`, `Interior(bits)` (instant bilinear loss), or `Boundary` (caller uses exact quantify).
    #[inline(always)]
    pub fn query(&self, x: f32, y: f32) -> Hit {
        let (x, y) = (x - self.x0, y - self.y0);
        if !(x >= 0.0 && y >= 0.0) { return Hit::Clear; }
        let (u, v) = (x * self.inv, y * self.inv);
        let (i, j) = (u as usize, v as usize);
        if i >= self.nx || j >= self.ny { return Hit::Clear; }
        let s = self.nx + 1;
        let k = j * s + i;
        let c = self.cell[k].c;
        if c == 0 { return Hit::Clear; }
        if c == 1 {
            let (lo, hi) = (&self.cell[k..k + 2], &self.cell[k + s..k + s + 2]);
            let (u, v) = (u - i as f32, v - j as f32);
            let a = lo[0].v + u * (lo[1].v - lo[0].v);
            let b = hi[0].v + u * (hi[1].v - hi[0].v);
            let val = a + v * (b - a);
            return Hit::Interior(if val > 0.0 { val } else { 1e-4 }.to_bits());
        }
        if self.inside(c as usize - 2, x, y) { Hit::Boundary } else { Hit::Clear }
    }

    #[inline(always)]
    fn inside(&self, at: usize, x: f32, y: f32) -> bool {
        let mut all = true;
        for l in &self.hp[at..] {
            all &= l[0] * x + l[1] * y < l[2];
            if l[3] != 0.0 {
                if all { return true; }
                if l[3] == 2.0 { return false; }
                all = true;
            }
        }
        false
    }

    pub fn bytes(&self) -> usize {
        self.cell.len() * std::mem::size_of::<Cell>() + self.hp.len() * std::mem::size_of::<[f32; 4]>()
    }
}

fn cross(o: P2, a: P2, b: P2) -> f64 {
    (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
}

fn poly_area(v: &[P2]) -> f64 {
    (0..v.len())
        .map(|i| {
            let (a, b) = (v[i], v[(i + 1) % v.len()]);
            a[0] * b[1] - a[1] * b[0]
        })
        .sum::<f64>()
        * 0.5
}

/// Ear-clipping convex decomposition with greedy diagonal merging.
fn convex_parts(v: &[P2]) -> Vec<Vec<P2>> {
    let area = poly_area(v);
    let mut idx: Vec<usize> = if area > 0.0 { (0..v.len()).collect() } else { (0..v.len()).rev().collect() };
    let mut parts: Vec<Vec<usize>> = vec![];
    while idx.len() > 3 {
        let n = idx.len();
        let ear = (0..n)
            .filter(|&i| {
                let (a, b, c) = (idx[(i + n - 1) % n], idx[i], idx[(i + 1) % n]);
                cross(v[a], v[b], v[c]) > 0.0
                    && idx.iter().all(|&p| {
                        p == a
                            || p == b
                            || p == c
                            || !(cross(v[a], v[b], v[p]) >= 0.0
                                && cross(v[b], v[c], v[p]) >= 0.0
                                && cross(v[c], v[a], v[p]) >= 0.0)
                    })
            })
            .max_by(|&i, &j| {
                let q = |i: usize| {
                    let (a, b, c) = (v[idx[(i + n - 1) % n]], v[idx[i]], v[idx[(i + 1) % n]]);
                    cross(a, b, c) / (a[0] - c[0]).hypot(a[1] - c[1]).powi(2).max(1e-9)
                };
                q(i).total_cmp(&q(j))
            });
        let i = ear.unwrap_or_else(|| {
            (0..n)
                .min_by(|&i, &j| {
                    let q = |i: usize| cross(v[idx[(i + n - 1) % n]], v[idx[i]], v[idx[(i + 1) % n]]).abs();
                    q(i).total_cmp(&q(j))
                })
                .unwrap()
        });
        parts.push(vec![idx[(i + n - 1) % n], idx[i], idx[(i + 1) % n]]);
        idx.remove(i);
    }
    parts.push(idx);
    'merge: loop {
        for a in 0..parts.len() {
            for b in 0..parts.len() {
                if a != b {
                    let (p, q) = (&parts[a], &parts[b]);
                    for i in 0..p.len() {
                        let (s, t) = (p[i], p[(i + 1) % p.len()]);
                        let Some(j) = (0..q.len()).find(|&j| q[j] == t && q[(j + 1) % q.len()] == s) else { continue };
                        let mut m: Vec<usize> = (0..p.len()).map(|x| p[(i + 1 + x) % p.len()]).collect();
                        m.extend((2..q.len()).map(|x| q[(j + x) % q.len()]));
                        let k = m.len();
                        if (0..k).all(|x| cross(v[m[x]], v[m[(x + 1) % k]], v[m[(x + 2) % k]]) >= -1e-9) {
                            parts[a] = m;
                            parts.remove(b);
                            continue 'merge;
                        }
                    }
                }
            }
        }
        break;
    }
    parts.into_iter().map(|p| p.into_iter().map(|i| v[i]).collect()).collect()
}

/// Exact Minkowski difference `A - R_r B` as a union of convex polygons.
fn minkowski_diff(a_parts: &[Vec<P2>], b_parts: &[Vec<P2>], r: usize) -> Vec<Poly> {
    let (cs, sn) = ROT8_F64[r & 7];
    let mut out = Vec::with_capacity(a_parts.len() * b_parts.len());
    let low = |v: &[P2]| {
        v.iter()
            .copied()
            .min_by(|s, t| s[1].total_cmp(&t[1]).then(s[0].total_cmp(&t[0])))
            .unwrap()
    };
    let sup = |v: &[P2], n: P2| {
        v.iter().map(|x| x[0] * n[0] + x[1] * n[1]).fold(f64::MIN, f64::max)
    };
    for p in a_parts {
        for qb in b_parts {
            // -R_r(qb) preserves CCW orientation since det(-R_r) = +1.
            let q: Vec<P2> = qb
                .iter()
                .map(|v| [-(cs * v[0] - sn * v[1]), -(sn * v[0] + cs * v[1])])
                .collect();
            let mut edges: Vec<(f64, P2)> = [p, &q]
                .iter()
                .flat_map(|v| {
                    (0..v.len()).map(|i| {
                        let (s, t) = (v[i], v[(i + 1) % v.len()]);
                        [t[0] - s[0], t[1] - s[1]]
                    })
                })
                .filter(|d| d[0].hypot(d[1]) > 1e-9)
                .map(|d| (d[1].atan2(d[0]).rem_euclid(std::f64::consts::TAU), d))
                .collect();
            edges.sort_by(|x, y| x.0.total_cmp(&y.0));
            let (s, t) = (low(p), low(&q));
            let mut v = [s[0] + t[0], s[1] + t[1]];
            let mut bb = [f64::MAX, f64::MAX, f64::MIN, f64::MIN];
            let mut hp: Vec<[f64; 3]> = Vec::with_capacity(edges.len());
            for (_, d) in edges {
                let l = d[0].hypot(d[1]);
                let n = [d[1] / l, -d[0] / l];
                let c = sup(p, n) + sup(&q, n);
                if let Some(prev) = hp.last_mut() && prev[0] * n[0] + prev[1] * n[1] > 1.0 - 1e-10 {
                    prev[2] = prev[2].max(c);
                } else {
                    hp.push([n[0], n[1], c]);
                }
                bb = [bb[0].min(v[0]), bb[1].min(v[1]), bb[2].max(v[0]), bb[3].max(v[1])];
                v = [v[0] + d[0], v[1] + d[1]];
            }
            if hp.len() >= 2 && hp[0][0] * hp.last().unwrap()[0] + hp[0][1] * hp.last().unwrap()[1] > 1.0 - 1e-10 {
                let c = hp.pop().unwrap()[2];
                hp[0][2] = hp[0][2].max(c);
            }
            out.push(Poly { e: hp, bb });
        }
    }
    out
}

/// Lazy 8-angle relative NFP + loss tables for all unordered pairs `a <= b` and `r in 0..8`.
pub struct Tables {
    pub n: usize,
    cells: f64,
    bb: Vec<[[f32; 4]; 8]>,
    pen: Vec<f32>,
    geo: Vec<[Geo; 8]>,
    parts: Vec<Vec<Vec<P2>>>,
    /// Slot `(a, b, r)` for `a <= b`, indexed by `tri(a, b) * 8 + r`. Boxed so the table stays in L1.
    grids: Vec<OnceLock<Box<Grid>>>,
    /// Reverse lookup `(a, b, r)` for lazy initialization.
    meta: Vec<(u16, u16, u8)>,
}

impl Tables {
    /// Build lazy NFP tables from collision shapes `shapes`. Returns `None` if any polygon
    /// fails exact convex-part area coverage or if type count exceeds `max_types`.
    pub fn new(shapes: &[&SPolygon], cells: f64) -> Option<Tables> {
        let n = shapes.len();
        if n == 0 || n > 256 { return None; }
        let mut parts = Vec::with_capacity(n);
        for s in shapes {
            let mut v: Vec<P2> = s.vertices().iter().map(|p| [p.0 as f64, p.1 as f64]).collect();
            v.dedup_by(|a, b| (a[0] - b[0]).hypot(a[1] - b[1]) < 1e-6);
            if v.len() >= 2 && (v[0][0] - v.last().unwrap()[0]).hypot(v[0][1] - v.last().unwrap()[1]) < 1e-6 {
                v.pop();
            }
            if v.len() < 3 { return None; }
            let a = poly_area(&v).abs();
            if a < 1e-6 { return None; }
            let ps = convex_parts(&v);
            if ps.len() > 64 { return None; }
            let sum_a: f64 = ps.iter().map(|p| poly_area(p)).sum();
            if (sum_a - a).abs() > 1e-5 * a || ps.iter().any(|p| poly_area(p) < -1e-6 * a) {
                return None;
            }
            parts.push(ps);
        }
        let mut geo = Vec::with_capacity(n);
        let mut bb = Vec::with_capacity(n);
        let mut pen = Vec::with_capacity(n);
        for s in shapes {
            let mut g0 = Geo::default();
            g0.load(s);
            let mut arr: [Geo; 8] = std::array::from_fn(|_| g0.clone());
            for r in 1..8 {
                let (cs, sn) = ROT8_F32[r];
                arr[r].rotate_from_plain(&g0, (sn, cs));
            }
            bb.push(std::array::from_fn(|r| arr[r].bb));
            pen.push(g0.pen);
            geo.push(arr);
        }
        let n_pairs = n * (n + 1) / 2;
        let total = n_pairs * 8;
        let mut meta = Vec::with_capacity(total);
        for a in 0..n {
            for b in a..n {
                for r in 0..8u8 {
                    meta.push((a as u16, b as u16, r));
                }
            }
        }
        let grids = (0..total).map(|_| OnceLock::new()).collect();
        Some(Tables { n, cells, bb, pen, geo, parts, grids, meta })
    }

    #[inline(always)]
    fn tri(&self, a: usize, b: usize) -> usize {
        // Requires a <= b.
        a * (2 * self.n - a - 1) / 2 + b
    }

    #[inline(always)]
    fn grid(&self, k: usize) -> &Grid {
        if let Some(g) = self.grids[k].get() {
            return g;
        }
        self.build_grid(k)
    }

    #[cold]
    #[inline(never)]
    fn build_grid(&self, k: usize) -> &Grid {
        self.grids[k].get_or_init(|| {
            let (a, b, r) = self.meta[k];
            let (a, b, r) = (a as usize, b as usize, r as usize);
            let polys = minkowski_diff(&self.parts[a], &self.parts[b], r);
            let ga = &self.geo[a][0];
            let gb = &self.geo[b][r];
            Box::new(Grid::new(&polys, self.cells, |x, y| {
                fast::quantify(ga, (-x, -y), gb, f32::INFINITY).unwrap()
            }))
        })
    }

    /// Return `(grid_index, rot_index)` for moving piece `(ty, ra)` against stationary `(b, rb)`.
    #[inline(always)]
    fn pick_parts(&self, ty: usize, ra: usize, b: usize, rb: usize) -> (usize, usize) {
        if ty <= b {
            (self.tri(ty, b) * 8 + ((rb + 8 - ra) & 7), (12 - ra) & 7)
        } else {
            (self.tri(b, ty) * 8 + ((ra + 8 - rb) & 7), (8 - rb) & 7)
        }
    }

    /// Loss of piece `a` at `(ra, p)` against piece `b` at `(rb, q)`, `0.0` without overlap.
    #[inline(always)]
    pub fn loss(&self, (a, ra, p): (usize, usize, (f32, f32)), (b, rb, q): (usize, usize, (f32, f32))) -> f32 {
        let (k, rot) = self.pick_parts(a, ra, b, rb);
        let (cs, sn) = ROT8_F32[rot];
        let (dx, dy) = (p.0 - q.0, p.1 - q.1);
        match self.grid(k).query(dx * cs - dy * sn, dx * sn + dy * cs) {
            Hit::Clear => 0.0,
            Hit::Interior(bits) => f32::from_bits(bits),
            Hit::Boundary => fast::quantify(&self.geo[a][ra], (dx, dy), &self.geo[b][rb], f32::INFINITY).unwrap(),
        }
    }

    pub fn bytes(&self) -> usize {
        self.grids.iter().filter_map(|g| g.get()).map(|g| g.bytes()).sum()
    }

    #[inline(always)]
    pub fn item_bb(&self, ty: usize, r: usize, pos: (f32, f32)) -> [f32; 4] {
        let g = self.bb[ty][r];
        [g[0] + pos.0, g[1] + pos.1, g[2] + pos.0, g[3] + pos.1]
    }

    #[inline(always)]
    pub fn item_pen2(&self, ty: usize) -> f32 {
        self.pen[ty] * self.pen[ty]
    }
}

/// Public 45°-grid angle index helper (`0..8`, `None` if off-grid).
#[inline(always)]
pub fn angle_idx8(a: f32) -> Option<usize> {
    turned8(a)
}

#[derive(Clone, Copy)]
struct Ent {
    x: f32,
    y: f32,
    w: f32,
    /// Precomputed `tri(min(ty, b), max(ty, b)) * 8` (supports n <= 256 -> max ~263168).
    base_k: u32,
    /// Low 3 bits: `rb`, bit 3 (`8`): `ty > b` flag, bits 4..16: `b` (0..256).
    meta: u32,
}

#[derive(Default)]
struct Scratch {
    bx: [Vec<f32>; 4],
    ent: Vec<Ent>,
}

thread_local! {
    static SCR: RefCell<Vec<Scratch>> = const { RefCell::new(vec![]) };
}

pub struct Nfp45Evaluator<'a> {
    t: &'a Tables,
    s: Scratch,
    ty: usize,
    cont: Rect,
    wc: f32,
    pen2: f32,
    period: Option<Period>,
    n: usize,
}

impl<'a> Nfp45Evaluator<'a> {
    /// Returns `None` if `item` or any placed item has an orientation off the 45° grid or type count mismatches.
    pub fn new(t: &'a Tables, l: &Layout, item: &Item, me: PItemKey, ct: &CollisionTracker) -> Option<Self> {
        let ty = item.idx();
        if ty >= t.n { return None; }
        match item.allowed_orientations().rotations() {
            RotationRange::Discrete(angs) if !angs.is_empty() && angs.iter().all(|&a| turned8(a).is_some()) => {}
            _ => return None,
        }
        let c = crate::prof::now();
        let mut s = SCR.with_borrow_mut(|v| v.pop()).unwrap_or_default();
        for b in &mut s.bx { b.clear(); }
        s.ent.clear();
        let p = ct.period;
        let (lo, hi) = match p {
            Some(p) => (p.m - p.d, p.m + p.w + p.d),
            None => (f32::MIN, f32::MAX),
        };
        for (pk, pi) in l.placed_items() {
            if pk == me { continue; }
            let b = pi.item().idx();
            if b >= t.n {
                SCR.with_borrow_mut(|v| v.push(s));
                return None;
            }
            let d = pi.d_transf();
            let Some(rb) = turned8(d.rotation()) else {
                SCR.with_borrow_mut(|v| v.push(s));
                return None;
            };
            let bb = t.bb[b][rb];
            let (x0, y) = d.translation();
            let w = ct.get_pair_weight(me, pk);
            let (base_k, meta) = if ty <= b {
                ((t.tri(ty, b) * 8) as u32, (rb as u32) | ((b as u32) << 4))
            } else {
                ((t.tri(b, ty) * 8) as u32, (rb as u32) | 8 | ((b as u32) << 4))
            };
            for o in std::iter::once(0.0).chain(p.iter().flat_map(|p| p.offsets())) {
                let x = x0 + o;
                if bb[2] + x < lo || bb[0] + x > hi { continue; }
                for (v, val) in s.bx.iter_mut().zip([bb[0] + x, bb[1] + y, bb[2] + x, bb[3] + y]) { v.push(val); }
                s.ent.push(Ent { x, y, w, base_k, meta });
            }
        }
        fast::pad_boxes(&mut s.bx);
        crate::prof::add(11, c);
        Some(Self {
            t,
            s,
            ty,
            cont: l.container().outer_cd().bbox(),
            wc: ct.get_container_weight(me),
            pen2: t.pen[ty] * t.pen[ty],
            period: p,
            n: 0,
        })
    }

    /// Zero-Layout / zero-CDE flat evaluator constructor over dense `0..n` arrays (non-periodic).
    pub fn new_flat(
        t: &'a Tables,
        cont: Rect,
        me_idx: usize,
        ty_arr: &[usize],
        rot_arr: &[usize],
        pos_arr: &[(f32, f32)],
        bb_arr: &[[f32; 4]],
        ct: &CollisionTracker,
    ) -> Self {
        let c = crate::prof::now();
        let ty = ty_arr[me_idx];
        let mut s = SCR.with_borrow_mut(|v| v.pop()).unwrap_or_default();
        for b in &mut s.bx { b.clear(); }
        s.ent.clear();
        let n_items = ty_arr.len();
        for j in 0..n_items {
            if j == me_idx { continue; }
            let b = ty_arr[j];
            let rb = rot_arr[j];
            let (x, y) = pos_arr[j];
            let bb = bb_arr[j];
            let w = ct.pair_collisions[(me_idx, j)].weight;
            let (base_k, meta) = if ty <= b {
                ((t.tri(ty, b) * 8) as u32, (rb as u32) | ((b as u32) << 4))
            } else {
                ((t.tri(b, ty) * 8) as u32, (rb as u32) | 8 | ((b as u32) << 4))
            };
            s.bx[0].push(bb[0]);
            s.bx[1].push(bb[1]);
            s.bx[2].push(bb[2]);
            s.bx[3].push(bb[3]);
            s.ent.push(Ent { x, y, w, base_k, meta });
        }
        fast::pad_boxes(&mut s.bx);
        crate::prof::add(11, c);
        Self {
            t,
            s,
            ty,
            cont,
            wc: ct.container_collisions[me_idx].weight,
            pen2: t.pen[ty] * t.pen[ty],
            period: None,
            n: 0,
        }
    }

    #[inline(always)]
    fn eval(&mut self, dt: DTransformation, ub: Option<SampleEval>) -> SampleEval {
        self.n += 1;
        let bound = match ub {
            Some(SampleEval::Collision { loss }) => loss,
            Some(SampleEval::Clear { .. }) => 0.0,
            _ => f32::INFINITY,
        };
        let dt = match self.period { Some(p) => p.wrap(dt), None => dt };
        let (d, r) = (dt.translation(), turned8(dt.rotation()).expect("45-degree grid angle"));
        let g = self.t.bb[self.ty][r];
        let bb = [g[0] + d.0, g[1] + d.1, g[2] + d.0, g[3] + d.1];
        let (mut loss, mut any) = fast::outside(bb, self.cont, self.period, self.pen2 * self.wc);
        if loss > bound { return SampleEval::Invalid; }
        let mut c = [0u32; 256];
        let n = fast::overlapping_aabb_boxes(&self.s.bx, bb, &mut c);
        let (cs_le, sn_le) = ROT8_F32[(12 - r) & 7];
        for &i in &c[..n] {
            let e = &self.s.ent[i as usize];
            let rb = (e.meta & 7) as usize;
            let (dx, dy) = (d.0 - e.x, d.1 - e.y);
            let (k, gx, gy) = if (e.meta & 8) == 0 {
                (e.base_k as usize + ((rb + 8 - r) & 7), dx * cs_le - dy * sn_le, dx * sn_le + dy * cs_le)
            } else {
                let (cs, sn) = ROT8_F32[(8 - rb) & 7];
                (e.base_k as usize + ((r + 8 - rb) & 7), dx * cs - dy * sn, dx * sn + dy * cs)
            };
            match self.t.grid(k).query(gx, gy) {
                Hit::Clear => {}
                Hit::Interior(bits) => {
                    any = true;
                    loss += f32::from_bits(bits) * e.w;
                    if loss > bound { return SampleEval::Invalid; }
                }
                Hit::Boundary => {
                    if bound <= 0.0 { return SampleEval::Invalid; }
                    any = true;
                    let b = (e.meta >> 4) as usize;
                    match fast::quantify(&self.t.geo[self.ty][r], (dx, dy), &self.t.geo[b][rb], (bound - loss) / e.w) {
                        Some(v) => {
                            loss += v * e.w;
                            if loss > bound { return SampleEval::Invalid; }
                        }
                        None => return SampleEval::Invalid,
                    }
                }
            }
        }
        if any { SampleEval::Collision { loss } } else { SampleEval::Clear { loss: 0.0 } }
    }
}

impl Drop for Nfp45Evaluator<'_> {
    fn drop(&mut self) {
        let s = std::mem::take(&mut self.s);
        SCR.with_borrow_mut(|v| v.push(s));
    }
}

impl SampleEvaluator for Nfp45Evaluator<'_> {
    fn evaluate_sample(&mut self, dt: DTransformation, ub: Option<SampleEval>) -> SampleEval {
        let t = crate::prof::now();
        let r = self.eval(dt, ub);
        crate::prof::add(1, t);
        r
    }
    fn n_evals(&self) -> usize { self.n }
}

/// Exact NFP-table equivalent of `fast::losses`; returns `None` if any piece is off the 45° grid.
pub fn losses(t: &Tables, l: &Layout, pk: PItemKey, p: Option<Period>, f: &mut impl FnMut(PItemKey, f32)) -> Option<f32> {
    let pi = &l.placed_items()[pk];
    let (ty, dt, sh) = (pi.item().idx(), pi.d_transf(), pi.shape());
    if ty >= t.n { return None; }
    let (d, ra) = (dt.translation(), turned8(dt.rotation())?);
    if l.placed_items().values().any(|q| q.item().idx() >= t.n || turned8(q.d_transf().rotation()).is_none()) {
        return None;
    }
    let ga = t.bb[ty][ra];
    let bb = [ga[0] + d.0, ga[1] + d.1, ga[2] + d.0, ga[3] + d.1];
    let mut cont = p.map_or(0.0, |p| p.self_loss(sh));
    let c = l.container().outer_cd().bbox();
    if !(c.x_min < bb[0] && bb[2] < c.x_max && c.y_min < bb[1] && bb[3] < c.y_max) {
        cont += quantify_collision_poly_container(sh, c);
    }
    for (k, q) in l.placed_items() {
        if k == pk { continue; }
        let (b, e) = (q.item().idx(), q.d_transf());
        let ((x, y), rb) = (e.translation(), turned8(e.rotation()).unwrap());
        let gb = t.bb[b][rb];
        if bb[1] > gb[3] + y || bb[3] < gb[1] + y { continue; }
        let mut v = 0.0;
        for o in std::iter::once(0.0).chain(p.iter().flat_map(|p| p.offsets())) {
            if bb[0] - o > gb[2] + x || bb[2] - o < gb[0] + x { continue; }
            v += t.loss((ty, ra, d), (b, rb, (x + o, y)));
        }
        if v > 0.0 { f(k, v); }
    }
    Some(cont)
}

/// Exact NFP-table loss recomputation over dense flat `0..n` arrays (non-periodic, zero CDE/Layout touch).
pub fn flat_losses(
    t: &Tables,
    cont: Rect,
    me: usize,
    ty_arr: &[usize],
    rot_arr: &[usize],
    pos_arr: &[(f32, f32)],
    bb_arr: &[[f32; 4]],
    exempt: bool,
    ct: &mut CollisionTracker,
) {
    let ta = ty_arr[me];
    let ra = rot_arr[me];
    let pa = pos_arr[me];
    let bba = bb_arr[me];
    ct.container_collisions[me].loss = if exempt {
        0.0
    } else {
        fast::outside(bba, cont, None, t.pen[ta] * t.pen[ta]).0
    };
    let n = ty_arr.len();
    for j in 0..n {
        if j == me { continue; }
        let bbb = bb_arr[j];
        if bba[0] > bbb[2] || bba[2] < bbb[0] || bba[1] > bbb[3] || bba[3] < bbb[1] {
            ct.pair_collisions[(me, j)].loss = 0.0;
        } else {
            ct.pair_collisions[(me, j)].loss = t.loss((ta, ra, pa), (ty_arr[j], rot_arr[j], pos_arr[j]));
        }
    }
}

/// Triangular `losses_all` using 8-angle NFP tables; returns `false` if any piece is off-grid.
pub fn losses_all(t: &Tables, l: &Layout, p: Option<Period>, ot: &mut CollisionTracker) -> bool {
    let mut items: Vec<(PItemKey, usize, usize, usize, (f32, f32), [f32; 4])> = Vec::with_capacity(l.placed_items().len());
    for (pk, pi) in l.placed_items() {
        let ty = pi.item().idx();
        if ty >= t.n { return false; }
        let Some(r) = turned8(pi.d_transf().rotation()) else { return false; };
        let d = pi.d_transf().translation();
        let g = t.bb[ty][r];
        let bb = [g[0] + d.0, g[1] + d.1, g[2] + d.0, g[3] + d.1];
        items.push((pk, ot.pk_idx_map[pk], ty, r, d, bb));
    }
    let c = l.container().outer_cd().bbox();
    for &(pk, idx, _, _, _, bb) in &items {
        let sh = l.placed_items()[pk].shape();
        let mut cont = p.map_or(0.0, |p| p.self_loss(sh));
        if !(c.x_min < bb[0] && bb[2] < c.x_max && c.y_min < bb[1] && bb[3] < c.y_max) {
            cont += quantify_collision_poly_container(sh, c);
        }
        ot.container_collisions[idx].loss = cont;
    }
    for x in 0..items.len() {
        let (_, idxa, ta, ra, pa, bba) = items[x];
        for y in (x + 1)..items.len() {
            let (_, idxb, tb, rb, pb, bbb) = items[y];
            if bba[1] > bbb[3] || bba[3] < bbb[1] { continue; }
            let mut v = 0.0;
            for o in std::iter::once(0.0).chain(p.iter().flat_map(|p| p.offsets())) {
                if bba[0] - o > bbb[2] || bba[2] - o < bbb[0] { continue; }
                v += t.loss((ta, ra, pa), (tb, rb, (pb.0 + o, pb.1)));
            }
            if v > 0.0 {
                ot.pair_collisions[(idxa, idxb)].loss = v;
            }
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn turned8_covers_all_45_deg_multiples() {
        use std::f32::consts::TAU;
        for k in 0..8 {
            let rad = ((k * 45) as f32).to_radians();
            assert_eq!(turned8(rad), Some(k));
            assert_eq!(turned8(rad + TAU), Some(k));
            assert_eq!(turned8(rad - TAU), Some(k));
            assert_eq!(turned8(-rad), Some((8 - k) & 7));
        }
        assert_eq!(turned8(0.3), None);
        assert_eq!(turned8((22.5f32).to_radians()), None);
        assert_eq!(turned8(f32::NAN), None);
    }
}
