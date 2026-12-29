//! Flat SIMD evaluator for small (periodic) layouts. Same loss as `SeparationEvaluator`, without the collision engine:
//! bounding boxes of all neighbours (and their periodic images) in flat arrays, then pole-pole overlap, then edge-edge tests.
use crate::consts::OVERLAP_PROXY_EPSILON_DIAM_RATIO;
use crate::eval::sample_eval::{SampleEval, SampleEvaluator};
use crate::quantify::quantify_collision_poly_container;
use crate::quantify::tracker::{CollisionTracker, Period};
use jagua_rs::entities::{Item, Layout, PItemKey};
use jagua_rs::geometry::DTransformation;
use jagua_rs::geometry::primitives::{Rect, SPolygon};
use slotmap::Key;
use std::cell::RefCell;
use std::f32::consts::PI;
use std::simd::prelude::*;
use std::simd::{Select, StdFloat};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};

/// Switches the periodic search to this evaluator
pub static ON: AtomicBool = AtomicBool::new(false);

const L: usize = 8;
type F = Simd<f32, L>;

/// Polygon and its poles in flat, padded arrays
#[derive(Clone, Default)]
pub struct Geo {
    pub n: usize,
    /// closed outline: n + 1 vertices, padded
    pub x: Vec<f32>, pub y: Vec<f32>,
    pub np: usize,
    /// poles, padded with zero radii
    pub px: Vec<f32>, pub py: Vec<f32>, pub pr: Vec<f32>,
    pub bb: [f32; 4],
    /// 45-degree diagonal bounding box: [min(x+y), min(x-y), max(x+y), max(x-y)]
    pub dop: [f32; 4],
    pub poi: (f32, f32),
    /// square root of the square root of the convex hull area
    pub pen: f32, pub diam: f32,
}

#[inline(always)] fn ld(v: &[f32], i: usize) -> F { debug_assert!(i + L <= v.len()); unsafe { std::ptr::read_unaligned(v.as_ptr().add(i) as *const F) } }

/// Square root and reciprocal from the hardware estimates (relative error below 4e-4: hundredths of a millimetre here)
#[cfg(all(target_arch = "x86_64", target_feature = "avx"))]
#[inline(always)]
fn fsqrt(x: F) -> F {
    let x = x.simd_max(F::splat(1e-6));
    let y: F = unsafe { std::arch::x86_64::_mm256_rsqrt_ps(x.into()).into() };
    x * y
}
#[cfg(all(target_arch = "x86_64", target_feature = "avx"))]
#[inline(always)]
fn frcp(x: F) -> F {
    unsafe { std::arch::x86_64::_mm256_rcp_ps(x.into()).into() }
}
#[cfg(not(all(target_arch = "x86_64", target_feature = "avx")))]
fn fsqrt(x: F) -> F { x.sqrt() }
#[cfg(not(all(target_arch = "x86_64", target_feature = "avx")))]
fn frcp(x: F) -> F { F::splat(1.0) / x }

impl Geo {
    pub fn load(&mut self, s: &SPolygon) {
        self.load_with(s, false);
    }

    pub fn load_with(&mut self, s: &SPolygon, dop: bool) {
        let v = s.vertices();
        self.n = v.len();
        let len = (self.n + 1).next_multiple_of(L) + L;
        let last = v[0];
        for (a, f) in [(&mut self.x, 0), (&mut self.y, 1)] {
            a.clear();
            a.extend(v.iter().map(|p| if f == 0 { p.0 } else { p.1 }));
            a.resize(len, if f == 0 { last.0 } else { last.1 }); // padding edges are points: never intersect
        }
        let p = &s.surrogate().poles;
        self.np = p.len();
        let len = self.np.next_multiple_of(L);
        self.px.clear(); self.px.extend(p.iter().map(|c| c.center.0)); self.px.resize(len, 1e6);
        self.py.clear(); self.py.extend(p.iter().map(|c| c.center.1)); self.py.resize(len, 1e6);
        self.pr.clear(); self.pr.extend(p.iter().map(|c| c.radius)); self.pr.resize(len, 0.0);
        let b = s.bbox();
        self.bb = [b.x_min, b.y_min, b.x_max, b.y_max];
        if dop {
            let mut d = [f32::MAX, f32::MAX, f32::MIN, f32::MIN];
            for p in v {
                let u = p.0 + p.1;
                let w = p.0 - p.1;
                d[0] = d[0].min(u);
                d[1] = d[1].min(w);
                d[2] = d[2].max(u);
                d[3] = d[3].max(w);
            }
            self.dop = d;
        }
        self.poi = (s.poi().center.0, s.poi().center.1);
        self.pen = s.surrogate().convex_hull_area.sqrt().sqrt();
        self.diam = s.diameter();
    }

