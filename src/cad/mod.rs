//! A marker core written from scratch: repeating patterns per type, bands and
//! leftmost filling, iterated greedy, then annealing of a slightly long strip.
//! It never calls Sparrow, and it must not use `lattice::build`, which does.
pub mod anneal;
pub mod build;
pub mod grid;
pub mod pattern;
pub mod period;
pub mod relax;
pub mod shape;

use crate::{Instance, Solution};
use rand::{Rng as _, SeedableRng, rngs::Xoshiro256PlusPlus};
use serde::{Deserialize, Serialize};
use std::{
    f64::consts::FRAC_PI_2,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    thread,
    time::Instant,
};

/// The `cad` section of an experiment config. Defaults match the study plan.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(non_snake_case)]
pub struct CadOptions {
    pub build_until_s: f64,
    pub build_until_squeeze_only_s: f64,
    pub build_until_no_finish_s: f64,
    pub rebuild_max_s: f64,
    pub rebuild_share: f64,
    pub sdf_mm: f64,
    pub sdf_margin_mm: f64,
    pub sample_mm: f64,
    pub poles: usize,
    pub pattern_s_per_type: f64,
    pub pattern_gap_mm: f64,
    pub small_piece_mm2: f64,
    pub zone_backtrack_mm: f64,
    pub y_jitter_mm: Vec<f64>,
    pub grid_mm: f64,
    pub stamp_gap_mm: f64,
    pub exact_gap_mm: f64,
    pub accept_T_mm: [f64; 2],
    pub m_start_ratio: f64,
    pub m_up_if_len_le_mm: f64,
    pub cap_mm: f64,
}

impl Default for CadOptions {
    fn default() -> Self {
        Self {
            build_until_s: 35.,
            build_until_squeeze_only_s: 78.,
            build_until_no_finish_s: 100.,
            rebuild_max_s: 12.,
            rebuild_share: 0.3,
            sdf_mm: 1.6,
            sdf_margin_mm: 8.,
            sample_mm: 4.,
            poles: 12,
            pattern_s_per_type: 1.2,
            pattern_gap_mm: 1.2,
            small_piece_mm2: 4500.,
            zone_backtrack_mm: 700.,
            y_jitter_mm: vec![0., 2., -2., 5., -5., 9., -9.],
            grid_mm: 1.,
            stamp_gap_mm: 1.51,
            exact_gap_mm: 1.002,
            accept_T_mm: [25., 1.25],
            m_start_ratio: 0.78,
            m_up_if_len_le_mm: 6130.,
            cap_mm: 9000.,
        }
    }
}

/// The direction a strip grows in. A `Y` strip is built and pressed on the
/// sheet turned by 90 degrees, so every tool keeps working along x.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Axis {
    X,
    Y,
}

impl Axis {
    /// The sheet as strips of this axis see it.
    pub fn sheet(self, inst: &Arc<Instance>) -> Arc<Instance> {
        match self {
            Self::X => inst.clone(),
            Self::Y => Arc::new(Instance {
                l: inst.w,
                w: inst.l,
                ..Instance::clone(inst)
            }),
        }
    }

    /// Length of that sheet.
    pub fn length(self, inst: &Instance) -> f64 {
        match self {
            Self::X => inst.l,
            Self::Y => inst.w,
        }
    }

    /// Bring a layout that fits that sheet back to `inst`. This is a turn:
    /// swapping x and y instead would mirror the pieces.
    pub fn restore(self, inst: &Instance, mut sol: Solution) -> Solution {
        if self == Self::Y {
            for p in &mut sol.placements {
                (p.tx, p.ty) = (p.ty, inst.w - p.tx);
                p.theta -= FRAC_PI_2;
            }
        }
        sol
    }
}

/// One shared deadline per phase. No step may extend it.
#[derive(Clone, Copy)]
pub struct Clock<'a> {
    pub end: Instant,
    pub cancel: &'a AtomicBool,
}

impl Clock<'_> {
    pub fn out(&self) -> bool {
        self.cancel.load(Ordering::Relaxed) || Instant::now() >= self.end
    }
}

pub struct Rng(Xoshiro256PlusPlus);

impl Rng {
    pub fn new(seed: u64) -> Self {
        Self(Xoshiro256PlusPlus::seed_from_u64(seed))
    }

    /// Uniform in [0, 1).
    pub fn unit(&mut self) -> f64 {
        (self.0.next_u64() >> 11) as f64 * (1. / (1u64 << 53) as f64)
    }

    pub fn below(&mut self, n: usize) -> usize {
        ((self.unit() * n as f64) as usize).min(n - 1)
    }

    pub fn normal(&mut self) -> f64 {
        let r = (-2. * (1. - self.unit()).ln()).sqrt();
        r * (std::f64::consts::TAU * self.unit()).cos()
    }
}

/// Run `work(0..count)` on at most `threads` threads and keep the order.
pub fn parallel<T: Send>(count: usize, threads: usize, work: impl Fn(usize) -> T + Sync) -> Vec<T> {
    let next = AtomicUsize::new(0);
    let slots: Vec<Mutex<Option<T>>> = (0..count).map(|_| Mutex::new(None)).collect();
    thread::scope(|s| {
        for _ in 0..threads.clamp(1, count.max(1)) {
            s.spawn(|| {
                loop {
                    let i = next.fetch_add(1, Ordering::Relaxed);
                    let Some(slot) = slots.get(i) else { break };
                    *slot.lock().unwrap() = Some(work(i));
                }
            });
        }
    });
    slots
        .into_iter()
        .map(|slot| slot.into_inner().unwrap().expect("every index ran"))
        .collect()
}
