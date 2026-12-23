//! Whole-strip construction: bands of repeating rows chosen by a knapsack, or
//! plain leftmost filling, repeated with small changes to the recipe. The
//! ladder keeps the shortest strip per set count, even beyond the sheet.
mod rows;

use super::{
    Axis, CadOptions, Clock, Rng,
    grid::{Facing, Sheet},
    parallel,
    pattern::{self, Pattern},
    shape::{Outline, Pose, Shape},
};
use crate::{Instance, Solution, geom::Bounds, geom::rotate};
pub use rows::RowOptions;
use rows::{Lane, Row, RowRecipe, Skyline, lanes};
use serde::{Deserialize, Serialize};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, BinaryHeap, binary_heap::PeekMut},
    f64::consts::{FRAC_PI_2, PI, TAU},
    sync::{Arc, Mutex, atomic::AtomicBool},
    thread,
    time::Instant,
};

/// Sheet length that the absolute lengths in the config refer to.
const PLAN_LENGTH_MM: f64 = 6000.;
/// Lower the goal when it is still this much too long after this many builds.
const GIVE_UP_LENGTH_MM: f64 = 6480.;
const GIVE_UP_BUILDS: usize = 40;
/// Keeps the seeds of the workers on two axes apart.
const AXIS_SEED: u64 = 10_000;
/// Only types below this area may move in and out of the knapsack.
const LOOSE_MAX_MM2: f64 = 30_000.;
const BIAS_SPREAD: f64 = 0.12;
const MAX_ALPHA: f64 = 1.2;
/// Extra height reserved per band, before rounding up to whole millimeters.
const BAND_PAD_MM: f64 = 0.6;
const BAND_GAIN: f64 = 1.0005;
const MAX_ROWS: usize = 400;
const MAX_ZONES: usize = 60;
const BIN_MM: f64 = 200.;
const RETRY_STEP_MM: usize = 2;
const TRACK_RETRIES: usize = 200;
/// Leftward cost of moving a piece away from its row.
const JITTER_COST: f64 = 0.15;
const SLIDE_MM: f64 = 1.6;
const SLIDE_MIN_MM: f64 = 0.05;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Builder {
    Band,
    Left,
    Rows,
}

/// Part of the time in which every rows build picks its rows afresh. After it,
/// builds change the best one.
const FRESH_SHARE: f64 = 0.4;

/// Rows of one pattern along one lattice direction.
struct Band {
    height: f64,
    period: f64,
    /// Piece area per millimeter of strip.
    value: f64,
    facings: Vec<Facing>,
    /// Facing index and box bottom of each row, from the bottom of the band.
    rows: Vec<(usize, f64)>,
}

/// Everything about the pieces that construction reads and never changes.
pub struct Kit {
    pub axis: Axis,
    /// The sheet as this axis sees it.
    pub inst: Arc<Instance>,
    pub shapes: Arc<Vec<Shape>>,
    opts: CadOptions,
    /// Turns config lengths along the strip into the same share of this sheet.
    scale: f64,
    bands: Vec<Vec<Band>>,
    facings: Vec<Vec<Facing>>,
    rows: RowOptions,
    lanes: Vec<Vec<Lane>>,
}

fn bands(shape: &Shape, patterns: &[Pattern], width: f64) -> Vec<Band> {
    let mut all = Vec::new();
    for l in patterns {
        for d in [[l.a, 0.], [l.b, l.h], [l.b - l.a, l.h], [l.b + l.a, l.h]] {
            let period = d[0].hypot(d[1]);
            let tilt = d[1].atan2(d[0]);
            let spacing = l.a * l.h / period;
            let shift = rotate([l.u, l.v], (-tilt).sin_cos())[1].rem_euclid(spacing);
            let facings: Vec<_> = (0..l.pieces)
                .map(|k| Facing::new(shape, l.angle - tilt + PI * k as f64))
                .collect();
            let count = ((width / spacing) as usize + 2).min(MAX_ROWS);
            // Centroid height of every row, bottom first.
            let mut rows: Vec<_> = (0..count)
                .flat_map(|j| {
                    (0..l.pieces).map(move |k| (k, j as f64 * spacing + shift * k as f64))
                })
                .collect();
            rows.sort_by(|a, b| a.1.total_cmp(&b.1));
            for first in 0..l.pieces {
                let (mut low, mut high) = (f64::INFINITY, f64::NEG_INFINITY);
                for last in first..rows.len() {
                    let (k, y) = rows[last];
                    low = low.min(y + facings[k].lo[1]);
                    high = high.max(y + facings[k].lo[1] + facings[k].h);
                    if high - low > width {
                        break;
                    }
                    all.push(Band {
                        height: high - low,
                        period,
                        value: shape.area * (last - first + 1) as f64 / period,
                        facings: facings.clone(),
                        rows: rows[first..=last]
                            .iter()
                            .map(|&(k, y)| (k, y + facings[k].lo[1] - low))
                            .collect(),
                    });
                }
            }
        }
    }
    all.sort_by(|a, b| a.height.total_cmp(&b.height));
    let mut best = 0.;
    all.retain(|b| {
        let keep = b.value > best * BAND_GAIN;
        if keep {
            best = b.value;
        }
        keep
    });
    all
}

