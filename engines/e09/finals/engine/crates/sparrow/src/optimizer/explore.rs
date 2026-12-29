use crate::config::ExplorationConfig;
use crate::optimizer::separator::{Separator, SeparatorConfig};
use crate::sample::uniform_sampler::convert_sample_to_closest_feasible;
use crate::util::listener::{ReportType, SolutionListener};
use crate::util::terminator::Terminator;
use crate::FMT;
use float_cmp::approx_eq;
use itertools::Itertools;
use jagua_rs::collision_detection::hazards::collector::BasicHazardCollector;
use jagua_rs::collision_detection::hazards::BasicHazardEntity;
use jagua_rs::collision_detection::hazards::filter::NoFilter;
use jagua_rs::entities::{Layout, PItemKey};
use jagua_rs::geometry::geo_traits::CollidesWith;
use jagua_rs::probs::spp::entities::SPSolution;
use jagua_rs::Instant;
use log::{debug, info, warn};
use ordered_float::OrderedFloat;
use rand::prelude::{Distribution, IteratorRandom};
use rand_distr::Normal;
use std::cmp::Reverse;
use crate::consts::LBF_SAMPLE_CONFIG;
use crate::optimizer::lbf::LBFBuilder;
use rand::rngs::Xoshiro256PlusPlus;
use rand::{Rng, SeedableRng};

/// V3-D32 exploration kick (env `KAS_KICK=relax|swap3|kick|restart`; unset => behaviour unchanged).
#[derive(Clone, Copy, PartialEq, Debug)]
enum KickMode { Relax, Swap3, Kick, Restart }

#[derive(Clone, Copy)]
struct KickCfg { mode: KickMode, relax: f32, fails: usize, log: bool }

fn kick_cfg() -> Option<KickCfg> {
    let mode = match std::env::var("KAS_KICK").ok()?.as_str() {
        "relax" => KickMode::Relax, "swap3" => KickMode::Swap3, "kick" => KickMode::Kick, "restart" => KickMode::Restart,
        _ => return None,
    };
    let f = |k: &str| std::env::var(k).ok().and_then(|v| v.parse::<f32>().ok());
    Some(KickCfg {
        mode,
        relax: f("KAS_KICK_RELAX").unwrap_or(0.02),
        fails: f("KAS_KICK_FAILS").map(|v| v as usize).unwrap_or(4).max(1),
        log: std::env::var("KAS_KICK_LOG").map(|v| v == "1").unwrap_or(false),
    })
}

/// A kick in flight: logged once the strip is back at (or below) `target`, or as failed at the end of the phase.
struct KickState { t: f64, before: f32, relaxed: f32, target: f32 }

