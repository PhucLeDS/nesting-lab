use crate::optimizer::worker::{SepStats, SeparatorWorker};
use crate::optimizer::Terminator;
use crate::quantify::tracker::{CTSnapshot, CollisionTracker};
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
use std::sync::Arc; // KAS: P5
use std::sync::atomic::{AtomicU64, Ordering}; // KAS: P7
use crate::util::prof::ProfCounters; // KAS: P7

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
    // KAS: P5 -- shareable pool (Arc); None = sequential (n_workers==1) or rayon global pool
    pub thread_pool: Option<Arc<ThreadPool>>,
    // KAS: P7
    pub prof: ProfCounters,
    /// KAS D19: free window (see `SeparatorWorker::free_x`)
    pub free_x: Option<(f32, f32)>,
    /// V3-D33: ns spent scoring candidate split positions
    pub sel_ns: u64,
}

impl Separator {
    pub fn new(prob: SPProblem, rng: Xoshiro256PlusPlus, config: SeparatorConfig) -> Self {
        Self::new_with_pool(prob, rng, config, None)
    }

    /// KAS: P5 -- like `new`, but a (shared) rayon pool may be supplied. With `n_workers == 1` no pool is
    /// created and `move_items_multi` runs sequentially on the calling thread.
    pub fn new_with_pool(prob: SPProblem, mut rng: Xoshiro256PlusPlus, config: SeparatorConfig, shared_pool: Option<Arc<ThreadPool>>) -> Self {
        let ct = CollisionTracker::new(prob.layout());
        let workers = (0..config.n_workers).map(|_|
            SeparatorWorker {
                prob: prob.clone(),
                ct: ct.clone(),
                rng: Xoshiro256PlusPlus::seed_from_u64(rng.random()),
                sample_config: config.sample_config,
                free_x: None,
                voids: vec![],
            }).collect();

        let pool = if config.n_workers <= 1 {
            // KAS: P5 -- single worker: no rayon at all
            None
        } else if let Some(p) = shared_pool {
            Some(p)
        } else if cfg!(target_arch = "wasm32") {
            // On wasm32, only the global thread pool is available
            None
        } else {
            // Create a local thread pool to keep using the same threads for the same optimization (helps the OS scheduler)
            Some(Arc::new(rayon::ThreadPoolBuilder::new().num_threads(config.n_workers).build().unwrap()))
        };

        Self {
            prob,
            rng,
            ct,
            total_evals: 0,
            workers,
            config,
            thread_pool: pool,
            prof: ProfCounters::default(),
            free_x: None,
            sel_ns: 0,
        }
    }

    /// KAS D19: only items with centroid x in `[lo, hi]` may move; others are fixed obstacles (`None` = all free).
    pub fn set_free_x(&mut self, free_x: Option<(f32, f32)>) {
        self.free_x = free_x;
        self.workers.iter_mut().for_each(|w| w.free_x = free_x);
    }

