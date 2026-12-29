use crate::eval::sep_evaluator::SeparationEvaluator;
use crate::quantify::tracker::CollisionTracker;
use crate::sample::search;
use crate::sample::search::SampleConfig;
use crate::util::assertions::tracker_matches_layout;
use crate::FMT;
use itertools::Itertools;
use jagua_rs::entities::PItemKey;
use jagua_rs::geometry::DTransformation;
use jagua_rs::probs::spp::entities::{SPPlacement, SPProblem, SPSolution};
use log::debug;
use rand::prelude::SliceRandom;
use std::iter::Sum;
use std::ops::AddAssign;
use rand::rngs::Xoshiro256PlusPlus;
use tap::Tap;

pub struct SeparatorWorker {
    pub prob: SPProblem,
    pub ct: CollisionTracker,
    pub rng: Xoshiro256PlusPlus,
    pub sample_config: SampleConfig,
    /// pieces that never move
    pub frozen: Vec<PItemKey>,
}

impl SeparatorWorker {
    pub fn load(&mut self, sol: &SPSolution, ct: &CollisionTracker) {
        // restores the state of the worker to the given solution and accompanying tracker
        debug_assert!(sol.strip_width() == self.prob.strip_width());
        self.prob.restore(sol);
        self.ct = ct.clone();
    }

    /// Algorithm 5 from https://doi.org/10.48550/arXiv.2509.13329
    pub fn move_items(&mut self) -> SepStats {
        // Collect all colliding items in a random order
        let candidates = self.prob.layout().placed_items().keys()
            .filter(|pk| self.ct.get_loss(*pk) > 0.0 && !self.frozen.contains(pk))
            .collect_vec()
            .tap_mut(|v| v.shuffle(&mut self.rng));

        let mut total_moves = 0;
        let mut total_evals = 0;

        // Give each colliding item the opportunity to move to a better (eval) position
        for &pk in candidates.iter() {
            if !self.prob.layout().placed_items().contains_key(pk) { continue; } // already moved together with its symmetric partner
            // First check if the item is still colliding
            if self.ct.get_loss(pk) > 0.0 {
                let item = self.prob.layout().placed_items()[pk].item();

                #[cfg(feature = "simd")]
                if crate::eval::fast::CHECK.load(std::sync::atomic::Ordering::Relaxed) { crate::eval::fast::check(self.prob.layout(), item, pk, &self.ct, &mut self.rng); }
                // Create an 'evaluator' to perform collision detection and collision quantification of the samples during the search

                // Perform the search for a better position for the item
                let (best_sample, n_evals) = search::search_item(self.prob.layout(), item, pk, &self.ct, self.sample_config, &mut self.rng);

                let (new_dt, _eval) = best_sample.expect("search_placement should always return a sample");

                // Move the item to the new position
                let t = crate::prof::now();
                let q = partner(self.prob.layout(), &self.ct, pk);
                crate::prof::add(10, t);
                let t = crate::prof::now();
                #[cfg(feature = "simd")]
                let skip_losses = crate::sample::opt()
                    && crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed)
                    && _eval == crate::eval::sample_eval::SampleEval::Clear { loss: 0.0 };
                #[cfg(not(feature = "simd"))]
                let skip_losses = false;
                let new_pk = if skip_losses {
                    self.move_item_clear(pk, new_dt)
                } else {
                    self.move_item(pk, new_dt)
                };
                if let Some(q) = q {
                    let dt = self.prob.layout().placed_items()[new_pk].d_transf();
                    let im = match self.ct.period {
                        Some(p) => p.image(dt),
                        None => flat_image(self.prob.layout(), dt),
                    };
                    self.move_item(q, im);
                }
                crate::prof::add(6, t);
                total_moves += 1;
                total_evals += n_evals;
            }
        }
        SepStats { total_moves, total_evals }
    }

    pub fn move_item(&mut self, pk: PItemKey, d_transf: DTransformation) -> PItemKey {
        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        let (old_l, old_w_l) = (self.ct.get_loss(pk), self.ct.get_weighted_loss(pk));

        debug_assert!(old_l > 0.0, "Item with key {:?} should be colliding, but has no loss: {}", pk, FMT().fmt2(old_l));
        debug_assert!(old_w_l > 0.0, "Item with key {:?} should be colliding, but has no weighted loss: {}", pk, FMT().fmt2(old_w_l));

        // First removing the item and subsequently place it in its new position
        let old_placement = self.prob.remove_item(pk);
        let d_transf = match self.ct.period { Some(p) => p.wrap(d_transf), None => d_transf };
        let new_placement = SPPlacement { d_transf, item_idx: old_placement.item_idx };
        let new_pk = self.prob.place_item(new_placement);

        // Update the collision tracker to reflect the changes
        self.ct.register_item_move(self.prob.layout(), pk, new_pk);

        let (new_l, new_w_l) = (self.ct.get_loss(new_pk), self.ct.get_weighted_loss(new_pk));

        debug!("Moved {:?} (l: {}, wl: {}) to {:?} (l+1: {}, wl+1: {})", old_placement, FMT().fmt2(old_l), FMT().fmt2(old_w_l), new_placement, FMT().fmt2(new_l), FMT().fmt2(new_w_l));
        debug_assert!(new_w_l <= old_w_l * 1.001, "weighted loss should never increase: {} > {}", FMT().fmt2(old_w_l), FMT().fmt2(new_w_l));
        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        new_pk
    }

    pub fn move_item_clear(&mut self, pk: PItemKey, d_transf: DTransformation) -> PItemKey {
        let old_placement = self.prob.remove_item(pk);
        let d_transf = match self.ct.period { Some(p) => p.wrap(d_transf), None => d_transf };
        let new_placement = SPPlacement { d_transf, item_idx: old_placement.item_idx };
        let new_pk = self.prob.place_item(new_placement);
        self.ct.register_item_move_clear(pk, new_pk);
        new_pk
    }
}