/// Algorithm 12 from https://doi.org/10.48550/arXiv.2509.13329
pub fn exploration_phase(sep: &mut Separator, sol_listener: &mut impl SolutionListener, term: &impl Terminator, config: &ExplorationConfig) -> Vec<SPSolution> {
    let start = Instant::now();
    let initial_eval_count = sep.total_evals;
    let width_lower_bound = super::strip_width_lower_bound(&sep.prob);
    let mut current_width = sep.prob.strip_width();
    let mut best_width = current_width;

    let mut feasible_sols = vec![sep.prob.save()];

    sol_listener.report(ReportType::ExplFeas, &feasible_sols[0]);
    info!("[EXPL] starting optimization with initial width: {:.3} ({:.3}%)",current_width,sep.prob.density() * 100.0);

    let mut infeas_sol_pool: Vec<(SPSolution, f32)> = vec![];
    // V3-D31: collision-cluster log (only active with KAS_COLLOG=<path>)
    let collog = collog_path();
    let mut pool_ids: Vec<usize> = vec![];
    let mut attempt_idx: usize = 0;
    let mut start_info = String::from("{\"pool_id\":-1,\"swaps\":[]}");
    if let Some(path) = collog {
        collog_write(path, &format!("{{\"event\":\"start\",\"pid\":{},\"n_items\":{},\"width\":{:.3}}}", std::process::id(), sep.prob.layout().placed_items().len(), current_width));
    }
    let kcfg = kick_cfg();
    let mut kick: Option<KickState> = None;
    let mut n_kicks = 0usize;
    let mut n_regained = 0usize;
    let mut kick_log = |k: &KickState, after: f32, ok: bool| {
        if kcfg.is_some_and(|c| c.log) {
            eprintln!("[KICK] t={:.1}s before={:.3} relaxed={:.3} after={:.3} success={}", k.t, k.before, k.relaxed, after, ok);
        }
    };

    let mut lns_pending = false;
    // V3-D33/D34 knobs (env; unset => identical behaviour)
    let split_mode = std::env::var("KAS_SPLIT").unwrap_or_else(|_| "mid".to_string());
    let split_log = std::env::var("KAS_SPLIT_LOG").map(|v| v == "1").unwrap_or(false);
    let sub_m: f32 = std::env::var("KAS_SHRINK_SUB").ok().and_then(|v| v.parse().ok()).filter(|m: &f32| *m >= 1.0).unwrap_or(1.0);
    let shrink_step = config.shrink_step / sub_m;
    // (chosen frac, chosen (viol,loss), mid (viol,loss), evals at shrink)
    let mut pending: Option<(f32, (usize, f32), (usize, f32), usize)> = None;
    let (mut n_att, mut n_ok, mut n_shr, mut ev_since_shrink) = (0usize, 0usize, 0usize, 0usize);
    let mut last_eval_mark = sep.total_evals;
    let (mut sum_v_ch, mut sum_v_mid, mut sum_l_ch, mut sum_l_mid) = (0usize, 0usize, 0f64, 0f64);

    while !term.kill() {
        // Attempt to separate the current layout
        let local_best = sep.separate(term, sol_listener);
        let total_loss = local_best.1.get_total_loss();
        if lns_pending && total_loss == 0.0 { super::structure::LNS_EXPL_OK.fetch_add(1, std::sync::atomic::Ordering::Relaxed); }
        lns_pending = false;
        if let Some(path) = collog {
            // sep.prob / sep.ct equal the returned best solution here (separate() rolls back to it)
            let line = collog_attempt(sep, attempt_idx, start.elapsed().as_secs_f64(), sep.total_evals - initial_eval_count, current_width, total_loss, &start_info);
            collog_write(path, &line);
        }
        attempt_idx += 1;
        let used = sep.total_evals - last_eval_mark;
        last_eval_mark = sep.total_evals;
        ev_since_shrink += used;
        n_att += 1;
        if total_loss == 0.0 { n_ok += 1; }
        if split_log {
            if let Some((fr, c, m, _)) = pending.take() {
                eprintln!("SPLITLOG shrink={} frac={:.3} viol_ch={} loss_ch={:.4} viol_mid={} loss_mid={:.4} first_attempt_ok={} evals_first={}",
                    n_shr, fr, c.0, c.1, m.0, m.1, (total_loss == 0.0) as u8, used);
            }
            if total_loss == 0.0 {
                eprintln!("SPLITLOG success_after_shrink evals_total={}", ev_since_shrink);
            }
        }

        if total_loss == 0.0 {
            // If successfully separated
            if current_width < best_width {
                info!("[EXPL] feasible solution found! (width: {:.3}, dens: {:.3}%)",current_width,sep.prob.density() * 100.0);
                best_width = current_width;
                feasible_sols.push(local_best.0.clone());
                sol_listener.report(ReportType::ExplFeas, &local_best.0);
            }
            // V3-D32: a kick counts as regained only when separation SUCCEEDED at a width <= the pre-kick width
            // (checked before moving on to the next, untested width).
            if kick.as_ref().is_some_and(|k| current_width <= k.target) {
                let k = kick.take().unwrap();
                n_regained += 1;
                kick_log(&k, current_width, true);
            }
            // Shrink the strip width and clear the infeasible solution pool
            ev_since_shrink = 0;
            let next_width = current_width * (1.0 - shrink_step);
            if next_width < width_lower_bound || next_width >= current_width {
                info!("[EXPL] stopping at strip width lower bound: {:.3}", width_lower_bound);
                break;
            }
            info!("[EXPL] shrinking strip by {}%: {:.3} -> {:.3}", config.shrink_step * 100.0, current_width, next_width);
            match sep.change_strip_width_mode(next_width, &split_mode, split_log) {
                Err(_) => break,
                Ok(info) => {
                    n_shr += 1;
                    if let Some((fr, c, m)) = info {
                        sum_v_ch += c.0; sum_v_mid += m.0; sum_l_ch += c.1 as f64; sum_l_mid += m.1 as f64;
                        pending = Some((fr, c, m, sep.total_evals));
                    }
                }
            }
            last_eval_mark = sep.total_evals;
            current_width = next_width;
            infeas_sol_pool.clear();
            pool_ids.clear();
        } else {
            info!("[EXPL] unable to reach feasibility (width: {:.3}, dens: {:.3}%, min loss: {})", current_width, sep.prob.density() * 100.0, FMT().fmt2(total_loss));
            sol_listener.report(ReportType::ExplInfeas, &local_best.0);

            // Separation was not successful add it to the pool of infeasible solutions
            match infeas_sol_pool.binary_search_by(|(_, o)| o.partial_cmp(&total_loss).unwrap()) {
                Ok(idx) | Err(idx) => { infeas_sol_pool.insert(idx, (local_best.0.clone(), total_loss)); pool_ids.insert(idx, attempt_idx - 1); }
            }

            if infeas_sol_pool.len() >= config.max_conseq_failed_attempts.unwrap_or(usize::MAX) {
                info!("[EXPL] max consecutive failed attempts ({}), terminating", infeas_sol_pool.len());
                break;
            }

            // V3-D32: stall = `fails` consecutive failed separations at this width (pool is cleared on every success).
            // Relax/swap3/kick are not re-triggered while a previous relaxation is still being regained; restart is.
            let stalled = kcfg.is_some_and(|c| infeas_sol_pool.len() >= c.fails
                && (c.mode == KickMode::Restart || kick.is_none()));

            // Restore to a random solution from the pool, with better solutions having more chance to be selected
            let mut selected_pool_id = 0usize;
            let selected_sol = {
                // Sample a value in range [0.0, 1.0[ from a normal distribution
                let distribution = Normal::new(0.0, config.solution_pool_distribution_stddev).unwrap();
                let sample = distribution.sample(&mut sep.rng).abs().min(0.999);
                // Map it to an index in the infeasible solution pool (better solutions are at the start of the pool)
                let selected_idx = (sample * infeas_sol_pool.len() as f32) as usize;

                selected_pool_id = pool_ids[selected_idx];
                let (selected_sol, loss) = &infeas_sol_pool[selected_idx];
                info!("[EXPL] starting solution {}/{} selected from solution pool (l: {}) to disrupt", selected_idx, infeas_sol_pool.len(), FMT().fmt2(*loss));
                selected_sol
            };

            // Rollback to this solution and disrupt it.
            let mut lns = false;
            let mut swaps: Vec<(usize, usize, usize, usize)> = Vec::new();
            if stalled {
                let c = kcfg.unwrap();
                let selected_sol = selected_sol.clone();
                if let Some(old) = kick.take() { kick_log(&old, current_width, false); }
                n_kicks += 1;
                let before = current_width;
                let t = start.elapsed().as_secs_f64();
                if c.mode == KickMode::Restart {
                    let inst = sep.prob.instance().clone();
                    let rng = Xoshiro256PlusPlus::seed_from_u64(sep.rng.next_u64());
                    match LBFBuilder::new(inst, rng, LBF_SAMPLE_CONFIG).and_then(|b| b.construct()) {
                        Ok(b) => {
                            sep.reset_prob(b.prob);
                            current_width = sep.prob.strip_width();
                            kick = Some(KickState { t, before, relaxed: current_width, target: before });
                        }
                        Err(_) => { sep.rollback(&selected_sol, None); let (l, w) = disrupt_solution(sep, config); lns = l; swaps = w; }
                    }
                } else {
                    sep.rollback(&selected_sol, None);
                    if matches!(c.mode, KickMode::Swap3 | KickMode::Kick) { swaps = disrupt_pairs(sep, config, 3); } else { let (l, w) = disrupt_solution(sep, config); lns = l; swaps = w; }
                    if matches!(c.mode, KickMode::Relax | KickMode::Kick) {
                        let relaxed = current_width * (1.0 + c.relax);
                        if sep.resize_keep_items(relaxed).is_ok() {
                            current_width = relaxed;
                            kick = Some(KickState { t, before, relaxed, target: before });
                        }
                    }
                }
                infeas_sol_pool.clear();
            } else {
                sep.rollback(selected_sol, None);
                let (l, w) = disrupt_solution(sep, config);
                lns = l; swaps = w;
            }
            lns_pending = lns;
            if collog.is_some() {
                let sw: Vec<String> = swaps.iter().map(|w| format!("[{},{},{},{}]", w.0, w.1, w.2, w.3)).collect();
                start_info = format!("{{\"pool_id\":{},\"swaps\":[{}]}}", selected_pool_id, sw.join(","));
            }
        }
    }

    if let Some(k) = kick.take() { kick_log(&k, current_width, false); }
    if kcfg.is_some() {
        if kcfg.unwrap().log { eprintln!("[KICK] summary kicks={} regained={}", n_kicks, n_regained); }
        // leave the separator on the best feasible solution (it may be sitting in a relaxed/restarted state)
        let best = feasible_sols.last().unwrap().clone();
        if sep.prob.strip_width() != best.strip_width() && sep.resize_keep_items(best.strip_width()).is_ok() { }
        sep.rollback(&best, None);
    }
    let elapsed_seconds = start.elapsed().as_secs_f64();
    if split_log || split_mode != "mid" || sub_m > 1.0 {
        eprintln!("SPLITSUM mode={} sub={} shrinks={} attempts={} ok={} sum_viol_ch={} sum_viol_mid={} sum_loss_ch={:.3} sum_loss_mid={:.3} sel_s={:.3} expl_s={:.3} evals={}",
            split_mode, sub_m, n_shr, n_att, n_ok, sum_v_ch, sum_v_mid, sum_l_ch, sum_l_mid,
            sep.sel_ns as f64 * 1e-9, elapsed_seconds, sep.total_evals - initial_eval_count);
    }
    let total_evals = sep.total_evals - initial_eval_count;
    info!("[EXPL] finished, best feasible solution: width: {:.3} ({:.3}%), evals/s: {}, elapsed: {:.3}s",best_width,feasible_sols.last().unwrap().density() * 100.0, FMT().fmt2(total_evals as f64 / elapsed_seconds), elapsed_seconds);

    feasible_sols
}

