//! Pure-translation (2-DOF per piece) Mehrotra interior-point LP and exact-polygon
//! strip-packing compactor for 0°/180° Finals markers (zero required knife gap).
//!
//! Works directly in official Section 5 coordinates:
//!   angle = 0°:   Q = T + P
//!   angle = 180°: Q = T - P
//! Supports locked (frozen) pieces that never move (`dx = dy = 0`).
use std::cell::RefCell;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

pub type P2 = [f64; 2];

#[inline(always)]
fn madd(a: f64, b: f64, c: f64) -> f64 {
    if cfg!(target_feature = "fma") { a.mul_add(b, c) } else { a * b + c }
}

pub const NONE: u32 = u32::MAX;

/// Linear inequality: a[0]*dx_i + a[1]*dy_i + c[0]*dx_j + c[1]*dy_j + w*dw + s*sl <= b
/// Invariant: if j != NONE then i != NONE and i < j.
#[derive(Clone, Copy)]
pub struct Row2 {
    pub i: u32,
    pub j: u32,
    pub a: [f64; 2],
    pub c: [f64; 2],
    pub w: f64,
    pub s: f64,
    pub b: f64,
}

impl Row2 {
    #[inline]
    pub fn empty(w: f64, s: f64, b: f64) -> Self {
        Self { i: NONE, j: NONE, a: [0.0; 2], c: [0.0; 2], w, s, b }
    }

    #[inline]
    pub fn add_piece(&mut self, p: u32, gx: f64, gy: f64) {
        if self.i == NONE {
            self.i = p;
            self.a = [gx, gy];
        } else if self.i == p {
            self.a[0] += gx;
            self.a[1] += gy;
        } else if self.j == NONE {
            if p < self.i {
                self.j = self.i;
                self.c = self.a;
                self.i = p;
                self.a = [gx, gy];
            } else {
                self.j = p;
                self.c = [gx, gy];
            }
        } else {
            debug_assert_eq!(self.j, p);
            self.c[0] += gx;
            self.c[1] += gy;
        }
    }
}

pub struct Lp2 {
    pub n: usize,
    pub rows: Vec<Row2>,
    /// Objective of length 2*n + 2: [dx_0, dy_0, ..., dw, sl]
    pub q: Vec<f64>,
}

#[derive(Default)]
struct Lp2Work {
    x: Vec<f64>,
    s: Vec<f64>,
    z: Vec<f64>,
    ax: Vec<f64>,
    adx: Vec<f64>,
    tm: Vec<f64>,
    d: Vec<f64>,
    rp: Vec<f64>,
    ds: Vec<f64>,
    dz: Vec<f64>,
    rc: Vec<f64>,
    rd: Vec<f64>,
    g: Vec<f64>,
    h: Vec<f64>,
}

thread_local! {
    static LP2_WORK: RefCell<Lp2Work> = RefCell::new(Lp2Work::default());
}

impl Lp2 {
    pub fn solve(&self, tol: f64) -> Option<(Vec<f64>, usize)> {
        self.solve_cancellable(tol, None)
    }

    pub fn solve_cancellable(
        &self,
        tol: f64,
        cancel: Option<&AtomicBool>,
    ) -> Option<(Vec<f64>, usize)> {
        let nn = 2 * self.n + 2;
        let max_diff = self.rows.iter()
            .filter(|r| r.j != NONE)
            .map(|r| (r.j - r.i) as usize)
            .max()
            .unwrap_or(0);
        let band = 2 * (max_diff + 1);
        LP2_WORK.with(|cell| {
            let mut wk = cell.borrow_mut();
            if band + 32 < nn {
                self.solve_as::<true>(tol, band, &mut wk, cancel)
            } else {
                self.solve_as::<false>(tol, band, &mut wk, cancel)
            }
        })
    }