pub struct SepStats {
    pub total_moves: usize,
    pub total_evals: usize,
}

impl Sum for SepStats {
    fn sum<I: Iterator<Item=SepStats>>(iter: I) -> Self {
        let mut total_moves = 0;
        let mut total_evals = 0;

        for report in iter {
            total_moves += report.total_moves;
            total_evals += report.total_evals;
        }

        SepStats { total_moves, total_evals }
    }
}

impl AddAssign for SepStats {
    fn add_assign(&mut self, other: Self) {
        self.total_moves += other.total_moves;
        self.total_evals += other.total_evals;
    }
}

thread_local! {
    /// true while this thread keeps a (non-repeating) strip 180-degree symmetric about its centre
    pub static FLAT_SYM: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
    /// item type -> type of its 180-degree image; differs only when each direction is a type of its own (one direction per set)
    pub static FLAT_PAIR: std::cell::RefCell<Vec<usize>> = const { std::cell::RefCell::new(Vec::new()) };
}

pub fn pair_of(idx: usize) -> usize { FLAT_PAIR.with(|p| p.borrow().get(idx).copied().unwrap_or(idx)) }

/// Image of a pose under the 180-degree rotation about the centre of a rectangle `b`.
#[inline(always)]
pub fn flat_image_rect(b: jagua_rs::geometry::primitives::Rect, dt: DTransformation) -> DTransformation {
    let (x, y) = dt.translation();
    let r = if dt.rotation().cos() > 0.0 { std::f32::consts::PI } else { 0.0 };
    DTransformation::new(r, (b.x_min + b.x_max - x, b.y_min + b.y_max - y))
}

/// Image of a pose under the 180-degree rotation about the centre of the strip
pub fn flat_image(l: &jagua_rs::entities::Layout, dt: DTransformation) -> DTransformation {
    flat_image_rect(l.container().outer_cd().bbox(), dt)
}

/// How far apart two poses at 0 or 180 degrees are (mm)
pub fn flat_dist(a: DTransformation, b: DTransformation) -> f32 {
    let ((ax, ay), (bx, by)) = (a.translation(), b.translation());
    (ax - bx).abs() + (ay - by).abs() + if a.rotation().cos() * b.rotation().cos() < 0.0 { 1e6 } else { 0.0 }
}

/// The item that sits on the 180-degree image of `pk` (same piece type, closest pose); None when no symmetry is kept
pub fn partner(l: &jagua_rs::entities::Layout, ct: &CollisionTracker, pk: PItemKey) -> Option<PItemKey> {
    if ct.period.is_none() {
        if !FLAT_SYM.get() { return None; }
        let me = &l.placed_items()[pk];
        let im = flat_image(l, me.d_transf());
        let want = pair_of(me.item().idx());
        return l.placed_items().iter().filter(|(k, o)| *k != pk && o.item().idx() == want)
            .map(|(k, o)| (flat_dist(im, o.d_transf()), k)).min_by(|a, b| a.0.total_cmp(&b.0)).filter(|x| x.0 < 0.5).map(|x| x.1);
    }
    let p = ct.period.filter(|p| p.sym_h > 0.0)?;
    let me = &l.placed_items()[pk];
    let im = p.image(me.d_transf());
    l.placed_items().iter().filter(|(k, o)| *k != pk && o.item().idx() == me.item().idx())
        .map(|(k, o)| (p.pose_dist(im, o.d_transf()), k)).min_by(|a, b| a.0.total_cmp(&b.0)).filter(|x| x.0 < 0.5).map(|x| x.1)
}
