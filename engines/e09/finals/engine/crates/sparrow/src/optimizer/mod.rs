use crate::config::*;
use crate::consts::LBF_SAMPLE_CONFIG;
use crate::optimizer::compress::compression_phase;
use crate::optimizer::explore::exploration_phase;
use crate::optimizer::lbf::LBFBuilder;
use crate::optimizer::separator::Separator;
use crate::sample::uniform_sampler::allowed_poses;
use crate::util::listener::{OptimizationPhase, ReportType, SolutionListener};
use crate::util::terminator::Terminator;
use jagua_rs::geometry::geo_enums::RotationRange;
use jagua_rs::geometry::geo_traits::TransformableFrom;
use jagua_rs::geometry::DTransformation;
use jagua_rs::probs::spp::entities::{SPInstance, SPProblem, SPSolution};
use log::info;
use rand::{Rng, SeedableRng};
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;
use jagua_rs::Instant;
use rayon::ThreadPool;
use crate::util::listener::{SeparationProgress, SeparationResult};
use crate::util::prof::ProfCounters;
use rand::rngs::Xoshiro256PlusPlus;

pub mod lbf;
pub mod separator;
mod worker;
pub mod explore;
pub mod compress;
pub mod recompress;
pub mod structure;

/// Algorithm 11 from https://doi.org/10.48550/arXiv.2509.13329
///
/// Returns a construction error if no initial solution is supplied and the
/// initial-placement heuristic cannot build one within its strip growth limit.
///
/// KAS: P1 -- now a thin wrapper around `build_start_prob` + `explore_stage` + `compress_stage`
/// (identical behaviour and identical RNG consumption order as the original).
pub fn optimize(
    instance: SPInstance,
    mut rng: Xoshiro256PlusPlus,
    sol_listener: &mut impl SolutionListener,
    terminator: &mut impl Terminator,
    expl_config: &ExplorationConfig,
    cmpr_config: &CompressionConfig,
    initial_solution: Option<&SPSolution>
) -> anyhow::Result<SPSolution> {
    let start_prob = build_start_prob(instance, &mut rng, initial_solution)?;
    let (expl_sep, final_explore_sol, _) =
        explore_stage(start_prob, &mut rng, sol_listener, terminator, expl_config, None);
    let (cmpr_sol, _) = compress_stage(expl_sep.prob, &final_explore_sol, &mut rng, sol_listener, terminator, cmpr_config, None);
    sol_listener.report(ReportType::Final, &cmpr_sol);
    Ok(cmpr_sol)
}

fn next_rng(rng: &mut Xoshiro256PlusPlus) -> Xoshiro256PlusPlus {
    Xoshiro256PlusPlus::seed_from_u64(rng.next_u64())
}

/// KAS: P1 -- builds the starting problem: LBF construction, or a restore of the supplied warm solution.
pub fn build_start_prob(
    instance: SPInstance,
    rng: &mut Xoshiro256PlusPlus,
    initial_solution: Option<&SPSolution>,
) -> anyhow::Result<SPProblem> {
    match initial_solution {
        None => {
            let builder = LBFBuilder::new(instance, next_rng(rng), LBF_SAMPLE_CONFIG)?.construct()?;
            Ok(builder.prob)
        }
        Some(init_sol) => {
            info!("[OPT] warm starting from provided initial solution");
            let mut prob = jagua_rs::probs::spp::entities::SPProblem::new(instance)?;
            prob.restore(init_sol);
            Ok(prob)
        }
    }
}

