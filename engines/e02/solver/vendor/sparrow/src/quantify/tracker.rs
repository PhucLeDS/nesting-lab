use crate::consts::{GLS_WEIGHT_DECAY, GLS_WEIGHT_MAX, GLS_WEIGHT_MAX_INC_RATIO, GLS_WEIGHT_MIN_INC_RATIO};
use crate::quantify::pair_matrix::PairMatrix;
use crate::quantify::{quantify_collision_poly_container, quantify_collision_poly_poly};
use crate::util::assertions::tracker_matches_layout;
use jagua_rs::collision_detection::hazards::collector::{BasicHazardCollector, HazardCollector};
use jagua_rs::collision_detection::hazards::BasicHazardEntity;
use jagua_rs::collision_detection::hazards::filter::NoFilter;
use jagua_rs::entities::{Layout, PItemKey};
use jagua_rs::geometry::geo_traits::Transformable;
use ordered_float::Float;
use slotmap::SecondaryMap;

/// Cylinder topology: the pattern repeats in x with period `w`; canonical centroids lie in [m, m+w).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Period { pub w: f32, pub m: f32, /** largest item diameter */ pub d: f32, /** height of the strip when the block is kept 180-degree symmetric, else 0 */ pub sym_h: f32 }

impl Period {
    pub fn wrap(&self, dt: jagua_rs::geometry::DTransformation) -> jagua_rs::geometry::DTransformation {
        let (x, y) = dt.translation();
        let u = (x - self.m).rem_euclid(self.w);
        let u = if u >= self.w { 0.0 } else { u };
        jagua_rs::geometry::DTransformation::new(dt.rotation(), (self.m + u, y))
    }
    pub fn new(w: f32, d: f32) -> Self { Period { w, m: if w > d { w } else { 2.0 * w } + d, d, sym_h: 0.0 } }
    pub fn with_sym(mut self, h: f32) -> Self { self.sym_h = h; self }
    /// Image of a pose under the 180-degree rotation about (u = 0, y = h / 2)
    pub fn image(&self, dt: jagua_rs::geometry::DTransformation) -> jagua_rs::geometry::DTransformation {
        let (x, y) = dt.translation();
        self.wrap(jagua_rs::geometry::DTransformation::new(dt.rotation() + std::f32::consts::PI, (2.0 * self.m - x, self.sym_h - y)))
    }
    /// How far apart two poses are (mm; angles weighted by the largest diameter)
    pub fn pose_dist(&self, a: jagua_rs::geometry::DTransformation, b: jagua_rs::geometry::DTransformation) -> f32 {
        let ((ax, ay), (bx, by)) = (a.translation(), b.translation());
        let dx = (ax - bx).rem_euclid(self.w);
        dx.min(self.w - dx) + (ay - by).abs() + (1.0 - (a.rotation() - b.rotation()).cos()).max(0.0).sqrt() * self.d
    }
    /// Width of the dummy container in which all images stay strictly inside horizontally
    pub fn container_width(&self) -> f32 { 2.0 * self.m + self.w }
    /// Non-zero image offsets that can interact with a canonical item
    pub fn offsets(&self) -> impl Iterator<Item = f32> + use<> {
        let (w, n) = (self.w, if self.w > self.d { 2 } else { 4 });
        [-1.0, 1.0, -2.0, 2.0].into_iter().take(n).map(move |k| k * w)
    }
    /// An image is out of reach of every canonical item
    pub fn out_of_reach(&self, b: &jagua_rs::geometry::primitives::Rect) -> bool {
        b.x_max < self.m - self.d || b.x_min > self.m + self.w + self.d
    }
    /// Loss of an item that wraps onto itself: its x-extent may not exceed the period
    pub fn self_loss(&self, s: &jagua_rs::geometry::primitives::SPolygon) -> f32 {
        let over = s.bbox().width() - self.w;
        if over <= 0.0 { 0.0 } else { 2.0 * ((over + 1.0) * s.bbox().height()).sqrt() * crate::quantify::calc_shape_penalty(s, s) }
    }
}

/// Tracker of both collisions between pair of items and collisions with the container.
/// It also stores the weights for every pair of hazards and is used as a cache for collisions.
#[derive(Debug, Clone)]
pub struct CollisionTracker {
    pub size: usize,
    pub pk_idx_map: SecondaryMap<PItemKey, usize>,
    pub pair_collisions: PairMatrix,
    pub container_collisions: Vec<CTEntry>,
    pub period: Option<Period>,
    /// pieces that may stick out of the container (fixed pieces at an open side)
    pub exempt: Vec<PItemKey>,
}

pub type CTSnapshot = CollisionTracker;

impl CollisionTracker {
    pub fn new(l: &Layout) -> Self { Self::new_periodic(l, None) }

    pub fn empty(period: Option<Period>) -> Self {
        Self {
            size: 0,
            pk_idx_map: SecondaryMap::new(),
            pair_collisions: PairMatrix::new(0),
            container_collisions: vec![],
            period,
            exempt: vec![],
        }
    }

