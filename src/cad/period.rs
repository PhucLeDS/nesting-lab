//! Cells that repeat: one set and its half-turned copy fill the height of the
//! sheet and tile the plane along x. A strip cell has two straight ends and
//! loses cloth at every seam. A repeating cell has none, so only the two ends
//! of the sheet are straight, and those are packed once more against the edge.
//!
//! Overlap measure, weights and move order follow the Sparrow paper (arXiv
//! 2509.13329). Repeating a set together with its half-turned copy follows the
//! README of team BeyondTheLimit. The code is new and uses neither source.
use super::{
    Clock, Rng,
    shape::{self, Outline, Pose, Shape},
};
use crate::{
    Instance, Placement, Solution,
    geom::{self, Point},
};
use serde::Deserialize;
use std::{
    f64::consts::{FRAC_PI_2, PI, TAU},
    sync::{
        Mutex, OnceLock,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread,
    time::{Duration, Instant},
};

/// Values per block. The compiler turns loops over a block into vector code.
const LANES: usize = 8;
/// Groups of samples to look at more closely, in one list.
const MAX_OPEN: usize = 64;
const FIELD_MM: f64 = 1.6;
const NODE_MM: f32 = 1.2;
const RIM_MM: f64 = 4.;
/// Two nodes of one grid cell differ by less than their distance, so no value in
/// the cell is this much below the one at its nearest node.
const CELL_MM: f32 = 1.4;
/// Hulls that keep the gap and this much more: then no value that the field gives
/// for a sample is below the gap.
const HULL_MM: f32 = 1.25;
/// How many of the deepest poles a glance looks at, and how far two of them must
/// overlap so that samples of the outlines, `RIM_MM` apart, cannot miss it.
const CORE: usize = 4;
const SURE_MM: f32 = 12.;
/// Snapping two points to their nodes, and `NODE_MM` once more.
const SNAP_MM: f32 = 3.6;
/// A sum that is above a limit by this share is above it in any order.
const ABOVE: f64 = 1. + 1e-9;
/// Wider than the circle around one group of rim samples, plus the gap.
const FIELD_MARGIN_MM: f64 = 18.;
const MAX_POLES: usize = 64;
const MIN_POLE_MM: f32 = 1.5;
/// Corners of the polygon that stands for a circle during the search.
const CIRCLE_CORNERS: usize = 64;
/// Soft end of the overlap measure, as a share of the larger diameter, and
/// how many times that far apart two poles still count.
const SOFT: f32 = 0.005;
const FAR: f32 = 8.;
/// Random positions per move, near the piece and anywhere.
const NEAR: usize = 40;
const ANYWHERE: usize = 80;
/// Positions that the coarse descent starts from, at most.
const KEEP: usize = 3;
/// With `quick_moves`, a descent gives up once its cost is above the best one of the
/// same move by these factors, after 0, 4, 8, ... steps. Of the descents that are so
/// far behind, about one in twenty would still win. And one from where the piece
/// stands begins with steps shorter by the last number.
const BEHIND: [f64; 6] = [f64::INFINITY, f64::INFINITY, 2., 1.5, 1.25, 1.2];
const CLOSE: f64 = 0.5;
/// Rounds without progress before a strike, and strikes before giving up.
const PATIENCE: usize = 100;
const STRIKES: usize = 2;
/// A separation may quit after this many rounds, once so many in a row brought
/// nothing, if the layout is behind the middle one of at least `POOL` others.
const QUIT_ROUNDS: usize = 50;
const QUIT_IDLE: usize = 25;
const POOL: usize = 3;
/// Share of a run that may leave the best layout to look elsewhere.
const EXPLORE: f64 = 0.8;
/// By this share of its length a cell gets shorter at a time during that.
const STEP: f64 = 0.001;
/// How far down the list of failed layouts the next one to go on from may be.
const SPREAD: f64 = 0.25;
/// The weight of an overlap grows by this factor, and by up to `RAISE` more for the
/// largest one. The weight of a pair that keeps its gap shrinks by the last one.
const GROWTH: f64 = 1.2;
const RAISE: f64 = 0.8;
const DECAY: f64 = 0.95;
/// With `quick_polish`, a small step of the final polish may take so many rounds
/// without progress: those that work mostly do so at once, and the next one cuts
/// the cell elsewhere. The steps begin with the first of these shares of the length
/// and stay between the other two. They change by the factors after a success and
/// after a failure.
const POLISH_ROUNDS: usize = 15;
const POLISH: [f64; 3] = [2e-4, 5e-6, 5e-4];
const PACE: [f64; 2] = [1.5, 0.8];
/// Where the descents end, as shares of the shorter side: first and last pass.
const FINE: [f64; 2] = [0.02, 0.001];
/// Share of a run before the threads begin to share their best layout.
const ALONE: f64 = 0.4;
/// Share of `cell_s` that each of the short searches before the long one gets.
const START_SHARE: f64 = 0.1;
/// Columns of one period in which the empty cloth is measured, and how many of
/// the emptiest ones a cut may take. A column and its half-turned copy are
/// equally empty, so these are half as many places.
const COLUMNS: usize = 48;
const EMPTIEST: usize = 10;
/// Grid for the holes of a cell, how many of the largest may be refilled, and
/// how many of the closest pieces are taken out for that.
const HOLE_GRID_MM: f64 = 10.;
const HOLES: usize = 3;
const TAKEN: [usize; 2] = [3, 6];
/// Pieces below this share of the largest area are small. Without them a cell
/// gets no shorter than the whole set would be at this density.
const SMALL: f64 = 0.1;
const DENSE: f64 = 0.86;
/// More room for a cell that did not get clean: from a random start, and from
/// one that is almost there.
const GROW: [f64; 2] = [1.05, 1.01];
/// Between a tile and its half-turned copy, as between the tiles of a strip.
const TILE_GAP_MM: f64 = 1.01;
/// Share of a run without a shorter common cell before half of the threads
/// change to the second one.
const WAIT: f64 = 0.1;
/// What begins this close to the cut gets loose: in the many short searches for
/// an end, and in the last long one unless `reach_mm` says otherwise.
const REACH_MM: [f64; 2] = [200., 350.];
/// Loose pieces may move this far behind the last one of them.
const ROOM_MM: f64 = 60.;
/// What the two ends of a strip mostly add to it together, from the shortest to the
/// longest, and how much too long a strip may be for the squeeze after it.
const ENDS_MM: [f64; 2] = [15., 95.];
const PRESS_MM: f64 = 30.;
/// Left for the strips when a cell gets the time of the squeeze.
const SPARE_S: f64 = 0.4;
/// The last steps shorten a cell by up to this share of its length.
const LAST: f64 = 0.005;
/// Time of a short search, and the share of the time for ends that these get.
const END_RUN_S: f64 = 1.5;
const END_SHARE: f64 = 0.3;

/// The `period` section of an experiment config.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PeriodOptions {
    pub threads: usize,
    /// Time for the cells, and for one search of one thread.
    pub cell_s: f64,
    pub run_s: f64,
    /// Time for the two ends.
    pub cap_s: f64,
    /// Time that the search leaves to the squeeze after it.
    pub keep_s: f64,
    /// Clearance during the search. The check asks for the gap of the task.
    pub gap_mm: f64,
    // Keys of the fourth study. The defaults leave the search as it was.
    /// Random starts per thread. If more than one, each gets a short search and
    /// the threads go on from the shortest cells, one each.
    #[serde(default = "one_start")]
    pub starts: usize,
    /// Share of the time for the cells before the threads share their best one.
    #[serde(default = "alone")]
    pub share_from: f64,
    // Keys of the fifth study. They act on the search for the cell only.
    /// Cut the cell at two places that lie half-turned to each other, so that a
    /// piece and its copy move alike.
    #[serde(default)]
    pub cut_both: bool,
    /// Share of the cuts that go through one of the emptiest columns.
    #[serde(default)]
    pub cut_sparse: f64,
    /// Share of the swaps that refill the surroundings of a large hole instead.
    #[serde(default)]
    pub rebuild: f64,
    /// Share of the time for a cell without the small pieces.
    #[serde(default)]
    pub big_first: f64,
    /// Let half of the threads try the second best cell once the best one gets
    /// no shorter.
    #[serde(default)]
    pub second_cell: bool,
    /// Half of the threads start from the best tile with one set of the plain
    /// solver.
    #[serde(default)]
    pub from_tile: bool,
    // Keys of the sixth study, for the cell only as well. The first three act on
    // the search with small steps before the final polish.
    /// Rounds without progress before a strike, and strikes before giving up.
    #[serde(default = "patience")]
    pub patience: usize,
    #[serde(default = "strikes")]
    pub strikes: usize,
    /// Give a layout up early if it is behind most of the earlier ones.
    #[serde(default)]
    pub quit_behind: bool,
    /// Share of the random positions per move.
    #[serde(default = "all_samples")]
    pub samples: f64,
    // Keys of the seventh study.
    /// Give the time for the squeeze to the cell if no strip will need it.
    #[serde(default)]
    pub use_rest: bool,
    /// Else give the squeeze so much of the time for the ends.
    #[serde(default)]
    pub press_more_s: f64,
    /// Squeeze with long steps first.
    #[serde(default)]
    pub bold_press: bool,
    /// Share of the time for the cell that may leave the best layout.
    #[serde(default = "explore")]
    pub explore: f64,
    #[serde(default = "step")]
    pub step: f64,
    #[serde(default = "spread")]
    pub spread: f64,
    #[serde(default = "raise")]
    pub raise: f64,
    #[serde(default = "decay")]
    pub decay: f64,
    /// Positions per move that the coarse descent starts from.
    #[serde(default = "keep")]
    pub keep: usize,
    /// Stop the descents at steps so many times as long.
    #[serde(default = "all_samples")]
    pub coarse: f64,
    /// How far from the edge pieces get loose in the last long search for an end.
    #[serde(default = "reach")]
    pub reach_mm: f64,
    /// Let `patience`, `strikes`, `quit_behind` and `samples` act on the ends too.
    #[serde(default)]
    pub quick_ends: bool,
    /// Spend less time on the descents of a move: take the first of two opposite
    /// steps that helps, and drop a descent that is far behind the best one. For the
    /// cell and for the ends.
    #[serde(default)]
    pub quick_moves: bool,
    /// Give up a small step of the final polish soon, and let the steps follow what
    /// works. For the cell and for the ends.
    #[serde(default)]
    pub quick_polish: bool,
    /// So much of `cell_s` first goes into the shortest layout of one set between two
    /// straight edges. Half of the threads then start from it.
    #[serde(default)]
    pub tile_s: f64,
    /// With `big_first`: put the pieces down in groups by size, the largest first. A
    /// new group begins at 1/2, 1/4, 1/8, ... of the largest area, so many times.
    /// Zero: two groups, cut at `SMALL`.
    #[serde(default)]
    pub size_cuts: usize,
    /// With `big_first`: without the small pieces the cell gets no shorter than the
    /// whole set would be at this density.
    #[serde(default = "dense")]
    pub dense: f64,
}

fn one_start() -> usize {
    1
}

fn alone() -> f64 {
    ALONE
}

fn patience() -> usize {
    PATIENCE
}

fn strikes() -> usize {
    STRIKES
}

fn all_samples() -> f64 {
    1.
}

fn explore() -> f64 {
    EXPLORE
}

fn step() -> f64 {
    STEP
}

fn spread() -> f64 {
    SPREAD
}

fn raise() -> f64 {
    RAISE
}

fn decay() -> f64 {
    DECAY
}

fn keep() -> usize {
    KEEP
}

fn reach() -> f64 {
    REACH_MM[1]
}

fn dense() -> f64 {
    DENSE
}

impl Default for PeriodOptions {
    fn default() -> Self {
        Self {
            threads: 4,
            cell_s: 45.,
            run_s: 45.,
            cap_s: 10.,
            keep_s: 25.,
            gap_mm: 1.01,
            starts: one_start(),
            share_from: alone(),
            cut_both: false,
            cut_sparse: 0.,
            rebuild: 0.,
            big_first: 0.,
            second_cell: false,
            from_tile: false,
            patience: patience(),
            strikes: strikes(),
            quit_behind: false,
            samples: all_samples(),
            use_rest: false,
            press_more_s: 0.,
            bold_press: false,
            explore: explore(),
            step: step(),
            spread: spread(),
            raise: raise(),
            decay: decay(),
            keep: keep(),
            coarse: all_samples(),
            reach_mm: reach(),
            quick_ends: false,
            quick_moves: false,
            quick_polish: false,
            tile_s: 0.,
            size_cuts: 0,
            dense: dense(),
        }
    }
}

impl PeriodOptions {
    pub fn valid(&self) -> bool {
        let positive = |v: f64| v.is_finite() && v > 0.;
        let times = [self.cell_s, self.run_s, self.cap_s, self.keep_s];
        self.threads > 0
            && times.into_iter().all(positive)
            && self.gap_mm >= 1.
            && self.gap_mm < 2.
            && self.starts > 0
            // The short searches belong to one long one.
            && (self.starts == 1
                || self.run_s >= self.cell_s && self.starts as f64 * START_SHARE <= 0.5)
            && self.share_from > 0.
            && self.share_from <= 1.
            && [self.cut_sparse, self.rebuild].iter().all(|v| (0. ..=1.).contains(v))
            && (0. ..=0.5).contains(&self.big_first)
            && self.patience > 0
            && self.strikes > 0
            && self.samples > 0.
            && self.samples <= 2.
            && self.press_more_s >= 0.
            && self.press_more_s <= 0.8 * self.cap_s
            && self.explore > 0.
            && self.explore < 1.
            && self.step > 0.
            && self.step <= 0.01
            && self.spread > 0.
            && self.spread <= 1.
            && self.raise >= 0.
            && self.raise <= 2.
            && self.decay > 0.5
            && self.decay <= 1.
            && (1..=KEEP).contains(&self.keep)
            && self.coarse >= 1.
            && self.coarse <= 5.
            && self.reach_mm >= REACH_MM[0]
            && self.reach_mm <= 1000.
            && self.tile_s >= 0.
            // It is a part of one long search, and there is one tile to start from.
            && (self.tile_s == 0.
                || self.tile_s <= 0.25 * self.cell_s
                    && self.starts == 1
                    && self.run_s >= self.cell_s
                    && !self.from_tile)
            && self.size_cuts <= 8
            && (0.7..=0.95).contains(&self.dense)
    }

    /// When short search `i` ends.
    fn start_end_s(&self, i: usize) -> f64 {
        START_SHARE * self.cell_s * (i / self.threads + 1) as f64
    }

    /// When the threads begin to share in a run of this length.
    fn share_s(&self, run: usize, run_s: f64) -> f64 {
        run_s * (run as f64 + self.share_from)
    }
}

/// Signed distance to the outline on a grid, negative inside.
struct Field {
    lo: [f32; 2],
    inv: f32,
    /// Largest usable grid coordinates.
    hi: [f32; 2],
    nx: usize,
    v: Vec<f32>,
}

impl Field {
    fn new(verts: &[Point]) -> Self {
        let b = geom::Bounds::of(verts.iter().copied());
        let lo = b.lo.map(|v| v - FIELD_MARGIN_MM);
        let count =
            |i: usize| ((b.size()[i] + 2. * FIELD_MARGIN_MM) / FIELD_MM).ceil() as usize + 2;
        let (nx, ny) = (count(0), count(1));
        let edges: Vec<_> = geom::edges(verts)
            .map(|(a, b)| (a, [b[0] - a[0], b[1] - a[1]]))
            .filter(|(_, d)| d[0] != 0. || d[1] != 0.)
            .map(|(a, d)| (a, d, 1. / (d[0] * d[0] + d[1] * d[1])))
            .collect();
        let mut v = Vec::with_capacity(nx * ny);
        for j in 0..ny {
            for i in 0..nx {
                let (x, y) = (lo[0] + i as f64 * FIELD_MM, lo[1] + j as f64 * FIELD_MM);
                let (mut best, mut inside) = (f64::INFINITY, false);
                for &(a, d, inv) in &edges {
                    let (px, py) = (x - a[0], y - a[1]);
                    let t = ((px * d[0] + py * d[1]) * inv).clamp(0., 1.);
                    let (ex, ey) = (px - t * d[0], py - t * d[1]);
                    best = best.min(ex * ex + ey * ey);
                    if (a[1] > y) != (a[1] + d[1] > y)
                        && ((d[0] * py - d[1] * px > 0.) == (d[1] > 0.))
                    {
                        inside = !inside;
                    }
                }
                let d = best.sqrt() as f32;
                v.push(if inside { -d } else { d });
            }
        }
        Self {
            lo: lo.map(|v| v as f32),
            inv: (1. / FIELD_MM) as f32,
            hi: [nx as f32 - 1.01, ny as f32 - 1.01],
            nx,
            v,
        }
    }

    /// The value at the nearest node, at most `NODE_MM` off. Only for a point on
    /// the grid, or the index is out of bounds.
    #[inline]
    fn near(&self, x: f32, y: f32) -> f32 {
        self.v[(y + 0.5) as i32 as usize * self.nx + (x + 0.5) as i32 as usize]
    }

    fn at(&self, x: f32, y: f32) -> f32 {
        let (i, j) = (x as i32, y as i32);
        let (u, v) = (x - i as f32, y - j as f32);
        let k = j as usize * self.nx + i as usize;
        let (low, high) = (&self.v[k..k + 2], &self.v[k + self.nx..k + self.nx + 2]);
        (low[0] * (1. - u) + low[1] * u) * (1. - v) + (high[0] * (1. - u) + high[1] * u) * v
    }

    /// Distance from a point to the piece, below zero inside. From the real edges
    /// where the grid ends.
    fn distance(&self, shape: &Shape, [x, y]: Point) -> f64 {
        let on = |v: f64, d: usize| (v as f32 - self.lo[d]) * self.inv;
        let (u, v) = (on(x, 0), on(y, 1));
        if u >= 0. && u <= self.hi[0] && v >= 0. && v <= self.hi[1] {
            return f64::from(self.at(u, v));
        }
        match shape.disk {
            Some(r) => x.hypot(y) - r,
            None => geom::circle_polygon_distance([x, y], 0., &shape.verts),
        }
    }

    /// Circles inside the outline, deepest first, until they cover most of it.
    fn poles(&self, area: f64) -> Vec<[f32; 3]> {
        let step = FIELD_MM as f32;
        let point = |k: usize| {
            [
                self.lo[0] + (k % self.nx) as f32 * step,
                self.lo[1] + (k / self.nx) as f32 * step,
            ]
        };
        let mut open: Vec<usize> = (0..self.v.len()).filter(|&k| self.v[k] < 0.).collect();
        let (mut poles, mut covered) = (Vec::new(), 0.);
        while poles.len() < MAX_POLES {
            if poles.len() >= 8 && covered >= 0.9 * area
                || poles.len() >= 16 && covered >= 0.8 * area
            {
                break;
            }
            let deepest = open
                .iter()
                .copied()
                .min_by(|&a, &b| self.v[a].total_cmp(&self.v[b]));
            let Some(k) = deepest.filter(|&k| self.v[k] <= -MIN_POLE_MM) else {
                break;
            };
            let (c, r) = (point(k), -self.v[k]);
            poles.push([c[0], c[1], r]);
            let before = open.len();
            open.retain(|&q| {
                let p = point(q);
                (p[0] - c[0]).powi(2) + (p[1] - c[1]).powi(2) >= r * r
            });
            covered += (before - open.len()) as f64 * FIELD_MM * FIELD_MM;
        }
        if poles.is_empty() {
            poles.push([0., 0., 1.]);
        }
        poles
    }
}

type Block = [f32; LANES];

/// Up to `LANES` neighbours and a circle around them: poles with their radii, or
/// samples of the rim with radius zero.
#[derive(Clone)]
struct Group {
    center: [f32; 2],
    reach: f32,
    x: Block,
    y: Block,
    /// Negative where there is no pole.
    r: Block,
}

impl Group {
    fn new(points: &[[f32; 3]], pad: [f32; 3]) -> Self {
        let (mut lo, mut hi) = ([f32::MAX; 2], [f32::MIN; 2]);
        for p in points {
            for d in 0..2 {
                lo[d] = lo[d].min(p[d] - p[2]);
                hi[d] = hi[d].max(p[d] + p[2]);
            }
        }
        let center = [0, 1].map(|d| 0.5 * (lo[d] + hi[d]));
        let far = |p: &[f32; 3]| (p[0] - center[0]).hypot(p[1] - center[1]) + p[2];
        let pick = |d: usize| std::array::from_fn(|k| points.get(k).unwrap_or(&pad)[d]);
        Self {
            center,
            reach: points.iter().map(far).fold(0., f32::max),
            x: pick(0),
            y: pick(1),
            r: pick(2),
        }
    }

    /// Split poles into groups that lie close together.
    fn split(mut poles: Vec<[f32; 3]>, groups: &mut Vec<Self>) {
        if poles.len() <= LANES {
            groups.push(Self::new(&poles, [0., 0., -1.]));
            return;
        }
        let side = |d: usize| {
            let all = poles.iter().map(|p| p[d]);
            all.clone().fold(f32::MIN, f32::max) - all.fold(f32::MAX, f32::min)
        };
        let d = usize::from(side(1) > side(0));
        poles.sort_by(|a, b| a[d].total_cmp(&b[d]));
        let rest = poles.split_off(poles.len().div_ceil(LANES) / 2 * LANES);
        Self::split(poles, groups);
        Self::split(rest, groups);
    }
}

