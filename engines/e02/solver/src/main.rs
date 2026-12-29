//! IT Hackathon 2026 Finals — 0°/180° Strip-Packing Marker Solver CLI (`finals-nest`).
//!
//! Thin CLI wrapper around `finals_nest` library: vendored AVX2 SIMD Sparrow GLS separator +
//! 2-angle lazy NFP tables (`nfp45` extended to 256 types, adaptive threshold) + Fast LBF +
//! Bottom-Up Seam-Zipping (`--stitch`) + adaptive Swap/LNS exploration + exact-polygon 2-DOF
//! banded Cholesky LP compaction (`lp2`).
use anyhow::{Context, Result};
use finals_nest::model::{LockedInput, MarkerTask, OrientMode, RawInput, StitchBlock};
use finals_nest::{
    build_marker_nfp_if_worthwhile, effective_mode_for, init_solver_globals, solve_marker_task,
    SolveConfig,
};
use std::collections::{BTreeMap, HashMap};

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    anyhow::ensure!(
        args.len() >= 2,
        "usage: finals-nest <input.json> --ratio '{{\"S\":1}}' [--mode free_180|set_one_way|all_one_way] [--time 10] [--stale-sec 4] [--threads 4] [--seed 1] [--marker-id 1] [--spreads '[1]'] [--piece-angles '{{}}'] [--locked locked.json] [--stitch a.json,b.json] [--out out.json]"
    );
    let get = |k: &str| -> Option<String> {
        args.iter()
            .position(|x| x == k)
            .and_then(|i| args.get(i + 1))
            .cloned()
    };

    let t0 = std::time::Instant::now();
    init_solver_globals();

    let input_path = &args[1];
    let raw: RawInput = serde_json::from_str(
        &std::fs::read_to_string(input_path).with_context(|| format!("reading {input_path}"))?,
    )?;
    let requested_mode = OrientMode::parse(&get("--mode").unwrap_or_else(|| "free_180".into()))?;
    let time_sec: f32 = get("--time").unwrap_or_else(|| "8.0".into()).parse()?;
    let stale_sec: Option<f32> = get("--stale-sec").and_then(|s| s.parse().ok());
    let threads: usize = get("--threads")
        .unwrap_or_else(|| "4".into())
        .parse::<usize>()?
        .max(1);
    let seed: u64 = get("--seed").unwrap_or_else(|| "1".into()).parse()?;
    let marker_id: usize = get("--marker-id").unwrap_or_else(|| "1".into()).parse()?;
    let spreads: Vec<usize> = match get("--spreads") {
        Some(s) => serde_json::from_str(&s)?,
        None => vec![1],
    };
    let ratio: BTreeMap<String, usize> = match get("--ratio") {
        Some(s) => serde_json::from_str(&s)?,
        None => raw
            .order
            .iter()
            .filter(|&(_, &v)| v > 0)
            .map(|(k, _)| (k.clone(), 1usize))
            .collect(),
    };
    let piece_angles: HashMap<String, i32> = match get("--piece-angles") {
        Some(s) => serde_json::from_str(&s)?,
        None => HashMap::new(),
    };
    let locked_in: Vec<LockedInput> = match get("--locked") {
        Some(p) => serde_json::from_str(&std::fs::read_to_string(&p)?)?,
        None => vec![],
    };
    let stitch_paths: Vec<String> = match get("--stitch") {
        Some(s) => s
            .split(',')
            .map(|x| x.trim().to_string())
            .filter(|x| !x.is_empty())
            .collect(),
        None => vec![],
    };
    let profile_arg = get("--profile").unwrap_or_else(|| "auto".into());
    let min_gap_mm: f64 = get("--min-gap")
        .and_then(|s| s.parse::<f64>().ok())
        .unwrap_or(0.0)
        .max(0.0);
    let warm_step: f32 = match get("--warm-step") {
        Some(w) => {
            let v: f32 = w.parse()?;
            anyhow::ensure!(v > 0.0 && v < 0.2, "--warm-step must be between 0 and 0.2");
            v
        }
        None => 0.008,
    };
    let sym_arg = get("--symmetry")
        .or_else(|| std::env::var("SOLVER_SYMMETRY").ok())
        .unwrap_or_else(|| "off".into());
    let out_path = get("--out");

    let (effective_mode, use_coherent_set) = effective_mode_for(
        requested_mode,
        &profile_arg,
        &ratio,
        &piece_angles,
        !locked_in.is_empty(),
        !stitch_paths.is_empty(),
    );

    let task = MarkerTask::build(
        &raw,
        &ratio,
        effective_mode,
        &piece_angles,
        &locked_in,
        min_gap_mm,
    )?;
    let stitch_blocks: Option<Vec<StitchBlock>> = if !stitch_paths.is_empty() && locked_in.is_empty() {
        Some(task.parse_stitch_blocks(&stitch_paths)?)
    } else {
        None
    };

    let shared_tab = build_marker_nfp_if_worthwhile(&task, time_sec, threads);
    let cfg = SolveConfig {
        requested_mode,
        effective_mode,
        use_coherent_set,
        time_sec,
        stale_sec,
        threads,
        seed,
        profile: &profile_arg,
        symmetry: &sym_arg,
        warm_step,
        allow_stitch_flip: piece_angles.is_empty(),
        marker_id,
        spreads: &spreads,
        cancel: None,
    };

    let mut sol = solve_marker_task(&task, stitch_blocks.as_deref(), &cfg, shared_tab.as_ref())?;
    sol.telemetry.sec = (t0.elapsed().as_secs_f64() * 1000.0).round() / 1000.0;

    if let Some(p) = out_path {
        std::fs::write(&p, serde_json::to_string(&sol.out_json)?)?;
    }
    println!("{}", serde_json::to_string(&sol.telemetry)?);
    Ok(())
}
