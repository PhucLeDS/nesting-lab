use crate::optimizer::worker::{SepStats, SeparatorWorker};
use crate::optimizer::Terminator;
use crate::quantify::tracker::{CTSnapshot, CollisionTracker, Period};
use crate::sample::search::SampleConfig;
use crate::util::assertions::tracker_matches_layout;
use crate::util::listener::{ReportType, SeparationProgress, SeparationResult, SolutionListener};
use crate::FMT;
use itertools::Itertools;
use jagua_rs::entities::PItemKey;
use jagua_rs::geometry::DTransformation;
use jagua_rs::probs::spp::entities::{SPPlacement, SPProblem, SPSolution};
use jagua_rs::Instant;
use log::{debug, error, log, Level};
use ordered_float::OrderedFloat;
use rand::{Rng, RngExt, SeedableRng};
use rand::rngs::Xoshiro256PlusPlus;
use rayon::iter::IntoParallelRefMutIterator;
use rayon::iter::ParallelIterator;
use rayon::ThreadPool;

#[derive(Debug, Clone, Copy)]
pub struct SeparatorConfig {
    pub iter_no_imprv_limit: usize,
    pub strike_limit: usize,
    pub n_workers: usize,
    pub log_level: Level,
    pub sample_config: SampleConfig,
}

pub struct Separator {
    pub rng: Xoshiro256PlusPlus,
    pub prob: SPProblem,
    pub ct: CollisionTracker,
    pub total_evals: usize,
    pub workers: Vec<SeparatorWorker>,
    pub config: SeparatorConfig,
    pub thread_pool: Option<ThreadPool>,
    /// pieces that never move; the keys stay valid as long as the strip width is not changed
    pub frozen: Vec<PItemKey>,
}

impl Separator {
    pub fn new(prob: SPProblem, rng: Xoshiro256PlusPlus, config: SeparatorConfig) -> Self {
        Self::new_periodic(prob, rng, config, None)
    }

    pub fn new_periodic(prob: SPProblem, mut rng: Xoshiro256PlusPlus, config: SeparatorConfig, period: Option<Period>) -> Self {
        let ct = CollisionTracker::new_periodic(prob.layout(), period);
        #[cfg(feature = "simd")]
        let fast_single = crate::sample::opt() && config.n_workers == 1 && crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed);
        #[cfg(not(feature = "simd"))]
        let fast_single = false;
        let workers = if fast_single {
            // move_items_multi swaps `self.prob` and `self.ct` directly into `workers[0]`,
            // so the placeholder worker never needs a full copy of the populated layout/CDE.
            let dummy_prob = SPProblem::new(prob.instance().clone()).unwrap_or_else(|_| prob.clone());
            let dummy_ct = CollisionTracker::empty(period);
            vec![SeparatorWorker {
                prob: dummy_prob,
                ct: dummy_ct,
                rng: Xoshiro256PlusPlus::seed_from_u64(rng.random()),
                sample_config: config.sample_config,
                frozen: vec![],
            }]
        } else {
            (0..config.n_workers).map(|_|
                SeparatorWorker {
                    prob: prob.clone(),
                    ct: ct.clone(),
                    rng: Xoshiro256PlusPlus::seed_from_u64(rng.random()),
                    sample_config: config.sample_config,
                    frozen: vec![],
                }).collect()
        };

        let pool = if cfg!(target_arch = "wasm32") || config.n_workers == 1 {
            // On wasm32, only the global thread pool is available
            None
        } else {
            // Create a local thread pool to keep using the same threads for the same optimization (helps the OS scheduler)
            Some(rayon::ThreadPoolBuilder::new().num_threads(config.n_workers).build().unwrap())
        };