/// KAS: P1 -- exploration stage. Returns the separator (its `prob` feeds the compression stage), the last
/// (= best) feasible solution found and the profiling counters.
pub fn explore_stage(
    start_prob: SPProblem,
    rng: &mut Xoshiro256PlusPlus,
    sol_listener: &mut impl SolutionListener,
    terminator: &mut impl Terminator,
    expl_config: &ExplorationConfig,
    pool: Option<Arc<ThreadPool>>,
) -> (Separator, SPSolution, ProfCounters) {
    sol_listener.report_phase(OptimizationPhase::Exploration);
    terminator.new_timeout(expl_config.time_limit);
    let mut expl_separator = Separator::new_with_pool(start_prob, next_rng(rng), expl_config.separator_config, pool);
    let solutions = exploration_phase(&mut expl_separator, sol_listener, terminator, expl_config);
    let final_explore_sol = solutions.into_iter().last().unwrap();
    let prof = expl_separator.prof;
    (expl_separator, final_explore_sol, prof)
}

/// KAS: P1 -- compression stage, starting from `init_sol` (e.g. the exploration result or a warm start).
pub fn compress_stage(
    prob: SPProblem,
    init_sol: &SPSolution,
    rng: &mut Xoshiro256PlusPlus,
    sol_listener: &mut impl SolutionListener,
    terminator: &mut impl Terminator,
    cmpr_config: &CompressionConfig,
    pool: Option<Arc<ThreadPool>>,
) -> (SPSolution, ProfCounters) {
    sol_listener.report_phase(OptimizationPhase::Compression);
    terminator.new_timeout(cmpr_config.time_limit);
    let mut cmpr_separator = Separator::new_with_pool(prob, next_rng(rng), cmpr_config.separator_config, pool);
    let cmpr_sol = compression_phase(&mut cmpr_separator, init_sol, sol_listener, terminator, cmpr_config);
    (cmpr_sol, cmpr_separator.prof)
}

/// KAS: P8 -- plain-data (Send + Sync + Clone) layout in sparrow's own frame (f32), taken from `export()`.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct BlockLayout {
    pub strip_width: f32,
    pub items: Vec<BlockItem>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct BlockItem {
    pub item_id: u32,
    /// degrees, as exported by sparrow (CCW)
    pub rot_deg: f32,
    pub tx: f32,
    pub ty: f32,
}

impl BlockLayout {
    pub fn from_solution(sol: &SPSolution) -> Self {
        let ext = jagua_rs::probs::spp::io::export(sol, *crate::EPOCH);
        BlockLayout {
            strip_width: ext.strip_width,
            items: ext.layout.placed_items.iter().map(|p| {
                debug_assert!(!p.transformation.reflected);
                BlockItem {
                    item_id: p.item_id as u32,
                    rot_deg: p.transformation.rotation,
                    tx: p.transformation.translation.0,
                    ty: p.transformation.translation.1,
                }
            }).collect(),
        }
    }

    /// External representation (for `import_solution` / JSON output). Density is not meaningful here (0).
    pub fn to_ext(&self) -> jagua_rs::probs::spp::io::ext_repr::ExtSPSolution {
        use jagua_rs::io::ext_repr::{ExtLayout, ExtPlacedItem, ExtTransformation};
        jagua_rs::probs::spp::io::ext_repr::ExtSPSolution {
            strip_width: self.strip_width,
            layout: ExtLayout {
                container_id: 0,
                placed_items: self.items.iter().map(|i| ExtPlacedItem {
                    item_id: i.item_id as u64,
                    transformation: ExtTransformation { reflected: false, rotation: i.rot_deg, translation: (i.tx, i.ty) },
                }).collect(),
                density: 0.0,
            },
            density: 0.0,
            run_time_sec: 0,
        }
    }
}

/// KAS: P7/P8 -- statistics of one block run.
#[derive(Clone, Copy, Debug, Default)]
pub struct RunStats {
    pub explore_wall: Duration,
    pub compress_wall: Duration,
    pub n_feasible: usize,
    /// stopped early because best width <= target_width
    pub hit_target: bool,
    /// profiling counters, explore + compress summed (`evals`, `moves`, `n_iter` always filled)
    pub prof: ProfCounters,
}

