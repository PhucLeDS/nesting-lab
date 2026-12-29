//! `marker`: strip-packing engine for one marker. Reads a job (JSON) on stdin, streams every improving feasible layout
//! as one JSON line on stdout, so the caller can stop the process at any time and keep the last line.
use anyhow::Result;
use jagua_rs::Instant;
use jagua_rs::io::import::Importer;
use jagua_rs::probs::spp::entities::SPSolution;
use jagua_rs::probs::spp::io::ext_repr::ExtSPInstance;
use jagua_rs::probs::spp::io::{import_instance, import_solution};
use serde::Deserialize;
use sparrow::config::BlockSpec;
use sparrow::optimizer::{self, BlockItem, BlockLayout};
use sparrow::util::listener::{ReportType, SolutionListener};
use sparrow::util::terminator::Terminator;
use std::io::{Read, Write};
use std::time::Duration;

#[derive(Deserialize)]
struct Warm { strip_width: f32, items: Vec<(u32, f32, f32, f32)> }

#[derive(Deserialize)]
struct Job {
    instance: ExtSPInstance,
    seed: u64,
    workers: usize,
    explore: f64,
    compress: f64,
    warm: Option<Warm>,
    /// item ids whose pieces must stay exactly where the warm start puts them
    #[serde(default)]
    pinned: Vec<usize>,
}

struct Term(Option<Instant>);
impl Terminator for Term {
    fn kill(&self) -> bool { self.0.is_some_and(|t| Instant::now() > t) }
    fn new_timeout(&mut self, d: Duration) { self.0 = Some(Instant::now() + d); }
    fn timeout_at(&self) -> Option<Instant> { self.0 }
}

struct Out { t0: Instant, best: f32, last: Option<Instant>, pending: Option<BlockLayout> }
impl Out {
    fn flush(&mut self) {
        if let Some(l) = self.pending.take() {
            let items: Vec<_> = l.items.iter().map(|i| (i.item_id, i.rot_deg, i.tx, i.ty)).collect();
            let line = serde_json::json!({"w": l.strip_width, "t": self.t0.elapsed().as_secs_f32(), "items": items});
            let mut o = std::io::stdout().lock();
            // a closed pipe means the caller is gone
            if writeln!(o, "{line}").and_then(|_| o.flush()).is_err() { std::process::exit(0); }
            self.last = Some(Instant::now());
        }
    }
}
impl SolutionListener for Out {
    fn report(&mut self, r: ReportType, sol: &SPSolution) {
        if matches!(r, ReportType::ExplFeas | ReportType::CmprFeas | ReportType::Final) && sol.strip_width() < self.best {
            self.best = sol.strip_width();
            self.pending = Some(BlockLayout::from_solution(sol));
        }
        if self.last.is_none_or(|t| t.elapsed() > Duration::from_millis(500)) { self.flush(); }
    }
}

fn main() -> Result<()> {
    let mut s = String::new();
    std::io::stdin().read_to_string(&mut s)?;
    let job: Job = serde_json::from_str(&s)?;
    sparrow::PINNED.set(job.pinned.iter().copied().collect()).ok();
    let mut spec = BlockSpec::new(job.seed, job.workers, Duration::from_secs_f64(job.explore), Duration::from_secs_f64(job.compress));
    let cfg = spec.sparrow_config();
    let importer = Importer::new(cfg.cde_config, cfg.poly_simpl_tolerance, cfg.narrow_concavity_cutoff_ratio);
    let inst = import_instance(&importer, &job.instance)?;
    if let Some(w) = job.warm {
        let lay = BlockLayout {
            strip_width: w.strip_width,
            items: w.items.iter().map(|&(item_id, rot_deg, tx, ty)| BlockItem { item_id, rot_deg, tx, ty }).collect(),
        };
        spec.warm = Some(import_solution(&inst, &lay.to_ext())?);
        spec.presep = true;
    }
    let mut out = Out { t0: Instant::now(), best: f32::INFINITY, last: None, pending: None };
    optimizer::run_block(inst, spec, &mut Term(None), &mut out)?;
    out.flush();
    Ok(())
}
