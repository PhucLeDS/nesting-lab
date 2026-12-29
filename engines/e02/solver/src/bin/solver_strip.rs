//! Solver Final Round Strip Packing Binary (`solver_strip`).
//!
//! Solves 2D irregular polygon strip packing on fixed fabric width `W` (mm) to minimize
//! marker length `L_max`, strictly adhering to IT Hackathon 2026 Final Round rules:
//! - Polygons only (no circles), zero cutter gap (+ tiny 0.004 mm numerical safety margin).
//! - Rigid 0° / 180° rotations ONLY (no flipping, exact vertex order preserved).
//! - All 3 direction modes: `all_one_way`, `per_set_one_way`, `free_180`.
//! - Optional `locked_placements` kept strictly immovable via `Separator::freeze`.
//! - Supports both single-request mode and `--batch` parallel execution via Rayon.

use anyhow::{Context, Result};
use jagua_rs::entities::PItemKey;
use jagua_rs::geometry::DTransformation;
use jagua_rs::io::import::Importer;
use jagua_rs::probs::spp::entities::{SPInstance, SPPlacement, SPProblem, SPSolution};
use jagua_rs::probs::spp::io::ext_repr::ExtSPInstance;
use jagua_rs::Instant;
use rand::rngs::Xoshiro256PlusPlus;
use rand::SeedableRng;
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use sparrow::config::{DEFAULT_SPARROW_CONFIG, ShrinkDecayStrategy};
use sparrow::consts::LBF_SAMPLE_CONFIG;
use sparrow::eval::lbf_evaluator::LBFEvaluator;
use sparrow::eval::sample_eval::SampleEval;
use sparrow::optimizer::optimize;
use sparrow::optimizer::separator::Separator;
use sparrow::sample::search::search_placement;
use sparrow::util::listener::DummySolListener;
use sparrow::util::terminator::{BasicTerminator, Terminator};
use std::collections::{BTreeMap, HashMap};
use std::f64::consts::PI;
use std::time::Duration;

const DEFAULT_SEP: f32 = 0.004; // Tiny separation margin well within eps = 0.01 mm
const DEFAULT_PAD: f64 = 0.004; // Tiny edge inset so y in [0, W] and x >= 0 strictly

#[derive(Deserialize, Clone)]
struct InputItem {
    set_id: usize,
    size: String,
    piece_id: String,
    quantity: usize,
    vertices: Vec<[f64; 2]>,
}

#[derive(Deserialize, Clone)]
struct LockedPlacement {
    set_id: usize,
    size: String,
    piece_id: String,
    angle_deg: i32, // 0 or 180
    vertices: Vec<[f64; 2]>,
    orig_vertices: Vec<[f64; 2]>,
}

#[derive(Deserialize, Clone)]
struct StripRequest {
    #[serde(rename = "W")]
    w: f64,
    #[serde(default = "default_direction_mode")]
    direction_mode: String,
    #[serde(default)]
    max_table_length: Option<f64>,
    #[serde(default = "default_quality")]
    quality: String, // "fast" | "polish"
    #[serde(default = "default_time_limit")]
    time_limit_sec: f32,
    #[serde(default = "default_threads")]
    threads: usize,
    #[serde(default = "default_seed")]
    seed: u64,
    #[serde(default = "default_sep")]
    separation_mm: f32,
    items: Vec<InputItem>,
    #[serde(default)]
    locked_placements: Vec<LockedPlacement>,
}

fn default_direction_mode() -> String { "free_180".into() }
fn default_quality() -> String { "fast".into() }
fn default_time_limit() -> f32 { 0.8 }
fn default_threads() -> usize { 1 }
fn default_seed() -> u64 { 1 }
fn default_sep() -> f32 { DEFAULT_SEP }

#[derive(Serialize, Clone)]
struct PlacedOutput {
    set_id: usize,
    size: String,
    piece_id: String,
    angle_deg: i32,
    locked: bool,
    vertices: Vec<[f64; 2]>,
}

#[derive(Serialize)]
struct StripResponse {
    ok: bool,
    error: Option<String>,
    length_mm: f64,
    efficiency_pct: f64,
    pieces_area_mm2: f64,
    elapsed_sec: f64,
    placements: Vec<PlacedOutput>,
}

fn poly_signed_area(v: &[[f64; 2]]) -> f64 {
    let n = v.len();
    if n < 3 { return 0.0; }
    let mut s = 0.0;
    for i in 0..n {
        let a = v[i];
        let b = v[(i + 1) % n];
        s += a[0] * b[1] - b[0] * a[1];
    }
    0.5 * s
}