/// KAS: P8 -- result of `run_block`. `trace` lists (time since start, strip width) of every improving feasible solution.
#[derive(Clone, Debug)]
pub struct BlockResult {
    pub best: BlockLayout,
    pub trace: Vec<(Duration, f32)>,
    pub stats: RunStats,
}

/// Shared best-width cell (f32 bits) used by the listener and terminator wrappers of `run_block`.
type WidthCell = Arc<AtomicU32>;

struct BlockTerminator<'a, T: Terminator> {
    inner: &'a mut T,
    best: WidthCell,
    target: Option<WidthCell>,
}

impl<T: Terminator> BlockTerminator<'_, T> {
    #[inline]
    fn target_hit(&self) -> bool {
        match &self.target {
            Some(t) => f32::from_bits(self.best.load(Ordering::Relaxed)) <= f32::from_bits(t.load(Ordering::Relaxed)),
            None => false,
        }
    }
}

impl<T: Terminator> Terminator for BlockTerminator<'_, T> {
    fn kill(&self) -> bool { self.target_hit() || self.inner.kill() }
    fn new_timeout(&mut self, timeout: Duration) { self.inner.new_timeout(timeout) }
    fn timeout_at(&self) -> Option<Instant> { self.inner.timeout_at() }
}

struct BlockListener<'a, L: SolutionListener> {
    inner: &'a mut L,
    t0: Instant,
    best: WidthCell,
    trace: Vec<(Duration, f32)>,
    best_layout: Option<BlockLayout>,
}

impl<L: SolutionListener> SolutionListener for BlockListener<'_, L> {
    fn report(&mut self, report: ReportType, solution: &SPSolution) {
        if matches!(report, ReportType::ExplFeas | ReportType::CmprFeas | ReportType::Final) {
            let w = solution.strip_width();
            if w < f32::from_bits(self.best.load(Ordering::Relaxed)) {
                self.best.store(w.to_bits(), Ordering::Relaxed);
                self.trace.push((self.t0.elapsed(), w));
                self.best_layout = Some(BlockLayout::from_solution(solution));
            }
        }
        self.inner.report(report, solution);
    }
    fn report_phase(&mut self, phase: OptimizationPhase) { self.inner.report_phase(phase) }
    fn report_separation_progress(&mut self, p: SeparationProgress) { self.inner.report_separation_progress(p) }
    fn report_separation_result(&mut self, r: SeparationResult) { self.inner.report_separation_result(r) }
    fn report_compression_progress(&mut self, s: f32) { self.inner.report_compression_progress(s) }
}