/// Samples of an outline in groups, the circles of these groups in blocks, and the
/// circles of these blocks in blocks again.
struct Rim {
    groups: Vec<Group>,
    circles: Vec<[Block; 3]>,
    /// Center, reach over the centers and reach over the whole circles.
    outer: Vec<[Block; 4]>,
}

impl Rim {
    fn new(verts: &[Point]) -> Self {
        let mut samples = Vec::new();
        for (a, b) in geom::edges(verts) {
            let d = [b[0] - a[0], b[1] - a[1]];
            let parts = (d[0].hypot(d[1]) / RIM_MM).ceil().max(1.);
            samples.extend((0..parts as usize).map(|q| {
                let t = q as f64 / parts;
                [(a[0] + t * d[0]) as f32, (a[1] + t * d[1]) as f32, 0.]
            }));
        }
        let group = |c: &[[f32; 3]]| Group::new(c, c[0]);
        let mut groups: Vec<_> = samples.chunks(LANES).map(group).collect();
        // Fill the last block of circles with copies.
        while groups.len() % LANES > 0 {
            groups.push(groups[0].clone());
        }
        let circle = |g: &Group| [g.center[0], g.center[1], g.reach];
        let block = |c: &[Group]| [0, 1, 2].map(|d| std::array::from_fn(|k| circle(&c[k])[d]));
        let circles: Vec<[Block; 3]> = groups.chunks(LANES).map(block).collect();
        let around = |c: &[Block; 3]| {
            let middle = |v: &Block| {
                let low = v.iter().copied().fold(f32::MAX, f32::min);
                0.5 * (low + v.iter().copied().fold(f32::MIN, f32::max))
            };
            let (x, y) = (middle(&c[0]), middle(&c[1]));
            let far = |k: usize| (c[0][k] - x).hypot(c[1][k] - y);
            let centers = (0..LANES).map(far).fold(0., f32::max);
            let all = (0..LANES).map(|k| far(k) + c[2][k]).fold(0., f32::max);
            [x, y, centers, all]
        };
        let around: Vec<_> = circles.iter().map(around).collect();
        // Nothing gets close to the copies that fill the last block.
        let copy = [0., 0., f32::NEG_INFINITY, f32::NEG_INFINITY];
        let outer = |c: &[[f32; 4]]| {
            [0, 1, 2, 3].map(|d| std::array::from_fn(|k| c.get(k).unwrap_or(&copy)[d]))
        };
        Self {
            outer: around.chunks(LANES).map(outer).collect(),
            circles,
            groups,
        }
    }
}

/// A convex outline: its corners, and its edges as the direction away from the
/// piece and how far out the edge lies. Both in blocks.
struct Hull {
    corners: Vec<[Block; 2]>,
    edges: Vec<[Block; 3]>,
}

impl Hull {
    fn new(hull: &[Point]) -> Self {
        let edges: Vec<[f32; 3]> = geom::edges(hull)
            .filter_map(|(a, b)| {
                let d = [b[0] - a[0], b[1] - a[1]];
                let length = d[0].hypot(d[1]);
                // The hull runs counterclockwise.
                let out = [d[1] / length, -d[0] / length];
                let far = out[0] * a[0] + out[1] * a[1];
                (length > 1e-6).then_some([out[0] as f32, out[1] as f32, far as f32])
            })
            .collect();
        let corner = |c: &[Point], k: usize, d: usize| c.get(k).unwrap_or(&c[0])[d] as f32;
        Self {
            corners: (hull.chunks(LANES))
                .map(|c| [0, 1].map(|d| std::array::from_fn(|k| corner(c, k, d))))
                .collect(),
            edges: (edges.chunks(LANES))
                .map(|e| [0, 1, 2].map(|d| std::array::from_fn(|k| e.get(k).unwrap_or(&e[0])[d])))
                .collect(),
        }
    }

    /// How far another hull, turned at `t`, stays outside of this edge.
    #[inline]
    fn beyond(&self, edge: usize, b: &Self, (s, c): (f32, f32), t: [f32; 2]) -> f32 {
        let [x, y, far] = self.edges[edge / LANES].map(|v| v[edge % LANES]);
        // The direction as the other hull sees it.
        let (u, v) = (c * x + s * y, c * y - s * x);
        let mut least = [f32::INFINITY; LANES];
        for [bx, by] in &b.corners {
            for k in 0..LANES {
                let d = u * bx[k] + v * by[k];
                least[k] = if d < least[k] { d } else { least[k] };
            }
        }
        let least = least
            .iter()
            .fold(f32::INFINITY, |a, &b| if b < a { b } else { a });
        least + x * t[0] + y * t[1] - far
    }

    /// The edge that the other hull stays farthest away from.
    fn widest(&self, b: &Self, (s, c): (f32, f32), t: [f32; 2]) -> (f32, usize) {
        let mut best = (f32::NEG_INFINITY, 0);
        for (part, [x, y, far]) in self.edges.iter().enumerate() {
            let (mut u, mut v, mut out) = ([0f32; LANES], [0f32; LANES], [0f32; LANES]);
            for k in 0..LANES {
                (u[k], v[k]) = (c * x[k] + s * y[k], c * y[k] - s * x[k]);
                out[k] = x[k] * t[0] + y[k] * t[1] - far[k];
            }
            let mut least = [f32::INFINITY; LANES];
            for [bx, by] in &b.corners {
                for (bx, by) in bx.iter().zip(by) {
                    for k in 0..LANES {
                        let d = u[k] * bx + v[k] * by;
                        least[k] = if d < least[k] { d } else { least[k] };
                    }
                }
            }
            for k in 0..LANES {
                if least[k] + out[k] > best.0 {
                    best = (least[k] + out[k], part * LANES + k);
                }
            }
        }
        best
    }
}

/// What the search reads about one type, around the area centroid.
struct Form {
    hull: Vec<Point>,
    sides: Hull,
    hull_area: f64,
    diameter: f32,
    /// Shorter side of the bounding box in the input position.
    side: f64,
    angles: Vec<f64>,
    /// The turn by each of these angles, and the box around the piece then.
    stand: Vec<((f64, f64), Box4)>,
    poles: Vec<Group>,
    /// The deepest poles.
    core: [Block; 3],
    rim: Rim,
    field: Field,
}

impl Form {
    fn new(shape: &Shape) -> Self {
        let circle = |r: f64| {
            let out = r / (PI / CIRCLE_CORNERS as f64).cos();
            let corner = |i: usize| (TAU * i as f64 / CIRCLE_CORNERS as f64).sin_cos();
            let corners = (0..CIRCLE_CORNERS).map(corner);
            corners
                .map(|(s, c)| [out * c, out * s])
                .collect::<Vec<Point>>()
        };
        let verts = shape.disk.map_or_else(|| shape.verts.clone(), circle);
        let hull = geom::convex_hull(&verts);
        let far = |a: &Point, b: &Point| (a[0] - b[0]).hypot(a[1] - b[1]);
        let diameter = hull
            .iter()
            .flat_map(|a| hull.iter().map(move |b| far(a, b)));
        let size = geom::Bounds::of(hull.iter().copied()).size();
        // Upright, and with the smallest bounding rectangle upright.
        let mut angles: Vec<f64> = (0..4).map(|k| k as f64 * FRAC_PI_2).collect();
        let lean = shape.mbr.angle.rem_euclid(FRAC_PI_2);
        if lean.min(FRAC_PI_2 - lean) > 1e-4 {
            angles.extend((0..4).map(|k| lean + k as f64 * FRAC_PI_2));
        }
        if shape.disk.is_some() {
            angles.truncate(1);
        }
        let field = Field::new(&verts);
        let mut poles = Vec::new();
        let all = field.poles(shape.area);
        let deep = |d: usize| std::array::from_fn(|k| all.get(k).map_or(0., |p| p[d]));
        let core = [deep(0), deep(1), deep(2)];
        Group::split(all, &mut poles);
        let stand = |&a: &f64| (a.sin_cos(), box_of(&hull, a.sin_cos()));
        Self {
            stand: angles.iter().map(stand).collect(),
            hull_area: geom::area(&hull),
            diameter: diameter.fold(0., f64::max) as f32,
            side: size[0].min(size[1]),
            angles,
            rim: Rim::new(&verts),
            sides: Hull::new(&hull),
            poles,
            core,
            field,
            hull,
        }
    }

    /// Bounding box at a pose: low x, high x, low y, high y.
    fn bounds(&self, p: &Pose) -> Box4 {
        shifted(&box_of(&self.hull, p.rot), p)
    }

    /// Sum of the pole overlaps. `b` lies at `t`, turned. A part of the sum is
    /// enough once it reaches `limit`.
    fn depth(
        &self,
        b: &Self,
        (s, c): (f32, f32),
        t: [f32; 2],
        [half, soft]: [f32; 2],
        limit: f32,
    ) -> f32 {
        let place = |x: f32, y: f32| [c * x - s * y + t[0], s * x + c * y + t[1]];
        let mut sum = [0f32; LANES];
        for q in &b.poles {
            let center = place(q.center[0], q.center[1]);
            let mut moved: Option<[Block; 3]> = None;
            for p in &self.poles {
                let (dx, dy) = (center[0] - p.center[0], center[1] - p.center[1]);
                let reach = p.reach + q.reach + 2. * half + FAR * soft;
                if dx * dx + dy * dy >= reach * reach {
                    continue;
                }
                let [x, y, r] = moved.get_or_insert_with(|| {
                    [
                        std::array::from_fn(|k| c * q.x[k] - s * q.y[k] + t[0]),
                        std::array::from_fn(|k| s * q.x[k] + c * q.y[k] + t[1]),
                        std::array::from_fn(|k| q.r[k] + half),
                    ]
                });
                for u in 0..LANES {
                    if p.r[u] <= 0. {
                        break;
                    }
                    let (ax, ay, ar) = (p.x[u], p.y[u], p.r[u] + half);
                    for k in 0..LANES {
                        let (dx, dy) = (x[k] - ax, y[k] - ay);
                        let d = ar + r[k] - (dx * dx + dy * dy).sqrt();
                        let far = soft * soft / (2. * soft - d);
                        let value = if d >= soft { d } else { far };
                        let least = if ar < r[k] { ar } else { r[k] };
                        sum[k] += if q.r[k] > 0. { value * least } else { 0. };
                    }
                }
            }
            if sum.iter().sum::<f32>() >= limit {
                break;
            }
        }
        sum.iter().sum()
    }

    /// The first sample of this group that is closer than `gap` to this piece.
    #[inline]
    fn breaks(&self, g: &Group, (s, c): (f32, f32), t: [f32; 2], gap: f32) -> Option<usize> {
        let f = &self.field;
        let (s, c) = (s * f.inv, c * f.inv);
        let (ox, oy) = ((t[0] - f.lo[0]) * f.inv, (t[1] - f.lo[1]) * f.inv);
        let (mut u, mut v) = ([0f32; LANES], [0f32; LANES]);
        for k in 0..LANES {
            let (a, b) = (c * g.x[k] - s * g.y[k] + ox, s * g.x[k] + c * g.y[k] + oy);
            let (a, b) = (if a > 0. { a } else { 0. }, if b > 0. { b } else { 0. });
            u[k] = if a < f.hi[0] { a } else { f.hi[0] };
            v[k] = if b < f.hi[1] { b } else { f.hi[1] };
        }
        (0..LANES).find(|&k| f.near(u[k], v[k]) < gap + CELL_MM && f.at(u[k], v[k]) < gap)
    }

    /// The same for all groups. Samples count through all of them. The first one of
    /// a group also stands for a group that lies deep inside.
    fn pierced(&self, rim: &Rim, rot: (f32, f32), t: [f32; 2], gap: f32) -> Option<usize> {
        let f = &self.field;
        let (s, c) = (rot.0 * f.inv, rot.1 * f.inv);
        let (ox, oy) = ((t[0] - f.lo[0]) * f.inv, (t[1] - f.lo[1]) * f.inv);
        // Groups that may be too close, those with a close center apart.
        let mut open = [[0u32; MAX_OPEN]; 2];
        let mut count = [0; 2];
        for (part, [x, y, centers, all]) in rim.outer.iter().enumerate() {
            let (mut u, mut v, mut off) = ([0f32; LANES], [0f32; LANES], [0f32; LANES]);
            for k in 0..LANES {
                (u[k], v[k]) = (c * x[k] - s * y[k] + ox, s * x[k] + c * y[k] + oy);
                // How far a center is off the grid. Below zero on it.
                let far = |x: f32, hi: f32| if -x > x - hi { -x } else { x - hi };
                let (a, b) = (far(u[k], f.hi[0]), far(v[k], f.hi[1]));
                off[k] = (if a > b { a } else { b }) - centers[k] * f.inv;
            }
            for k in (0..LANES).filter(|&k| off[k] < 0.01) {
                let on = u[k] >= 0. && u[k] <= f.hi[0] && v[k] >= 0. && v[k] <= f.hi[1];
                if on && f.near(u[k], v[k]) >= gap + all[k] + SNAP_MM {
                    continue;
                }
                let part = part * LANES + k;
                let [x, y, reach] = &rim.circles[part];
                let (mut u, mut v, mut on) = ([0f32; LANES], [0f32; LANES], [false; LANES]);
                for k in 0..LANES {
                    let (a, b) = (c * x[k] - s * y[k] + ox, s * x[k] + c * y[k] + oy);
                    (u[k], v[k]) = (a, b);
                    on[k] = (a >= 0.) & (a <= f.hi[0]) & (b >= 0.) & (b <= f.hi[1]);
                }
                // Nothing outside the grid is close to the piece.
                for k in (0..LANES).filter(|&k| on[k]) {
                    let d = f.near(u[k], v[k]) - gap;
                    if d < reach[k] + NODE_MM {
                        let at = part * LANES + k;
                        if d < -reach[k] - NODE_MM {
                            return Some(at * LANES);
                        }
                        let far = usize::from(d >= 0.);
                        if count[far] == MAX_OPEN {
                            // Too many to keep, so look at this one now.
                            if let Some(k) = self.breaks(&rim.groups[at], rot, t, gap) {
                                return Some(at * LANES + k);
                            }
                            continue;
                        }
                        open[far][count[far]] = at as u32;
                        count[far] += 1;
                    }
                }
            }
        }
        let open = (0..2).flat_map(|far| open[far][..count[far]].iter().map(|&at| at as usize));
        open.into_iter().find_map(|at| {
            let k = self.breaks(&rim.groups[at], rot, t, gap)?;
            Some(at * LANES + k)
        })
    }

    /// Does `pierced` find a sample if this one was too close a moment ago? A false
    /// answer says nothing about the other groups.
    #[inline]
    fn pierced_by(&self, rim: &Rim, sample: usize, rot: (f32, f32), t: [f32; 2], gap: f32) -> bool {
        let f = &self.field;
        let (s, c) = (rot.0 * f.inv, rot.1 * f.inv);
        let (ox, oy) = ((t[0] - f.lo[0]) * f.inv, (t[1] - f.lo[1]) * f.inv);
        let place = |x: f32, y: f32| (c * x - s * y + ox, s * x + c * y + oy);
        let on = |u: f32, v: f32| u >= 0. && u <= f.hi[0] && v >= 0. && v <= f.hi[1];
        let (g, k) = (&rim.groups[sample / LANES], sample % LANES);
        let (u, v) = place(g.center[0], g.center[1]);
        if !on(u, v) {
            return false;
        }
        let d = f.near(u, v) - gap;
        if d >= g.reach + NODE_MM {
            return false;
        }
        if d < -g.reach - NODE_MM {
            return true;
        }
        let (u, v) = place(g.x[k], g.y[k]);
        on(u, v) && f.at(u, v) < gap
    }
}

/// Box around a turned hull whose center stays at the origin.
fn box_of(hull: &[Point], (sin, cos): (f64, f64)) -> Box4 {
    let mut b = [
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::INFINITY,
        f64::NEG_INFINITY,
    ];
    for v in hull {
        let (x, y) = (v[0] * cos - v[1] * sin, v[0] * sin + v[1] * cos);
        b = [b[0].min(x), b[1].max(x), b[2].min(y), b[3].max(y)];
    }
    b
}

fn shifted(b: &Box4, p: &Pose) -> Box4 {
    [b[0] + p.x, b[1] + p.x, b[2] + p.y, b[3] + p.y]
}

/// The numbers that steer the removal of overlap, for a cell or for an end.
struct Rules {
    patience: usize,
    strikes: usize,
    quit_behind: bool,
    /// Random positions per move, near the piece and anywhere.
    samples: [usize; 2],
    explore: f64,
    step: f64,
    spread: f64,
    raise: f64,
    decay: f64,
    keep: usize,
    fine: [f64; 2],
    quick: bool,
}

impl Rules {
    fn new(opts: &PeriodOptions, cell: bool) -> Self {
        let plain = PeriodOptions::default();
        // The numbers for how long to work on one layout, and all others.
        let long = if cell || opts.quick_ends {
            opts
        } else {
            &plain
        };
        let o = if cell { opts } else { &plain };
        Self {
            patience: long.patience,
            strikes: long.strikes,
            quit_behind: long.quit_behind,
            samples: [NEAR, ANYWHERE].map(|n| (n as f64 * long.samples).round() as usize),
            explore: o.explore,
            step: o.step,
            spread: o.spread,
            raise: o.raise,
            decay: o.decay,
            keep: o.keep,
            fine: FINE.map(|v| v * o.coarse),
            quick: opts.quick_moves,
        }
    }
}

/// Weighted overlap removal for a repeating cell or for one end of the sheet.
struct Pack<'a> {
    forms: &'a [Form],
    shapes: &'a [Shape],
    gap: f64,
    /// Clearance that the real edges must keep, and what single pairs keep on
    /// top of `gap` because the field misjudged them.
    need: f64,
    extra: Vec<f64>,
    height: f64,
    /// The period of a cell, or the room that a loose end may use.
    length: f64,
    /// Every piece also stands half-turned, and all of it repeats.
    cell: bool,
    /// Pieces from here on are frozen.
    free: usize,
    kind: Vec<usize>,
    pose: Vec<Pose>,
    bounds: Vec<Box4>,
    /// The half-turned copy of every piece and its box.
    twin: Vec<(Pose, Box4)>,
    /// The same boxes by side in blocks: those of all pieces, then those of all
    /// copies. Boxes that fill the last block are close to nothing.
    sides: Vec<[Block; 4]>,
    /// Most that any pair keeps on top of `gap`.
    most_extra: f64,
    /// What stands close to the piece that `cost` looks at, and what does so during
    /// one descent.
    near: Vec<Near>,
    ring: Ring,
    /// Per piece, and then per copy: how much it added when a cost was last summed
    /// up, and in which descent. The number of this descent, or zero outside of one.
    last: Vec<(u32, f64)>,
    descent: u32,
    descents: u32,
    /// Farthest that the next step of the descent moves an edge of the box.
    stride: f64,
    /// Per pair of pieces, and then of a piece and a copy: a sample of the outline
    /// that was too close when the two last met.
    seen: Vec<Seen>,
    /// The turn that `cost` saw last, of which type, and the box around it.
    stood: (usize, (f64, f64), Box4),
    /// Overlap, its weight and the size factor per pair.
    clash: Vec<f64>,
    weight: Vec<f64>,
    scale: Vec<f64>,
    /// The same for the edge of the sheet.
    out: Vec<f64>,
    out_weight: Vec<f64>,
    /// The largest pieces, which may trade places.
    big: Vec<usize>,
    rng: Rng,
    /// Least overlap that the last separation reached, and its poses.
    best: (f64, Vec<Pose>),
    opts: &'a PeriodOptions,
    rules: Rules,
    /// No shorter than this, and the growth after a start that did not get clean.
    floor: f64,
    grow: f64,
    /// A separation may quit while its least overlap is above this.
    quit_above: f64,
    work: Work,
    origin: Origin,
}

/// What a search for a cell began with.
#[derive(Clone, Copy, Debug, Default, PartialEq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Begun {
    #[default]
    Random,
    Large,
    Tile,
}

/// Where a cell comes from. It goes along when the threads trade their layouts, and
/// has no say in the search.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Origin {
    pub begun: Begun,
    /// Has it been the second cell of a team?
    pub second: bool,
}

/// What the search for a cell did, over all threads.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Work {
    /// Clean cells that were shorter than the one before.
    pub shortened: usize,
    pub swaps: usize,
    /// Swaps that refilled a hole instead.
    pub rebuilds: usize,
    /// Separations that quit early.
    pub quits: usize,
    /// Did half of the threads change to the second cell?
    pub second_cell: bool,
    /// Threads that started from a tile.
    pub tile_starts: usize,
    /// Seconds until the last thread was done with the large pieces alone, and how
    /// many did not get them clean in time and had to start at random.
    pub large_s: f64,
    pub late_starts: usize,
    /// Share of the time for the cells that went into finding empty columns and
    /// into rebuilding.
    pub sparse: f64,
    pub rebuild: f64,
}

impl Work {
    fn add(&mut self, other: &Self) {
        self.shortened += other.shortened;
        self.swaps += other.swaps;
        self.rebuilds += other.rebuilds;
        self.quits += other.quits;
        self.second_cell |= other.second_cell;
        self.tile_starts += other.tile_starts;
        self.large_s = self.large_s.max(other.large_s);
        self.late_starts += other.late_starts;
        self.sparse += other.sparse;
        self.rebuild += other.rebuild;
    }
}