fn facings(shape: &Shape, patterns: &[Pattern], alternate: bool, width: f64) -> Vec<Facing> {
    if shape.disk.is_some() {
        return keep_fitting(vec![Facing::new(shape, 0.)], width);
    }
    let mut bases = vec![shape.mbr.angle];
    if let Some(l) = patterns.first() {
        bases.push(l.angle);
        bases.push(l.angle - l.h.atan2(l.b));
    }
    let turns = if alternate { 4 } else { 2 };
    let mut angles: Vec<f64> = Vec::new();
    for base in bases {
        for k in 0..turns {
            let a = (base + FRAC_PI_2 * k as f64).rem_euclid(TAU);
            let same = |&b: &f64| {
                let d = (a - b).abs();
                d.min(TAU - d) < 1e-3
            };
            if !angles.iter().any(same) {
                angles.push(a);
            }
        }
    }
    keep_fitting(
        angles.into_iter().map(|a| Facing::new(shape, a)).collect(),
        width,
    )
}

fn keep_fitting(mut all: Vec<Facing>, width: f64) -> Vec<Facing> {
    all.retain(|f| f.rows(width) > 0);
    all
}

impl Kit {
    /// One kit per axis, all from the same patterns.
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        sheets: &[(Axis, Arc<Instance>)],
        shapes: Arc<Vec<Shape>>,
        opts: &CadOptions,
        rows: &RowOptions,
        alternate: bool,
        threads: usize,
        seed: u64,
        clock: Clock,
    ) -> Vec<Self> {
        let made = parallel(shapes.len(), threads, |i| {
            let shape = &shapes[i];
            let mut found = pattern::find(
                shape,
                alternate,
                opts.pattern_gap_mm,
                opts.pattern_s_per_type,
                seed + i as u64,
                clock,
            );
            // The densest pattern sets the extra angles for leftmost filling.
            found.sort_by(|a, b| {
                (b.pieces.cmp(&a.pieces)).then(b.density(shape).total_cmp(&a.density(shape)))
            });
            let on = |width| {
                (
                    bands(shape, &found, width),
                    facings(shape, &found, alternate, width),
                    lanes(shape, &found, alternate, width),
                )
            };
            sheets.iter().map(|(_, s)| on(s.w)).collect::<Vec<_>>()
        });
        let mut kits: Vec<_> = sheets
            .iter()
            .map(|(axis, inst)| Self {
                axis: *axis,
                inst: inst.clone(),
                shapes: shapes.clone(),
                opts: opts.clone(),
                scale: match axis {
                    Axis::X => 1.,
                    Axis::Y => inst.l / inst.w,
                },
                bands: Vec::new(),
                facings: Vec::new(),
                rows: rows.clone(),
                lanes: Vec::new(),
            })
            .collect();
        for made in made {
            for (kit, (bands, facings, lanes)) in kits.iter_mut().zip(made) {
                kit.bands.push(bands);
                kit.facings.push(facings);
                kit.lanes.push(lanes);
            }
        }
        kits
    }

    /// False when some type fits the sheet width in none of its angles.
    pub fn feasible(&self) -> bool {
        self.facings.iter().all(|f| !f.is_empty())
    }
}

/// One strip under construction.
struct Table<'k> {
    kit: &'k Kit,
    clock: Clock<'k>,
    cap: f64,
    sheet: Sheet,
    placed: Vec<(usize, Pose)>,
    outlines: Vec<Outline>,
    /// Placed pieces by column, with the first column each one touches.
    bins: Vec<Vec<(u32, u32)>>,
    trial: Outline,
    len: f64,
    /// Give up a build as soon as it is longer than this.
    limit: f64,
    /// Used by `rows` only: the upper edge, and both as they were before a
    /// trial row.
    skyline: Skyline,
    below: Sheet,
    edge: Skyline,
    /// Rows of the last build that hold a piece.
    used: Vec<Row>,
}

struct Track {
    type_idx: usize,
    band: usize,
    facing: usize,
    y: f64,
    x: f64,
    left: usize,
}

impl<'k> Table<'k> {
    fn new(kit: &'k Kit, clock: Clock<'k>) -> Self {
        let cap = (kit.opts.cap_mm * kit.scale).max(kit.inst.l);
        Self {
            kit,
            clock,
            cap,
            sheet: Sheet::new(kit.inst.w, cap),
            placed: Vec::new(),
            outlines: Vec::new(),
            bins: vec![Vec::new(); (cap / BIN_MM) as usize + 2],
            trial: Outline::default(),
            len: 0.,
            limit: f64::INFINITY,
            skyline: Skyline::default(),
            below: Sheet::default(),
            edge: Skyline::default(),
            used: Vec::new(),
        }
    }

    fn clear(&mut self) {
        self.sheet.clear();
        self.placed.clear();
        self.bins.iter_mut().for_each(Vec::clear);
        self.len = 0.;
    }

    /// Time is up or the build already lost.
    fn over(&self) -> bool {
        self.len > self.limit || self.clock.out()
    }

    fn columns(&self, b: Bounds, pad: f64) -> (usize, usize) {
        let column = |x: f64| ((x / BIN_MM).max(0.) as usize).min(self.bins.len() - 1);
        (column(b.lo[0] - pad), column(b.hi[0] + pad))
    }

