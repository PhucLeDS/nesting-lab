//! Finals data model: official JSON input/output, orientation modes (all_one_way,
//! set_one_way, free_180), per-piece angle locks, manual locked placements,
//! Jagua SPInstance construction (0 mm knife gap!), and exact Section 5 export.
use crate::lp2::{poly_area_signed, ExactPiece, ExactShape, P2};
use anyhow::{bail, Context, Result};
use jagua_rs::entities::Item;
use jagua_rs::geometry::DTransformation;
use jagua_rs::io::import::Importer;
use jagua_rs::probs::spp::entities::{SPInstance, Strip};
use jagua_rs::probs::spp::io::ext_repr::ExtSPInstance;
use serde::{Deserialize, Serialize};
use sparrow::config::DEFAULT_SPARROW_CONFIG;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::sync::Arc;

/// Tiny collision separation in Jagua (0.005 mm vs old 1.005 mm!) to absorb f32 rounding
/// while giving 0.000 mm overlap in exact f64. LP2 then squeezes to 0.001 mm on exact outlines.
pub const SEP_CD: f32 = 0.005;
pub const PAD_CD: f64 = 0.005;

#[cfg(feature = "simd")]
pub type SharedNfpTab = Arc<sparrow::eval::nfp45::Tables>;
#[cfg(not(feature = "simd"))]
pub type SharedNfpTab = Arc<()>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OrientMode {
    AllOneWay,
    SetOneWay,
    Free180,
}

impl OrientMode {
    pub fn parse(s: &str) -> Result<Self> {
        match s {
            "all_one_way" => Ok(Self::AllOneWay),
            "set_one_way" => Ok(Self::SetOneWay),
            "free_180" => Ok(Self::Free180),
            _ => bail!("invalid mode {s:?}; expected all_one_way | set_one_way | free_180"),
        }
    }
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::AllOneWay => "all_one_way",
            Self::SetOneWay => "set_one_way",
            Self::Free180 => "free_180",
        }
    }
}

#[derive(Debug, Deserialize)]
pub struct RawPiece {
    pub id: String,
    pub size: String,
    pub quantity: usize,
    pub vertices: Vec<P2>,
}