/// Returns (true if a V3-D23 group ruin-and-recreate move was used instead of the pairwise swap,
/// the swapped pairs as (tracker idx 1, type 1, tracker idx 2, type 2) for the V3-D31 collision log).
fn disrupt_solution(sep: &mut Separator, config: &ExplorationConfig) -> (bool, Vec<(usize, usize, usize, usize)>) {
    let kn = crate::config::knobs();
    if kn.lns_n > 0 && rand::RngExt::random::<f32>(&mut sep.rng) < kn.struct_p_expl() {
        if super::structure::lns_perturb(sep, kn.lns_n) {
            info!("[EXPL] disrupting by group ruin-and-recreate ({} neighbours)", kn.lns_n);
            super::structure::LNS_EXPL_TRIED.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            return (true, Vec::new());
        }
    }
    (false, (0..kn.disrupt_n).filter_map(|_| disrupt_once(sep, config, &[]).map(|r| r.0)).collect())
}

/// V3-D32: `n` swaps of disjoint pairs in one go (returns the swap records for the V3-D31 log).
fn disrupt_pairs(sep: &mut Separator, config: &ExplorationConfig, n: usize) -> Vec<(usize, usize, usize, usize)> {
    let mut touched: Vec<PItemKey> = vec![];
    let mut recs = vec![];
    for _ in 0..n {
        if let Some((rec, (a, b))) = disrupt_once(sep, config, &touched) { touched.push(a); touched.push(b); recs.push(rec); }
    }
    recs
}