    fn solve_as<const BAND: bool>(
        &self,
        tol: f64,
        band: usize,
        wk: &mut Lp2Work,
        cancel: Option<&AtomicBool>,
    ) -> Option<(Vec<f64>, usize)> {
        let (m, nn) = (self.rows.len(), 2 * self.n + 2);
        if m == 0 {
            return Some((vec![0.0; nn], 0));
        }
        let (iw, is) = (nn - 2, nn - 1);
        let st = if BAND { band + 3 } else { nn };
        let edge = (nn - 2) * (band + 4);
        let at = |r: usize, c: usize| {
            if BAND && c >= nn - 2 {
                edge + 2 * r + c + 2 - nn
            } else {
                r * st + c
            }
        };

        wk.x.clear();
        wk.x.resize(nn, 0.0);
        let sl0 = self.rows.iter().filter(|r| r.s != 0.0).map(|r| -r.b).fold(0.0, f64::max) + 0.1;
        wk.x[is] = sl0;
        let l1 = if BAND { 0.5 } else { 0.05 };
        wk.s.clear();
        wk.s.extend(self.rows.iter().map(|r| (r.b - r.s * sl0).max(l1)));
        let mu0 = self.q[is] / self.rows.iter().zip(&wk.s).map(|(r, s)| -r.s / s).sum::<f64>().max(1e-9);
        wk.z.clear();
        wk.z.extend(wk.s.iter().map(|s| mu0 / s));

        wk.ax.resize(m, 0.0);
        wk.adx.resize(m, 0.0);
        wk.tm.resize(m, 0.0);
        wk.d.resize(m, 0.0);
        wk.rp.resize(m, 0.0);
        wk.ds.resize(m, 0.0);
        wk.dz.resize(m, 0.0);
        wk.rc.resize(m, 0.0);
        wk.rd.resize(nn, 0.0);
        wk.g.resize(nn, 0.0);
        let h_len = if BAND { edge + 2 * nn } else { nn * nn };
        wk.h.resize(h_len, 0.0);

        let x = &mut wk.x[..nn];
        let s = &mut wk.s[..m];
        let z = &mut wk.z[..m];
        let ax = &mut wk.ax[..m];
        let adx = &mut wk.adx[..m];
        let tm = &mut wk.tm[..m];
        let d = &mut wk.d[..m];
        let rp = &mut wk.rp[..m];
        let ds = &mut wk.ds[..m];
        let dz = &mut wk.dz[..m];
        let rc = &mut wk.rc[..m];
        let rd = &mut wk.rd[..nn];
        let g = &mut wk.g[..nn];
        let h = &mut wk.h[..h_len];

        let mul_ax = |x: &[f64], out: &mut [f64]| {
            let (xw, xs) = (x[iw], x[is]);
            for (r, o) in self.rows.iter().zip(out.iter_mut()) {
                let mut v = madd(r.w, xw, r.s * xs);
                if r.i != NONE {
                    let k = 2 * r.i as usize;
                    v = madd(r.a[0], x[k], madd(r.a[1], x[k + 1], v));
                    if r.j != NONE {
                        let l = 2 * r.j as usize;
                        v = madd(r.c[0], x[l], madd(r.c[1], x[l + 1], v));
                    }
                }
                *o = v;
            }
        };

        let mul_atz = |v_in: &[f64], out: &mut [f64]| {
            out.fill(0.0);
            for (r, &zv) in self.rows.iter().zip(v_in.iter()) {
                out[iw] = madd(r.w, zv, out[iw]);
                out[is] = madd(r.s, zv, out[is]);
                if r.i != NONE {
                    let k = 2 * r.i as usize;
                    out[k] = madd(r.a[0], zv, out[k]);
                    out[k + 1] = madd(r.a[1], zv, out[k + 1]);
                    if r.j != NONE {
                        let l = 2 * r.j as usize;
                        out[l] = madd(r.c[0], zv, out[l]);
                        out[l + 1] = madd(r.c[1], zv, out[l + 1]);
                    }
                }
            }
        };

        for it in 0..45 {
            if cancel.is_some_and(|c| c.load(Ordering::Relaxed)) {
                return None;
            }
            mul_ax(x, ax);
            let mut pinf = 0.0f64;
            for (((r, row), &a), &sv) in rp.iter_mut().zip(&self.rows).zip(ax.iter()).zip(s.iter()) {
                let rv = row.b - a - sv;
                *r = rv;
                let ar = rv.abs();
                if ar > pinf { pinf = ar; }
            }
            let mu = dot(s, z) / m as f64;
            mul_atz(z, rd);
            let mut dinf = 0.0f64;
            for c in 0..nn {
                let rv = -self.q[c] - rd[c];
                rd[c] = rv;
                let ar = rv.abs();
                if ar > dinf { dinf = ar; }
            }
            if !mu.is_finite() { return None; }
            if mu * m as f64 <= tol && pinf <= 1e-6 && dinf <= 1e-4 {
                return Some((x.to_vec(), it));
            }

            h.fill(0.0);
            for k in 0..m { d[k] = z[k] / s[k]; }
            for (row, &dk) in self.rows.iter().zip(d.iter()) {
                let (w, sv) = (row.w, row.s);
                if w != 0.0 {
                    h[at(iw, iw)] = madd(dk * w, w, h[at(iw, iw)]);
                    if sv != 0.0 { h[at(iw, is)] = madd(dk * w, sv, h[at(iw, is)]); }
                }
                if sv != 0.0 {
                    h[at(is, is)] = madd(dk * sv, sv, h[at(is, is)]);
                }
                if row.i != NONE {
                    let i0 = 2 * row.i as usize;
                    let (a0, a1) = (row.a[0], row.a[1]);
                    let (da0, da1) = (dk * a0, dk * a1);
                    h[at(i0, i0)] = madd(da0, a0, h[at(i0, i0)]);
                    h[at(i0, i0 + 1)] = madd(da0, a1, h[at(i0, i0 + 1)]);
                    h[at(i0 + 1, i0 + 1)] = madd(da1, a1, h[at(i0 + 1, i0 + 1)]);
                    if w != 0.0 {
                        h[at(i0, iw)] = madd(da0, w, h[at(i0, iw)]);
                        h[at(i0 + 1, iw)] = madd(da1, w, h[at(i0 + 1, iw)]);
                    }
                    if sv != 0.0 {
                        h[at(i0, is)] = madd(da0, sv, h[at(i0, is)]);
                        h[at(i0 + 1, is)] = madd(da1, sv, h[at(i0 + 1, is)]);
                    }
                    if row.j != NONE {
                        let j0 = 2 * row.j as usize;
                        let (c0, c1) = (row.c[0], row.c[1]);
                        let (dc0, dc1) = (dk * c0, dk * c1);
                        h[at(j0, j0)] = madd(dc0, c0, h[at(j0, j0)]);
                        h[at(j0, j0 + 1)] = madd(dc0, c1, h[at(j0, j0 + 1)]);
                        h[at(j0 + 1, j0 + 1)] = madd(dc1, c1, h[at(j0 + 1, j0 + 1)]);
                        h[at(i0, j0)] = madd(da0, c0, h[at(i0, j0)]);
                        h[at(i0, j0 + 1)] = madd(da0, c1, h[at(i0, j0 + 1)]);
                        h[at(i0 + 1, j0)] = madd(da1, c0, h[at(i0 + 1, j0)]);
                        h[at(i0 + 1, j0 + 1)] = madd(da1, c1, h[at(i0 + 1, j0 + 1)]);
                        if w != 0.0 {
                            h[at(j0, iw)] = madd(dc0, w, h[at(j0, iw)]);
                            h[at(j0 + 1, iw)] = madd(dc1, w, h[at(j0 + 1, iw)]);
                        }
                        if sv != 0.0 {
                            h[at(j0, is)] = madd(dc0, sv, h[at(j0, is)]);
                            h[at(j0 + 1, is)] = madd(dc1, sv, h[at(j0 + 1, is)]);
                        }
                    }
                }
            }

            if !(if BAND { cholesky_band(h, nn, band) } else { cholesky(h, nn) }) {
                return None;
            }

            let mut al = (0.0, 0.0);
            for pass in 0..2 {
                if pass == 0 {
                    for k in 0..m { rc[k] = -s[k] * z[k]; }
                } else {
                    let mut t = [0.0; 4];
                    for k in 0..m / 4 {
                        for c in 0..4 {
                            let idx = 4 * k + c;
                            t[c] += (s[idx] + al.0 * ds[idx]) * (z[idx] + al.1 * dz[idx]);
                        }
                    }
                    for idx in (m / 4) * 4..m {
                        t[0] += (s[idx] + al.0 * ds[idx]) * (z[idx] + al.1 * dz[idx]);
                    }
                    let aff = t.iter().sum::<f64>() / m as f64;
                    let sg = (aff / mu).powi(3) * mu;
                    for k in 0..m { rc[k] = sg - s[k] * z[k] - ds[k] * dz[k]; }
                }
                for k in 0..m {
                    rc[k] /= s[k];
                    tm[k] = rc[k] - d[k] * rp[k];
                }
                mul_atz(tm, g);
                for c in 0..nn { g[c] = rd[c] - g[c]; }
                if BAND { back_band(h, nn, band, g) } else { back(h, nn, g) }
                mul_ax(g, adx);
                for k in 0..m {
                    ds[k] = rp[k] - adx[k];
                    dz[k] = rc[k] - d[k] * ds[k];
                }
                al = (max_step(s, ds), max_step(z, dz));
            }
            let (ap, ad) = ((0.995 * al.0).min(1.0), (0.995 * al.1).min(1.0));
            for c in 0..nn { x[c] += ap * g[c]; }
            for (sv, &dv) in s.iter_mut().zip(ds.iter()) { *sv = (*sv + ap * dv).max(1e-14); }
            for (zv, &dv) in z.iter_mut().zip(dz.iter()) { *zv = (*zv + ad * dv).max(1e-14); }
        }
        None
    }
}