#[derive(Debug, Deserialize)]
pub struct RawInput {
    #[serde(rename = "W")]
    pub w: f64,
    #[serde(default)]
    pub order: BTreeMap<String, usize>,
    pub pieces: Vec<RawPiece>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct LockedInput {
    pub set_id: usize,
    pub size: String,
    pub piece_id: String,
    pub vertices: Vec<P2>,
}

/// Official placement JSON container read by `--stitch`.
#[derive(Debug, Clone, Deserialize)]
pub struct BlockFile {
    pub placements: Vec<LockedInput>,
}

/// Parsed sub-block shifted to `min_x == 0`, ready to stitch into a larger marker.
#[derive(Clone)]
pub struct StitchBlock {
    pub len_mm: f64,
    /// `(local_set_id, shape_id, rot180, t)`
    pub pieces: Vec<(usize, usize, bool, P2)>,
}

/// Unique `(size, piece_id)` template in the marker.
#[derive(Clone)]
pub struct PieceType {
    pub size: String,
    pub id: String,
    pub qty_per_set: usize,
    pub orig_verts: Vec<P2>,
    pub area: f64,
}

/// One Jagua item bucket (immutable across parallel worker variants so NFP tables are shared!).
#[derive(Clone)]
pub struct MarkerItem {
    pub shape_id: usize,
    pub fixed_rot180: Option<bool>,
    pub item: Arc<Item>,
}

/// Resolved locked placement bound to a specific `(set_id, marker_item_idx)`.
#[derive(Clone, Debug)]
pub struct ResolvedLock {
    pub set_id: usize,
    pub shape_id: usize,
    pub marker_item_idx: usize,
    pub rot180: bool,
    pub t: P2,
    pub d_transf: DTransformation,
}

/// A concrete set-orientation assignment for one parallel worker run.
#[derive(Clone)]
pub struct VariantPlan {
    /// Ordered set slots `(set_id, size, forced_rot180)`.
    pub sets: Vec<(usize, String, Option<bool>)>,
    /// Total demand per `marker_item_idx` (includes locked pieces).
    pub demands: Vec<usize>,
}

/// Pre-imported dataset geometry + Jagua items + shared lazy NFP180 tables,
/// reused across all ratios, seeds, and worker threads inside long-lived `finals-worker`!
pub struct DatasetPrepared {
    pub w_fabric: f64,
    pub min_gap_mm: f64,
    pub mode: OrientMode,
    pub piece_angles: HashMap<String, i32>,
    pub shapes: Arc<Vec<PieceType>>,
    pub exact_shapes: Arc<Vec<ExactShape>>,
    pub shape_lookup: Arc<HashMap<(String, String), usize>>,
    pub area_by_size: Arc<HashMap<String, f64>>,
    pub marker_items: Arc<Vec<MarkerItem>>,
    pub bucket_lookup: Arc<HashMap<(usize, Option<bool>), usize>>,
    pub base_strip: Strip,
    pub nfp_tab: Option<SharedNfpTab>,
}

/// Complete marker nesting task shared (read-only) across all parallel worker threads.
pub struct MarkerTask {
    pub w_fabric: f64,
    pub min_gap_mm: f64,
    pub mode: OrientMode,
    pub ratio: BTreeMap<String, usize>,
    pub shapes: Arc<Vec<PieceType>>,
    pub exact_shapes: Arc<Vec<ExactShape>>,
    pub shape_lookup: Arc<HashMap<(String, String), usize>>,
    pub area_by_size: Arc<HashMap<String, f64>>,
    pub marker_items: Arc<Vec<MarkerItem>>,
    /// `(shape_id, fixed_rot180) -> marker_item_idx`
    pub bucket_lookup: Arc<HashMap<(usize, Option<bool>), usize>>,
    pub locked_sets: Vec<(usize, String, Option<bool>)>,
    pub locked: Vec<ResolvedLock>,
    pub base_strip: Strip,
    pub total_piece_area: f64,
    pub total_pieces: usize,
}

/// Fit exact 0° or 180° rigid transform (Section 5) from `orig` to `placed`.
pub fn fit_rigid_0_or_180(orig: &[P2], placed: &[P2], tol: f64) -> Option<(bool, P2)> {
    let n = orig.len();
    if placed.len() != n || n < 3 { return None; }
    let inv = 1.0 / n as f64;
    let (mut tx0, mut ty0, mut tx1, mut ty1) = (0.0, 0.0, 0.0, 0.0);
    for (p, q) in orig.iter().zip(placed) {
        tx0 += q[0] - p[0]; ty0 += q[1] - p[1];
        tx1 += q[0] + p[0]; ty1 += q[1] + p[1];
    }
    tx0 *= inv; ty0 *= inv; tx1 *= inv; ty1 *= inv;
    let e0 = orig.iter().zip(placed).map(|(p, q)| (q[0] - (tx0 + p[0])).hypot(q[1] - (ty0 + p[1]))).fold(0.0f64, f64::max);
    let e1 = orig.iter().zip(placed).map(|(p, q)| (q[0] - (tx1 - p[0])).hypot(q[1] - (ty1 - p[1]))).fold(0.0f64, f64::max);
    if e0 <= e1 {
        (e0 <= tol).then_some((false, [tx0, ty0]))
    } else {
        (e1 <= tol).then_some((true, [tx1, ty1]))
    }
}

fn resolve_piece_angle(piece_angles: &HashMap<String, i32>, size: &str, id: &str) -> Option<bool> {
    for k in [format!("{size}:{id}"), format!("{id}:{size}"), id.to_string()] {
        if let Some(&ang) = piece_angles.get(&k) {
            if ang == 0 { return Some(false); }
            if ang == 180 { return Some(true); }
        }
    }
    None
}

fn import_jagua_buckets(
    w_fabric: f64,
    pad_shift: f64,
    sep_cd: f32,
    shapes: &[PieceType],
    bucket_defs: &[(usize, Option<bool>)],
) -> Result<(Vec<MarkerItem>, Strip)> {
    let ext_items: Vec<serde_json::Value> = bucket_defs.iter().enumerate().map(|(i, &(shape_id, fixed_rot))| {
        let sh = &shapes[shape_id];
        let angles: Vec<f64> = match fixed_rot {
            Some(false) => vec![0.0],
            Some(true) => vec![180.0],
            None => vec![0.0, 180.0],
        };
        serde_json::json!({
            "id": i,
            "demand": 1,
            "orientation": {"rotation": {"mode": "discrete", "angles": angles}},
            "shape": {"type": "simple_polygon", "data": sh.orig_verts}
        })
    }).collect();

    let ext_val = serde_json::json!({
        "name": "finals_marker",
        "min_item_separation": sep_cd,
        "strip_height": w_fabric - 2.0 * pad_shift,
        "items": ext_items
    });
    let ext: ExtSPInstance = serde_json::from_value(ext_val)?;
    let mut cfg = DEFAULT_SPARROW_CONFIG;
    cfg.cde_config.item_surrogate_config.n_pole_limits = [(20, 0.0), (10, 0.8), (8, 0.9)];
    cfg.poly_simpl_tolerance = Some(0.0008);
    let imp = Importer::new(cfg.cde_config, cfg.poly_simpl_tolerance, cfg.narrow_concavity_cutoff_ratio);
    let sp = jagua_rs::probs::spp::io::import_instance(&imp, &ext)?;

    let marker_items: Vec<MarkerItem> = bucket_defs.iter().zip(sp.items.iter()).map(|(&(shape_id, fixed_rot180), (item, _))| {
        MarkerItem { shape_id, fixed_rot180, item: item.clone() }
    }).collect();
    Ok((marker_items, sp.base_strip))
}

#[allow(clippy::too_many_arguments)]
fn resolve_locked_placements(
    raw_locked: &[LockedInput],
    ratio: &BTreeMap<String, usize>,
    mode: OrientMode,
    piece_angles: &HashMap<String, i32>,
    pad_shift: f64,
    shapes: &[PieceType],
    shape_lookup: &HashMap<(String, String), usize>,
    marker_items: &[MarkerItem],
    bucket_lookup: &HashMap<(usize, Option<bool>), usize>,
) -> Result<(Vec<(usize, String, Option<bool>)>, Vec<ResolvedLock>)> {
    if raw_locked.is_empty() {
        return Ok((vec![], vec![]));
    }
    let mut locked_by_set: BTreeMap<usize, Vec<(usize, bool, P2)>> = BTreeMap::new();
    for lk in raw_locked {
        anyhow::ensure!(ratio.contains_key(&lk.size), "locked piece {}:{} not in marker", lk.size, lk.piece_id);
        let &sid = shape_lookup.get(&(lk.size.clone(), lk.piece_id.clone()))
            .with_context(|| format!("locked piece {}:{} not in marker", lk.size, lk.piece_id))?;
        let (rot180, t) = fit_rigid_0_or_180(&shapes[sid].orig_verts, &lk.vertices, 0.02)
            .with_context(|| format!("locked piece {}:{} invalid 0/180 transform", lk.size, lk.piece_id))?;
        if mode == OrientMode::AllOneWay && rot180 {
            bail!("locked piece {}:{} rotated 180° in all_one_way mode", lk.size, lk.piece_id);
        }
        if mode == OrientMode::Free180 {
            if let Some(pa) = resolve_piece_angle(piece_angles, &lk.size, &lk.piece_id) {
                anyhow::ensure!(pa == rot180, "locked piece {}:{} conflicts with piece_angles", lk.size, lk.piece_id);
            }
        }
        locked_by_set.entry(lk.set_id).or_default().push((sid, rot180, t));
    }

    let mut locked_sets: Vec<(usize, String, Option<bool>)> = vec![];
    let mut rem_check = ratio.clone();
    for (&set_id, items) in &locked_by_set {
        let sz = shapes[items[0].0].size.clone();
        anyhow::ensure!(items.iter().all(|(sid, _, _)| shapes[*sid].size == sz), "locked set_id {set_id} mixes sizes");
        let forced = match mode {
            OrientMode::AllOneWay => Some(false),
            OrientMode::SetOneWay => {
                let r0 = items[0].1;
                anyhow::ensure!(items.iter().all(|(_, r, _)| *r == r0), "locked set_id {set_id} mixes 0/180 in set_one_way");
                Some(r0)
            }
            OrientMode::Free180 => None,
        };
        let rem = rem_check.get_mut(&sz).with_context(|| format!("locked set_id {set_id} size {sz} not in ratio"))?;
        anyhow::ensure!(*rem > 0, "too many locked sets for size {sz}");
        *rem -= 1;
        locked_sets.push((set_id, sz, forced));
    }

    let set_ori_map: HashMap<usize, Option<bool>> = locked_sets.iter().map(|(id, _, o)| (*id, *o)).collect();
    let mut locked: Vec<ResolvedLock> = vec![];
    for (&set_id, items) in &locked_by_set {
        let set_ori = set_ori_map[&set_id];
        let mut per_shape_count: HashMap<usize, usize> = HashMap::new();
        for &(shape_id, rot180, t) in items {
            let c = per_shape_count.entry(shape_id).or_insert(0);
            *c += 1;
            anyhow::ensure!(*c <= shapes[shape_id].qty_per_set, "too many locked copies of {}:{} in set {set_id}", shapes[shape_id].size, shapes[shape_id].id);
            let fixed_rot = match mode {
                OrientMode::AllOneWay => Some(false),
                OrientMode::SetOneWay => set_ori,
                OrientMode::Free180 => resolve_piece_angle(piece_angles, &shapes[shape_id].size, &shapes[shape_id].id),
            };
            let b = bucket_lookup[&(shape_id, fixed_rot)];
            let pre = marker_items[b].item.shape_orig().pre_transform.translation();
            let (tx, ty) = if !rot180 {
                (t[0] - pad_shift - pre.0 as f64, t[1] - pad_shift - pre.1 as f64)
            } else {
                (t[0] - pad_shift + pre.0 as f64, t[1] - pad_shift + pre.1 as f64)
            };
            let rot = if rot180 { std::f32::consts::PI } else { 0.0 };
            locked.push(ResolvedLock {
                set_id,
                shape_id,
                marker_item_idx: b,
                rot180,
                t,
                d_transf: DTransformation::new(rot, (tx as f32, ty as f32)),
            });
        }
    }
    Ok((locked_sets, locked))
}

impl DatasetPrepared {
    /// Pre-import ALL pieces across ALL sizes in `raw` ONCE and allocate shared lazy NFP180
    /// tables (`<= 256` buckets) so every ratio & worker thread reuses the exact same Jagua
    /// geometry and warm NFP grids with zero cold-start penalty!
    pub fn build(
        raw: &RawInput,
        mode: OrientMode,
        piece_angles: &HashMap<String, i32>,
        min_gap_mm: f64,
    ) -> Result<Self> {
        let min_gap_mm = if min_gap_mm.is_finite() && min_gap_mm > 0.0 { min_gap_mm } else { 0.0 };
        let pad_shift = PAD_CD - min_gap_mm;
        let sep_cd = (min_gap_mm + SEP_CD as f64) as f32;

        let mut shapes: Vec<PieceType> = vec![];
        let mut exact_shapes: Vec<ExactShape> = vec![];
        let mut shape_lookup: HashMap<(String, String), usize> = HashMap::new();
        let mut area_by_size: HashMap<String, f64> = HashMap::new();

        for p in &raw.pieces {
            if p.quantity == 0 { continue; }
            let a = poly_area_signed(&p.vertices).abs();
            anyhow::ensure!(a > 0.0, "piece {}:{} has non-positive area", p.size, p.id);
            let idx = shapes.len();
            shape_lookup.insert((p.size.clone(), p.id.clone()), idx);
            *area_by_size.entry(p.size.clone()).or_insert(0.0) += a * p.quantity as f64;
            exact_shapes.push(ExactShape::new(&p.vertices));
            shapes.push(PieceType {
                size: p.size.clone(),
                id: p.id.clone(),
                qty_per_set: p.quantity,
                orig_verts: p.vertices.clone(),
                area: a,
            });
        }
        anyhow::ensure!(!shapes.is_empty(), "dataset has no valid pieces");

        let mut bucket_defs: Vec<(usize, Option<bool>)> = vec![];
        let mut bucket_lookup: HashMap<(usize, Option<bool>), usize> = HashMap::new();
        for (shape_id, sh) in shapes.iter().enumerate() {
            match mode {
                OrientMode::AllOneWay => {
                    let i = bucket_defs.len();
                    bucket_defs.push((shape_id, Some(false)));
                    bucket_lookup.insert((shape_id, Some(false)), i);
                }
                OrientMode::SetOneWay => {
                    // Always allocate both 0° and 180° buckets so 1-set, multi-set, and locked
                    // markers share the exact same Jagua items and NFP180 tables!
                    for rot in [Some(false), Some(true)] {
                        let i = bucket_defs.len();
                        bucket_defs.push((shape_id, rot));
                        bucket_lookup.insert((shape_id, rot), i);
                    }
                }
                OrientMode::Free180 => {
                    let ang = resolve_piece_angle(piece_angles, &sh.size, &sh.id);
                    let i = bucket_defs.len();
                    bucket_defs.push((shape_id, ang));
                    bucket_lookup.insert((shape_id, ang), i);
                }
            }
        }

        let (marker_items, base_strip) = import_jagua_buckets(raw.w, pad_shift, sep_cd, &shapes, &bucket_defs)?;

        #[cfg(feature = "simd")]
        let nfp_tab = if std::env::var("NFP").ok().as_deref() == Some("0") || marker_items.len() > 256 {
            None
        } else {
            let cd_shapes: Vec<_> = marker_items.iter().map(|m| m.item.shape_cd().as_ref()).collect();
            let cells: f64 = if cd_shapes.len() <= 32 { 2048.0 } else if cd_shapes.len() <= 96 { 1024.0 } else { 512.0 };
            sparrow::eval::nfp45::Tables::new(&cd_shapes, cells).map(Arc::new)
        };
        #[cfg(not(feature = "simd"))]
        let nfp_tab: Option<SharedNfpTab> = None;

        Ok(Self {
            w_fabric: raw.w,
            min_gap_mm,
            mode,
            piece_angles: piece_angles.clone(),
            shapes: Arc::new(shapes),
            exact_shapes: Arc::new(exact_shapes),
            shape_lookup: Arc::new(shape_lookup),
            area_by_size: Arc::new(area_by_size),
            marker_items: Arc::new(marker_items),
            bucket_lookup: Arc::new(bucket_lookup),
            base_strip,
            nfp_tab,
        })
    }
}

impl MarkerTask {
    /// Coordinate offset from Jagua internal strip coordinates to world fabric coordinates.
    /// Jagua inflates items and deflates the strip by `sep_cd / 2 = (min_gap_mm + SEP_CD) / 2`,
    /// so `pad_shift = PAD_CD - min_gap_mm` keeps pieces strictly `>= min_gap_mm` apart while
    /// preserving `[0, W]` fabric edge clearance without wasting `2 * min_gap_mm` on top/bottom edges.
    #[inline]
    pub fn pad_shift(&self) -> f64 {
        PAD_CD - self.min_gap_mm
    }