/// Remove consecutive near-duplicate vertices and ensure CCW winding for jagua-rs collision shape.
fn clean_for_jagua(v: &[[f64; 2]]) -> Vec<[f64; 2]> {
    let mut pts: Vec<[f64; 2]> = Vec::with_capacity(v.len());
    for &p in v {
        if let Some(&last) = pts.last() {
            if (p[0] - last[0]).hypot(p[1] - last[1]) < 1e-5 {
                continue;
            }
        }
        pts.push(p);
    }
    while pts.len() > 3 {
        let first = pts[0];
        let last = *pts.last().unwrap();
        if (first[0] - last[0]).hypot(first[1] - last[1]) < 1e-5 {
            pts.pop();
        } else {
            break;
        }
    }
    if poly_signed_area(&pts) < 0.0 {
        pts.reverse();
    }
    pts
}

fn round6(x: f64) -> f64 {
    (x * 1_000_000.0).round() / 1_000_000.0
}

fn bbox_of(v: &[[f64; 2]]) -> (f64, f64, f64, f64) {
    v.iter().fold(
        (f64::MAX, f64::MAX, f64::MIN, f64::MIN),
        |b, p| (b.0.min(p[0]), b.1.min(p[1]), b.2.max(p[0]), b.3.max(p[1])),
    )
}

/// Reconstruct exact f64 vertices from jagua-rs DTransformation using STRICT 0° or 180° formula.
fn reconstruct_exact_verts(
    orig: &[[f64; 2]],
    pre: (f32, f32),
    dt: &DTransformation,
    pad: f64,
    forced_angle: Option<i32>,
) -> (i32, Vec<[f64; 2]>) {
    let angle = match forced_angle {
        Some(a) => a,
        None => {
            let r = (dt.rotation() as f64).rem_euclid(2.0 * PI);
            if (r - PI).abs() < 0.5 * PI { 180 } else { 0 }
        }
    };
    let (tx_j, ty_j) = dt.translation();
    let (px, py) = (pre.0 as f64, pre.1 as f64);
    let verts = if angle == 180 {
        // x' = -(x + pre.x) + dt.tx + pad = (-pre.x + dt.tx + pad) - x
        let tx = round6(-px + tx_j as f64 + pad);
        let ty = round6(-py + ty_j as f64 + pad);
        orig.iter().map(|v| [round6(tx - v[0]), round6(ty - v[1])]).collect()
    } else {
        // x' = (x + pre.x) + dt.tx + pad = (pre.x + dt.tx + pad) + x
        let tx = round6(px + tx_j as f64 + pad);
        let ty = round6(py + ty_j as f64 + pad);
        orig.iter().map(|v| [round6(tx + v[0]), round6(ty + v[1])]).collect()
    };
    (angle, verts)
}

/// Convert a locked placement back into jagua-rs DTransformation.
fn locked_to_dtransf(
    orig: &[[f64; 2]],
    placed: &[[f64; 2]],
    angle_deg: i32,
    pre: (f32, f32),
    pad: f64,
) -> DTransformation {
    let n = orig.len().min(placed.len()).max(1) as f64;
    if angle_deg == 180 {
        let tx: f64 = orig.iter().zip(placed).map(|(o, q)| q[0] + o[0]).sum::<f64>() / n;
        let ty: f64 = orig.iter().zip(placed).map(|(o, q)| q[1] + o[1]).sum::<f64>() / n;
        let dt_x = (tx + pre.0 as f64 - pad) as f32;
        let dt_y = (ty + pre.1 as f64 - pad) as f32;
        DTransformation::new(std::f32::consts::PI, (dt_x, dt_y))
    } else {
        let tx: f64 = orig.iter().zip(placed).map(|(o, q)| q[0] - o[0]).sum::<f64>() / n;
        let ty: f64 = orig.iter().zip(placed).map(|(o, q)| q[1] - o[1]).sum::<f64>() / n;
        let dt_x = (tx - pre.0 as f64 - pad) as f32;
        let dt_y = (ty - pre.1 as f64 - pad) as f32;
        DTransformation::new(0.0, (dt_x, dt_y))
    }
}

