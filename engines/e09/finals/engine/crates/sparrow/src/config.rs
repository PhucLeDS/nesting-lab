use crate::optimizer::separator::SeparatorConfig;
use crate::sample::search::SampleConfig;
use jagua_rs::collision_detection::CDEConfig;
use jagua_rs::geometry::fail_fast::SPSurrogateConfig;
use jagua_rs::probs::spp::entities::SPSolution;
use rayon::ThreadPool;
use std::sync::Arc;
use std::sync::atomic::AtomicU32;
use std::time::Duration;

#[derive(Debug, Clone, Copy)]
pub struct SparrowConfig {
    pub rng_seed: Option<usize>,
    pub expl_cfg: ExplorationConfig,
    pub cmpr_cfg: CompressionConfig,
    /// Configuration for the collision detection engine.
    /// See [`CDEConfig`] for more details.
    pub cde_config: CDEConfig,
    /// Defines the polygon simplification tolerance: maximum allowable inflation of items when simplifying their shape.
    /// Disabled if `None`.
    /// See [`jagua_rs::io::import::Importer::new`] for more details.
    pub poly_simpl_tolerance: Option<f32>,
    /// Defines a maximum distance and area of a concavity to be considered "narrow" (which will be closed).
    /// Disabled if `None`.
    /// See [`jagua_rs::io::import::Importer::new`] for more details.
    pub narrow_concavity_cutoff_ratio: Option<(f32, f32)>,
}

#[derive(Debug, Clone, Copy)]
pub struct ExplorationConfig {
    pub shrink_step: f32,
    pub time_limit: Duration,
    pub max_conseq_failed_attempts: Option<usize>,
    pub solution_pool_distribution_stddev: f32,
    pub separator_config: SeparatorConfig,
    pub large_item_ch_area_cutoff_percentile: f32
}

#[derive(Debug, Clone, Copy)]
pub struct CompressionConfig {
    pub shrink_range: (f32, f32),
    pub time_limit: Duration,
    pub shrink_decay: ShrinkDecayStrategy,
    pub separator_config: SeparatorConfig,
}

#[derive(Debug, Clone, Copy)]
pub enum ShrinkDecayStrategy {
    /// The shrink ratio decays linearly with time
    TimeBased,
    /// The shrink ratio decays by a fixed ratio every time it fails to compress into a feasible solution
    FailureBased(f32),
}

pub const DEFAULT_SPARROW_CONFIG: SparrowConfig = SparrowConfig {
    rng_seed: None,
    expl_cfg: ExplorationConfig {
        shrink_step: 0.001,
        time_limit: Duration::from_secs(9 * 60),
        max_conseq_failed_attempts: None,
        solution_pool_distribution_stddev: 0.25,
        separator_config: SeparatorConfig {
            iter_no_imprv_limit: 200,
            strike_limit: 3,
            log_level: log::Level::Info,
            n_workers: 3,
            sample_config: SampleConfig {
                n_container_samples: 50,
                n_focussed_samples: 25,
                n_coord_descents: 3,
            },
        },
        large_item_ch_area_cutoff_percentile: 0.75
    },
    cmpr_cfg: CompressionConfig {
        shrink_range: (0.0005, 0.00001),
        time_limit: Duration::from_secs(60),
        shrink_decay: ShrinkDecayStrategy::TimeBased,
        separator_config: SeparatorConfig {
            iter_no_imprv_limit: 100,
            strike_limit: 5,
            log_level: log::Level::Debug,
            n_workers: 3,
            sample_config: SampleConfig {
                n_container_samples: 50,
                n_focussed_samples: 25,
                n_coord_descents: 3,
            },
        },
    },
    cde_config: CDEConfig {
        item_surrogate_config: SPSurrogateConfig {
            n_pole_limits: [(64, 0.0), (16, 0.8), (8, 0.9)],
            ff_pole_area_ratio: 0.5,
        },
    },
    poly_simpl_tolerance: Some(0.001),
    narrow_concavity_cutoff_ratio: Some((0.01, 0.01)),
};


