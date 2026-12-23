//! Simulated annealing that removes overlap from a strip pressed onto the
//! sheet. Overlaps are allowed on the way. Only an exact check accepts.
use super::{
    Rng,
    build::{Strip, number},
    shape::{Outline, Pose, Shape, pen},
};
use crate::{Instance, Solution};
use serde::Deserialize;
use std::{
    f64::consts::{FRAC_PI_2, PI},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};

const HOT_SHARE: f64 = 0.6;
const MOVE_SHARE: f64 = 0.6;
const TURN_SHARE: f64 = 0.33;
const FLIP_SHARE: f64 = 0.03;
/// Step control: this pair settles near 44 % accepted moves.
const STEP_UP: f64 = 1.01;
const STEP_DOWN: f64 = 1. / 1.0079;
const MOVE_START_MM: f64 = 5.;
const MOVE_RANGE_MM: (f64, f64) = (0.01, 60.);
const TURN_START: f64 = 0.02;
const TURN_RANGE: (f64, f64) = (1e-5, 0.6);
/// Steps between two looks at the clock and the list of violating pieces.
const REFRESH: u64 = 128;
/// Steps between full recounts, which drop accumulated rounding.
const RECOUNT: u64 = 1 << 17;
/// Extra rounds with a larger gap when the exact check still fails.
const REPAIR_ROUNDS: usize = 5;
const REPAIR_SECS: f64 = 6.;
/// The strict validator asks for the same clearance.
pub const STRICT_GAP_MM: f64 = 1.00001;

/// The `anneal` section of an experiment config.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(non_snake_case)]
pub struct AnnealOptions {
    pub gap_mm: f64,
    pub gap_step_mm: f64,
    pub T0_mm: Vec<f64>,
    pub T1_mm: f64,
}

impl Default for AnnealOptions {
    fn default() -> Self {
        Self {
            gap_mm: 1.12,
            gap_step_mm: 0.08,
            T0_mm: vec![0.05, 0.12, 0.25, 0.5],
            T1_mm: 0.02,
        }
    }
}

struct State<'a> {
    inst: &'a Instance,
    shapes: &'a [Shape],
    types: Vec<usize>,
    poses: Vec<Pose>,
    gap: f64,
    /// Overlapping partners of each piece with their depth.
    pairs: Vec<Vec<(u32, f64)>>,
    wall: Vec<f64>,
    /// Centers and radii as plain columns for the neighbor scan.
    x: Vec<f32>,
    y: Vec<f32>,
    r: Vec<f32>,
    rng: Rng,
}

impl<'a> State<'a> {
    fn new(inst: &'a Instance, shapes: &'a [Shape], strip: &Solution, seed: u64) -> Self {
        let types: Vec<_> = strip.placements.iter().map(|p| p.type_idx).collect();
        let poses: Vec<_> = strip
            .placements
            .iter()
            .map(|p| shapes[p.type_idx].pose(p))
            .collect();
        let length = types
            .iter()
            .zip(&poses)
            .map(|(&t, p)| p.x + shapes[t].bounds(p.rot).hi[0])
            .fold(inst.l, f64::max);
        let poses: Vec<_> = poses
            .into_iter()
            .map(|p| Pose {
                x: p.x * inst.l / length,
                ..p
            })
            .collect();
        let n = types.len();
        Self {
            inst,
            shapes,
            gap: 0.,
            pairs: vec![Vec::new(); n],
            wall: vec![0.; n],
            x: poses.iter().map(|p| p.x as f32).collect(),
            y: poses.iter().map(|p| p.y as f32).collect(),
            r: types.iter().map(|&t| shapes[t].radius as f32).collect(),
            types,
            poses,
            rng: Rng::new(seed),
        }
    }

    fn outside(&self, i: usize, p: &Pose) -> f64 {
        let b = self.shapes[self.types[i]].bounds(p.rot);
        let over = |low: f64, high: f64, max: f64| (-low).max(0.) + (high - max).max(0.);
        over(p.x + b.lo[0], p.x + b.hi[0], self.inst.l)
            + over(p.y + b.lo[1], p.y + b.hi[1], self.inst.w)
    }