    /// Zero-copy task construction from a cached `DatasetPrepared` (reuses pre-imported
    /// Jagua shapes, exact convex parts, and warm shared `nfp45::Tables` across all ratios!).
    pub fn from_prepared(
        prep: &DatasetPrepared,
        ratio: &BTreeMap<String, usize>,
        raw_locked: &[LockedInput],
    ) -> Result<Self> {
        let ratio: BTreeMap<String, usize> = ratio.iter().filter(|&(_, &c)| c > 0).map(|(k, &v)| (k.clone(), v)).collect();
        anyhow::ensure!(!ratio.is_empty(), "marker ratio is empty");
        for sz in ratio.keys() {
            anyhow::ensure!(prep.area_by_size.contains_key(sz), "size {sz} has no pieces in input");
        }
        let pad_shift = PAD_CD - prep.min_gap_mm;
        let (locked_sets, locked) = resolve_locked_placements(
            raw_locked,
            &ratio,
            prep.mode,
            &prep.piece_angles,
            pad_shift,
            &prep.shapes,
            &prep.shape_lookup,
            &prep.marker_items,
            &prep.bucket_lookup,
        )?;
        let total_piece_area: f64 = prep.shapes.iter()
            .map(|sh| sh.area * sh.qty_per_set as f64 * ratio.get(&sh.size).copied().unwrap_or(0) as f64)
            .sum();
        let total_pieces: usize = prep.shapes.iter()
            .map(|sh| sh.qty_per_set * ratio.get(&sh.size).copied().unwrap_or(0))
            .sum();

        Ok(Self {
            w_fabric: prep.w_fabric,
            min_gap_mm: prep.min_gap_mm,
            mode: prep.mode,
            ratio,
            shapes: Arc::clone(&prep.shapes),
            exact_shapes: Arc::clone(&prep.exact_shapes),
            shape_lookup: Arc::clone(&prep.shape_lookup),
            area_by_size: Arc::clone(&prep.area_by_size),
            marker_items: Arc::clone(&prep.marker_items),
            bucket_lookup: Arc::clone(&prep.bucket_lookup),
            locked_sets,
            locked,
            base_strip: prep.base_strip,
            total_piece_area,
            total_pieces,
        })
    }

