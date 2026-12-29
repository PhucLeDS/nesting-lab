//! V3-D23: structure-changing moves, used when the search stalls.
//!  A. `lns_perturb`: group ruin-and-recreate (seed piece + its nearest neighbours get a new neighbour relation).
//!  B. `raster_candidates`: coarse raster penetration map of the whole block for one piece (built once per call),
//!     returns the best few global relocation poses (moderate overlap allowed).
//! Both only run behind env knobs (`KAS_LNS`, `KAS_RASTER`); default behaviour is unchanged.
use crate::optimizer::separator::Separator;
use crate::sample::uniform_sampler::{allowed_poses, convert_sample_to_closest_feasible};
use itertools::Itertools;
use jagua_rs::entities::{Item, PItemKey};
use jagua_rs::geometry::geo_traits::{CollidesWith, TransformableFrom};
use jagua_rs::geometry::primitives::{Point, Rect};
use jagua_rs::geometry::DTransformation;
use rand::prelude::IndexedRandom;
use rand::{Rng, RngExt};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};

/// Counters (process-global; one block per process in `blk batch --jobs 1`).
pub static LNS_EXPL_TRIED: AtomicU64 = AtomicU64::new(0);
pub static LNS_EXPL_OK: AtomicU64 = AtomicU64::new(0);
pub static LNS_CMPR_TRIED: AtomicU64 = AtomicU64::new(0);
pub static LNS_CMPR_OK: AtomicU64 = AtomicU64::new(0);
pub static RAS_TRIED: AtomicU64 = AtomicU64::new(0);
pub static RAS_CAND: AtomicU64 = AtomicU64::new(0);
pub static RAS_OK: AtomicU64 = AtomicU64::new(0);
pub static RAS_BUILD_NS: AtomicU64 = AtomicU64::new(0);
pub static STRUCT_ATTEMPT_NS: AtomicU64 = AtomicU64::new(0);

pub fn log_counters(stage: &str) {
    if !crate::config::knobs().struct_log { return; }
    eprintln!("STRUCTLOG {stage} lns_expl {}/{} lns_cmpr {}/{} raster calls {} cands {} ok {} build_ms {:.1} struct_attempt_ms {:.1}",
        LNS_EXPL_OK.load(Relaxed), LNS_EXPL_TRIED.load(Relaxed), LNS_CMPR_OK.load(Relaxed), LNS_CMPR_TRIED.load(Relaxed),
        RAS_TRIED.load(Relaxed), RAS_CAND.load(Relaxed), RAS_OK.load(Relaxed),
        RAS_BUILD_NS.load(Relaxed) as f64 / 1e6, STRUCT_ATTEMPT_NS.load(Relaxed) as f64 / 1e6);
}

/// Pose of `item` with rotation `rot` whose shape centroid lies at `target`, shifted (if possible) to stay inside `cb`.
fn pose_at_centroid(item: &Item, rot: f32, reflected: bool, target: (f32, f32), cb: &Rect) -> DTransformation {
    let mut buf = item.shape_cd().as_ref().clone();
    let pose0 = DTransformation::new(rot, (0.0, 0.0)).with_reflection(reflected);
    let sh = buf.transform_from(item.shape_cd().as_ref(), &pose0.compose());
    let c = sh.centroid();
    let b = sh.bbox();
    let (mut tx, mut ty) = (target.0 - c.0, target.1 - c.1);
    if b.x_min + tx < cb.x_min { tx = cb.x_min - b.x_min; }
    if b.x_max + tx > cb.x_max { tx = cb.x_max - b.x_max; }
    if b.y_min + ty < cb.y_min { ty = cb.y_min - b.y_min; }
    if b.y_max + ty > cb.y_max { ty = cb.y_max - b.y_max; }
    DTransformation::new(rot, (tx, ty)).with_reflection(reflected)
}