fn moved(p: &Pose, dx: f64, dy: f64) -> Pose {
    Pose {
        x: p.x + dx,
        y: p.y + dy,
        ..*p
    }
}

/// Low x, high x, low y, high y.
type Box4 = [f64; 4];

/// One repeat of a piece, or of a copy, close to the piece that gets a new place.
#[derive(Clone, Copy)]
struct Near {
    /// Number of the piece, plus the count of pieces for a copy.
    at: usize,
    /// How far it is shifted, and its box there. The piece that gets the new place
    /// and its copy move along, so for them the box is of no use.
    x: f64,
    b: Box4,
    gap: f64,
    /// What an overlap counts, that overlap, and a guess of the product.
    factor: f64,
    value: f64,
    guess: f64,
}

/// For a short list that is mostly in order.
fn largest_first(near: &mut [Near]) {
    for k in 1..near.len() {
        let mut at = k;
        while at > 0 && near[at].guess > near[at - 1].guess {
            near.swap(at, at - 1);
            at -= 1;
        }
    }
}

/// The places around one descent.
struct Ring {
    descent: u32,
    /// `near` holds all that comes close to a box within this one.
    area: Box4,
    near: Vec<Near>,
}

/// What told two pieces apart, or not, when they last met. It mostly does so again
/// after a small step, and saves the look at all of both outlines.
#[derive(Clone, Copy)]
struct Seen {
    /// A sample of an outline that was too close to the other piece.
    sample: u32,
    /// An edge of a hull with the other piece beyond it, and in which descent it was
    /// looked for.
    edge: u32,
    descent: u32,
}

const UNSEEN: u32 = u32::MAX;
/// Of the first piece, not of the second one as without this mark. For edges it is
/// the other way round.
const TURNED: u32 = 1 << 31;

impl Default for Seen {
    fn default() -> Self {
        Self {
            sample: UNSEEN,
            edge: UNSEEN,
            descent: 0,
        }
    }
}

fn flipped(b: &Box4, height: f64) -> Box4 {
    [-b[1], -b[0], height - b[3], height - b[2]]
}

/// The same place in the copy of the cell turned about the middle of x = 0.
fn turned(p: &Pose, height: f64) -> Pose {
    Pose {
        x: -p.x,
        y: height - p.y,
        a: p.a + PI,
        rot: (-p.rot.0, -p.rot.1),
    }
}

impl<'a> Pack<'a> {
    #[allow(clippy::too_many_arguments)]
    fn new(
        search: &Search<'a>,
        placed: Vec<(usize, Pose)>,
        free: usize,
        cell: bool,
        length: f64,
        seed: u64,
    ) -> Self {
        let (n, forms) = (placed.len(), search.forms);
        let (kind, pose): (Vec<_>, Vec<_>) = placed.into_iter().unzip();
        let size = |i: usize| forms[kind[i]].hull_area;
        let scale = (0..n * n)
            .map(|k| (size(k / n) * size(k % n)).powf(0.25))
            .collect();
        let mut order: Vec<_> = (0..free).collect();
        order.sort_by(|&a, &b| size(b).total_cmp(&size(a)));
        let total: f64 = order.iter().map(|&i| size(i)).sum();
        let mut sum = 0.;
        let count = order.iter().take_while(|&&i| {
            let short = sum <= 0.75 * total;
            sum += size(i);
            short
        });
        let big = order[..count.count()].to_vec();
        let mut pack = Self {
            forms,
            shapes: search.shapes,
            gap: search.opts.gap_mm,
            need: search.inst.gap + SAFE_MM,
            extra: vec![0.; n * n],
            height: search.inst.w,
            length,
            cell,
            free,
            bounds: vec![[0.; 4]; n],
            twin: vec![(Pose::new(0., 0., 0.), [0.; 4]); n],
            sides: vec![[[f32::NAN; LANES]; 4]; 2 * n.div_ceil(LANES)],
            most_extra: 0.,
            near: Vec::new(),
            ring: Ring {
                descent: 0,
                area: [0.; 4],
                near: Vec::new(),
            },
            last: vec![(0, 0.); 2 * n],
            descent: 0,
            descents: 0,
            stride: 0.,
            seen: vec![Seen::default(); 2 * n * n],
            stood: (usize::MAX, (0., 0.), [0.; 4]),
            clash: vec![0.; n * n],
            weight: vec![1.; n * n],
            scale,
            out: vec![0.; n],
            out_weight: vec![1.; n],
            big,
            rng: Rng::new(seed),
            best: (f64::INFINITY, Vec::new()),
            opts: search.opts,
            rules: Rules::new(search.opts, cell),
            floor: 0.,
            grow: GROW[0],
            quit_above: f64::INFINITY,
            work: Work::default(),
            origin: Origin::default(),
            kind,
            pose,
        };
        (0..n).for_each(|i| pack.settle(i));
        pack
    }