/// Deterministic shelf fallback (guaranteed valid, non-overlapping, respects 0° only).
fn shelf_fallback(req: &StripRequest, pad: f64) -> Vec<PlacedOutput> {
    let g = (req.separation_mm as f64).max(0.01) + 0.02;
    let w_eff = req.w - 2.0 * pad;
    let mut start_x = pad;
    let mut out = Vec::new();

    for lp in &req.locked_placements {
        let (_, _, mx, _) = bbox_of(&lp.vertices);
        start_x = start_x.max(mx + g);
        out.push(PlacedOutput {
            set_id: lp.set_id,
            size: lp.size.clone(),
            piece_id: lp.piece_id.clone(),
            angle_deg: lp.angle_deg,
            locked: true,
            vertices: lp.vertices.clone(),
        });
    }

    // Sort unlocked pieces by width descending
    let mut flat: Vec<(&InputItem, f64, f64, f64, f64)> = Vec::new();
    for it in &req.items {
        let (x0, y0, x1, y1) = bbox_of(&it.vertices);
        for _ in 0..it.quantity {
            flat.push((it, x0, y0, x1 - x0, y1 - y0));
        }
    }
    flat.sort_by(|a, b| b.3.total_cmp(&a.3).then(b.4.total_cmp(&a.4)));

    let mut cur_x = start_x;
    let mut col_w = 0.0f64;
    let mut cur_y = pad;
    for (it, x0, y0, pw, ph) in flat {
        if cur_y + ph > pad + w_eff && cur_y > pad {
            cur_x += col_w + g;
            col_w = 0.0;
            cur_y = pad;
        }
        let tx = round6(cur_x - x0);
        let ty = round6(cur_y - y0);
        let verts = it.vertices.iter().map(|v| [round6(tx + v[0]), round6(ty + v[1])]).collect();
        out.push(PlacedOutput {
            set_id: it.set_id,
            size: it.size.clone(),
            piece_id: it.piece_id.clone(),
            angle_deg: 0,
            locked: false,
            vertices: verts,
        });
        col_w = col_w.max(pw);
        cur_y += ph + g;
    }
    out
}

/// Group identical `(size, piece_id, allowed_angles_key)` into jagua-rs Item types so collision cache stays tight.
struct GroupedItemMeta {
    orig_verts: Vec<[f64; 2]>,
    jagua_verts: Vec<[f64; 2]>,
    angles: Vec<f64>,
    forced_angle: Option<i32>,
    /// Exact `(set_id, size, piece_id)` slot for each copy of this grouped item type.
    slots: Vec<(usize, String, String)>,
}

fn build_sp_instance(
    w: f64,
    sep: f32,
    pad: f64,
    fast_poles: bool,
    groups: &[GroupedItemMeta],
) -> Result<SPInstance> {
    let ext_json = serde_json::json!({
        "name": "solver_strip",
        "min_item_separation": sep,
        "strip_height": (w - 2.0 * pad).max(1.0),
        "items": groups.iter().enumerate().map(|(idx, g)| {
            serde_json::json!({
                "id": idx,
                "demand": g.slots.len().max(1),
                "orientation": {"rotation": {"mode": "discrete", "angles": g.angles}},
                "shape": {"type": "simple_polygon", "data": g.jagua_verts}
            })
        }).collect::<Vec<_>>()
    });
    let ext: ExtSPInstance = serde_json::from_value(ext_json)?;
    let mut cfg = DEFAULT_SPARROW_CONFIG;
    if fast_poles {
        cfg.cde_config.item_surrogate_config.n_pole_limits = [(20, 0.0), (10, 0.8), (8, 0.9)];
    }
    let importer = Importer::new(
        cfg.cde_config,
        cfg.poly_simpl_tolerance,
        cfg.narrow_concavity_cutoff_ratio,
    );
    let sp = jagua_rs::probs::spp::io::import_instance(&importer, &ext)?;
    Ok(sp)
}