#[inline]
fn cross(o: P2, a: P2, b: P2) -> f64 {
    (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
}

pub fn poly_area_signed(v: &[P2]) -> f64 {
    (0..v.len())
        .map(|i| {
            let (a, b) = (v[i], v[(i + 1) % v.len()]);
            a[0] * b[1] - a[1] * b[0]
        })
        .sum::<f64>()
        * 0.5
}

pub fn convex_hull(v: &[P2]) -> Vec<P2> {
    let mut pts = v.to_vec();
    pts.sort_by(|a, b| a[0].total_cmp(&b[0]).then(a[1].total_cmp(&b[1])));
    pts.dedup_by(|a, b| (a[0] - b[0]).hypot(a[1] - b[1]) < 1e-9);
    if pts.len() <= 3 { return pts; }
    let mut lower = vec![];
    for p in &pts {
        while lower.len() >= 2 && cross(lower[lower.len() - 2], lower[lower.len() - 1], *p) <= 0.0 {
            lower.pop();
        }
        lower.push(*p);
    }
    let mut upper = vec![];
    for p in pts.iter().rev() {
        while upper.len() >= 2 && cross(upper[upper.len() - 2], upper[upper.len() - 1], *p) <= 0.0 {
            upper.pop();
        }
        upper.push(*p);
    }
    lower.pop();
    upper.pop();
    lower.extend(upper);
    lower
}

/// Ear-clipping convex decomposition with greedy diagonal merging.
pub fn convex_parts(raw: &[P2]) -> Vec<Vec<P2>> {
    let mut v = raw.to_vec();
    v.dedup_by(|a, b| (a[0] - b[0]).hypot(a[1] - b[1]) < 1e-7);
    if v.len() >= 2 && (v[0][0] - v.last().unwrap()[0]).hypot(v[0][1] - v.last().unwrap()[1]) < 1e-7 {
        v.pop();
    }
    if v.len() < 3 { return vec![v]; }
    if poly_area_signed(&v) < 0.0 { v.reverse(); }
    let mut idx: Vec<usize> = (0..v.len()).collect();
    let mut parts: Vec<Vec<usize>> = vec![];
    while idx.len() > 3 {
        let n = idx.len();
        let ear = (0..n)
            .filter(|&i| {
                let (a, b, c) = (idx[(i + n - 1) % n], idx[i], idx[(i + 1) % n]);
                cross(v[a], v[b], v[c]) > 0.0
                    && idx.iter().all(|&p| {
                        p == a || p == b || p == c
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

#[derive(Clone)]
pub struct PartData {
    pub v: Vec<P2>,
    pub e: Vec<P2>,
    pub inv_e2: Vec<f64>,
    pub n: Vec<P2>,
    pub p_dot_n: Vec<f64>,
    pub bb: [f64; 4],
}

impl PartData {
    pub fn from_verts(verts: &[P2]) -> Self {
        let mut bb = [f64::MAX, f64::MAX, f64::MIN, f64::MIN];
        for p in verts {
            bb[0] = bb[0].min(p[0]);
            bb[1] = bb[1].min(p[1]);
            bb[2] = bb[2].max(p[0]);
            bb[3] = bb[3].max(p[1]);
        }
        let len = verts.len();
        let mut e = Vec::with_capacity(len);
        let mut inv_e2 = Vec::with_capacity(len);
        let mut n = Vec::with_capacity(len);
        let mut p_dot_n = Vec::with_capacity(len);
        for i in 0..len {
            let p = verts[i];
            let q = verts[(i + 1) % len];
            let ex = q[0] - p[0];
            let ey = q[1] - p[1];
            let l2 = ex * ex + ey * ey;
            e.push([ex, ey]);
            inv_e2.push(1.0 / l2.max(1e-18));
            let l = l2.sqrt();
            if l >= 1e-9 {
                let nn = [ey / l, -ex / l];
                n.push(nn);
                p_dot_n.push(p[0] * nn[0] + p[1] * nn[1]);
            }
        }
        Self { v: verts.to_vec(), e, inv_e2, n, p_dot_n, bb }
    }
}

/// Precomputed exact shape geometry for both 0° and 180° orientations.
#[derive(Clone)]
pub struct ExactShape {
    /// `[0]` = 0°, `[1]` = 180° (`-v`).
    pub conv: [PartData; 2],
    pub parts: [Vec<PartData>; 2],
    pub bb: [[f64; 4]; 2],
}

impl ExactShape {
    pub fn new(orig_verts: &[P2]) -> Self {
        let p0 = convex_parts(orig_verts);
        let h0 = convex_hull(orig_verts);
        let flip = |pts: &[P2]| -> Vec<P2> { pts.iter().map(|q| [-q[0], -q[1]]).collect() };
        let conv0 = PartData::from_verts(&h0);
        let conv1 = PartData::from_verts(&flip(&h0));
        let parts0: Vec<PartData> = p0.iter().map(|p| PartData::from_verts(p)).collect();
        let parts1: Vec<PartData> = p0.iter().map(|p| PartData::from_verts(&flip(p))).collect();
        let bb0 = conv0.bb;
        let bb1 = conv1.bb;
        Self {
            conv: [conv0, conv1],
            parts: [parts0, parts1],
            bb: [bb0, bb1],
        }
    }
}

#[inline]
pub fn sep_sat_far(a: &PartData, pa: P2, b: &PartData, pb: P2, reach: f64) -> bool {
    let dx = pb[0] - pa[0];
    let dy = pb[1] - pa[1];
    for (nn, &pn) in a.n.iter().zip(&a.p_dot_n) {
        let off = pn - (dx * nn[0] + dy * nn[1]);
        let mut mn = f64::MAX;
        for w in &b.v {
            let v = w[0] * nn[0] + w[1] * nn[1];
            if v < mn { mn = v; }
        }
        if mn - off > reach { return true; }
    }
    for (nn, &pn) in b.n.iter().zip(&b.p_dot_n) {
        let off = pn + (dx * nn[0] + dy * nn[1]);
        let mut mn = f64::MAX;
        for w in &a.v {
            let v = w[0] * nn[0] + w[1] * nn[1];
            if v < mn { mn = v; }
        }
        if mn - off > reach { return true; }
    }
    false
}

#[inline]
pub fn sep_part_shifted(a: &PartData, pa: P2, b: &PartData, pb: P2, reach: f64) -> Option<(f64, P2)> {
    let dx = pb[0] - pa[0];
    let dy = pb[1] - pa[1];
    let mut best_g = f64::MIN;
    let mut best_n = [1.0, 0.0];

    for (nn, &pn) in a.n.iter().zip(&a.p_dot_n) {
        let off = pn - (dx * nn[0] + dy * nn[1]);
        let mut mn = f64::MAX;
        for &w in &b.v {
            let v = w[0] * nn[0] + w[1] * nn[1];
            if v < mn { mn = v; }
        }
        let g = mn - off;
        if g > reach { return None; }
        if g > best_g {
            best_g = g;
            best_n = *nn;
        }
    }
    for (nn, &pn) in b.n.iter().zip(&b.p_dot_n) {
        let off = pn + (dx * nn[0] + dy * nn[1]);
        let mut mn = f64::MAX;
        for &w in &a.v {
            let v = w[0] * nn[0] + w[1] * nn[1];
            if v < mn { mn = v; }
        }
        let g = mn - off;
        if g > reach { return None; }
        if g > best_g {
            best_g = g;
            best_n = [-nn[0], -nn[1]];
        }
    }
    if best_g <= 0.0 {
        return Some((best_g, best_n));
    }

    let reach2 = reach * reach;
    let mut best_d2 = f64::MAX;
    let mut best_r = [0.0, 0.0];

    for &p in &a.v {
        let px = p[0] - dx;
        let py = p[1] - dy;
        for i in 0..b.v.len() {
            let s = b.v[i];
            let e = b.e[i];
            let u = (((px - s[0]) * e[0] + (py - s[1]) * e[1]) * b.inv_e2[i]).clamp(0.0, 1.0);
            let rx = s[0] + u * e[0] - px;
            let ry = s[1] + u * e[1] - py;
            let l2 = rx * rx + ry * ry;
            if l2 < best_d2 {
                best_d2 = l2;
                best_r = [rx, ry];
            }
        }
    }
    for &p in &b.v {
        let px = p[0] + dx;
        let py = p[1] + dy;
        for i in 0..a.v.len() {
            let s = a.v[i];
            let e = a.e[i];
            let u = (((px - s[0]) * e[0] + (py - s[1]) * e[1]) * a.inv_e2[i]).clamp(0.0, 1.0);
            let rx = s[0] + u * e[0] - px;
            let ry = s[1] + u * e[1] - py;
            let l2 = rx * rx + ry * ry;
            if l2 < best_d2 {
                best_d2 = l2;
                best_r = [-rx, -ry];
            }
        }
    }
    if best_d2 > reach2 { return None; }
    let l = best_d2.sqrt();
    if l < 1e-6 {
        Some((best_g, best_n))
    } else {
        Some((l, [best_r[0] / l, best_r[1] / l]))
    }
}

#[inline]
pub fn sep_part_dist_lt(a: &PartData, pa: P2, b: &PartData, pb: P2, limit: f64) -> Option<f64> {
    let dx = pb[0] - pa[0];
    let dy = pb[1] - pa[1];
    let mut best_g = f64::MIN;
    for (nn, &pn) in a.n.iter().zip(&a.p_dot_n) {
        let off = pn - (dx * nn[0] + dy * nn[1]);
        let mut mn = f64::MAX;
        for w in &b.v {
            let v = w[0] * nn[0] + w[1] * nn[1];
            if v < mn { mn = v; }
        }
        let g = mn - off;
        if g >= limit { return None; }
        if g > best_g { best_g = g; }
    }
    for (nn, &pn) in b.n.iter().zip(&b.p_dot_n) {
        let off = pn + (dx * nn[0] + dy * nn[1]);
        let mut mn = f64::MAX;
        for w in &a.v {
            let v = w[0] * nn[0] + w[1] * nn[1];
            if v < mn { mn = v; }
        }
        let g = mn - off;
        if g >= limit { return None; }
        if g > best_g { best_g = g; }
    }
    if best_g <= 0.0 {
        return Some(best_g);
    }
    let lim2 = limit * limit;
    let mut best_d2 = lim2;
    for &p in &a.v {
        let px = p[0] - dx;
        let py = p[1] - dy;
        for i in 0..b.v.len() {
            let s = b.v[i];
            let e = b.e[i];
            let u = (((px - s[0]) * e[0] + (py - s[1]) * e[1]) * b.inv_e2[i]).clamp(0.0, 1.0);
            let rx = s[0] + u * e[0] - px;
            let ry = s[1] + u * e[1] - py;
            let l2 = rx * rx + ry * ry;
            if l2 < best_d2 { best_d2 = l2; }
        }
    }
    for &p in &b.v {
        let px = p[0] + dx;
        let py = p[1] + dy;
        for i in 0..a.v.len() {
            let s = a.v[i];
            let e = a.e[i];
            let u = (((px - s[0]) * e[0] + (py - s[1]) * e[1]) * a.inv_e2[i]).clamp(0.0, 1.0);
            let rx = s[0] + u * e[0] - px;
            let ry = s[1] + u * e[1] - py;
            let l2 = rx * rx + ry * ry;
            if l2 < best_d2 { best_d2 = l2; }
        }
    }
    (best_d2 < lim2).then(|| best_d2.sqrt())
}

#[inline]
pub fn support_gap(a: &PartData, pa: P2, b: &PartData, pb: P2, m: P2) -> f64 {
    let mut ha = f64::MIN;
    for v in &a.v {
        let d = v[0] * m[0] + v[1] * m[1];
        if d > ha { ha = d; }
    }
    let mut hb = f64::MAX;
    for v in &b.v {
        let d = v[0] * m[0] + v[1] * m[1];
        if d < hb { hb = d; }
    }
    hb - ha + (pb[0] - pa[0]) * m[0] + (pb[1] - pa[1]) * m[1]
}

/// One placed piece in exact Section 5 coordinates.
#[derive(Clone, Copy)]
pub struct ExactPiece {
    pub shape_id: usize,
    pub rot180: bool,
    pub t: P2,
    pub locked: bool,
}

impl ExactPiece {
    #[inline]
    pub fn rot_idx(&self) -> usize { if self.rot180 { 1 } else { 0 } }
    #[inline]
    pub fn world_bb(&self, shapes: &[ExactShape]) -> [f64; 4] {
        let b = shapes[self.shape_id].bb[self.rot_idx()];
        [b[0] + self.t[0], b[1] + self.t[1], b[2] + self.t[0], b[3] + self.t[1]]
    }
}

/// Exact maximum violation (mm): max of fabric-boundary excess (`[0, len] x [0, W]`) and
/// pairwise polygon penetration below `gap` mm. `0.0` means completely valid with >= `gap` clearance.
pub fn max_violation(shapes: &[ExactShape], pcs: &[ExactPiece], w_fabric: f64, len: f64, gap: f64) -> f64 {
    let mut worst = 0.0f64;
    let bbs: Vec<[f64; 4]> = pcs.iter().map(|p| p.world_bb(shapes)).collect();
    for bb in &bbs {
        worst = worst
            .max(-bb[0])
            .max(-bb[1])
            .max(bb[2] - len)
            .max(bb[3] - w_fabric);
    }
    let mut ord: Vec<usize> = (0..pcs.len()).collect();
    ord.sort_by(|a, b| bbs[*a][0].total_cmp(&bbs[*b][0]));
    for a_pos in 0..ord.len() {
        let i = ord[a_pos];
        let bi = bbs[i];
        let pi = pcs[i];
        let si = &shapes[pi.shape_id];
        let ri = pi.rot_idx();
        for &j in &ord[a_pos + 1..] {
            let bj = bbs[j];
            if bj[0] >= bi[2] + gap { break; }
            if bi[1] >= bj[3] + gap || bj[1] >= bi[3] + gap { continue; }
            let pj = pcs[j];
            if pi.locked && pj.locked { continue; }
            let sj = &shapes[pj.shape_id];
            let rj = pj.rot_idx();
            if sep_sat_far(&si.conv[ri], pi.t, &sj.conv[rj], pj.t, gap) { continue; }
            for pa in &si.parts[ri] {
                let bba = [pa.bb[0] + pi.t[0], pa.bb[1] + pi.t[1], pa.bb[2] + pi.t[0], pa.bb[3] + pi.t[1]];
                for pb in &sj.parts[rj] {
                    let bbb = [pb.bb[0] + pj.t[0], pb.bb[1] + pj.t[1], pb.bb[2] + pj.t[0], pb.bb[3] + pj.t[1]];
                    if bba[0] >= bbb[2] + gap || bbb[0] >= bba[2] + gap || bba[1] >= bbb[3] + gap || bbb[1] >= bba[3] + gap {
                        continue;
                    }
                    if let Some(d) = sep_part_dist_lt(pa, pi.t, pb, pj.t, gap) {
                        worst = worst.max(gap - d);
                    }
                }
            }
        }
    }
    worst
}

/// Squeeze a feasible 0°/180° marker on the EXACT original polygons using 2-DOF banded LP.
/// Preserves locked pieces bit-for-bit, never returns a worse or violating layout.
pub fn squeeze_exact(
    shapes: &[ExactShape],
    init_pcs: &[ExactPiece],
    w_fabric: f64,
    gap: f64,
    pad: f64,
    seed: u64,
    deadline: Instant,
) -> (Vec<ExactPiece>, f64) {
    squeeze_exact_cancellable(shapes, init_pcs, w_fabric, gap, pad, seed, deadline, None)
}

/// Cooperative-cancellable variant of `squeeze_exact`. Checks `cancel` at every LP & shrink step.
#[allow(clippy::too_many_arguments)]
pub fn squeeze_exact_cancellable(
    shapes: &[ExactShape],
    init_pcs: &[ExactPiece],
    w_fabric: f64,
    gap: f64,
    pad: f64,
    seed: u64,
    deadline: Instant,
    cancel: Option<&AtomicBool>,
) -> (Vec<ExactPiece>, f64) {
    let is_cancelled = || cancel.is_some_and(|c| c.load(Ordering::Relaxed));
    let n_all = init_pcs.len();
    if n_all == 0 {
        return (vec![], 0.0);
    }
    if is_cancelled() {
        let len = init_pcs.iter().map(|p| p.world_bb(shapes)[2]).fold(0.0f64, f64::max);
        return (init_pcs.to_vec(), len);
    }
    // Sort pieces left-to-right so adjacent pieces get adjacent variable indices (tight band!).
    let mut ord: Vec<usize> = (0..n_all).collect();
    ord.sort_by(|a, b| init_pcs[*a].world_bb(shapes)[0].total_cmp(&init_pcs[*b].world_bb(shapes)[0]));

    let mut pcs: Vec<ExactPiece> = ord.iter().map(|&i| init_pcs[i]).collect();
    let mut var_of: Vec<u32> = vec![NONE; n_all];
    let mut n_free = 0u32;
    for (idx, p) in pcs.iter().enumerate() {
        if !p.locked {
            var_of[idx] = n_free;
            n_free += 1;
        }
    }
    if n_free == 0 {
        let len = pcs.iter().map(|p| p.world_bb(shapes)[2]).fold(0.0f64, f64::max);
        return (init_pcs.to_vec(), len);
    }

    let len_of = |ps: &[ExactPiece]| ps.iter().map(|p| p.world_bb(shapes)[2]).fold(0.0f64, f64::max);
    let mut cur_len = len_of(&pcs);
    let min_locked_len = pcs.iter()
        .filter(|p| p.locked)
        .map(|p| p.world_bb(shapes)[2])
        .fold(0.0f64, f64::max);

    let step_lp = |ps: &[ExactPiece], w_len: f64, tr: f64, shrink: bool, dir: Option<&[f64]>| -> Option<(Vec<ExactPiece>, f64)> {
        let reach = 2.0 * tr + gap + 0.5;
        let bbs: Vec<[f64; 4]> = ps.iter().map(|p| p.world_bb(shapes)).collect();
        let mut rows: Vec<Row2> = Vec::with_capacity(n_free as usize * 12);

        // Trust region & wall bounds for every unlocked piece
        for (idx, _p) in ps.iter().enumerate() {
            let v = var_of[idx];
            if v == NONE { continue; }
            let bb = bbs[idx];
            // -tr <= dx <= tr, -tr <= dy <= tr
            let mut r = Row2::empty(0.0, 0.0, tr); r.add_piece(v, 1.0, 0.0); rows.push(r);
            let mut r = Row2::empty(0.0, 0.0, tr); r.add_piece(v, -1.0, 0.0); rows.push(r);
            let mut r = Row2::empty(0.0, 0.0, tr); r.add_piece(v, 0.0, 1.0); rows.push(r);
            let mut r = Row2::empty(0.0, 0.0, tr); r.add_piece(v, 0.0, -1.0); rows.push(r);
            // Left wall: -dx - sl <= bb[0] - pad
            let mut r = Row2::empty(0.0, -1.0, bb[0] - pad); r.add_piece(v, -1.0, 0.0); rows.push(r);
            // Right wall: dx - dw - sl <= (w_len - pad) - bb[2]
            let mut r = Row2::empty(-1.0, -1.0, (w_len - pad) - bb[2]); r.add_piece(v, 1.0, 0.0); rows.push(r);
            // Bottom wall: -dy - sl <= bb[1] - pad
            let mut r = Row2::empty(0.0, -1.0, bb[1] - pad); r.add_piece(v, 0.0, -1.0); rows.push(r);
            // Top wall: dy - sl <= (w_fabric - pad) - bb[3]
            let mut r = Row2::empty(0.0, -1.0, (w_fabric - pad) - bb[3]); r.add_piece(v, 0.0, 1.0); rows.push(r);
        }

        // Pairwise non-overlap constraints (ordered left-to-right for banded matrix!)
        for i in 0..n_all {
            let bi = bbs[i];
            let pi = ps[i];
            let vi = var_of[i];
            let si = &shapes[pi.shape_id];
            let ri = pi.rot_idx();
            for j in (i + 1)..n_all {
                let bj = bbs[j];
                if bj[0] > bi[2] + reach { break; }
                let vj = var_of[j];
                if vi == NONE && vj == NONE { continue; }
                if bi[1] > bj[3] + reach || bj[1] > bi[3] + reach { continue; }
                let pj = ps[j];
                let sj = &shapes[pj.shape_id];
                let rj = pj.rot_idx();
                if sep_sat_far(&si.conv[ri], pi.t, &sj.conv[rj], pj.t, reach) { continue; }
                for pa in &si.parts[ri] {
                    let bba = [pa.bb[0] + pi.t[0], pa.bb[1] + pi.t[1], pa.bb[2] + pi.t[0], pa.bb[3] + pi.t[1]];
                    for pb in &sj.parts[rj] {
                        let bbb = [pb.bb[0] + pj.t[0], pb.bb[1] + pj.t[1], pb.bb[2] + pj.t[0], pb.bb[3] + pj.t[1]];
                        if bba[0] > bbb[2] + reach || bbb[0] > bba[2] + reach || bba[1] > bbb[3] + reach || bbb[1] > bba[3] + reach {
                            continue;
                        }
                        if let Some((_d, m)) = sep_part_shifted(pa, pi.t, pb, pj.t, reach) {
                            let g = support_gap(pa, pi.t, pb, pj.t, m);
                            let mut row = Row2::empty(0.0, -1.0, g - gap);
                            if vi != NONE { row.add_piece(vi, m[0], m[1]); }
                            if vj != NONE { row.add_piece(vj, -m[0], -m[1]); }
                            rows.push(row);
                        }
                    }
                }
            }
        }

        // dw bounds & sl >= 0
        let max_shrink = (w_len - min_locked_len).max(0.0).min(tr);
        if shrink {
            rows.push(Row2::empty(1.0, 0.0, 0.0));          // dw <= 0
            rows.push(Row2::empty(-1.0, 0.0, max_shrink));  // -dw <= max_shrink
        } else {
            rows.push(Row2::empty(1.0, 0.0, tr));           // dw <= tr
            rows.push(Row2::empty(-1.0, 0.0, 0.0));         // -dw <= 0 (don't shrink while fixing)
        }
        rows.push(Row2::empty(0.0, -1.0, 0.0));             // sl >= 0

        let nn = 2 * n_free as usize + 2;
        let mut q = vec![0.0; nn];
        if let Some(dv) = dir {
            for k in 0..(2 * n_free as usize).min(dv.len()) {
                q[k] = dv[k];
            }
        }
        q[nn - 2] = if shrink { 1.0 } else { 0.05 };
        q[nn - 1] = 1000.0;

        let lp = Lp2 { n: n_free as usize, rows, q };
        let (x, _) = lp.solve_cancellable(1e-3, cancel)?;
        let mut next = ps.to_vec();
        for (idx, p) in next.iter_mut().enumerate() {
            let v = var_of[idx];
            if v != NONE {
                let k = 2 * v as usize;
                p.t[0] += x[k];
                p.t[1] += x[k + 1];
            }
        }
        let next_w = (w_len + x[nn - 2]).max(len_of(&next));
        Some((next, next_w))
    };

    let fix_state = |mut ps: Vec<ExactPiece>, mut wl: f64, dl: Instant| -> Option<(Vec<ExactPiece>, f64)> {
        let check_gap = (gap - 0.001).max(0.0);
        let mut v = max_violation(shapes, &ps, w_fabric, wl, check_gap);
        for _ in 0..4 {
            if v < 1.5e-3 || Instant::now() >= dl || is_cancelled() { break; }
            let (nps, nwl) = step_lp(&ps, wl, (2.5 * v).max(0.05), false, None)?;
            ps = nps;
            wl = nwl;
            v = max_violation(shapes, &ps, w_fabric, wl, check_gap);
        }
        (v < 1.5e-3).then_some((ps, wl))
    };

    let shrink_loop = |ps: &mut Vec<ExactPiece>, wl: &mut f64, tr0: f64, tr1: f64, dl: Instant| {
        let check_gap = (gap - 0.001).max(0.0);
        let mut tr = tr0;
        while tr > tr1 && Instant::now() < dl && !is_cancelled() {
            let cand = step_lp(ps, *wl, tr, true, None)
                .and_then(|(c, cw)| {
                    if is_cancelled() { return None; }
                    let v = max_violation(shapes, &c, w_fabric, cw, check_gap);
                    if v < 1.5e-3 { Some((c, cw)) } else { fix_state(c, cw, dl) }
                });
            match cand {
                Some((c, cw)) if cw < *wl - 1e-3 => {
                    let gain = *wl - cw;
                    *ps = c;
                    *wl = cw;
                    if gain < 0.1 * tr { tr *= 0.5; }
                }
                _ => tr /= 3.0,
            }
        }
    };

    // Main shrink pass
    shrink_loop(&mut pcs, &mut cur_len, 16.0, 0.03, deadline);

    // 3 jitter-and-re-squeeze rounds to slide pieces laterally into newly opened pockets
    let mut rng = seed.wrapping_mul(0x9E3779B97F4A7C15) | 1;
    let mut rnd = || {
        rng ^= rng << 13;
        rng ^= rng >> 7;
        rng ^= rng << 17;
        (rng >> 11) as f64 / (1u64 << 53) as f64 * 2.0 - 1.0
    };
    for &jtr in &[4.0, 2.0, 6.0] {
        if Instant::now() >= deadline || is_cancelled() { break; }
        let d: Vec<f64> = (0..2 * n_free as usize).map(|_| 0.04 * rnd()).collect();
        if let Some((mut c, mut cw)) = step_lp(&pcs, cur_len, jtr, true, Some(&d))
            .and_then(|(c, cw)| fix_state(c, cw, deadline))
        {
            shrink_loop(&mut c, &mut cw, jtr, 0.05, deadline);
            if cw < cur_len - 1e-3 {
                pcs = c;
                cur_len = cw;
            }
        }
    }
    shrink_loop(&mut pcs, &mut cur_len, 0.2, 0.01, deadline);

    // Left-align entire marker to x = 0 when no pieces are locked
    let any_locked = pcs.iter().any(|p| p.locked);
    if !any_locked {
        let min_x = pcs.iter().map(|p| p.world_bb(shapes)[0]).fold(f64::MAX, f64::min);
        if min_x.is_finite() && min_x > 1e-6 {
            for p in &mut pcs {
                p.t[0] -= min_x;
            }
        }
    }
    let final_len = len_of(&pcs);

    // Restore original piece order
    let mut out = init_pcs.to_vec();
    for (sorted_i, &orig_i) in ord.iter().enumerate() {
        out[orig_i] = pcs[sorted_i];
    }
    (out, final_len)
}

fn dot(a: &[f64], b: &[f64]) -> f64 {
    let mut t = [0.0; 8];
    let (ca, cb) = (a.chunks_exact(8), b.chunks_exact(8));
    let r: f64 = ca.remainder().iter().zip(cb.remainder()).map(|(x, y)| x * y).sum();
    for (x, y) in ca.zip(cb) { for i in 0..8 { t[i] = madd(x[i], y[i], t[i]); } }
    r + t.iter().sum::<f64>()
}

fn max_step(v: &[f64], d: &[f64]) -> f64 {
    let mut a = [1.0f64; 8];
    let (cv, cd) = (v.chunks_exact(8), d.chunks_exact(8));
    for (v, d) in cv.remainder().iter().zip(cd.remainder()) { a[0] = a[0].max(-d / v); }
    for (v, d) in cv.zip(cd) { for i in 0..8 { let q = -d[i] / v[i]; a[i] = if q > a[i] { q } else { a[i] }; } }
    1.0 / a.iter().fold(1.0, |x, y| if *y > x { *y } else { x })
}

#[inline(always)]
fn sub4(y: &mut [f64], f: [f64; 4], x: [&[f64]; 4]) {
    let n = y.len();
    let (a, b, c, d) = (&x[0][..n], &x[1][..n], &x[2][..n], &x[3][..n]);
    for j in 0..n {
        y[j] = madd(-f[3], d[j], madd(-f[2], c[j], madd(-f[1], b[j], madd(-f[0], a[j], y[j]))));
    }
}

fn cholesky(h: &mut [f64], n: usize) -> bool {
    let mut k0 = 0;
    while k0 < n {
        let k1 = (k0 + 4).min(n);
        for k in k0..k1 {
            let (up, row) = h.split_at_mut(k * n);
            let row = &mut row[k..n];
            let d0 = row[0] * (1.0 + 1e-13) + 1e-12;
            row[0] = d0;
            for p in k0..k {
                let u = &up[p * n + k..p * n + n];
                let f = -u[0];
                for (y, x) in row.iter_mut().zip(u) { *y = madd(f, *x, *y); }
            }
            if !(row[0] > 0.0) { return false; }
            let inv = 1.0 / row[0].sqrt();
            for y in row.iter_mut() { *y *= inv; }
        }
        if k1 < n {
            let (up, rest) = h.split_at_mut(k1 * n);
            let u: [&[f64]; 4] = std::array::from_fn(|p| &up[(k0 + p) * n..(k0 + p + 1) * n]);
            for i in k1..n {
                sub4(&mut rest[(i - k1) * n + i..(i - k1) * n + n], u.map(|r| r[i]), u.map(|r| &r[i..n]));
            }
        }
        k0 = k1;
    }
    true
}

fn cholesky_band(h: &mut [f64], n: usize, band: usize) -> bool {
    let (m, st) = (n - 2, band + 4);
    let (h, eb) = h.split_at_mut(m * st);
    let mut k0 = 0;
    while k0 < m {
        let k1 = (k0 + 4).min(m);
        for k in k0..k1 {
            let (up, row) = h.split_at_mut(k * st);
            let w = band.min(m - k);
            for p in k0..k {
                let u = &up[p * st..p * st + st];
                let d = k - p;
                let f = -u[d];
                for (y, x) in row[..w].iter_mut().zip(&u[d..]) { *y = madd(f, *x, *y); }
                for c in 0..2 { eb[2 * k + c] += f * eb[2 * p + c]; }
            }
            let d = row[0] * (1.0 + 1e-13) + 1e-12;
            if !(d > 0.0) { return false; }
            let inv = 1.0 / d.sqrt();
            row[0] = d;
            for y in row[..w].iter_mut() { *y *= inv; }
            for c in 0..2 { eb[2 * k + c] *= inv; }
        }
        let (up, rest) = h.split_at_mut(k1 * st);
        for i in k1..(k1 - 1 + band).min(m) {
            let r = &mut rest[(i - k1) * st..(i - k1 + 1) * st];
            let e = (k1 - 1 + band).min(m) - i;
            if k1 - k0 == 4 {
                let u: [&[f64]; 4] = std::array::from_fn(|p| {
                    let q = k0 + p;
                    &up[q * st + i - q..q * st + i - q + e]
                });
                sub4(&mut r[..e], u.map(|r| r[0]), u);
            }
            for q in k0..k1 {
                let f = up[q * st + i - q];
                if k1 - k0 < 4 {
                    for (y, x) in r[..e].iter_mut().zip(&up[q * st + i - q..q * st + i - q + e]) { *y -= f * x; }
                }
                for c in 0..2 { eb[2 * i + c] -= f * eb[2 * q + c]; }
            }
        }
        k0 = k1;
    }
    let (b, last) = eb.split_at_mut(2 * m);
    for r in b.chunks_exact(2) {
        last[0] -= r[0] * r[0];
        last[1] -= r[0] * r[1];
        last[3] -= r[1] * r[1];
    }
    let d = last[0] * (1.0 + 1e-13) + 1e-12;
    if !(d > 0.0) { return false; }
    last[0] = d.sqrt();
    last[1] /= last[0];
    last[3] -= last[1] * last[1];
    let d = last[3] * (1.0 + 1e-13) + 1e-12;
    if !(d > 0.0) { return false; }
    last[3] = d.sqrt();
    true
}

fn back_band(h: &[f64], n: usize, band: usize, g: &mut [f64]) {
    let (m, st) = (n - 2, band + 4);
    let (h, eb) = h.split_at(m * st);
    for i in 0..m {
        let u = &h[i * st..i * st + band.min(m - i)];
        g[i] /= u[0];
        let f = -g[i];
        for (y, x) in g[i + 1..m].iter_mut().zip(&u[1..]) { *y = madd(f, *x, *y); }
        g[m] += f * eb[2 * i];
        g[m + 1] += f * eb[2 * i + 1];
    }
    let l = &eb[2 * m..];
    g[m] /= l[0];
    g[m + 1] = (g[m + 1] - l[1] * g[m]) / l[3];
    g[m + 1] /= l[3];
    g[m] = (g[m] - l[1] * g[m + 1]) / l[0];
    for i in (0..m).rev() {
        let u = &h[i * st..i * st + band.min(m - i)];
        g[i] = (g[i] - dot(&u[1..], &g[i + 1..i + u.len()]) - eb[2 * i] * g[m] - eb[2 * i + 1] * g[m + 1]) / u[0];
    }
}

fn back(h: &[f64], n: usize, g: &mut [f64]) {
    for i in 0..n {
        let u = &h[i * n + i..i * n + n];
        g[i] /= u[0];
        let f = -g[i];
        for (y, x) in g[i + 1..n].iter_mut().zip(&u[1..]) { *y = madd(f, *x, *y); }
    }
    for i in (0..n).rev() {
        let u = &h[i * n + i..i * n + n];
        g[i] = (g[i] - dot(&u[1..], &g[i + 1..n])) / u[0];
    }
}