    fn form(&self, i: usize) -> &'a Form {
        &self.forms[self.kind[i]]
    }

    /// Note the box of a piece, and bring a cell piece back into the cell.
    fn settle(&mut self, i: usize) {
        if self.cell {
            self.pose[i].x = self.pose[i].x.rem_euclid(self.length);
        }
        self.bounds[i] = self.form(i).bounds(&self.pose[i]);
        self.twin[i] = (
            turned(&self.pose[i], self.height),
            flipped(&self.bounds[i], self.height),
        );
        let half = self.sides.len() / 2;
        let (block, k) = (i / LANES, i % LANES);
        for d in 0..4 {
            self.sides[block][d][k] = self.bounds[i][d] as f32;
            self.sides[half + block][d][k] = self.twin[i].1[d] as f32;
        }
    }

    /// Zero if both pieces keep the gap, else the root of the overlap measure. Any
    /// value from `enough` on only means "at least that". `seen` is a sample
    /// to begin with, and gets the one that is too close now.
    #[inline]
    fn touch(
        &self,
        (a, p): (&Form, &Pose),
        (b, q): (&Form, &Pose),
        gap: f64,
        enough: f64,
        seen: &mut Seen,
    ) -> f64 {
        let (dx, dy) = (q.x - p.x, q.y - p.y);
        let ((ps, pc), (qs, qc)) = (p.rot, q.rot);
        let rot = ((pc * qs - ps * qc) as f32, (pc * qc + ps * qs) as f32);
        let t = [(pc * dx + ps * dy) as f32, (pc * dy - ps * dx) as f32];
        let gap = gap as f32;
        let back = [(-qc * dx - qs * dy) as f32, (qs * dx - qc * dy) as f32];
        let turn = (-rot.0, rot.1);
        let split = |at: u32| ((at & !TURNED) as usize, at & TURNED != 0);
        let known = seen.sample != UNSEEN
            && match split(seen.sample) {
                (at, false) => a.pierced_by(&b.rim, at, rot, t, gap),
                (at, true) => b.pierced_by(&a.rim, at, turn, back, gap),
            };
        if !known {
            if seen.edge != UNSEEN {
                let far = match split(seen.edge) {
                    (at, false) => a.sides.beyond(at, &b.sides, rot, t),
                    (at, true) => b.sides.beyond(at, &a.sides, turn, back),
                };
                if far >= gap + HULL_MM {
                    return 0.;
                }
            }
            let first = a.pierced(&b.rim, rot, t, gap).map(|at| at as u32);
            let other = || b.pierced(&a.rim, turn, back, gap);
            match first.or_else(|| other().map(|at| at as u32 | TURNED)) {
                Some(at) => seen.sample = at,
                None => {
                    // Next time a line between the two may be enough.
                    if self.descent > 0 && seen.descent != self.descent {
                        seen.descent = self.descent;
                        let (d, at) = a.sides.widest(&b.sides, rot, t);
                        let (e, back) = b.sides.widest(&a.sides, turn, back);
                        seen.edge = match d >= e {
                            true => at as u32,
                            false => back as u32 | TURNED,
                        };
                    }
                    return 0.;
                }
            }
        }
        let soft = SOFT * a.diameter.max(b.diameter);
        // The root of a sum from here on is at least `enough`.
        let limit = match enough.is_finite() {
            true => (enough * enough / PI * 1.0001) as f32,
            false => f32::INFINITY,
        };
        let sum = a.depth(b, rot, t, [0.5 * gap, soft], limit);
        f64::from(std::f32::consts::PI * sum + soft * soft).sqrt()
    }

    fn meet(&self, i: usize, p: &Pose, j: usize, q: &Pose, gap: f64) -> f64 {
        let (a, b) = ((self.form(i), p), (self.form(j), q));
        self.touch(a, b, gap, f64::INFINITY, &mut Seen::default())
    }

    /// Overlap of piece `i` at `p`, with box `a`, and every repeat of piece `j`,
    /// which stands at `q` with box `b`.
    fn repeats(&self, i: usize, (p, a): (&Pose, &Box4), j: usize, (q, b): (&Pose, &Box4)) -> f64 {
        let gap = self.gap + self.extra[i * self.kind.len() + j];
        if b[2] >= a[3] + gap || b[3] <= a[2] - gap {
            return 0.;
        }
        if !self.cell {
            return match b[0] >= a[1] + gap || b[1] <= a[0] - gap {
                true => 0.,
                false => self.meet(i, p, j, q, gap),
            };
        }
        let mut k = ((a[0] - gap - b[1]) / self.length).ceil();
        let last = (a[1] + gap - b[0]) / self.length;
        let mut sum = 0.;
        while k <= last {
            // A piece does not touch itself.
            if i != j || k != 0. || !std::ptr::eq(p, q) {
                let at = moved(q, k * self.length, 0.);
                sum += self.meet(i, p, j, &at, gap);
            }
            k += 1.;
        }
        sum
    }

    /// Overlap of piece `i` at `p`, with box `a`, and piece `j` where it stands.
    fn pair(&self, i: usize, p: &Pose, a: &Box4, j: usize) -> f64 {
        if i != j {
            let (q, b) = (&self.pose[j], &self.bounds[j]);
            let sum = self.repeats(i, (p, a), j, (q, b));
            return match self.cell {
                true => sum + self.repeats(i, (p, a), j, (&self.twin[j].0, &self.twin[j].1)),
                false => sum,
            };
        }
        if !self.cell {
            return 0.;
        }
        let (twin, b) = (turned(p, self.height), flipped(a, self.height));
        0.5 * self.repeats(i, (p, a), i, (p, a)) + self.repeats(i, (p, a), i, (&twin, &b))
    }

    /// Penalty for leaving the sheet.
    fn outside(&self, i: usize, b: &[f64; 4]) -> f64 {
        let (lo, hi) = match self.cell {
            true => (b[0], b[1]),
            false => (0., self.length),
        };
        // The strict check allows 1e-9 after rounding to ten decimals.
        const EPS: f64 = 5e-10;
        if b[0] >= lo - EPS && b[1] <= hi + EPS && b[2] >= -EPS && b[3] <= self.height + EPS {
            return 0.;
        }
        let area = (b[1] - b[0]) * (b[3] - b[2]);
        let (x, y) = (
            b[1].min(hi) - b[0].max(lo),
            b[3].min(self.height) - b[2].max(0.),
        );
        let lost = if x > 0. && y > 0. {
            area - x * y + 1e-4 * area
        } else {
            let far = [b[0] + b[1] - lo - hi, b[2] + b[3] - self.height];
            area + 0.5 * far[0].hypot(far[1])
        };
        2. * (lost * self.form(i).hull_area).sqrt()
    }

    /// At least this much overlap, from the deepest poles alone. Zero if these leave
    /// room for a doubt that the outlines touch at all.
    fn at_least(&self, (a, p): (&Form, &Pose), (b, q): (&Form, &Pose), gap: f64) -> f64 {
        let (dx, dy) = (q.x - p.x, q.y - p.y);
        let ((ps, pc), (qs, qc)) = (p.rot, q.rot);
        let (s, c) = ((pc * qs - ps * qc) as f32, (pc * qc + ps * qs) as f32);
        let t = [(pc * dx + ps * dy) as f32, (pc * dy - ps * dx) as f32];
        let ([ax, ay, ar], [bx, by, br]) = (&a.core, &b.core);
        let (gap, soft) = (gap as f32, SOFT * a.diameter.max(b.diameter));
        let (mut sum, mut most) = ([0f32; LANES], [0f32; LANES]);
        for u in 0..CORE {
            let (x, y) = (c * bx[u] - s * by[u] + t[0], s * bx[u] + c * by[u] + t[1]);
            let r = br[u] + 0.5 * gap;
            for k in 0..LANES {
                let (dx, dy) = (ax[k] - x, ay[k] - y);
                let own = ar[k] + 0.5 * gap;
                let d = own + r - (dx * dx + dy * dy).sqrt();
                let least = if own < r { own } else { r };
                let on = (d >= soft) & (ar[k] > 0.) & (br[u] > 0.);
                sum[k] += if on { d * least } else { 0. };
                most[k] = if on & (d > most[k]) { d } else { most[k] };
            }
        }
        if most.iter().all(|&d| d < gap + SURE_MM) {
            return 0.;
        }
        f64::from(std::f32::consts::PI * 0.999 * sum.iter().sum::<f32>()).sqrt()
    }

    /// Weighted overlap of piece `i` at `p`. Stops once it reaches `limit`: any
    /// value from there on only means "at least that". Below it the sum has the
    /// order of the pieces, so its last digit does not depend on where the search
    /// for a reason to stop began.
    fn cost(&mut self, i: usize, p: &Pose, limit: f64) -> f64 {
        if (self.stood.0, self.stood.1) != (self.kind[i], p.rot) {
            self.stood = (self.kind[i], p.rot, box_of(&self.form(i).hull, p.rot));
        }
        let b = shifted(&self.stood.2, p);
        let first = self.out_weight[i] * self.outside(i, &b);
        if first >= limit {
            return first;
        }
        if self.descent == 0 {
            let mut near = std::mem::take(&mut self.near);
            near.clear();
            self.look_around(i, &b, &mut near);
            let sum = self.add_up(i, (p, &b), first, limit, &mut near);
            self.near = near;
            return sum;
        }
        let mut ring = std::mem::take(&mut self.ring.near);
        let [x0, x1, y0, y1] = self.ring.area;
        if self.ring.descent != self.descent || b[0] < x0 || b[1] > x1 || b[2] < y0 || b[3] > y1 {
            let m = 1.5 * self.stride;
            self.ring.descent = self.descent;
            self.ring.area = [b[0] - m, b[1] + m, b[2] - m, b[3] + m];
            ring.clear();
            self.look_around(i, &self.ring.area, &mut ring);
            largest_first(&mut ring);
        }
        let sum = self.add_up(i, (p, &b), first, limit, &mut ring);
        self.ring.near = ring;
        sum
    }

    /// Everything whose box comes close to box `a` of piece `i`: the pieces in
    /// their order, then the copies in the same order.
    fn look_around(&self, i: usize, a: &Box4, near: &mut Vec<Near>) {
        let n = self.kind.len();
        let row = i * n;
        let extra = &self.extra[row..][..n];
        let weight = &self.weight[row..][..n];
        let scale = &self.scale[row..][..n];
        // A quick look at eight boxes at once, with some room for its rounding. The
        // exact test of the few that remain comes after it.
        const ROOM: f32 = 1e-3;
        let gap = (self.gap + self.most_extra) as f32 + 0.01;
        let [x0, x1, y0, y1] = a.map(|v| v as f32);
        let (x0, x1, y0, y1) = (x0 - gap, x1 + gap, y0 - gap, y1 + gap);
        let per = 1. / self.length as f32;
        let half = self.sides.len() / 2;
        for copy in 0..if self.cell { 2 } else { 1 } {
            for (part, side) in self.sides[copy * half..][..half].iter().enumerate() {
                let mut hit = [0u8; LANES];
                for k in 0..LANES {
                    let up = (side[2][k] < y1) & (side[3][k] > y0);
                    let along = if self.cell {
                        // The numbers of the first and the last repeat that is close.
                        let first = ((x0 - side[1][k]) * per - ROOM).ceil();
                        first <= (x1 - side[0][k]) * per + ROOM
                    } else {
                        (side[0][k] < x1) & (side[1][k] > x0)
                    };
                    hit[k] = u8::from(up & along);
                }
                let mut bits = u64::from_le_bytes(hit);
                if self.cell && i / LANES == part {
                    // The new place of the piece itself is not among these boxes.
                    bits |= 1 << (8 * (i % LANES));
                }
                while bits != 0 {
                    let j = part * LANES + bits.trailing_zeros() as usize / 8;
                    bits &= bits - 1;
                    if weight[j] == 0. || j == i && !self.cell {
                        continue;
                    }
                    let flip;
                    let b = match (j == i, copy == 0) {
                        (false, true) => &self.bounds[j],
                        (false, false) => &self.twin[j].1,
                        (true, true) => a,
                        (true, false) => {
                            flip = flipped(a, self.height);
                            &flip
                        }
                    };
                    let (at, own) = (copy * n + j, j == i && copy == 0);
                    let (gap, factor) = (self.gap + extra[j], weight[j] * scale[j]);
                    self.repeats_near((a, b), at, own, gap, factor, near);
                }
            }
        }
    }

    /// The repeats of box `b` that come close to box `a`, without the first one if
    /// that is the piece itself.
    #[inline]
    fn repeats_near(
        &self,
        (a, b): (&Box4, &Box4),
        at: usize,
        own: bool,
        gap: f64,
        factor: f64,
        near: &mut Vec<Near>,
    ) {
        if b[2] >= a[3] + gap || b[3] <= a[2] - gap {
            return;
        }
        let up = a[3].min(b[3]) - a[2].max(b[2]) + gap;
        let mut push = |x: f64| {
            let wide = a[1].min(b[1] + x) - a[0].max(b[0] + x) + gap;
            // Two boxes hold about this much more than what lies in them overlaps.
            let guess = 0.3 * factor * (wide * up).max(0.).sqrt();
            let guess = match self.last[at] {
                (descent, value) if descent == self.descent && descent > 0 => value,
                _ => guess,
            };
            near.push(Near {
                at,
                x,
                b: [b[0] + x, b[1] + x, b[2], b[3]],
                gap,
                factor: if own { 0.5 * factor } else { factor },
                value: 0.,
                guess,
            });
        };
        if !self.cell {
            if !(b[0] >= a[1] + gap || b[1] <= a[0] - gap) {
                push(0.);
            }
            return;
        }
        let mut k = ((a[0] - gap - b[1]) / self.length).ceil();
        let last = (a[1] + gap - b[0]) / self.length;
        while k <= last {
            if !own || k != 0. {
                push(k * self.length);
            }
            k += 1.;
        }
    }

    /// The cost from what stands close. The largest parts come first, as most
    /// places are worse than the best one so far and need no more than that.
    fn add_up(
        &mut self,
        i: usize,
        (p, a): (&Pose, &Box4),
        first: f64,
        limit: f64,
        near: &mut [Near],
    ) -> f64 {
        let n = self.kind.len();
        let bar = limit * ABOVE;
        let mut sum = first;
        let form = self.form(i);
        for done in 0..near.len() {
            // The list of a descent is in order, and most others need only a few.
            if self.descent == 0 {
                let mut next = done;
                for k in done + 1..near.len() {
                    if near[k].guess > near[next].guess {
                        next = k;
                    }
                }
                near.swap(done, next);
            }
            let x = &mut near[done];
            x.value = 0.;
            let j = x.at % n;
            let (q, b) = if j != i {
                let q = if x.at < n {
                    &self.pose[j]
                } else {
                    &self.twin[j].0
                };
                (moved(q, x.x, 0.), x.b)
            } else {
                let (q, b) = match x.at < n {
                    true => (*p, *a),
                    false => (turned(p, self.height), flipped(a, self.height)),
                };
                (moved(&q, x.x, 0.), [b[0] + x.x, b[1] + x.x, b[2], b[3]])
            };
            let gap = x.gap;
            if b[0] >= a[1] + gap || b[1] <= a[0] - gap || b[2] >= a[3] + gap || b[3] <= a[2] - gap
            {
                continue;
            }
            let enough = (bar - sum) / x.factor;
            // A random place mostly overlaps so much that a glance tells.
            if self.descent == 0
                && enough.is_finite()
                && self.at_least((form, p), (self.form(j), &q), gap) >= enough
            {
                return limit.max(sum + enough * x.factor);
            }
            let seen = 2 * n * i + x.at;
            let mut known = self.seen[seen];
            let value = self.touch((form, p), (self.form(j), &q), gap, enough, &mut known);
            self.seen[seen] = known;
            if value >= enough {
                return limit.max(sum + value * x.factor);
            }
            x.value = value;
            sum += value * x.factor;
        }
        for x in near.iter_mut() {
            x.guess = x.value * x.factor;
            if self.descent > 0 {
                self.last[x.at] = (self.descent, x.guess);
            }
        }
        if self.descent > 0 {
            largest_first(near);
        }
        // Once more in the order of the pieces, so that equal places get equal sums.
        let mut parts = [(0, 0., 0.); 16];
        let mut count = 0;
        let mut all = Vec::new();
        for x in near.iter().filter(|x| x.value > 0.) {
            if count < parts.len() {
                parts[count] = (x.at, x.x, x.value);
                count += 1;
            } else {
                all.push((x.at, x.x, x.value));
            }
        }
        let parts = if all.is_empty() {
            &mut parts[..count]
        } else {
            all.extend(parts);
            &mut all[..]
        };
        parts.sort_unstable_by(|a, b| {
            ((a.0 % n, a.0).cmp(&(b.0 % n, b.0))).then(a.1.total_cmp(&b.1))
        });
        let mut sum = first;
        for all in parts.chunk_by(|a, b| a.0 % n == b.0 % n) {
            let part = |copy: bool| {
                let own = all.iter().filter(|x| (x.0 >= n) == copy);
                own.fold(0., |sum, x| sum + x.2)
            };
            let j = all[0].0 % n;
            let v = if j == i {
                0.5 * part(false)
            } else {
                part(false)
            } + part(true);
            sum += v * self.weight[i * n + j] * self.scale[i * n + j];
        }
        sum
    }

    /// Measure piece `i` against all others where it stands.
    fn measure(&mut self, i: usize) {
        let n = self.kind.len();
        self.out[i] = self.outside(i, &self.bounds[i]);
        for j in 0..n {
            let skip = j == i && !self.cell || i >= self.free && j >= self.free;
            let v = match skip {
                true => 0.,
                false => self.pair(i, &self.pose[i], &self.bounds[i], j) * self.scale[i * n + j],
            };
            self.clash[i * n + j] = v;
            self.clash[j * n + i] = v;
        }
    }

    fn measure_all(&mut self) -> f64 {
        for i in 0..self.kind.len() {
            self.settle(i);
        }
        for i in 0..self.free {
            self.measure(i);
        }
        self.total()
    }

    fn total(&self) -> f64 {
        let n = self.kind.len();
        (0..self.free)
            .map(|i| self.out[i] + self.clash[i * n + i..(i + 1) * n].iter().sum::<f64>())
            .sum()
    }

    fn collides(&self, i: usize) -> bool {
        let n = self.kind.len();
        self.out[i] > 0. || self.clash[i * n..][..n].iter().any(|&v| v > 0.)
    }

    /// Put every loose piece at a random place.
    fn scatter(&mut self) {
        for i in 0..self.free {
            if let Some(p) = (0..50).find_map(|_| self.sample(i, None)) {
                self.pose[i] = p;
            }
        }
    }

    /// A random allowed angle at a random place in a box, or None if it cannot
    /// fit the height there.
    fn sample(&mut self, i: usize, near: Option<[f64; 4]>) -> Option<Pose> {
        let form = self.form(i);
        let k = self.rng.below(form.angles.len());
        let (rot, b) = form.stand[k];
        let a = form.angles[k];
        let mut p = Pose {
            x: 0.,
            y: 0.,
            a,
            rot,
        };
        let [x0, x1, y0, y1] = near.unwrap_or([
            f64::NEG_INFINITY,
            f64::INFINITY,
            f64::NEG_INFINITY,
            f64::INFINITY,
        ]);
        let (mut lo, mut hi) = match self.cell {
            true => (0., self.length),
            false => (-b[0], self.length - b[1]),
        };
        if near.is_some() {
            (lo, hi) = match self.cell {
                true => (x0, x1),
                false => (lo.max(x0), hi.min(x1)),
            };
        }
        let (low, high) = ((-b[2]).max(y0), (self.height - b[3]).min(y1));
        if lo > hi || low > high {
            return None;
        }
        p.x = lo + self.rng.unit() * (hi - lo);
        p.y = low + self.rng.unit() * (high - low);
        self.stood = (self.kind[i], rot, b);
        Some(p)
    }

    /// Coordinate descent with steps that grow on success and halve on failure. It
    /// gives up early if it is far behind `beat`.
    fn descend(
        &mut self,
        i: usize,
        p: &mut Pose,
        mut value: f64,
        step: [f64; 2],
        turn: [f64; 2],
        beat: f64,
    ) -> f64 {
        let (mut sx, mut sy, mut sa) = (step[0], step[0], turn[0]);
        let mut way = self.rng.below(6);
        // What the last place touched tells what the next one will touch.
        self.descents += 1;
        self.descent = self.descents;
        let far = 0.5 * f64::from(self.form(i).diameter);
        let quick = self.rules.quick;
        // Which of two opposite steps helped last, per way.
        let mut second = [false; 5];
        let mut steps = 0;
        while value > 0. && (sx >= step[1] || sy >= step[1] || sa >= turn[1]) {
            if value > BEHIND[(steps / 4).min(BEHIND.len() - 1)] * beat {
                break;
            }
            steps += 1;
            let (a, b) = match way {
                0 => (moved(p, sx, 0.), moved(p, -sx, 0.)),
                1 => (moved(p, 0., sy), moved(p, 0., -sy)),
                2 => (moved(p, sx, sy), moved(p, -sx, -sy)),
                3 => (moved(p, -sx, sy), moved(p, sx, -sy)),
                _ => (Pose::new(p.x, p.y, p.a + sa), Pose::new(p.x, p.y, p.a - sa)),
            };
            self.stride = sx.max(sy) + far * sa;
            let second = &mut second[way.min(4)];
            let (a, b) = if *second { (b, a) } else { (a, b) };
            let va = self.cost(i, &a, value);
            let vb = match quick && va < value {
                true => f64::INFINITY,
                false => self.cost(i, &b, value.min(va)),
            };
            let better = va.min(vb) < value;
            *second ^= quick && better && vb < va;
            if better {
                (*p, value) = if va <= vb { (a, va) } else { (b, vb) };
            }
            let factor: f64 = if better { 1.1 } else { 0.5 };
            match way {
                0 => sx *= factor,
                1 => sy *= factor,
                2 | 3 => (sx, sy) = (sx * factor.sqrt(), sy * factor.sqrt()),
                _ => sa *= factor,
            }
            if !better {
                way = self.rng.below(6);
            }
        }
        self.descent = 0;
        value
    }

    /// Move piece `i` to the best place found. False if none is better.
    fn relocate(&mut self, i: usize) -> bool {
        let old = self.cost(i, &{ self.pose[i] }, f64::INFINITY);
        if old <= 0. {
            return false;
        }
        let found = self.seek(i, Some(self.bounds[i]), Some(old));
        let Some((_, p)) = found.filter(|x| x.0 < old) else {
            return false;
        };
        self.pose[i] = p;
        self.settle(i);
        self.measure(i);
        true
    }

    /// The best place found for piece `i`: near a box, anywhere, and where it
    /// stands if that place costs `old`.
    fn seek(&mut self, i: usize, here: Option<Box4>, old: Option<f64>) -> Option<(f64, Pose)> {
        let side = self.form(i).side;
        let mut kept = Kept {
            found: Vec::with_capacity(KEEP + 1),
            near: 0.05 * side,
            period: self.cell.then_some(self.length),
            most: self.rules.keep,
        };
        if let Some(old) = old {
            kept.add(old, self.pose[i]);
        }
        let ([close, anywhere], [coarse, fine]) = (self.rules.samples, self.rules.fine);
        for near in std::iter::repeat_n(here, close).chain(std::iter::repeat_n(None, anywhere)) {
            if let Some(p) = self.sample(i, near) {
                let v = self.cost(i, &p, kept.limit());
                kept.add(v, p);
            }
        }
        let mut beat = f64::INFINITY;
        for (v, mut p) in kept.found.clone() {
            // Where the piece stands it has mostly settled before.
            let first = match self.rules.quick && old == Some(v) {
                true => CLOSE,
                false => 1.,
            };
            let step = [0.25 * first * side, coarse * side];
            let turn = [0.0873 * first, 0.8725 * coarse];
            let v = self.descend(i, &mut p, v, step, turn, beat);
            if self.rules.quick {
                beat = beat.min(v);
            }
            kept.add(v, p);
        }
        let &(v, mut p) = kept.found.first()?;
        let v = self.descend(
            i,
            &mut p,
            v,
            [0.005 * side, fine * side],
            [0.00873, 0.873 * fine],
            f64::INFINITY,
        );
        Some((v, p))
    }

    /// Put pieces down where they overlap least, the largest first. Each one sees
    /// the pieces that already stand, and none that still waits. The weights are
    /// of no use after that until the next separation sets them.
    fn put_down(&mut self, mut waiting: Vec<usize>, near: bool) {
        let n = self.kind.len();
        let area = |i: usize| self.shapes[self.kind[i]].area;
        waiting.sort_by(|&a, &b| area(b).total_cmp(&area(a)));
        for (k, &i) in waiting.iter().enumerate() {
            self.out_weight[i] = 1.;
            self.weight[i * n..][..n].fill(1.);
            for &j in &waiting[k + 1..] {
                self.weight[i * n + j] = 0.;
            }
            if let Some((_, p)) = self.seek(i, near.then_some(self.bounds[i]), None) {
                self.pose[i] = p;
                self.settle(i);
            }
        }
    }

    fn reweigh(&mut self) {
        let n = self.kind.len();
        let most = self.out[..self.free]
            .iter()
            .chain(&self.clash[..self.free * n]);
        let most = most.fold(0., |a: f64, &b| a.max(b));
        if most <= 0. {
            return;
        }
        let (raise, decay) = (self.rules.raise, self.rules.decay);
        let next = |w: f64, v: f64| {
            let factor = match v > 0. {
                true => GROWTH + raise * v / most,
                false => decay,
            };
            (w * factor).max(1.)
        };
        for i in 0..self.free {
            self.out_weight[i] = next(self.out_weight[i], self.out[i]);
            for j in i..n {
                let w = next(self.weight[i * n + j], self.clash[i * n + j]);
                self.weight[i * n + j] = w;
                self.weight[j * n + i] = w;
            }
        }
    }

    /// Remove all overlap. On failure `best` holds the best attempt.
    fn separate(
        &mut self,
        patience: usize,
        strikes: usize,
        clock: &Clock,
        team: Option<&Member>,
    ) -> bool {
        self.weight.fill(1.);
        self.out_weight.fill(1.);
        let mut sum = self.measure_all();
        self.best = (sum, self.pose.clone());
        if sum <= 0. {
            return true;
        }
        let mut struck = 0;
        // All rounds, and those since the least overlap last got smaller.
        let (mut rounds, mut stale) = (0, 0);
        let mut order = Vec::new();
        while struck < strikes {
            let (start, mut idle) = (sum, 0);
            while idle < patience {
                if clock.out() || team.is_some_and(|t| t.beats(self.length)) {
                    return false;
                }
                order.clear();
                order.extend((0..self.free).filter(|&i| self.collides(i)));
                for k in (1..order.len()).rev() {
                    order.swap(k, self.rng.below(k + 1));
                }
                for &i in &order {
                    if self.collides(i) {
                        self.relocate(i);
                    }
                }
                sum = self.total();
                if sum <= 0. {
                    sum = self.measure_all();
                    if sum <= 0. {
                        return true;
                    }
                }
                if sum < self.best.0 {
                    if sum < 0.98 * self.best.0 {
                        idle = 0;
                    }
                    self.best = (sum, self.pose.clone());
                    stale = 0;
                } else {
                    idle += 1;
                    stale += 1;
                }
                rounds += 1;
                if rounds >= QUIT_ROUNDS && stale >= QUIT_IDLE && self.best.0 > self.quit_above {
                    self.work.quits += 1;
                    return false;
                }
                self.reweigh();
            }
            struck = if self.best.0 >= 0.98 * start {
                struck + 1
            } else {
                0
            };
            self.pose.clone_from(&self.best.1);
            sum = self.measure_all();
        }
        false
    }

    /// Remove all overlap, first by the field and then by the real edges.
    fn clean(
        &mut self,
        patience: usize,
        strikes: usize,
        clock: &Clock,
        team: Option<&Member>,
    ) -> bool {
        self.extra.fill(0.);
        self.most_extra = 0.;
        for _ in 0..REPAIRS {
            if !self.separate(patience, strikes, clock, team) {
                return false;
            }
            if self.keeps_gap() {
                return true;
            }
        }
        false
    }

    /// The field is an estimate, so look at the real edges and ask more of every
    /// pair that came too close. True if there was none.
    fn keeps_gap(&mut self) -> bool {
        let n = self.kind.len();
        let outline = |i: usize, p: &Pose| Outline::new(&self.shapes[self.kind[i]], p);
        let own: Vec<_> = (0..self.free).map(|i| outline(i, &self.pose[i])).collect();
        let mut close = Vec::new();
        for (i, a) in own.iter().enumerate() {
            for j in i..n {
                let near: Vec<_> = self.around(i, j).iter().map(|q| outline(j, q)).collect();
                let apart = |gap: f64| near.iter().all(|b| a.apart(b, gap));
                if apart(self.need) {
                    continue;
                }
                let (mut low, mut high) = (0., self.need);
                for _ in 0..6 {
                    let middle = 0.5 * (low + high);
                    *(if apart(middle) { &mut low } else { &mut high }) = middle;
                }
                close.push((i, j, self.need - low + MORE_MM));
            }
        }
        for &(i, j, more) in &close {
            self.extra[i * n + j] += more;
            self.extra[j * n + i] = self.extra[i * n + j];
            self.most_extra = self.most_extra.max(self.extra[i * n + j]);
        }
        close.is_empty()
    }

    /// Where piece `j` and its repeats stand close to piece `i`.
    fn around(&self, i: usize, j: usize) -> Vec<Pose> {
        let (a, q) = (&self.bounds[i], &self.pose[j]);
        let b = &self.bounds[j];
        let apart = |b: &[f64; 4], x: f64| {
            let g = self.need;
            b[0] + x >= a[1] + g || b[1] + x <= a[0] - g || b[2] >= a[3] + g || b[3] <= a[2] - g
        };
        if !self.cell {
            return if i == j || apart(b, 0.) {
                Vec::new()
            } else {
                vec![*q]
            };
        }
        let (twin, flip) = (turned(q, self.height), flipped(b, self.height));
        let mut found = Vec::new();
        for (own, q, b) in [(i == j, q, b), (false, &twin, &flip)] {
            let first = ((a[0] - b[1]) / self.length).floor() as i64;
            let last = ((a[1] - b[0]) / self.length).ceil() as i64;
            let shifts = (first..=last).filter(|&k| !own || k != 0);
            let shifts = shifts.map(|k| k as f64 * self.length);
            found.extend(shifts.filter(|&x| !apart(b, x)).map(|x| moved(q, x, 0.)));
        }
        found
    }

    /// Does a frozen piece reach over the edge? Then an end is as short as it gets.
    fn blocked(&self) -> bool {
        let left = |i: usize| self.form(i).bounds(&self.pose[i])[0];
        !self.cell && (self.free..self.kind.len()).any(|i| left(i) < 0.)
    }

    /// Distance from a point to piece `j` or the closest of its repeats, at most
    /// `most`. Not above zero inside.
    fn distance(&self, [x, y]: Point, j: usize, most: f64) -> f64 {
        let (form, shape) = (self.form(j), &self.shapes[self.kind[j]]);
        let (p, b) = (&self.pose[j], &self.bounds[j]);
        let mut least = most;
        for (p, b) in [(p, b), (&self.twin[j].0, &self.twin[j].1)] {
            let up = (b[2] - y).max(y - b[3]).max(0.);
            let first = ((x - b[1]) / self.length).floor() as i64;
            let last = ((x - b[0]) / self.length).ceil() as i64;
            for x in (first..=last).map(|k| x - k as f64 * self.length) {
                if (b[0] - x).max(x - b[1]).max(0.).hypot(up) < least {
                    let at = geom::rotate([x - p.x, y - p.y], (-p.rot.0, p.rot.1));
                    least = least.min(form.field.distance(shape, at));
                }
            }
        }
        least
    }

    /// The largest empty circles of the cell that do not overlap: center, radius.
    /// A circle and its half-turned copy count as one.
    fn holes(&self) -> Vec<(Point, f64)> {
        let steps = |length: f64| (length / HOLE_GRID_MM) as usize;
        let mut open = Vec::new();
        // The piece over the last point comes first: it mostly covers the next one.
        let mut order: Vec<_> = (0..self.kind.len()).collect();
        for i in 0..=steps(0.5 * self.length) {
            for j in 1..=steps(self.height) {
                let at = [i, j].map(|k| k as f64 * HOLE_GRID_MM);
                let mut r = at[1].min(self.height - at[1]);
                for k in 0..order.len() {
                    r = self.distance(at, order[k], r);
                    if r <= 0. {
                        order.swap(0, k);
                        break;
                    }
                }
                if r > 0. {
                    open.push((at, r));
                }
            }
        }
        open.sort_by(|a, b| b.1.total_cmp(&a.1));
        let wrap = |d: f64| d - (d / self.length).round() * self.length;
        let mut holes: Vec<(Point, f64)> = Vec::new();
        for (at, r) in open {
            let apart = |&([x, y], s): &(Point, f64)| {
                let copies = [[x, y], [-x, self.height - y]];
                copies
                    .iter()
                    .all(|c| wrap(at[0] - c[0]).hypot(at[1] - c[1]) >= r + s)
            };
            if holes.iter().all(apart) {
                holes.push((at, r));
                if holes.len() == HOLES {
                    break;
                }
            }
        }
        holes
    }

    /// Take out the pieces around a large hole and put them down again, the
    /// largest first. All others stay. False if there is no hole.
    fn rebuild(&mut self) -> bool {
        (0..self.kind.len()).for_each(|i| self.settle(i));
        let holes = self.holes();
        if holes.is_empty() {
            return false;
        }
        let hole = holes[self.rng.below(holes.len())].0;
        let count = TAKEN[0] + self.rng.below(TAKEN[1] - TAKEN[0] + 1);
        self.put_down(self.closest(hole, count), true);
        true
    }

    fn closest(&self, at: Point, count: usize) -> Vec<usize> {
        let far = |i: usize| (self.distance(at, i, f64::INFINITY), i);
        let mut all: Vec<_> = (0..self.kind.len()).map(far).collect();
        all.sort_by(|a, b| a.0.total_cmp(&b.0));
        all.into_iter().take(count).map(|x| x.1).collect()
    }

    /// Two different large pieces trade places, or a hole is filled anew.
    fn swap(&mut self) {
        self.work.swaps += 1;
        let share = self.opts.rebuild;
        if self.cell && share > 0. && self.rng.unit() < share {
            let begin = Instant::now();
            let done = self.rebuild();
            self.work.rebuild += begin.elapsed().as_secs_f64();
            if done {
                self.work.rebuilds += 1;
                return;
            }
        }
        let pick = |rng: &mut Rng, big: &[usize]| big[rng.below(big.len())];
        let a = pick(&mut self.rng, &self.big);
        for _ in 0..30 {
            let b = pick(&mut self.rng, &self.big);
            if self.kind[a] != self.kind[b] {
                let (p, q) = (self.pose[a], self.pose[b]);
                self.pose[a] = Pose {
                    x: q.x,
                    y: q.y,
                    ..p
                };
                self.pose[b] = Pose {
                    x: p.x,
                    y: p.y,
                    ..q
                };
                return;
            }
        }
    }

    /// Height without any piece in the middle of every column of the cell.
    fn empty(&self) -> [f64; COLUMNS] {
        let wide = self.length / COLUMNS as f64;
        let middle = |k: i64| (k as f64 + 0.5) * wide;
        // The middles from `lo` on and below `hi`.
        let within = |lo: f64, hi: f64| {
            let first = |x: f64| (x / wide - 0.5).ceil() as i64;
            first(lo)..first(hi)
        };
        let column = |k: i64| k.rem_euclid(COLUMNS as i64) as usize;
        let mut filled = [0.; COLUMNS];
        for (&t, p) in self.kind.iter().zip(&self.pose) {
            let shape = &self.shapes[t];
            if let Some(r) = shape.disk {
                for k in within(p.x - r, p.x + r) {
                    let off = middle(k) - p.x;
                    filled[column(k)] += 2. * (r * r - off * off).max(0.).sqrt();
                }
                continue;
            }
            // What lies below the upper edges, less what lies below the lower ones.
            let mut own = [0.; COLUMNS];
            let at = |v: Point| {
                let v = geom::rotate(v, p.rot);
                [v[0] + p.x, v[1]]
            };
            let mut a = at(shape.verts[shape.verts.len() - 1]);
            for &v in &shape.verts {
                let b = at(v);
                let slope = (b[1] - a[1]) / (b[0] - a[0]);
                let sign = if b[0] > a[0] { -1. } else { 1. };
                for k in within(a[0].min(b[0]), a[0].max(b[0])) {
                    own[column(k)] += sign * (a[1] + slope * (middle(k) - a[0]));
                }
                a = b;
            }
            for (filled, own) in filled.iter_mut().zip(own) {
                *filled += f64::abs(own);
            }
        }
        std::array::from_fn(|k| self.height - filled[k] - filled[COLUMNS - 1 - k])
    }

    /// Where the cell gets shorter.
    fn place_to_cut(&mut self) -> f64 {
        let share = self.opts.cut_sparse;
        if share > 0. && self.rng.unit() < share {
            let begin = Instant::now();
            let empty = self.empty();
            let mut order: [usize; COLUMNS] = std::array::from_fn(|k| k);
            order.sort_by(|&a, &b| empty[b].total_cmp(&empty[a]));
            let k = order[self.rng.below(EMPTIEST)] as f64;
            self.work.sparse += begin.elapsed().as_secs_f64();
            return (k + self.rng.unit()) / COLUMNS as f64 * self.length;
        }
        self.rng.unit() * self.length
    }

    /// Shorten the cell, or push the edge of the sheet into a loose end.
    fn shorten(&mut self, by: f64) {
        let by = by.min(self.length - self.floor);
        if self.cell && self.opts.cut_both {
            // Half of it at `cut`, half at the same place of the copy.
            let cut = self.place_to_cut();
            let cut = cut.min(self.length - cut);
            for p in &mut self.pose {
                p.x = p.x.rem_euclid(self.length);
                if p.x >= self.length - cut {
                    p.x -= by;
                } else if p.x >= cut {
                    p.x -= 0.5 * by;
                }
            }
        } else if self.cell {
            let cut = self.place_to_cut();
            for p in &mut self.pose {
                p.x = p.x.rem_euclid(self.length);
                if p.x > cut {
                    p.x -= by;
                }
            }
        } else {
            self.pose.iter_mut().for_each(|p| p.x -= by);
        }
        self.length -= by;
    }

    /// Shorten as far as the clock allows and return the shortest clean layout.
    /// The shares of the time count from `begin`.
    fn compress(&mut self, begin: Instant, clock: &Clock, team: Option<&Member>) -> Option<Layout> {
        let mut clock = *clock;
        let mut total = clock.end.saturating_duration_since(begin).as_secs_f64();
        let rules = &self.rules;
        let (explore, step, spread) = (rules.explore, rules.step, rules.spread);
        let (patience, strikes, quit) = (rules.patience, rules.strikes, rules.quit_behind);
        let mut best = (f64::INFINITY, Vec::new(), self.origin);
        while !self.clean(PATIENCE, STRIKES, &clock, team) {
            // Only a random start gets here. Take what others have found by now,
            // or give it more room.
            if team.is_some_and(|t| t.trade(&mut best)) {
                (self.length, self.pose, self.origin) = best;
                break;
            }
            if clock.out() || !self.cell {
                return None;
            }
            self.length *= self.grow;
        }
        let mut best = (self.length, self.pose.clone(), self.origin);
        let mut pool: Vec<(f64, Vec<Pose>)> = Vec::new();
        let mut early = Clock {
            end: begin + Duration::from_secs_f64(explore * total),
            ..clock
        };
        let mut asked = false;
        // Large steps first, then small ones that may leave the best layout.
        let mut fast = true;
        self.shorten(0.01 * best.0);
        while !clock.out() && best.0 > self.floor {
            if early.out() {
                // Once, a cell may get the time that nothing else needs.
                let more = match team {
                    Some(team) if !asked => team.more(best.0),
                    _ => 0.,
                };
                if more <= 0. {
                    break;
                }
                asked = true;
                total += more;
                clock.end += Duration::from_secs_f64(more);
                early.end = begin + Duration::from_secs_f64(explore * total);
            }
            if team.is_some_and(|t| t.trade(&mut best)) {
                (fast, self.length) = (false, best.0);
                self.pose.clone_from(&best.1);
                pool.clear();
                self.shorten(step * best.0);
            }
            let quits = self.work.quits;
            if quit && !fast && pool.len() >= POOL {
                self.quit_above = pool[pool.len() / 2].0;
            }
            let done = !self.blocked()
                && match fast {
                    true => self.clean(PATIENCE * 2 / 5, 1, &early, team),
                    false => self.clean(patience, strikes, &early, team),
                };
            self.quit_above = f64::INFINITY;
            if done {
                self.work.shortened += 1;
                (best.0, best.1) = (self.length, self.pose.clone());
                pool.clear();
                self.shorten(if fast { 0.01 } else { step } * best.0);
            } else if fast {
                fast = false;
                self.pose.clone_from(&best.1);
                self.length = best.0;
                self.shorten(step * best.0);
            } else if self.blocked() {
                break;
            } else {
                // One that quit does not count as an attempt.
                if self.work.quits == quits {
                    let at = pool.partition_point(|x| x.0 < self.best.0);
                    pool.insert(at, self.best.clone());
                }
                let u = (self.rng.normal().abs() * spread).min(0.999);
                self.pose
                    .clone_from(&pool[(u * pool.len() as f64) as usize].1);
                self.swap();
            }
        }
        let mut small = POLISH[0];
        while !clock.out() && best.0 > self.floor {
            if let Some(team) = team {
                team.trade(&mut best);
            }
            if self.opts.quick_polish {
                self.pose.clone_from(&best.1);
                self.length = best.0;
                self.shorten(small * best.0);
                if self.blocked() {
                    break;
                }
                if self.clean(POLISH_ROUNDS, 1, &clock, team) {
                    self.work.shortened += 1;
                    (best.0, best.1) = (self.length, self.pose.clone());
                    small = (small * PACE[0]).min(POLISH[2]);
                } else if !team.is_some_and(|t| t.beats(self.length)) {
                    small = (small * PACE[1]).max(POLISH[1]);
                }
                continue;
            }
            let late = (begin.elapsed().as_secs_f64() / total - explore) / (1. - explore);
            self.pose.clone_from(&best.1);
            self.length = best.0;
            self.shorten((5e-4 + (1e-5 - 5e-4) * late.clamp(0., 1.)) * best.0);
            if self.blocked() {
                break;
            }
            if self.clean(PATIENCE, STRIKES + 1, &clock, team) {
                self.work.shortened += 1;
                (best.0, best.1) = (self.length, self.pose.clone());
            }
        }
        if let Some(team) = team {
            team.trade(&mut best);
        }
        Some(best)
    }
}