    /// Exact clearance test against everything placed so far.
    fn free(&mut self, t: usize, pose: &Pose) -> bool {
        let gap = self.kit.opts.exact_gap_mm;
        self.trial.set(&self.kit.shapes[t], pose);
        let (first, last) = self.columns(self.trial.bounds, gap);
        (first..=last).all(|column| {
            self.bins[column].iter().rev().all(|&(k, home)| {
                // Visit a piece that spans several columns only once.
                (home as usize).max(first) != column
                    || self.trial.apart(&self.outlines[k as usize], gap)
            })
        })
    }

    fn place(&mut self, t: usize, pose: Pose) {
        let shape = &self.kit.shapes[t];
        let k = self.placed.len();
        if k == self.outlines.len() {
            self.outlines.push(Outline::default());
        }
        self.outlines[k].set(shape, &pose);
        let bounds = self.outlines[k].bounds;
        let (first, last) = self.columns(bounds, 0.);
        for column in &mut self.bins[first..=last] {
            column.push((k as u32, first as u32));
        }
        self.sheet
            .stamp(&self.outlines[k], self.kit.opts.stamp_gap_mm);
        self.placed.push((t, pose));
        self.len = self.len.max(bounds.hi[0]);
    }

    /// Push a free piece to the left, and to `dy` as well when it is not zero.
    fn slide(&mut self, t: usize, f: &Facing, mut pose: Pose, dy: f64) -> Pose {
        let width = self.kit.inst.w;
        let mut step = SLIDE_MM;
        while step >= SLIDE_MIN_MM {
            for (mx, my) in [(-step, 0.), (0., step * dy)] {
                let next = Pose {
                    x: pose.x + mx,
                    y: pose.y + my,
                    ..pose
                };
                let bottom = next.y + f.lo[1];
                let inside = next.x + f.lo[0] >= 0. && bottom >= 0. && bottom + f.h <= width;
                if (mx, my) != (0., 0.) && inside && self.free(t, &next) {
                    pose = next;
                }
            }
            step /= 2.;
        }
        pose
    }

    /// Leftmost free spot near a row.
    fn track(&mut self, t: usize, f: &Facing, y: f64, from: f64) -> Option<Pose> {
        let rows = f.rows(self.kit.inst.w).checked_sub(1)?;
        let limit = (self.cap - f.w).max(0.) as usize;
        let mut best: Option<(f64, Pose)> = None;
        for i in 0..self.kit.opts.y_jitter_mm.len() {
            let dy = self.kit.opts.y_jitter_mm[i];
            let row = ((y + dy).round().max(0.) as usize).min(rows);
            let cost = |x: usize| x as f64 + JITTER_COST * dy.abs();
            let mut x = from.ceil().max(0.) as usize;
            for _ in 0..TRACK_RETRIES {
                let Some(found) = self.sheet.seek(f, row, x, limit) else {
                    break;
                };
                if best.is_some_and(|(c, _)| cost(found) >= c) {
                    break;
                }
                let pose = f.at(found as f64, row as f64);
                if self.free(t, &pose) {
                    best = Some((cost(found), pose));
                    break;
                }
                x = found + RETRY_STEP_MM;
            }
        }
        let (_, pose) = best?;
        Some(self.slide(t, f, pose, 0.))
    }

    /// Place `count` pieces, each at the leftmost spot over all angles, from
    /// column `from` on.
    fn fill(&mut self, t: usize, count: usize, recipe: &Recipe, from: usize) -> bool {
        let kit = self.kit;
        let width = kit.inst.w;
        let (alpha, up) = (recipe.alpha[t], recipe.up[t]);
        let lanes: Vec<_> = recipe.angles[t]
            .iter()
            .map(|&i| &kit.facings[t][i])
            .filter(|f| f.w <= self.cap)
            .map(|f| (f, f.rows(width), (self.cap - f.w) as usize))
            .collect();
        // One lower bound on the free column per angle and row, best first.
        // The sheet only fills up, so old values stay valid bounds. Refresh one
        // only when it leads: a leader that does not move is the true minimum.
        let key = |lane: usize, x: usize| ((x as f64 + alpha * lanes[lane].0.w) * 1024.) as u64;
        let mut heap: BinaryHeap<_> = (0..lanes.len())
            .flat_map(|lane| (0..lanes[lane].1).map(move |rank| (lane, rank)))
            .map(|(lane, rank)| Reverse((key(lane, from), lane, rank, from)))
            .collect();
        for _ in 0..count {
            let mut steps = 0u32;
            let pose = loop {
                if steps.is_multiple_of(256) && self.over() {
                    return false;
                }
                steps += 1;
                let Some(mut lead) = heap.peek_mut() else {
                    return false;
                };
                let Reverse((_, lane, rank, x)) = *lead;
                let (f, rows, limit) = lanes[lane];
                let row = if up { rows - 1 - rank } else { rank };
                let mut found = self.sheet.seek(f, row, x, limit);
                if found == Some(x) {
                    let pose = f.at(x as f64, row as f64);
                    if self.free(t, &pose) {
                        break self.slide(t, f, pose, if up { 1. } else { -1. });
                    }
                    found = self.sheet.seek(f, row, x + RETRY_STEP_MM, limit);
                }
                match found {
                    Some(x) => *lead = Reverse((key(lane, x), lane, rank, x)),
                    None => drop(PeekMut::pop(lead)),
                }
            };
            self.place(t, pose);
        }
        true
    }