    pub fn build(
        raw: &RawInput,
        ratio: &BTreeMap<String, usize>,
        mode: OrientMode,
        piece_angles: &HashMap<String, i32>,
        raw_locked: &[LockedInput],
        min_gap_mm: f64,
    ) -> Result<Self> {
        let min_gap_mm = if min_gap_mm.is_finite() && min_gap_mm > 0.0 { min_gap_mm } else { 0.0 };
        let pad_shift = PAD_CD - min_gap_mm;
        let sep_cd = (min_gap_mm + SEP_CD as f64) as f32;
        let ratio: BTreeMap<String, usize> = ratio.iter().filter(|&(_, &c)| c > 0).map(|(k, &v)| (k.clone(), v)).collect();
        anyhow::ensure!(!ratio.is_empty(), "marker ratio is empty");

        let mut shapes: Vec<PieceType> = vec![];
        let mut exact_shapes: Vec<ExactShape> = vec![];
        let mut shape_lookup: HashMap<(String, String), usize> = HashMap::new();
        let mut area_by_size: HashMap<String, f64> = HashMap::new();

        for p in &raw.pieces {
            if !ratio.contains_key(&p.size) || p.quantity == 0 { continue; }
            let a = poly_area_signed(&p.vertices).abs();
            anyhow::ensure!(a > 0.0, "piece {}:{} has non-positive area", p.size, p.id);
            let idx = shapes.len();
            shape_lookup.insert((p.size.clone(), p.id.clone()), idx);
            *area_by_size.entry(p.size.clone()).or_insert(0.0) += a * p.quantity as f64;
            exact_shapes.push(ExactShape::new(&p.vertices));
            shapes.push(PieceType {
                size: p.size.clone(),
                id: p.id.clone(),
                qty_per_set: p.quantity,
                orig_verts: p.vertices.clone(),
                area: a,
            });
        }
        for sz in ratio.keys() {
            anyhow::ensure!(area_by_size.contains_key(sz), "size {sz} has no pieces in input");
        }

        // Build canonical buckets once (shared across all parallel threads & NFP tables!):
        // - AllOneWay: 1 bucket per shape (0°)
        // - SetOneWay: 2 buckets per shape (0° and 180°) so any balanced variant uses the exact same item_idx
        // - Free180:   1 bucket per shape (free [0, 180] or user-locked angle)
        let mut bucket_defs: Vec<(usize, Option<bool>)> = vec![];
        let mut bucket_lookup: HashMap<(usize, Option<bool>), usize> = HashMap::new();
        let total_sets_all: usize = ratio.values().sum();
        for (shape_id, sh) in shapes.iter().enumerate() {
            match mode {
                OrientMode::AllOneWay => {
                    let i = bucket_defs.len();
                    bucket_defs.push((shape_id, Some(false)));
                    bucket_lookup.insert((shape_id, Some(false)), i);
                }
                OrientMode::SetOneWay => {
                    if total_sets_all == 1 && raw_locked.is_empty() {
                        // Single-set marker: all pieces share 0° (equivalent up to 180° turn of entire marker)
                        let i = bucket_defs.len();
                        bucket_defs.push((shape_id, Some(false)));
                        bucket_lookup.insert((shape_id, Some(false)), i);
                    } else {
                        for rot in [Some(false), Some(true)] {
                            let i = bucket_defs.len();
                            bucket_defs.push((shape_id, rot));
                            bucket_lookup.insert((shape_id, rot), i);
                        }
                    }
                }
                OrientMode::Free180 => {
                    let ang = resolve_piece_angle(piece_angles, &sh.size, &sh.id);
                    let i = bucket_defs.len();
                    bucket_defs.push((shape_id, ang));
                    bucket_lookup.insert((shape_id, ang), i);
                }
            }
        }

        let (marker_items, base_strip) = import_jagua_buckets(raw.w, pad_shift, sep_cd, &shapes, &bucket_defs)?;
        let (locked_sets, locked) = resolve_locked_placements(
            raw_locked,
            &ratio,
            mode,
            piece_angles,
            pad_shift,
            &shapes,
            &shape_lookup,
            &marker_items,
            &bucket_lookup,
        )?;

        let total_piece_area: f64 = shapes.iter()
            .map(|sh| sh.area * sh.qty_per_set as f64 * ratio.get(&sh.size).copied().unwrap_or(0) as f64)
            .sum();
        let total_pieces: usize = shapes.iter()
            .map(|sh| sh.qty_per_set * ratio.get(&sh.size).copied().unwrap_or(0))
            .sum();

        Ok(Self {
            w_fabric: raw.w,
            min_gap_mm,
            mode,
            ratio,
            shapes: Arc::new(shapes),
            exact_shapes: Arc::new(exact_shapes),
            shape_lookup: Arc::new(shape_lookup),
            area_by_size: Arc::new(area_by_size),
            marker_items: Arc::new(marker_items),
            bucket_lookup: Arc::new(bucket_lookup),
            locked_sets,
            locked,
            base_strip,
            total_piece_area,
            total_pieces,
        })
    }