    /// Pieces whose circles reach the circle of piece `i` at `p`.
    fn near(&self, i: usize, p: &Pose, out: &mut Vec<u32>) {
        const LANES: usize = 8;
        out.clear();
        let (px, py) = (p.x as f32, p.y as f32);
        // Round the reach up a little: positions here are only f32.
        let reach = self.r[i] + self.gap as f32 + 0.01;
        let mut hit = [false; LANES];
        for (k, ((x, y), r)) in self
            .x
            .chunks(LANES)
            .zip(self.y.chunks(LANES))
            .zip(self.r.chunks(LANES))
            .enumerate()
        {
            if let (Ok(x), Ok(y), Ok(r)) = (
                <&[f32; LANES]>::try_from(x),
                <&[f32; LANES]>::try_from(y),
                <&[f32; LANES]>::try_from(r),
            ) {
                for j in 0..LANES {
                    let (dx, dy, rr) = (x[j] - px, y[j] - py, r[j] + reach);
                    hit[j] = dx * dx + dy * dy < rr * rr;
                }
            } else {
                hit = [false; LANES];
                for j in 0..x.len() {
                    let (dx, dy, rr) = (x[j] - px, y[j] - py, r[j] + reach);
                    hit[j] = dx * dx + dy * dy < rr * rr;
                }
            }
            if hit == [false; LANES] {
                continue;
            }
            for (j, &hit) in hit.iter().enumerate() {
                let j = k * LANES + j;
                if hit && j != i {
                    out.push(j as u32);
                }
            }
        }
    }

    fn recount(&mut self) -> f64 {
        let mut near = Vec::new();
        self.pairs.iter_mut().for_each(Vec::clear);
        let mut sum = 0.;
        for i in 0..self.poses.len() {
            let p = self.poses[i];
            self.wall[i] = self.outside(i, &p);
            sum += self.wall[i];
            self.near(i, &p, &mut near);
            for &j in near.iter().filter(|&&j| j as usize > i) {
                let k = j as usize;
                let (a, b) = (&self.shapes[self.types[i]], &self.shapes[self.types[k]]);
                let d = pen(a, &p, b, &self.poses[k], [0.; 2], self.gap, f64::INFINITY);
                if d > 0. {
                    self.pairs[i].push((j, d));
                    self.pairs[k].push((i as u32, d));
                    sum += d;
                }
            }
        }
        sum
    }

    fn accept(&mut self, i: usize, p: Pose, wall: f64, pairs: &[(u32, f64)]) {
        for k in 0..self.pairs[i].len() {
            let j = self.pairs[i][k].0 as usize;
            self.pairs[j].retain(|&(other, _)| other as usize != i);
        }
        self.pairs[i].clear();
        self.pairs[i].extend_from_slice(pairs);
        for &(j, d) in pairs {
            self.pairs[j as usize].push((i as u32, d));
        }
        self.wall[i] = wall;
        self.poses[i] = p;
        (self.x[i], self.y[i]) = (p.x as f32, p.y as f32);
    }