    /// Most valuable stack of bands on the sheet width, as (type, band).
    fn stack(&self, recipe: &Recipe, left: &[usize]) -> Vec<(usize, usize)> {
        let width = self.kit.inst.w as usize;
        let mut items = Vec::new();
        for (t, bands) in self.kit.bands.iter().enumerate() {
            if recipe.loose[t] {
                continue;
            }
            for (k, b) in bands.iter().enumerate() {
                let height = (b.height + BAND_PAD_MM).ceil() as usize;
                if b.rows.len() <= left[t] && height <= width {
                    items.push((height, b.value * recipe.bias[t], (t, k)));
                }
            }
        }
        // `choice` is the item that ends at this height, if any.
        let mut value = vec![0.; width + 1];
        let mut choice = vec![usize::MAX; width + 1];
        for h in 1..=width {
            value[h] = value[h - 1];
            for (i, &(height, v, _)) in items.iter().enumerate() {
                if height <= h && value[h - height] + v > value[h] {
                    value[h] = value[h - height] + v;
                    choice[h] = i;
                }
            }
        }
        let mut picked = Vec::new();
        let mut h = width;
        while h > 0 {
            match items.get(choice[h]) {
                Some(&(height, _, item)) => {
                    picked.push(item);
                    h -= height;
                }
                None => h -= 1,
            }
        }
        picked.sort_unstable();
        picked
    }

    fn zones(&mut self, recipe: &Recipe, left: &mut [usize]) -> bool {
        let kit = self.kit;
        for _ in 0..MAX_ZONES {
            let stack = self.stack(recipe, left);
            if stack.is_empty() {
                break;
            }
            // The zone ends when the first type in it runs out.
            let mut rate = vec![0.; left.len()];
            for &(t, k) in &stack {
                let b = &kit.bands[t][k];
                rate[t] += b.rows.len() as f64 / b.period;
            }
            let zone = (0..left.len())
                .filter(|&t| rate[t] > 0.)
                .map(|t| left[t] as f64 / rate[t])
                .fold(f64::INFINITY, f64::min);
            let used: f64 = stack.iter().map(|&(t, k)| kit.bands[t][k].height).sum();
            let slack = (kit.inst.w - used) / stack.len() as f64;
            let start = (self.len - kit.opts.zone_backtrack_mm).max(0.);
            let mut tracks = Vec::new();
            let mut bottom = 0.;
            for &(t, k) in &stack {
                let b = &kit.bands[t][k];
                tracks.extend(b.rows.iter().map(|&(facing, y)| Track {
                    type_idx: t,
                    band: k,
                    facing,
                    y: bottom + y,
                    x: start,
                    left: (zone / b.period).round().max(1.) as usize,
                }));
                bottom += b.height + slack;
            }
            while let Some(track) = tracks
                .iter_mut()
                .filter(|z| z.left > 0 && left[z.type_idx] > 0)
                .min_by(|a, b| a.x.total_cmp(&b.x))
            {
                if self.over() {
                    return false;
                }
                let t = track.type_idx;
                let f = &kit.bands[t][track.band].facings[track.facing];
                let Some(pose) = self.track(t, f, track.y, track.x) else {
                    return false;
                };
                self.place(t, pose);
                left[t] -= 1;
                track.left -= 1;
                track.x = pose.x + f.lo[0] + 1.;
            }
        }
        true
    }

    /// Build `m` sets. False when the strip gets too long or time runs out.
    fn build(&mut self, builder: Builder, recipe: &Recipe, m: usize) -> bool {
        self.clear();
        let mut left: Vec<_> = self
            .kit
            .inst
            .types
            .iter()
            .map(|t| m * t.qty as usize)
            .collect();
        let begun = match builder {
            Builder::Band => self.zones(recipe, &mut left),
            Builder::Left => true,
            Builder::Rows => self.rows(recipe, &mut left),
        };
        if !begun {
            return false;
        }
        self.fill_all(recipe, &left, builder)
    }

    /// Place the pieces that are left, type by type.
    fn fill_all(&mut self, recipe: &Recipe, left: &[usize], builder: Builder) -> bool {
        recipe.order.iter().all(|&t| {
            let from = match builder {
                Builder::Rows => self.room(t, recipe),
                _ => 0,
            };
            left[t] == 0 || self.fill(t, left[t], recipe, from)
        })
    }
}

/// What a worker changes between two builds.
#[derive(Clone, Debug)]
struct Recipe {
    order: Vec<usize>,
    alpha: Vec<f64>,
    up: Vec<bool>,
    angles: Vec<Vec<usize>>,
    bias: Vec<f64>,
    loose: Vec<bool>,
    rows: RowRecipe,
}

impl Recipe {
    fn new(kit: &Kit) -> Self {
        let n = kit.shapes.len();
        let mut order: Vec<_> = (0..n).collect();
        order.sort_by(|&a, &b| kit.shapes[b].area.total_cmp(&kit.shapes[a].area));
        let small = |s: &Shape| s.area < kit.opts.small_piece_mm2;
        Self {
            order,
            alpha: vec![1.; n],
            up: vec![false; n],
            angles: kit.facings.iter().map(|f| (0..f.len()).collect()).collect(),
            bias: vec![1.; n],
            loose: (0..n)
                .map(|t| kit.bands[t].is_empty() || kit.shapes[t].area < kit.opts.small_piece_mm2)
                .collect(),
            rows: RowRecipe::new(kit.shapes.iter().map(small).collect()),
        }
    }