    /// `self` = `r` rotated by (sin, cos)
    #[inline(always)]
    fn rotate_from_inner<const DOP: bool>(&mut self, r: &Geo, (s, c): (f32, f32)) {
        let (sn, cn) = (F::splat(s), F::splat(c));
        let (mut lx, mut ly, mut hx, mut hy) = (F::splat(f32::MAX), F::splat(f32::MAX), F::splat(f32::MIN), F::splat(f32::MIN));
        let (mut lu, mut lv, mut hu, mut hv) = (F::splat(f32::MAX), F::splat(f32::MAX), F::splat(f32::MIN), F::splat(f32::MIN));
        for i in (0..r.x.len()).step_by(L) {
            let (x, y) = (ld(&r.x, i), ld(&r.y, i));
            let (a, b) = (x * cn - y * sn, x * sn + y * cn);
            a.copy_to_slice(&mut self.x[i..i + L]); b.copy_to_slice(&mut self.y[i..i + L]);
            lx = lx.simd_min(a); ly = ly.simd_min(b); hx = hx.simd_max(a); hy = hy.simd_max(b);
            if DOP {
                let (u, v) = (a + b, a - b);
                lu = lu.simd_min(u); lv = lv.simd_min(v); hu = hu.simd_max(u); hv = hv.simd_max(v);
            }
        }
        self.bb = [lx.reduce_min(), ly.reduce_min(), hx.reduce_max(), hy.reduce_max()];
        if DOP {
            self.dop = [lu.reduce_min(), lv.reduce_min(), hu.reduce_max(), hv.reduce_max()];
        }
        for i in (0..r.px.len()).step_by(L) {
            let (x, y) = (ld(&r.px, i), ld(&r.py, i));
            (x * cn - y * sn).copy_to_slice(&mut self.px[i..i + L]); (x * sn + y * cn).copy_to_slice(&mut self.py[i..i + L]);
        }
        self.poi = (r.poi.0 * c - r.poi.1 * s, r.poi.0 * s + r.poi.1 * c);
    }

    #[inline(always)]
    pub(crate) fn rotate_from_plain(&mut self, r: &Geo, sc: (f32, f32)) {
        self.rotate_from_inner::<false>(r, sc);
    }

    #[inline(always)]
    fn rotate_from(&mut self, r: &Geo, sc: (f32, f32), dop: bool) {
        if dop {
            self.rotate_from_inner::<true>(r, sc);
        } else {
            self.rotate_from_inner::<false>(r, sc);
        }
    }

    /// Even-odd test
    #[inline(always)]
    fn contains(&self, px: f32, py: f32) -> bool {
        let (qx, qy) = (F::splat(px), F::splat(py));
        let mut k = 0;
        for i in (0..self.n).step_by(L) {
            let (ax, ay, bx, by) = (ld(&self.x, i), ld(&self.y, i), ld(&self.x, i + 1), ld(&self.y, i + 1));
            let m = ay.simd_gt(qy) ^ by.simd_gt(qy);
            let xi = (bx - ax) * (qy - ay) / (by - ay) + ax;
            k += (m & qx.simd_lt(xi)).to_bitmask().count_ones();
        }
        k % 2 == 1
    }
}

/// Whether any two poles of `a` shifted by (dx, dy) and `b` overlap, checking the `m` largest poles of `a`
#[inline(always)]
fn poles_hit(a: &Geo, d: (f32, f32), b: &Geo, m: usize) -> bool {
    for i in 0..m.min(a.np) {
        let (x, y, r) = (F::splat(a.px[i] + d.0), F::splat(a.py[i] + d.1), F::splat(a.pr[i]));
        for j in (0..b.px.len()).step_by(L) {
            let (ex, ey, rr) = (ld(&b.px, j) - x, ld(&b.py, j) - y, ld(&b.pr, j) + r);
            if (ex * ex + ey * ey).simd_lt(rr * rr).any() { return true; }
        }
    }
    false
}

/// Loss of a collision; None when it exceeds `max`
#[inline(always)]
pub(crate) fn quantify(a: &Geo, d: (f32, f32), b: &Geo, max: f32) -> Option<f32> {
    let t = crate::prof::now();
    let r = quantify_(a, d, b, max);
    crate::prof::add(5, t);
    r
}
#[inline(always)]
fn madd(a: F, b: F, c: F) -> F {
    if cfg!(target_feature = "fma") { a.mul_add(b, c) } else { a * b + c }
}