    /// Cool from `t0` to `t1` until `end`. True when no overlap is left.
    fn cool(&mut self, t0: f64, t1: f64, end: Instant, cancel: &AtomicBool) -> bool {
        let begin = Instant::now();
        let total = end.saturating_duration_since(begin).as_secs_f64();
        let n = self.poses.len();
        let mut energy = self.recount();
        let (mut shift, mut turn) = (MOVE_START_MM, TURN_START);
        let (mut hot, mut near, mut pairs) = (Vec::new(), Vec::new(), Vec::new());
        let mut temperature = t0;
        for step in 0u64.. {
            if step % REFRESH == 0 {
                let progress = begin.elapsed().as_secs_f64() / total;
                if progress.is_nan() || progress >= 1. || cancel.load(Ordering::Relaxed) {
                    break;
                }
                temperature = t0 * (t1 / t0).powf(progress);
                if step % RECOUNT == 0 {
                    energy = self.recount();
                }
                hot.clear();
                hot.extend((0..n).filter(|&i| self.wall[i] > 0. || !self.pairs[i].is_empty()));
                if hot.is_empty() {
                    break;
                }
            }
            let rng = &mut self.rng;
            let i = if !hot.is_empty() && rng.unit() < HOT_SHARE {
                hot[rng.below(hot.len())]
            } else {
                rng.below(n)
            };
            let old = self.poses[i];
            // Mix small and full steps: one decade, evenly in the exponent.
            let scale = 10f64.powf(-rng.unit());
            let kind = rng.unit();
            let jump = |rng: &mut Rng, by: f64| [by * rng.normal(), by * rng.normal()];
            let new = if kind < MOVE_SHARE {
                let [dx, dy] = jump(rng, 2. * shift * scale);
                Pose {
                    x: old.x + dx,
                    y: old.y + dy,
                    ..old
                }
            } else if kind < MOVE_SHARE + TURN_SHARE {
                let a = old.a + 2. * turn * scale * rng.normal();
                let [dx, dy] = jump(rng, shift * scale);
                Pose::new(old.x + dx, old.y + dy, a)
            } else if kind < MOVE_SHARE + TURN_SHARE + FLIP_SHARE {
                let [dx, dy] = jump(rng, shift);
                Pose::new(old.x + dx, old.y + dy, old.a + PI)
            } else {
                let quarter = if rng.unit() < 0.5 { rng.below(4) } else { 0 };
                Pose::new(
                    rng.unit() * self.inst.l,
                    rng.unit() * self.inst.w,
                    old.a + FRAC_PI_2 * quarter as f64,
                )
            };
            // Draw the threshold first: a move can then stop at the first
            // neighbor that already makes it too costly.
            let allowed = -temperature * (1. - rng.unit()).ln();
            let before = self.wall[i] + self.pairs[i].iter().map(|p| p.1).sum::<f64>();
            let limit = before + allowed;
            let wall = self.outside(i, &new);
            let mut after = wall;
            pairs.clear();
            if after <= limit {
                self.near(i, &new, &mut near);
                let shape = &self.shapes[self.types[i]];
                for &j in &near {
                    let k = j as usize;
                    let other = &self.shapes[self.types[k]];
                    let left = limit - after;
                    let d = pen(shape, &new, other, &self.poses[k], [0.; 2], self.gap, left);
                    if d > 0. {
                        after += d;
                        pairs.push((j, d));
                        if after > limit {
                            break;
                        }
                    }
                }
            }
            let ok = after <= limit;
            if ok {
                self.accept(i, new, wall, &pairs);
                energy += after - before;
            }
            let factor = if ok { STEP_UP } else { STEP_DOWN };
            if kind < MOVE_SHARE {
                shift = (shift * factor).clamp(MOVE_RANGE_MM.0, MOVE_RANGE_MM.1);
            } else if kind < MOVE_SHARE + TURN_SHARE {
                turn = (turn * factor).clamp(TURN_RANGE.0, TURN_RANGE.1);
            }
            if ok && energy <= 1e-9 {
                energy = self.recount();
                if energy == 0. {
                    return true;
                }
            }
        }
        self.recount() == 0.
    }

    /// Real clearance on the edges, not on the field.
    fn exact(&self) -> bool {
        let mut near = Vec::new();
        let outlines: Vec<_> = self
            .types
            .iter()
            .zip(&self.poses)
            .map(|(&t, p)| Outline::new(&self.shapes[t], p))
            .collect();
        (0..self.poses.len()).all(|i| {
            self.near(i, &self.poses[i], &mut near);
            near.iter()
                .all(|&j| outlines[i].apart(&outlines[j as usize], STRICT_GAP_MM))
        })
    }
}

/// One annealing lane.
pub struct Lane {
    pub inst: Arc<Instance>,
    pub shapes: Arc<Vec<Shape>>,
    pub strip: Arc<Strip>,
    pub opts: AnnealOptions,
    pub t0: f64,
    pub seed: u64,
    pub end: Instant,
    pub cancel: Arc<AtomicBool>,
}

impl Lane {
    /// Try to fit the strip on the sheet. `accept` runs the final check. When
    /// it refuses a layout, continue with a larger gap.
    pub fn run<T>(&self, accept: impl Fn(Solution) -> Option<T>) -> Option<T> {
        let mut state = State::new(&self.inst, &self.shapes, &self.strip.sol, self.seed);
        state.gap = self.opts.gap_mm;
        let t1 = self.opts.T1_mm;
        for round in 0..=REPAIR_ROUNDS {
            let (t0, end) = if round == 0 {
                (self.t0, self.end)
            } else {
                let end = Instant::now() + Duration::from_secs_f64(REPAIR_SECS);
                (t1, end.min(self.end))
            };
            if !state.cool(t0, t1, end, &self.cancel) {
                return None;
            }
            if state.exact() {
                let placed: Vec<_> = state
                    .types
                    .iter()
                    .copied()
                    .zip(state.poses.clone())
                    .collect();
                let accepted = accept(number(&self.inst, &self.shapes, &placed));
                if accepted.is_some() {
                    return accepted;
                }
            }
            state.gap += self.opts.gap_step_mm;
        }
        None
    }
}
