//! The `experiment` command: one config selects where strips come from (HPFN
//! tiling, the CAD core or both) and which tools press them onto the sheet.
//! A plain HPFN config takes the same path as `solve` and nothing else.
use crate::{
    Instance, Placement, Solution,
    cad::{
        Axis, CadOptions, Clock,
        anneal::{AnnealOptions, Lane, Method, TemperingOptions},
        build::{Builder, Kit, Ladder, RowOptions, Shift, Strip, number},
        period::{self, Begun, PeriodOptions},
        relax::RelaxOptions,
        shape::{self, Shape},
    },
    engine::{self, Tuning, parse_angles, solve_strip},
    geom::{Bounds, rotate},
    io::{emit, read_instance},
    repair,
    solve::{
        After, BestStore, Options, Outcome, Search, Strategy, bounds, checked, extent,
        parse_tile_unit, run_with, solve_from,
    },
    validate::{Mode, validate},
};
use clap::ValueEnum;
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    fs,
    panic::{AssertUnwindSafe, catch_unwind},
    path::Path,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant},
};

/// `cutoffs` in the solver keeps this much for the end of a run.
const STOP_RESERVE_S: f64 = 1.5;
/// Leave the rest of the time to the final squeeze below this.
const MIN_REBUILD_LEFT_S: f64 = 5.;
/// Leave the solver's layout alone when it ends with less time than this.
const MIN_SPARE_S: f64 = 20.;
/// A search for a repeating cell shorter than this is not worth its time.
const MIN_CELL_S: f64 = 4.;
/// Strips of a repeating cell that are kept beyond the longest that fits.
const MORE_SETS: usize = 3;
/// A Sparrow result must be this much shorter to replace its strip.
const MIN_GAIN_MM: f64 = 1.;
/// Small rotations for checkers that misjudge exactly parallel edges.
const NUDGE_ANGLES: [f64; 2] = [1e-8, 1e-7];
/// For `final_nudge`, the largest that keeps every set. Tiles are 1.01 mm apart
/// and allow the first. Squeezed sheets have about 0.002 mm to spare.
const FINAL_ANGLES: [f64; 4] = [3e-6, 1e-6, 3e-7, 1e-7];

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    Hpfn,
    Cad,
    Both,
    /// A repeating cell. HPFN tiles only if there is none.
    Period,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Finish {
    Squeeze,
    Anneal,
    Sparrow,
    RelaxAnneal,
    /// The next three kinds side by side on one strip.
    Portfolio,
    /// Only as a part of `Portfolio`.
    Tempering,
}