        Self {
            prob,
            rng,
            ct,
            total_evals: 0,
            workers,
            config,
            thread_pool: pool,
            frozen: vec![],
        }
    }

    pub fn freeze(&mut self, keys: Vec<PItemKey>) {
        for w in self.workers.iter_mut() { w.frozen = keys.clone(); }
        self.exempt(&keys);
        self.frozen = keys;
    }

    fn exempt(&mut self, keys: &[PItemKey]) {
        for k in keys { let i = self.ct.pk_idx_map[*k]; self.ct.container_collisions[i].loss = 0.0; }
        self.ct.exempt = keys.to_vec();
    }

    /// Algorithm 9 from https://doi.org/10.48550/arXiv.2509.13329
    pub fn separate(&mut self, term: &impl Terminator, sol_listener: &mut impl SolutionListener) -> (SPSolution, CTSnapshot) {
        #[cfg(feature = "simd")]
        if let Some(res) = self.separate_flat_nfp(term, sol_listener) {
            return res;
        }
        let t_tot = crate::prof::now();
        let mut min_loss_sol = (self.prob.save(), self.ct.save());
        let mut min_loss = self.ct.get_total_loss();
        let strip_width = self.prob.strip_width();
        let density = self.prob.density() * 100.0;
        let progress = |iteration, min_loss| SeparationProgress { strip_width, density, iteration, min_loss };
        sol_listener.report_separation_progress(progress(0, min_loss));
        log!(self.config.log_level,"[SEP] separating at width: {:.3} and loss: {} ", self.prob.strip_width(), FMT().fmt2(min_loss));

        let mut n_strikes = 0;
        let mut n_iter = 0;
        let mut sep_stats = SepStats { total_moves: 0, total_evals: 0 };
        let start = Instant::now();

        // As long as the strike limit is not reached, and the solution is not yet separated.
        'outer: while n_strikes < self.config.strike_limit && !term.kill() {
            let mut n_iter_no_improvement = 0;

            let initial_strike_loss = self.ct.get_total_loss();
            debug!("[SEP] [s:{n_strikes},i:{n_iter}]     init_l: {}",FMT().fmt2(initial_strike_loss));

            while n_iter_no_improvement < self.config.iter_no_imprv_limit && !term.kill() {
                let (loss_before, w_loss_before) = (self.ct.get_total_loss(), self.ct.get_total_weighted_loss(),);
                sep_stats += self.move_items_multi();
                let (loss, w_loss) = (self.ct.get_total_loss(), self.ct.get_total_weighted_loss(),);

                debug!("[SEP] [s:{n_strikes},i:{n_iter}] ( ) l: {} -> {}, wl: {} -> {}, (min l: {})", FMT().fmt2(loss_before), FMT().fmt2(loss), FMT().fmt2(w_loss_before), FMT().fmt2(w_loss), FMT().fmt2(min_loss));
                debug_assert!(w_loss <= w_loss_before * 1.001, "weighted loss should not increase: {} -> {}", FMT().fmt2(w_loss), FMT().fmt2(w_loss_before));

                if loss == 0.0 {
                    //All collisions are resolved
                    log!(self.config.log_level,"[SEP] [s:{n_strikes},i:{n_iter}] (S)  min_l: {}",FMT().fmt2(loss));
                    min_loss_sol = (self.prob.save(), self.ct.save());
                    sol_listener.report_separation_progress(progress(n_iter + 1, loss));
                    break 'outer;
                } else if loss < min_loss {
                    //Not all collisions are resolved, but we found a new 'best' solution
                    log!(self.config.log_level,"[SEP] [s:{n_strikes},i:{n_iter}] (*) min_l: {}",FMT().fmt2(loss));
                    sol_listener.report(ReportType::ExplImproving, &self.prob.save());
                    if loss < min_loss * 0.98 {
                        //Reset the `iter_no_improvement` counter if the best solution is a substantial improvement
                        n_iter_no_improvement = 0;
                    }
                    min_loss_sol = (self.prob.save(), self.ct.save());
                    min_loss = loss;
                } else {
                    // No improvement this iteration
                    n_iter_no_improvement += 1;
                }

                sol_listener.report_separation_progress(progress(n_iter + 1, min_loss));
                // Update the GLS weights
                let t = crate::prof::now();
                self.ct.update_weights();
                crate::prof::add(9, t);
                n_iter += 1;
            }

            if initial_strike_loss * 0.98 <= min_loss {
                // No substantial improvement during this attempt, add a strike
                n_strikes += 1;
            } else {
                // Substantial improvement, reset strike counter
                n_strikes = 0;
            }
            self.rollback(&min_loss_sol.0, Some(&min_loss_sol.1));
        }
        crate::prof::add(0, t_tot);
        let secs = start.elapsed().as_secs_f32();
        self.total_evals += sep_stats.total_evals;
        log!(self.config.log_level, "[SEP] finished, evals/s: {} K, evals/move: {}, moves/s: {}, iter/s: {}, #workers: {}, total {:.3}s",
            (sep_stats.total_evals as f32/ (1000.0 * secs)) as usize,
            FMT().fmt2(sep_stats.total_evals as f32 / sep_stats.total_moves as f32),
            FMT().fmt2(sep_stats.total_moves as f32 / secs),
            FMT().fmt2(n_iter as f32 / secs),
            self.workers.len(),
            FMT().fmt2(secs),
        );
        sol_listener.report_separation_result(SeparationResult {
            success: self.ct.get_total_loss() == 0.0,
            elapsed_seconds: secs,
            total_evals: sep_stats.total_evals,
            total_moves: sep_stats.total_moves,
            iterations: n_iter,
        });

        // Return the best solution found: a feasible one if separation was successful, otherwise the 'least' infeasible one
        (min_loss_sol.0, min_loss_sol.1)
    }

    /// Zero-CDE flat-array separation loop for 1-worker NFP45 non-periodic strip packing:
    /// keeps all item poses in flat L1-cache arrays (`ty, rot, pos, bb`) throughout all strikes &
    /// iterations — completely eliminating Jagua quadtree CDE updates, SPolygon allocations,
    /// SlotMap churn, and CDE snapshots from the hot loop — and syncs back to `self.prob` ONCE on exit!
    #[cfg(feature = "simd")]
    fn separate_flat_nfp(
        &mut self,
        term: &impl Terminator,
        sol_listener: &mut impl SolutionListener,
    ) -> Option<(SPSolution, CTSnapshot)> {
        use crate::eval::nfp45::{angle_idx8, flat_losses, with_active_tab, Nfp45Evaluator};
        use crate::eval::sample_eval::SampleEval;
        use crate::optimizer::worker::{flat_dist, flat_image_rect, pair_of, FLAT_SYM};
        use crate::sample::search::{search_placement_ref, SampleConfig};
        use jagua_rs::entities::Item;
        use jagua_rs::geometry::geo_enums::RotationRange;
        use jagua_rs::geometry::primitives::Rect;
        use rand::prelude::SliceRandom;
        use std::sync::Arc;

        if self.workers.len() != 1
            || self.ct.period.is_some()
            || !crate::sample::opt()
            || !crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed)
            || crate::eval::fast::CHECK.load(std::sync::atomic::Ordering::Relaxed)
        {
            return None;
        }

        let n = self.ct.size;
        if n == 0 || n != self.prob.layout().placed_items().len() {
            return None;
        }

        let cont = self.prob.layout().container().outer_cd().bbox();
        let strip_width = self.prob.strip_width();
        let density = self.prob.density() * 100.0;
        let flat_sym = FLAT_SYM.get();

        // Populate dense `0..n` state aligned 1-to-1 with `self.ct.pk_idx_map[pk]`.
        let mut pks = vec![PItemKey::default(); n];
        let mut items: Vec<Option<Arc<Item>>> = vec![None; n];
        let mut ty = vec![0usize; n];
        let mut orig_dt = vec![DTransformation::empty(); n];
        let mut dt = vec![DTransformation::empty(); n];
        let mut rot = vec![0usize; n];
        let mut pos = vec![(0.0f32, 0.0f32); n];
        let mut bb = vec![[0.0f32; 4]; n];
        let mut frozen = vec![false; n];
        let mut exempt = vec![false; n];

        let run_result: Option<(Vec<DTransformation>, Vec<f32>, Vec<f32>, usize, usize, usize, f32)> =
            with_active_tab(|tab| {
                for (pk, pi) in self.prob.layout().placed_items() {
                    let idx = *self.ct.pk_idx_map.get(pk)?;
                    let t_idx = pi.item().idx();
                    if t_idx >= tab.n {
                        return None;
                    }
                    match pi.item().allowed_orientations().rotations() {
                        RotationRange::Discrete(angs)
                            if !angs.is_empty() && angs.iter().all(|&a| angle_idx8(a).is_some()) => {}
                        _ => return None,
                    }
                    let d = pi.d_transf();
                    let r = angle_idx8(d.rotation())?;
                    let p = d.translation();
                    pks[idx] = pk;
                    items[idx] = Some(pi.item().clone());
                    ty[idx] = t_idx;
                    orig_dt[idx] = d;
                    dt[idx] = d;
                    rot[idx] = r;
                    pos[idx] = p;
                    bb[idx] = tab.item_bb(t_idx, r, p);
                    frozen[idx] = self.frozen.contains(&pk);
                    exempt[idx] = self.ct.exempt.contains(&pk);
                }
                let items: Vec<Arc<Item>> = items.into_iter().map(|x| x.unwrap()).collect();

                let t_tot = crate::prof::now();
                let start = Instant::now();
                let mut min_dt = dt.clone();
                let mut min_pair_loss: Vec<f32> = self.ct.pair_collisions.data.iter().map(|e| e.loss).collect();
                let mut min_cont_loss: Vec<f32> = self.ct.container_collisions.iter().map(|e| e.loss).collect();
                let mut min_loss = self.ct.get_total_loss();

                let progress = |iteration, ml| SeparationProgress { strip_width, density, iteration, min_loss: ml };
                sol_listener.report_separation_progress(progress(0, min_loss));

                let mut n_strikes = 0usize;
                let mut n_iter = 0usize;
                let mut total_moves = 0usize;
                let mut total_evals = 0usize;
                let mut candidates: Vec<usize> = Vec::with_capacity(n);
                let mut moved = vec![false; n];
                let base_sc = self.config.sample_config;
                let quick_on = crate::sample::quick();
                let w_rng = &mut self.workers[0].rng;

                'outer: while n_strikes < self.config.strike_limit && !term.kill() {
                    let mut n_iter_no_improvement = 0usize;
                    let initial_strike_loss = self.ct.get_total_loss();

                    while n_iter_no_improvement < self.config.iter_no_imprv_limit && !term.kill() {
                        // Algorithm 5 (in-place flat move_items)
                        candidates.clear();
                        for i in 0..n {
                            if frozen[i] {
                                continue;
                            }
                            let mut li = self.ct.container_collisions[i].loss;
                            if li == 0.0 {
                                for j in 0..n {
                                    li += self.ct.pair_collisions[(i, j)].loss;
                                    if li > 0.0 {
                                        break;
                                    }
                                }
                            }
                            if li > 0.0 {
                                candidates.push(i);
                            }
                        }
                        candidates.shuffle(w_rng);
                        moved.fill(false);

                        for &i in &candidates {
                            if moved[i] {
                                continue;
                            }
                            // Re-check if item `i` is still colliding after earlier moves in this pass
                            let mut still_colliding = self.ct.container_collisions[i].loss > 0.0;
                            if !still_colliding {
                                for j in 0..n {
                                    if self.ct.pair_collisions[(i, j)].loss > 0.0 {
                                        still_colliding = true;
                                        break;
                                    }
                                }
                            }
                            if !still_colliding {
                                continue;
                            }

                            let sc = if quick_on && base_sc.n_container_samples < 100 && w_rng.random_bool(0.8) {
                                SampleConfig { n_container_samples: 10, n_focussed_samples: 10, n_coord_descents: 1 }
                            } else {
                                base_sc
                            };

                            let ev = Nfp45Evaluator::new_flat(tab, cont, i, &ty, &rot, &pos, &bb, &self.ct);
                            let cur_rect = Rect { x_min: bb[i][0], y_min: bb[i][1], x_max: bb[i][2], y_max: bb[i][3] };
                            let (best_sample, n_evals) =
                                search_placement_ref(cont, &items[i], Some((dt[i], cur_rect)), ev, sc, w_rng);
                            let (new_dt, eval) = best_sample.expect("search_placement should always return a sample");

                            // Find symmetric partner BEFORE updating pose of `i`
                            let t_p = crate::prof::now();
                            let partner_idx = if flat_sym {
                                let im = flat_image_rect(cont, dt[i]);
                                let want = pair_of(ty[i]);
                                let mut best_q: Option<(f32, usize)> = None;
                                for j in 0..n {
                                    if j != i && !frozen[j] && ty[j] == want {
                                        let d = flat_dist(im, dt[j]);
                                        if d < 0.5 && best_q.is_none_or(|(bd, _)| d < bd) {
                                            best_q = Some((d, j));
                                        }
                                    }
                                }
                                best_q.map(|(_, j)| j)
                            } else {
                                None
                            };
                            crate::prof::add(10, t_p);

                            let t_m = crate::prof::now();
                            // Apply flat move for `i` (ZERO Jagua CDE update, ZERO SPolygon alloc!)
                            let new_r = angle_idx8(new_dt.rotation()).unwrap_or(rot[i]);
                            let new_p = new_dt.translation();
                            dt[i] = new_dt;
                            rot[i] = new_r;
                            pos[i] = new_p;
                            bb[i] = tab.item_bb(ty[i], new_r, new_p);
                            moved[i] = true;

                            if eval == (SampleEval::Clear { loss: 0.0 }) {
                                self.ct.container_collisions[i].loss = 0.0;
                                for j in 0..n {
                                    self.ct.pair_collisions[(i, j)].loss = 0.0;
                                }
                            } else {
                                flat_losses(tab, cont, i, &ty, &rot, &pos, &bb, exempt[i], &mut self.ct);
                            }

                            if let Some(q) = partner_idx {
                                let im_dt = flat_image_rect(cont, new_dt);
                                let q_r = angle_idx8(im_dt.rotation()).unwrap_or(rot[q]);
                                let q_p = im_dt.translation();
                                dt[q] = im_dt;
                                rot[q] = q_r;
                                pos[q] = q_p;
                                bb[q] = tab.item_bb(ty[q], q_r, q_p);
                                moved[q] = true;
                                flat_losses(tab, cont, q, &ty, &rot, &pos, &bb, exempt[q], &mut self.ct);
                            }
                            crate::prof::add(6, t_m);

                            total_moves += 1;
                            total_evals += n_evals;
                        }

                        let loss = self.ct.get_total_loss();
                        if loss == 0.0 {
                            min_dt.copy_from_slice(&dt);
                            for (dst, src) in min_pair_loss.iter_mut().zip(self.ct.pair_collisions.data.iter()) {
                                *dst = src.loss;
                            }
                            for (dst, src) in min_cont_loss.iter_mut().zip(self.ct.container_collisions.iter()) {
                                *dst = src.loss;
                            }
                            sol_listener.report_separation_progress(progress(n_iter + 1, 0.0));
                            break 'outer;
                        } else if loss < min_loss {
                            if loss < min_loss * 0.98 {
                                n_iter_no_improvement = 0;
                            }
                            min_dt.copy_from_slice(&dt);
                            for (dst, src) in min_pair_loss.iter_mut().zip(self.ct.pair_collisions.data.iter()) {
                                *dst = src.loss;
                            }
                            for (dst, src) in min_cont_loss.iter_mut().zip(self.ct.container_collisions.iter()) {
                                *dst = src.loss;
                            }
                            min_loss = loss;
                        } else {
                            n_iter_no_improvement += 1;
                        }

                        sol_listener.report_separation_progress(progress(n_iter + 1, min_loss));
                        let t_w = crate::prof::now();
                        self.ct.update_weights();
                        crate::prof::add(9, t_w);
                        n_iter += 1;
                    }

                    if initial_strike_loss * 0.98 <= min_loss {
                        n_strikes += 1;
                    } else {
                        n_strikes = 0;
                    }

                    // Zero-CDE flat rollback to `min_dt` (keeping GLS weights!)
                    dt.copy_from_slice(&min_dt);
                    for i in 0..n {
                        let r = angle_idx8(dt[i].rotation()).unwrap_or(rot[i]);
                        let p = dt[i].translation();
                        rot[i] = r;
                        pos[i] = p;
                        bb[i] = tab.item_bb(ty[i], r, p);
                    }
                    for (dst, &src) in self.ct.pair_collisions.data.iter_mut().zip(min_pair_loss.iter()) {
                        dst.loss = src;
                    }
                    for (dst, &src) in self.ct.container_collisions.iter_mut().zip(min_cont_loss.iter()) {
                        dst.loss = src;
                    }
                }

                crate::prof::add(0, t_tot);
                Some((min_dt, min_pair_loss, min_cont_loss, total_moves, total_evals, n_iter, start.elapsed().as_secs_f32()))
            })
            .flatten();

        let (min_dt, min_pair_loss, min_cont_loss, total_moves, total_evals, n_iter, secs) = run_result?;

        // Sync ONLY moved items back into `self.prob` ONCE at the end of `separate()`!
        // Frozen items never changed pose, so `self.frozen` keys remain 100% valid.
        for i in 0..n {
            if min_dt[i] != orig_dt[i] {
                let old_pk = pks[i];
                let old_pl = self.prob.remove_item(old_pk);
                let new_pk = self.prob.place_item(SPPlacement {
                    item_idx: old_pl.item_idx,
                    d_transf: min_dt[i],
                });
                self.ct.pk_idx_map.remove(old_pk);
                self.ct.pk_idx_map.insert(new_pk, i);
                if let Some(ex) = self.ct.exempt.iter_mut().find(|k| **k == old_pk) {
                    *ex = new_pk;
                }
            }
        }
        for (dst, &src) in self.ct.pair_collisions.data.iter_mut().zip(min_pair_loss.iter()) {
            dst.loss = src;
        }
        for (dst, &src) in self.ct.container_collisions.iter_mut().zip(min_cont_loss.iter()) {
            dst.loss = src;
        }
        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        self.total_evals += total_evals;
        sol_listener.report_separation_result(SeparationResult {
            success: self.ct.get_total_loss() == 0.0,
            elapsed_seconds: secs,
            total_evals,
            total_moves,
            iterations: n_iter,
        });

        Some((self.prob.save(), self.ct.save()))
    }

    /// Algorithm 10 from https://doi.org/10.48550/arXiv.2509.13329
    fn move_items_multi(&mut self) -> SepStats {
        #[cfg(feature = "simd")]
        if self.workers.len() == 1 && crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed) { // work in place: no copies
            let w = &mut self.workers[0];
            std::mem::swap(&mut self.prob, &mut w.prob); std::mem::swap(&mut self.ct, &mut w.ct);
            let st = w.move_items();
            std::mem::swap(&mut self.prob, &mut w.prob); std::mem::swap(&mut self.ct, &mut w.ct);
            return st;
        }
        let t = crate::prof::now();
        let master_sol = self.prob.save();

        // Define the parallel execution closure
        if self.workers.len() == 1 {
            let w = &mut self.workers[0];
            w.load(&master_sol, &self.ct);
            crate::prof::add(7, t);
            let st = w.move_items();
            let t = crate::prof::now();
            self.prob.restore(&w.prob.save());
            self.ct = w.ct.clone();
            crate::prof::add(7, t);
            return st;
        }
        let mut separate_multi = || -> SepStats {
            self.workers.par_iter_mut().map(|worker| {
                // Sync the workers with the master
                worker.load(&master_sol, &self.ct);
                // Let all of them run `move_items` with unique random orderings in which the items are moved
                worker.move_items()
            }).sum()
        };

        // Execute the parallel separation either using the local thread pool or the global one
        let sep_report = match self.thread_pool.as_mut() {
            Some(pool) => pool.install(&mut separate_multi),
            None => separate_multi(),
        };

        debug!("[MOD] optimizers w_o's: {:?}",self.workers.iter().map(|opt| opt.ct.get_total_weighted_loss()).collect_vec());

        // Check what run yielded the best solution (lowest collision quantification)
        let (best_sol, best_ct) = self.workers.iter_mut()
            .min_by_key(|opt| OrderedFloat(opt.ct.get_total_weighted_loss()))
            .map(|opt| (opt.prob.save(), &opt.ct))
            .unwrap();

        // Load this 'best' solution into the master, effectively throwing away all other work.
        self.prob.restore(&best_sol);
        self.ct = best_ct.clone();

        sep_report
    }

    pub fn rollback(&mut self, sol: &SPSolution, ots: Option<&CTSnapshot>) {
        debug_assert!(sol.strip_width() == self.prob.strip_width());
        self.prob.restore(sol);

        match ots {
            Some(ots) => {
                //if a snapshot of the tracker was provided, restore it
                self.ct.restore_but_keep_weights(ots, self.prob.layout());
            }
            None => {
                //otherwise, rebuild it
                self.ct = CollisionTracker::new_periodic(self.prob.layout(), self.ct.period);
                let f = self.frozen.clone(); self.exempt(&f);
            }
        }
    }

    /// Moves an item and, in a symmetric block, its 180-degree partner with it
    pub fn move_pair(&mut self, pk: PItemKey, d_transf: DTransformation) -> PItemKey {
        let partner = crate::optimizer::worker::partner(self.prob.layout(), &self.ct, pk);
        let new_pk = self.move_item(pk, d_transf);
        if let Some(q) = partner { let im = self.ct.period.unwrap().image(self.prob.layout().placed_items()[new_pk].d_transf()); self.move_item(q, im); }
        new_pk
    }

    pub fn move_item(&mut self, pk: PItemKey, d_transf: DTransformation) -> PItemKey {
        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        let item_idx = self.prob.layout().placed_items()[pk].item().idx();

        let old_loss = self.ct.get_loss(pk);
        let old_weighted_loss = self.ct.get_weighted_loss(pk);

        let d_transf = match self.ct.period { Some(p) => p.wrap(d_transf), None => d_transf };
        //Remove the item from the problem
        self.prob.remove_item(pk);

        //Place the item again but with a new transformation
        let new_pk = self.prob.place_item(SPPlacement{d_transf,item_idx});

        self.ct.register_item_move(self.prob.layout(), pk, new_pk);

        let new_loss = self.ct.get_loss(new_pk);
        let new_weighted_loss = self.ct.get_weighted_loss(new_pk);

        debug!("[MV] moved item {} from from l: {}, wl: {} to l+1: {}, wl+1: {}"
            ,item_idx,FMT().fmt2(old_loss),FMT().fmt2(old_weighted_loss),FMT().fmt2(new_loss),FMT().fmt2(new_weighted_loss));

        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        new_pk
    }

    /// Periodic counterpart of `change_strip_width`: changes the period.
    pub fn change_period(&mut self, new_w: f32, split_u: f32) -> anyhow::Result<()> {
        let t = crate::prof::now();
        let old = self.ct.period.expect("not periodic");
        let new = Period::new(new_w, old.d).with_sym(old.sym_h);
        let delta = new.w - old.w;
        let all = self.prob.layout().placed_items().iter().map(|(k, pi)| (k, pi.d_transf())).collect_vec();
        self.prob.change_strip_width(new.container_width())?;
        for (pk, dt) in all {
            let (x, y) = dt.translation();
            let u = x - old.m;
            let u = if old.sym_h > 0.0 { // two mirrored cuts keep the 180-degree symmetry
                let s = split_u.min(old.w - split_u);
                if u > old.w - s { u + delta } else if u > s { u + delta / 2.0 } else { u }
            } else if u > split_u { u + delta } else { u };
            let pl = self.prob.remove_item(pk);
            self.prob.place_item(SPPlacement { item_idx: pl.item_idx, d_transf: new.wrap(DTransformation::new(dt.rotation(), (new.m + u, y))) });
        }
        self.reset(Some(new));
        crate::prof::add(8, t);
        Ok(())
    }

    /// Rebuilds tracker and workers after external changes to `self.prob`.
    pub fn reset(&mut self, period: Option<Period>) {
        self.ct = CollisionTracker::new_periodic(self.prob.layout(), period);
        #[cfg(feature = "simd")]
        if crate::sample::opt() && self.workers.len() == 1 && crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed) {
            self.workers[0].rng = Xoshiro256PlusPlus::seed_from_u64(self.rng.random());
            self.workers[0].sample_config = self.config.sample_config;
            self.workers[0].frozen.clear();
            return;
        }
        for opt in self.workers.iter_mut() {
            *opt = SeparatorWorker {
                prob: self.prob.clone(),
                ct: self.ct.clone(),
                rng: Xoshiro256PlusPlus::seed_from_u64(self.rng.random()),
                sample_config: self.config.sample_config,
                frozen: vec![],
            };
        }
    }

    pub fn change_strip_width(&mut self, new_width: f32, split_position: Option<f32>) -> anyhow::Result<()> {
        //if no split position is provided, use the center of the strip
        let split_position = split_position.unwrap_or(self.prob.strip_width() / 2.0);
        let delta = new_width - self.prob.strip_width();

        //shift all unlocked items right of the split position
        let items_to_shift = self.prob.layout().placed_items().iter()
            .filter(|(k, pi)| !self.frozen.contains(k) && pi.shape().centroid().0 > split_position)
            .map(|(k, pi)| (k, pi.d_transf()))
            .collect_vec();

        self.prob.change_strip_width(new_width)
            .inspect_err(|error| error!("[SEP] unexpected resize failure at width {new_width:.3}: {error:#}"))?;

        // The tracker still describes the old container; rebuild it after all shifts.
        for (pik, dtransf) in items_to_shift {
            let existing_transf = dtransf.compose();
            let new_transf = existing_transf.translate((delta, 0.0));
            let placement = self.prob.remove_item(pik);
            self.prob.place_item(SPPlacement {
                item_idx: placement.item_idx,
                d_transf: new_transf.decompose(),
            });
        }

        //rebuild the collision tracker and keep frozen pieces exempt
        self.ct = CollisionTracker::new_periodic(self.prob.layout(), self.ct.period);
        let frozen = self.frozen.clone();
        if !frozen.is_empty() {
            self.exempt(&frozen);
        }

        #[cfg(feature = "simd")]
        let fast_single = crate::sample::opt() && self.workers.len() == 1 && crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed);
        #[cfg(not(feature = "simd"))]
        let fast_single = false;

        if fast_single {
            self.workers[0].rng = Xoshiro256PlusPlus::seed_from_u64(self.rng.random());
            self.workers[0].sample_config = self.config.sample_config;
            self.workers[0].frozen = frozen;
        } else {
            //rebuild the workers
            self.workers.iter_mut().for_each(|opt| {
                *opt = SeparatorWorker {
                    prob: self.prob.clone(),
                    ct: self.ct.clone(),
                    rng: Xoshiro256PlusPlus::seed_from_u64(self.rng.random()),
                    sample_config: self.config.sample_config,
                    frozen: frozen.clone(),
                };
            });
        }
        debug!("[SEP] changed strip width to {:.3}", new_width);
        Ok(())
    }
}