    pub fn new_periodic(l: &Layout, period: Option<Period>) -> Self {
        let size = l.placed_items().len();

        // Create the tracker
        let mut ot = Self {
            size,
            pk_idx_map: l.placed_items().keys().enumerate()
                .map(|(i, pk)| (pk, i))
                .collect(),
            pair_collisions: PairMatrix::new(size),
            container_collisions: vec![CTEntry { weight: 1.0, loss: 0.0 }; size],
            period,
            exempt: vec![],
        };

        // Recompute the loss for all items
        #[cfg(feature = "simd")]
        if crate::sample::opt() && crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed) {
            if crate::eval::nfp45::with_active_tab(|tab| crate::eval::nfp45::losses_all(tab, l, period, &mut ot)) == Some(true) {
                debug_assert!(tracker_matches_layout(&ot, l));
                return ot;
            }
            crate::eval::fast::losses_all(l, period, &mut ot);
            debug_assert!(tracker_matches_layout(&ot, l));
            return ot;
        }
        l.placed_items().keys().for_each(|pk| {
            ot.recompute_loss_for_item(pk, l)
        });

        debug_assert!(tracker_matches_layout(&ot, l));

        ot
    }

    fn recompute_loss_for_item(&mut self, pk: PItemKey, l: &Layout) {
        let idx = self.pk_idx_map[pk];
        let pi = &l.placed_items()[pk];
        let shape = pi.shape();

        // Reset all current loss values for the item
        for i in 0..self.size {
            self.pair_collisions[(idx, i)].loss = 0.0;
        }
        self.container_collisions[idx].loss = 0.0;

        #[cfg(feature = "simd")]
        if crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed) {
            if crate::sample::opt() {
                if let Some(Some(c)) = crate::eval::nfp45::with_active_tab(|tab| {
                    crate::eval::nfp45::losses(tab, l, pk, self.period, &mut |q, loss| { let j = self.pk_idx_map[q]; self.pair_collisions[(idx, j)].loss = loss; })
                }) {
                    self.container_collisions[idx].loss = c;
                    return;
                }
            }
            let c = crate::eval::fast::losses(l, pk, self.period, |q, loss| { let j = self.pk_idx_map[q]; self.pair_collisions[(idx, j)].loss = loss; });
            self.container_collisions[idx].loss = c;
            return;
        }

        // Compute which hazards are currently colliding with the item
        let mut collector = BasicHazardCollector::with_capacity(l.placed_items().len() + 1);
        l.cde().collect_poly_collisions(shape, &NoFilter, &mut collector);
        // Remove the item itself from the detector
        collector.remove_by_entity(&BasicHazardEntity::from((pk, pi)));

        // For each colliding hazard, quantify the collision and store it in the tracker
        for (_, haz) in collector.iter() {
            match haz {
                BasicHazardEntity::PlacedItem { pk: other_pk, .. } => {
                    let shape_other = l.placed_items()[*other_pk].shape();
                    let idx_other = self.pk_idx_map[*other_pk];

                    let loss = quantify_collision_poly_poly(shape, shape_other);
                    assert!(loss > 0.0, "loss for a collision should be > 0.0");
                    self.pair_collisions[(idx, idx_other)].loss = loss;
                }
                BasicHazardEntity::Exterior if self.exempt.contains(&pk) => {}
                BasicHazardEntity::Exterior => {
                    let loss = quantify_collision_poly_container(shape, l.container().outer_cd().bbox());
                    assert!(loss > 0.0, "loss for a collision should be > 0.0");
                    self.container_collisions[idx].loss = loss;
                }
                _ => unimplemented!("unsupported hazard entity"),
            }
        }

        if let Some(p) = self.period {
            self.container_collisions[idx].loss += p.self_loss(shape);
            for dx in p.offsets() {
                let mut img: jagua_rs::geometry::primitives::SPolygon = shape.as_ref().clone();
                img.transform(&jagua_rs::geometry::Transformation::from_translation((dx, 0.0)));
                if p.out_of_reach(&img.bbox()) { continue; }
                let mut collector = BasicHazardCollector::with_capacity(l.placed_items().len() + 1);
                l.cde().collect_poly_collisions(&img, &NoFilter, &mut collector);
                for (_, haz) in collector.iter() {
                    if let BasicHazardEntity::PlacedItem { pk: other_pk, .. } = haz {
                        if *other_pk == pk { continue; }
                        let loss = quantify_collision_poly_poly(&img, l.placed_items()[*other_pk].shape());
                        let idx_other = self.pk_idx_map[*other_pk];
                        self.pair_collisions[(idx, idx_other)].loss += loss;
                    }
                }
            }
        }
    }

    pub fn restore_but_keep_weights(&mut self, cts: &CTSnapshot, layout: &Layout) {
        //Copy the loss and keys, but keep the weights
        self.pk_idx_map = cts.pk_idx_map.clone();
        self.pair_collisions.data.iter_mut()
            .zip(cts.pair_collisions.data.iter())
            .for_each(|(a, b)| a.loss = b.loss);
        self.container_collisions.iter_mut()
            .zip(cts.container_collisions.iter())
            .for_each(|(a, b)| a.loss = b.loss);
        debug_assert!(tracker_matches_layout(self, layout));
    }

    pub fn save(&self) -> CTSnapshot {
        self.clone()
    }

    pub fn register_item_move(&mut self, l: &Layout, old_pk: PItemKey, new_pk: PItemKey) {
        //swap the keys in the pk_idx_map
        let idx = self.pk_idx_map.remove(old_pk).unwrap();
        self.pk_idx_map.insert(new_pk, idx);

        self.recompute_loss_for_item(new_pk, l);

        debug_assert!(tracker_matches_layout(self, l));
    }

    /// Fast path when the evaluator already proved `new_pk` has zero loss against
    /// the container and every other currently placed item.
    pub fn register_item_move_clear(&mut self, old_pk: PItemKey, new_pk: PItemKey) {
        let idx = self.pk_idx_map.remove(old_pk).unwrap();
        self.pk_idx_map.insert(new_pk, idx);
        for i in 0..self.size {
            self.pair_collisions[(idx, i)].loss = 0.0;
        }
        self.container_collisions[idx].loss = 0.0;
    }


    /// Algorithm 8 from https://doi.org/10.48550/arXiv.2509.13329
    pub fn update_weights(&mut self) {
        // Find the maximum loss across all entries
        let max_loss = self.pair_collisions.data.iter()
            .chain(self.container_collisions.iter())
            .map(|e| e.loss)
            .fold(0.0, |a, b| a.max(b));

        // Go over all entries (pairs) and modify their weights.
        for e in self.pair_collisions.data.iter_mut()
            .chain(self.container_collisions.iter_mut()) {
            let multiplier = match e.loss == 0.0 {
                true => {
                    // No collision at the moment, slowly decay the weight back to 1.0
                    GLS_WEIGHT_DECAY
                },
                false => {
                    // Collision detected, increase the weight based on 'how bad' the collision is relative to the worst collision
                    GLS_WEIGHT_MIN_INC_RATIO + (GLS_WEIGHT_MAX_INC_RATIO - GLS_WEIGHT_MIN_INC_RATIO) * (e.loss / max_loss)
                },
            };
            e.weight = (e.weight * multiplier).clamp(1.0, GLS_WEIGHT_MAX);
            debug_assert!(e.weight.is_finite());
        }
    }

    pub fn get_pair_weight(&self, pk1: PItemKey, pk2: PItemKey) -> f32 {
        let (idx1, idx2) = (self.pk_idx_map[pk1], self.pk_idx_map[pk2]);
        self.pair_collisions[(idx1, idx2)].weight
    }

    pub fn get_container_weight(&self, pk: PItemKey) -> f32 {
        let idx = self.pk_idx_map[pk];
        self.container_collisions[idx].weight
    }

    /// Algorithm 1 from https://doi.org/10.48550/arXiv.2509.13329
    /// Evaluations between item pairs are stored in this data-structure for quick and easy retrieval.
    pub fn get_pair_loss(&self, pk1: PItemKey, pk2: PItemKey) -> f32 {
        let (idx1, idx2) = (self.pk_idx_map[pk1], self.pk_idx_map[pk2]);
        self.pair_collisions[(idx1, idx2)].loss
    }

    pub fn get_container_loss(&self, pk: PItemKey) -> f32 {
        let idx = self.pk_idx_map[pk];
        self.container_collisions[idx].loss
    }

    pub fn get_loss(&self, pk: PItemKey) -> f32 {
        let idx = self.pk_idx_map[pk];

        let pair_loss = (0..self.size)
            .map(|i| self.pair_collisions[(idx, i)].loss)
            .sum::<f32>();

        self.container_collisions[idx].loss + pair_loss
    }

    pub fn get_weighted_loss(&self, pk: PItemKey) -> f32 {
        let idx = self.pk_idx_map[pk];

        let w_pair_loss = (0..self.size)
            .map(|i| self.pair_collisions[(idx, i)].weighted_loss())
            .sum::<f32>();

        self.container_collisions[idx].weighted_loss() + w_pair_loss
    }

    pub fn get_total_loss(&self) -> f32 {
        let cont_o = self.container_collisions.iter().map(|e| e.loss).sum::<f32>();

        let pair_o = self.pair_collisions.data.iter()
            .map(|e| e.loss)
            .sum::<f32>();

        cont_o + pair_o
    }

    pub fn get_total_weighted_loss(&self) -> f32 {
        let cont_w_o = self.container_collisions.iter()
            .map(|e| e.weighted_loss())
            .sum::<f32>();

        let pair_w_o = self.pair_collisions.data.iter()
            .map(|e| e.weighted_loss())
            .sum::<f32>();

        cont_w_o + pair_w_o
    }
}

#[derive(Debug, Clone, Copy)]
pub struct CTEntry {
    pub loss: f32,
    pub weight: f32,
}

impl CTEntry {
    pub fn weighted_loss(&self) -> f32 {
        self.weight * self.loss
    }
}