/// KAS: P1/P2/P3/P8 -- runs one block (explore stage then compress stage) in-process.
///
/// * `terminator` supplies the deadline/stop flag (it is also consulted inside `separate()`, P3a).
/// * `spec.target_width`: if set, the run stops as soon as a feasible solution with strip width <= target
///   exists (the atomic holds f32 bits and may be lowered by other jobs while this one runs, P3b).
/// * The returned `best` is always feasible (the stage functions only ever return feasible solutions).
pub fn run_block(
    instance: SPInstance,
    spec: BlockSpec,
    terminator: &mut impl Terminator,
    listener: &mut impl SolutionListener,
) -> anyhow::Result<BlockResult> {
    let mut cfg = spec.sparrow_config();
    let mut rng = Xoshiro256PlusPlus::seed_from_u64(spec.seed);
    let t0 = Instant::now();
    let best: WidthCell = Arc::new(AtomicU32::new(f32::INFINITY.to_bits()));
    let mut term = BlockTerminator { inner: terminator, best: best.clone(), target: spec.target_width.clone() };
    let mut lis = BlockListener { inner: listener, t0, best: best.clone(), trace: vec![], best_layout: None };

    let mut start_prob = build_start_prob(instance, &mut rng, spec.warm.as_ref())?;
    if spec.presep && spec.warm.is_some() {
        // KAS D8: the warm start may overlap; separate it (widening the strip by 4% per failed attempt)
        term.new_timeout(spec.explore + spec.compress);
        let mut sep = Separator::new_with_pool(start_prob, next_rng(&mut rng), cfg.expl_cfg.separator_config, spec.pool.clone());
        let mut ok = false;
        for _ in 0..24 {
            let (sol, snap) = sep.separate(&term, &mut lis);
            if snap.get_total_loss() == 0.0 { ok = true; break; }
            if term.kill() { break; }
            sep.rollback(&sol, Some(&snap));
            let w = sep.prob.strip_width() * 1.04;
            if sep.change_strip_width(w, None).is_err() { break; }
        }
        if !ok { anyhow::bail!("presep: could not separate the warm start"); }
        info!("[PRESEP] feasible start at width {:.3} after {:.2}s", sep.prob.strip_width(), t0.elapsed().as_secs_f32());
        let el = t0.elapsed();
        cfg.expl_cfg.time_limit = spec.explore.saturating_sub(el);
        cfg.cmpr_cfg.time_limit = spec.compress.saturating_sub(el.saturating_sub(spec.explore));
        start_prob = sep.prob;
    }
    let (expl_sep, final_explore_sol, p1) =
        explore_stage(start_prob, &mut rng, &mut lis, &mut term, &cfg.expl_cfg, spec.pool.clone());
    let t_expl = t0.elapsed();
    structure::log_counters("explore");
    let (cmpr_sol, p2) = compress_stage(
        expl_sep.prob, &final_explore_sol, &mut rng, &mut lis, &mut term, &cfg.cmpr_cfg, spec.pool.clone());
    structure::log_counters("compress");
    lis.report(ReportType::Final, &cmpr_sol);
    let hit_target = term.target_hit();

    let mut prof = p1;
    prof += p2;
    Ok(BlockResult {
        best: BlockLayout::from_solution(&cmpr_sol),
        stats: RunStats {
            explore_wall: t_expl,
            compress_wall: t0.elapsed() - t_expl,
            n_feasible: lis.trace.len(),
            hit_target,
            prof,
        },
        trace: lis.trace,
    })
}

/// Conservative lower bound on strip width, including the container's inset.
/// Leave relative slack for f32 rotation and bounding-box rounding near exact fits.
fn strip_width_lower_bound(prob: &SPProblem) -> f32 {
    const REL_TOL: f32 = 1e-6;
    let container = prob.layout().container().outer_cd().bbox();
    let width_inset = prob.strip_width() - container.width();
    let area: f64 = prob.instance().items.iter()
        .map(|(item, qty)| f64::from(item.shape_cd().area()) * *qty as f64)
        .sum();
    let mut width_lower_bound = (area / f64::from(container.height())) as f32 * (1.0 - REL_TOL);

    for (item, _) in &prob.instance().items {
        // ponytail: continuous rotations use only the area bound; add exact rotational bounds if this is too weak.
        // Reflected rotations are continuous exactly when unreflected ones are.
        if item.allowed_orientations().rotations() == &RotationRange::Continuous {
            continue;
        }
        let tolerance = item.shape_cd().diameter() * REL_TOL;
        let mut shape = item.shape_cd().as_ref().clone();
        // Reflected poses count too: one can be narrower than every unreflected pose.
        let item_width = allowed_poses(item)
            .filter_map(|(reflected, rotation)| {
                let pose = DTransformation::new(rotation, (0.0, 0.0)).with_reflection(reflected);
                let bbox = shape.transform_from(item.shape_cd().as_ref(), &pose.compose()).bbox();
                (bbox.height() <= container.height() + tolerance)
                    .then_some((bbox.width() - tolerance).max(0.0))
            })
            .fold(f32::INFINITY, f32::min);
        width_lower_bound = width_lower_bound.max(item_width);
    }
    width_lower_bound + width_inset
}
