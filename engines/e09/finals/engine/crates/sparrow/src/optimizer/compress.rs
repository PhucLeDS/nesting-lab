use crate::config::{CompressionConfig, ShrinkDecayStrategy};
use crate::optimizer::separator::Separator;
use crate::util::listener::{ReportType, SolutionListener};
use crate::util::terminator::Terminator;
use jagua_rs::probs::spp::entities::SPSolution;
use jagua_rs::Instant;
use log::info;
use rand::{Rng, RngExt};
use jagua_rs::collision_detection::hazards::filter::NoFilter;
use jagua_rs::geometry::geo_traits::TransformableFrom;
use jagua_rs::geometry::DTransformation;
use jagua_rs::probs::spp::entities::SPPlacement;
use itertools::Itertools;
use ordered_float::OrderedFloat;

/// V3-D17 M3: greedy exact left push of every item (sorted by x), `sweeps` passes. Works on `sep.prob` only.
fn push_left(sep: &mut Separator, sweeps: usize) {
    for _ in 0..sweeps {
        let keys = sep.prob.layout().placed_items().iter()
            .sorted_by_key(|(_, pi)| OrderedFloat(pi.shape().bbox().x_min))
            .map(|(k, _)| k).collect_vec();
        let mut moved = 0.0f32;
        for pk in keys {
            let pi = &sep.prob.layout().placed_items()[pk];
            let item = pi.item().clone();
            let dt = pi.d_transf();
            let (tx, ty) = dt.translation();
            let r = dt.rotation();
            let step0 = item.shape_cd().diameter() * 0.001;
            let placement = sep.prob.remove_item(pk);
            let mut buf = item.shape_cd().as_ref().clone();
            let best_d = {
                let layout = sep.prob.layout();
                let mut free = |d: f32| -> bool {
                    let t = DTransformation::new(r, (tx - d, ty)).with_reflection(dt.reflected);
                    let shape = buf.transform_from(item.shape_cd().as_ref(), &t.compose());
                    !layout.cde().detect_poly_collision(shape, &NoFilter)
                };
                let mut good = 0.0f32;
                let mut bad = None;
                let mut d = step0;
                while d < tx + 1.0 {
                    if free(d) { good = d; d *= 2.0; } else { bad = Some(d); break; }
                }
                if let Some(mut hi) = bad {
                    let mut lo = good;
                    for _ in 0..14 { let mid = 0.5 * (lo + hi); if free(mid) { lo = mid; } else { hi = mid; } }
                    good = lo;
                }
                good
            };
            moved += best_d;
            let nd = DTransformation::new(r, (tx - best_d, ty)).with_reflection(dt.reflected);
            sep.prob.place_item(SPPlacement { item_idx: placement.item_idx, d_transf: nd });
        }
        if moved < 1e-3 { break; }
    }
}

/// V3-D17 M3: jam (optional exact left push) and fit the strip to the item extent; returns the (narrower) solution.
fn jam_and_fit(sep: &mut Separator, sol: &SPSolution, jam: bool) -> SPSolution {
    sep.rollback(sol, None);
    if jam { push_left(sep, 3); }
    if sep.prob.fit_strip().is_err() { return sol.clone(); }
    let out = sep.prob.save();
    if out.strip_width() < sol.strip_width() { out } else { sol.clone() }
}