fn run_sparrow_standard(
    req: &StripRequest,
    set_angle_override: Option<&HashMap<usize, i32>>,
    time_budget: f32,
    workers: usize,
    seed: u64,
    pad: f64,
) -> Result<(f64, Vec<PlacedOutput>)> {
    // Group items by (size, piece_id, angles_key)
    let mut key_to_idx: HashMap<(String, String, i32), usize> = HashMap::new();
    let mut groups: Vec<GroupedItemMeta> = Vec::new();

    for it in &req.items {
        let (angles, forced, akey): (Vec<f64>, Option<i32>, i32) = match req.direction_mode.as_str() {
            "all_one_way" => (vec![0.0], Some(0), 0),
            "per_set_one_way" => {
                let ang = set_angle_override
                    .and_then(|m| m.get(&it.set_id).copied())
                    .unwrap_or(0);
                (vec![ang as f64], Some(ang), ang)
            }
            _ => (vec![0.0, 180.0], None, -1),
        };
        let key = (it.size.clone(), it.piece_id.clone(), akey);
        let gidx = match key_to_idx.get(&key) {
            Some(&i) => i,
            None => {
                let i = groups.len();
                key_to_idx.insert(key, i);
                groups.push(GroupedItemMeta {
                    orig_verts: it.vertices.clone(),
                    jagua_verts: clean_for_jagua(&it.vertices),
                    angles,
                    forced_angle: forced,
                    slots: Vec::new(),
                });
                i
            }
        };
        for _ in 0..it.quantity {
            groups[gidx].slots.push((it.set_id, it.size.clone(), it.piece_id.clone()));
        }
    }

    let is_polish = req.quality == "polish";
    let sp = build_sp_instance(req.w, req.separation_mm, pad, !is_polish, &groups)?;

    let mut cfg = DEFAULT_SPARROW_CONFIG;
    let expl_frac = if is_polish { 0.72 } else { 0.75 };
    let expl_secs = (time_budget * expl_frac).max(0.12);
    let cmpr_secs = (time_budget * (1.0 - expl_frac)).max(0.05);

    cfg.expl_cfg.time_limit = Duration::from_secs_f32(expl_secs);
    cfg.expl_cfg.shrink_step = if is_polish { 0.0015 } else { 0.004 };
    cfg.expl_cfg.separator_config.n_workers = workers.max(1);
    cfg.expl_cfg.separator_config.log_level = log::Level::Error;
    if !is_polish {
        cfg.expl_cfg.separator_config.iter_no_imprv_limit = 80;
        cfg.expl_cfg.separator_config.strike_limit = 2;
        cfg.expl_cfg.separator_config.sample_config.n_container_samples = 30;
        cfg.expl_cfg.separator_config.sample_config.n_focussed_samples = 15;
    }

    cfg.cmpr_cfg.time_limit = Duration::from_secs_f32(cmpr_secs);
    cfg.cmpr_cfg.shrink_range = if is_polish { (0.001, 0.00005) } else { (0.003, 0.0003) };
    cfg.cmpr_cfg.shrink_decay = ShrinkDecayStrategy::TimeBased;
    cfg.cmpr_cfg.separator_config.n_workers = workers.max(1);
    cfg.cmpr_cfg.separator_config.log_level = log::Level::Error;
    if !is_polish {
        cfg.cmpr_cfg.separator_config.iter_no_imprv_limit = 50;
        cfg.cmpr_cfg.separator_config.strike_limit = 3;
    }

    let rng = Xoshiro256PlusPlus::seed_from_u64(seed);
    let mut listener = DummySolListener;
    let mut term = BasicTerminator::new();

    let sol: SPSolution = optimize(
        sp.clone(),
        rng,
        &mut listener,
        &mut term,
        &cfg.expl_cfg,
        &cfg.cmpr_cfg,
        None,
    )?;

    // Map each placed item back to its exact (set_id, size, piece_id)
    let mut slot_cursors = vec![0usize; groups.len()];
    let placed_map = sol.layout_snapshot().placed_items();
    let mut placed_out: Vec<PlacedOutput> = Vec::with_capacity(placed_map.len());
    let mut min_x = f64::MAX;

    for p_item in placed_map.values() {
        let gidx = p_item.item().idx();
        let grp = &groups[gidx];
        let cursor = slot_cursors[gidx];
        slot_cursors[gidx] += 1;
        let (set_id, size, piece_id) = grp.slots[cursor.min(grp.slots.len() - 1)].clone();
        let pre = sp.item(gidx).shape_orig().pre_transform.translation();
        let (angle_deg, verts) = reconstruct_exact_verts(
            &grp.orig_verts,
            (pre.0, pre.1),
            &p_item.d_transf(),
            pad,
            grp.forced_angle,
        );
        for v in &verts {
            if v[0] < min_x { min_x = v[0]; }
        }
        placed_out.push(PlacedOutput {
            set_id,
            size,
            piece_id,
            angle_deg,
            locked: false,
            vertices: verts,
        });
    }

    // Shift entire layout left so leftmost vertex sits cleanly at x = pad (minimizes L_max!)
    let shift_x = if min_x.is_finite() && min_x > pad + 1e-4 {
        round6(min_x - pad)
    } else if min_x.is_finite() && min_x < 0.0 {
        round6(min_x - pad)
    } else {
        0.0
    };

    let mut max_x = 0.0f64;
    for po in &mut placed_out {
        if shift_x != 0.0 {
            for v in &mut po.vertices {
                v[0] = round6(v[0] - shift_x);
            }
        }
        // Clamp any tiny y boundary drift (< 0.002 mm) if safe
        let (_, y0, x1, y1) = bbox_of(&po.vertices);
        if y0 < 0.0 && y0 > -0.02 {
            let dy = round6(-y0 + 0.001);
            for v in &mut po.vertices { v[1] = round6(v[1] + dy); }
        } else if y1 > req.w && y1 < req.w + 0.02 {
            let dy = round6(y1 - req.w + 0.001);
            for v in &mut po.vertices { v[1] = round6(v[1] - dy); }
        }
        if x1 > max_x { max_x = x1; }
    }

    Ok((max_x, placed_out))
}