/// KAS: P4 placeholder -- pinned-item spec for LNS (not implemented; always `None`).
#[derive(Debug, Clone, Copy, Default)]
pub struct PinSpec {}

/// KAS: P2 -- everything that parametrises one in-process block run (`optimizer::run_block`).
#[derive(Clone)]
pub struct BlockSpec {
    pub seed: u64,
    /// separator workers (1 => sequential, no rayon)
    pub n_workers: usize,
    pub explore: Duration,
    pub compress: Duration,
    /// warm start (e.g. a rot180 copy of an earlier block); `None` => LBF construction
    pub warm: Option<SPSolution>,
    /// stop as soon as a feasible solution with strip width <= target exists (f32 bits, may be updated live)
    pub target_width: Option<Arc<AtomicU32>>,
    /// reserved (P4 / LNS); must be `None` for now
    pub pins: Option<Arc<PinSpec>>,
    /// optional shared rayon pool (used if `n_workers > 1`); `None` => a private pool per stage like the original
    pub pool: Option<Arc<ThreadPool>>,
    /// KAS D8: the warm start may be infeasible (overlaps allowed): separate it first (widening the strip if needed)
    /// and only then run explore/compress. The time spent counts against `explore`.
    pub presep: bool,
}

impl BlockSpec {
    pub fn new(seed: u64, n_workers: usize, explore: Duration, compress: Duration) -> Self {
        Self { seed, n_workers, explore, compress, warm: None, target_width: None, pins: None, pool: None, presep: false }
    }

    /// The `SparrowConfig` equivalent to the CLI defaults + `-e/-c/--workers/-s` overrides.
    pub fn sparrow_config(&self) -> SparrowConfig {
        let mut c = DEFAULT_SPARROW_CONFIG;
        c.rng_seed = Some(self.seed as usize);
        c.expl_cfg.time_limit = self.explore;
        c.cmpr_cfg.time_limit = self.compress;
        c.expl_cfg.separator_config.n_workers = self.n_workers.max(1);
        c.cmpr_cfg.separator_config.n_workers = self.n_workers.max(1);
        // D9 experiment knobs (env vars; absent => unchanged defaults)
        if let Ok(v) = std::env::var("KAS_SAMPLES") { // "container,focussed[,coord_descents]"
            let p: Vec<usize> = v.split(',').map(|x| x.trim().parse().unwrap()).collect();
            for sc in [&mut c.expl_cfg.separator_config.sample_config, &mut c.cmpr_cfg.separator_config.sample_config] {
                sc.n_container_samples = p[0];
                sc.n_focussed_samples = p[1];
                if let Some(&cd) = p.get(2) { sc.n_coord_descents = cd; }
            }
        }
        if let Ok(v) = std::env::var("KAS_POLES") { // "n:ratio,n:ratio,n:ratio"
            let p: Vec<(usize, f32)> = v.split(',').map(|x| { let (a, b) = x.split_once(':').unwrap(); (a.trim().parse().unwrap(), b.trim().parse().unwrap()) }).collect();
            c.cde_config.item_surrogate_config.n_pole_limits = [p[0], p[1], p[2]];
        }
        if std::env::var("KAS_NO_NARROW").is_ok() { c.narrow_concavity_cutoff_ratio = None; }
        if let Ok(v) = std::env::var("KAS_SIMPL_TOL") { c.poly_simpl_tolerance = Some(v.parse().unwrap()); }
        c
    }
}