    fn change(&mut self, builder: Builder, kit: &Kit, rng: &mut Rng) {
        let n = self.order.len();
        if builder == Builder::Rows && rng.below(4) > 0 {
            return self.rows.change(&kit.lanes, rng);
        }
        let t = rng.below(n);
        match (builder, rng.below(5)) {
            (Builder::Band, 0 | 1) => self.bias[t] *= (BIAS_SPREAD * rng.normal()).exp(),
            (Builder::Band, 2) => {
                if kit.shapes[t].area < LOOSE_MAX_MM2 && !kit.bands[t].is_empty() {
                    self.loose[t] ^= true;
                }
            }
            (Builder::Band, 3) => {
                self.order.swap(t, rng.below(n));
                self.alpha[t] = MAX_ALPHA * rng.unit();
            }
            (Builder::Left | Builder::Rows, 0) => {
                // Neighbors in the order, so large pieces stay early.
                let other = (t + rng.below(5)).saturating_sub(2).min(n - 1);
                self.order.swap(t, other);
            }
            (Builder::Left | Builder::Rows, 1) => {
                let all = kit.facings[t].len();
                let full = rng.below(3) == 0;
                self.angles[t] = (0..all).filter(|_| full || rng.unit() < 0.4).collect();
                if self.angles[t].is_empty() {
                    self.angles[t].push(rng.below(all));
                }
            }
            (Builder::Left | Builder::Rows, 2) => {
                self.alpha[t] = if rng.unit() < 0.4 {
                    1.
                } else {
                    MAX_ALPHA * rng.unit()
                };
            }
            (Builder::Left | Builder::Rows, 3) => {
                let moved = self.order.remove(t);
                self.order.insert(rng.below(n), moved);
            }
            _ => self.up[t] ^= true,
        }
    }
}

/// A complete strip of `m` sets starting at x = 0 on the sheet of its axis.
#[derive(Debug)]
pub struct Strip {
    pub m: usize,
    pub axis: Axis,
    pub from: &'static str,
    pub len: f64,
    pub sol: Solution,
    /// Set once a squeeze missed the sheet with this strip.
    pub squeezed: AtomicBool,
    /// Set once every finishing tool missed the sheet with this strip.
    pub failed: AtomicBool,
}

impl Strip {
    pub fn new(m: usize, axis: Axis, from: &'static str, len: f64, sol: Solution) -> Self {
        Self {
            m,
            axis,
            from,
            len,
            sol,
            squeezed: AtomicBool::new(false),
            failed: AtomicBool::new(false),
        }
    }
}

struct Rungs {
    strips: BTreeMap<usize, Arc<Strip>>,
    goal: usize,
    builds_at_goal: usize,
    fits: usize,
    runs: u64,
}

/// Shortest strip per set count, shared by all workers.
pub struct Ladder {
    inst: Arc<Instance>,
    shapes: Arc<Vec<Shape>>,
    rungs: Mutex<Rungs>,
    limit: usize,
    up: f64,
    give_up: f64,
}

impl Ladder {
    pub fn new(kit: &Kit) -> Self {
        let (inst, opts) = (&kit.inst, &kit.opts);
        let limit = inst.n_max();
        let start = opts.m_start_ratio * inst.l * inst.w / inst.set_area();
        Self {
            inst: inst.clone(),
            shapes: kit.shapes.clone(),
            rungs: Mutex::new(Rungs {
                strips: BTreeMap::new(),
                goal: (start as usize).clamp(1, limit.max(1)),
                builds_at_goal: 0,
                fits: 0,
                runs: 0,
            }),
            limit,
            up: (opts.m_up_if_len_le_mm - PLAN_LENGTH_MM) * kit.scale,
            give_up: (GIVE_UP_LENGTH_MM - PLAN_LENGTH_MM) * kit.scale,
        }
    }

    /// Some other source has a layout of `n` sets: aim above it.
    pub fn reached(&self, n: usize) {
        let mut r = self.rungs.lock().unwrap();
        r.fits = r.fits.max(n);
        let goal = (n + 1).min(self.limit.max(1));
        if goal > r.goal {
            r.goal = goal;
            r.builds_at_goal = 0;
        }
    }

    pub fn get(&self, m: usize) -> Option<Arc<Strip>> {
        self.rungs.lock().unwrap().strips.get(&m).cloned()
    }

    pub fn strips(&self) -> Vec<Arc<Strip>> {
        self.rungs
            .lock()
            .unwrap()
            .strips
            .values()
            .cloned()
            .collect()
    }

    pub fn runs(&self) -> u64 {
        self.rungs.lock().unwrap().runs
    }

    fn goal(&self) -> Option<usize> {
        let r = self.rungs.lock().unwrap();
        (r.fits < self.limit).then_some(r.goal)
    }

    /// Keep a strip if it is the shortest for its count. Without its rightmost
    /// pieces it also serves smaller counts, down to the first that fits the
    /// sheet. Return the strip that fits now, if any.
    pub fn keep(&self, mut strip: Arc<Strip>) -> Option<Arc<Strip>> {
        let mut r = self.rungs.lock().unwrap();
        loop {
            let m = strip.m;
            if r.strips.get(&m).is_some_and(|s| s.len <= strip.len) {
                return None;
            }
            r.strips.insert(m, strip.clone());
            if strip.len <= self.inst.l {
                r.fits = r.fits.max(m);
                return Some(strip);
            }
            if m == 1 {
                return None;
            }
            strip = Arc::new(self.trim(&strip));
        }
    }