/// A length, the poses and where they come from.
type Layout = (f64, Vec<Pose>, Origin);

/// The shortest layout that several threads have found.
struct Board {
    best: Mutex<Layout>,
    /// Bits of the shortest length, to look at without a lock.
    length: AtomicU64,
}

impl Board {
    fn new() -> Self {
        Self {
            best: Mutex::new((f64::INFINITY, Vec::new(), Origin::default())),
            length: AtomicU64::new(f64::INFINITY.to_bits()),
        }
    }

    fn length(&self) -> f64 {
        f64::from_bits(self.length.load(Ordering::Relaxed))
    }

    /// Show the own layout or take a shorter one. True if `best` is new.
    fn trade(&self, best: &mut Layout) -> bool {
        let mut top = self.best.lock().unwrap();
        if best.0 <= top.0 {
            if best.0 < top.0 {
                top.clone_from(best);
                self.length.store(best.0.to_bits(), Ordering::Relaxed);
            }
            return false;
        }
        best.clone_from(&top);
        true
    }
}

/// From a certain time on, threads that search the same cell go on from the
/// shortest layout that any of them has found.
struct Team {
    from: Instant,
    main: Board,
    second: Option<Second>,
    rest: Option<Rest>,
}

/// Time that a cell may get in the end, for a sheet of this length.
struct Rest {
    seconds: f64,
    sheet: f64,
    /// What the first thread that asked for it was told.
    given: OnceLock<f64>,
}

/// May a strip of this cell be so little too long that the squeeze can help it? The
/// ends come later, so all lengths they may have count, and what the last steps
/// still take off the cell.
fn needs_press(sheet: f64, period: f64) -> bool {
    let set = 0.5 * period;
    let rest = sheet % set;
    rest < ENDS_MM[1] || set - rest <= PRESS_MM - ENDS_MM[0] + LAST * sheet
}

/// The second best cell of a team, for half of its threads.
struct Second {
    /// Threads from this one on may change over.
    first: usize,
    /// They do so after this long without progress, once.
    wait: Duration,
    /// From here on all threads share the main board again.
    until: Instant,
    on: AtomicBool,
    board: Board,
    state: Mutex<Start>,
}

/// The best cell of every thread when the sharing began, and when the common one
/// last got shorter.
struct Start {
    own: Vec<Option<Layout>>,
    last: Instant,
}

impl Team {
    fn new(from: Instant) -> Self {
        Self {
            from,
            main: Board::new(),
            second: None,
            rest: None,
        }
    }

    fn with_second(mut self, threads: usize, wait: f64, until: Instant) -> Self {
        self.second = Some(Second {
            first: first_half(threads),
            wait: Duration::from_secs_f64(wait),
            until,
            on: AtomicBool::new(false),
            board: Board::new(),
            state: Mutex::new(Start {
                own: vec![None; threads],
                last: self.from,
            }),
        });
        self
    }

    fn member(&self, id: usize) -> Member<'_> {
        Member {
            team: self,
            id,
            aside: AtomicBool::new(false),
        }
    }

    fn has_split(&self) -> bool {
        let on = |s: &Second| s.on.load(Ordering::Relaxed);
        self.second.as_ref().is_some_and(on)
    }
}

/// One thread of a team.
struct Member<'a> {
    team: &'a Team,
    id: usize,
    /// It has taken the second cell.
    aside: AtomicBool,
}

impl Member<'_> {
    /// Seconds that the search for the cell gets on top, the same for all threads.
    fn more(&self, length: f64) -> f64 {
        self.team.rest.as_ref().map_or(0., |rest| {
            *rest.given.get_or_init(|| {
                let period = self.team.main.length().min(length);
                match needs_press(rest.sheet, period) {
                    true => 0.,
                    false => rest.seconds,
                }
            })
        })
    }

    /// Does this thread work on the second cell now, or should it?
    fn splits(&self, second: &Second) -> bool {
        self.id >= second.first
            && second.on.load(Ordering::Relaxed)
            && Instant::now() < second.until
    }

    /// Is a layout of this length of no use to the others?
    fn beats(&self, length: f64) -> bool {
        match &self.team.second {
            Some(second) if self.splits(second) => {
                !self.aside.load(Ordering::Relaxed) || second.board.length() <= length
            }
            _ => self.team.main.length() <= length,
        }
    }

    /// Show the own layout or take another one. True if `best` is new.
    fn trade(&self, best: &mut Layout) -> bool {
        let now = Instant::now();
        if now < self.team.from {
            return false;
        }
        let main = &self.team.main;
        let Some(second) = &self.team.second else {
            return main.trade(best);
        };
        if self.aside.load(Ordering::Relaxed) && now < second.until {
            return second.board.trade(best);
        }
        let mut state = second.state.lock().unwrap();
        state.own[self.id].get_or_insert_with(|| best.clone());
        let before = main.length();
        let new = main.trade(best);
        if main.length() < before {
            state.last = now;
        }
        if !second.on.load(Ordering::Relaxed)
            && now < second.until
            && now.saturating_duration_since(state.last) >= second.wait
        {
            let mut own: Vec<_> = state.own.iter().flatten().collect();
            own.retain(|cell| cell.0.is_finite());
            own.sort_by(|a, b| a.0.total_cmp(&b.0));
            if let Some(cell) = own.get(1) {
                let mut cell = (*cell).clone();
                cell.2.second = true;
                second.board.trade(&mut cell);
                second.on.store(true, Ordering::Relaxed);
            }
        }
        if !self.splits(second) {
            return new;
        }
        self.aside.store(true, Ordering::Relaxed);
        best.clone_from(&second.board.best.lock().unwrap());
        true
    }
}

/// Threads up to here keep the best cell, or start from a tile.
fn first_half(threads: usize) -> usize {
    threads.div_ceil(2)
}

/// The best few places of one move, no two of them alike.
struct Kept {
    found: Vec<(f64, Pose)>,
    near: f64,
    period: Option<f64>,
    /// How many.
    most: usize,
}

impl Kept {
    fn limit(&self) -> f64 {
        self.found.get(self.most - 1).map_or(f64::INFINITY, |f| f.0)
    }

    fn add(&mut self, v: f64, p: Pose) {
        if v >= self.limit() {
            return;
        }
        let wrap = |d: f64, all: f64| d - (d / all).round() * all;
        let same = |q: &Pose| {
            let dx = self.period.map_or(q.x - p.x, |l| wrap(q.x - p.x, l));
            dx.abs() < self.near
                && (q.y - p.y).abs() < self.near
                && wrap(q.a - p.a, TAU).abs() < 0.02
        };
        if let Some(k) = self.found.iter().position(|f| same(&f.1)) {
            if v >= self.found[k].0 {
                return;
            }
            self.found.remove(k);
        }
        let at = self.found.partition_point(|f| f.0 <= v);
        self.found.insert(at, (v, p));
        self.found.truncate(self.most);
    }
}

/// One end of the sheet: loose pieces against the edge at x = 0.
#[derive(Clone)]
struct End {
    /// From the edge to the line where the untouched cells begin.
    front: f64,
    placed: Vec<(usize, Pose)>,
}

/// A repeating cell with both of its ends packed.
pub struct Repeat {
    height: f64,
    period: f64,
    /// One set. Its half-turned copy completes the cell.
    set: Vec<(usize, Pose)>,
    /// Sets in each end.
    sets: usize,
    /// Ends for a cut at the middle of the cell copy and half a period later.
    ends: [End; 2],
    pub work: Work,
    pub origin: Origin,
    /// Length of the tile that the search found for itself.
    pub tile_mm: Option<f64>,
}

/// The cell as a list of centers from 0 to one period, for a cut `half` times
/// half a period to the right.
fn laid_out(set: &[(usize, Pose)], period: f64, height: f64, half: usize) -> Vec<(usize, Pose)> {
    let place = |p: Pose| Pose {
        x: p.x.rem_euclid(period),
        ..p
    };
    set.iter()
        .flat_map(|&(t, p)| {
            let p = moved(&p, -0.5 * period * half as f64, 0.);
            [(t, place(p)), (t, place(turned(&p, height)))]
        })
        .collect()
}

/// Copies of the cell with centers in a range.
fn copies(cell: &[(usize, Pose)], period: f64, from: f64, to: f64) -> Vec<(usize, Pose)> {
    let last = (to / period).ceil().max(0.) as usize;
    (0..=last)
        .flat_map(|k| {
            cell.iter()
                .map(move |&(t, p)| (t, moved(&p, k as f64 * period, 0.)))
        })
        .filter(|(_, p)| p.x >= from && p.x < to)
        .collect()
}

/// The real edges must keep the gap of the task by this much.
const SAFE_MM: f64 = 5e-4;
/// What a pair that came too close keeps beyond the clearance it lacked.
const MORE_MM: f64 = 0.01;
const REPAIRS: usize = 8;

struct Search<'a> {
    inst: &'a Instance,
    shapes: &'a [Shape],
    forms: &'a [Form],
    opts: &'a PeriodOptions,
    work: Mutex<Work>,
}

/// A cell: its period, one set and where it comes from.
type Cell = (f64, Vec<(usize, Pose)>, Origin);

/// The cells with the shortest periods, at most `count`.
fn shortest(cells: Vec<Option<Cell>>, count: usize) -> Vec<Cell> {
    let mut cells: Vec<_> = cells.into_iter().flatten().collect();
    cells.sort_by(|a, b| a.0.total_cmp(&b.0));
    cells.truncate(count);
    cells
}

/// Pieces that stand after each stage but the last one, if they come in groups that
/// begin at 1/2, 1/4, ... of the largest area. `areas` has the largest one first.
fn stages(areas: &[f64], cuts: usize) -> Vec<usize> {
    let above = |k: usize| {
        let least = areas[0] * 0.5f64.powi(k as i32);
        areas.partition_point(|&area| area >= least)
    };
    let mut counts: Vec<_> = (1..=cuts).map(above).collect();
    // A cut that adds no piece makes no stage, nor does one that leaves none out.
    counts.dedup();
    counts.retain(|&count| count < areas.len());
    counts
}