/// V3-D17 search-modification knobs (env vars; all absent => behaviour identical to the previous default).
#[derive(Debug, Clone, Copy)]
pub struct Knobs {
    /// KAS_PEN_EXP: exponent e of the collision shape penalty (A1*A2)^e (hull areas); `None` => historical 0.25
    pub pen_exp: Option<f32>,
    /// KAS_ORDER=large|small: order in which colliding items are moved (0 = random, 1 = large first, 2 = small first)
    pub order: u8,
    /// KAS_CLONE=n: max "pose clone" candidates added per item move (M1a)
    pub clone_n: usize,
    /// KAS_ROTBIAS=n: rotations of n random same-type copies (and +180) added to the sampler's pose set (M4)
    pub rot_bias: usize,
    /// KAS_FIT=1: after each compression success push items left (exact) and fit the strip to the item extent
    pub fit: bool,
    /// KAS_JAM=1: as FIT, plus a final jam + shrink-again loop at the end of compression
    pub jam: bool,
    /// KAS_ADAPT=1: success-adaptive shrink step in compression
    pub adapt: bool,
    /// KAS_SWAPSIM=1: disruption swaps an item with a different-type item of similar size (any item, not just large)
    pub swap_sim: bool,
    /// KAS_DISRUPT_N=n: number of swaps per disruption (default 1)
    pub disrupt_n: usize,
    /// KAS_FITLOG=1: eprintln the width/extent slack at the end of compression
    pub fit_log: bool,
    /// KAS_CONTACT_FRAC=f: fraction of container samples replaced by contact-guided candidates (M6)
    pub contact_frac: f32,
    /// KAS_VOID_FRAC=f: fraction of container samples drawn inside the largest empty discs of the layout (M7)
    pub void_frac: f32,
    /// V3-D23 A: KAS_LNS=g: group ruin-and-recreate (seed piece + g nearest neighbours); 0 = off
    pub lns_n: usize,
    /// V3-D23: KAS_STRUCT_P=p: probability that a stalled compression attempt / a disruption uses a structure move (default 0.25)
    pub struct_p: f32,
    /// V3-D23: KAS_STRUCT_STALL=n: consecutive failed compression attempts before structure moves are tried (default 3)
    pub struct_stall: usize,
    /// V3-D23 B: KAS_RASTER=n: raster-map global relocation with n candidate positions; 0 = off
    pub raster_n: usize,
    /// V3-D23 B: KAS_RASTER_CELL=mm grid cell (default 8)
    pub raster_cell: f32,
    /// V3-D23: KAS_STRUCT_LOG=1: eprintln counters at the end of each stage
    pub struct_log: bool,
}

impl Knobs {
    /// probability that a disruption in exploration is a group move (exploration is "stalled" by definition)
    pub fn struct_p_expl(&self) -> f32 { std::env::var("KAS_LNS_EXPL_P").ok().and_then(|v| v.parse().ok()).unwrap_or(0.5) }
}

fn env_f(k: &str) -> Option<f32> { std::env::var(k).ok().and_then(|v| v.parse().ok()) }
fn env_u(k: &str) -> usize { std::env::var(k).ok().and_then(|v| v.parse().ok()).unwrap_or(0) }

pub fn knobs() -> &'static Knobs {
    static K: std::sync::OnceLock<Knobs> = std::sync::OnceLock::new();
    K.get_or_init(|| Knobs {
        pen_exp: env_f("KAS_PEN_EXP"),
        order: match std::env::var("KAS_ORDER").as_deref() { Ok("large") => 1, Ok("small") => 2, _ => 0 },
        clone_n: env_u("KAS_CLONE"),
        rot_bias: env_u("KAS_ROTBIAS"),
        fit: env_u("KAS_FIT") > 0 || env_u("KAS_JAM") > 0,
        jam: env_u("KAS_JAM") > 0,
        adapt: env_u("KAS_ADAPT") > 0,
        swap_sim: env_u("KAS_SWAPSIM") > 0,
        disrupt_n: env_u("KAS_DISRUPT_N").max(1),
        fit_log: env_u("KAS_FITLOG") > 0,
        contact_frac: env_f("KAS_CONTACT_FRAC").unwrap_or(0.0),
        void_frac: env_f("KAS_VOID_FRAC").unwrap_or(0.0),
        lns_n: env_u("KAS_LNS"),
        struct_p: env_f("KAS_STRUCT_P").unwrap_or(0.25),
        struct_stall: std::env::var("KAS_STRUCT_STALL").ok().and_then(|v| v.parse().ok()).unwrap_or(3),
        raster_n: env_u("KAS_RASTER"),
        raster_cell: env_f("KAS_RASTER_CELL").unwrap_or(8.0),
        struct_log: env_u("KAS_STRUCT_LOG") > 0,
    })
}