    /// The same strip with one set less.
    fn trim(&self, strip: &Strip) -> Strip {
        let m = strip.m - 1;
        let mut placed: Vec<_> = strip
            .sol
            .placements
            .iter()
            .map(|p| {
                let shape = &self.shapes[p.type_idx];
                let pose = shape.pose(p);
                (pose.x + shape.bounds(pose.rot).hi[0], (p.type_idx, pose))
            })
            .collect();
        placed.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut left: Vec<_> = self.inst.types.iter().map(|t| m * t.qty as usize).collect();
        let mut len = 0.;
        let mut kept = Vec::with_capacity(placed.len());
        for (right, piece) in placed {
            if left[piece.0] > 0 {
                left[piece.0] -= 1;
                len = right;
                kept.push(piece);
            }
        }
        let sol = number(&self.inst, &self.shapes, &kept);
        Strip::new(m, strip.axis, strip.from, len, sol)
    }

    /// Count a build and move the goal by the length it leaves for the goal.
    fn finish_build(&self, m: usize) {
        let mut r = self.rungs.lock().unwrap();
        r.runs += 1;
        if m != r.goal {
            return;
        }
        r.builds_at_goal += 1;
        let over = r.strips.get(&m).map_or(f64::INFINITY, |s| s.len) - self.inst.l;
        let next = if over <= self.up {
            (m + 1).min(self.limit.max(1))
        } else if r.fits == 0 && r.builds_at_goal >= GIVE_UP_BUILDS && over > self.give_up {
            (m - 1).max(1)
        } else {
            m
        };
        if next != m {
            r.goal = next;
            r.builds_at_goal = 0;
        }
    }
}

/// One round of building by several workers until the clock runs out.
pub struct Shift<'a> {
    /// One entry per axis. Each gets an equal share of the workers.
    pub cad: &'a [(Kit, Ladder)],
    pub clock: Clock<'a>,
    /// Build only this count instead of following the ladder's goal.
    pub only: Option<usize>,
    /// Called for every strip that fits its sheet. True if it is the new best.
    pub fits: &'a (dyn Fn(&Strip) -> bool + Sync),
}

/// One builder per thread, in turns.
fn crew(threads: usize, builders: &[Builder]) -> impl Iterator<Item = Builder> {
    builders.iter().copied().cycle().take(threads)
}

/// On a turned sheet, bands ended 30 to 48 % too long in trials on development
/// files, against 0 to 6 % for leftmost filling. So fill only, if allowed.
fn builders_on(axis: Axis, builders: &[Builder]) -> &[Builder] {
    if axis == Axis::Y && builders.contains(&Builder::Left) {
        &[Builder::Left]
    } else {
        builders
    }
}

/// Axis, builder and seed of every worker. An odd thread goes to the first axis.
fn jobs(
    axes: &[Axis],
    threads: usize,
    builders: &[Builder],
    seed: u64,
) -> Vec<(usize, Builder, u64)> {
    let count = axes.len();
    (0..count)
        .flat_map(|i| {
            let share = (threads + count - 1 - i) / count;
            crew(share, builders_on(axes[i], builders))
                .zip(seed + AXIS_SEED * i as u64..)
                .map(move |(builder, seed)| (i, builder, seed))
        })
        .collect()
}

impl Shift<'_> {
    pub fn run(&self, threads: usize, builders: &[Builder], seed: u64) {
        let ready = |kit: &Kit| kit.feasible() && kit.inst.n_max() > 0;
        if !self.cad.iter().all(|(kit, _)| ready(kit)) {
            return;
        }
        let begin = Instant::now();
        thread::scope(|s| {
            let axes: Vec<_> = self.cad.iter().map(|(kit, _)| kit.axis).collect();
            let workers: Vec<_> = jobs(&axes, threads, builders, seed)
                .into_iter()
                .map(|(i, builder, seed)| s.spawn(move || self.work(i, builder, seed, begin)))
                .collect();
            for (i, worker) in workers.into_iter().enumerate() {
                if worker.join().is_err() {
                    eprintln!("hpfn: CAD worker {i} panicked");
                }
            }
        });
    }

    fn work(&self, axis: usize, builder: Builder, seed: u64, begin: Instant) {
        let (kit, ladder) = &self.cad[axis];
        let mut rng = Rng::new(seed);
        let mut table = Table::new(kit, self.clock);
        let mut kept = Recipe::new(kit);
        let mut kept_len = f64::INFINITY;
        let mut goal = 0;
        let mut first = true;
        let total = self
            .clock
            .end
            .saturating_duration_since(begin)
            .as_secs_f64();
        let [hot, cold] = kit.opts.accept_T_mm.map(|t| t * kit.scale);
        while !self.clock.out() {
            let Some(m) = self.only.or_else(|| ladder.goal()) else {
                break;
            };
            if m != goal {
                (goal, kept_len) = (m, f64::INFINITY);
            }
            let mut recipe = kept.clone();
            let progress = begin.elapsed().as_secs_f64() / total;
            if !first && builder == Builder::Rows && progress < FRESH_SHARE {
                recipe.rows.restart(&kit.lanes, &mut rng);
            } else if !first {
                for _ in 0..1 + rng.below(3) {
                    recipe.change(builder, kit, &mut rng);
                }
            }
            first = false;
            // Accept a strip that is longer by d with probability exp(-d / t).
            // Drawing the limit first lets a losing build stop early.
            let t = hot * (cold / hot).powf(begin.elapsed().as_secs_f64() / total);
            table.limit = kept_len - t * (1. - rng.unit()).ln();
            let done = table.build(builder, &recipe, m);
            if !done && self.clock.out() {
                break;
            }
            if done && builder == Builder::Rows && table.len <= table.limit {
                table.reflow(&recipe, &mut rng);
            }
            if done && table.len <= table.limit {
                (kept, kept_len) = (recipe, table.len);
                kept.rows.rows.clone_from(&table.used);
                self.keep(axis, &table, builder, m);
            }
            ladder.finish_build(m);
        }
    }

    fn keep(&self, axis: usize, table: &Table, builder: Builder, m: usize) {
        let (kit, ladder) = &self.cad[axis];
        if ladder.get(m).is_some_and(|s| s.len <= table.len) {
            return;
        }
        let from = match builder {
            Builder::Band => "band",
            Builder::Left => "left",
            Builder::Rows => "rows",
        };
        let sol = number(&kit.inst, &kit.shapes, &table.placed);
        let strip = Arc::new(Strip::new(m, kit.axis, from, table.len, sol));
        if let Some(strip) = ladder.keep(strip)
            && (self.fits)(&strip)
        {
            for (_, (_, other)) in self.cad.iter().enumerate().filter(|(i, _)| *i != axis) {
                other.reached(strip.m);
            }
        }
    }
}