type SwapRec = (usize, usize, usize, usize);
fn disrupt_once(sep: &mut Separator, config: &ExplorationConfig, touched: &[PItemKey]) -> Option<(SwapRec, (PItemKey, PItemKey))> {
    if sep.prob.layout().placed_items().len() < 2 {
        warn!("[DSRP] cannot disrupt solution with less than 2 items");
        return None;
    }

    // The general idea is to disrupt a solution by swapping two 'large' items in the layout.
    // 'Large' items are those whose convex hull area falls within a certain top percentile
    // of the total convex hull area of all items in the layout.

    // Step 1: Define what constitutes a 'large' item.

    // Calculate the total convex hull area of all items, considering quantities.
    let total_convex_hull_area: f32 = sep
        .prob
        .instance()
        .items
        .iter()
        .map(|(item, quantity)| item.shape_cd().surrogate().convex_hull_area * (*quantity as f32))
        .sum();

    let cutoff_threshold_area = total_convex_hull_area * config.large_item_ch_area_cutoff_percentile;

    // Sort items by convex hull area in descending order.
    let sorted_items_by_ch_area = sep
        .prob
        .instance()
        .items
        .iter()
        .sorted_by_key(|(item, _)| Reverse(OrderedFloat(item.shape_cd().surrogate().convex_hull_area)))
        .peekable();

    let mut cumulative_ch_area = 0.0;
    let mut ch_area_cutoff = 0.0;

    // Iterate through items, accumulating their convex hull areas until the cumulative sum
    // exceeds the cutoff_threshold_area. The convex hull area of the item that causes
    // this excess becomes the ch_area_cutoff.
    for (item, quantity) in sorted_items_by_ch_area {
        let item_ch_area = item.shape_cd().surrogate().convex_hull_area;
        cumulative_ch_area += item_ch_area * (*quantity as f32);
        if cumulative_ch_area > cutoff_threshold_area {
            ch_area_cutoff = item_ch_area;
            debug!("[DSRP] cutoff ch area: {}, for item idx: {}, bbox: {:?}",ch_area_cutoff, item.idx(), item.shape_cd().bbox());
            break;
        }
    }

    // Step 2: Select two 'large' items and 'swap' them.

    let large_items = sep.prob.layout().placed_items().iter()
        .filter(|(pk, pi)| pi.shape().surrogate().convex_hull_area >= ch_area_cutoff && !touched.contains(pk) && !crate::is_pinned(pi.item().idx()));

    //Choose a first item with a large enough convex hull
    let Some((pk1, pi1)) = large_items.clone().choose(&mut sep.rng) else {
        warn!("[DSRP] no untouched large item left for a further disjoint swap");
        return None;
    };

    //Choose a second item with a large enough convex hull and different enough from the first.
    //If no such item is found, choose a random one.
    let sim_choice = if crate::config::knobs().swap_sim {
        // V3-D17 M5: swap with a different-type item of similar size (any item)
        let d1 = pi1.shape().diameter();
        sep.prob.layout().placed_items().iter()
            .filter(|(pk, pi)| *pk != pk1 && !touched.contains(pk) && pi.item().idx() != pi1.item().idx()
                && pi.shape().diameter() > 0.7 * d1 && pi.shape().diameter() < 1.43 * d1)
            .choose(&mut sep.rng)
    } else { None };
    let (pk2, pi2) = sim_choice.or_else(|| large_items.clone()
        .filter(|(_, pi)|
            // Ensure the second item is different from the first
            !approx_eq!(f32, pi.shape().area(),pi1.shape().area(), epsilon = pi1.shape().area() * 0.01) &&
                !approx_eq!(f32, pi.shape().diameter(), pi1.shape().diameter(), epsilon = pi1.shape().diameter() * 0.01)
        )
        .choose(&mut sep.rng))
        .or_else(|| {
            sep.prob.layout().placed_items().iter()
                .filter(|(pk, pi)| *pk != pk1 && !touched.contains(pk) && !crate::is_pinned(pi.item().idx())) // Ensure the second item is not the same as the first
                .choose(&mut sep.rng)
        })?; // As a fallback, choose any item

    // Step 3: Swap the two items' positions in the layout.

    let swap_rec = (sep.ct.pk_idx_map[pk1], pi1.item().idx(), sep.ct.pk_idx_map[pk2], pi2.item().idx());
    let dt1_old = pi1.d_transf();
    let dt2_old = pi2.d_transf();

    // Make sure the swaps do not violate feasibility (rotation).
    let dt1_new = convert_sample_to_closest_feasible(dt2_old, pi1.item());
    let dt2_new = convert_sample_to_closest_feasible(dt1_old, pi2.item());

    info!("[EXPL] disrupting by swapping two large items (id: {} <-> {})", pi1.item().idx(), pi2.item().idx());

    let pk1 = sep.move_item(pk1, dt1_new);
    let pk2 = sep.move_item(pk2, dt2_new);


    // Step 4: Move all items that are practically contained by one of the swapped items to the "empty space" created by the moved item.
    //         This is particularly important when huge items are swapped with smaller items. 
    //         The huge item will create a large empty space and many of the items which previously 
    //         surrounded the smaller one will be contained by the huge one.
    {
        // transformation to convert the contained items' position (relative to the old and new positions of the swapped items)
        let converting_transformation = dt1_new.compose().inverse()
            .transform(&dt1_old.compose());

        for c1_pk in practically_contained_items(sep.prob.layout(), pk1).into_iter().filter(|c1_pk| *c1_pk != pk2) {
            let c1_pi = &sep.prob.layout().placed_items()[c1_pk];

            let new_dt = c1_pi.d_transf()
                .compose()
                .transform(&converting_transformation)
                .decompose();

            //Ensure the sure the new position is feasible
            let new_feasible_dt = convert_sample_to_closest_feasible(new_dt, c1_pi.item());
            sep.move_item(c1_pk, new_feasible_dt);
        }
    }

    // Do the same for the second item, but using the second transformation
    {
        let converting_transformation = dt2_new.compose().inverse()
            .transform(&dt2_old.compose());

        for c2_pk in practically_contained_items(sep.prob.layout(), pk2).into_iter().filter(|c2_pk| *c2_pk != pk1) {
            let c2_pi = &sep.prob.layout().placed_items()[c2_pk];
            let new_dt = c2_pi.d_transf()
                .compose()
                .transform(&converting_transformation)
                .decompose();

            //make sure the new position is feasible
            let new_feasible_dt = convert_sample_to_closest_feasible(new_dt, c2_pi.item());
            sep.move_item(c2_pk, new_feasible_dt);
        }
    }
    Some((swap_rec, (pk1, pk2)))
}