/// Solve with locked placements kept strictly immovable (`Separator::freeze`), packing all unlocked pieces around them.
fn run_sparrow_with_locked(
    req: &StripRequest,
    time_budget: f32,
    workers: usize,
    seed: u64,
    pad: f64,
) -> Result<(f64, Vec<PlacedOutput>)> {
    let deadline = Instant::now() + Duration::from_secs_f32(time_budget.max(0.5));

    // Determine forced set orientations from locked pieces for per_set_one_way
    let mut locked_set_angles: HashMap<usize, i32> = HashMap::new();
    for lp in &req.locked_placements {
        locked_set_angles.entry(lp.set_id).or_insert(lp.angle_deg);
    }

    // Build item list: first 1 item type per locked piece (demand=1), then unlocked items
    let mut groups: Vec<GroupedItemMeta> = Vec::new();
    let num_locked = req.locked_placements.len();
    for lp in &req.locked_placements {
        groups.push(GroupedItemMeta {
            orig_verts: lp.orig_vertices.clone(),
            jagua_verts: clean_for_jagua(&lp.orig_vertices),
            angles: vec![lp.angle_deg as f64],
            forced_angle: Some(lp.angle_deg),
            slots: vec![(lp.set_id, lp.size.clone(), lp.piece_id.clone())],
        });
    }

    let mut unlocked_indices: Vec<usize> = Vec::new();
    for it in &req.items {
        let (angles, forced): (Vec<f64>, Option<i32>) = match req.direction_mode.as_str() {
            "all_one_way" => (vec![0.0], Some(0)),
            "per_set_one_way" => {
                let ang = locked_set_angles
                    .get(&it.set_id)
                    .copied()
                    .unwrap_or_else(|| if it.set_id % 2 == 0 { 180 } else { 0 });
                (vec![ang as f64], Some(ang))
            }
            _ => (vec![0.0, 180.0], None),
        };
        let gidx = groups.len();
        groups.push(GroupedItemMeta {
            orig_verts: it.vertices.clone(),
            jagua_verts: clean_for_jagua(&it.vertices),
            angles,
            forced_angle: forced,
            slots: (0..it.quantity).map(|_| (it.set_id, it.size.clone(), it.piece_id.clone())).collect(),
        });
        for _ in 0..it.quantity {
            unlocked_indices.push(gidx);
        }
    }

    let sp = build_sp_instance(req.w, req.separation_mm, pad, true, &groups)?;

    // Compute exact locked poses & minimum strip width needed for locked pieces
    let mut locked_poses: Vec<(usize, DTransformation)> = Vec::with_capacity(num_locked);
    let mut max_locked_x = 0.0f64;
    for (idx, lp) in req.locked_placements.iter().enumerate() {
        let pre = sp.item(idx).shape_orig().pre_transform.translation();
        let dt = locked_to_dtransf(&lp.orig_vertices, &lp.vertices, lp.angle_deg, (pre.0, pre.1), pad);
        locked_poses.push((idx, dt));
        let (_, _, x1, _) = bbox_of(&lp.vertices);
        if x1 > max_locked_x { max_locked_x = x1; }
    }

    // Estimate initial strip width generously
    let total_area: f64 = groups
        .iter()
        .map(|g| poly_signed_area(&g.orig_verts).abs() * g.slots.len() as f64)
        .sum();
    let est_w = ((total_area / req.w) * 1.45).max(max_locked_x + 50.0).max(200.0) as f32;

    let mut sp_init = sp.clone();
    sp_init.base_strip.set_width(est_w);
    let mut prob = SPProblem::new(sp_init)?;
    for &(idx, dt) in &locked_poses {
        prob.place_item(SPPlacement { item_idx: idx, d_transf: dt });
    }

    // Sort unlocked pieces largest first for LBF placement around locked obstacles
    unlocked_indices.sort_by(|&a, &b| {
        let sa = sp.item(a).shape_cd();
        let sb = sp.item(b).shape_cd();
        let ka = sa.surrogate().convex_hull_area * sa.diameter();
        let kb = sb.surrogate().convex_hull_area * sb.diameter();
        kb.total_cmp(&ka)
    });

    let mut rng = Xoshiro256PlusPlus::seed_from_u64(seed);
    let mut cur_w = prob.strip_width();
    for item_idx in unlocked_indices {
        loop {
            let layout = prob.layout();
            let item = prob.instance().item(item_idx);
            let eval = LBFEvaluator::new(layout, item);
            let (best, _) = search_placement(layout, item, None, eval, LBF_SAMPLE_CONFIG, &mut rng);
            if let Some((d_transf, SampleEval::Clear { .. })) = best {
                prob.place_item(SPPlacement { item_idx, d_transf });
                break;
            }
            cur_w *= 1.25;
            prob.change_strip_width(cur_w)?;
        }
    }

    // Record best feasible unlocked placements & current max_x
    let extract_unlocked = |p: &SPProblem| -> Vec<(usize, DTransformation)> {
        p.layout()
            .placed_items()
            .values()
            .filter(|pi| pi.item().idx() >= num_locked)
            .map(|pi| (pi.item().idx(), pi.d_transf()))
            .collect()
    };
    let compute_cur_max_x = |unlocked: &[(usize, DTransformation)]| -> f64 {
        let mut mx = max_locked_x;
        for &(gidx, dt) in unlocked {
            let pre = sp.item(gidx).shape_orig().pre_transform.translation();
            let (_, verts) = reconstruct_exact_verts(&groups[gidx].orig_verts, (pre.0, pre.1), &dt, pad, groups[gidx].forced_angle);
            let (_, _, x1, _) = bbox_of(&verts);
            if x1 > mx { mx = x1; }
        }
        mx
    };

    let mut best_unlocked = extract_unlocked(&prob);
    let mut best_len = compute_cur_max_x(&best_unlocked);

    // Iteratively shrink strip width while freezing locked_keys via Separator::freeze
    let area_lb = (total_area / req.w).max(max_locked_x);
    let mut shrink_step = 0.03f64;
    let mut sep_cfg = DEFAULT_SPARROW_CONFIG.expl_cfg.separator_config;
    sep_cfg.n_workers = workers.max(1);
    sep_cfg.log_level = log::Level::Error;
    sep_cfg.iter_no_imprv_limit = 70;
    sep_cfg.strike_limit = 2;

    let mut listener = DummySolListener;
    while Instant::now() < deadline && shrink_step >= 0.0015 {
        let target_len = (best_len * (1.0 - shrink_step)).max(max_locked_x + 0.01);
        if target_len < area_lb * 0.99 || target_len >= best_len - 0.1 {
            shrink_step *= 0.5;
            continue;
        }
        let target_strip_w = (target_len - pad).max(1.0) as f32;
        let mut sp_try = sp.clone();
        sp_try.base_strip.set_width(target_strip_w);
        let Ok(mut p_try) = SPProblem::new(sp_try) else {
            shrink_step *= 0.5;
            continue;
        };

        let mut locked_keys: Vec<PItemKey> = Vec::with_capacity(num_locked);
        for &(idx, dt) in &locked_poses {
            let k = p_try.place_item(SPPlacement { item_idx: idx, d_transf: dt });
            locked_keys.push(k);
        }
        for &(idx, dt) in &best_unlocked {
            // Pull unlocked item slightly inward if it sits past new strip width
            let (tx, ty) = dt.translation();
            let clamped_tx = tx.min((target_strip_w - 1.0).max(0.0));
            let dt2 = DTransformation::new(dt.rotation(), (clamped_tx, ty));
            p_try.place_item(SPPlacement { item_idx: idx, d_transf: dt2 });
        }

        let mut sep = Separator::new(p_try, Xoshiro256PlusPlus::seed_from_u64(seed ^ (target_strip_w.to_bits() as u64)), sep_cfg);
        sep.freeze(locked_keys);

        struct DeadlineTerm { dl: Instant }
        impl Terminator for DeadlineTerm {
            fn kill(&self) -> bool { Instant::now() >= self.dl }
            fn new_timeout(&mut self, _: Duration) {}
            fn timeout_at(&self) -> Option<Instant> { Some(self.dl) }
        }
        let step_dl = (Instant::now() + Duration::from_millis(350)).min(deadline);
        let (_sol, ct) = sep.separate(&DeadlineTerm { dl: step_dl }, &mut listener);

        if ct.get_total_loss() == 0.0 {
            let cand_unlocked = extract_unlocked(&sep.prob);
            let cand_len = compute_cur_max_x(&cand_unlocked);
            if cand_len < best_len {
                best_unlocked = cand_unlocked;
                best_len = cand_len;
                continue;
            }
        }
        shrink_step *= 0.5;
    }

    // Assemble final output: locked pieces verbatim + exact reconstructed unlocked pieces
    let mut placed_out: Vec<PlacedOutput> = Vec::with_capacity(num_locked + best_unlocked.len());
    for lp in &req.locked_placements {
        placed_out.push(PlacedOutput {
            set_id: lp.set_id,
            size: lp.size.clone(),
            piece_id: lp.piece_id.clone(),
            angle_deg: lp.angle_deg,
            locked: true,
            vertices: lp.vertices.clone(),
        });
    }
    let mut slot_cursors = vec![0usize; groups.len()];
    for &(gidx, dt) in &best_unlocked {
        let grp = &groups[gidx];
        let cursor = slot_cursors[gidx];
        slot_cursors[gidx] += 1;
        let (set_id, size, piece_id) = grp.slots[cursor.min(grp.slots.len() - 1)].clone();
        let pre = sp.item(gidx).shape_orig().pre_transform.translation();
        let (angle_deg, mut verts) = reconstruct_exact_verts(
            &grp.orig_verts,
            (pre.0, pre.1),
            &dt,
            pad,
            grp.forced_angle,
        );
        let (x0, y0, _, y1) = bbox_of(&verts);
        if x0 < 0.0 && x0 > -0.02 {
            let dx = round6(-x0 + 0.001);
            for v in &mut verts { v[0] = round6(v[0] + dx); }
        }
        if y0 < 0.0 && y0 > -0.02 {
            let dy = round6(-y0 + 0.001);
            for v in &mut verts { v[1] = round6(v[1] + dy); }
        } else if y1 > req.w && y1 < req.w + 0.02 {
            let dy = round6(y1 - req.w + 0.001);
            for v in &mut verts { v[1] = round6(v[1] - dy); }
        }
        placed_out.push(PlacedOutput {
            set_id,
            size,
            piece_id,
            angle_deg,
            locked: false,
            vertices: verts,
        });
    }

    let final_max_x = placed_out
        .iter()
        .map(|p| bbox_of(&p.vertices).2)
        .fold(0.0f64, f64::max);

    Ok((final_max_x, placed_out))
}

