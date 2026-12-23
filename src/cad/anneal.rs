//! Simulated annealing that removes overlap from a strip pressed onto the
//! sheet. Overlaps are allowed on the way. Only an exact check accepts.
use super::{
    Rng,
    build::{Strip, number},
    relax::RelaxOptions,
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
/// Rounds of tempering between full recounts.
const TEMPER_RECOUNT: usize = 32;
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

/// The `tempering` section of an experiment config.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(non_snake_case)]
pub struct TemperingOptions {
    pub replicas_per_thread: usize,
    /// Temperature of each replica, coldest first.
    pub T_mm: Vec<f64>,
    pub sweep_moves_per_piece: usize,
}

impl TemperingOptions {
    pub fn valid(&self) -> bool {
        self.T_mm.len() == self.replicas_per_thread
            && self.T_mm.first().is_some_and(|t| *t > 0.)
            && self.T_mm.iter().all(|t| t.is_finite())
            && self.T_mm.windows(2).all(|t| t[0] < t[1])
            && self.sweep_moves_per_piece > 0
    }
}

pub(super) struct State<'a> {
    pub(super) inst: &'a Instance,
    pub(super) shapes: &'a [Shape],
    pub(super) types: Vec<usize>,
    pub(super) poses: Vec<Pose>,
    pub(super) gap: f64,
    energy: f64,
    /// Pieces with any overlap at the last look.
    pub(super) hot: Vec<usize>,
    /// Overlapping partners of each piece with their depth.
    pairs: Vec<Vec<(u32, f64)>>,
    wall: Vec<f64>,
    /// Centers and radii as plain columns for the neighbor scan.
    pub(super) x: Vec<f32>,
    pub(super) y: Vec<f32>,
    r: Vec<f32>,
    pub(super) rng: Rng,
}

/// Step sizes, which follow the temperature, and buffers.
struct Stride {
    shift: f64,
    turn: f64,
    near: Vec<u32>,
    pairs: Vec<(u32, f64)>,
}

impl Stride {
    fn new() -> Self {
        Self {
            shift: MOVE_START_MM,
            turn: TURN_START,
            near: Vec::new(),
            pairs: Vec::new(),
        }
    }
}