/// What to do with the time that the plain solver leaves.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SpareTime {
    #[default]
    Off,
    Cad,
    /// Search a repeating cell.
    Period,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum CellTuning {
    #[default]
    Default,
    /// `cell_tuned` with Sparrow's own `eps` and `snd_t0`.
    Tuned,
    /// All of `cell_tuned`.
    #[serde(rename = "tuned_eps")]
    TunedEps,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SpareRules {
    /// Building time after the pattern search.
    pub cad_build_s: f64,
    pub build_threads: usize,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HpfnRules {
    pub strategy: String,
    pub cell_budget_s: f64,
    pub cell_seeds: usize,
    pub max_k: usize,
    pub tile_unit: String,
    pub cell_angles: String,
    /// Only in plans from the third study on.
    #[serde(default)]
    pub cell_pieces: Option<usize>,
    pub stall_s: f64,
    pub double: usize,
    pub double_s: f64,
    pub pitch: bool,
    pub warm: String,
    pub shrink: bool,
    pub reach_s: f64,
    pub tail_s: f64,
    pub race_s: f64,
    pub squeeze_s: f64,
    pub squeeze_max: f64,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FinishRules {
    pub squeeze_first_s: f64,
    pub repair_max_ratio_hpfn: f64,
    pub repair_min_s: f64,
    pub repair_share: f64,
    pub anneal_threads: usize,
    pub sparrow_lanes: usize,
    pub mixed_anneal_threads: usize,
    pub mixed_sparrow_lanes: usize,
}

/// Threads per kind of finishing lane.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Portfolio {
    pub relax_anneal: usize,
    pub anneal: usize,
    pub tempering: usize,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub code: String,
    pub source: Source,
    pub finish: Vec<Finish>,
    pub cad_builders: Vec<Builder>,
    pub cad_alternate: bool,
    pub forbid_sparrow: bool,
    pub threads: usize,
    pub lane_workers: usize,
    pub deadline_s: f64,
    pub stop_s: f64,
    pub repair_until_s: f64,
    pub seed: u64,
    pub hpfn: HpfnRules,
    pub finish_rules: FinishRules,
    pub cad: CadOptions,
    pub anneal: AnnealOptions,
    // Keys of the second study. Older plans do not have them.
    #[serde(default)]
    pub spare_time: SpareTime,
    #[serde(default = "along_the_sheet")]
    pub cad_axes: Vec<Axis>,
    #[serde(default)]
    pub cell_tuning: CellTuning,
    #[serde(default)]
    pub final_nudge: bool,
    pub spare: Option<SpareRules>,
    pub cell_tuned: Option<Tuning>,
    #[serde(default)]
    pub rows: RowOptions,
    pub portfolio: Option<Portfolio>,
    pub relax: Option<RelaxOptions>,
    pub tempering: Option<TemperingOptions>,
    pub period: Option<PeriodOptions>,
    /// Key of the fourth study: the config to use from the start, instead of this
    /// one, for pieces that do not suit a repeating cell.
    pub unsuited: Option<Box<Config>>,
}

fn along_the_sheet() -> Vec<Axis> {
    vec![Axis::X]
}

impl Config {
    pub fn parse(text: &str) -> Result<Self, String> {
        let text = text.trim_start_matches('\u{feff}');
        let cfg: Self = serde_json::from_str(text).map_err(|e| format!("config: {e}"))?;
        cfg.check().map_err(|e| format!("config: {e}"))?;
        Ok(cfg)
    }

    fn check(&self) -> Result<(), String> {
        use Finish::*;
        let spare = self.spare_time == SpareTime::Cad;
        let cad = matches!(self.source, Source::Cad | Source::Both) || spare;
        if self.repeats() {
            if !self.period.as_ref().is_some_and(PeriodOptions::valid) {
                return Err("a repeating cell needs valid period settings".into());
            }
            if self.finish != [Squeeze] {
                return Err("a repeating cell needs the plain squeeze finish".into());
            }
            if self.source != Source::Hpfn && self.spare_time != SpareTime::Off {
                return Err("spare_time needs the hpfn source".into());
            }
            if self.source != Source::Hpfn && self.period.as_ref().is_some_and(|p| p.from_tile) {
                return Err("from_tile needs the tiles of the hpfn source".into());
            }
        }
        if let Some(other) = &self.unsuited {
            if self.source != Source::Period || other.unsuited.is_some() {
                return Err("unsuited needs the period source, and only once".into());
            }
            other.check().map_err(|e| format!("unsuited: {e}"))?;
        }
        let known: [&[Finish]; 7] = [
            &[],
            &[Squeeze],
            &[Squeeze, Anneal],
            &[Squeeze, Sparrow],
            &[Squeeze, Anneal, Sparrow],
            &[Squeeze, RelaxAnneal],
            &[Squeeze, Portfolio],
        ];
        if !known.contains(&self.finish.as_slice()) {
            return Err(format!("unsupported finish {:?}", self.finish));
        }
        if (self.has(RelaxAnneal) || self.has(Portfolio))
            && !self.relax.as_ref().is_some_and(RelaxOptions::valid)
        {
            return Err("this finish needs valid relax settings".into());
        }
        if self.has(Portfolio) {
            let lanes = |p: &self::Portfolio| ![p.relax_anneal, p.anneal, p.tempering].contains(&0);
            if !self.portfolio.as_ref().is_some_and(lanes)
                || !self.tempering.as_ref().is_some_and(TemperingOptions::valid)
            {
                return Err("portfolio needs valid portfolio and tempering settings".into());
            }
        }
        if self.finish.is_empty() && self.source != Source::Cad {
            return Err("an empty finish needs the cad source".into());
        }
        if self.forbid_sparrow && (self.source != Source::Cad || self.has(Sparrow)) {
            return Err("forbid_sparrow needs a run without any Sparrow step".into());
        }
        let known: [&[Builder]; 4] = [
            &[Builder::Band, Builder::Left],
            &[Builder::Band],
            &[Builder::Left],
            &[Builder::Rows],
        ];
        if !known.contains(&self.cad_builders.as_slice()) {
            return Err(format!("unsupported cad_builders {:?}", self.cad_builders));
        }
        if self.cad_axes != [Axis::X] && self.cad_axes != [Axis::X, Axis::Y] {
            return Err(format!("unsupported cad_axes {:?}", self.cad_axes));
        }
        if self.cad_builders == [Builder::Rows] {
            if self.cad_axes.len() > 1 {
                return Err("rows run along the sheet only".into());
            }
            if self.rows.grid_mm != 1. || !(1..=2).contains(&self.rows.types_per_row) {
                return Err("rows need a grid of 1 mm and 1 or 2 types per row".into());
            }
        }
        if !cad && (self.cad_builders != known[0] || !self.cad_alternate || self.cad_axes.len() > 1)
        {
            return Err("CAD switches need a cad source".into());
        }
        if spare && (self.source != Source::Hpfn || self.finish.len() < 2) {
            return Err("spare_time needs the hpfn source and a heavy finish".into());
        }
        if spare
            && !(self.spare.as_ref()).is_some_and(|s| {
                s.cad_build_s.is_finite() && s.cad_build_s > 0. && s.build_threads > 0
            })
        {
            return Err("spare_time needs positive spare settings".into());
        }
        if self.cell_tuning != CellTuning::Default {
            if self.source == Source::Cad {
                return Err("cell_tuning needs HPFN tiles".into());
            }
            let positive = |t: &Tuning| {
                let counts = [
                    t.iter_no_imprv_limit,
                    t.strike_limit,
                    t.n_container_samples,
                    t.n_focussed_samples,
                ];
                let [area, depth] = t.narrow_concavity_cutoff;
                let ratios = [area, depth, t.eps, t.snd_t0];
                !counts.contains(&0) && ratios.iter().all(|x| x.is_finite() && *x > 0.)
            };
            if !self.cell_tuned.as_ref().is_some_and(positive) {
                return Err("cell_tuning needs positive cell_tuned settings".into());
            }
        }
        if self.threads == 0 || self.lane_workers == 0 {
            return Err("threads and lane_workers must be positive".into());
        }
        if (self.deadline_s - STOP_RESERVE_S - self.stop_s).abs() > 1e-9 {
            return Err("stop_s must be deadline_s - 1.5".into());
        }
        if !(self.repair_until_s > 0. && self.repair_until_s <= self.stop_s) {
            return Err("repair_until_s must be in (0, stop_s]".into());
        }
        let r = &self.finish_rules;
        let counts = [
            r.anneal_threads,
            r.sparrow_lanes,
            r.mixed_anneal_threads,
            r.mixed_sparrow_lanes,
        ];
        if counts.contains(&0) {
            return Err("finish_rules thread counts must be positive".into());
        }
        let c = &self.cad;
        let lengths = [
            c.build_until_s,
            c.build_until_squeeze_only_s,
            c.build_until_no_finish_s,
            c.rebuild_max_s,
            c.rebuild_share,
            c.sdf_mm,
            c.sdf_margin_mm,
            c.sample_mm,
            c.pattern_s_per_type,
            c.pattern_gap_mm,
            c.stamp_gap_mm,
            c.exact_gap_mm,
            c.accept_T_mm[0],
            c.accept_T_mm[1],
            c.m_start_ratio,
            c.cap_mm,
            self.anneal.gap_mm,
            self.anneal.gap_step_mm,
            self.anneal.T1_mm,
            r.squeeze_first_s,
            r.repair_min_s,
            r.repair_share,
        ];
        if !lengths
            .iter()
            .chain(&self.anneal.T0_mm)
            .all(|x| x.is_finite() && *x > 0.)
        {
            return Err("times, lengths and shares must be positive".into());
        }
        if c.grid_mm != 1. {
            return Err("grid_mm must be 1".into());
        }
        if c.poles == 0 || c.y_jitter_mm.is_empty() || self.anneal.T0_mm.is_empty() {
            return Err("poles, y_jitter_mm and T0_mm must not be empty".into());
        }
        if c.stamp_gap_mm >= c.sdf_margin_mm {
            return Err("stamp_gap_mm must be below sdf_margin_mm".into());
        }
        self.options().map(drop)
    }

    /// Does this config search a repeating cell?
    fn repeats(&self) -> bool {
        self.source == Source::Period || self.spare_time == SpareTime::Period
    }

    fn has(&self, finish: Finish) -> bool {
        self.finish.contains(&finish)
    }

    /// Lanes of one compaction attempt. A Sparrow lane has `lane_workers`
    /// threads, the others have one.
    fn heavy_lanes(&self) -> Vec<(Finish, usize)> {
        use Finish::*;
        let r = &self.finish_rules;
        match (self.finish.as_slice(), &self.portfolio) {
            ([_, Anneal, Sparrow], _) => vec![
                (Anneal, r.mixed_anneal_threads),
                (Sparrow, r.mixed_sparrow_lanes),
            ],
            ([_, Sparrow], _) => vec![(Sparrow, r.sparrow_lanes)],
            ([_, Portfolio], Some(p)) => vec![
                (RelaxAnneal, p.relax_anneal),
                (Anneal, p.anneal),
                (Tempering, p.tempering),
            ],
            ([_, kind], _) => vec![(*kind, r.anneal_threads)],
            _ => Vec::new(),
        }
    }

    /// What lane `i` of a kind does on its strip. `None` for Sparrow.
    fn method(&self, kind: Finish, i: usize) -> Option<Method> {
        let temperatures = &self.anneal.T0_mm;
        match kind {
            Finish::Anneal => Some(Method::Anneal {
                t0: temperatures[i % temperatures.len()],
            }),
            Finish::RelaxAnneal => self.relax.clone().map(Method::RelaxAnneal),
            Finish::Tempering => self.tempering.clone().map(Method::Tempering),
            _ => None,
        }
    }

    /// The HPFN switches as `solve` would get them from the command line.
    pub fn options(&self) -> Result<Options, String> {
        let h = &self.hpfn;
        Ok(Options {
            deadline: self.deadline_s,
            strategy: ValueEnum::from_str(&h.strategy, false)?,
            threads: self.threads,
            lane_workers: self.lane_workers,
            stall_secs: h.stall_s,
            cell_budget: Some(h.cell_budget_s),
            cell_seeds: h.cell_seeds,
            tile_unit: parse_tile_unit(&h.tile_unit)?,
            cell_angles: parse_angles(&h.cell_angles)?,
            cell_tuning: match self.cell_tuning {
                CellTuning::Default => None,
                CellTuning::Tuned => self.cell_tuned.map(Tuning::without_eps),
                CellTuning::TunedEps => self.cell_tuned,
            },
            max_k: h.max_k,
            cell_pieces: h.cell_pieces,
            double: h.double,
            double_secs: h.double_s,
            shrink: h.shrink,
            reach_secs: h.reach_s,
            tail_secs: h.tail_s,
            squeeze_secs: h.squeeze_s,
            squeeze_max: h.squeeze_max,
            pitch: h.pitch,
            warm: ValueEnum::from_str(&h.warm, false)?,
            race_secs: Some(h.race_s),
            ..Default::default()
        })
    }

    /// The unchanged solver: HPFN strips and squeeze only.
    fn is_plain(&self) -> bool {
        self.source == Source::Hpfn && self.finish == [Finish::Squeeze] && !self.repeats()
    }

    /// What `run_with` gets, and where the parts of this file join in.
    fn plan(&self) -> Result<(Options, After), String> {
        let mut opts = self.options()?;
        if self.is_plain() || self.spare_time != SpareTime::Off {
            return Ok((opts, After::Squeeze));
        }
        // Skip the phases of `run_with`. The step calls what it needs.
        opts.strategy = Strategy::A;
        opts.race_secs = Some(0.);
        Ok((opts, After::Shelf))
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct StripStat {
    pub m: usize,
    pub axis: Axis,
    pub from: &'static str,
    pub len_mm: f64,
}

#[derive(Clone, Debug, Serialize)]
pub struct AttemptStat {
    pub m: usize,
    pub kind: Finish,
    pub axis: Axis,
    pub from: &'static str,
    /// Along the axis: the sheet is 1500 mm long for `y`.
    pub excess_mm: f64,
    pub ok: bool,
    pub secs: f64,
}

/// The repeating cell that a run found.
#[derive(Clone, Debug, Serialize)]
pub struct PeriodStat {
    pub period_mm: f64,
    /// Share of the cloth used by the cell.
    pub density: f64,
    /// Length that each kind of sheet end takes beyond its share of the cell.
    pub ends_mm: [f64; 2],
    /// Sets of the longest strip that fits without any squeeze.
    pub n: usize,
    /// Start and end of the search, from the start of the program.
    pub from_s: f64,
    pub until_s: f64,
    /// Cells that got shorter, swaps, and those that refilled a hole instead.
    pub shortened: usize,
    pub swaps: usize,
    pub rebuilds: usize,
    /// Separations that quit early.
    pub quits: usize,
    /// Did half of the threads change to the second cell?
    pub second_cell: bool,
    /// Percent of the time for the cell.
    pub cut_sparse_pct: f64,
    pub rebuild_pct: f64,
    /// Length of the tile that the search found for itself, and how many threads
    /// started from a tile.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tile_mm: Option<f64>,
    pub tile_starts: usize,
    /// Seconds until the last thread was done with the large pieces alone, from the
    /// start of its search, and how many threads were late and started at random.
    pub large_s: f64,
    pub late_starts: usize,
    /// What the search that led to this cell began with, and whether the cell has
    /// been the second one meanwhile.
    pub begun: Begun,
    pub via_second: bool,
}

#[derive(Clone, Debug, Default, Serialize)]
pub struct Stats {
    pub code: String,
    pub n_shelf: usize,
    pub n_build: usize,
    pub t_build_s: f64,
    pub n: usize,
    pub best_s: f64,
    pub strips: Vec<StripStat>,
    pub attempts: Vec<AttemptStat>,
    pub n_tile: usize,
    /// The plain solver's result before spare time goes to the CAD core.
    pub n_hpfn: usize,
    pub t_hpfn_s: f64,
    /// Counted while strips are pressed, not during HPFN tiling.
    pub warm_dropped: u64,
    pub builder_runs: u64,
    pub sparrow_calls: u64,
    pub stop_reason: &'static str,
    /// One entry per search for a repeating cell that found one.
    pub period: Vec<PeriodStat>,
}

/// Solve one instance. `start` is the process start: every limit counts from it.
pub fn solve(inst: &Instance, cfg: &Config, start: Instant) -> Result<(Solution, Stats), String> {
    if let Some(other) = &cfg.unsuited
        && !period::suits(inst)
    {
        let (solution, mut stats) = solve(inst, other, start)?;
        stats.code.clone_from(&cfg.code);
        return Ok((solution, stats));
    }
    if cfg.forbid_sparrow {
        engine::forbid_sparrow();
    }
    let mut stats = Stats::default();
    let (opts, after) = cfg.plan()?;
    let outcome = if cfg.is_plain() {
        let outcome = solve_from(inst, &opts, start)?;
        stats.n_tile = outcome.b_n.max(outcome.shelf_n);
        stats.n_build = stats.n_tile;
        stats.t_build_s = outcome
            .trace
            .iter()
            .find(|e| e.phase == "cells_end")
            .map_or(0., |e| e.ms as f64 / 1000.);
        stats.stop_reason = "solve";
        outcome
    } else {
        let outcome = run_with(inst, &opts, start, solve_strip, after, |search, best| {
            let mut run = Run {
                cfg,
                search,
                best,
                start,
                shapes: None,
                cad: Vec::new(),
                tiled: BTreeMap::new(),
                repeated: BTreeMap::new(),
                tried: Vec::new(),
                seed: cfg.seed,
                stats: &mut stats,
            };
            if after == After::Squeeze && !run.time_to_spare() {
                return Ok(());
            }
            run.build();
            // HPFN's own cell search may drop warm starts, in H0 as well.
            let dropped = engine::warm_dropped();
            run.finish();
            run.stats.warm_dropped = engine::warm_dropped() - dropped;
            run.close();
            Ok(())
        })?;
        if after == After::Squeeze {
            stats.n_tile = outcome.b_n.max(outcome.shelf_n);
        }
        outcome
    };
    let Outcome {
        solution,
        shelf_n,
        final_n,
        best_ms,
        ..
    } = outcome;
    stats.code = cfg.code.clone();
    stats.n_shelf = shelf_n;
    stats.n = final_n;
    stats.best_s = best_ms as f64 / 1000.;
    stats.sparrow_calls = engine::sparrow_calls();
    let solution = if cfg.final_nudge {
        nudge(inst, solution, final_n)
    } else if cfg.is_plain() {
        solution
    } else {
        avoid_parallel_edges(inst, solution, final_n)
    };
    Ok((solution, stats))
}

/// Run one config on one file. The layout is written, read back and checked
/// before the statistics are written.
pub fn run_files(
    input: &Path,
    output: &Path,
    config: &Path,
    stats: &Path,
    start: Instant,
) -> Result<Stats, String> {
    let read =
        |path: &Path| fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()));
    let write = |path: &Path, text: &str| {
        fs::write(path, text).map_err(|e| format!("{}: {e}", path.display()))
    };
    let cfg = Config::parse(&read(config)?)?;
    let inst = read_instance(input)?;
    let (solution, report) = solve(&inst, &cfg, start)?;
    write(output, &emit(&inst, &solution))?;
    let check = validate(&inst, &read(output)?, Mode::Strict)?;
    if (check.n_valid, check.ne) != (report.n, 0) {
        return Err(format!(
            "written layout has {} valid and {} invalid sets, expected {}",
            check.n_valid, check.ne, report.n
        ));
    }
    let text = serde_json::to_string(&report).map_err(|e| format!("stats: {e}"))?;
    write(stats, &text)?;
    Ok(report)
}

struct Run<'a, 'o> {
    cfg: &'a Config,
    search: &'a mut Search<'o>,
    best: &'a BestStore,
    start: Instant,
    shapes: Option<Arc<Vec<Shape>>>,
    /// One entry per axis. Empty without a CAD core.
    cad: Vec<(Kit, Ladder)>,
    /// HPFN strips by set count. `None` means there is no usable one.
    tiled: BTreeMap<usize, Option<Arc<Strip>>>,
    /// The shortest strip per set count of all repeating cells.
    repeated: BTreeMap<usize, Arc<Strip>>,
    /// Strips that had a full squeeze.
    tried: Vec<Arc<Strip>>,
    seed: u64,
    stats: &'a mut Stats,
}

/// What a finishing lane sends back.
struct LaneResult {
    strip: usize,
    kind: Finish,
    /// A layout with every set that passed the strict check on the sheet.
    won: Option<(usize, Solution)>,
    /// Sparrow's shortest clean layout when it missed the sheet.
    shorter: Option<(f64, Solution)>,
}

impl Run<'_, '_> {
    fn at(&self, secs: f64) -> Instant {
        (self.start + Duration::from_secs_f64(secs)).min(self.search.stop)
    }

    fn left(&self, end: Instant) -> f64 {
        end.saturating_duration_since(Instant::now()).as_secs_f64()
    }

    fn next_seed(&mut self) -> u64 {
        self.seed += 100_000;
        self.seed
    }

    /// The plain solver just ended. Note its result, and tell whether the CAD
    /// core can still add to it.
    fn time_to_spare(&mut self) -> bool {
        self.stats.n_hpfn = self.best.n();
        self.stats.t_hpfn_s = self.start.elapsed().as_secs_f64();
        let next = self.best.n() + 1;
        if next > self.search.inst.n_max() {
            self.stats.stop_reason = "area_bound";
            return false;
        }
        if self.left(self.search.stop) < MIN_SPARE_S {
            self.stats.stop_reason = "no_time";
            return false;
        }
        // The squeeze has no random part, and it has just missed this strip.
        for strip in self.strips(next) {
            let tried = self.ratio(&strip) <= self.cfg.hpfn.squeeze_max;
            strip.squeezed.store(tried, Ordering::Relaxed);
            if tried && self.cfg.repeats() {
                self.tried.push(strip);
            }
        }
        true
    }

    fn build(&mut self) {
        let cfg = self.cfg;
        let c = &cfg.cad;
        match cfg.source {
            Source::Hpfn if cfg.spare_time == SpareTime::Cad => {
                let threads = cfg.spare.as_ref().map_or(cfg.threads, |s| s.build_threads);
                let cancel = self.search.cancel.clone();
                let clock = Clock {
                    end: self.at(cfg.repair_until_s),
                    cancel: &cancel,
                };
                self.cad = construct(&self.search.inst, cfg, threads, self.best, clock);
            }
            Source::Hpfn if cfg.spare_time == SpareTime::Period => {
                self.repeat();
            }
            Source::Period => {
                let before = self.best.n();
                self.repeat();
                if self.best.n() == before {
                    self.tile();
                }
            }
            Source::Hpfn => self.tile(),
            Source::Cad => {
                let secs = match cfg.finish.as_slice() {
                    [] => c.build_until_no_finish_s,
                    [Finish::Squeeze] => c.build_until_squeeze_only_s,
                    _ => c.build_until_s,
                };
                let end = self.at(secs);
                let cancel = self.search.cancel.clone();
                self.cad = construct(
                    &self.search.inst,
                    cfg,
                    cfg.threads,
                    self.best,
                    Clock {
                        end,
                        cancel: &cancel,
                    },
                );
            }
            Source::Both => {
                // HPFN keeps the threads of its lanes. The CAD core uses the
                // others until the tiling is done.
                let tiled = AtomicBool::new(false);
                let clock = Clock {
                    end: self.search.stop,
                    cancel: &tiled,
                };
                let spare = self.search.opts.spare_threads().max(1);
                let inst = self.search.inst.clone();
                let best = self.best;
                self.cad = thread::scope(|s| {
                    let cad = s.spawn(|| construct(&inst, cfg, spare, best, clock));
                    self.tile();
                    tiled.store(true, Ordering::Relaxed);
                    cad.join().unwrap_or_else(|_| {
                        eprintln!("hpfn: CAD construction panicked");
                        Vec::new()
                    })
                });
            }
        }
        if let Some((kit, _)) = self.cad.first() {
            self.shapes = Some(kit.shapes.clone());
        } else if cfg.heavy_lanes().iter().any(|l| l.0 != Finish::Sparrow) {
            let shapes = shape::prepare(&self.search.inst, c, cfg.threads);
            self.shapes = Some(Arc::new(shapes));
        }
        self.stats.n_build = self.best.n();
        self.stats.t_build_s = self.start.elapsed().as_secs_f64();
    }

    fn tile(&mut self) {
        match self.search.cells() {
            Ok(Some(tiling)) => {
                self.stats.n_tile = tiling.0;
                self.best.offer("cells", tiling);
            }
            Ok(None) => {}
            Err(e) => eprintln!("hpfn: tiling: {e}"),
        }
        self.best.mark("cells_end");
    }

    /// Search a repeating cell and offer the longest strip of it that fits. False
    /// if there is no time for that, or no cell.
    fn repeat(&mut self) -> bool {
        let Some(mut opts) = self.cfg.period.clone() else {
            return false;
        };
        // Shorten every step alike if less time is left than planned.
        let planned = opts.cell_s + opts.cap_s + opts.keep_s;
        let share = (self.left(self.search.stop) / planned).min(1.);
        if share * opts.cell_s < MIN_CELL_S {
            return false;
        }
        opts.cell_s *= share;
        opts.cap_s *= share;
        opts.press_more_s *= share;
        opts.tile_s *= share;
        let inst = self.search.inst.clone();
        let shapes = match &self.shapes {
            Some(shapes) => shapes.clone(),
            None => Arc::new(shape::prepare(&inst, &self.cfg.cad, opts.threads)),
        };
        self.shapes = Some(shapes.clone());
        let cancel = self.search.cancel.clone();
        let clock = Clock {
            end: self.search.stop,
            cancel: &cancel,
        };
        let seed = self.next_seed();
        let from_s = self.start.elapsed().as_secs_f64();
        let tile = opts.from_tile.then(|| self.best_tile()).flatten();
        let search = || period::find(&inst, &shapes, &opts, tile.as_ref(), seed, clock);
        let found = catch_unwind(AssertUnwindSafe(search)).unwrap_or_else(|_| {
            eprintln!("hpfn: the search for a repeating cell panicked");
            None
        });
        self.best.mark("period_end");
        let Some(repeat) = found else {
            return false;
        };
        let fit = repeat.count(inst.l);
        self.stats.period.push(PeriodStat {
            period_mm: repeat.period(),
            density: 2. * inst.set_area() / (repeat.period() * inst.w),
            ends_mm: repeat.extra(),
            n: fit,
            from_s,
            until_s: self.start.elapsed().as_secs_f64(),
            shortened: repeat.work.shortened,
            swaps: repeat.work.swaps,
            rebuilds: repeat.work.rebuilds,
            quits: repeat.work.quits,
            second_cell: repeat.work.second_cell,
            cut_sparse_pct: 100. * repeat.work.sparse,
            rebuild_pct: 100. * repeat.work.rebuild,
            tile_mm: repeat.tile_mm,
            tile_starts: repeat.work.tile_starts,
            large_s: repeat.work.large_s,
            late_starts: repeat.work.late_starts,
            begun: repeat.origin.begun,
            via_second: repeat.origin.second,
        });
        // Keep the shortest strip of every count that may still be of use.
        let first = (self.best.n() + 1).max(fit.saturating_sub(1));
        for m in first..=(fit + MORE_SETS).min(inst.n_max()) {
            let old = self.repeated.get(&m).map_or(f64::INFINITY, |old| old.len);
            if let Some((len, placed)) = repeat.strip(m).filter(|strip| strip.0 < old) {
                let sol = number(&inst, &shapes, &placed);
                let strip = Strip::new(m, Axis::X, "period", len, sol);
                self.repeated.insert(m, Arc::new(strip));
            }
        }
        let fits = |strip: &&Arc<Strip>| strip.len <= inst.l;
        for strip in self.repeated.values().rev().filter(fits) {
            if offer_strip(&inst, self.best, strip) {
                break;
            }
        }
        true
    }

    /// The shortest HPFN tile with one set, if it passes the strict check.
    fn best_tile(&self) -> Option<Solution> {
        let inst = &self.search.inst;
        let tile = self.search.cells.warm_tiling(inst, 1)?;
        let (n, tile) = checked(inst, tile).ok()?;
        (n == 1).then_some(tile)
    }

    /// Missing length along the axis of the strip.
    fn excess(&self, strip: &Strip) -> f64 {
        strip.len - strip.axis.length(&self.search.inst)
    }

    fn ratio(&self, strip: &Strip) -> f64 {
        self.excess(strip) / strip.len
    }

    /// Strips of `m` sets, shortest first relative to their sheets.
    fn strips(&mut self, m: usize) -> Vec<Arc<Strip>> {
        let mut found = Vec::new();
        if self.cfg.source != Source::Cad {
            if !self.tiled.contains_key(&m) {
                let strip = self.tiling(m);
                self.tiled.insert(m, strip);
            }
            found.extend(self.tiled[&m].clone());
        }
        found.extend(self.cad.iter().filter_map(|(_, ladder)| ladder.get(m)));
        found.extend(self.repeated.get(&m).cloned());
        let share = |s: &Strip| s.len / s.axis.length(&self.search.inst);
        found.sort_by(|a, b| share(a).total_cmp(&share(b)));
        found
    }

    fn tiling(&self, m: usize) -> Option<Arc<Strip>> {
        let mut sol = self.search.cells.warm_tiling(&self.search.inst, m)?;
        let (lo, hi) = extent(&self.search.inst, &sol);
        for p in &mut sol.placements {
            p.tx -= lo;
        }
        let strip = Strip::new(m, Axis::X, "hpfn", hi - lo, sol);
        (self.ratio(&strip) <= self.cfg.finish_rules.repair_max_ratio_hpfn).then(|| Arc::new(strip))
    }

    fn finish(&mut self) {
        let cfg = self.cfg;
        self.stats.stop_reason = "time";
        if cfg.finish.is_empty() {
            return;
        }
        if cfg.finish != [Finish::Squeeze] {
            self.compact();
        }
        self.squeeze_last();
        // Use what time is left for another cell.
        while cfg.repeats()
            && self.best.n() < self.search.inst.n_max()
            && self.left(self.search.stop) >= MIN_SPARE_S
            && self.repeat()
        {
            self.squeeze_last();
        }
        self.best.mark("squeeze_end");
        // Only the last target matters: earlier misses were overcome.
        let next = self.best.n() + 1;
        if next > self.search.inst.n_max() {
            self.stats.stop_reason = "area_bound";
        } else if self.cad.is_empty() && self.strips(next).is_empty()
            || cfg.finish == [Finish::Squeeze] && self.left(self.search.stop) > 0.
        {
            self.stats.stop_reason = "no_strip";
        }
    }

    fn close(&mut self) {
        let mut strips: Vec<_> = self.tiled.values().flatten().cloned().collect();
        let next = self.repeated.range(self.best.n()..);
        strips.extend(next.map(|(_, strip)| strip.clone()).take(2));
        for (_, ladder) in &self.cad {
            strips.extend(ladder.strips());
            self.stats.builder_runs += ladder.runs();
        }
        self.stats.strips = strips
            .iter()
            .map(|s| StripStat {
                m: s.m,
                axis: s.axis,
                from: s.from,
                len_mm: s.len,
            })
            .collect();
    }

    /// The compaction loop shared by all codes with annealing or Sparrow.
    fn compact(&mut self) {
        let end = self.at(self.cfg.repair_until_s);
        let rules = &self.cfg.finish_rules;
        while self.left(end) > 0. {
            let m = self.best.n() + 1;
            if m > self.search.inst.n_max() {
                break;
            }
            let strips = self.strips(m);
            let mut open = open_strips(&strips, |s| self.ratio(s) <= rules.repair_max_ratio_hpfn);
            if open.is_empty() {
                if !self.cad.is_empty() {
                    if self.left(end) < MIN_REBUILD_LEFT_S {
                        break;
                    }
                    self.rebuild(m, end);
                    continue;
                }
                if strips.is_empty() {
                    break;
                }
                // HPFN strips are fixed, so try them again with new seeds.
                for s in &strips {
                    s.failed.store(false, Ordering::Relaxed);
                }
                open = strips;
            }
            let first = open[0].clone();
            if self.excess(&first) <= 0. {
                if !offer_strip(&self.search.inst, self.best, &first) {
                    first.failed.store(true, Ordering::Relaxed);
                }
                continue;
            }
            if self.ratio(&first) <= self.cfg.hpfn.squeeze_max
                && !first.squeezed.load(Ordering::Relaxed)
                && self.squeeze(&first, rules.squeeze_first_s, end)
            {
                continue;
            }
            open.truncate(2);
            let left = self.left(end);
            let budget = left.min(rules.repair_min_s.max(rules.repair_share * left));
            if budget > 0. {
                self.heavy(&open, budget, end);
            }
        }
    }

    fn rebuild(&mut self, m: usize, end: Instant) {
        let cfg = self.cfg;
        let secs = cfg
            .cad
            .rebuild_max_s
            .min(cfg.cad.rebuild_share * self.left(end));
        let seed = self.next_seed();
        let cancel = self.search.cancel.clone();
        let fits = |strip: &Strip| offer_strip(&self.search.inst, self.best, strip);
        Shift {
            cad: &self.cad,
            clock: Clock {
                end: end.min(Instant::now() + Duration::from_secs_f64(secs)),
                cancel: &cancel,
            },
            only: Some(m),
            fits: &fits,
        }
        .run(cfg.threads, &cfg.cad_builders, seed);
    }

    fn squeeze(&mut self, strip: &Strip, secs: f64, end: Instant) -> bool {
        let begin = Instant::now();
        let end = end.min(begin + Duration::from_secs_f64(secs));
        strip.squeezed.store(true, Ordering::Relaxed);
        let sol = strip.sol.clone();
        let bold = self.cfg.period.as_ref().is_some_and(|p| p.bold_press);
        let ok = self
            .search
            .squeeze_strip(self.best, strip.m, strip.axis, sol, end, 0, bold);
        self.stats.attempts.push(AttemptStat {
            m: strip.m,
            kind: Finish::Squeeze,
            axis: strip.axis,
            from: strip.from,
            excess_mm: self.excess(strip),
            ok,
            secs: begin.elapsed().as_secs_f64(),
        });
        ok
    }

    /// Squeeze strips of the next count until the search ends, shortest first.
    /// The squeeze has no random part, so no strip is worth a second full run.
    fn squeeze_last(&mut self) {
        let end = self.search.stop;
        while self.left(end) > 0. {
            let m = self.best.n() + 1;
            let max = self.cfg.hpfn.squeeze_max;
            let strips = self.strips(m);
            let next = strips
                .iter()
                .filter(|s| self.ratio(s) <= max && !self.tried.iter().any(|t| Arc::ptr_eq(s, t)))
                .min_by_key(|s| s.squeezed.load(Ordering::Relaxed));
            let Some(strip) = next.filter(|_| m <= self.search.inst.n_max()) else {
                break;
            };
            let strip = strip.clone();
            self.tried.push(strip.clone());
            self.squeeze(&strip, self.cfg.hpfn.squeeze_s, end);
        }
    }

    /// All finishing lanes on one strip, or half of each kind on each of two. A
    /// win ends all other lanes.
    fn heavy(&mut self, strips: &[Arc<Strip>], budget: f64, limit: Instant) {
        let cfg = self.cfg;
        let rules = &cfg.finish_rules;
        let begin = Instant::now();
        let end = limit.min(begin + Duration::from_secs_f64(budget));
        let kinds = cfg.heavy_lanes();
        // A strip without a lane would count as failed. A portfolio stays
        // together on one strip.
        let most = match cfg.has(Finish::Portfolio) {
            true => 1,
            false => kinds.iter().map(|k| k.1).max().unwrap_or(0),
        };
        let strips = &strips[..strips.len().min(most)];
        let seed = self.next_seed();
        let cancel = Arc::new(AtomicBool::new(false));
        let (tx, rx) = mpsc::channel();
        let spawn = |work: Box<dyn FnOnce() -> LaneResult + Send>| {
            let sender = tx.clone();
            thread::spawn(move || {
                let _ = sender.send(catch_unwind(AssertUnwindSafe(work)));
            });
        };
        let lanes = kinds
            .iter()
            .flat_map(|&(k, count)| (0..count).map(move |i| (k, i)));
        for (lane, (kind, i)) in lanes.enumerate() {
            let strip = i % strips.len();
            let from = strips[strip].clone();
            let inst = self.search.inst.clone();
            let cancel = cancel.clone();
            if let Some(method) = cfg.method(kind, i / strips.len()) {
                let (m, axis) = (from.m, from.axis);
                let lane = Lane {
                    inst: axis.sheet(&inst),
                    shapes: self.shapes.clone().expect("shapes were prepared"),
                    strip: from,
                    opts: cfg.anneal.clone(),
                    method,
                    seed: seed + lane as u64,
                    end,
                    cancel,
                };
                spawn(Box::new(move || {
                    let check = |sol| checked(&inst, axis.restore(&inst, sol));
                    let won = lane.run(|sol| check(sol).ok().filter(|c| c.0 == m));
                    if won.is_some() {
                        lane.cancel.store(true, Ordering::Release);
                    }
                    LaneResult {
                        strip,
                        kind,
                        won,
                        shorter: None,
                    }
                }));
                continue;
            }
            let workers = cfg.lane_workers;
            let seed = seed + 1000 + i as u64;
            spawn(Box::new(move || {
                let sheet = from.axis.sheet(&inst);
                let result = repair::compact(&sheet, &from, workers, seed, end, cancel.clone());
                let (mut won, mut shorter) = (None, None);
                match result {
                    Ok(r) => {
                        let sol = Solution {
                            placements: r.placements,
                        };
                        if r.length <= sheet.l {
                            let sol = from.axis.restore(&inst, sol);
                            won = checked(&inst, sol).ok().filter(|c| c.0 == from.m);
                        } else {
                            shorter = Some((r.length, sol));
                        }
                    }
                    Err(e) => eprintln!("hpfn: repair lane {i}: {e}"),
                }
                if won.is_some() {
                    cancel.store(true, Ordering::Release);
                }
                LaneResult {
                    strip,
                    kind,
                    won,
                    shorter,
                }
            }));
        }
        drop(tx);
        let mut winner = None;
        let mut shorter: Vec<Option<(f64, Solution)>> = strips.iter().map(|_| None).collect();
        for remaining in (1..=kinds.iter().map(|k| k.1).sum::<usize>()).rev() {
            let wait = self
                .search
                .drain_until
                .saturating_duration_since(Instant::now());
            let Ok(result) = rx.recv_timeout(wait) else {
                eprintln!("hpfn: {remaining} finishing lane(s) still draining at I/O cutoff");
                break;
            };
            let Ok(result) = result else {
                eprintln!("hpfn: a finishing lane panicked");
                continue;
            };
            if let Some(layout) = result.won
                && self.best.offer("repair", layout)
            {
                winner = Some((result.strip, result.kind));
            }
            let slot = &mut shorter[result.strip];
            if let Some(found) = result.shorter
                && slot.as_ref().is_none_or(|s| found.0 < s.0)
            {
                *slot = Some(found);
            }
        }
        cancel.store(true, Ordering::Release);
        let secs = begin.elapsed().as_secs_f64();
        for (i, strip) in strips.iter().enumerate() {
            for &(kind, lanes) in &kinds {
                if lanes > i {
                    self.stats.attempts.push(AttemptStat {
                        m: strip.m,
                        kind,
                        axis: strip.axis,
                        from: strip.from,
                        excess_mm: self.excess(strip),
                        ok: winner == Some((i, kind)),
                        secs,
                    });
                }
            }
        }
        if winner.is_some() {
            return;
        }
        for (strip, found) in strips.iter().zip(shorter) {
            strip.failed.store(true, Ordering::Relaxed);
            let Some((len, sol)) = found.filter(|f| f.0 < strip.len - MIN_GAIN_MM) else {
                continue;
            };
            // The shorter layout takes the place of its strip and counts as new.
            let new = Arc::new(Strip::new(strip.m, strip.axis, strip.from, len, sol));
            if strip.from == "hpfn" {
                self.tiled.insert(strip.m, Some(new.clone()));
            } else if let Some((_, l)) = self.cad.iter().find(|(k, _)| k.axis == strip.axis) {
                l.keep(new.clone());
            }
            if self.ratio(&new) <= cfg.hpfn.squeeze_max
                && self.left(limit) > 0.
                && self.squeeze(&new, rules.squeeze_first_s, limit)
            {
                return;
            }
        }
    }
}

/// What to press next: the HPFN strip and one CAD strip, unless they failed.
/// Of two axes, the one with less to press goes first. The other one follows
/// only if it is `close`: building again is the better use of the time.
fn open_strips(strips: &[Arc<Strip>], close: impl Fn(&Strip) -> bool) -> Vec<Arc<Strip>> {
    let open = |s: &Strip| !s.failed.load(Ordering::Relaxed);
    let mut cad = strips.iter().filter(|s| s.from != "hpfn");
    let first = cad.next().filter(|s| open(s));
    let cad = first.or_else(|| cad.find(|s| open(s) && close(s)));
    let next = |s: &Arc<Strip>| match s.from {
        "hpfn" => open(s),
        _ => cad.is_some_and(|c| Arc::ptr_eq(c, s)),
    };
    strips.iter().filter(|s| next(s)).cloned().collect()
}

/// Offer a strip that already fits. Losing a set in the check is a miss.
fn offer_strip(inst: &Instance, best: &BestStore, strip: &Strip) -> bool {
    strip.m > best.n()
        && checked(inst, strip.axis.restore(inst, strip.sol.clone()))
            .is_ok_and(|layout| layout.0 == strip.m && best.offer("strip", layout))
}

/// Prepare the pieces and build strips on every axis until the clock runs out.
/// Empty when some piece is too wide for the sheet in every tried angle.
fn construct(
    inst: &Arc<Instance>,
    cfg: &Config,
    threads: usize,
    best: &BestStore,
    mut clock: Clock,
) -> Vec<(Kit, Ladder)> {
    let shapes = Arc::new(shape::prepare(inst, &cfg.cad, threads));
    let sheets: Vec<_> = (cfg.cad_axes.iter())
        .map(|axis| (*axis, axis.sheet(inst)))
        .collect();
    let kits = Kit::new(
        &sheets,
        shapes,
        &cfg.cad,
        &cfg.rows,
        cfg.cad_alternate,
        threads,
        cfg.seed,
        clock,
    );
    best.mark("patterns_end");
    if !kits.iter().all(Kit::feasible) {
        return Vec::new();
    }
    let cad: Vec<_> = kits
        .into_iter()
        .map(|kit| {
            let ladder = Ladder::new(&kit);
            (kit, ladder)
        })
        .collect();
    if let (SpareTime::Cad, Some(spare)) = (cfg.spare_time, &cfg.spare) {
        let end = Instant::now() + Duration::from_secs_f64(spare.cad_build_s);
        clock.end = clock.end.min(end);
        // Only layouts with more sets than the solver's are of any use.
        cad.iter().for_each(|(_, ladder)| ladder.reached(best.n()));
    }
    let fits = |strip: &Strip| offer_strip(inst, best, strip);
    Shift {
        cad: &cad,
        clock,
        only: None,
        fits: &fits,
    }
    .run(threads, &cfg.cad_builders, cfg.seed);
    best.mark("build_end");
    cad
}

/// Some checkers misjudge exactly parallel edges. When only the checker mode
/// complains, turn every piece by its own tiny angle.
fn avoid_parallel_edges(inst: &Instance, sol: Solution, n: usize) -> Solution {
    let faulty = |sol: &Solution| {
        validate(inst, &emit(inst, sol), Mode::Checker).is_ok_and(|report| report.ne > 0)
    };
    if !faulty(&sol) {
        return sol;
    }
    for angle in NUDGE_ANGLES {
        if let Ok((count, turned)) = checked(inst, turn_pieces(inst, &sol, angle))
            && count == n
            && !faulty(&turned)
        {
            return turned;
        }
    }
    sol
}

/// A precaution, not a contest rule. The organizers' page, which is only a demo,
/// counted 26 violations and 0 sets on a valid sheet with exactly parallel edges
/// and gaps of at least 1.02 mm: still 26 after turns of up to 1e-8 rad, 3 after
/// 1e-7 and none after 1e-6 (2026-12-24). Turn every piece, whatever our own
/// check says, unless that costs a set.
fn nudge(inst: &Instance, sol: Solution, n: usize) -> Solution {
    let turns = spread(inst, &sol);
    for angle in FINAL_ANGLES {
        let turned = turn_each(inst, &sol, |i| angle * turns[i]);
        if let Ok((count, turned)) = checked(inst, turned)
            && count == n
        {
            return turned;
        }
    }
    sol
}

/// One number in -1..1 per piece. Pieces less than 20 mm apart get numbers at
/// least 0.1 apart where 40 draws allow it. A regular sequence would not do:
/// it can repeat with the period of the tiles.
fn spread(inst: &Instance, sol: &Solution) -> Vec<f64> {
    let mut state = 1u64;
    let mut draw = || {
        // SplitMix64
        state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        (z ^ (z >> 31)) as f64 / u64::MAX as f64 * 2. - 1.
    };
    let mut boxes: Vec<Bounds> = Vec::with_capacity(sol.placements.len());
    let mut turns: Vec<f64> = Vec::with_capacity(sol.placements.len());
    for (i, p) in sol.placements.iter().enumerate() {
        let b = bounds(inst, p);
        let here = Bounds {
            lo: [b.lo[0] + p.tx, b.lo[1] + p.ty],
            hi: [b.hi[0] + p.tx, b.hi[1] + p.ty],
        };
        // Tiles are stored one after the other, so older pieces are far away.
        let near: Vec<f64> = (i.saturating_sub(3000)..i)
            .filter(|&j| here.distance2(boxes[j]) < 400.)
            .map(|j| turns[j])
            .collect();
        let mut best = (-1., 0.);
        for _ in 0..40 {
            let turn = draw();
            let room = near.iter().map(|t| (turn - t).abs()).fold(2., f64::min);
            if room > best.0 {
                best = (room, turn);
            }
            if room >= 0.1 {
                break;
            }
        }
        boxes.push(here);
        turns.push(best.1);
    }
    turns
}

/// Turn piece `i` about its centroid by a different angle near `angle` and
/// move it back inside when a corner leaves the sheet.
pub fn turn_pieces(inst: &Instance, sol: &Solution, angle: f64) -> Solution {
    let count = sol.placements.len() as f64;
    turn_each(inst, sol, |i| angle * (0.5 + (i + 1) as f64 / (count + 1.)))
}

fn turn_each(inst: &Instance, sol: &Solution, turn: impl Fn(usize) -> f64) -> Solution {
    let placements = sol.placements.iter().enumerate().map(|(i, p)| {
        let center = shape::center(&inst.types[p.type_idx]);
        let theta = p.theta + turn(i);
        let [x, y] = rotate(center, p.theta.sin_cos());
        let [u, v] = rotate(center, theta.sin_cos());
        let mut p = Placement {
            theta,
            tx: p.tx + x - u,
            ty: p.ty + y - v,
            ..*p
        };
        let b = bounds(inst, &p);
        p.tx = p.tx.min(inst.l - b.hi[0]).max(-b.lo[0]);
        p.ty = p.ty.min(inst.w - b.hi[1]).max(-b.lo[1]);
        p
    });
    Solution {
        placements: placements.collect(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::io::parse_instance;

    /// Two rows of 40 x 40 squares, one per set, `gap` apart along the sheet.
    fn squares(gaps: &[f64]) -> (Instance, Strip) {
        let inst = parse_instance(
            r#"{"L":500,"W":100,"pieces":[{"id":"s","quantity":1,"vertices":[[0,0],[40,0],[40,40],[0,40]]}]}"#,
        )
        .unwrap();
        let mut x = 0.5;
        let mut placements = Vec::new();
        for (i, gap) in gaps.iter().enumerate() {
            for ty in [1., 45.] {
                placements.push(Placement {
                    type_idx: 0,
                    set_id: 0,
                    theta: 0.,
                    tx: x,
                    ty: ty + if ty > 1. { 0. } else { i as f64 * 1e-3 },
                });
            }
            x += 40. + gap;
        }
        for (i, p) in placements.iter_mut().enumerate() {
            p.set_id = i as u32 + 1;
        }
        let sol = Solution { placements };
        let len = extent(&inst, &sol).1;
        let m = 2 * gaps.len();
        (inst, Strip::new(m, Axis::X, "band", len, sol))
    }

    const PLAN_W2: &str = include_str!("../bench/plan_w2_4cpu.json");

    fn configs(plan: &str) -> Vec<Config> {
        let plan: serde_json::Value = serde_json::from_str(plan).unwrap();
        let codes = plan["codes"].as_array().unwrap().iter();
        codes
            .filter(|c| c["exe"] == "new")
            .map(|code| {
                let mut cfg = plan["common_config"].clone();
                cfg["code"] = code["id"].clone();
                for (k, v) in code["config"].as_object().unwrap() {
                    cfg[k] = v.clone();
                }
                Config::parse(&cfg.to_string()).unwrap()
            })
            .collect()
    }

    fn config(code: &str) -> Config {
        let all = configs(PLAN_W2);
        all.into_iter().find(|c| c.code == code).unwrap()
    }

    #[test]
    fn nudge_turns_neighbours_apart_and_keeps_every_set() {
        let (inst, strip) = squares(&[1.5; 8]);
        let turned = nudge(&inst, strip.sol.clone(), strip.m);
        assert_eq!(checked(&inst, turned.clone()).unwrap().0, strip.m);
        let turns: Vec<f64> = turned.placements.iter().map(|p| p.theta).collect();
        assert_eq!(turns.len(), strip.m);
        assert!(turns.iter().all(|t| *t != 0. && t.abs() <= 3e-6));
        // Two rows: piece `i` faces `i + 1` in its column and `i + 2` in its row.
        for (i, t) in turns.iter().enumerate() {
            let mates = [(i % 2 == 0).then_some(i + 1), Some(i + 2)];
            for mate in mates.into_iter().flatten().filter(|&j| j < turns.len()) {
                assert!((t - turns[mate]).abs() >= 2.9e-7, "{i} and {mate}");
            }
        }
    }

    #[test]
    fn every_thread_count_comes_from_the_config() {
        for (plan, threads, workers) in [
            (include_str!("../tests/experiment_configs.json"), 8, 2),
            (include_str!("../bench/plan_v5_4cpu.json"), 4, 1),
            (include_str!("../bench/plan_smoke_4cpu.json"), 4, 1),
            (PLAN_W2, 4, 1),
            (include_str!("../bench/plan_w2_smoke_4cpu.json"), 4, 1),
        ] {
            for cfg in configs(plan) {
                let opts = cfg.options().unwrap();
                assert_eq!((opts.threads, opts.lane_workers), (threads, workers));
                // Three HPFN lanes. The CAD core gets the rest while they run.
                assert_eq!(opts.spare_threads(), threads - 3 * workers);
                let threads_of = |&(kind, count): &(Finish, usize)| match kind {
                    Finish::Sparrow => count * cfg.lane_workers,
                    _ => count,
                };
                let used: usize = cfg.heavy_lanes().iter().map(threads_of).sum();
                let expected = if cfg.finish.len() > 1 { threads } else { 0 };
                assert_eq!(used, expected, "{}", cfg.code);
                if cfg.spare_time == SpareTime::Cad {
                    assert_eq!(cfg.spare.unwrap().build_threads, threads);
                }
            }
        }
    }

    #[test]
    fn spare_time_codes_start_with_the_plain_solver() {
        let plain = config("HR").plan().unwrap();
        for code in ["PA", "PX", "PY"] {
            let plan = config(code).plan().unwrap();
            assert_eq!(format!("{plan:?}"), format!("{plain:?}"), "{code}");
        }
        // The tuned codes differ by their Sparrow settings only.
        for (code, ratio) in [("HT", 0.01), ("HE", 0.005)] {
            let (mut tuned, after) = config(code).plan().unwrap();
            let tuning = tuned.cell_tuning.take().unwrap();
            assert_eq!((tuning.iter_no_imprv_limit, tuning.strike_limit), (100, 2));
            assert_eq!([tuning.eps, tuning.snd_t0], [ratio; 2]);
            assert_eq!(format!("{:?}", (tuned, after)), format!("{plain:?}"));
        }
        for code in ["MA", "TM", "CA", "CS", "CY"] {
            let (opts, after) = config(code).plan().unwrap();
            assert_eq!((opts.strategy, after), (Strategy::A, After::Shelf));
        }
    }

    #[test]
    fn a_repeating_cell_follows_the_plain_solver_or_stands_alone() {
        let plain = config("HE").plan().unwrap();
        let mut cfg = config("HE");
        cfg.spare_time = SpareTime::Period;
        assert!(cfg.check().is_err(), "no settings");
        cfg.period = Some(PeriodOptions::default());
        cfg.check().unwrap();
        assert!(!cfg.is_plain());
        assert_eq!(format!("{:?}", cfg.plan().unwrap()), format!("{plain:?}"));

        cfg.source = Source::Period;
        assert!(cfg.check().is_err(), "both at once");
        cfg.spare_time = SpareTime::Off;
        cfg.check().unwrap();
        let (opts, after) = cfg.plan().unwrap();
        assert_eq!((opts.strategy, after), (Strategy::A, After::Shelf));
        cfg.finish.push(Finish::Anneal);
        assert!(cfg.check().is_err(), "a heavy finish");
    }

    #[test]
    fn a_run_on_repeating_cells_ends_in_a_checked_layout() {
        let inst = parse_instance(
            r#"{"L":2000,"W":400,"pieces":[{"id":"a","quantity":2,"vertices":[[0,0],[190,0],[0,250]]}]}"#,
        )
        .unwrap();
        let plain = PeriodOptions {
            threads: 2,
            cell_s: 5.,
            run_s: 5.,
            cap_s: 1.,
            keep_s: 3.,
            ..Default::default()
        };
        let all = PeriodOptions {
            patience: 35,
            strikes: 1,
            quit_behind: true,
            samples: 0.35,
            use_rest: true,
            press_more_s: 0.5,
            bold_press: true,
            share_from: 0.3,
            explore: 0.9,
            step: 0.002,
            spread: 0.5,
            raise: 0.3,
            decay: 0.9,
            keep: 2,
            coarse: 2.,
            reach_mm: 500.,
            quick_ends: true,
            quick_moves: true,
            quick_polish: true,
            big_first: 0.25,
            tile_s: 1.,
            size_cuts: 5,
            dense: 0.9,
            ..plain.clone()
        };
        thread::scope(|s| {
            for period in [plain, all] {
                let inst = &inst;
                s.spawn(move || {
                    let mut cfg = config("HE");
                    cfg.source = Source::Period;
                    cfg.period = Some(period);
                    (cfg.deadline_s, cfg.stop_s, cfg.repair_until_s) = (14.5, 13., 13.);
                    cfg.check().unwrap();
                    let start = Instant::now();
                    let (sol, stats) = solve(inst, &cfg, start).unwrap();
                    assert!(start.elapsed() < Duration::from_secs_f64(14.5));
                    assert_eq!(checked(inst, sol).unwrap().0, stats.n);
                    let cell = &stats.period[0];
                    assert!(cell.n > 0 && stats.n >= cell.n && stats.n >= stats.n_shelf);
                    assert!(cell.density > 0.5 && cell.density < 1.);
                });
            }
        });
    }

    /// A second cell has less time than planned, down to the last seconds.
    #[test]
    fn a_short_run_scales_all_steps_of_a_cell() {
        let inst = parse_instance(
            r#"{"L":2000,"W":400,"pieces":[{"id":"a","quantity":2,"vertices":[[0,0],[190,0],[0,250]]}]}"#,
        )
        .unwrap();
        let mut cfg = config("HE");
        cfg.source = Source::Period;
        cfg.period = Some(PeriodOptions {
            threads: 2,
            cell_s: 82.,
            run_s: 82.,
            cap_s: 18.,
            keep_s: 6.,
            use_rest: true,
            press_more_s: 14.,
            tile_s: 20.,
            ..Default::default()
        });
        (cfg.deadline_s, cfg.stop_s, cfg.repair_until_s) = (9.5, 8., 8.);
        let start = Instant::now();
        let (sol, stats) = solve(&inst, &cfg, start).unwrap();
        assert!(start.elapsed() < Duration::from_secs_f64(9.5));
        assert_eq!(checked(&inst, sol).unwrap().0, stats.n);
        assert!(!stats.period.is_empty(), "no panic on the way");
        assert!(stats.period[0].tile_mm.is_some());
    }

    /// The combined codes get the tiles of HT or HE and all else from their base.
    #[test]
    fn combined_codes_differ_from_their_base_by_one_setting() {
        for (code, base, tiles) in [
            ("TM", "MA", "HT"),
            ("TP", "PA", "HT"),
            ("PZ", "PA", "HT"),
            ("PE", "PA", "HE"),
        ] {
            let (mut cfg, mut base, tiles) = (config(code), config(base), config(tiles));
            let tuning = tiles.options().unwrap().cell_tuning;
            assert!(tuning.is_some());
            assert_eq!(cfg.cell_tuning, tiles.cell_tuning, "{code}");
            let (mut opts, after) = cfg.plan().unwrap();
            assert_eq!(opts.cell_tuning.take(), tuning, "{code}");
            let plan = base.plan().unwrap();
            assert_eq!(format!("{:?}", (opts, after)), format!("{plan:?}"));

            cfg.cell_tuning = CellTuning::Default;
            if code == "PZ" {
                assert_eq!(cfg.finish, [Finish::Squeeze, Finish::Portfolio]);
                cfg.finish.clone_from(&base.finish);
            }
            base.code = code.into();
            assert_eq!(format!("{cfg:?}"), format!("{base:?}"));
        }
    }

    #[test]
    fn the_second_axis_is_pressed_only_when_it_is_close() {
        let strip = |axis, from, len| Arc::new(Strip::new(9, axis, from, len, Solution::default()));
        // Shortest first relative to 6000 and 1500 mm, as `strips` sorts them.
        let y = strip(Axis::Y, "left", 1530.);
        let tiled = strip(Axis::X, "hpfn", 6180.);
        let x = strip(Axis::X, "band", 6300.);
        let all = [y.clone(), tiled.clone(), x.clone()];
        let from = |close: bool| -> Vec<_> {
            let open = open_strips(&all, |_| close);
            open.iter().map(|s| (s.axis, s.from)).collect()
        };
        assert_eq!(from(true), [(Axis::Y, "left"), (Axis::X, "hpfn")]);
        y.failed.store(true, Ordering::Relaxed);
        assert_eq!(from(true), [(Axis::X, "hpfn"), (Axis::X, "band")]);
        assert_eq!(from(false), [(Axis::X, "hpfn")]);
        tiled.failed.store(true, Ordering::Relaxed);
        x.failed.store(true, Ordering::Relaxed);
        assert!(from(true).is_empty());
    }

    #[test]
    fn a_strip_that_loses_a_set_in_the_check_is_a_miss() {
        let start = Instant::now();
        let (inst, good) = squares(&[1.002, 1.002, 1.002]);
        let best = BestStore::new(start, 4, Solution::default());
        assert!(offer_strip(&inst, &best, &good));
        assert_eq!(best.n(), 6);

        let (inst, bad) = squares(&[1.002, 0.9, 1.002]);
        // The check alone drops sets and still returns more than the best.
        assert_eq!(checked(&inst, bad.sol.clone()).unwrap().0, 4);
        let best = BestStore::new(start, 3, Solution::default());
        assert!(!offer_strip(&inst, &best, &bad));
        assert_eq!(best.n(), 3);
    }

    /// The strip of `squares` lies along the short side of this sheet.
    fn turned_squares(gaps: &[f64]) -> (Instance, Strip) {
        let (inst, strip) = squares(gaps);
        let inst = Axis::Y.sheet(&Arc::new(inst));
        assert_eq!((inst.l, inst.w), (100., 500.));
        let strip = Strip::new(strip.m, Axis::Y, "left", strip.len, strip.sol);
        (Instance::clone(&inst), strip)
    }

    #[test]
    fn a_strip_across_the_sheet_is_pressed_there_and_turned_back() {
        // Twelve columns with gaps of 3 mm need 513 mm of the 500 mm.
        let (inst, strip) = turned_squares(&[3.; 12]);
        let opts = Options {
            strategy: Strategy::A,
            race_secs: Some(0.),
            deadline: 10.,
            ..Default::default()
        };
        let m = strip.m;
        for bold in [false, true] {
            let start = Instant::now();
            let best = BestStore::new(start, 3, Solution::default());
            assert!(!offer_strip(&inst, &best, &strip));
            run_with(
                &inst,
                &opts,
                start,
                solve_strip,
                After::Shelf,
                |search, _| {
                    let sol = strip.sol.clone();
                    assert!(search.squeeze_strip(&best, m, Axis::Y, sol, search.stop, 0, bold));
                    Ok(())
                },
            )
            .unwrap();
            assert_eq!(best.n(), m, "{bold}");
        }

        let inst = Arc::new(inst);
        let strip = Arc::new(strip);
        let shapes = Arc::new(shape::prepare(&inst, &CadOptions::default(), 1));
        let cfg = config("CD");
        for kind in [Finish::Anneal, Finish::RelaxAnneal, Finish::Tempering] {
            let lane = Lane {
                inst: Axis::Y.sheet(&inst),
                shapes: shapes.clone(),
                strip: strip.clone(),
                opts: AnnealOptions::default(),
                method: cfg.method(kind, 1).unwrap(),
                seed: 1,
                end: Instant::now() + Duration::from_secs(20),
                cancel: Arc::default(),
            };
            let won = lane.run(|sol| checked(&inst, Axis::Y.restore(&inst, sol)).ok());
            assert_eq!(won.unwrap().0, m, "{kind:?}");
        }
    }

    #[test]
    fn a_squeeze_that_loses_a_set_is_a_miss() {
        let (inst, bad) = squares(&[1.002, 0.9, 1.002]);
        let opts = Options {
            strategy: Strategy::A,
            race_secs: Some(0.),
            deadline: 5.,
            ..Default::default()
        };
        let m = bad.m;
        let start = Instant::now();
        run_with(
            &inst,
            &opts,
            start,
            solve_strip,
            After::Shelf,
            |search, _| {
                let best = BestStore::new(Instant::now(), 3, Solution::default());
                let end = search.stop;
                assert!(!search.squeeze_strip(&best, m, Axis::X, bad.sol.clone(), end, 0, false));
                assert_eq!(best.n(), 3);
                Ok(())
            },
        )
        .unwrap();
    }
}
