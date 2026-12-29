//! KAS D19: seam recompression -- shrink an already assembled (multi-block) layout with sparrow's separator.
//!
//! Warm start from a given solution, shrink the strip by an adaptive step at a chosen split position and
//! run `Separator::separate`; keep the best feasible solution.  With `pin_x` all items whose centroid lies
//! left of `pin_x` are fixed obstacles (window mode), and the strip is cut at `pin_x`.
use crate::optimizer::separator::Separator;
use crate::util::listener::DummySolListener;
use crate::util::terminator::Terminator;
use jagua_rs::probs::spp::entities::{SPInstance, SPProblem, SPSolution};
use jagua_rs::Instant;
use rand::rngs::Xoshiro256PlusPlus;
use rand::{RngExt, SeedableRng};
use rayon::ThreadPool;
use std::sync::Arc;
use std::time::Duration;

#[derive(Clone)]
pub struct RecompressSpec {
    pub seed: u64,
    pub n_workers: usize,
    /// stop as soon as a feasible solution of width <= target exists
    pub target_width: f32,
    /// window mode: only items with centroid x in [lo, hi] are free (hi = f32::MAX: open to the right)
    pub window: Option<(f32, f32)>,
    /// wall cap of one separation attempt
    pub attempt: Duration,
    /// extra width given on the right for the initial feasibility separation
    pub widen: f32,
    /// smallest shrink step before giving up on a given best solution
    pub min_step: f32,
    /// first shrink step (mm), then x1.5 on success / x0.5 on failure
    pub step0: f32,
    /// wall cap of the initial feasibility separation (`None` = 6 x `attempt`)
    pub init_cap: Option<Duration>,
    pub pool: Option<Arc<ThreadPool>>,
}

#[derive(Clone, Debug, Default)]
pub struct RecompressStats {
    pub attempts: usize,
    pub successes: usize,
    pub init_ok: bool,
    /// (seconds since start, feasible width) of each improvement
    pub trace: Vec<(f32, f32)>,
}

struct AttemptTerm<'a, T: Terminator> {
    inner: &'a T,
    deadline: Instant,
}
impl<T: Terminator> Terminator for AttemptTerm<'_, T> {
    fn kill(&self) -> bool {
        self.inner.kill() || Instant::now() > self.deadline
    }
    fn new_timeout(&mut self, _t: Duration) {}
    fn timeout_at(&self) -> Option<Instant> {
        Some(self.deadline)
    }
}

/// Returns the best feasible solution (`None` if even the widened start could not be separated) and stats.
pub fn recompress(
    instance: SPInstance,
    warm: &SPSolution,
    spec: &RecompressSpec,
    term: &impl Terminator,
) -> anyhow::Result<(Option<SPSolution>, RecompressStats)> {
    let t0 = Instant::now();
    let mut stats = RecompressStats::default();
    let mut prob = SPProblem::new(instance)?;
    prob.restore(warm);
    let mut rng = Xoshiro256PlusPlus::seed_from_u64(spec.seed);
    let mut cfg = crate::config::DEFAULT_SPARROW_CONFIG.cmpr_cfg.separator_config;
    cfg.n_workers = spec.n_workers.max(1);
    cfg.log_level = log::Level::Debug;
    let sub = Xoshiro256PlusPlus::seed_from_u64(rng.random());
    let mut sep = Separator::new_with_pool(prob, sub, cfg, spec.pool.clone());
        let mut dl = DummySolListener;

    // Phase 0: widen at the right end (no item shifts) and make the warm start feasible at sparrow's separation.
    let w0 = warm.strip_width();
    if spec.widen > 0.0 {
        sep.change_strip_width(w0 + spec.widen, Some(f32::MAX))?;
    }
    let at = AttemptTerm { inner: term, deadline: Instant::now() + spec.init_cap.unwrap_or(spec.attempt * 6) };
    let (sol, ot) = sep.separate(&at, &mut dl);
    if ot.get_total_loss() != 0.0 {
        if std::env::var("KAS_RC_DEBUG").is_ok() {
            sep.rollback(&sol, Some(&ot));
            let bad: Vec<(f32, f32, usize, f32)> = sep.prob.layout().placed_items().iter()
                .filter(|(pk, _)| sep.ct.get_loss(*pk) > 0.0)
                .map(|(pk, pi)| (pi.shape().centroid().0, pi.shape().centroid().1, pi.item().idx(), sep.ct.get_loss(pk))).collect();
            eprintln!("[RC] init failed: loss {} items {:?}", ot.get_total_loss(), bad);
        }
        return Ok((None, stats));
    }
    stats.init_ok = true;
    sep.set_free_x(spec.window);
    let mut best = sol;
    stats.trace.push((t0.elapsed().as_secs_f32(), best.strip_width()));

    let mut step = spec.step0.max(spec.min_step);
    while !term.kill() && best.strip_width() > spec.target_width {
        let w = best.strip_width();
        let s = step.min(w - spec.target_width);
        if s < spec.min_step {
            break;
        }
        sep.change_strip_width(w, None).ok();
        sep.rollback(&best, None);
        let split = match spec.window {
            Some((lo, hi)) if hi < w => sep.rng.random_range(lo..hi),
            Some((lo, _)) => lo,
            None => sep.rng.random_range(0.0..w),
        };
        if sep.change_strip_width(w - s, Some(split)).is_err() {
            break;
        }
        stats.attempts += 1;
        let at = AttemptTerm { inner: term, deadline: Instant::now() + spec.attempt };
        let (sol, ot) = sep.separate(&at, &mut dl);
        if ot.get_total_loss() == 0.0 {
            stats.successes += 1;
            best = sol;
            stats.trace.push((t0.elapsed().as_secs_f32(), best.strip_width()));
            step = (s * 1.5).max(spec.min_step);
        } else {
            step = s * 0.5;
        }
    }
    Ok((Some(best), stats))
}