/// A. Group ruin-and-recreate. Picks a seed piece (random large / strip-defining / most concave large piece), takes
/// its `n_nb` nearest neighbours, and gives the group a new neighbour relation: cyclic permutation of the group's
/// slots (50 %) or random re-sampling of positions inside the group's bounding box (50 %), each piece with
/// probability 1/2 getting a random allowed rotation. Returns false if nothing was changed.
pub fn lns_perturb(sep: &mut Separator, n_nb: usize) -> bool {
    struct P { pk: PItemKey, c: (f32, f32), r: f32, hull: f32, concav: f32, xmax: f32 }
    let ps: Vec<P> = sep.prob.layout().placed_items().iter().map(|(pk, pi)| {
        let sh = pi.shape();
        let c = sh.centroid();
        let hull = sh.surrogate().convex_hull_area;
        P { pk, c: (c.0, c.1), r: sh.diameter() * 0.5, hull, concav: 1.0 - sh.area() / hull.max(1e-6), xmax: sh.bbox().x_max }
    }).collect();
    if ps.len() < 3 { return false; }
    let mut hs = ps.iter().map(|p| p.hull).collect_vec();
    hs.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let med = hs[hs.len() / 2];
    let large = ps.iter().filter(|p| p.hull >= med).collect_vec();
    let seed: &P = match sep.rng.random_range(0..3u8) {
        0 => *large.choose(&mut sep.rng).unwrap(),
        1 => { // one of the 4 pieces reaching furthest right (they define the strip width)
            let mut v = ps.iter().collect_vec();
            v.sort_by(|a, b| b.xmax.partial_cmp(&a.xmax).unwrap());
            v.truncate(4);
            *v.choose(&mut sep.rng).unwrap()
        }
        _ => large.iter().copied().max_by(|a, b| (a.concav + 0.2 * sep.rng.random::<f32>()).partial_cmp(&(b.concav + 0.2 * sep.rng.random::<f32>())).unwrap()).unwrap(),
    };
    let gap = |p: &P| ((p.c.0 - seed.c.0).powi(2) + (p.c.1 - seed.c.1).powi(2)).sqrt() - p.r - seed.r;
    let mut nbs = ps.iter().filter(|p| p.pk != seed.pk).collect_vec();
    nbs.sort_by(|a, b| gap(a).partial_cmp(&gap(b)).unwrap());
    nbs.truncate(n_nb.max(1));
    let mut group = vec![seed];
    group.extend(nbs);
    let n = group.len();

    let cb = sep.prob.layout().container().outer_cd().bbox();
    let slots = group.iter().map(|p| p.c).collect_vec();
    let (gx0, gx1) = group.iter().fold((f32::MAX, f32::MIN), |(a, b), p| (a.min(p.c.0 - p.r), b.max(p.c.0 + p.r)));
    let (gy0, gy1) = group.iter().fold((f32::MAX, f32::MIN), |(a, b), p| (a.min(p.c.1 - p.r), b.max(p.c.1 + p.r)));
    let permute = sep.rng.random::<f32>() < 0.5;
    let shift = if n > 1 { sep.rng.random_range(1..n) } else { 0 };
    let mut new_dts = vec![];
    for (i, p) in group.iter().enumerate() {
        let pi = &sep.prob.layout().placed_items()[p.pk];
        let item = pi.item();
        let old = pi.d_transf();
        let target = if permute { slots[(i + shift) % n] } else {
            (sep.rng.random_range(gx0..gx1.max(gx0 + 1.0)).clamp(cb.x_min, cb.x_max), sep.rng.random_range(gy0..gy1.max(gy0 + 1.0)).clamp(cb.y_min, cb.y_max))
        };
        let (refl, rot) = if sep.rng.random::<f32>() < 0.5 {
            allowed_poses(item).collect_vec().choose(&mut sep.rng).copied().unwrap_or((old.reflected, old.rotation()))
        } else { (old.reflected, old.rotation()) };
        let dt = convert_sample_to_closest_feasible(DTransformation::new(rot, (0.0, 0.0)).with_reflection(refl), item);
        new_dts.push((p.pk, pose_at_centroid(item, dt.rotation(), dt.reflected, target, &cb)));
    }
    for (pk, dt) in new_dts { sep.move_item(pk, dt); }
    true
}

/// B result: the piece (type index + its pose in the current layout) and candidate poses, best first.
pub struct RasterPlan { pub item_idx: usize, pub old_dt: DTransformation, pub cands: Vec<DTransformation> }

/// Rasterise `sh` into `grid` (counts) with +1 / -1 (`add`).
fn stamp(grid: &mut [u8], nx: usize, ny: usize, cb: &Rect, cell: f32, sh: &jagua_rs::geometry::primitives::SPolygon, add: bool) {
    let b = sh.bbox();
    let i0 = (((b.x_min - cb.x_min) / cell).floor().max(0.0)) as usize;
    let i1 = ((((b.x_max - cb.x_min) / cell).ceil()) as usize).min(nx);
    let j0 = (((b.y_min - cb.y_min) / cell).floor().max(0.0)) as usize;
    let j1 = ((((b.y_max - cb.y_min) / cell).ceil()) as usize).min(ny);
    for j in j0..j1 { for i in i0..i1 {
        let p = Point(cb.x_min + (i as f32 + 0.5) * cell, cb.y_min + (j as f32 + 0.5) * cell);
        if sh.collides_with(&p) { let g = &mut grid[j * nx + i]; *g = if add { g.saturating_add(1) } else { g.saturating_sub(1) }; }
    } }
}