fn solve_one(req: &StripRequest) -> StripResponse {
    let t0 = Instant::now();
    let pad = DEFAULT_PAD.max(req.separation_mm as f64);

    // Compute exact total piece area (locked + unlocked)
    let mut total_area = 0.0f64;
    for lp in &req.locked_placements {
        total_area += poly_signed_area(&lp.orig_vertices).abs();
    }
    for it in &req.items {
        total_area += poly_signed_area(&it.vertices).abs() * it.quantity as f64;
    }

    if req.items.is_empty() && req.locked_placements.is_empty() {
        return StripResponse {
            ok: false,
            error: Some("No items to pack".into()),
            length_mm: 0.0,
            efficiency_pct: 0.0,
            pieces_area_mm2: 0.0,
            elapsed_sec: 0.0,
            placements: vec![],
        };
    }

    let result: Result<(f64, Vec<PlacedOutput>)> = if !req.locked_placements.is_empty() {
        run_sparrow_with_locked(req, req.time_limit_sec, req.threads, req.seed, pad)
    } else if req.direction_mode == "per_set_one_way" {
        // Collect unique set_ids ordered deterministically by (size, set_id)
        let mut set_order: BTreeMap<usize, String> = BTreeMap::new();
        for it in &req.items {
            set_order.entry(it.set_id).or_insert_with(|| it.size.clone());
        }
        let sids: Vec<usize> = set_order.keys().copied().collect();

        // Build candidate set-orientation assignments:
        // 1) Alternating 0°/180° (strong head-to-toe interlocking)
        // 2) All 0°
        // 3) Half 0° / Half 180° (in polish mode when >= 3 sets)
        let mut patterns: Vec<HashMap<usize, i32>> = Vec::new();
        let mut alt = HashMap::new();
        for (i, &sid) in sids.iter().enumerate() {
            alt.insert(sid, if i % 2 == 0 { 0 } else { 180 });
        }
        patterns.push(alt);

        if sids.len() >= 2 && (req.quality == "polish" || req.time_limit_sec >= 1.2) {
            let all0: HashMap<usize, i32> = sids.iter().map(|&sid| (sid, 0)).collect();
            patterns.push(all0);
        }
        if sids.len() >= 3 && req.quality == "polish" {
            let half: HashMap<usize, i32> = sids
                .iter()
                .enumerate()
                .map(|(i, &sid)| (sid, if i < sids.len() / 2 { 0 } else { 180 }))
                .collect();
            patterns.push(half);
        }

        let n_runs = patterns.len();
        let per_run_workers = (req.threads / n_runs).max(1);
        let run_results: Vec<Result<(f64, Vec<PlacedOutput>)>> = if n_runs > 1 && req.threads >= 2 {
            patterns
                .par_iter()
                .enumerate()
                .map(|(i, pat)| {
                    run_sparrow_standard(
                        req,
                        Some(pat),
                        req.time_limit_sec,
                        per_run_workers,
                        req.seed.wrapping_add(i as u64 * 131),
                        pad,
                    )
                })
                .collect()
        } else {
            let per_budget = req.time_limit_sec / n_runs as f32;
            patterns
                .iter()
                .enumerate()
                .map(|(i, pat)| {
                    run_sparrow_standard(
                        req,
                        Some(pat),
                        per_budget,
                        req.threads.max(1),
                        req.seed.wrapping_add(i as u64 * 131),
                        pad,
                    )
                })
                .collect()
        };

        run_results
            .into_iter()
            .filter_map(|r| r.ok())
            .min_by(|a, b| a.0.total_cmp(&b.0))
            .ok_or_else(|| anyhow::anyhow!("All per_set_one_way starts failed"))
    } else if req.quality == "polish" && req.threads >= 2 {
        // Multi-start polish in parallel for peak density
        let n_starts = if req.threads >= 4 { 3 } else { 2 };
        let per_w = (req.threads / n_starts).max(1);
        let starts: Vec<Result<(f64, Vec<PlacedOutput>)>> = (0..n_starts)
            .into_par_iter()
            .map(|i| {
                run_sparrow_standard(
                    req,
                    None,
                    req.time_limit_sec,
                    per_w,
                    req.seed.wrapping_add(i as u64 * 97),
                    pad,
                )
            })
            .collect();
        starts
            .into_iter()
            .filter_map(|r| r.ok())
            .min_by(|a, b| a.0.total_cmp(&b.0))
            .ok_or_else(|| anyhow::anyhow!("All polish starts failed"))
    } else {
        run_sparrow_standard(req, None, req.time_limit_sec, req.threads, req.seed, pad)
    };

    let (length_mm, placements) = match result {
        Ok((l, p)) if !p.is_empty() && l > 0.0 => (l, p),
        _ => {
            let fb = shelf_fallback(req, pad);
            let mx = fb.iter().map(|p| bbox_of(&p.vertices).2).fold(0.0f64, f64::max);
            (mx, fb)
        }
    };

    let eff = if length_mm > 0.0 && req.w > 0.0 {
        (total_area / (length_mm * req.w)) * 100.0
    } else {
        0.0
    };

    StripResponse {
        ok: true,
        error: None,
        length_mm: round6(length_mm),
        efficiency_pct: (eff * 100.0).round() / 100.0,
        pieces_area_mm2: (total_area * 100.0).round() / 100.0,
        elapsed_sec: t0.elapsed().as_secs_f64(),
        placements,
    }
}