impl Search<'_> {
    /// The densest cell of one run, by its period.
    fn cell(&self, seed: u64, clock: Clock, team: &Member) -> Option<Cell> {
        let begin = Instant::now();
        let set = self.one_set()?;
        let pack = self.large_first(&set, seed, begin, &clock);
        let pack = pack.unwrap_or_else(|| self.at_random(set, seed));
        self.shorten(pack, begin, &clock, team)
    }

    /// One set in the order of the types. None if a piece cannot fit the height.
    fn one_set(&self) -> Option<Vec<(usize, Pose)>> {
        let (inst, height) = (self.inst, self.inst.w);
        let mut set = Vec::new();
        for (t, piece) in inst.types.iter().enumerate() {
            let upright = |a: &&f64| {
                let b = self.forms[t].bounds(&Pose::new(0., 0., **a));
                b[3] - b[2] <= height
            };
            let angle = *self.forms[t].angles.iter().find(upright)?;
            set.extend((0..piece.qty).map(|_| (t, Pose::new(0., 0.5 * height, angle))));
        }
        Some(set)
    }

    /// The shortest layout of one set between two straight edges that all threads
    /// find together, as a cell. None if no thread has a clean one in time.
    fn tile(&self, seed: u64, clock: Clock) -> Option<Cell> {
        let (begin, threads) = (Instant::now(), self.opts.threads);
        let total = clock.end.saturating_duration_since(begin);
        let team = Team::new(begin + total.mul_f64(self.opts.share_from));
        let set = self.one_set()?;
        let room = 2.2 * self.inst.set_area() / self.inst.w + 300.;
        let found = super::parallel(threads, threads, |t| {
            let mut pack = Pack::new(self, set.clone(), set.len(), false, room, seed + t as u64);
            // It is no end of a strip, so the numbers for the cell count.
            pack.rules = Rules::new(self.opts, true);
            pack.scatter();
            pack.compress(begin, &clock, Some(&team.member(t)))
        });
        let shortest = found.into_iter().flatten();
        let (_, pose, _) = shortest.min_by(|a, b| a.0.total_cmp(&b.0))?;
        let placed = set.iter().zip(pose).map(|((t, _), p)| (*t, p));
        Some(as_cell(self.forms, placed.collect()))
    }

    fn at_random(&self, set: Vec<(usize, Pose)>, seed: u64) -> Pack<'_> {
        let (free, length) = (set.len(), 2. * self.inst.set_area() / (0.5 * self.inst.w));
        let mut pack = Pack::new(self, set, free, true, length, seed);
        pack.scatter();
        pack
    }

    /// Search with the large pieces alone for a while, then put the small ones
    /// between them. None without small pieces, or without a cell in time.
    fn large_first(
        &self,
        set: &[(usize, Pose)],
        seed: u64,
        begin: Instant,
        clock: &Clock,
    ) -> Option<Pack<'_>> {
        if self.opts.size_cuts > 0 {
            return self.by_size(set, seed, begin, clock);
        }
        let share = self.opts.big_first;
        let area = |i: usize| self.shapes[set[i].0].area;
        let largest = (0..set.len()).map(area).fold(0., f64::max);
        let is_small = |&i: &usize| area(i) < SMALL * largest;
        let (small, large): (Vec<_>, Vec<_>) = (0..set.len()).partition(is_small);
        if share <= 0. || small.is_empty() {
            return None;
        }
        let total = clock.end.saturating_duration_since(begin);
        let early = Clock {
            end: begin + total.mul_f64(share),
            ..*clock
        };
        let mut pack = self.at_random(large.iter().map(|&i| set[i]).collect(), seed);
        pack.floor = self.floor();
        let found = pack.compress(begin, &early, None);
        pack.work.large_s = begin.elapsed().as_secs_f64();
        pack.work.late_starts = usize::from(found.is_none());
        self.work.lock().unwrap().add(&pack.work);
        let (length, pose, _) = found?;
        let mut all = set.to_vec();
        for (&i, p) in large.iter().zip(pose) {
            all[i].1 = p;
        }
        let mut full = Pack::new(self, all, set.len(), true, length, seed);
        (full.rng, full.grow) = (pack.rng, GROW[1]);
        full.origin.begun = Begun::Large;
        full.put_down(small, false);
        Some(full)
    }

    /// The same with more than two groups: each one goes between the pieces that
    /// stand, and then all of them search on together.
    fn by_size(
        &self,
        set: &[(usize, Pose)],
        seed: u64,
        begin: Instant,
        clock: &Clock,
    ) -> Option<Pack<'_>> {
        let area = |i: usize| self.shapes[set[i].0].area;
        let mut order: Vec<_> = (0..set.len()).collect();
        order.sort_by(|&a, &b| area(b).total_cmp(&area(a)));
        let areas: Vec<_> = order.iter().map(|&i| area(i)).collect();
        let stages = stages(&areas, self.opts.size_cuts);
        let share = self.opts.big_first;
        if share <= 0. || stages.is_empty() {
            return None;
        }
        let total = clock.end.saturating_duration_since(begin);
        // A stage gets time for every piece that it moves.
        let (moves, mut done) = (stages.iter().sum::<usize>(), 0);
        let mut sorted: Vec<_> = order.iter().map(|&i| set[i]).collect();
        let mut pack = self.at_random(sorted[..stages[0]].to_vec(), seed);
        for (k, &count) in stages.iter().enumerate() {
            done += count;
            let early = Clock {
                end: begin + total.mul_f64(share * done as f64 / moves as f64),
                ..*clock
            };
            pack.floor = self.floor();
            let found = pack.compress(Instant::now(), &early, None);
            let last = k + 1 == stages.len();
            pack.work.large_s = begin.elapsed().as_secs_f64();
            pack.work.late_starts = usize::from(last && found.is_none());
            self.work.lock().unwrap().add(&pack.work);
            let (length, pose) = match found {
                Some((length, pose, _)) => (length, pose),
                None if last => return None,
                // The next stage may still get it clean.
                None => (pack.length, pack.pose.clone()),
            };
            for (piece, p) in sorted.iter_mut().zip(pose) {
                piece.1 = p;
            }
            let next = stages.get(k + 1).map_or(set.len(), |&next| next);
            let mut wider = Pack::new(self, sorted[..next].to_vec(), next, true, length, seed);
            (wider.rng, wider.grow) = (pack.rng, GROW[1]);
            wider.put_down((count..next).collect(), false);
            pack = wider;
        }
        // The threads trade poses, so the pieces need the order of the types again.
        let mut all = set.to_vec();
        for (&i, p) in order.iter().zip(&pack.pose) {
            all[i].1 = *p;
        }
        let mut full = Pack::new(self, all, set.len(), true, pack.length, seed);
        (full.rng, full.grow) = (pack.rng, GROW[1]);
        full.origin.begun = Begun::Large;
        Some(full)
    }

    /// A cell without the small pieces gets no shorter than this.
    fn floor(&self) -> f64 {
        2. * self.inst.set_area() / (self.opts.dense * self.inst.w)
    }

    /// Go on from a cell.
    fn go_on(
        &self,
        (period, set, origin): Cell,
        seed: u64,
        clock: Clock,
        team: &Member,
    ) -> Option<Cell> {
        let free = set.len();
        let mut pack = Pack::new(self, set, free, true, period, seed);
        pack.origin = origin;
        // Only a tile may not be clean yet, by a hair.
        pack.grow = GROW[1];
        self.shorten(pack, Instant::now(), &clock, team)
    }

    fn shorten(
        &self,
        mut pack: Pack,
        begin: Instant,
        clock: &Clock,
        team: &Member,
    ) -> Option<Cell> {
        let found = pack.compress(begin, clock, Some(team));
        self.work.lock().unwrap().add(&pack.work);
        let (period, pose, origin) = found?;
        let set = pack.kind.into_iter().zip(pose).collect();
        Some((period, set, origin))
    }

    /// Sets per end, so that all pieces that ever get loose are among them.
    fn end_sets(&self, period: f64, set: &[(usize, Pose)]) -> usize {
        let unit = 0.5 * period;
        let most = (0.5 * self.inst.l / unit) as usize;
        let cells = [0, 1].map(|half| laid_out(set, period, self.inst.w, half));
        let holds_all = |k: &usize| {
            let from = *k as f64 * unit;
            let rest = cells
                .iter()
                .flat_map(|cell| copies(cell, period, from, from + period));
            rest.into_iter()
                .all(|x| self.left(&x) >= self.opts.reach_mm)
        };
        (1..most).find(holds_all).unwrap_or(most.max(1))
    }

    fn left(&self, (t, p): &(usize, Pose)) -> f64 {
        self.forms[*t].bounds(p)[0]
    }

    /// Untouched cells, cut at a center of symmetry and moved to the edge.
    fn cut_off(&self, cell: &[(usize, Pose)], period: f64, sets: usize) -> End {
        let front = 0.5 * period * sets as f64;
        let all = copies(cell, period, 0., front + period);
        let low = all
            .iter()
            .map(|x| self.left(x))
            .fold(f64::INFINITY, f64::min);
        let own = all.into_iter().filter(|x| x.1.x < front);
        End {
            front: front - low,
            placed: own.map(|(t, p)| (t, moved(&p, -low, 0.))).collect(),
        }
    }

    /// Press an end against the edge while the cells behind it stand.
    #[allow(clippy::too_many_arguments)]
    fn press(
        &self,
        cell: &[(usize, Pose)],
        period: f64,
        sets: usize,
        start: &End,
        reach: f64,
        seed: u64,
        clock: Clock,
        team: Option<&Member>,
    ) -> Option<End> {
        let front = 0.5 * period * sets as f64;
        let shift = start.front - front;
        let loose = |x: &(usize, Pose)| self.left(x) < reach + shift;
        let (mut placed, fixed): (Vec<_>, Vec<_>) = start.placed.iter().partition(|x| loose(x));
        let free = placed.len();
        if free == 0 {
            return None;
        }
        let right = placed.iter().map(|(t, p)| self.forms[*t].bounds(p)[1]);
        let room = right.fold(0., f64::max) + ROOM_MM;
        placed.extend(fixed);
        // Loose pieces stay left of `room`, so nothing behind it matters.
        let widest = self.forms.iter().map(|f| f.diameter).fold(0., f32::max);
        let behind = copies(
            cell,
            period,
            front,
            (room - shift).max(front) + f64::from(widest),
        );
        let behind = behind.iter().map(|(t, p)| (*t, moved(p, shift, 0.)));
        placed.extend(behind.filter(|x| self.left(x) < room + self.opts.gap_mm));
        let mut pack = Pack::new(self, placed, free, false, room, seed);
        let (length, pose, _) = pack.compress(Instant::now(), &clock, team)?;
        let packed = pack.kind.into_iter().zip(pose);
        Some(End {
            front: start.front + length - room,
            placed: packed.take(start.placed.len()).collect(),
        })
    }

    /// Both kinds of ends: many short searches from the plain cut, then a long
    /// one from the best of them.
    fn ends(
        &self,
        period: f64,
        set: &[(usize, Pose)],
        sets: usize,
        threads: usize,
        seed: u64,
        clock: Clock,
    ) -> [End; 2] {
        let begin = Instant::now();
        let total = clock.end.saturating_duration_since(begin).as_secs_f64();
        let cells = [0, 1].map(|half| laid_out(set, period, self.inst.w, half));
        let plain = [0, 1].map(|half: usize| self.cut_off(&cells[half], period, sets));
        let best = [0, 1].map(|half: usize| Mutex::new(plain[half].clone()));
        let get = |half: usize| best[half].lock().unwrap().clone();
        let at = |share: f64| begin + Duration::from_secs_f64(share * total);
        let keep = |half: usize, end: Option<End>| {
            let mut best = best[half].lock().unwrap();
            if let Some(end) = end.filter(|e| e.front < best.front) {
                *best = end;
            }
        };
        let least = 2usize.div_ceil(threads);
        let rounds = ((END_SHARE * total / END_RUN_S) as usize).max(least);
        super::parallel(rounds * threads, threads, |i| {
            let half = i % 2;
            let share = END_SHARE * (i / threads + 1) as f64 / rounds as f64;
            let clock = Clock {
                end: at(share),
                ..clock
            };
            let (cell, start, seed) = (&cells[half], &plain[half], seed + i as u64);
            let end = self.press(cell, period, sets, start, REACH_MM[0], seed, clock, None);
            keep(half, end);
        });
        // An even count of sets needs only the better kind.
        let starts = [get(0), get(1)];
        let (half, m) = self.next_count(period, sets, [starts[0].front, starts[1].front]);
        let goal = if m % 2 == 0 { [half; 2] } else { [0, 1] };
        let teams = [0, 1].map(|_: usize| Team::new(at(END_SHARE + ALONE * (1. - END_SHARE))));
        super::parallel(least * threads, threads, |i| {
            let half = goal[i % 2];
            let share = END_SHARE + (1. - END_SHARE) * (i / threads + 1) as f64 / least as f64;
            let clock = Clock {
                end: at(share),
                ..clock
            };
            let (cell, start, team) = (&cells[half], &starts[half], &teams[half]);
            let seed = seed + 1000 + i as u64;
            let end = self.press(
                cell,
                period,
                sets,
                start,
                self.opts.reach_mm,
                seed,
                clock,
                Some(&team.member(i % threads)),
            );
            keep(half, end);
        });
        [get(0), get(1)]
    }

    /// The better cut for the shortest strip that is too long for the sheet, and
    /// its number of sets.
    fn next_count(&self, period: f64, sets: usize, fronts: [f64; 2]) -> (usize, usize) {
        let cut = |m: usize| cut(period, sets, fronts, m);
        let m = (2 * sets..).find(|&m| cut(m).1 > self.inst.l);
        m.map_or((0, 1), |m| (cut(m).0, m))
    }
}

/// The better first cut for `m` sets and the length of that strip.
fn cut(period: f64, sets: usize, fronts: [f64; 2], m: usize) -> (usize, f64) {
    let middle = 0.5 * period * (m as f64 - 2. * sets as f64);
    let length = |half: usize| fronts[half] + middle + fronts[(half + m) % 2];
    let half = usize::from(length(1) < length(0));
    (half, length(half))
}

/// Can one set and its half-turned copy fill the height? Tiny sets cannot: a
/// period is at least as long as the largest piece is wide. And there is no
/// room for repeats with very few sets or with very long pieces.
const MIN_WIDTHS: f64 = 1.2;
const MIN_SETS: usize = 3;

pub fn suits(inst: &Instance) -> bool {
    let sizes: Vec<_> = inst.types.iter().map(shape::size).collect();
    let widest = sizes.iter().map(|[w, h]| w.min(*h)).fold(0., f64::max);
    inst.n_max() >= MIN_SETS
        && sizes.iter().all(|[w, h]| w.max(*h) <= 0.5 * inst.l)
        && 2. * inst.set_area() / inst.w >= MIN_WIDTHS * widest
}

/// Search a repeating cell, then pack its two ends. None if the pieces do not
/// suit it or none was found in time. `tile` holds one set, for `from_tile`.
pub fn find(
    inst: &Instance,
    shapes: &[Shape],
    opts: &PeriodOptions,
    tile: Option<&Solution>,
    seed: u64,
    clock: Clock,
) -> Option<Repeat> {
    if !suits(inst) {
        return None;
    }
    let threads = opts.threads;
    let begin = Instant::now();
    let forms = super::parallel(shapes.len(), threads, |i| Form::new(&shapes[i]));
    let search = Search {
        inst,
        shapes,
        forms: &forms,
        opts,
        work: Mutex::default(),
    };
    let until = |s: f64| Clock {
        end: clock.end.min(begin + Duration::from_secs_f64(s)),
        ..clock
    };
    let runs = (opts.cell_s / opts.run_s).round().max(1.) as usize;
    // All marks of the long search count from the end of the one for a tile.
    let run_s = (opts.cell_s - opts.tile_s) / runs as f64;
    let teams: Vec<_> = (0..runs)
        .map(|r| {
            let team = Team::new(until(opts.tile_s + opts.share_s(r, run_s)).end);
            let fine = until(opts.tile_s + run_s * (r as f64 + opts.explore)).end;
            let mut team = match opts.second_cell {
                true => team.with_second(threads, WAIT * run_s, fine),
                false => team,
            };
            if opts.use_rest && runs == 1 {
                let all = clock.end.saturating_duration_since(begin).as_secs_f64();
                team.rest = Some(Rest {
                    seconds: all - opts.cell_s - opts.cap_s - SPARE_S,
                    sheet: inst.l,
                    given: OnceLock::new(),
                });
            }
            team
        })
        .collect();
    let own = (opts.tile_s > 0.).then(|| search.tile(seed + 900, until(opts.tile_s)));
    let own = own.flatten();
    let tile_mm = own.as_ref().map(|cell| 0.5 * cell.0 - TILE_GAP_MM);
    let tile = tile.map(|tile| from_tile(shapes, &forms, tile)).or(own);
    let shorter = |a: &Option<Cell>, b: &Option<Cell>| {
        let period = |c: &Option<Cell>| c.as_ref().map_or(f64::INFINITY, |c| c.0);
        period(a).total_cmp(&period(b))
    };
    let mut begun = Vec::new();
    if opts.starts > 1 {
        let all = super::parallel(opts.starts * threads, threads, |i| {
            let end = until(opts.start_end_s(i));
            search.cell(seed + i as u64, end, &Team::new(clock.end).member(0))
        });
        begun = shortest(all, threads);
    }
    let mut cells: Vec<Option<Cell>> = Vec::new();
    thread::scope(|s| {
        let (search, teams, begun, tile) = (&search, &teams, &begun, &tile);
        let workers: Vec<_> = (0..threads)
            .map(|t| {
                s.spawn(move || {
                    let run = |r: usize| {
                        let end = until(opts.tile_s + run_s * (r + 1) as f64);
                        let team = &teams[r].member(t);
                        let from = tile.as_ref().filter(|_| t < first_half(threads));
                        search.work.lock().unwrap().tile_starts += usize::from(from.is_some());
                        match from.or(begun.get(t)) {
                            Some(cell) => {
                                search.go_on(cell.clone(), seed + 500 + t as u64, end, team)
                            }
                            // Also if the short searches left too few clean cells.
                            None => search.cell(seed + (r * threads + t) as u64, end, team),
                        }
                    };
                    (0..runs).map(run).min_by(shorter).flatten()
                })
            })
            .collect();
        for worker in workers {
            match worker.join() {
                Ok(cell) => cells.push(cell),
                Err(_) => eprintln!("hpfn: a cell search panicked"),
            }
        }
    });
    let mut work = *search.work.lock().unwrap();
    let all = threads as f64 * begin.elapsed().as_secs_f64();
    (work.sparse, work.rebuild) = (work.sparse / all, work.rebuild / all);
    work.second_cell = teams.iter().any(Team::has_split);
    let (period, set, origin) = cells.into_iter().min_by(shorter).flatten()?;
    let sets = search.end_sets(period, &set);
    let cap_s = match needs_press(inst.l, period) {
        true => opts.cap_s - opts.press_more_s,
        false => opts.cap_s,
    };
    let end = until(begin.elapsed().as_secs_f64() + cap_s);
    let ends = search.ends(period, &set, sets, threads, seed + 1000, end);
    Some(Repeat {
        height: inst.w,
        period,
        set,
        sets,
        ends,
        work,
        origin,
        tile_mm,
    })
}

/// A cell of one tile and its half-turned copy, with the gap on both sides.
fn from_tile(shapes: &[Shape], forms: &[Form], tile: &Solution) -> Cell {
    let pose = |p: &Placement| (p.type_idx, shapes[p.type_idx].pose(p));
    let mut set: Vec<_> = tile.placements.iter().map(pose).collect();
    // The threads trade poses, so the pieces need the order of the types.
    set.sort_by_key(|x| x.0);
    as_cell(forms, set)
}

/// One set between two straight edges, and with its half-turned copy a cell.
fn as_cell(forms: &[Form], mut set: Vec<(usize, Pose)>) -> Cell {
    let boxes = set.iter().map(|(t, p)| forms[*t].bounds(p));
    let start = [f64::INFINITY, f64::NEG_INFINITY];
    let [lo, hi] = boxes.fold(start, |[lo, hi], b| [lo.min(b[0]), hi.max(b[1])]);
    for (_, p) in &mut set {
        *p = moved(p, 0.5 * TILE_GAP_MM - lo, 0.);
    }
    let origin = Origin {
        begun: Begun::Tile,
        second: false,
    };
    (2. * (hi - lo + TILE_GAP_MM), set, origin)
}

impl Repeat {
    pub fn period(&self) -> f64 {
        self.period
    }

    /// Fronts of the two kinds of ends, compared with untouched cells.
    pub fn extra(&self) -> [f64; 2] {
        [0, 1].map(|i| self.ends[i].front - 0.5 * self.period * self.sets as f64)
    }

    fn fronts(&self) -> [f64; 2] {
        [0, 1].map(|i| self.ends[i].front)
    }

    /// The most sets that a strip of this length holds.
    pub fn count(&self, length: f64) -> usize {
        // Ends hardly ever save cloth, so few counts are tried in vain.
        let most = (2. * length / self.period) as usize + 2;
        let fits = |&m: &usize| cut(self.period, self.sets, self.fronts(), m).1 <= length;
        (2 * self.sets..=most).rev().find(fits).unwrap_or(0)
    }

    /// Length and pieces of a strip of `m` sets. None for the few sets of very
    /// large pieces, where the two ends would meet.
    pub fn strip(&self, m: usize) -> Option<(f64, Vec<(usize, Pose)>)> {
        if m < 2 * self.sets {
            return None;
        }
        let (half, length) = cut(self.period, self.sets, self.fronts(), m);
        let front = 0.5 * self.period * self.sets as f64;
        let cell = laid_out(&self.set, self.period, self.height, half);
        let mut placed = self.ends[half].placed.clone();
        let last = 0.5 * self.period * m as f64 - front;
        let shift = self.ends[half].front - front;
        let middle = copies(&cell, self.period, front, last);
        placed.extend(middle.into_iter().map(|(t, p)| (t, moved(&p, shift, 0.))));
        let right = &self.ends[(half + m) % 2].placed;
        placed.extend(
            right
                .iter()
                .map(|(t, p)| (*t, moved(&turned(p, self.height), length, 0.))),
        );
        (placed.len() == m * self.set.len()).then_some((length, placed))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        cad::{CadOptions, build::number},
        io::parse_instance,
        solve::checked,
    };
    use std::sync::atomic::AtomicBool;

