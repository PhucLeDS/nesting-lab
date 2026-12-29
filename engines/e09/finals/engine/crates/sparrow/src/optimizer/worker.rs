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
    /// KAS D19: only items with centroid x in [lo, hi] may move (the rest are fixed obstacles); `None` = all free
    pub free_x: Option<(f32, f32)>,
    pub voids: Vec<(f32, f32, f32)>,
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
            .filter(|pk| self.ct.get_loss(*pk) > 0.0)
            .filter(|pk| !crate::is_pinned(self.prob.layout().placed_items()[*pk].item().idx()))
            .filter(|pk| self.free_x.is_none_or(|(lo, hi)| { let c = self.prob.layout().placed_items()[*pk].shape().centroid().0; c >= lo && c <= hi }))
            .collect_vec()
            .tap_mut(|v| v.shuffle(&mut self.rng));

        let mut candidates = candidates;
        match crate::config::knobs().order {
            1 => candidates.sort_by_key(|pk| std::cmp::Reverse(ordered_float::OrderedFloat(self.prob.layout().placed_items()[*pk].shape().surrogate().convex_hull_area))),
            2 => candidates.sort_by_key(|pk| ordered_float::OrderedFloat(self.prob.layout().placed_items()[*pk].shape().surrogate().convex_hull_area)),
            _ => {}
        }

        let mut total_moves = 0;
        let mut total_evals = 0;
        if crate::config::knobs().void_frac > 0.0 { self.voids = crate::sample::voidmap::build(self.prob.layout(), 10.0, 12); }

        // Give each colliding item the opportunity to move to a better (eval) position
        for &pk in candidates.iter() {
            // First check if the item is still colliding
            if self.ct.get_loss(pk) > 0.0 {
                let clones = if crate::config::knobs().clone_n > 0 { self.clone_candidates(pk) } else { vec![] };
                let item = self.prob.layout().placed_items()[pk].item();

                // Create an 'evaluator' to perform collision detection and collision quantification of the samples during the search
                let evaluator = SeparationEvaluator::new(self.prob.layout(), item, pk, &self.ct);

                // Perform the search for a better position for the item
                let (best_sample, n_evals) =
                    search::search_placement_ext(self.prob.layout(), item, Some(pk), evaluator, self.sample_config, &mut self.rng, &clones, &self.voids);

                let (new_dt, _eval) = best_sample.expect("search_placement should always return a sample");

                // Move the item to the new position
                self.move_item(pk, new_dt);
                total_moves += 1;
                total_evals += n_evals;
            }
        }
        SepStats { total_moves, total_evals }
    }

    /// V3-D17 M1a: "pose cloning". For an item of type t: take a zero-collision copy d of t, find its nearest
    /// (larger-or-equal) neighbour n, and place the item at the same pose relative to every other copy of n's type.
    fn clone_candidates(&mut self, pk: PItemKey) -> Vec<DTransformation> {
        use rand::seq::IteratorRandom;
        use rand::seq::IndexedRandom;
        let max_n = crate::config::knobs().clone_n;
        let l = self.prob.layout();
        let t = l.placed_items()[pk].item().idx();
        let donors: Vec<PItemKey> = l.placed_items().iter()
            .filter(|(k, pi)| *k != pk && pi.item().idx() == t && self.ct.get_loss(*k) == 0.0)
            .map(|(k, _)| k).collect();
        let mut out: Vec<DTransformation> = vec![];
        let n_donors = donors.len().min(2);
        for &d in donors.choose_multiple(&mut self.rng, n_donors) {
            let pd = &l.placed_items()[d];
            let cd = pd.shape().centroid();
            let hd = pd.shape().surrogate().convex_hull_area;
            let dist = |k: &PItemKey| { let c = l.placed_items()[*k].shape().centroid(); (c.0 - cd.0).powi(2) + (c.1 - cd.1).powi(2) };
            let others = l.placed_items().keys().filter(|k| *k != d && *k != pk);
            let large: Vec<PItemKey> = others.clone().filter(|k| l.placed_items()[*k].shape().surrogate().convex_hull_area >= hd).collect();
            let pool = if large.is_empty() { others.collect_vec() } else { large };
            let Some(&n) = pool.iter().min_by(|a, b| dist(a).partial_cmp(&dist(b)).unwrap()) else { continue };
            let pn = &l.placed_items()[n];
            let tn = pn.item().idx();
            let rel = pd.d_transf().compose().transform(&pn.d_transf().compose().inverse()); // P_n^-1 * P_d
            for (k2, p2) in l.placed_items().iter() {
                if k2 == n || k2 == pk || k2 == d || p2.item().idx() != tn { continue; }
                let cand = rel.clone().transform(&p2.d_transf().compose()).decompose();
                out.push(crate::sample::uniform_sampler::convert_sample_to_closest_feasible(cand, l.placed_items()[pk].item()));
            }
        }
        if out.len() > max_n { out = out.into_iter().choose_multiple(&mut self.rng, max_n); }
        out
    }

    pub fn move_item(&mut self, pk: PItemKey, d_transf: DTransformation) -> PItemKey {
        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        let (old_l, old_w_l) = (self.ct.get_loss(pk), self.ct.get_weighted_loss(pk));

        debug_assert!(old_l > 0.0, "Item with key {:?} should be colliding, but has no loss: {}", pk, FMT().fmt2(old_l));
        debug_assert!(old_w_l > 0.0, "Item with key {:?} should be colliding, but has no weighted loss: {}", pk, FMT().fmt2(old_w_l));

        // First removing the item and subsequently place it in its new position
        let old_placement = self.prob.remove_item(pk);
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