impl<'a> State<'a> {
    pub(super) fn new(
        inst: &'a Instance,
        shapes: &'a [Shape],
        strip: &Solution,
        seed: u64,
    ) -> Self {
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
            energy: 0.,
            hot: Vec::new(),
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

    /// Pieces whose circles come within `gap` of the circle of piece `i` at `p`.
    pub(super) fn near(&self, i: usize, p: &Pose, gap: f64, out: &mut Vec<u32>) {
        const LANES: usize = 8;
        out.clear();
        let (px, py) = (p.x as f32, p.y as f32);
        // Round the reach up a little: positions here are only f32.
        let reach = self.r[i] + gap as f32 + 0.01;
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

    pub(super) fn recount(&mut self) -> f64 {
        let mut near = Vec::new();
        self.pairs.iter_mut().for_each(Vec::clear);
        let mut sum = 0.;
        for i in 0..self.poses.len() {
            let p = self.poses[i];
            self.wall[i] = self.outside(i, &p);
            sum += self.wall[i];
            self.near(i, &p, self.gap, &mut near);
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
        self.energy = sum;
        sum
    }

    /// List the pieces with any overlap. False when there are none.
    pub(super) fn find_hot(&mut self) -> bool {
        self.hot.clear();
        for i in 0..self.poses.len() {
            if self.wall[i] > 0. || !self.pairs[i].is_empty() {
                self.hot.push(i);
            }
        }
        !self.hot.is_empty()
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
    pub(super) fn cool(&mut self, t0: f64, t1: f64, end: Instant, cancel: &AtomicBool) -> bool {
        let begin = Instant::now();
        let total = end.saturating_duration_since(begin).as_secs_f64();
        self.recount();
        let mut stride = Stride::new();
        let mut temperature = t0;
        for step in 0u64.. {
            if step % REFRESH == 0 {
                let progress = begin.elapsed().as_secs_f64() / total;
                if progress.is_nan() || progress >= 1. || cancel.load(Ordering::Relaxed) {
                    break;
                }
                temperature = t0 * (t1 / t0).powf(progress);
                if step % RECOUNT == 0 {
                    self.recount();
                }
                if !self.find_hot() {
                    break;
                }
            }
            if self.step(temperature, &mut stride) {
                return true;
            }
        }
        self.recount() == 0.
    }

    /// Try one move. True when it removed the last overlap.
    fn step(&mut self, temperature: f64, stride: &mut Stride) -> bool {
        let rng = &mut self.rng;
        let i = if !self.hot.is_empty() && rng.unit() < HOT_SHARE {
            self.hot[rng.below(self.hot.len())]
        } else {
            rng.below(self.poses.len())
        };
        let Stride {
            shift,
            turn,
            near,
            pairs,
        } = stride;
        let old = self.poses[i];
        // Mix small and full steps: one decade, evenly in the exponent.
        let scale = 10f64.powf(-rng.unit());
        let kind = rng.unit();
        let jump = |rng: &mut Rng, by: f64| [by * rng.normal(), by * rng.normal()];
        let new = if kind < MOVE_SHARE {
            let [dx, dy] = jump(rng, 2. * *shift * scale);
            Pose {
                x: old.x + dx,
                y: old.y + dy,
                ..old
            }
        } else if kind < MOVE_SHARE + TURN_SHARE {
            let a = old.a + 2. * *turn * scale * rng.normal();
            let [dx, dy] = jump(rng, *shift * scale);
            Pose::new(old.x + dx, old.y + dy, a)
        } else if kind < MOVE_SHARE + TURN_SHARE + FLIP_SHARE {
            let [dx, dy] = jump(rng, *shift);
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
            self.near(i, &new, self.gap, near);
            let shape = &self.shapes[self.types[i]];
            for &j in near.iter() {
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
            self.accept(i, new, wall, pairs);
            self.energy += after - before;
        }
        let factor = if ok { STEP_UP } else { STEP_DOWN };
        if kind < MOVE_SHARE {
            *shift = (*shift * factor).clamp(MOVE_RANGE_MM.0, MOVE_RANGE_MM.1);
        } else if kind < MOVE_SHARE + TURN_SHARE {
            *turn = (*turn * factor).clamp(TURN_RANGE.0, TURN_RANGE.1);
        }
        ok && self.energy <= 1e-9 && self.recount() == 0.
    }

    /// Real clearance on the edges, not on the field.
    pub(super) fn exact(&self) -> bool {
        let mut near = Vec::new();
        let outlines: Vec<_> = self
            .types
            .iter()
            .zip(&self.poses)
            .map(|(&t, p)| Outline::new(&self.shapes[t], p))
            .collect();
        (0..self.poses.len()).all(|i| {
            self.near(i, &self.poses[i], self.gap, &mut near);
            near.iter()
                .all(|&j| outlines[i].apart(&outlines[j as usize], STRICT_GAP_MM))
        })
    }
}

/// Copies of a layout at fixed temperatures, one per state. Neighbors trade
/// places by the usual rule. Returns the first state without overlap.
fn temper(
    states: &mut [State],
    opts: &TemperingOptions,
    rng: &mut Rng,
    end: Instant,
    cancel: &AtomicBool,
) -> Option<usize> {
    let mut strides: Vec<_> = states.iter().map(|_| Stride::new()).collect();
    for round in 0.. {
        for (k, state) in states.iter_mut().enumerate() {
            if round % TEMPER_RECOUNT == 0 {
                state.recount();
            }
            let steps = opts.sweep_moves_per_piece * state.poses.len();
            for step in 0..steps {
                if (step as u64).is_multiple_of(REFRESH) {
                    if cancel.load(Ordering::Relaxed) || Instant::now() >= end {
                        return None;
                    }
                    if !state.find_hot() {
                        return Some(k);
                    }
                }
                if state.step(opts.T_mm[k], &mut strides[k]) {
                    return Some(k);
                }
            }
        }
        for k in (round % 2..states.len() - 1).step_by(2) {
            let cold = 1. / opts.T_mm[k] - 1. / opts.T_mm[k + 1];
            let gain = cold * (states[k].energy - states[k + 1].energy);
            if rng.unit() < gain.exp() {
                states.swap(k, k + 1);
            }
        }
    }
    None
}

/// How a lane removes the overlap.
#[derive(Clone, Debug)]
pub enum Method {
    Anneal { t0: f64 },
    RelaxAnneal(RelaxOptions),
    Tempering(TemperingOptions),
}

/// One finishing lane without Sparrow.
pub struct Lane {
    pub inst: Arc<Instance>,
    pub shapes: Arc<Vec<Shape>>,
    pub strip: Arc<Strip>,
    pub opts: AnnealOptions,
    pub method: Method,
    pub seed: u64,
    pub end: Instant,
    pub cancel: Arc<AtomicBool>,
}

impl Lane {
    /// Try to fit the strip on the sheet. `accept` runs the final check. When
    /// it refuses a layout, continue with a larger gap.
    pub fn run<T>(&self, accept: impl Fn(Solution) -> Option<T>) -> Option<T> {
        let mut state = self.press()?;
        let t1 = self.opts.T1_mm;
        for round in 0..=REPAIR_ROUNDS {
            if round > 0 {
                state.gap += self.opts.gap_step_mm;
                let end = Instant::now() + Duration::from_secs_f64(REPAIR_SECS);
                if !state.cool(t1, t1, end.min(self.end), &self.cancel) {
                    return None;
                }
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
        }
        None
    }

    /// The strip on the sheet without overlap on the field.
    fn press(&self) -> Option<State<'_>> {
        let start = |k: u64, gap: f64| {
            let seed = self.seed + 10_000 * k;
            let mut state = State::new(&self.inst, &self.shapes, &self.strip.sol, seed);
            state.gap = gap;
            state
        };
        let gap = self.opts.gap_mm;
        match &self.method {
            Method::Anneal { t0 } => {
                let mut state = start(0, gap);
                let done = state.cool(*t0, self.opts.T1_mm, self.end, &self.cancel);
                done.then_some(state)
            }
            Method::RelaxAnneal(opts) => {
                let mut state = start(0, opts.gap_mm);
                let done = state.relax_anneal(opts, self.end, &self.cancel);
                done.then_some(state)
            }
            Method::Tempering(opts) => {
                let replicas = opts.replicas_per_thread as u64;
                let mut states: Vec<_> = (0..replicas).map(|k| start(k, gap)).collect();
                let mut rng = Rng::new(self.seed + 10_000 * replicas);
                let k = temper(&mut states, opts, &mut rng, self.end, &self.cancel)?;
                Some(states.swap_remove(k))
            }
        }
    }
}