    /// Parse in-memory sub-block placement slices for `--stitch` seam-zipping warm-start (zero disk I/O!).
    pub fn parse_stitch_blocks_from_values(&self, blocks_in: &[Vec<LockedInput>]) -> Result<Vec<StitchBlock>> {
        let mut blocks: Vec<StitchBlock> = Vec::with_capacity(blocks_in.len());
        let mut total_by_shape: Vec<usize> = vec![0; self.shapes.len()];

        for (bi, pls) in blocks_in.iter().enumerate() {
            let mut raw_pcs: Vec<(usize, usize, bool, P2)> = Vec::with_capacity(pls.len());
            let mut min_x = f64::MAX;
            let mut max_x = f64::MIN;
            for pl in pls {
                anyhow::ensure!(
                    self.ratio.contains_key(&pl.size),
                    "stitch piece {}:{} not in target ratio",
                    pl.size, pl.piece_id
                );
                let &sid = self.shape_lookup.get(&(pl.size.clone(), pl.piece_id.clone()))
                    .with_context(|| format!("stitch piece {}:{} not in target ratio", pl.size, pl.piece_id))?;
                let (rot180, t) = fit_rigid_0_or_180(&self.shapes[sid].orig_verts, &pl.vertices, 0.02)
                    .with_context(|| format!("stitch piece {}:{} invalid 0/180 transform", pl.size, pl.piece_id))?;
                if self.mode == OrientMode::AllOneWay && rot180 {
                    bail!("stitch block has 180° piece in all_one_way mode");
                }
                let ep = ExactPiece { shape_id: sid, rot180, t, locked: false };
                let bb = ep.world_bb(&self.exact_shapes);
                min_x = min_x.min(bb[0]);
                max_x = max_x.max(bb[2]);
                total_by_shape[sid] += 1;
                raw_pcs.push((pl.set_id, sid, rot180, t));
            }
            anyhow::ensure!(!raw_pcs.is_empty(), "empty stitch block #{bi}");
            let len_mm = (max_x - min_x).max(1.0);
            for p in &mut raw_pcs {
                p.3[0] -= min_x;
            }
            blocks.push(StitchBlock { len_mm, pieces: raw_pcs });
        }

        for (sid, sh) in self.shapes.iter().enumerate() {
            let want = sh.qty_per_set * self.ratio.get(&sh.size).copied().unwrap_or(0);
            anyhow::ensure!(
                total_by_shape[sid] == want,
                "stitch blocks count mismatch for {}:{}: got {}, want {}",
                sh.size, sh.id, total_by_shape[sid], want
            );
        }
        Ok(blocks)
    }

    /// Parse sub-block JSON files for `--stitch` seam-zipping warm-start.
    pub fn parse_stitch_blocks(&self, paths: &[String]) -> Result<Vec<StitchBlock>> {
        let mut parsed: Vec<Vec<LockedInput>> = Vec::with_capacity(paths.len());
        for path in paths {
            let txt = std::fs::read_to_string(path).with_context(|| format!("reading stitch block {path}"))?;
            let bf: BlockFile = serde_json::from_str(&txt).with_context(|| format!("parsing stitch block {path}"))?;
            parsed.push(bf.placements);
        }
        self.parse_stitch_blocks_from_values(&parsed)
    }