    /// Algorithm 9 from https://doi.org/10.48550/arXiv.2509.13329
    pub fn separate(&mut self, term: &impl Terminator, sol_listener: &mut impl SolutionListener) -> (SPSolution, CTSnapshot) {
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

            // KAS: P3a -- also honour the terminator inside the inner loop (was only checked per strike)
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
                self.ct.update_weights();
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
        let secs = start.elapsed().as_secs_f32();
        self.total_evals += sep_stats.total_evals;
        // KAS: P7
        self.prof.n_separate += 1;
        self.prof.n_iter += n_iter as u64;
        self.prof.evals += sep_stats.total_evals as u64;
        self.prof.moves += sep_stats.total_moves as u64;
        self.prof.sep_wall_ns += (secs * 1e9) as u64;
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

    /// Algorithm 10 from https://doi.org/10.48550/arXiv.2509.13329
    fn move_items_multi(&mut self) -> SepStats {
        #[cfg(feature = "prof")]
        let t_all = std::time::Instant::now();
        let master_sol = self.prob.save();
        #[cfg(feature = "prof")]
        {
            self.prof.master_save_ns += t_all.elapsed().as_nanos() as u64;
        }

        // KAS: P7 -- per-call accumulators (summed over workers); only written with feature `prof`
        let load_ns = AtomicU64::new(0);
        let move_ns = AtomicU64::new(0);
        let ct = &self.ct;

        // One worker step (sync with master, then move items in a unique random order)
        let step = |worker: &mut SeparatorWorker| -> SepStats {
            #[cfg(feature = "prof")]
            let t0 = std::time::Instant::now();
            worker.load(&master_sol, ct);
            #[cfg(feature = "prof")]
            let t1 = std::time::Instant::now();
            let r = worker.move_items();
            #[cfg(feature = "prof")]
            {
                load_ns.fetch_add((t1 - t0).as_nanos() as u64, Ordering::Relaxed);
                move_ns.fetch_add(t1.elapsed().as_nanos() as u64, Ordering::Relaxed);
            }
            r
        };

        let sep_report = if self.workers.len() == 1 {
            // KAS: P5 -- no rayon overhead for a single worker
            step(&mut self.workers[0])
        } else {
            let workers = &mut self.workers;
            let mut separate_multi = || -> SepStats { workers.par_iter_mut().map(|w| step(w)).sum() };
            match self.thread_pool.as_ref() {
                Some(pool) => pool.install(separate_multi),
                None => separate_multi(),
            }
        };
        #[cfg(feature = "prof")]
        let t_pick = std::time::Instant::now();

        debug!("[MOD] optimizers w_o's: {:?}",self.workers.iter().map(|opt| opt.ct.get_total_weighted_loss()).collect_vec());

        // Check what run yielded the best solution (lowest collision quantification)
        let (best_sol, best_ct) = self.workers.iter_mut()
            .min_by_key(|opt| OrderedFloat(opt.ct.get_total_weighted_loss()))
            .map(|opt| (opt.prob.save(), &opt.ct))
            .unwrap();

        // Load this 'best' solution into the master, effectively throwing away all other work.
        self.prob.restore(&best_sol);
        self.ct = best_ct.clone();

        #[cfg(feature = "prof")]
        {
            self.prof.pick_restore_ns += t_pick.elapsed().as_nanos() as u64;
            self.prof.multi_wall_ns += t_all.elapsed().as_nanos() as u64;
            self.prof.worker_load_ns += load_ns.load(Ordering::Relaxed);
            self.prof.worker_move_ns += move_ns.load(Ordering::Relaxed);
        }
        #[cfg(not(feature = "prof"))]
        {
            let _ = (&load_ns, &move_ns, Ordering::Relaxed);
        }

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
                self.ct = CollisionTracker::new(self.prob.layout());
            }
        }
    }

    pub fn move_item(&mut self, pk: PItemKey, d_transf: DTransformation) -> PItemKey {
        debug_assert!(tracker_matches_layout(&self.ct, self.prob.layout()));

        let item_idx = self.prob.layout().placed_items()[pk].item().idx();

        let old_loss = self.ct.get_loss(pk);
        let old_weighted_loss = self.ct.get_weighted_loss(pk);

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

    /// V3-D32: replace the whole problem (fresh constructive start); rebuilds tracker and workers.
    pub fn reset_prob(&mut self, prob: SPProblem) {
        self.prob = prob;
        self.ct = CollisionTracker::new(self.prob.layout());
        self.workers.iter_mut().for_each(|opt| {
            *opt = SeparatorWorker {
                prob: self.prob.clone(),
                ct: self.ct.clone(),
                rng: Xoshiro256PlusPlus::seed_from_u64(self.rng.random()),
                sample_config: self.config.sample_config,
                free_x: self.free_x,
                voids: vec![],
            };
        });
    }

    /// V3-D32: resize the container WITHOUT moving any item (split position at +inf).
    pub fn resize_keep_items(&mut self, new_width: f32) -> anyhow::Result<()> {
        self.change_strip_width(new_width, Some(f32::INFINITY))
    }

    pub fn change_strip_width(&mut self, new_width: f32, split_position: Option<f32>) -> anyhow::Result<()> {
        //if no split position is provided, use the center of the strip
        let split_position = split_position.unwrap_or(self.prob.strip_width() / 2.0);
        self.shift_to_width(new_width, split_position)?;

        //rebuild the collision tracker
        self.ct = CollisionTracker::new(self.prob.layout());

        //rebuild the workers
        self.workers.iter_mut().for_each(|opt| {
            *opt = SeparatorWorker {
                prob: self.prob.clone(),
                ct: self.ct.clone(),
                rng: Xoshiro256PlusPlus::seed_from_u64(self.rng.random()),
                sample_config: self.config.sample_config,
                free_x: self.free_x,
                voids: vec![],
            };
        });
        debug!("[SEP] changed strip width to {:.3}", new_width);
        Ok(())
    }

    /// Problem-only part of `change_strip_width` (no tracker / worker rebuild).
    fn shift_to_width(&mut self, new_width: f32, split_position: f32) -> anyhow::Result<()> {
        let delta = new_width - self.prob.strip_width();

        //shift all items right of the split position
        let items_to_shift = self.prob.layout().placed_items().iter()
            .filter(|(_, pi)| pi.shape().centroid().0 > split_position && !crate::is_pinned(pi.item().idx()))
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
        Ok(())
    }

    /// V3-D33: (violating pairs incl. container, total loss) right after shrinking to `new_width` with `split`.
    fn trial_split(&mut self, base: &SPSolution, new_width: f32, split: f32) -> Option<(usize, f32)> {
        self.prob.restore(base);
        self.shift_to_width(new_width, split).ok()?;
        let ct = CollisionTracker::new(self.prob.layout());
        let n = ct.pair_collisions.data.iter().filter(|e| e.loss > 0.0).count()
            + ct.container_collisions.iter().filter(|e| e.loss > 0.0).count();
        Some((n, ct.get_total_loss()))
    }

    /// V3-D33 exploration shrink: choose the split position according to `mode`
    /// (mid | rand | minviol | minloss), then do the normal shrink. Returns (chosen fraction, (viol, loss) chosen,
    /// (viol, loss) of mid) when `log` is set (mid trial only computed when logging or needed).
    pub fn change_strip_width_mode(&mut self, new_width: f32, mode: &str, log: bool) -> anyhow::Result<Option<(f32, (usize, f32), (usize, f32))>> {
        let w = self.prob.strip_width();
        if mode == "mid" && !log {
            self.change_strip_width(new_width, None)?;
            return Ok(None);
        }
        let fracs: Vec<f32> = match std::env::var("KAS_SPLIT_N").ok().and_then(|v| v.parse::<usize>().ok()) {
            Some(n) if n >= 2 => (0..n).map(|i| 0.2 + 0.6 * i as f32 / (n - 1) as f32).collect(),
            _ => vec![0.20, 0.35, 0.50, 0.65, 0.80],
        };
        let base = self.prob.save();
        let t0 = Instant::now();
        let mut scores: Vec<(usize, f32)> = vec![];
        let need_all = mode == "minviol" || mode == "minloss" || log;
        let pick: usize = match mode {
            "rand" => self.rng.random_range(0..fracs.len()),
            _ => fracs.iter().position(|f| (*f - 0.5).abs() < 1e-6).unwrap_or(fracs.len() / 2),
        };
        if need_all {
            for f in &fracs {
                scores.push(self.trial_split(&base, new_width, f * w).unwrap_or((usize::MAX, f32::MAX)));
            }
        }
        let mid_i = fracs.iter().position(|f| (*f - 0.5).abs() < 1e-6).unwrap_or(fracs.len() / 2);
        let chosen = match mode {
            "minviol" => (0..fracs.len()).min_by(|&a, &b| (scores[a].0, OrderedFloat(scores[a].1)).cmp(&(scores[b].0, OrderedFloat(scores[b].1)))).unwrap(),
            "minloss" => (0..fracs.len()).min_by(|&a, &b| OrderedFloat(scores[a].1).cmp(&OrderedFloat(scores[b].1))).unwrap(),
            _ => pick,
        };
        // restore the base layout, then apply the real shrink with the chosen split
        self.prob.restore(&base);
        self.sel_ns += t0.elapsed().as_nanos() as u64;
        self.change_strip_width(new_width, Some(fracs[chosen] * w))?;
        Ok(if log { Some((fracs[chosen], scores[chosen], scores[mid_i])) } else { None })
    }
}