#[inline(always)]
fn quantify_<'a>(mut a: &'a Geo, mut d: (f32, f32), mut b: &'a Geo, max: f32) -> Option<f32> {
    let eps = a.diam.max(b.diam) * OVERLAP_PROXY_EPSILON_DIAM_RATIO;
    let pen = a.pen * b.pen;
    let mu = (max / pen) * (max / pen) - eps * eps;
    if mu < 0.0 { return None; }
    let mu = mu / PI;
    let (en, e2, te) = (F::splat(eps), F::splat(eps * eps), F::splat(2.0 * eps));
    if crate::sample::opt() {
        if b.px.len() > 8 && a.px.len() <= 8 {
            std::mem::swap(&mut a, &mut b);
            d = (-d.0, -d.1);
        }
        let tot = match b.px.len() {
            0 => 0.0,
            8 => {
                let (bpx, bpy, bpr) = (ld(&b.px, 0), ld(&b.py, 0), ld(&b.pr, 0));
                let (mut s0, mut s1) = (F::splat(0.0), F::splat(0.0));
                let mut i = 0;
                while i + 1 < a.np {
                    let (x0, y0, r0) = (F::splat(a.px[i] + d.0), F::splat(a.py[i] + d.1), F::splat(a.pr[i]));
                    let (x1, y1, r1) = (F::splat(a.px[i + 1] + d.0), F::splat(a.py[i + 1] + d.1), F::splat(a.pr[i + 1]));
                    let (ex0, ey0) = (bpx - x0, bpy - y0);
                    let (ex1, ey1) = (bpx - x1, bpy - y1);
                    let pd0 = r0 + bpr - fsqrt(madd(ex0, ex0, ey0 * ey0));
                    let pd1 = r1 + bpr - fsqrt(madd(ex1, ex1, ey1 * ey1));
                    let v0 = pd0.simd_ge(en).select(pd0, e2 * frcp(te - pd0));
                    let v1 = pd1.simd_ge(en).select(pd1, e2 * frcp(te - pd1));
                    s0 = madd(v0, r0.simd_min(bpr), s0);
                    s1 = madd(v1, r1.simd_min(bpr), s1);
                    if (i & 2) != 0 && (s0 + s1).reduce_sum() > mu { return None; }
                    i += 2;
                }
                if i < a.np {
                    let (x0, y0, r0) = (F::splat(a.px[i] + d.0), F::splat(a.py[i] + d.1), F::splat(a.pr[i]));
                    let (ex0, ey0) = (bpx - x0, bpy - y0);
                    let pd0 = r0 + bpr - fsqrt(madd(ex0, ex0, ey0 * ey0));
                    let v0 = pd0.simd_ge(en).select(pd0, e2 * frcp(te - pd0));
                    s0 = madd(v0, r0.simd_min(bpr), s0);
                }
                (s0 + s1).reduce_sum()
            }
            16 => {
                let (bpx0, bpy0, bpr0) = (ld(&b.px, 0), ld(&b.py, 0), ld(&b.pr, 0));
                let (bpx1, bpy1, bpr1) = (ld(&b.px, 8), ld(&b.py, 8), ld(&b.pr, 8));
                let (mut s0, mut s1) = (F::splat(0.0), F::splat(0.0));
                for i in 0..a.np {
                    let (x, y, r) = (F::splat(a.px[i] + d.0), F::splat(a.py[i] + d.1), F::splat(a.pr[i]));
                    let (ex0, ey0) = (bpx0 - x, bpy0 - y);
                    let (ex1, ey1) = (bpx1 - x, bpy1 - y);
                    let pd0 = r + bpr0 - fsqrt(madd(ex0, ex0, ey0 * ey0));
                    let pd1 = r + bpr1 - fsqrt(madd(ex1, ex1, ey1 * ey1));
                    let v0 = pd0.simd_ge(en).select(pd0, e2 * frcp(te - pd0));
                    let v1 = pd1.simd_ge(en).select(pd1, e2 * frcp(te - pd1));
                    s0 = madd(v0, r.simd_min(bpr0), s0);
                    s1 = madd(v1, r.simd_min(bpr1), s1);
                    if (i & 3) == 3 && (s0 + s1).reduce_sum() > mu { return None; }
                }
                (s0 + s1).reduce_sum()
            }
            _ => {
                let mut s = F::splat(0.0);
                for i in 0..a.np {
                    let (x, y, r) = (F::splat(a.px[i] + d.0), F::splat(a.py[i] + d.1), F::splat(a.pr[i]));
                    for j in (0..b.px.len()).step_by(L) {
                        let (ex, ey, r2) = (ld(&b.px, j) - x, ld(&b.py, j) - y, ld(&b.pr, j));
                        let pd = r + r2 - fsqrt(madd(ex, ex, ey * ey));
                        let v = pd.simd_ge(en).select(pd, e2 * frcp(te - pd));
                        s = madd(v, r.simd_min(r2), s);
                    }
                    if (i & 3) == 3 && s.reduce_sum() > mu { return None; }
                }
                s.reduce_sum()
            }
        };
        if tot > mu { return None; }
        return Some((tot * PI + eps * eps).sqrt() * pen);
    }
    let mut s = F::splat(0.0);
    for i in 0..a.np {
        let (x, y, r) = (F::splat(a.px[i] + d.0), F::splat(a.py[i] + d.1), F::splat(a.pr[i]));
        for j in (0..b.px.len()).step_by(L) {
            let (ex, ey, r2) = (ld(&b.px, j) - x, ld(&b.py, j) - y, ld(&b.pr, j));
            let pd = r + r2 - fsqrt(madd(ex, ex, ey * ey));
            let v = pd.simd_ge(en).select(pd, e2 * frcp(te - pd));
            s = madd(v, r.simd_min(r2), s);
        }
        if i % 4 == 3 && s.reduce_sum() > mu { return None; }
    }
    let tot = s.reduce_sum();
    if tot > mu { return None; }
    Some((tot * PI + eps * eps).sqrt() * pen)
}