fn main() -> Result<()> {
    // Enable Sparrow fast collision evaluation globally
    sparrow::eval::fast::ON.store(true, std::sync::atomic::Ordering::Relaxed);

    let args: Vec<String> = std::env::args().collect();
    let get = |k: &str| args.iter().position(|x| x == k).and_then(|i| args.get(i + 1)).cloned();
    let batch_mode = args.iter().any(|x| x == "--batch");
    let pool_threads: usize = get("--pool-threads")
        .and_then(|s| s.parse().ok())
        .unwrap_or_else(|| std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4));

    let in_text = match get("--in") {
        Some(p) => std::fs::read_to_string(&p).with_context(|| format!("read {p}"))?,
        None => {
            use std::io::Read;
            let mut s = String::new();
            std::io::stdin().read_to_string(&mut s)?;
            s
        }
    };

    let out_json = if batch_mode {
        let reqs: Vec<StripRequest> = serde_json::from_str(&in_text).context("parse batch JSON")?;
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(pool_threads.max(1))
            .build()?;
        let responses: Vec<StripResponse> = pool.install(|| {
            reqs.par_iter().map(solve_one).collect()
        });
        serde_json::to_string(&responses)?
    } else {
        let req: StripRequest = serde_json::from_str(&in_text).context("parse single JSON")?;
        let resp = solve_one(&req);
        serde_json::to_string(&resp)?
    };

    match get("--out") {
        Some(p) => std::fs::write(&p, out_json).with_context(|| format!("write {p}"))?,
        None => println!("{out_json}"),
    }
    Ok(())
}
