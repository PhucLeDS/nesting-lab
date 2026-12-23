//! The `experiment` command: one config selects where strips come from (HPFN
//! tiling, the CAD core or both) and which tools press them onto the sheet.
//! A plain HPFN config takes the same path as `solve` and nothing else.
use crate::{
    Instance, Placement, Solution,
    cad::{
        CadOptions, Clock,
        anneal::{AnnealOptions, Lane},
        build::{Builder, Kit, Ladder, Shift, Strip},
        shape::{self, Shape},
    },
    engine::{self, parse_angles, solve_strip},
    geom::rotate,
    io::{emit, read_instance},
    repair,
    solve::{
        BestStore, Options, Outcome, Search, Strategy, bounds, checked, extent, parse_tile_unit,
        run_with, solve_from,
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
/// A Sparrow result must be this much shorter to replace its strip.
const MIN_GAIN_MM: f64 = 1.;
/// Small rotations for checkers that misjudge exactly parallel edges.
const NUDGE_ANGLES: [f64; 2] = [1e-8, 1e-7];

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    Hpfn,
    Cad,
    Both,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Finish {
    Squeeze,
    Anneal,
    Sparrow,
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
        let cad = self.source != Source::Hpfn;
        let known: [&[Finish]; 5] = [
            &[],
            &[Squeeze],
            &[Squeeze, Anneal],
            &[Squeeze, Sparrow],
            &[Squeeze, Anneal, Sparrow],
        ];
        if !known.contains(&self.finish.as_slice()) {
            return Err(format!("unsupported finish {:?}", self.finish));
        }
        if self.finish.is_empty() && self.source != Source::Cad {
            return Err("an empty finish needs the cad source".into());
        }
        if self.forbid_sparrow && (self.source != Source::Cad || self.has(Sparrow)) {
            return Err("forbid_sparrow needs a run without any Sparrow step".into());
        }
        let known: [&[Builder]; 3] = [
            &[Builder::Band, Builder::Left],
            &[Builder::Band],
            &[Builder::Left],
        ];
        if !known.contains(&self.cad_builders.as_slice()) {
            return Err(format!("unsupported cad_builders {:?}", self.cad_builders));
        }
        if !cad && (self.cad_builders != known[0] || !self.cad_alternate) {
            return Err("CAD switches need a cad source".into());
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

    fn has(&self, finish: Finish) -> bool {
        self.finish.contains(&finish)
    }

    /// Annealing threads and Sparrow lanes of one compaction attempt.
    fn heavy_lanes(&self) -> (usize, usize) {
        let r = &self.finish_rules;
        match (self.has(Finish::Anneal), self.has(Finish::Sparrow)) {
            (true, true) => (r.mixed_anneal_threads, r.mixed_sparrow_lanes),
            (true, false) => (r.anneal_threads, 0),
            (false, true) => (0, r.sparrow_lanes),
            (false, false) => (0, 0),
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
            max_k: h.max_k,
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
        self.source == Source::Hpfn && self.finish == [Finish::Squeeze]
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct StripStat {
    pub m: usize,
    pub from: &'static str,
    pub len_mm: f64,
}

#[derive(Clone, Debug, Serialize)]
pub struct AttemptStat {
    pub m: usize,
    pub kind: Finish,
    pub from: &'static str,
    pub excess_mm: f64,
    pub ok: bool,
    pub secs: f64,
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
    /// Counted while strips are pressed, not during HPFN tiling.
    pub warm_dropped: u64,
    pub builder_runs: u64,
    pub sparrow_calls: u64,
    pub stop_reason: &'static str,
}

/// Solve one instance. `start` is the process start: every limit counts from it.
pub fn solve(inst: &Instance, cfg: &Config, start: Instant) -> Result<(Solution, Stats), String> {
    if cfg.forbid_sparrow {
        engine::forbid_sparrow();
    }
    let mut stats = Stats::default();
    let mut opts = cfg.options()?;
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
        // Skip the phases of `run_with`. The step below calls what it needs.
        opts.strategy = Strategy::A;
        opts.race_secs = Some(0.);
        run_with(inst, &opts, start, solve_strip, |search, best| {
            let mut run = Run {
                cfg,
                search,
                best,
                start,
                shapes: None,
                cad: None,
                tiled: BTreeMap::new(),
                seed: cfg.seed,
                stats: &mut stats,
            };
            run.build();
            // HPFN's own cell search may drop warm starts, in H0 as well.
            let dropped = engine::warm_dropped();
            run.finish();
            run.stats.warm_dropped = engine::warm_dropped() - dropped;
            run.close();
            Ok(())
        })?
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
    let solution = if cfg.is_plain() {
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
    cad: Option<(Kit, Ladder)>,
    /// HPFN strips by set count. `None` means there is no usable one.
    tiled: BTreeMap<usize, Option<Arc<Strip>>>,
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

    fn build(&mut self) {
        let cfg = self.cfg;
        let c = &cfg.cad;
        match cfg.source {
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
                        None
                    })
                });
            }
        }
        if let Some((kit, _)) = &self.cad {
            self.shapes = Some(kit.shapes.clone());
        } else if cfg.has(Finish::Anneal) {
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

    fn excess(&self, strip: &Strip) -> f64 {
        strip.len - self.search.inst.l
    }

    fn ratio(&self, strip: &Strip) -> f64 {
        self.excess(strip) / strip.len
    }

    /// Strips of `m` sets, shortest first.
    fn strips(&mut self, m: usize) -> Vec<Arc<Strip>> {
        let mut found = Vec::new();
        if self.cfg.source != Source::Cad {
            if !self.tiled.contains_key(&m) {
                let strip = self.tiling(m);
                self.tiled.insert(m, strip);
            }
            found.extend(self.tiled[&m].clone());
        }
        if let Some((_, ladder)) = &self.cad {
            found.extend(ladder.get(m));
        }
        found.sort_by(|a, b| a.len.total_cmp(&b.len));
        found
    }

    fn tiling(&self, m: usize) -> Option<Arc<Strip>> {
        let mut sol = self.search.cells.warm_tiling(&self.search.inst, m)?;
        let (lo, hi) = extent(&self.search.inst, &sol);
        for p in &mut sol.placements {
            p.tx -= lo;
        }
        let strip = Strip::new(m, "hpfn", hi - lo, sol);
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
        self.best.mark("squeeze_end");
        // Only the last target matters: earlier misses were overcome.
        let next = self.best.n() + 1;
        if next > self.search.inst.n_max() {
            self.stats.stop_reason = "area_bound";
        } else if self.cad.is_none() && self.strips(next).is_empty()
            || cfg.finish == [Finish::Squeeze] && self.left(self.search.stop) > 0.
        {
            self.stats.stop_reason = "no_strip";
        }
    }

    fn close(&mut self) {
        let mut strips: Vec<_> = self.tiled.values().flatten().cloned().collect();
        if let Some((_, ladder)) = &self.cad {
            strips.extend(ladder.strips());
            self.stats.builder_runs = ladder.runs();
        }
        self.stats.strips = strips
            .iter()
            .map(|s| StripStat {
                m: s.m,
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
            let mut open: Vec<_> = strips
                .iter()
                .filter(|s| !s.failed.load(Ordering::Relaxed))
                .cloned()
                .collect();
            if open.is_empty() {
                if self.cad.is_some() {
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
            if first.len <= self.search.inst.l {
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
        let (Some((kit, ladder)), cancel) = (&self.cad, self.search.cancel.clone()) else {
            return;
        };
        let fits = |strip: &Strip| {
            offer_strip(&self.search.inst, self.best, strip);
        };
        Shift {
            kit,
            ladder,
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
        let ok = self.search.squeeze_strip(self.best, strip.m, sol, end, 0);
        self.stats.attempts.push(AttemptStat {
            m: strip.m,
            kind: Finish::Squeeze,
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
        let mut tried: Vec<Arc<Strip>> = Vec::new();
        while self.left(end) > 0. {
            let m = self.best.n() + 1;
            let max = self.cfg.hpfn.squeeze_max;
            let strips = self.strips(m);
            let next = strips
                .iter()
                .filter(|s| self.ratio(s) <= max && !tried.iter().any(|t| Arc::ptr_eq(s, t)))
                .min_by_key(|s| s.squeezed.load(Ordering::Relaxed));
            let Some(strip) = next.filter(|_| m <= self.search.inst.n_max()) else {
                break;
            };
            tried.push(strip.clone());
            self.squeeze(strip, self.cfg.hpfn.squeeze_s, end);
        }
    }

    /// Annealing and Sparrow lanes on one strip, or half of them on each of
    /// two. A win ends all other lanes.
    fn heavy(&mut self, strips: &[Arc<Strip>], budget: f64, limit: Instant) {
        let cfg = self.cfg;
        let rules = &cfg.finish_rules;
        let begin = Instant::now();
        let end = limit.min(begin + Duration::from_secs_f64(budget));
        let (anneal, sparrow) = cfg.heavy_lanes();
        // A strip without a lane would count as failed.
        let strips = &strips[..strips.len().min(anneal.max(sparrow))];
        let seed = self.next_seed();
        let cancel = Arc::new(AtomicBool::new(false));
        let (tx, rx) = mpsc::channel();
        let spawn = |work: Box<dyn FnOnce() -> LaneResult + Send>| {
            let sender = tx.clone();
            thread::spawn(move || {
                let _ = sender.send(catch_unwind(AssertUnwindSafe(work)));
            });
        };
        for i in 0..anneal {
            let strip = i % strips.len();
            let m = strips[strip].m;
            let temperatures = &cfg.anneal.T0_mm;
            let lane = Lane {
                inst: self.search.inst.clone(),
                shapes: self.shapes.clone().expect("shapes were prepared"),
                strip: strips[strip].clone(),
                opts: cfg.anneal.clone(),
                t0: temperatures[i / strips.len() % temperatures.len()],
                seed: seed + i as u64,
                end,
                cancel: cancel.clone(),
            };
            spawn(Box::new(move || {
                let won = lane.run(|sol| checked(&lane.inst, sol).ok().filter(|c| c.0 == m));
                if won.is_some() {
                    lane.cancel.store(true, Ordering::Release);
                }
                LaneResult {
                    strip,
                    kind: Finish::Anneal,
                    won,
                    shorter: None,
                }
            }));
        }
        for i in 0..sparrow {
            let strip = i % strips.len();
            let from = strips[strip].clone();
            let inst = self.search.inst.clone();
            let cancel = cancel.clone();
            let workers = cfg.lane_workers;
            let seed = seed + 1000 + i as u64;
            spawn(Box::new(move || {
                let result = repair::compact(&inst, &from, workers, seed, end, cancel.clone());
                let (mut won, mut shorter) = (None, None);
                match result {
                    Ok(r) => {
                        let sol = Solution {
                            placements: r.placements,
                        };
                        if r.length <= inst.l {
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
                    kind: Finish::Sparrow,
                    won,
                    shorter,
                }
            }));
        }
        drop(tx);
        let mut winner = None;
        let mut shorter: Vec<Option<(f64, Solution)>> = strips.iter().map(|_| None).collect();
        for remaining in (1..=anneal + sparrow).rev() {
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
            for (kind, lanes) in [(Finish::Anneal, anneal), (Finish::Sparrow, sparrow)] {
                if lanes > i {
                    self.stats.attempts.push(AttemptStat {
                        m: strip.m,
                        kind,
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
            let new = Arc::new(Strip::new(strip.m, strip.from, len, sol));
            if strip.from == "hpfn" {
                self.tiled.insert(strip.m, Some(new.clone()));
            } else if let Some((_, ladder)) = &self.cad {
                ladder.keep(new.clone());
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

/// Offer a strip that already fits. Losing a set in the check is a miss.
fn offer_strip(inst: &Instance, best: &BestStore, strip: &Strip) -> bool {
    strip.m > best.n()
        && checked(inst, strip.sol.clone())
            .is_ok_and(|layout| layout.0 == strip.m && best.offer("strip", layout))
}

/// Prepare the pieces and build strips until the clock runs out. `None` when
/// some piece is too wide for the sheet in every tried angle.
fn construct(
    inst: &Arc<Instance>,
    cfg: &Config,
    threads: usize,
    best: &BestStore,
    clock: Clock,
) -> Option<(Kit, Ladder)> {
    let shapes = Arc::new(shape::prepare(inst, &cfg.cad, threads));
    let kit = Kit::new(
        inst.clone(),
        shapes,
        &cfg.cad,
        cfg.cad_alternate,
        threads,
        cfg.seed,
        clock,
    );
    best.mark("patterns_end");
    if !kit.feasible() {
        return None;
    }
    let ladder = Ladder::new(&kit);
    let fits = |strip: &Strip| {
        offer_strip(inst, best, strip);
    };
    Shift {
        kit: &kit,
        ladder: &ladder,
        clock,
        only: None,
        fits: &fits,
    }
    .run(threads, &cfg.cad_builders, cfg.seed);
    best.mark("build_end");
    Some((kit, ladder))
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

/// Turn piece `i` about its centroid by a different angle near `angle` and
/// move it back inside when a corner leaves the sheet.
pub fn turn_pieces(inst: &Instance, sol: &Solution, angle: f64) -> Solution {
    let count = sol.placements.len() as f64;
    let placements = sol.placements.iter().enumerate().map(|(i, p)| {
        let center = shape::center(&inst.types[p.type_idx]);
        let theta = p.theta + angle * (0.5 + (i + 1) as f64 / (count + 1.));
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
        (inst, Strip::new(m, "band", len, sol))
    }

    #[test]
    fn every_thread_count_comes_from_the_config() {
        for (plan, threads, workers) in [
            (include_str!("../tests/experiment_configs.json"), 8, 2),
            (include_str!("../bench/plan_v5_4cpu.json"), 4, 1),
            (include_str!("../bench/plan_smoke_4cpu.json"), 4, 1),
        ] {
            let plan: serde_json::Value = serde_json::from_str(plan).unwrap();
            let codes = plan["codes"].as_array().unwrap();
            for code in codes.iter().filter(|c| c["exe"] == "new") {
                let mut cfg = plan["common_config"].clone();
                cfg["code"] = code["id"].clone();
                for (k, v) in code["config"].as_object().unwrap() {
                    cfg[k] = v.clone();
                }
                let cfg = Config::parse(&cfg.to_string()).unwrap();
                let opts = cfg.options().unwrap();
                assert_eq!((opts.threads, opts.lane_workers), (threads, workers));
                // Three HPFN lanes. The CAD core gets the rest while they run.
                assert_eq!(opts.spare_threads(), threads - 3 * workers);
                let (anneal, sparrow) = cfg.heavy_lanes();
                let used = anneal + sparrow * cfg.lane_workers;
                let expected = if cfg.finish.len() > 1 { threads } else { 0 };
                assert_eq!(used, expected, "{}", cfg.code);
            }
        }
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
        run_with(&inst, &opts, Instant::now(), solve_strip, |search, _| {
            let best = BestStore::new(Instant::now(), 3, Solution::default());
            let end = search.stop;
            assert!(!search.squeeze_strip(&best, m, bad.sol.clone(), end, 0));
            assert_eq!(best.n(), 3);
            Ok(())
        })
        .unwrap();
    }
}