/// B. Raster penetration map. Built ONCE per call: occupancy counts of all pieces on a `cell` mm grid; one piece is
/// chosen (biased to pieces surrounded by free cells, or defining the strip's right edge), removed from the map, and for
/// `n_rot` rotations the overlap (number of occupied cells under the piece's raster mask) is evaluated at every grid
/// position of its centroid. The best `n_cand` spatially separated positions (moderate overlap allowed) are returned.
pub fn raster_candidates(sep: &mut Separator, n_cand: usize, cell: f32) -> Option<RasterPlan> {
    let t0 = std::time::Instant::now();
    let l = sep.prob.layout();
    if l.placed_items().len() < 3 { return None; }
    let cb = l.container().outer_cd().bbox();
    let nx = ((cb.x_max - cb.x_min) / cell).ceil().max(1.0) as usize;
    let ny = ((cb.y_max - cb.y_min) / cell).ceil().max(1.0) as usize;
    let mut grid = vec![0u8; nx * ny];
    for pi in l.placed_items().values() { stamp(&mut grid, nx, ny, &cb, cell, pi.shape(), true); }

    // piece choice: weight = free cells in the bbox expanded by 40 mm, among larger-than-median pieces; 25 %: a right-edge piece
    let mut hs = l.placed_items().values().map(|p| p.shape().surrogate().convex_hull_area).collect_vec();
    hs.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let med = hs[hs.len() / 2];
    let cand_pieces = l.placed_items().iter().filter(|(_, p)| p.shape().surrogate().convex_hull_area >= med).collect_vec();
    let free_near = |sh: &jagua_rs::geometry::primitives::SPolygon| -> f32 {
        let b = sh.bbox();
        let m = 40.0;
        let i0 = (((b.x_min - m - cb.x_min) / cell).floor().max(0.0)) as usize;
        let i1 = ((((b.x_max + m - cb.x_min) / cell).ceil()) as usize).min(nx);
        let j0 = (((b.y_min - m - cb.y_min) / cell).floor().max(0.0)) as usize;
        let j1 = ((((b.y_max + m - cb.y_min) / cell).ceil()) as usize).min(ny);
        let mut f = 0u32;
        for j in j0..j1 { for i in i0..i1 { if grid[j * nx + i] == 0 { f += 1; } } }
        f as f32
    };
    let pk = if sep.rng.random::<f32>() < 0.25 {
        let mut v = l.placed_items().iter().collect_vec();
        v.sort_by(|a, b| b.1.shape().bbox().x_max.partial_cmp(&a.1.shape().bbox().x_max).unwrap());
        v.truncate(4);
        v.choose(&mut sep.rng).map(|(k, _)| *k)?
    } else {
        let w = cand_pieces.iter().map(|(_, p)| free_near(p.shape()) + 1.0).collect_vec();
        let tot: f32 = w.iter().sum();
        let mut u = sep.rng.random::<f32>() * tot;
        let mut pick = cand_pieces[0].0;
        for (k, wk) in cand_pieces.iter().zip(w.iter()) { if u <= *wk { pick = k.0; break; } u -= *wk; }
        pick
    };
    let pi = &l.placed_items()[pk];
    let item = pi.item();
    let old_dt = pi.d_transf();
    let old_c = pi.shape().centroid();
    let diam = pi.shape().diameter();
    stamp(&mut grid, nx, ny, &cb, cell, pi.shape(), false);

    // rotations: current, +180, and a few random allowed ones
    let poses = allowed_poses(item).collect_vec();
    let mut rots: Vec<(bool, f32)> = vec![(old_dt.reflected, old_dt.rotation())];
    rots.push((old_dt.reflected, old_dt.rotation() + std::f32::consts::PI));
    for _ in 0..4 { if let Some(p) = poses.choose(&mut sep.rng) { rots.push(*p); } }
    let rots = rots.into_iter().map(|(rf, r)| { let d = convert_sample_to_closest_feasible(DTransformation::new(r, (0.0, 0.0)).with_reflection(rf), item); (d.reflected, d.rotation()) })
        .unique_by(|(rf, r)| (*rf, (r * 1000.0) as i32)).collect_vec();

    let cut_frac: f32 = std::env::var("KAS_RASTER_CUT").ok().and_then(|v| v.parse().ok()).unwrap_or(0.5);
    let mut found: Vec<(f32, DTransformation)> = vec![];
    for (rf, r) in rots {
        let mut buf = item.shape_cd().as_ref().clone();
        let pose0 = DTransformation::new(r, (0.0, 0.0)).with_reflection(rf);
        let sh = buf.transform_from(item.shape_cd().as_ref(), &pose0.compose());
        let (c0, b0) = (sh.centroid(), sh.bbox());
        // mask: cell offsets (di, dj) from the centroid cell whose centre (relative to centroid) is inside the shape
        let mut mask: Vec<(i32, i32)> = vec![];
        let (di0, di1) = (((b0.x_min - c0.0) / cell).floor() as i32, ((b0.x_max - c0.0) / cell).ceil() as i32);
        let (dj0, dj1) = (((b0.y_min - c0.1) / cell).floor() as i32, ((b0.y_max - c0.1) / cell).ceil() as i32);
        for dj in dj0..=dj1 { for di in di0..=di1 {
            if sh.collides_with(&Point(c0.0 + di as f32 * cell, c0.1 + dj as f32 * cell)) { mask.push((di, dj)); }
        } }
        if mask.is_empty() { continue; }
        let cutoff = (cut_frac * mask.len() as f32) as u32;
        // valid centroid-cell centres: whole bbox inside the container
        let cx_lo = cb.x_min + (c0.0 - b0.x_min); let cx_hi = cb.x_max - (b0.x_max - c0.0);
        let cy_lo = cb.y_min + (c0.1 - b0.y_min); let cy_hi = cb.y_max - (b0.y_max - c0.1);
        if cx_lo > cx_hi || cy_lo > cy_hi { continue; }
        let (ci0, ci1) = (((cx_lo - cb.x_min) / cell).ceil().max(0.0) as i32, (((cx_hi - cb.x_min) / cell).floor() as i32).min(nx as i32 - 1));
        let (cj0, cj1) = (((cy_lo - cb.y_min) / cell).ceil().max(0.0) as i32, (((cy_hi - cb.y_min) / cell).floor() as i32).min(ny as i32 - 1));
        for cj in cj0..=cj1 { for ci in ci0..=ci1 {
            let (cx, cy) = (cb.x_min + (ci as f32 + 0.5) * cell, cb.y_min + (cj as f32 + 0.5) * cell);
            if ((cx - old_c.0).powi(2) + (cy - old_c.1).powi(2)).sqrt() < 0.5 * diam { continue; }
            let mut cost = 0u32;
            for &(di, dj) in &mask {
                let (i, j) = (ci + di, cj + dj);
                if i < 0 || j < 0 || i >= nx as i32 || j >= ny as i32 { cost += 1; }
                else if grid[j as usize * nx + i as usize] > 0 { cost += 1; }
                if cost > cutoff { break; }
            }
            if cost <= cutoff {
                let dt = DTransformation::new(r, (cx - c0.0, cy - c0.1)).with_reflection(rf);
                found.push((cost as f32 / mask.len() as f32, dt));
            }
        } }
    }
    found.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
    // greedy spatially separated selection (centroid-cell separation 0.4 * diameter)
    let mut picked: Vec<(f32, DTransformation)> = vec![];
    for (cost, dt) in found {
        let t = dt.translation();
        if picked.iter().all(|(_, o)| { let ot = o.translation(); ((t.0 - ot.0).powi(2) + (t.1 - ot.1).powi(2)).sqrt() > 0.4 * diam }) {
            picked.push((cost, dt));
            if picked.len() >= n_cand { break; }
        }
    }
    RAS_TRIED.fetch_add(1, Relaxed);
    RAS_BUILD_NS.fetch_add(t0.elapsed().as_nanos() as u64, Relaxed);
    if picked.is_empty() { return None; }
    Some(RasterPlan { item_idx: item.idx(), old_dt, cands: picked.into_iter().map(|(_, d)| d).collect() })
}

/// Find the placed item of type `item_idx` whose pose is closest to `dt` (keys are not stable across restores).
pub fn find_key(sep: &Separator, item_idx: usize, dt: &DTransformation) -> Option<PItemKey> {
    let t = dt.translation();
    sep.prob.layout().placed_items().iter()
        .filter(|(_, p)| p.item().idx() == item_idx)
        .min_by(|a, b| {
            let d = |p: &jagua_rs::entities::PlacedItem| { let q = p.d_transf().translation(); (q.0 - t.0).powi(2) + (q.1 - t.1).powi(2) };
            d(a.1).partial_cmp(&d(b.1)).unwrap()
        }).map(|(k, _)| k)
}