/// Give the copies of each type to sets 1, 2, ... in turn.
pub fn number(inst: &Instance, shapes: &[Shape], placed: &[(usize, Pose)]) -> Solution {
    let mut used = vec![0; shapes.len()];
    let placements = placed
        .iter()
        .map(|(t, pose)| {
            let set = used[*t] / inst.types[*t].qty + 1;
            used[*t] += 1;
            shapes[*t].placement(*t, set, pose)
        })
        .collect();
    Solution { placements }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        cad::shape,
        io::{emit, parse_instance},
        solve::checked,
        validate::{Mode, validate},
    };
    use std::time::Duration;

    #[test]
    fn threads_split_evenly_between_the_builders() {
        use Builder::*;
        let crew = |threads, builders| super::crew(threads, builders).collect::<Vec<_>>();
        assert_eq!(crew(4, &[Band, Left]), [Band, Left, Band, Left]);
        assert_eq!(crew(8, &[Band, Left]), [Band, Left].repeat(4));
        assert_eq!(crew(4, &[Left]), [Left; 4]);
        assert_eq!(crew(1, &[Band, Left]), [Band]);
    }

    #[test]
    fn half_of_the_threads_build_on_the_turned_sheet() {
        use Builder::*;
        let (x, y) = (Axis::X, Axis::Y);
        let both = [Band, Left];
        let one = [(0, Band, 1), (0, Left, 2), (0, Band, 3), (0, Left, 4)];
        assert_eq!(jobs(&[x], 4, &both, 1), one);
        let two = [
            (0, Band, 1),
            (0, Left, 2),
            (1, Left, 10_001),
            (1, Left, 10_002),
        ];
        assert_eq!(jobs(&[x, y], 4, &both, 1), two);
        assert_eq!(jobs(&[x, y], 1, &both, 1), [(0, Band, 1)]);
        let bands = [(0, Band, 1), (0, Band, 2), (1, Band, 10_001)];
        assert_eq!(jobs(&[x, y], 3, &[Band], 1), bands);
    }

    fn kits(inst: Instance, axes: &[Axis]) -> Vec<Kit> {
        let opts = CadOptions {
            pattern_s_per_type: 0.1,
            ..Default::default()
        };
        let inst = Arc::new(inst);
        let sheets: Vec<_> = axes.iter().map(|a| (*a, a.sheet(&inst))).collect();
        let shapes = Arc::new(shape::prepare(&inst, &opts, 2));
        let cancel = AtomicBool::new(false);
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(5),
            cancel: &cancel,
        };
        Kit::new(
            &sheets,
            shapes,
            &opts,
            &RowOptions::default(),
            true,
            2,
            1,
            clock,
        )
    }

    /// No piece equals its mirror image, so only a turn brings a layout back.
    const CHIRAL: &str = r#""pieces":[
        {"id":"a","quantity":2,"vertices":[[0,0],[170,0],[170,40],[50,40],[50,110],[0,90]]},
        {"id":"b","quantity":1,"vertices":[[0,0],[120,20],[90,70],[10,60]]}]}"#;

    #[test]
    fn chiral_pieces_built_across_the_sheet_are_valid_after_the_turn_back() {
        let text = format!(r#"{{"L":1100,"W":420,{CHIRAL}"#);
        let inst = parse_instance(&text).unwrap();
        let kit = kits(inst.clone(), &[Axis::Y]).remove(0);
        assert_eq!((kit.inst.l, kit.inst.w), (420., 1100.));
        let cancel = AtomicBool::new(false);
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(20),
            cancel: &cancel,
        };
        for builder in [Builder::Band, Builder::Left] {
            let mut table = Table::new(&kit, clock);
            let m = 5;
            assert!(table.build(builder, &Recipe::new(&kit), m));
            assert!(table.len <= inst.w, "{builder:?}: {}", table.len);
            let sol = number(&kit.inst, &kit.shapes, &table.placed);
            let (n, sol) = checked(&inst, Axis::Y.restore(&inst, sol)).unwrap();
            assert_eq!(n, m, "{builder:?}");
            // The layout leaves the short side free, not the long one.
            let report = validate(&inst, &emit(&inst, &sol), Mode::Strict).unwrap();
            assert_eq!((report.n_valid, report.ne), (m, 0));
        }
    }

    #[test]
    fn rows_hold_every_piece_and_a_refill_never_makes_them_longer() {
        let text = format!(r#"{{"L":1500,"W":420,{CHIRAL}"#);
        let inst = parse_instance(&text).unwrap();
        let kit = kits(inst.clone(), &[Axis::X]).remove(0);
        let cancel = AtomicBool::new(false);
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(20),
            cancel: &cancel,
        };
        let mut table = Table::new(&kit, clock);
        let mut rng = Rng::new(3);
        let mut recipe = Recipe::new(&kit);
        let m = 12;
        for turn in 0..8 {
            assert!(table.build(Builder::Rows, &recipe, m), "{turn}");
            assert!(!table.used.is_empty());
            let len = table.len;
            table.reflow(&recipe, &mut rng);
            assert!(table.len <= len, "{turn}: {} after {len}", table.len);
            let sol = number(&kit.inst, &kit.shapes, &table.placed);
            assert_eq!(sol.placements.len(), 3 * m);
            assert!(table.len <= inst.l, "{turn}: {}", table.len);
            let (n, _) = checked(&inst, sol).unwrap();
            assert_eq!(n, m, "{turn}");
            // Go on from the rows that were laid, as a worker does.
            recipe.rows.rows.clone_from(&table.used);
            recipe.change(Builder::Rows, &kit, &mut rng);
        }
    }

    #[test]
    fn ladder_limits_are_shares_of_the_sheet_length() {
        let text = format!(r#"{{"L":6000,"W":1500,{CHIRAL}"#);
        let kits = kits(parse_instance(&text).unwrap(), &[Axis::X, Axis::Y]);
        for (kit, length) in kits.iter().zip([6000., 1500.]) {
            let ladder = Ladder::new(kit);
            assert_eq!(kit.inst.l, length);
            assert!((1. + ladder.up / length - 1.0217).abs() < 1e-4);
            assert!((1. + ladder.give_up / length - 1.08).abs() < 1e-9);
        }
        // Another source only ever raises the goal.
        let ladder = Ladder::new(&kits[1]);
        let goal = ladder.goal().unwrap();
        ladder.reached(goal + 3);
        assert_eq!(ladder.goal(), Some(goal + 4));
        ladder.reached(goal);
        assert_eq!(ladder.goal(), Some(goal + 4));
        ladder.reached(ladder.limit);
        assert_eq!(ladder.goal(), None);
    }

    #[test]
    fn long_strips_also_serve_smaller_counts() {
        let inst = parse_instance(
            r#"{"L":300,"W":100,"pieces":[
                {"id":"a","quantity":2,"vertices":[[0,0],[60,0],[60,40],[0,40]]},
                {"id":"b","quantity":1,"vertices":[[0,0],[30,0],[0,30]]}]}"#,
        )
        .unwrap();
        let opts = CadOptions {
            pattern_s_per_type: 0.1,
            cap_mm: 900.,
            ..Default::default()
        };
        let shapes = Arc::new(shape::prepare(&inst, &opts, 2));
        let cancel = AtomicBool::new(false);
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(5),
            cancel: &cancel,
        };
        let sheets = [(Axis::X, Arc::new(inst))];
        let kit = Kit::new(
            &sheets,
            shapes,
            &opts,
            &RowOptions::default(),
            true,
            2,
            1,
            clock,
        )
        .remove(0);
        let ladder = Ladder::new(&kit);
        let mut table = Table::new(&kit, clock);
        assert!(table.build(Builder::Left, &Recipe::new(&kit), 7));
        assert!(table.len > kit.inst.l);
        let sol = number(&kit.inst, &kit.shapes, &table.placed);
        let fits = ladder.keep(Arc::new(Strip::new(7, Axis::X, "left", table.len, sol)));
        let fits = fits.expect("some count fits");
        assert!(fits.m < 7 && fits.len <= kit.inst.l);
        let strips = ladder.strips();
        assert_eq!(strips.len(), 8 - fits.m);
        for (s, m) in strips.iter().zip(fits.m..) {
            assert_eq!((s.m, s.sol.placements.len()), (m, 3 * m));
            let right = s.sol.placements.iter().map(|p| {
                let shape = &kit.shapes[p.type_idx];
                let pose = shape.pose(p);
                pose.x + shape.bounds(pose.rot).hi[0]
            });
            assert!((right.fold(0., f64::max) - s.len).abs() < 1e-9);
        }
        assert!(strips.windows(2).all(|w| w[0].len <= w[1].len));
        let report = validate(&kit.inst, &emit(&kit.inst, &fits.sol), Mode::Strict).unwrap();
        assert_eq!((report.n_valid, report.ne), (fits.m, 0));

        // A strip that is not shorter changes nothing.
        let len = strips.last().unwrap().len;
        let same = Strip::new(7, Axis::X, "left", len, Solution::default());
        assert!(ladder.keep(Arc::new(same)).is_none());
        assert_eq!(ladder.get(7).unwrap().sol.placements.len(), 21);
    }
}