/// Whether the outlines of `a` shifted by `d` and `b` intersect; `r`: overlap of the bounding boxes
#[inline(always)]
fn edges_hit(a: &Geo, d: (f32, f32), b: &Geo, r: [f32; 4]) -> bool {
    (0..a.n).step_by(256).any(|s| edges_hit_part(a, s, d, b, r))
}
/// Edges start..start + 256 of `a`
#[inline(always)]
fn edges_hit_part(a: &Geo, start: usize, d: (f32, f32), b: &Geo, r: [f32; 4]) -> bool {
    let mut e = [const { std::mem::MaybeUninit::<[f32; 4]>::uninit() }; 256];
    let mut n = 0;
    let (dx, dy) = (F::splat(d.0), F::splat(d.1));
    let (x0, y0, x1, y1) = (F::splat(r[0]), F::splat(r[1]), F::splat(r[2]), F::splat(r[3]));
    for i in (start..a.n.min(start + 256)).step_by(L) {
        let (ax, ay, bx, by) = (ld(&a.x, i) + dx, ld(&a.y, i) + dy, ld(&a.x, i + 1) + dx, ld(&a.y, i + 1) + dy);
        let mut m = (ax.simd_min(bx).simd_le(x1) & ax.simd_max(bx).simd_ge(x0) & ay.simd_min(by).simd_le(y1) & ay.simd_max(by).simd_ge(y0)).to_bitmask();
        while m != 0 {
            let j = m.trailing_zeros() as usize; m &= m - 1;
            if i + j < a.n && n < e.len() { e[n].write([a.x[i + j] + d.0, a.y[i + j] + d.1, a.x[i + j + 1] + d.0, a.y[i + j + 1] + d.1]); n += 1; }
        }
    }
    if n == 0 { return false; }
    let e: &[[f32; 4]] = unsafe { std::slice::from_raw_parts(e.as_ptr() as *const [f32; 4], n) };
    let z = F::splat(0.0);
    for i in (0..b.n).step_by(L) {
        let (cx, cy, dx, dy) = (ld(&b.x, i), ld(&b.y, i), ld(&b.x, i + 1), ld(&b.y, i + 1));
        let near = cx.simd_min(dx).simd_le(x1) & cx.simd_max(dx).simd_ge(x0) & cy.simd_min(dy).simd_le(y1) & cy.simd_max(dy).simd_ge(y0);
        if !near.any() { continue; }
        let (ux, uy) = (dx - cx, dy - cy);
        for q in e {
            let (ax, ay, bx, by) = (F::splat(q[0]), F::splat(q[1]), F::splat(q[2]), F::splat(q[3]));
            let (vx, vy) = (bx - ax, by - ay);
            let d1 = vx * (cy - ay) - vy * (cx - ax);
            let d2 = vx * (dy - ay) - vy * (dx - ax);
            let d3 = ux * (ay - cy) - uy * (ax - cx);
            let d4 = ux * (by - cy) - uy * (bx - cx);
            if ((d1 * d2).simd_le(z) & (d3 * d4).simd_le(z) & (d1.simd_ne(d2)) & near).any() { return true; }
        }
    }
    false
}

/// Exact collision test (outline or containment), given overlapping bounding boxes
#[inline(always)]
fn collide(a: &Geo, d: (f32, f32), ab: [f32; 4], b: &Geo) -> bool {
    let bb = b.bb;
    let r = [ab[0].max(bb[0]), ab[1].max(bb[1]), ab[2].min(bb[2]), ab[3].min(bb[3])];
    if r[0] > r[2] || r[1] > r[3] { return false; }
    if edges_hit(a, d, b, r) { return true; }
    let e = 1e-2;
    if bb[0] - e <= ab[0] && bb[1] - e <= ab[1] && bb[2] + e >= ab[2] && bb[3] + e >= ab[3] { b.contains(a.poi.0 + d.0, a.poi.1 + d.1) }
    else if ab[0] - e <= bb[0] && ab[1] - e <= bb[1] && ab[2] + e >= bb[2] && ab[3] + e >= bb[3] { a.contains(b.poi.0 - d.0, b.poi.1 - d.1) }
    else { false }
}

#[derive(Default)]
struct Slot { dt: Option<(usize, DTransformation, bool)>, g: Geo }
struct RotEntry { shape: std::sync::Arc<SPolygon>, base: Geo, rots: Vec<(f32, Geo)> }
/// Geometry of the placed items by slot number; valid while type and pose are unchanged
#[derive(Default)]
pub struct Scratch {
    slots: Vec<Slot>,
    base: Geo,
    rot: Geo,
    rot_bank: Vec<Option<RotEntry>>,
    bx: [Vec<f32>; 4],
    bd: [Vec<f32>; 4],
    ent: Vec<(u32, f32, f32)>,
}
thread_local! { static SCR: RefCell<Vec<Scratch>> = const { RefCell::new(vec![]) }; }

fn slot(pk: PItemKey) -> usize { (pk.data().as_ffi() & 0xffff_ffff) as usize }