/// V3-D31: path of the collision log, `None` when KAS_COLLOG is unset.
fn collog_path() -> Option<&'static str> {
    static P: std::sync::OnceLock<Option<String>> = std::sync::OnceLock::new();
    P.get_or_init(|| std::env::var("KAS_COLLOG").ok().filter(|v| !v.is_empty())).as_deref()
}

fn collog_write(path: &str, line: &str) {
    use std::io::Write;
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = f.write_all(format!("{}\n", line).as_bytes());
    }
}

/// One JSON line describing the collision graph of the current layout (called once per attempt end).
fn collog_attempt(sep: &Separator, attempt: usize, wall: f64, evals: usize, width: f32, total_loss: f32, start_info: &str) -> String {
    let n = sep.ct.size;
    let layout = sep.prob.layout();
    let mut ty = vec![0usize; n];
    let mut xy = vec![(0f32, 0f32); n];
    for (pk, pi) in layout.placed_items().iter() {
        let i = sep.ct.pk_idx_map[pk];
        ty[i] = pi.item().idx();
        let c = pi.shape().poi().center;
        xy[i] = (c.0, c.1);
    }
    let mut item_loss = vec![0f32; n];
    let mut pairs: Vec<(usize, usize, f32)> = vec![];
    let mut parent: Vec<usize> = (0..n).collect();
    fn find(p: &mut Vec<usize>, mut a: usize) -> usize { while p[a] != a { p[a] = p[p[a]]; a = p[a]; } a }
    for i in 0..n {
        let cl = sep.ct.container_collisions[i].loss;
        item_loss[i] += cl;
        for j in (i + 1)..n {
            let l = sep.ct.pair_collisions[(i, j)].loss;
            if l > 0.0 {
                pairs.push((i, j, l));
                item_loss[i] += l; item_loss[j] += l;
                let (a, b) = (find(&mut parent, i), find(&mut parent, j));
                if a != b { parent[a] = b; }
            }
        }
    }
    let n_pairs = pairs.len();
    // component loss = sum of pair losses (counted once) + container losses of members
    let mut comps: std::collections::BTreeMap<usize, (Vec<usize>, f32)> = Default::default();
    for i in 0..n {
        if item_loss[i] > 0.0 {
            let r = find(&mut parent, i);
            let e = comps.entry(r).or_default();
            e.0.push(i);
            e.1 += sep.ct.container_collisions[i].loss;
        }
    }
    for &(i, _, l) in &pairs { let r = find(&mut parent, i); comps.get_mut(&r).unwrap().1 += l; }
    let mut comps: Vec<(Vec<usize>, f32)> = comps.into_values().collect();
    comps.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap());
    pairs.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap());
    let pairs_j: Vec<serde_json::Value> = pairs.iter().take(200).map(|&(i, j, l)| serde_json::json!([i, j, ty[i], ty[j], l])).collect();
    let comps_j: Vec<serde_json::Value> = comps.iter().map(|(m, l)| serde_json::json!({"items": m, "types": m.iter().map(|&i| ty[i]).collect::<Vec<_>>(), "loss": l})).collect();
    let container_j: Vec<serde_json::Value> = (0..n).filter(|&i| sep.ct.container_collisions[i].loss > 0.0)
        .map(|i| serde_json::json!([i, ty[i], sep.ct.container_collisions[i].loss])).collect();
    let all_x: Vec<f32> = xy.iter().map(|p| (p.0 * 10.0).round() / 10.0).collect();
    let v = serde_json::json!({
        "event": "attempt", "attempt": attempt, "wall": wall, "evals": evals, "width": width,
        "outcome": if total_loss == 0.0 { "success" } else { "fail" }, "loss": total_loss,
        "n_pairs": n_pairs, "pairs": pairs_j, "container": container_j, "components": comps_j,
        "all_type": ty, "all_x": all_x,
        "start": serde_json::from_str::<serde_json::Value>(start_info).unwrap_or(serde_json::Value::Null),
    });
    v.to_string()
}

/// Collects all items which point of inaccessibility (POI) is contained by pk_c's shape.
fn practically_contained_items(layout: &Layout, pk_c: PItemKey) -> Vec<PItemKey> {
    let pi_c = &layout.placed_items()[pk_c];
    // Detect all collisions with the item pk_c's shape.
    let mut collector = BasicHazardCollector::new();
    layout.cde().collect_poly_collisions(pi_c.shape(), &NoFilter, &mut collector);

    // Filter out the items that have their POI contained by pk_c's shape.
    collector.iter()
        .filter_map(|(_,he)| {
            match he {
                BasicHazardEntity::PlacedItem { pk, .. } => Some(*pk),
                _ => None
            }
        })
        .filter(|pk| *pk != pk_c && !crate::is_pinned(layout.placed_items()[*pk].item().idx())) // Ensure we don't include the item itself
        .filter(|pk| {
            // Check if the POI of the item is contained by pk_c's shape
            let poi = layout.placed_items()[*pk].shape().poi();
            pi_c.shape().collides_with(&poi.center)
        })
        .collect_vec()
}