    /// Combine stitched sub-blocks into a concrete `(VariantPlan, jagua_pls, exact_pcs, set_ids, init_w, seam_xs)`
    /// for a given worker variant (diversifying block order and 180° flips when allowed!).
    pub fn build_stitched_start(
        &self,
        blocks: &[StitchBlock],
        variant: usize,
        allow_flip: bool,
    ) -> (VariantPlan, Vec<(usize, DTransformation)>, Vec<ExactPiece>, Vec<usize>, f32, Vec<f32>) {
        let nb = blocks.len();
        let mut order: Vec<usize> = (0..nb).collect();
        if nb == 2 && (variant % 4 == 3) {
            order.swap(0, 1);
        } else if nb > 2 && variant % 2 == 1 {
            order.reverse();
        }
        let flips: Vec<bool> = (0..nb).map(|pos| {
            if !allow_flip || self.mode == OrientMode::AllOneWay {
                false
            } else if nb == 2 {
                match variant % 4 {
                    0 => false,       // A + B
                    1 => pos == 1,    // A + rot180(B)
                    2 => pos == 0,    // rot180(A) + B
                    _ => pos == 1,    // B + rot180(A)
                }
            } else {
                (pos + variant) % 2 == 1
            }
        }).collect();

        let mut sets: Vec<(usize, String, Option<bool>)> = vec![];
        let mut demands = vec![0usize; self.marker_items.len()];
        let mut jagua_pls: Vec<(usize, DTransformation)> = Vec::with_capacity(self.total_pieces);
        let mut exact_pcs: Vec<ExactPiece> = Vec::with_capacity(self.total_pieces);
        let mut exact_sids: Vec<usize> = Vec::with_capacity(self.total_pieces);
        let mut seam_xs: Vec<f32> = vec![];

        let mut x_off = 0.0f64;
        let mut next_set_id = 1usize;
        let seam_pad = self.min_gap_mm + 0.02f64;
        let pad_shift = self.pad_shift();

        for (pos, &b_idx) in order.iter().enumerate() {
            if pos > 0 {
                seam_xs.push((x_off - pad_shift) as f32);
            }
            let blk = &blocks[b_idx];
            let flip = flips[pos];

            let mut local_sets: BTreeMap<usize, (String, Option<bool>)> = BTreeMap::new();
            for &(loc_sid, shape_id, rot180, _) in &blk.pieces {
                let eff_rot = if flip { !rot180 } else { rot180 };
                local_sets.entry(loc_sid).or_insert_with(|| {
                    let sz = self.shapes[shape_id].size.clone();
                    let ori = match self.mode {
                        OrientMode::AllOneWay => Some(false),
                        OrientMode::SetOneWay => Some(eff_rot),
                        OrientMode::Free180 => None,
                    };
                    (sz, ori)
                });
            }
            let mut sid_map: HashMap<usize, (usize, Option<bool>)> = HashMap::new();
            for (loc_sid, (sz, ori)) in local_sets {
                let gid = next_set_id;
                next_set_id += 1;
                sets.push((gid, sz, ori));
                sid_map.insert(loc_sid, (gid, ori));
            }

            for &(loc_sid, shape_id, rot180, t) in &blk.pieces {
                let eff_rot = if flip { !rot180 } else { rot180 };
                let eff_t = if flip {
                    [x_off + (blk.len_mm - t[0]), self.w_fabric - t[1]]
                } else {
                    [x_off + t[0], t[1]]
                };
                let (gid, set_ori) = sid_map[&loc_sid];
                let fixed_rot = match self.mode {
                    OrientMode::AllOneWay => Some(false),
                    OrientMode::SetOneWay => set_ori,
                    OrientMode::Free180 => self.marker_items.iter().find(|m| m.shape_id == shape_id).unwrap().fixed_rot180,
                };
                let b = self.bucket_lookup[&(shape_id, fixed_rot)];
                demands[b] += 1;
                let pre = self.marker_items[b].item.shape_orig().pre_transform.translation();
                // Slight uniform x-stretch (1.005x) on Jagua initial poses clears tiny CD-shape
                // inflation grazing inside post-LP2 sub-blocks so Sparrow starts clean and zips seams fast!
                let x_scale = 1.005f64;
                let (dx, dy) = if !eff_rot {
                    (eff_t[0] * x_scale - pad_shift - pre.0 as f64, eff_t[1] - pad_shift - pre.1 as f64)
                } else {
                    (eff_t[0] * x_scale - pad_shift + pre.0 as f64, eff_t[1] - pad_shift + pre.1 as f64)
                };
                let rot_rad = if eff_rot { std::f32::consts::PI } else { 0.0 };
                jagua_pls.push((b, DTransformation::new(rot_rad, (dx as f32, dy as f32))));
                exact_pcs.push(ExactPiece { shape_id, rot180: eff_rot, t: eff_t, locked: false });
                exact_sids.push(gid);
            }
            x_off += blk.len_mm + seam_pad;
        }

        let init_w = ((x_off - seam_pad) * 1.005 - 2.0 * pad_shift + 2.0).max(10.0) as f32;
        for sx in &mut seam_xs {
            *sx *= 1.005;
        }
        (VariantPlan { sets, demands }, jagua_pls, exact_pcs, exact_sids, init_w, seam_xs)
    }

