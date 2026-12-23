//! Whole-sheet Sparrow: shorten a finished strip toward the sheet length.
use crate::{
    Instance,
    cad::build::Strip,
    engine::{StripJob, StripResult, compact_strip},
};
use std::{
    sync::{Arc, atomic::AtomicBool},
    time::Instant,
};

/// One lane. It returns the shortest clean layout reached before `end`, which
/// can still be longer than the sheet.
pub fn compact(
    inst: &Instance,
    strip: &Strip,
    workers: usize,
    seed: u64,
    end: Instant,
    cancel: Arc<AtomicBool>,
) -> Result<StripResult, String> {
    let job = StripJob {
        n_sets: strip.m as u32,
        explore_secs: end.saturating_duration_since(Instant::now()).as_secs_f64(),
        compress_secs: 0.,
        workers,
        seed,
        cancel,
        warm_start: Some(strip.sol.placements.clone()),
        target_length: Some(inst.l),
        ..Default::default()
    };
    compact_strip(inst, &job)
}
