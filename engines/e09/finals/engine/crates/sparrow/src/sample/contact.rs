//! V3-D17 M6: contact-guided candidate construction (slide an item into contact with a neighbour, then into a
//! second contact), used to replace a fraction of the uniform container samples in `search_placement`.
use jagua_rs::collision_detection::hazards::filter::HazKeyFilter;
use jagua_rs::collision_detection::hazards::BasicHazardEntity;
use jagua_rs::entities::{Item, Layout, PItemKey};
use jagua_rs::geometry::geo_traits::TransformableFrom;
use jagua_rs::geometry::primitives::SPolygon;
use jagua_rs::geometry::DTransformation;
use rand::{Rng, RngExt};

pub struct ContactGen<'a> {
    l: &'a Layout,
    item: &'a Item,
    ref_pk: Option<PItemKey>,
    filter: HazKeyFilter,
    buf: SPolygon,
    /// (bbox centre, half diagonal) of every other placed item
    others: Vec<((f32, f32), f32)>,
    cur_rot: f32,
    copy_rots: Vec<f32>,
    pub n_queries: usize,
}

impl<'a> ContactGen<'a> {
    pub fn new(l: &'a Layout, item: &'a Item, ref_pk: Option<PItemKey>, rng: &mut impl Rng) -> Self {
        use rand::seq::IteratorRandom;
        let filter = match ref_pk {
            Some(pk) => {
                let e = BasicHazardEntity::from((pk, &l.placed_items()[pk]));
                HazKeyFilter::from_keys(l.cde().haz_key(&e))
            }
            None => HazKeyFilter::from_keys(std::iter::empty()),
        };
        let others = l.placed_items().iter().filter(|(k, _)| Some(*k) != ref_pk).map(|(_, pi)| {
            let b = pi.shape().bbox();
            ((0.5 * (b.x_min + b.x_max), 0.5 * (b.y_min + b.y_max)), 0.5 * (b.width().powi(2) + b.height().powi(2)).sqrt())
        }).collect();
        let cur_rot = ref_pk.map(|pk| l.placed_items()[pk].d_transf().rotation()).unwrap_or(0.0);
        let copy_rots = l.placed_items().iter()
            .filter(|(k, pi)| Some(*k) != ref_pk && pi.item().idx() == item.idx())
            .map(|(_, pi)| pi.d_transf().rotation()).choose_multiple(rng, 4);
        Self { l, item, ref_pk, filter, buf: item.shape_cd().as_ref().clone(), others, cur_rot, copy_rots, n_queries: 0 }
    }

    fn free(&mut self, dt: &DTransformation) -> bool {
        self.n_queries += 1;
        let shape = self.buf.transform_from(self.item.shape_cd().as_ref(), &dt.compose());
        !self.l.cde().detect_poly_collision(shape, &self.filter)
    }

    /// Returns a clear pose touching (about) two obstacles, or `None`.
    pub fn sample(&mut self, rng: &mut impl Rng) -> Option<DTransformation> {
        if self.others.is_empty() { return None; }
        // rotation
        let u: f32 = rng.random();
        let r = if u < 0.25 { self.cur_rot } else if u < 0.5 { self.cur_rot + std::f32::consts::PI }
            else if u < 0.75 && !self.copy_rots.is_empty() { self.copy_rots[rng.random_range(0..self.copy_rots.len())] }
            else { rng.random_range(0.0..std::f32::consts::TAU) };
        // centre offset and half diagonal of the item at this rotation
        let b0 = { let s = self.buf.transform_from(self.item.shape_cd().as_ref(), &DTransformation::new(r, (0.0, 0.0)).compose()); s.bbox() };
        let o = (0.5 * (b0.x_min + b0.x_max), 0.5 * (b0.y_min + b0.y_max));
        let r_it = 0.5 * (b0.width().powi(2) + b0.height().powi(2)).sqrt();
        let pose = |c: (f32, f32)| DTransformation::new(r, (c.0 - o.0, c.1 - o.1));

        // neighbour i (random), slide in from a random direction
        let (ci, ri) = self.others[rng.random_range(0..self.others.len())];
        let phi = rng.random_range(0.0..std::f32::consts::TAU);
        let dir = (phi.cos(), phi.sin());
        let dd = ri + r_it + 1.0;
        let at = |s: f32| (ci.0 + dir.0 * dd * (1.0 - s), ci.1 + dir.1 * dd * (1.0 - s));
        if !self.free(&pose(at(0.0))) { return None; }
        let (mut lo, mut hi) = (0.0f32, f32::NAN);
        const N: usize = 10;
        for s in 1..=N {
            let t = s as f32 / N as f32;
            if self.free(&pose(at(t))) { lo = t; } else { hi = t; break; }
        }
        if hi.is_nan() { return None; }
        for _ in 0..6 { let m = 0.5 * (lo + hi); if self.free(&pose(at(m))) { lo = m; } else { hi = m; } }
        let p1 = at(lo);

        // second contact: slide toward neighbour k / tangentially / to a wall
        let mut dirs: Vec<(f32, f32)> = Vec::with_capacity(6);
        let (ck, _) = self.others[rng.random_range(0..self.others.len())];
        let (vx, vy) = (ck.0 - p1.0, ck.1 - p1.1);
        let vn = (vx * vx + vy * vy).sqrt();
        if vn > 1e-3 && vn < 4.0 * dd { dirs.push((vx / vn, vy / vn)); }
        dirs.push((-dir.1, dir.0)); dirs.push((dir.1, -dir.0));
        dirs.extend([(0.0, -1.0), (0.0, 1.0), (-1.0, 0.0), (1.0, 0.0)].into_iter().map(|d| (d.0, d.1)));
        // random order of the first few
        let k = dirs.len();
        for i in (1..k).rev() { let j = rng.random_range(0..=i); dirs.swap(i, j); }
        let eps = 0.004 * dd;
        for d in dirs.into_iter().take(3) {
            let at2 = |s: f32| (p1.0 + d.0 * s, p1.1 + d.1 * s);
            if !self.free(&pose(at2(eps))) { continue; }
            let mut good = eps;
            let mut bad = f32::NAN;
            let mut s = 2.0 * eps;
            while s < 1.5 * dd { if self.free(&pose(at2(s))) { good = s; s *= 2.0; } else { bad = s; break; } }
            if bad.is_nan() { return Some(pose(at2(good))); }
            for _ in 0..6 { let m = 0.5 * (good + bad); if self.free(&pose(at2(m))) { good = m; } else { bad = m; } }
            return Some(pose(at2(good)));
        }
        Some(pose(p1))
    }
}