    /// Build a concrete set-orientation variant (diversifies `set_one_way` splits across threads).
    pub fn variant_plan(&self, flip_variant: usize) -> VariantPlan {
        let mut sets = self.locked_sets.clone();
        let used_ids: HashSet<usize> = sets.iter().map(|x| x.0).collect();
        let mut rem_ratio = self.ratio.clone();
        for (_, sz, _) in &self.locked_sets {
            *rem_ratio.get_mut(sz).unwrap() -= 1;
        }

        let mut sizes_by_area: Vec<String> = rem_ratio.keys().cloned().collect();
        sizes_by_area.sort_by(|a, b| self.area_by_size[b].total_cmp(&self.area_by_size[a]));

        let single_set_no_lock = self.ratio.values().sum::<usize>() == 1 && self.locked.is_empty();
        let all_zero_variant = (flip_variant % 5 == 4) && self.locked.is_empty();
        let mut next_id = 1usize;
        let mut global_toggle = flip_variant % 2 == 1;

        for (sz_ord, sz) in sizes_by_area.iter().enumerate() {
            let cnt = rem_ratio[sz];
            let start_flip = match flip_variant % 5 {
                0 => global_toggle,
                1 => !global_toggle,
                2 => sz_ord % 2 == 1,
                3 => sz_ord % 2 == 0,
                _ => false, // all-0° fallback so SetOneWay never trails AllOneWay!
            };
            for k in 0..cnt {
                while used_ids.contains(&next_id) { next_id += 1; }
                let sid = next_id;
                next_id += 1;
                let ori = match self.mode {
                    OrientMode::AllOneWay => Some(false),
                    OrientMode::Free180 => None,
                    OrientMode::SetOneWay => {
                        if single_set_no_lock || all_zero_variant {
                            Some(false)
                        } else {
                            Some(if k % 2 == 0 { start_flip } else { !start_flip })
                        }
                    }
                };
                if cnt % 2 == 1 && k == cnt - 1 {
                    global_toggle = !global_toggle;
                }
                sets.push((sid, sz.clone(), ori));
            }
        }
        sets.sort_by_key(|x| x.0);

        let mut demands = vec![0usize; self.marker_items.len()];
        for (_, sz, set_ori) in &sets {
            for (shape_id, sh) in self.shapes.iter().enumerate() {
                if &sh.size != sz { continue; }
                let fixed_rot = match self.mode {
                    OrientMode::AllOneWay => Some(false),
                    OrientMode::SetOneWay => *set_ori,
                    OrientMode::Free180 => self.marker_items.iter().find(|m| m.shape_id == shape_id).unwrap().fixed_rot180,
                };
                let b = self.bucket_lookup[&(shape_id, fixed_rot)];
                demands[b] += sh.qty_per_set;
            }
        }
        VariantPlan { sets, demands }
    }

    pub fn sp_instance(&self, plan: &VariantPlan, width: f32) -> SPInstance {
        let mut strip = self.base_strip;
        strip.set_width(width);
        let items = self.marker_items.iter().zip(&plan.demands)
            .map(|(mi, &d)| (mi.item.clone(), d))
            .collect();
        SPInstance::new(items, strip)
    }

    pub fn jagua_to_exact(&self, marker_item_idx: usize, dt: DTransformation) -> (bool, P2) {
        let mi = &self.marker_items[marker_item_idx];
        let rot180 = match mi.fixed_rot180 {
            Some(r) => r,
            None => dt.rotation().cos() < 0.0,
        };
        let pre = mi.item.shape_orig().pre_transform.translation();
        let (dx, dy) = dt.translation();
        let pad_shift = self.pad_shift();
        let t = if !rot180 {
            [dx as f64 + pre.0 as f64 + pad_shift, dy as f64 + pre.1 as f64 + pad_shift]
        } else {
            [dx as f64 - pre.0 as f64 + pad_shift, dy as f64 - pre.1 as f64 + pad_shift]
        };
        (rot180, t)
    }

    /// Map all placed Jagua items `(marker_item_idx, d_transf, is_locked_idx)` into
    /// exact Section 5 `ExactPiece`s + bound `set_id`s.
    pub fn assign_exact_pieces(
        &self,
        plan: &VariantPlan,
        unlocked_pls: &[(usize, DTransformation)],
    ) -> (Vec<ExactPiece>, Vec<usize>) {
        let mut pcs: Vec<ExactPiece> = Vec::with_capacity(self.total_pieces);
        let mut set_ids: Vec<usize> = Vec::with_capacity(self.total_pieces);

        let mut need: HashMap<(usize, usize), usize> = HashMap::new();
        for &(set_id, ref sz, _) in &plan.sets {
            for (shape_id, sh) in self.shapes.iter().enumerate() {
                if &sh.size == sz { need.insert((set_id, shape_id), sh.qty_per_set); }
            }
        }
        for lk in &self.locked {
            pcs.push(ExactPiece { shape_id: lk.shape_id, rot180: lk.rot180, t: lk.t, locked: true });
            set_ids.push(lk.set_id);
            *need.get_mut(&(lk.set_id, lk.shape_id)).unwrap() -= 1;
        }

        let mut by_bucket: Vec<Vec<(bool, P2)>> = vec![vec![]; self.marker_items.len()];
        for &(b, dt) in unlocked_pls {
            by_bucket[b].push(self.jagua_to_exact(b, dt));
        }
        for v in &mut by_bucket {
            v.sort_by(|a, b| a.1[0].total_cmp(&b.1[0]));
        }
        let mut cursor = vec![0usize; self.marker_items.len()];

        for &(set_id, ref sz, set_ori) in &plan.sets {
            for (shape_id, sh) in self.shapes.iter().enumerate() {
                if &sh.size != sz { continue; }
                let rem = need[&(set_id, shape_id)];
                if rem == 0 { continue; }
                let fixed_rot = match self.mode {
                    OrientMode::AllOneWay => Some(false),
                    OrientMode::SetOneWay => set_ori,
                    OrientMode::Free180 => self.marker_items.iter().find(|m| m.shape_id == shape_id).unwrap().fixed_rot180,
                };
                let b = self.bucket_lookup[&(shape_id, fixed_rot)];
                for _ in 0..rem {
                    let (rot180, t) = by_bucket[b][cursor[b]];
                    cursor[b] += 1;
                    pcs.push(ExactPiece { shape_id, rot180, t, locked: false });
                    set_ids.push(set_id);
                }
            }
        }
        (pcs, set_ids)
    }