impl Scratch {
    /// Geometry of placed item `pk`, loaded on first use
    #[inline(always)]
    fn load(&mut self, l: &Layout, pk: PItemKey, dop: bool) {
        let i = slot(pk);
        if i >= self.slots.len() { self.slots.resize_with(i + 8, Default::default); }
        let pi = &l.placed_items()[pk];
        let key = (pi.item().idx(), pi.d_transf(), dop);
        let s = &mut self.slots[i];
        if s.dt != Some(key) { s.g.load_with(pi.shape(), dop); s.dt = Some(key); }
    }
    /// Boxes of all other items and their images: entry (slot, x offset, weight)
    fn neighbours(&mut self, l: &Layout, me: PItemKey, p: Option<Period>, opt: bool, w: impl Fn(PItemKey) -> f32) {
        for b in &mut self.bx { b.clear(); }
        for b in &mut self.bd { b.clear(); }
        self.ent.clear();
        let (lo, hi) = match p { Some(p) => (p.m - p.d, p.m + p.w + p.d), None => (f32::MIN, f32::MAX) };
        for (pk, _) in l.placed_items() {
            if pk == me { continue; }
            self.load(l, pk, opt);
            let (i, wt) = (slot(pk), w(pk));
            let b = self.slots[i].g.bb;
            let dp = self.slots[i].g.dop;
            for o in std::iter::once(0.0).chain(p.iter().flat_map(|p| p.offsets())) {
                if b[2] + o < lo || b[0] + o > hi { continue; }
                for (v, x) in self.bx.iter_mut().zip([b[0] + o, b[1], b[2] + o, b[3]]) { v.push(x); }
                if opt {
                    for (v, x) in self.bd.iter_mut().zip([dp[0] + o, dp[1] + o, dp[2] + o, dp[3] + o]) { v.push(x); }
                }
                self.ent.push((i as u32, o, wt));
            }
        }
        let len = self.ent.len().next_multiple_of(L);
        for (v, x) in self.bx.iter_mut().zip([f32::MAX, f32::MAX, f32::MIN, f32::MIN]) { v.resize(len, x); }
        if opt {
            for (v, x) in self.bd.iter_mut().zip([f32::MAX, f32::MAX, f32::MIN, f32::MIN]) { v.resize(len, x); }
        }
    }
    /// Calls `f` for every entry whose box overlaps `b` until it returns true
    #[inline(always)]
    fn overlapping(&self, b: [f32; 4], out: &mut [u32]) -> usize {
        let q = b.map(F::splat);
        let mut n = 0;
        for i in (0..self.bx[0].len()).step_by(L) {
            let mut m = (ld(&self.bx[0], i).simd_le(q[2]) & ld(&self.bx[2], i).simd_ge(q[0]) & ld(&self.bx[1], i).simd_le(q[3]) & ld(&self.bx[3], i).simd_ge(q[1])).to_bitmask();
            while m != 0 { let j = m.trailing_zeros() as usize; m &= m - 1; if n < out.len() { out[n] = (i + j) as u32; n += 1; } }
        }
        n
    }
    /// SIMD AABB + DOP-8 (45-deg octagon) overlap filter: rejects oblique false positives in SIMD
    /// before touching poles or outlines.
    #[inline(always)]
    fn overlapping_dop(&self, b: [f32; 4], d: [f32; 4], out: &mut [u32]) -> usize {
        let q = b.map(F::splat);
        let qd = d.map(F::splat);
        let mut n = 0;
        for i in (0..self.bx[0].len()).step_by(L) {
            let aabb = ld(&self.bx[0], i).simd_le(q[2]) & ld(&self.bx[2], i).simd_ge(q[0]) & ld(&self.bx[1], i).simd_le(q[3]) & ld(&self.bx[3], i).simd_ge(q[1]);
            if !aabb.any() { continue; }
            let dop = ld(&self.bd[0], i).simd_le(qd[2]) & ld(&self.bd[2], i).simd_ge(qd[0]) & ld(&self.bd[1], i).simd_le(qd[3]) & ld(&self.bd[3], i).simd_ge(qd[1]);
            let mut m = (aabb & dop).to_bitmask();
            while m != 0 { let j = m.trailing_zeros() as usize; m &= m - 1; if n < out.len() { out[n] = (i + j) as u32; n += 1; } }
        }
        n
    }
}

/// Pad flat box arrays to a multiple of SIMD width `L` with empty-interval sentinels.
pub(crate) fn pad_boxes(bx: &mut [Vec<f32>; 4]) {
    let len = bx[0].len().next_multiple_of(L);
    for (v, x) in bx.iter_mut().zip([f32::MAX, f32::MAX, f32::MIN, f32::MIN]) { v.resize(len, x); }
}

/// Container and periodic self-overlap loss for a piece with bounding box `bb`.
#[inline(always)]
pub(crate) fn outside(bb: [f32; 4], c: Rect, period: Option<Period>, pen2_wc: f32) -> (f32, bool) {
    let (mut loss, mut any) = (0.0f32, false);
    if let Some(p) = period {
        let over = bb[2] - bb[0] - p.w;
        if over > 0.0 { any = true; loss += 2.0 * ((over + 1.0) * (bb[3] - bb[1])).sqrt() * pen2_wc; }
    }
    if !(c.x_min < bb[0] && bb[2] < c.x_max && c.y_min < bb[1] && bb[3] < c.y_max) {
        any = true;
        let (ix, iy) = (bb[2].min(c.x_max) - bb[0].max(c.x_min), bb[3].min(c.y_max) - bb[1].max(c.y_min));
        let a = (bb[2] - bb[0]) * (bb[3] - bb[1]);
        let o = if ix > 0.0 && iy > 0.0 { (a - ix * iy).max(0.0) + 0.0001 * a } else {
            a + (((bb[0] + bb[2]) - (c.x_min + c.x_max)) / 2.0).hypot(((bb[1] + bb[3]) - (c.y_min + c.y_max)) / 2.0)
        };
        loss += 2.0 * o.sqrt() * pen2_wc;
    }
    (loss, any)
}