/// Algorithm 13 from https://doi.org/10.48550/arXiv.2509.13329
pub fn compression_phase(
    sep: &mut Separator,
    init_sol: &SPSolution,
    sol_listener: &mut impl SolutionListener,
    term: &impl Terminator,
    config: &CompressionConfig
) -> SPSolution {
    let width_lower_bound = super::strip_width_lower_bound(&sep.prob);
    let mut best_sol = init_sol.clone();
    let start = Instant::now();
    let mut n_failed_attempts = 0;
    let kn = *crate::config::knobs();
    if kn.fit { best_sol = jam_and_fit(sep, &best_sol, kn.jam); }
    let mut mult = 1.0f32; // adaptive step multiplier (KAS_ADAPT)
    let mut consec_fail = 0usize; // V3-D23: consecutive failed attempts (stall detector)

    // Create the function to calculate the shrink step size.
    let shrink_step_size = |n_failed_attempts: i32| -> f32 {
        match config.shrink_decay {
            ShrinkDecayStrategy::TimeBased => {
                let range = config.shrink_range.1 - config.shrink_range.0;
                let elapsed = start.elapsed();
                let ratio = elapsed.as_secs_f32() / config.time_limit.as_secs_f32();
                config.shrink_range.0 + ratio * range
            }
            ShrinkDecayStrategy::FailureBased(r) => {
                config.shrink_range.0 * r.powi(n_failed_attempts)
            }
        }
    };

    // As long as the shrink step size is above the minimum, keep attempting to compress
    while !term.kill() && let step = shrink_step_size(n_failed_attempts) && step >= config.shrink_range.1 {
        let width = best_sol.strip_width();
        let step = if kn.adapt { step * mult } else { step };
        let next_width = width * (1.0 - step);
        if next_width < width_lower_bound || next_width >= width {
            info!("[CMPR] stopping at strip width lower bound: {:.3}", width_lower_bound);
            break;
        }
        sol_listener.report_compression_progress(step);
        // V3-D23: structure move on stall (flags off => no RNG draw, identical behaviour)
        let mode = if (kn.lns_n > 0 || kn.raster_n > 0) && consec_fail >= kn.struct_stall && rand::RngExt::random::<f32>(&mut sep.rng) < kn.struct_p {
            if kn.lns_n > 0 && (kn.raster_n == 0 || rand::RngExt::random::<bool>(&mut sep.rng)) { Mode::Lns } else { Mode::Raster }
        } else { Mode::Plain };
        let t_att = Instant::now();
        let res = attempt_to_compress(sep, &best_sol, step, term, sol_listener, mode);
        if mode != Mode::Plain { super::structure::STRUCT_ATTEMPT_NS.fetch_add(t_att.elapsed().as_nanos() as u64, std::sync::atomic::Ordering::Relaxed); }
        match res {
            Some(compacted_sol) => {
                consec_fail = 0;
                info!("[CMPR] success at {:.3}% ({:.3} | {:.3}%)", step * 100.0, compacted_sol.strip_width(), compacted_sol.density() * 100.0);
                sol_listener.report(ReportType::CmprFeas, &compacted_sol);
                best_sol = if kn.fit { jam_and_fit(sep, &compacted_sol, kn.jam) } else { compacted_sol };
                if kn.adapt { mult = (mult * 1.3).min(3.0); }
            }
            None => {
                info!("[CMPR] failed at {:.3}%", step * 100.0);
                n_failed_attempts += 1;
                consec_fail += 1;
                if kn.adapt { mult = (mult * 0.8).max(0.3); }
            }
        }
    }
    if kn.fit_log {
        sep.prob.restore(&best_sol);
        let ext = sep.prob.layout().placed_items().values().map(|pi| pi.shape().bbox().x_max).fold(0.0f32, f32::max);
        eprintln!("FITLOG width {:.3} extent {:.3}", best_sol.strip_width(), ext);
    }
    info!("[CMPR] finished, compressed from {:.3}% to {:.3}% (+{:.3}%)", init_sol.density() * 100.0, best_sol.density() * 100.0, (best_sol.density() - init_sol.density()) * 100.0);
    best_sol
}


#[derive(Clone, Copy, PartialEq, Eq)]
enum Mode { Plain, Lns, Raster }

fn attempt_to_compress(sep: &mut Separator, init_sol: &SPSolution, r_shrink: f32, term: &impl Terminator, sol_listener: &mut impl SolutionListener, mode: Mode) -> Option<SPSolution> {
    use std::sync::atomic::Ordering::Relaxed;
    use super::structure as st;
    // Restore to the initial solution and width
    sep.change_strip_width(init_sol.strip_width(), None).ok()?;
    sep.rollback(init_sol, None);

    // Shrink the container by the provided amount at a random position
    let new_width = init_sol.strip_width() * (1.0 - r_shrink);
    let split_pos = sep.rng.random_range(0.0..sep.prob.strip_width());
    sep.change_strip_width(new_width, Some(split_pos)).ok()?;

    let finish = |sep: &mut Separator, sol_listener: &mut _| -> Option<SPSolution> {
        let (compacted_sol, ot) = sep.separate(term, sol_listener);
        match ot.get_total_loss() == 0.0 {
            true => Some(compacted_sol),
            false => None,
        }
    };
    match mode {
        Mode::Plain => finish(sep, sol_listener),
        Mode::Lns => {
            st::LNS_CMPR_TRIED.fetch_add(1, Relaxed);
            st::lns_perturb(sep, crate::config::knobs().lns_n);
            let r = finish(sep, sol_listener);
            if r.is_some() { st::LNS_CMPR_OK.fetch_add(1, Relaxed); }
            r
        }
        Mode::Raster => {
            let kn = crate::config::knobs();
            let shrunk = sep.prob.save();
            let plan = st::raster_candidates(sep, kn.raster_n, kn.raster_cell)?;
            let mut best: Option<SPSolution> = None;
            for dt in plan.cands.iter() {
                if term.kill() { break; }
                st::RAS_CAND.fetch_add(1, Relaxed);
                sep.rollback(&shrunk, None);
                let Some(pk) = st::find_key(sep, plan.item_idx, &plan.old_dt) else { continue };
                sep.move_item(pk, *dt);
                if let Some(sol) = finish(sep, sol_listener) {
                    // keep the narrowest feasible (all candidates share the strip width => first success wins)
                    best = Some(sol);
                    st::RAS_OK.fetch_add(1, Relaxed);
                    break;
                }
            }
            best
        }
    }
}