    pub fn exact_shelves(&self, plan: &VariantPlan) -> (Vec<ExactPiece>, Vec<usize>, f64) {
        let sh_gap = self.min_gap_mm + 0.005;
        let mut pcs = Vec::with_capacity(self.total_pieces);
        let mut set_ids = Vec::with_capacity(self.total_pieces);
        let mut col_x = 0.0f64;
        for lk in &self.locked {
            pcs.push(ExactPiece { shape_id: lk.shape_id, rot180: lk.rot180, t: lk.t, locked: true });
            set_ids.push(lk.set_id);
            col_x = col_x.max(pcs.last().unwrap().world_bb(&self.exact_shapes)[2] + sh_gap.max(0.01));
        }
        let mut need: HashMap<(usize, usize), usize> = HashMap::new();
        for &(set_id, ref sz, _) in &plan.sets {
            for (shape_id, sh) in self.shapes.iter().enumerate() {
                if &sh.size == sz { need.insert((set_id, shape_id), sh.qty_per_set); }
            }
        }
        for lk in &self.locked {
            *need.get_mut(&(lk.set_id, lk.shape_id)).unwrap() -= 1;
        }
        let mut col_w = 0.0f64;
        let mut cur_y = 0.0f64;
        for &(set_id, ref sz, set_ori) in &plan.sets {
            for (shape_id, sh) in self.shapes.iter().enumerate() {
                if &sh.size != sz { continue; }
                let rem = need[&(set_id, shape_id)];
                let rot180 = match self.mode {
                    OrientMode::AllOneWay => false,
                    OrientMode::SetOneWay => set_ori.unwrap_or(false),
                    OrientMode::Free180 => self
                        .marker_items
                        .iter()
                        .find(|m| m.shape_id == shape_id)
                        .and_then(|m| m.fixed_rot180)
                        .unwrap_or(false),
                };
                let ri = if rot180 { 1 } else { 0 };
                let bb = self.exact_shapes[shape_id].bb[ri];
                let pw = bb[2] - bb[0];
                let ph = bb[3] - bb[1];
                for _ in 0..rem {
                    if cur_y + ph > self.w_fabric - 1e-4 && cur_y > 0.0 {
                        col_x += col_w + sh_gap;
                        col_w = 0.0;
                        cur_y = 0.0;
                    }
                    let t = [col_x - bb[0] + 0.001, cur_y - bb[1] + 0.001];
                    cur_y += ph + sh_gap;
                    col_w = col_w.max(pw);
                    pcs.push(ExactPiece { shape_id, rot180, t, locked: false });
                    set_ids.push(set_id);
                }
            }
        }
        let len = pcs.iter().map(|p| p.world_bb(&self.exact_shapes)[2]).fold(0.0f64, f64::max);
        (pcs, set_ids, len)
    }

    pub fn to_official_json(
        &self,
        marker_id: usize,
        spreads: &[usize],
        pcs: &[ExactPiece],
        set_ids: &[usize],
    ) -> serde_json::Value {
        let round4 = |v: f64| (v * 10000.0).round() / 10000.0;
        let mut placements = Vec::with_capacity(pcs.len());
        for (p, &sid) in pcs.iter().zip(set_ids) {
            let sh = &self.shapes[p.shape_id];
            let verts: Vec<[f64; 2]> = if !p.rot180 {
                sh.orig_verts.iter().map(|v| [round4(p.t[0] + v[0]), round4(p.t[1] + v[1])]).collect()
            } else {
                sh.orig_verts.iter().map(|v| [round4(p.t[0] - v[0]), round4(p.t[1] - v[1])]).collect()
            };
            placements.push(serde_json::json!({
                "marker_id": marker_id,
                "set_id": sid,
                "size": sh.size,
                "piece_id": sh.id,
                "vertices": verts,
            }));
        }
        serde_json::json!({
            "markers": [{"marker_id": marker_id, "spreads": spreads}],
            "placements": placements,
        })
    }
}

#[derive(Serialize)]
pub struct SolveTelemetry {
    pub valid_exact: bool,
    pub length_mm: f64,
    pub util_pct: f64,
    pub piece_area_mm2: f64,
    pub w_fabric: f64,
    pub n_pieces: usize,
    pub n_sets: usize,
    pub mode: String,
    pub sparrow_len_mm: f64,
    pub squeezed_mm: f64,
    pub max_viol_mm: f64,
    pub sec: f64,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_shelves_respects_free180_piece_angles() {
        let raw = RawInput {
            w: 1500.0,
            order: BTreeMap::from([("S".to_string(), 10)]),
            pieces: vec![
                RawPiece {
                    id: "P1".to_string(),
                    size: "S".to_string(),
                    quantity: 1,
                    vertices: vec![[0.0, 0.0], [100.0, 0.0], [80.0, 60.0], [0.0, 60.0]],
                },
                RawPiece {
                    id: "P2".to_string(),
                    size: "S".to_string(),
                    quantity: 1,
                    vertices: vec![[0.0, 0.0], [90.0, 0.0], [90.0, 50.0], [10.0, 50.0]],
                },
            ],
        };
        let ratio = BTreeMap::from([("S".to_string(), 2)]);
        let piece_angles = HashMap::from([("P1".to_string(), 180), ("P2".to_string(), 0)]);
        let task = MarkerTask::build(&raw, &ratio, OrientMode::Free180, &piece_angles, &[], 1.0)
            .expect("build task");
        let plan = task.variant_plan(0);
        let (pcs, _sids, len) = task.exact_shelves(&plan);
        assert_eq!(pcs.len(), 4);
        assert!(len > 0.0);
        for p in &pcs {
            let sh = &task.shapes[p.shape_id];
            if sh.id == "P1" {
                assert!(p.rot180, "P1 must stay locked at 180° in exact_shelves");
            } else if sh.id == "P2" {
                assert!(!p.rot180, "P2 must stay locked at 0° in exact_shelves");
            }
            let bb = p.world_bb(&task.exact_shapes);
            assert!(bb[0] >= -1e-4 && bb[1] >= -1e-4 && bb[3] <= 1500.0 + 1e-4);
        }
    }
}