    #[test]
    fn strips_of_a_repeating_cell_keep_the_gap_and_every_set() {
        let inst = parse_instance(
            r#"{"L":3000,"W":400,"pieces":[
                {"id":"a","quantity":2,"vertices":[[0,0],[190,0],[0,250]]},
                {"id":"b","quantity":1,"vertices":[[0,0],[120,0],[120,60],[60,60],[60,180],[0,180]]}]}"#,
        )
        .unwrap();
        let shapes = shape::prepare(&inst, &CadOptions::default(), 2);
        let opts = PeriodOptions {
            threads: 2,
            cell_s: 4.,
            run_s: 2.,
            cap_s: 2.,
            ..Default::default()
        };
        assert!(opts.valid());
        let cancel = AtomicBool::new(false);
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(60),
            cancel: &cancel,
        };
        let repeat = find(&inst, &shapes, &opts, None, 1, clock).unwrap();
        assert!(2. * inst.set_area() / (repeat.period() * inst.w) > 0.5);
        let least = 2 * repeat.sets;
        let most = repeat.count(inst.l);
        assert!(most > least);
        // The two kinds of cuts take turns, so look at an odd and an even count.
        for m in [most - 1, most] {
            let (length, placed) = repeat.strip(m).unwrap();
            assert!(length <= inst.l);
            assert_eq!(placed.len(), 3 * m);
            let layout = checked(&inst, number(&inst, &shapes, &placed)).unwrap();
            assert_eq!(layout.0, m);
        }
        assert!(repeat.strip(most + 1).unwrap().0 > inst.l);
        assert!(repeat.strip(least - 1).is_none());
    }

    #[test]
    fn short_starts_lead_to_a_cell_and_the_defaults_leave_them_out() {
        let old = r#"{"threads":4,"cell_s":82,"run_s":82,"cap_s":18,"keep_s":6,"gap_mm":1.01}"#;
        let old: PeriodOptions = serde_json::from_str(old).unwrap();
        assert_eq!((old.starts, old.share_from), (1, 0.4));
        assert_eq!(old.share_s(0, 82.), 82. * ALONE);
        assert_eq!(old.share_s(1, 41.), 41. * (1. + ALONE));
        let new = PeriodOptions {
            starts: 2,
            share_from: 0.2,
            ..old
        };
        assert!(new.valid());
        assert_eq!(new.share_s(0, 82.), 82. * 0.2);
        let ends = [0, 3, 4, 7].map(|i| new.start_end_s(i));
        assert!(ends.map(|s| s / 8.2).map(f64::round) == [1., 1., 2., 2.]);

        let cell = |period| Some((period, Vec::new(), Origin::default()));
        let cells = [5., 3., 9., 1., 7., 2., 8., 4.].map(cell);
        let mut cells = cells.to_vec();
        cells[3] = None;
        let kept = shortest(cells, 4).iter().map(|c| c.0).collect::<Vec<_>>();
        assert_eq!(kept, [2., 3., 4., 5.]);

        let inst = parse_instance(
            r#"{"L":3000,"W":400,"pieces":[
                {"id":"a","quantity":2,"vertices":[[0,0],[190,0],[0,250]]},
                {"id":"b","quantity":1,"vertices":[[0,0],[120,0],[120,60],[60,60],[60,180],[0,180]]}]}"#,
        )
        .unwrap();
        let shapes = shape::prepare(&inst, &CadOptions::default(), 2);
        let opts = PeriodOptions {
            threads: 2,
            cell_s: 4.,
            run_s: 4.,
            cap_s: 1.,
            ..new
        };
        let cancel = AtomicBool::new(false);
        let begin = Instant::now();
        let after = |s: f64| Clock {
            end: begin + Duration::from_secs_f64(s),
            cancel: &cancel,
        };
        let repeat = find(&inst, &shapes, &opts, None, 1, after(60.)).unwrap();
        // The short searches are a part of the time for the cells.
        assert!(begin.elapsed().as_secs_f64() < opts.cell_s + opts.cap_s + 2.);
        let m = repeat.count(inst.l);
        let (_, placed) = repeat.strip(m).unwrap();
        let layout = checked(&inst, number(&inst, &shapes, &placed)).unwrap();
        assert_eq!(layout.0, m);

        // Going on from a cell never makes it longer.
        let forms: Vec<_> = shapes.iter().map(Form::new).collect();
        let search = Search {
            inst: &inst,
            shapes: &shapes,
            forms: &forms,
            opts: &opts,
            work: Mutex::default(),
        };
        let begin = Instant::now();
        let after = |s: f64| Clock {
            end: begin + Duration::from_secs_f64(s),
            cancel: &cancel,
        };
        let team = Team::new(after(60.).end);
        let team = team.member(0);
        let first = search.cell(1, after(0.5), &team).unwrap();
        let next = search.go_on(first.clone(), 2, after(1.5), &team).unwrap();
        assert!(next.0 <= first.0 && next.1.len() == first.1.len());
    }

    const MIXED: &str = r#"{"L":3000,"W":400,"pieces":[
        {"id":"a","quantity":3,"vertices":[[0,0],[190,0],[0,250]]},
        {"id":"b","quantity":2,"vertices":[[0,0],[120,0],[120,60],[60,60],[60,180],[0,180]]},
        {"id":"c","quantity":4,"center":[0,0],"radius":18}]}"#;
    /// Two rectangles fill the large pieces well, and the squares are small.
    const BRICKS: &str = r#"{"L":3000,"W":420,"pieces":[
        {"id":"a","quantity":4,"vertices":[[0,0],[200,0],[200,100],[0,100]]},
        {"id":"b","quantity":6,"vertices":[[0,0],[40,0],[40,40],[0,40]]}]}"#;

    fn with<R>(text: &str, opts: &PeriodOptions, work: impl FnOnce(&Search) -> R) -> R {
        let inst = parse_instance(text).unwrap();
        let shapes = shape::prepare(&inst, &CadOptions::default(), 2);
        let forms: Vec<_> = shapes.iter().map(Form::new).collect();
        work(&Search {
            inst: &inst,
            shapes: &shapes,
            forms: &forms,
            opts,
            work: Mutex::default(),
        })
    }

    /// All pieces of one set at random places.
    fn random_set(search: &Search, seed: u64) -> Vec<(usize, Pose)> {
        let mut rng = Rng::new(seed);
        let (length, height) = (900., search.inst.w);
        let types = search.inst.types.iter().enumerate();
        types
            .flat_map(|(t, piece)| (0..piece.qty).map(move |_| t))
            .map(|t| {
                let (x, y) = (length * rng.unit(), height * rng.unit());
                (t, Pose::new(x, y, TAU * rng.unit()))
            })
            .collect()
    }

    /// Outlines of piece `i`, its half-turned copy, and the repeats of both.
    fn outlines(pack: &Pack, i: usize) -> Vec<Vec<Point>> {
        let hull = &pack.form(i).hull;
        let verts = match pack.shapes[pack.kind[i]].disk {
            Some(_) => hull,
            None => &pack.shapes[pack.kind[i]].verts,
        };
        let poses = [pack.pose[i], turned(&pack.pose[i], pack.height)];
        let repeats = |p: Pose| (-2..=2).map(move |k| moved(&p, k as f64 * pack.length, 0.));
        let outline = |p: Pose| {
            let place = |&v: &Point| {
                let v = geom::rotate(v, p.rot);
                [v[0] + p.x, v[1] + p.y]
            };
            verts.iter().map(place).collect()
        };
        poses.into_iter().flat_map(repeats).map(outline).collect()
    }

    #[test]
    fn the_keys_of_the_fifth_study_are_off_by_default() {
        let old = r#"{"threads":4,"cell_s":82,"run_s":82,"cap_s":18,"keep_s":6,"gap_mm":1.01}"#;
        let old: PeriodOptions = serde_json::from_str(old).unwrap();
        assert!(!old.cut_both && !old.second_cell && !old.from_tile);
        assert_eq!([old.cut_sparse, old.rebuild, old.big_first], [0.; 3]);
        for bad in [1.5, -0.1, f64::NAN] {
            let with = |cut_sparse, rebuild, big_first| PeriodOptions {
                cut_sparse,
                rebuild,
                big_first,
                ..old.clone()
            };
            assert!(with(0.7, 0.7, 0.25).valid());
            assert!(!with(bad, 0., 0.).valid());
            assert!(!with(0., bad, 0.).valid());
            assert!(!with(0., 0., bad).valid());
        }
    }

    #[test]
    fn the_keys_of_the_sixth_study_are_off_by_default() {
        let old = r#"{"threads":4,"cell_s":82,"run_s":82,"cap_s":18,"keep_s":6,"gap_mm":1.01}"#;
        let old: PeriodOptions = serde_json::from_str(old).unwrap();
        assert_eq!((old.patience, old.strikes), (PATIENCE, STRIKES));
        assert!(!old.quit_behind && old.samples == 1.);
        let with = |patience, strikes, samples| PeriodOptions {
            patience,
            strikes,
            samples,
            ..old.clone()
        };
        assert!(with(50, 1, 0.5).valid());
        assert!(!with(0, 1, 0.5).valid());
        assert!(!with(50, 0, 0.5).valid());
        for bad in [0., -0.5, 2.5, f64::NAN] {
            assert!(!with(50, 1, bad).valid());
        }
    }

    #[test]
    fn the_keys_of_the_seventh_study_are_off_by_default() {
        let old = r#"{"threads":4,"cell_s":82,"run_s":82,"cap_s":18,"keep_s":6,"gap_mm":1.01}"#;
        let old: PeriodOptions = serde_json::from_str(old).unwrap();
        assert!(!old.use_rest && !old.bold_press && !old.quick_ends);
        assert!(!old.quick_moves && !old.quick_polish);
        assert_eq!((old.press_more_s, old.coarse, old.keep), (0., 1., KEEP));
        let numbers = [old.explore, old.step, old.spread, old.raise, old.decay];
        assert_eq!(numbers, [0.8, 0.001, 0.25, 0.8, 0.95]);
        assert_eq!(old.reach_mm, REACH_MM[1]);
        assert!(old.valid());
        type Change = fn(&mut PeriodOptions, f64);
        let bad: [(Change, &[f64]); 10] = [
            (|o, v| o.press_more_s = v, &[-1., 16., f64::NAN]),
            (|o, v| o.explore = v, &[0., 1., f64::NAN]),
            (|o, v| o.step = v, &[0., 0.02, f64::NAN]),
            (|o, v| o.spread = v, &[0., 1.5, f64::NAN]),
            (|o, v| o.raise = v, &[-0.1, 3., f64::NAN]),
            (|o, v| o.decay = v, &[0.5, 1.1, f64::NAN]),
            (|o, v| o.keep = v as usize, &[0., 4.]),
            (|o, v| o.coarse = v, &[0.5, 6., f64::NAN]),
            (|o, v| o.reach_mm = v, &[100., 2000., f64::NAN]),
            (|o, v| o.samples = v, &[0., f64::NAN]),
        ];
        for (change, values) in bad {
            for &v in values {
                let mut opts = old.clone();
                change(&mut opts, v);
                assert!(!opts.valid(), "{opts:?}");
            }
        }
    }

    #[test]
    fn the_keys_of_the_second_package_are_off_by_default() {
        let old = r#"{"threads":4,"cell_s":82,"run_s":82,"cap_s":18,"keep_s":6,"gap_mm":1.01}"#;
        let old: PeriodOptions = serde_json::from_str(old).unwrap();
        assert_eq!((old.tile_s, old.size_cuts, old.dense), (0., 0, DENSE));
        let new = PeriodOptions {
            tile_s: 4.,
            size_cuts: 5,
            dense: 0.9,
            ..old
        };
        assert!(new.valid());
        type Change = fn(&mut PeriodOptions, f64);
        let bad: [(Change, &[f64]); 6] = [
            (|o, v| o.tile_s = v, &[-1., 20.6, f64::NAN]),
            // A tile goes with one long search and with no other tile.
            (|o, v| o.starts = v as usize, &[2.]),
            (|o, v| o.run_s = v, &[41.]),
            (|o, v| o.from_tile = v > 0., &[1.]),
            (|o, v| o.size_cuts = v as usize, &[9.]),
            (|o, v| o.dense = v, &[0., 0.69, 0.96, f64::NAN]),
        ];
        for (change, values) in bad {
            for &v in values {
                let mut opts = new.clone();
                change(&mut opts, v);
                assert!(!opts.valid(), "{opts:?}");
            }
        }
    }

    #[test]
    fn the_numbers_for_a_cell_leave_the_ends_alone() {
        let new = PeriodOptions {
            patience: 35,
            strikes: 1,
            quit_behind: true,
            samples: 0.35,
            explore: 0.9,
            step: 0.002,
            spread: 0.5,
            raise: 0.3,
            decay: 0.9,
            keep: 2,
            coarse: 2.,
            ..Default::default()
        };
        assert!(new.valid());
        let all = |r: Rules| {
            let long = (r.patience, r.strikes, r.quit_behind, r.samples);
            let rest = [r.explore, r.step, r.spread, r.raise, r.decay];
            (long, rest, r.keep, r.fine)
        };
        let plain = ((PATIENCE, STRIKES, false, [NEAR, ANYWHERE]), 3, FINE);
        let short = (35, 1, true, [14, 28]);
        let (long, rest, keep, fine) = all(Rules::new(&PeriodOptions::default(), true));
        assert_eq!((long, keep, fine), plain);
        assert_eq!(rest, [EXPLORE, STEP, SPREAD, RAISE, DECAY]);
        let (long, rest, keep, fine) = all(Rules::new(&new, true));
        assert_eq!((long, keep, fine), (short, 2, [0.04, 0.002]));
        assert_eq!(rest, [0.9, 0.002, 0.5, 0.3, 0.9]);
        let (long, _, keep, fine) = all(Rules::new(&new, false));
        assert_eq!((long, keep, fine), plain);
        let quick = PeriodOptions {
            quick_ends: true,
            quick_moves: true,
            ..new
        };
        assert!(!Rules::new(&new, true).quick);
        // This one acts on both, whatever `quick_ends` says.
        for ends in [false, true] {
            let moves = PeriodOptions {
                quick_ends: ends,
                quick_moves: true,
                ..Default::default()
            };
            assert!(Rules::new(&moves, false).quick && Rules::new(&moves, true).quick);
        }
        let (long, rest, keep, fine) = all(Rules::new(&quick, false));
        assert_eq!((long, keep, fine), (short, 3, FINE));
        assert_eq!(rest, [EXPLORE, STEP, SPREAD, RAISE, DECAY]);
    }

    #[test]
    fn more_work_per_move_is_for_the_cell_only() {
        let more = PeriodOptions {
            patience: 200,
            samples: 1.5,
            ..Default::default()
        };
        assert!(more.valid());
        let numbers = |opts: &PeriodOptions, cell| {
            let rules = Rules::new(opts, cell);
            (rules.patience, rules.samples)
        };
        assert_eq!(numbers(&more, true), (200, [60, 120]));
        assert_eq!(numbers(&more, false), (PATIENCE, [40, 80]));
        let both = PeriodOptions {
            quick_ends: true,
            ..more.clone()
        };
        assert_eq!(numbers(&both, false), (200, [60, 120]));
        let most = |samples| PeriodOptions {
            samples,
            ..more.clone()
        };
        assert!(most(2.).valid());
        assert!(!most(2.01).valid() && !most(2.5).valid() && !most(f64::NAN).valid());
    }

    #[test]
    fn only_strips_out_of_reach_of_the_squeeze_leave_it_no_time() {
        // Sets of 400 mm. The ends add 15 to 95 mm to a strip.
        assert!(
            needs_press(6000., 800.),
            "15 sets and their ends are too long"
        );
        assert!(needs_press(6050., 800.), "that much is left with 15 sets");
        assert!(
            !needs_press(6200., 800.),
            "15 sets fit, and 16 are far too long"
        );
        assert!(needs_press(6390., 800.), "16 sets are a little too long");
        // The other way round, for all lengths of the ends and of the last steps.
        for k in 0..2000 {
            let period = 500. + k as f64;
            if needs_press(6000., period) {
                continue;
            }
            for ends in [15., 40., 70., 95.] {
                for less in [0., 0.001, 0.003, 0.005] {
                    let long = |m: f64| 0.5 * period * (1. - less) * m + ends - 6000.;
                    let over = (0..60).map(|m| long(f64::from(m)));
                    assert!(!{ over }.any(|d| d > 0. && d < 30.), "{period}");
                }
            }
        }
        let rest = |sheet| {
            let mut team = Team::new(Instant::now());
            team.rest = Some(Rest {
                seconds: 8.,
                sheet,
                given: OnceLock::new(),
            });
            team
        };
        let team = rest(6200.);
        assert_eq!(team.member(0).more(800.), 8.);
        // The first answer counts for all threads, whatever they found meanwhile.
        assert_eq!(team.member(3).more(827.), 8.);
        assert_eq!(rest(6000.).member(1).more(800.), 0.);
        assert_eq!(Team::new(Instant::now()).member(0).more(800.), 0.);
    }

    /// The measure as the first study had it: every sample of both outlines, and all
    /// pieces in their order. The quick one must give the same to the last digit.
    mod plain {
        use super::*;

        fn distances(a: &Form, g: &Group, (s, c): (f32, f32), t: [f32; 2]) -> Block {
            let f = &a.field;
            let (s, c) = (s * f.inv, c * f.inv);
            let (ox, oy) = ((t[0] - f.lo[0]) * f.inv, (t[1] - f.lo[1]) * f.inv);
            std::array::from_fn(|k| {
                let (u, v) = (c * g.x[k] - s * g.y[k] + ox, s * g.x[k] + c * g.y[k] + oy);
                let (u, v) = (if u > 0. { u } else { 0. }, if v > 0. { v } else { 0. });
                f.at(u.min(f.hi[0]), v.min(f.hi[1]))
            })
        }

        fn clears(a: &Form, rim: &Rim, rot: (f32, f32), t: [f32; 2], gap: f32) -> bool {
            let f = &a.field;
            let (s, c) = (rot.0 * f.inv, rot.1 * f.inv);
            let (ox, oy) = ((t[0] - f.lo[0]) * f.inv, (t[1] - f.lo[1]) * f.inv);
            rim.groups.iter().all(|g| {
                let [x, y] = g.center;
                let (u, v) = (c * x - s * y + ox, s * x + c * y + oy);
                if u < 0. || u > f.hi[0] || v < 0. || v > f.hi[1] {
                    return true;
                }
                let d = f.near(u, v) - gap;
                let open = d < g.reach + NODE_MM;
                d >= -g.reach - NODE_MM
                    && (!open || distances(a, g, rot, t).iter().all(|&d| d >= gap))
            })
        }

        fn touch(a: &Form, p: &Pose, b: &Form, q: &Pose, gap: f64) -> f64 {
            let (dx, dy) = (q.x - p.x, q.y - p.y);
            let ((ps, pc), (qs, qc)) = (p.rot, q.rot);
            let rot = ((pc * qs - ps * qc) as f32, (pc * qc + ps * qs) as f32);
            let t = [(pc * dx + ps * dy) as f32, (pc * dy - ps * dx) as f32];
            let gap = gap as f32;
            let soft = SOFT * a.diameter.max(b.diameter);
            let back = [(-qc * dx - qs * dy) as f32, (qs * dx - qc * dy) as f32];
            if clears(a, &b.rim, rot, t, gap) && clears(b, &a.rim, (-rot.0, rot.1), back, gap) {
                return 0.;
            }
            let sum = a.depth(b, rot, t, [0.5 * gap, soft], f32::INFINITY);
            f64::from(std::f32::consts::PI * sum + soft * soft).sqrt()
        }

        fn repeats(
            pack: &Pack,
            i: usize,
            (p, a): (&Pose, &Box4),
            j: usize,
            (q, b): (&Pose, &Box4),
            own: bool,
        ) -> f64 {
            let gap = pack.gap + pack.extra[i * pack.kind.len() + j];
            if b[2] >= a[3] + gap || b[3] <= a[2] - gap {
                return 0.;
            }
            let meet = |q: &Pose| touch(pack.form(i), p, pack.form(j), q, gap);
            if !pack.cell {
                let apart = b[0] >= a[1] + gap || b[1] <= a[0] - gap;
                return if apart { 0. } else { meet(q) };
            }
            let mut k = ((a[0] - gap - b[1]) / pack.length).ceil();
            let mut sum = 0.;
            while k <= (a[1] + gap - b[0]) / pack.length {
                if !own || k != 0. {
                    sum += meet(&moved(q, k * pack.length, 0.));
                }
                k += 1.;
            }
            sum
        }

        pub fn cost(pack: &Pack, i: usize, p: &Pose) -> f64 {
            let n = pack.kind.len();
            let a = pack.form(i).bounds(p);
            let mut sum = pack.out_weight[i] * pack.outside(i, &a);
            for j in 0..n {
                let v = if j != i {
                    let (q, b) = (&pack.pose[j], &pack.bounds[j]);
                    let own = repeats(pack, i, (p, &a), j, (q, b), false);
                    match pack.cell {
                        true => {
                            own + repeats(
                                pack,
                                i,
                                (p, &a),
                                j,
                                (&pack.twin[j].0, &pack.twin[j].1),
                                false,
                            )
                        }
                        false => own,
                    }
                } else if pack.cell {
                    let (twin, b) = (turned(p, pack.height), flipped(&a, pack.height));
                    0.5 * repeats(pack, i, (p, &a), i, (p, &a), true)
                        + repeats(pack, i, (p, &a), i, (&twin, &b), false)
                } else {
                    0.
                };
                if v > 0. {
                    sum += v * pack.weight[i * n + j] * pack.scale[i * n + j];
                }
            }
            sum
        }
    }

    #[test]
    fn the_quick_cost_has_every_digit_of_the_plain_one() {
        for text in [MIXED, BRICKS] {
            with(text, &PeriodOptions::default(), |search| {
                let (mut stopped, mut walks) = (0, 0);
                for seed in 0..60 {
                    let mut rng = Rng::new(900 + seed);
                    let cell = seed % 3 > 0;
                    let set = random_set(search, seed);
                    let n = set.len();
                    // Short enough that long pieces meet their own repeats.
                    let length = 180. + 700. * rng.unit();
                    let mut pack = Pack::new(search, set, n, cell, length, seed);
                    pack.rules.quick = seed % 2 == 0;
                    pack.measure_all();
                    for i in 0..n {
                        for j in i..n {
                            let weight = if rng.unit() < 0.1 {
                                0.
                            } else {
                                1. + 9. * rng.unit()
                            };
                            let extra = if rng.unit() < 0.2 {
                                0.3 * rng.unit()
                            } else {
                                0.
                            };
                            for k in [i * n + j, j * n + i] {
                                pack.weight[k] = if i == j { weight.max(1.) } else { weight };
                                pack.extra[k] = extra;
                                pack.most_extra = pack.most_extra.max(extra);
                            }
                        }
                    }
                    for _ in 0..40 {
                        let i = rng.below(n);
                        let near = (rng.unit() < 0.5).then_some(pack.bounds[i]);
                        let Some(mut p) = pack.sample(i, near) else {
                            continue;
                        };
                        let want = plain::cost(&pack, i, &p);
                        assert_eq!(pack.cost(i, &p, f64::INFINITY).to_bits(), want.to_bits());
                        let limit = want * (0.2 + 1.6 * rng.unit());
                        let got = pack.cost(i, &p, limit);
                        if want >= limit {
                            assert!(got >= limit, "{got} {limit} {want}");
                            stopped += 1;
                        } else {
                            assert_eq!(got.to_bits(), want.to_bits());
                        }
                        // What a descent remembers from step to step changes nothing.
                        let beat = if rng.unit() < 0.5 {
                            f64::INFINITY
                        } else {
                            want * rng.unit()
                        };
                        let v = pack.descend(i, &mut p, want, [30., 0.3], [0.1, 0.002], beat);
                        assert_eq!(v.to_bits(), plain::cost(&pack, i, &p).to_bits());
                        assert!(v <= want);
                        walks += usize::from(v < want && v > 0.);
                    }
                }
                assert!(stopped > 300 && walks > 300, "{stopped} {walks}");
            });
        }
    }

    /// Move pieces and take their copies, or take the copies and move them: with
    /// two cuts that is the same, with one it is not.
    #[test]
    fn two_cuts_move_a_piece_and_its_copy_alike() {
        for cut_sparse in [0., 0.7, 1.] {
            for cut_both in [true, false] {
                let opts = PeriodOptions {
                    cut_both,
                    cut_sparse,
                    ..Default::default()
                };
                with(MIXED, &opts, |search| {
                    let mut worst: f64 = 0.;
                    for seed in 0..40 {
                        let set = random_set(search, seed);
                        let height = search.inst.w;
                        let copies = set.iter().map(|(t, p)| (*t, turned(p, height)));
                        let (n, all) = (set.len(), set.iter().copied().chain(copies).collect());
                        // Another seed, or the first cut goes right through a piece.
                        let mut pack = Pack::new(search, all, 2 * n, true, 900., 100 + seed);
                        let old: Vec<_> = pack.pose.iter().map(|p| p.x).collect();
                        pack.shorten(9.);
                        assert_eq!(pack.length, 891.);
                        for (i, old) in old.iter().enumerate() {
                            let by = old - pack.pose[i].x;
                            let steps = if cut_both {
                                [0., 4.5, 9.]
                            } else {
                                [0., 9., 9.]
                            };
                            assert!(steps.iter().any(|s| (by - s).abs() < 1e-9), "{by}");
                        }
                        for i in 0..n {
                            let copy = turned(&pack.pose[i], height);
                            let d = copy.x - pack.pose[n + i].x;
                            worst = worst.max((d - (d / 891.).round() * 891.).abs());
                            assert_eq!(copy.y, pack.pose[n + i].y);
                        }
                    }
                    assert_eq!(worst < 1e-9, cut_both, "off by {worst}");
                });
            }
        }
    }

    #[test]
    fn cuts_go_through_the_emptiest_columns() {
        for cut_both in [true, false] {
            let opts = PeriodOptions {
                cut_both,
                cut_sparse: 1.,
                ..Default::default()
            };
            with(MIXED, &opts, |search| {
                let mut pack = Pack::new(search, random_set(search, 3), 9, true, 900., 3);
                // Poses may lie outside the cell when they are measured.
                pack.pose[0].x += 900.;
                pack.pose[1].x -= 1800.;
                let empty = pack.empty();
                let wide = 900. / COLUMNS as f64;
                const STEP: f64 = 0.5;
                let all: Vec<_> = (0..9).flat_map(|i| outlines(&pack, i)).collect();
                for (k, &empty) in empty.iter().enumerate() {
                    let x = (k as f64 + 0.5) * wide;
                    let mut filled = 0.;
                    // The piece may stand outside the height here, so look further.
                    let near = |o: &&Vec<Point>| o.iter().any(|v| (v[0] - x).abs() < 250.);
                    for outline in all.iter().filter(near) {
                        let ys = (0..2400).map(|j| -400. + (j as f64 + 0.5) * STEP);
                        filled += ys.filter(|&y| geom::contains(outline, [x, y])).count() as f64;
                    }
                    let want = 400. - filled * STEP;
                    assert!((empty - want).abs() < 3., "column {k}: {empty} {want}");
                }
                let mut order: Vec<_> = (0..COLUMNS).collect();
                order.sort_by(|&a, &b| empty[b].total_cmp(&empty[a]));
                let mut seen = [0; COLUMNS];
                for _ in 0..60 * EMPTIEST {
                    seen[(pack.place_to_cut() / wide) as usize] += 1;
                }
                assert!(order[..EMPTIEST].iter().all(|&k| seen[k] > 20));
                assert!(order[EMPTIEST..].iter().all(|&k| seen[k] == 0));
                assert!(pack.work.sparse > 0.);
            });
        }
        // Without the key there is one random number per cut, as before.
        with(MIXED, &PeriodOptions::default(), |search| {
            let mut pack = Pack::new(search, random_set(search, 3), 9, true, 900., 3);
            assert_eq!(pack.place_to_cut(), Rng::new(3).unit() * 900.);
            assert_eq!(pack.work, Work::default());
        });
    }

    #[test]
    fn a_rebuild_refills_a_hole_and_leaves_all_other_pieces() {
        let opts = PeriodOptions {
            rebuild: 1.,
            ..Default::default()
        };
        with(MIXED, &opts, |search| {
            for seed in 0..12 {
                let mut set = random_set(search, seed);
                set.iter_mut().for_each(|x| x.1.y = 100. + 0.5 * x.1.y);
                let mut pack = Pack::new(search, set, 9, true, 900., seed);
                let all: Vec<_> = (0..9).flat_map(|i| outlines(&pack, i)).collect();
                let room = |[x, y]: Point| {
                    let far = |o: &Vec<Point>| geom::circle_polygon_distance([x, y], 0., o);
                    all.iter().map(far).fold(y.min(400. - y), f64::min)
                };
                let holes = pack.holes();
                assert_eq!(holes.len(), HOLES);
                for (at, r) in &holes {
                    assert!((room(*at) - r).abs() < 1., "{} {r}", room(*at));
                }
                let best = (0..=45).flat_map(|i| (1..40).map(move |j| [i, j]));
                let best = best.map(|at| room(at.map(|k| k as f64 * 10.)));
                assert!(best.fold(0., f64::max) < holes[0].1 + 1.);
                for (k, (a, r)) in holes.iter().enumerate() {
                    for (b, s) in &holes[..k] {
                        for b in [*b, [-b[0], 400. - b[1]]] {
                            let near = |n: i32| {
                                (a[0] - b[0] + 900. * f64::from(n)).hypot(a[1] - b[1]) >= r + s
                            };
                            assert!((-2..=2).all(near), "two holes overlap");
                        }
                    }
                }

                let allowed: Vec<_> = holes.iter().map(|h| pack.closest(h.0, TAKEN[1])).collect();
                let old = pack.pose.clone();
                pack.swap();
                let same = |i: &usize| {
                    let (p, q) = (&old[*i], &pack.pose[*i]);
                    (p.x, p.y, p.a) == (q.x, q.y, q.a)
                };
                let moved: Vec<_> = (0..9).filter(|i| !same(i)).collect();
                assert!((TAKEN[0]..=TAKEN[1]).contains(&moved.len()));
                assert!(allowed.iter().any(|a| moved.iter().all(|i| a.contains(i))));
                assert_eq!((pack.work.swaps, pack.work.rebuilds), (1, 1));
            }
        });
    }

    #[test]
    fn pieces_are_put_down_past_those_that_still_wait() {
        with(MIXED, &PeriodOptions::default(), |search| {
            // All in one place, and there is room enough for every one of them.
            let set = random_set(search, 1);
            let set = set.iter().map(|x| (x.0, Pose::new(300., 200., 0.)));
            let mut pack = Pack::new(search, set.collect(), 9, true, 3000., 1);
            pack.put_down((0..9).collect(), false);
            assert_eq!(pack.measure_all(), 0.);
        });
    }

    #[test]
    fn small_pieces_come_after_the_large_ones() {
        let opts = PeriodOptions {
            big_first: 0.25,
            ..Default::default()
        };
        let cancel = AtomicBool::new(false);
        let after = |s: f64| Clock {
            end: Instant::now() + Duration::from_secs_f64(s),
            cancel: &cancel,
        };
        with(BRICKS, &opts, |search| {
            let floor = 2. * search.inst.set_area() / (DENSE * 420.);
            let team = Team::new(after(60.).end);
            let (begin, clock) = (Instant::now(), after(20.));
            let set: Vec<_> = random_set(search, 1);
            let pack = search.large_first(&set, 1, begin, &clock).unwrap();
            // Bricks alone reach that length long before their time is over.
            assert!(
                (pack.length - floor).abs() < 1e-9,
                "{} {floor}",
                pack.length
            );
            assert!(begin.elapsed().as_secs_f64() < 5.);
            assert_eq!(pack.kind, set.iter().map(|x| x.0).collect::<Vec<_>>());
            assert_eq!((pack.floor, pack.grow), (0., GROW[1]));

            let cell = search.cell(1, after(4.), &team.member(0)).unwrap();
            let mut pack = Pack::new(search, cell.1, set.len(), true, cell.0, 1);
            assert_eq!(pack.measure_all(), 0.);
            assert!(pack.keeps_gap());
        });
        // Every piece is large here.
        let equal = BRICKS.replace("40", "140");
        with(&equal, &opts, |search| {
            let set = random_set(search, 1);
            assert!(
                search
                    .large_first(&set, 1, Instant::now(), &after(5.))
                    .is_none()
            );
        });
        with(BRICKS, &PeriodOptions::default(), |search| {
            let set = random_set(search, 1);
            assert!(
                search
                    .large_first(&set, 1, Instant::now(), &after(5.))
                    .is_none()
            );
        });
    }

    #[test]
    fn the_large_pieces_stop_at_the_density_of_the_options() {
        let cancel = AtomicBool::new(false);
        for dense in [DENSE, 0.9] {
            let opts = PeriodOptions {
                big_first: 0.25,
                dense,
                ..Default::default()
            };
            with(BRICKS, &opts, |search| {
                let clock = Clock {
                    end: Instant::now() + Duration::from_secs(40),
                    cancel: &cancel,
                };
                let set = random_set(search, 1);
                let pack = search.large_first(&set, 1, Instant::now(), &clock).unwrap();
                let least = 2. * search.inst.set_area() / (dense * search.inst.w);
                assert!((pack.length - least).abs() < 1e-9, "{dense}");
                // Only the large pieces stop there.
                assert_eq!(pack.floor, 0.);
            });
        }
    }

    /// The types come from small to large, so an order by size is not theirs.
    const THREE_SIZES: &str = r#"{"L":3000,"W":420,"pieces":[
        {"id":"s","quantity":5,"vertices":[[0,0],[40,0],[40,40],[0,40]]},
        {"id":"m","quantity":2,"vertices":[[0,0],[80,0],[80,70],[0,70]]},
        {"id":"l","quantity":3,"vertices":[[0,0],[140,0],[140,100],[0,100]]}]}"#;

    #[test]
    fn groups_by_size_have_as_many_pieces_as_counted_by_hand() {
        // Three pieces of 14000 mm2, two of 5600 and five of 1600. The cuts lie at
        // 7000, 3500, 1750, 875 and 437.5 mm2: the third one adds no piece to the
        // second one, and from the fourth one on nothing is left out.
        with(THREE_SIZES, &PeriodOptions::default(), |search| {
            let kinds = random_set(search, 1).into_iter().map(|x| x.0);
            let mut areas: Vec<_> = kinds.map(|t| search.shapes[t].area).collect();
            areas.sort_by(|a, b| b.total_cmp(a));
            assert_eq!(stages(&areas, 5), [3, 5]);
            assert_eq!(stages(&areas, 1), [3]);
        });
        let areas = [16., 16., 9., 8., 7.9, 4., 2., 1., 0.4];
        assert_eq!(stages(&areas, 5), [4, 6, 7, 8]);
        assert_eq!(stages(&areas, 8), [4, 6, 7, 8]);
        assert_eq!(stages(&areas, 2), [4, 6]);
        assert!(stages(&[5.; 4], 5).is_empty());
    }

    #[test]
    fn groups_by_size_come_back_in_the_order_of_the_types() {
        let opts = PeriodOptions {
            big_first: 0.5,
            size_cuts: 5,
            dense: 0.8,
            ..Default::default()
        };
        assert!(opts.valid());
        let cancel = AtomicBool::new(false);
        let clock = |begin: Instant, s: f64| Clock {
            end: begin + Duration::from_secs_f64(s),
            cancel: &cancel,
        };
        with(THREE_SIZES, &opts, |search| {
            let set = random_set(search, 1);
            let n = set.len();
            // The second time the first stage is over before it begins, and the
            // next one goes on with what there is.
            for late in [0., 4.] {
                let begin = Instant::now() - Duration::from_secs_f64(late);
                let end = clock(begin, 20.);
                let mut pack = search.large_first(&set, 1, begin, &end).unwrap();
                assert_eq!(pack.kind, set.iter().map(|x| x.0).collect::<Vec<_>>());
                assert_eq!((pack.floor, pack.grow), (0., GROW[1]));
                assert!(pack.length >= search.floor() - 1e-9);
                // All but the last group stand clean, each piece at its own place.
                pack.measure_all();
                for (i, j) in (5..n).flat_map(|i| (5..n).map(move |j| (i, j))) {
                    assert_eq!(pack.clash[i * n + j], 0., "{i} {j}");
                }
            }
        });
    }

    #[test]
    fn a_cell_without_groups_or_time_for_them_starts_at_random() {
        let cancel = AtomicBool::new(false);
        let after = |s: f64| Clock {
            end: Instant::now() + Duration::from_secs_f64(s),
            cancel: &cancel,
        };
        let opts = |big_first| PeriodOptions {
            big_first,
            size_cuts: 5,
            ..Default::default()
        };
        // Every piece has the same size, or the time is over before the last stage.
        let equal = THREE_SIZES.replace("140", "40").replace("100", "40");
        let equal = equal.replace("80", "40").replace("70", "40");
        for (text, opts, late) in [
            (equal.as_str(), opts(0.25), 0),
            (THREE_SIZES, opts(1e-9), 1),
        ] {
            assert!(opts.valid());
            with(text, &opts, |search| {
                let (begin, clock) = (Instant::now(), after(3.));
                let set = random_set(search, 1);
                assert!(search.large_first(&set, 1, begin, &clock).is_none());
                assert_eq!(search.work.lock().unwrap().late_starts, late);
                let team = Team::new(after(60.).end);
                let cell = search.cell(1, clock, &team.member(0)).unwrap();
                assert_eq!(cell.2, Origin::default());
                let mut pack = Pack::new(search, cell.1, set.len(), true, cell.0, 1);
                assert_eq!(pack.measure_all(), 0.);
            });
        }
    }

    #[test]
    fn half_of_the_threads_take_the_second_cell_once() {
        let begin = Instant::now();
        let at = |ms: u64| begin + Duration::from_millis(ms);
        let team = Team::new(begin).with_second(4, 0.2, at(1200));
        let all: Vec<_> = (0..4).map(|i| team.member(i)).collect();
        let from = |length: f64, begun| {
            let origin = Origin {
                begun,
                second: false,
            };
            (length, vec![Pose::new(length, 0., 0.)], origin)
        };
        let cell = |length: f64| from(length, Begun::Tile);
        let mut best = [cell(12.), cell(10.), cell(13.), from(11., Begun::Large)];
        let round = |best: &mut [Layout; 4]| {
            let new: Vec<_> = all.iter().zip(best).map(|(m, b)| m.trade(b)).collect();
            new
        };
        round(&mut best);
        round(&mut best);
        assert_eq!(best.each_ref().map(|b| b.0), [10.; 4]);
        // Progress starts the wait again.
        thread::sleep(Duration::from_millis(150));
        best[0] = cell(9.);
        round(&mut best);
        thread::sleep(Duration::from_millis(100));
        round(&mut best);
        assert!(!team.has_split());
        assert_eq!(best.each_ref().map(|b| b.0), [9.; 4]);
        assert!(!all[2].beats(8.9) && all[2].beats(9.));

        // The second best cell of the start is the one with length 11.
        thread::sleep(Duration::from_millis(150));
        all[1].trade(&mut best[1]);
        assert!(team.has_split() && all[2].beats(8.9), "time to change over");
        assert_eq!(round(&mut best), [false, false, true, true]);
        assert_eq!(best.each_ref().map(|b| b.0), [9., 9., 11., 11.]);
        assert_eq!(best[3].1[0].x, 11.);
        // What a cell came from goes along with it.
        assert_eq!(
            best.each_ref().map(|b| b.2.second),
            [false, false, true, true]
        );
        assert_eq!(
            (best[0].2.begun, best[2].2.begun),
            (Begun::Tile, Begun::Large)
        );
        assert!(!all[2].beats(10.9) && all[2].beats(11.) && all[0].beats(9.));
        (best[3].0, best[3].1) = (8.5, cell(8.5).1);
        round(&mut best);
        round(&mut best);
        assert_eq!(best.each_ref().map(|b| b.0), [9., 9., 8.5, 8.5]);
        // It happens once, no matter how long nothing gets shorter.
        thread::sleep(Duration::from_millis(250));
        round(&mut best);
        assert_eq!(best.each_ref().map(|b| b.0), [9., 9., 8.5, 8.5]);
        assert!(
            Instant::now() < at(1200),
            "this machine is too slow for the test"
        );

        // In the end all go on from the shorter one of both.
        thread::sleep(at(1250) - Instant::now());
        round(&mut best);
        round(&mut best);
        assert_eq!(best.each_ref().map(|b| b.0), [8.5; 4]);
        assert!(best.iter().all(|b| b.2.second && b.2.begun == Begun::Large));
    }

    #[test]
    fn a_tile_and_its_copy_are_a_cell_to_start_from() {
        // One set in the plain solver's frame: four bricks in a column.
        let place = |k: usize| Placement {
            type_idx: 0,
            set_id: 1,
            theta: 0.,
            tx: 70.,
            ty: 2. + 101.01 * k as f64,
        };
        let text = BRICKS.replace(r#""quantity":6"#, r#""quantity":1"#);
        let mut tile = Solution {
            placements: (0..4).map(place).collect(),
        };
        tile.placements.insert(
            2,
            Placement {
                type_idx: 1,
                set_id: 1,
                theta: 0.,
                tx: 271.01,
                ty: 200.,
            },
        );
        let opts = PeriodOptions {
            threads: 2,
            cell_s: 0.6,
            run_s: 0.6,
            cap_s: 0.5,
            from_tile: true,
            ..Default::default()
        };
        let period = 2. * (241.01 + TILE_GAP_MM);
        with(&text, &opts, |search| {
            let (length, set, _) = from_tile(search.shapes, search.forms, &tile);
            assert!((length - period).abs() < 1e-9);
            assert_eq!(set.iter().map(|x| x.0).collect::<Vec<_>>(), [0, 0, 0, 0, 1]);
            let mut pack = Pack::new(search, set, 5, true, length, 1);
            assert!(pack.measure_all() < 1e-3 || pack.keeps_gap());

            let cancel = AtomicBool::new(false);
            let clock = Clock {
                end: Instant::now() + Duration::from_secs(20),
                cancel: &cancel,
            };
            let (inst, shapes) = (search.inst, search.shapes);
            let repeat = find(inst, shapes, &opts, Some(&tile), 1, clock).unwrap();
            assert!(repeat.period() <= period * GROW[1]);
            let m = repeat.count(inst.l);
            let (_, placed) = repeat.strip(m).unwrap();
            let layout = checked(inst, number(inst, shapes, &placed)).unwrap();
            assert_eq!(layout.0, m);
        });
    }

    #[test]
    fn a_tile_of_its_own_is_a_clean_cell() {
        let opts = PeriodOptions {
            threads: 2,
            ..Default::default()
        };
        let cancel = AtomicBool::new(false);
        with(THREE_SIZES, &opts, |search| {
            let clock = Clock {
                end: Instant::now() + Duration::from_secs(2),
                cancel: &cancel,
            };
            let (period, set, origin) = search.tile(1, clock).unwrap();
            assert_eq!(origin.begun, Begun::Tile);
            let kinds = |set: &[(usize, Pose)]| set.iter().map(|x| x.0).collect::<Vec<_>>();
            assert_eq!(kinds(&set), kinds(&random_set(search, 1)));
            // The edges are straight and half a gap away.
            let boxes = set.iter().map(|(t, p)| search.forms[*t].bounds(p));
            let boxes: Vec<_> = boxes.collect();
            let lo = boxes.iter().fold(f64::INFINITY, |lo, b| lo.min(b[0]));
            let hi = boxes.iter().fold(0., |hi: f64, b| hi.max(b[1]));
            assert!((lo - 0.5 * TILE_GAP_MM).abs() < 1e-9);
            assert!((hi - 0.5 * (period - TILE_GAP_MM)).abs() < 1e-9);
            let least = 2. * search.inst.set_area() / search.inst.w;
            assert!(period > least && period < 1.4 * least, "{period} {least}");
            let mut pack = Pack::new(search, set, 10, true, period, 1);
            pack.measure_all();
            assert!(pack.keeps_gap());
        });
    }

    #[test]
    fn threads_with_a_tile_and_with_groups_share_their_cells() {
        let cancel = AtomicBool::new(false);
        // The last tile has no time, so all threads start without one.
        for (threads, tile_s, tiles) in [(4, 0.5, 2), (2, 0.5, 1), (2, 0.01, 1), (2, 1e-6, 0)] {
            let opts = PeriodOptions {
                threads,
                cell_s: 3.,
                run_s: 3.,
                cap_s: 0.8,
                big_first: 0.25,
                size_cuts: 5,
                tile_s,
                ..Default::default()
            };
            assert!(opts.valid());
            with(THREE_SIZES, &opts, |search| {
                let clock = Clock {
                    end: Instant::now() + Duration::from_secs(20),
                    cancel: &cancel,
                };
                let (inst, shapes) = (search.inst, search.shapes);
                let repeat = find(inst, shapes, &opts, None, 1, clock).unwrap();
                let starts = repeat.work.tile_starts;
                assert_eq!(starts > 0, repeat.tile_mm.is_some());
                assert!(starts > 0 || repeat.origin.begun != Begun::Tile);
                let large_s = repeat.work.large_s;
                assert!(large_s > 0. && large_s < 0.25 * (3. - tile_s) + 0.5);
                // Ten milliseconds may be enough for a tile or not.
                assert!(starts == tiles || tile_s == 0.01 && starts == 0);
                let m = repeat.count(inst.l);
                let (_, placed) = repeat.strip(m).unwrap();
                let layout = checked(inst, number(inst, shapes, &placed)).unwrap();
                assert_eq!(layout.0, m);
            });
        }
    }

    #[test]
    fn a_cell_with_all_keys_keeps_the_gap_and_reports_its_work() {
        let off = PeriodOptions {
            threads: 4,
            cell_s: 4.,
            run_s: 4.,
            cap_s: 1.,
            ..Default::default()
        };
        let on = PeriodOptions {
            cut_both: true,
            cut_sparse: 0.7,
            rebuild: 0.7,
            big_first: 0.25,
            second_cell: true,
            ..off.clone()
        };
        let quick = PeriodOptions {
            quick_moves: true,
            quick_polish: true,
            ..off.clone()
        };
        for (opts, keys) in [(&off, false), (&on, true), (&quick, false)] {
            assert!(opts.valid());
            with(MIXED, opts, |search| {
                let cancel = AtomicBool::new(false);
                let clock = Clock {
                    end: Instant::now() + Duration::from_secs(30),
                    cancel: &cancel,
                };
                let (inst, shapes) = (search.inst, search.shapes);
                let repeat = find(inst, shapes, opts, None, 1, clock).unwrap();
                let m = repeat.count(inst.l);
                let (_, placed) = repeat.strip(m).unwrap();
                let layout = checked(inst, number(inst, shapes, &placed)).unwrap();
                assert_eq!(layout.0, m);
                let work = repeat.work;
                assert!(work.shortened > 0 && work.swaps >= work.rebuilds);
                assert_eq!(work.rebuilds > 0, keys);
                assert_eq!(work.rebuild > 0., keys);
                assert_eq!(work.sparse > 0., keys);
                assert!(work.sparse < 1. && work.rebuild < 1.);
                assert!(keys || !work.second_cell);
            });
        }
    }

    #[test]
    fn a_cell_that_cannot_stand_upright_is_no_cell() {
        let inst = parse_instance(
            r#"{"L":900,"W":100,"pieces":[{"id":"s","quantity":1,"vertices":[[0,0],[150,0],[150,150],[0,150]]}]}"#,
        );
        // Such an input may already be refused when it is read.
        let Ok(inst) = inst else { return };
        let shapes = shape::prepare(&inst, &CadOptions::default(), 1);
        let cancel = AtomicBool::new(false);
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(5),
            cancel: &cancel,
        };
        let opts = PeriodOptions {
            cell_s: 1.,
            ..Default::default()
        };
        assert!(find(&inst, &shapes, &opts, None, 1, clock).is_none());
    }
}