/// Standalone SIMD AABB-only overlap filter over padded flat arrays.
#[inline(always)]
pub(crate) fn overlapping_aabb_boxes(bx: &[Vec<f32>; 4], b: [f32; 4], out: &mut [u32]) -> usize {
    let q = b.map(F::splat);
    let mut n = 0;
    for i in (0..bx[0].len()).step_by(L) {
        let mut m = (ld(&bx[0], i).simd_le(q[2]) & ld(&bx[2], i).simd_ge(q[0]) & ld(&bx[1], i).simd_le(q[3]) & ld(&bx[3], i).simd_ge(q[1])).to_bitmask();
        while m != 0 { let j = m.trailing_zeros() as usize; m &= m - 1; if n < out.len() { out[n] = (i + j) as u32; n += 1; } }
    }
    n
}

pub struct FastEvaluator<'a> {
    s: Scratch,
    rot: f32,
    bank_slot: usize,
    last_idx: Option<usize>,
    use_bank: bool,
    use_dop: bool,
    is_continuous: bool,
    cont: Rect,
    wc: f32,
    pen2: f32,
    period: Option<Period>,
    n: usize,
    _l: std::marker::PhantomData<&'a ()>,
}

impl<'a> FastEvaluator<'a> {
    pub fn new(l: &'a Layout, item: &'a Item, me: PItemKey, ct: &'a CollisionTracker) -> Self {
        let t = crate::prof::now();
        let mut s = SCR.with_borrow_mut(|v| v.pop()).unwrap_or_default();
        let use_dop = crate::sample::opt();
        let is_discrete_small = matches!(item.allowed_orientations().rotations(), jagua_rs::geometry::geo_enums::RotationRange::Discrete(a) if a.len() <= 8);
        let is_continuous = matches!(item.allowed_orientations().rotations(), jagua_rs::geometry::geo_enums::RotationRange::Continuous);
        let use_bank = use_dop && (is_discrete_small || is_continuous);
        let bank_slot = item.idx() % 64;
        let pen2 = if use_bank {
            if s.rot_bank.len() < 64 { s.rot_bank.resize_with(64, || None); }
            let slot = &mut s.rot_bank[bank_slot];
            if slot.as_ref().is_none_or(|e| !std::sync::Arc::ptr_eq(&e.shape, item.shape_cd())) {
                let mut base = Geo::default();
                base.load_with(item.shape_cd(), use_dop);
                *slot = Some(RotEntry { shape: item.shape_cd().clone(), base, rots: Vec::with_capacity(16) });
            }
            let pen = slot.as_ref().unwrap().base.pen;
            pen * pen
        } else {
            s.base.load_with(item.shape_cd(), use_dop);
            s.rot.clone_from(&s.base);
            s.base.pen * s.base.pen
        };
        s.neighbours(l, me, ct.period, use_dop, |pk| ct.get_pair_weight(me, pk));
        crate::prof::add(11, t);
        let init_rot = if use_bank { f32::NAN } else { 0.0 };
        Self { s, rot: init_rot, bank_slot, last_idx: None, use_bank, use_dop, is_continuous, cont: l.container().outer_cd().bbox(), wc: ct.get_container_weight(me), pen2, period: ct.period, n: 0, _l: std::marker::PhantomData }
    }
    #[inline(always)]
    fn eval(&mut self, dt: DTransformation, ub: Option<SampleEval>) -> SampleEval {
        self.n += 1;
        let bound = match ub { Some(SampleEval::Collision { loss }) => loss, Some(SampleEval::Clear { .. }) => 0.0, _ => f32::INFINITY };
        let dt = match self.period { Some(p) => p.wrap(dt), None => dt };
        let (d, r) = (dt.translation(), dt.rotation());
        let s = &mut self.s;
        let g_idx: Option<usize> = if self.use_bank {
            if r == self.rot {
                self.last_idx
            } else {
                let entry = s.rot_bank[self.bank_slot].as_mut().unwrap();
                let cacheable = if self.is_continuous {
                    const STEP: f32 = std::f32::consts::TAU / 16.0;
                    const INV_STEP: f32 = 16.0 / std::f32::consts::TAU;
                    let k = (r * INV_STEP).round();
                    (r - k * STEP).abs() < 1e-5
                } else {
                    true
                };
                let idx = if cacheable {
                    if let Some(pos) = entry.rots.iter().position(|(ang, _)| (*ang - r).abs() < 1e-6) {
                        Some(pos)
                    } else if entry.rots.len() < 16 {
                        let mut g_rot = entry.base.clone();
                        if r != 0.0 { g_rot.rotate_from(&entry.base, r.sin_cos(), self.use_dop); }
                        entry.rots.push((r, g_rot));
                        Some(entry.rots.len() - 1)
                    } else {
                        if s.rot.x.len() != entry.base.x.len() || s.rot.px.len() != entry.base.px.len() {
                            s.rot.clone_from(&entry.base);
                        }
                        s.rot.rotate_from(&entry.base, r.sin_cos(), self.use_dop);
                        None
                    }
                } else {
                    if s.rot.x.len() != entry.base.x.len() || s.rot.px.len() != entry.base.px.len() {
                        s.rot.clone_from(&entry.base);
                    }
                    s.rot.rotate_from(&entry.base, r.sin_cos(), self.use_dop);
                    None
                };
                self.rot = r;
                self.last_idx = idx;
                idx
            }
        } else {
            if r != self.rot { let (a, b) = (&mut s.rot, &s.base); a.rotate_from(b, r.sin_cos(), self.use_dop); self.rot = r; }
            None
        };
        let g: &Geo = match g_idx {
            Some(pos) => &s.rot_bank[self.bank_slot].as_ref().unwrap().rots[pos].1,
            None => &s.rot,
        };
        let bb = [g.bb[0] + d.0, g.bb[1] + d.1, g.bb[2] + d.0, g.bb[3] + d.1];
        let (mut loss, mut any) = (0.0f32, false);
        if let Some(p) = self.period {
            let over = bb[2] - bb[0] - p.w;
            if over > 0.0 { any = true; loss += 2.0 * ((over + 1.0) * (bb[3] - bb[1])).sqrt() * self.pen2 * self.wc; }
        }
        let c = self.cont;
        if !(c.x_min < bb[0] && bb[2] < c.x_max && c.y_min < bb[1] && bb[3] < c.y_max) {
            any = true;
            let (ix, iy) = (bb[2].min(c.x_max) - bb[0].max(c.x_min), bb[3].min(c.y_max) - bb[1].max(c.y_min));
            let a = (bb[2] - bb[0]) * (bb[3] - bb[1]);
            let o = if ix > 0.0 && iy > 0.0 { (a - ix * iy).max(0.0) + 0.0001 * a } else {
                a + (((bb[0] + bb[2]) - (c.x_min + c.x_max)) / 2.0).hypot(((bb[1] + bb[3]) - (c.y_min + c.y_max)) / 2.0)
            };
            loss += 2.0 * o.sqrt() * self.pen2 * self.wc;
        }
        if loss > bound { return SampleEval::Invalid; }
        let mut c = [0u32; 256];
        let n = if self.use_dop {
            let du = d.0 + d.1;
            let dv = d.0 - d.1;
            let gd = [g.dop[0] + du - 1e-3, g.dop[1] + dv - 1e-3, g.dop[2] + du + 1e-3, g.dop[3] + dv + 1e-3];
            s.overlapping_dop(bb, gd, &mut c)
        } else {
            s.overlapping(bb, &mut c)
        };
        // deep overlaps first: they exceed the bound soonest
        let mut m = 0;
        for i in 0..n {
            let (k, o, w) = s.ent[c[i] as usize];
            let b = &s.slots[k as usize].g;
            let dd = (d.0 - o, d.1);
            let t = crate::prof::now();
            let hit = poles_hit(g, dd, b, 4);
            crate::prof::add(3, t);
            if hit {
                if bound <= 0.0 { return SampleEval::Invalid; }
                any = true;
                match quantify(g, dd, b, (bound - loss) / w) { Some(q) => loss += q * w, None => return SampleEval::Invalid }
            } else { c[m] = c[i]; m += 1; }
        }
        for &i in &c[..m] {
            let (k, o, w) = s.ent[i as usize];
            let b = &s.slots[k as usize].g;
            let dd = (d.0 - o, d.1);
            let t = crate::prof::now();
            let hit = collide(g, dd, [bb[0] - o, bb[1], bb[2] - o, bb[3]], b);
            crate::prof::add(4, t);
            if hit {
                if bound <= 0.0 { return SampleEval::Invalid; }
                any = true;
                match quantify(g, dd, b, (bound - loss) / w) { Some(q) => loss += q * w, None => return SampleEval::Invalid }
            }
        }
        if any { SampleEval::Collision { loss } } else { SampleEval::Clear { loss: 0.0 } }
    }
}

impl Drop for FastEvaluator<'_> {
    fn drop(&mut self) { let s = std::mem::take(&mut self.s); SCR.with_borrow_mut(|v| v.push(s)); }
}

impl SampleEvaluator for FastEvaluator<'_> {
    fn evaluate_sample(&mut self, dt: DTransformation, ub: Option<SampleEval>) -> SampleEval {
        let t = crate::prof::now();
        let r = self.eval(dt, ub);
        crate::prof::add(1, t);
        r
    }
    fn n_evals(&self) -> usize { self.n }
}

/// Losses of placed item `pk` with every other item it collides with (summed over the periodic images), and with the container
pub fn losses(l: &Layout, pk: PItemKey, p: Option<Period>, mut f: impl FnMut(PItemKey, f32)) -> f32 {
    let mut s = SCR.with_borrow_mut(|v| v.pop()).unwrap_or_default();
    let use_dop = crate::sample::opt();
    s.load(l, pk, use_dop);
    let me = &s.slots[slot(pk)].g;
    let mut a = std::mem::take(&mut s.rot); a.clone_from(me);
    let sh = l.placed_items()[pk].shape();
    let mut cont = p.map_or(0.0, |p| p.self_loss(sh));
    let c = l.container().outer_cd().bbox();
    if !(c.x_min < a.bb[0] && a.bb[2] < c.x_max && c.y_min < a.bb[1] && a.bb[3] < c.y_max) { cont += quantify_collision_poly_container(sh, c); }
    for (q, _) in l.placed_items() {
        if q == pk { continue; }
        s.load(l, q, use_dop);
        let b = &s.slots[slot(q)].g;
        let mut t = 0.0;
        for o in std::iter::once(0.0).chain(p.iter().flat_map(|p| p.offsets())) {
            let ab = [a.bb[0] - o, a.bb[1], a.bb[2] - o, a.bb[3]];
            if ab[0] > b.bb[2] || ab[2] < b.bb[0] || ab[1] > b.bb[3] || ab[3] < b.bb[1] { continue; }
            if use_dop && (a.dop[2] - o + 1e-3 < b.dop[0] || b.dop[2] + 1e-3 < a.dop[0] - o || a.dop[3] - o + 1e-3 < b.dop[1] || b.dop[3] + 1e-3 < a.dop[1] - o) { continue; }
            if poles_hit(&a, (-o, 0.0), b, 4) || collide(&a, (-o, 0.0), ab, b) { t += quantify(&a, (-o, 0.0), b, f32::INFINITY).unwrap(); }
        }
        if t > 0.0 { f(q, t); }
    }
    s.rot = a;
    SCR.with_borrow_mut(|v| v.push(s));
    cont
}

/// Compute all container and pairwise losses for a fresh `CollisionTracker` in one triangular pass
/// (each unordered pair evaluated once, zero Geo clones, single scratch pop/push).
pub fn losses_all(l: &Layout, p: Option<Period>, ot: &mut CollisionTracker) {
    let mut s = SCR.with_borrow_mut(|v| v.pop()).unwrap_or_default();
    let c = l.container().outer_cd().bbox();
    let mut items: Vec<(PItemKey, usize, usize)> = Vec::with_capacity(l.placed_items().len());
    for (pk, _) in l.placed_items() {
        s.load(l, pk, true);
        items.push((pk, slot(pk), ot.pk_idx_map[pk]));
    }
    for (pk, sl, idx) in &items {
        let a = &s.slots[*sl].g;
        let sh = l.placed_items()[*pk].shape();
        let mut cont = p.map_or(0.0, |p| p.self_loss(sh));
        if !(c.x_min < a.bb[0] && a.bb[2] < c.x_max && c.y_min < a.bb[1] && a.bb[3] < c.y_max) {
            cont += quantify_collision_poly_container(sh, c);
        }
        ot.container_collisions[*idx].loss = cont;
    }
    for x in 0..items.len() {
        let (_, sla, idxa) = items[x];
        let a = &s.slots[sla].g;
        for y in (x + 1)..items.len() {
            let (_, slb, idxb) = items[y];
            let b = &s.slots[slb].g;
            let mut t = 0.0;
            for o in std::iter::once(0.0).chain(p.iter().flat_map(|p| p.offsets())) {
                let ab = [a.bb[0] - o, a.bb[1], a.bb[2] - o, a.bb[3]];
                if ab[0] > b.bb[2] || ab[2] < b.bb[0] || ab[1] > b.bb[3] || ab[3] < b.bb[1] { continue; }
                if a.dop[2] - o + 1e-3 < b.dop[0] || b.dop[2] + 1e-3 < a.dop[0] - o || a.dop[3] - o + 1e-3 < b.dop[1] || b.dop[3] + 1e-3 < a.dop[1] - o { continue; }
                if poles_hit(a, (-o, 0.0), b, 4) || collide(a, (-o, 0.0), ab, b) {
                    t += quantify(a, (-o, 0.0), b, f32::INFINITY).unwrap();
                }
            }
            if t > 0.0 {
                ot.pair_collisions[(idxa, idxb)].loss = t;
            }
        }
    }
    SCR.with_borrow_mut(|v| v.push(s));
}

/// Dev check: compares both evaluators on random poses near the current one
pub static CHECK: AtomicBool = AtomicBool::new(false);
pub fn check(l: &Layout, item: &Item, pk: PItemKey, ct: &CollisionTracker, rng: &mut impl rand::Rng) {
    use rand::RngExt;
    use std::sync::atomic::AtomicUsize;
    static N: [AtomicUsize; 3] = [const { AtomicUsize::new(0) }; 3];
    let (mut a, mut b) = (crate::eval::sep_evaluator::SeparationEvaluator::new(l, item, pk, ct), FastEvaluator::new(l, item, pk, ct));
    let dt = l.placed_items()[pk].d_transf();
    for i in 0..20 {
        let s: f32 = [0.0f32, 1.0, 10.0, 100.0, 1000.0][i % 5];
        let (x, y) = dt.translation();
        let c = DTransformation::new(dt.rotation() + rng.random_range(-0.01..0.01) * s.min(30.0), (x + rng.random_range(-1.0..1.0) * s, y + rng.random_range(-1.0..1.0) * s));
        let (p, q) = (a.evaluate_sample(c, None), b.evaluate_sample(c, None));
        let v = |e| match e { SampleEval::Collision { loss } => loss, SampleEval::Clear { .. } => 0.0, _ => f32::INFINITY };
        let (p, q) = (v(p), v(q));
        let bad = (p - q).abs() > 1e-3 * p.max(q).max(1.0);
        N[0].fetch_add(1, Relaxed);
        if bad { N[1].fetch_add(1, Relaxed); if (p == 0.0) != (q == 0.0) { N[2].fetch_add(1, Relaxed); } if N[1].load(Relaxed) < 30 { eprintln!("CHECK differs: scale {s} old {p} new {q}"); } }
    }
    let n = N[0].load(Relaxed);
    if n % 100_000 < 20 { eprintln!("CHECK {n} poses, {} differ, {} in the verdict", N[1].load(Relaxed), N[2].load(Relaxed)); }
}
