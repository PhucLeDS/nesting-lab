//! Pushes overlapping pieces apart along the distance field, kicks single
//! pieces out of dead ends, then anneals. All of it works on the same overlap
//! as annealing alone.
use super::{
    anneal::State,
    shape::{Contact, Pose, contact},
};
use serde::Deserialize;
use std::{
    f64::consts::{FRAC_PI_2, PI},
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant},
};

/// Every so many rounds, stop unless the overlap fell by this share.
const CHECK: u32 = 25;
const MIN_FALL: f64 = 0.015;
/// Rounds before the first such check: at the start, and after a kick.
const FIRST_CHECK: u32 = 300;
const KICK_CHECK: u32 = 75;
/// Kinds of kicks as shares: nudge, half turn, swap. The rest is a new place.
const NUDGE_SHARE: f64 = 0.35;
const FLIP_SHARE: f64 = 0.15;
const SWAP_SHARE: f64 = 0.3;
const NUDGE_MM: f64 = 25.;
const NUDGE_TURN: f64 = 0.15;
/// Pieces swap places only below this ratio of their areas.
const SWAP_RATIO: f64 = 1.6;
const SWAP_TRIES: usize = 20;

/// The `relax` section of an experiment config.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(non_snake_case)]
pub struct RelaxOptions {
    pub neighbour_slack_mm: f64,
    pub max_push_mm: f64,
    /// Moment of inertia over mass and squared radius.
    pub inertia: f64,
    pub first_iters: u32,
    pub kick_iters: u32,
    /// Fewest and most pieces per kick.
    pub kick_pieces: [usize; 2],
    /// Overlap that a kick may add, as a share of all overlap.
    pub accept_rel: f64,
    /// Time of each round of pushing and annealing.
    pub share: Vec<f64>,
    /// Part of a round without annealing.
    pub relax_part: f64,
    pub anneal_T_mm: [f64; 2],
    pub gap_mm: f64,
}

impl RelaxOptions {
    pub fn valid(&self) -> bool {
        let [fewest, most] = self.kick_pieces;
        let lengths = [
            self.neighbour_slack_mm,
            self.max_push_mm,
            self.inertia,
            self.accept_rel,
            self.gap_mm,
            self.relax_part,
        ];
        let mut positive = lengths.iter().chain(&self.share).chain(&self.anneal_T_mm);
        positive.all(|x| x.is_finite() && *x > 0.)
            && self.relax_part < 1.
            && (self.share.iter().sum::<f64>() - 1.).abs() < 1e-9
            && self.first_iters.min(self.kick_iters) > 0
            && 0 < fewest
            && fewest <= most
    }
}

/// Two pieces close enough to meet soon.
struct Pair {
    a: usize,
    b: usize,
    /// Round of the last look, zero after an overlap.
    seen: u32,
}

impl State<'_> {
    /// Rounds of pushing with kicks, then annealing. Each starts where the last
    /// one stopped. True when no overlap is left.
    pub(super) fn relax_anneal(
        &mut self,
        opts: &RelaxOptions,
        end: Instant,
        cancel: &AtomicBool,
    ) -> bool {
        let begin = Instant::now();
        let total = end.saturating_duration_since(begin).as_secs_f64();
        let at = |share: f64| begin + Duration::from_secs_f64(share * total);
        let [t0, t1] = opts.anneal_T_mm;
        let mut from = 0.;
        let mut iters = (opts.first_iters, FIRST_CHECK);
        for share in &opts.share {
            if self.relax_and_kick(opts, iters, at(from + share * opts.relax_part), cancel)
                || self.cool(t0, t1, at(from + share), cancel)
            {
                return true;
            }
            from += share;
            iters = (opts.kick_iters, KICK_CHECK);
        }
        false
    }

    fn relax_and_kick(
        &mut self,
        opts: &RelaxOptions,
        (iters, check): (u32, u32),
        end: Instant,
        cancel: &AtomicBool,
    ) -> bool {
        let out = || cancel.load(Ordering::Relaxed) || Instant::now() >= end;
        let mut overlap = self.relax(opts, iters, check, &out);
        let mut kept = self.poses.clone();
        while overlap > 0. && !out() {
            self.find_hot();
            let [fewest, most] = opts.kick_pieces;
            for _ in 0..fewest + self.rng.below(most - fewest + 1) {
                let i = self.hot[self.rng.below(self.hot.len())];
                self.kick(i);
            }
            let now = self.relax(opts, opts.kick_iters, KICK_CHECK, &out);
            let added = (now - overlap) / (opts.accept_rel * overlap);
            if added <= 0. || self.rng.unit() < (-added).exp() {
                overlap = now;
                kept.clone_from(&self.poses);
            } else {
                for (i, pose) in kept.iter().enumerate() {
                    self.put(i, *pose);
                }
                self.recount();
            }
        }
        overlap == 0.
    }

    fn put(&mut self, i: usize, p: Pose) {
        self.poses[i] = p;
        (self.x[i], self.y[i]) = (p.x as f32, p.y as f32);
    }

    fn kick(&mut self, i: usize) {
        let old = self.poses[i];
        let kind = self.rng.unit();
        let new = if kind < NUDGE_SHARE {
            let [dx, dy, da] = [NUDGE_MM, NUDGE_MM, NUDGE_TURN].map(|s| s * self.rng.normal());
            Pose::new(old.x + dx, old.y + dy, old.a + da)
        } else if kind < NUDGE_SHARE + FLIP_SHARE {
            Pose::new(old.x, old.y, old.a + PI)
        } else if kind < NUDGE_SHARE + FLIP_SHARE + SWAP_SHARE {
            let area = |k: usize| self.shapes[self.types[k]].area;
            let n = self.poses.len();
            let like = (0..SWAP_TRIES)
                .map(|_| self.rng.below(n))
                .find(|&k| k != i && (area(k) / area(i)).ln().abs() < SWAP_RATIO.ln());
            let Some(k) = like else { return };
            // Each long side takes the direction of the other one.
            let (a, b) = (self.poses[i], self.poses[k]);
            let long = |k: usize| self.shapes[self.types[k]].mbr.angle;
            let turn = long(i) - long(k);
            self.put(k, Pose::new(a.x, a.y, a.a - turn));
            Pose::new(b.x, b.y, b.a + turn)
        } else {
            let quarter = self.rng.below(4) as f64;
            Pose::new(
                self.rng.unit() * self.inst.l,
                self.rng.unit() * self.inst.w,
                old.a + quarter * FRAC_PI_2,
            )
        };
        self.put(i, new);
    }

    /// Push until no overlap is left or it stops falling. Returns the overlap.
    fn relax(
        &mut self,
        opts: &RelaxOptions,
        iters: u32,
        check: u32,
        out: &dyn Fn() -> bool,
    ) -> f64 {
        let n = self.poses.len();
        let far2 = (0.5 * opts.neighbour_slack_mm).powi(2);
        let mut pairs = Vec::new();
        let mut near = Vec::new();
        let mut home: Vec<Pose> = Vec::new();
        // Round of the last move of each piece. A pair that did not overlap
        // needs no second look until one of the two moves.
        let mut moved = vec![0u32; n];
        let mut last = f64::INFINITY;
        for round in 1..=iters {
            let strayed = |(p, q): (&Pose, &Pose)| (p.x - q.x).powi(2) + (p.y - q.y).powi(2) > far2;
            if round == 1 || self.poses.iter().zip(&home).any(strayed) {
                home.clone_from(&self.poses);
                pairs.clear();
                for a in 0..n {
                    let reach = self.gap + opts.neighbour_slack_mm;
                    self.near(a, &self.poses[a], reach, &mut near);
                    let after = near.iter().map(|&b| b as usize).filter(|&b| b > a);
                    pairs.extend(after.map(|b| Pair { a, b, seen: 0 }));
                }
            }
            let mut sum = 0.;
            for pair in &mut pairs {
                let (a, b) = (pair.a, pair.b);
                if moved[a].max(moved[b]) < pair.seen {
                    continue;
                }
                let (one, two) = (&self.shapes[self.types[a]], &self.shapes[self.types[b]]);
                pair.seen = round;
                if let Some(c) = contact(one, &self.poses[a], two, &self.poses[b], self.gap) {
                    sum += c.depth;
                    self.push_apart(a, b, &c, opts);
                    (pair.seen, moved[a], moved[b]) = (0, round, round);
                }
            }
            for i in 0..n {
                if moved[i] + 1 < round {
                    continue;
                }
                let p = self.poses[i];
                let b = self.shapes[self.types[i]].bounds(p.rot);
                let back = |low: f64, high: f64, max: f64| (-low).max(0.) - (high - max).max(0.);
                let dx = back(p.x + b.lo[0], p.x + b.hi[0], self.inst.l);
                let dy = back(p.y + b.lo[1], p.y + b.hi[1], self.inst.w);
                if dx != 0. || dy != 0. {
                    sum += dx.abs() + dy.abs();
                    let (x, y) = (p.x + dx, p.y + dy);
                    self.put(i, Pose { x, y, ..p });
                    moved[i] = round;
                }
            }
            if sum == 0. {
                break;
            }
            if round % CHECK == 0 {
                if out() || round >= check && sum > (1. - MIN_FALL) * last {
                    break;
                }
                last = sum;
            }
        }
        self.recount()
    }

    /// Split a push between two equal masses. Its lever arm turns a piece.
    fn push_apart(&mut self, a: usize, b: usize, c: &Contact, opts: &RelaxOptions) {
        let [nx, ny] = c.normal;
        let give = |k: usize| {
            let p = &self.poses[k];
            let arm = (c.at[0] - p.x) * ny - (c.at[1] - p.y) * nx;
            let turn = arm / (opts.inertia * self.shapes[self.types[k]].radius.powi(2));
            (turn, 1. + arm * turn)
        };
        let ((turn_a, give_a), (turn_b, give_b)) = (give(a), give(b));
        let push = c.depth.min(opts.max_push_mm) / (give_a + give_b);
        for (k, turn, push) in [(a, turn_a, -push), (b, turn_b, push)] {
            let p = self.poses[k];
            self.put(
                k,
                Pose::new(p.x + push * nx, p.y + push * ny, p.a + push * turn),
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        Placement, Solution,
        cad::{CadOptions, shape},
        io::parse_instance,
    };

    fn options() -> RelaxOptions {
        RelaxOptions {
            neighbour_slack_mm: 12.,
            max_push_mm: 20.,
            inertia: 0.35,
            first_iters: 4000,
            kick_iters: 400,
            kick_pieces: [1, 3],
            accept_rel: 0.01,
            share: vec![0.3, 0.35, 0.35],
            relax_part: 0.45,
            anneal_T_mm: [0.06, 0.02],
            gap_mm: 1.12,
        }
    }

    /// Bricks of 80 x 30 in three columns, all too close, on a wide sheet.
    #[test]
    fn pushing_with_kicks_frees_a_crowded_layout() {
        let inst = parse_instance(
            r#"{"L":400,"W":200,"pieces":[{"id":"b","quantity":1,"vertices":[[0,0],[80,0],[80,30],[0,30]]}]}"#,
        )
        .unwrap();
        let shapes = shape::prepare(&inst, &CadOptions::default(), 1);
        let place = |i: u32| Placement {
            type_idx: 0,
            set_id: i + 1,
            theta: 0.02 * f64::from(i % 5),
            tx: -5. + 70. * f64::from(i % 3),
            ty: -3. + 26. * f64::from(i / 3),
        };
        let strip = Solution {
            placements: (0..15).map(place).collect(),
        };
        let mut state = State::new(&inst, &shapes, &strip, 1);
        state.gap = 1.12;
        assert!(state.recount() > 50.);
        let end = Instant::now() + Duration::from_secs(20);
        let iters = (4000, FIRST_CHECK);
        assert!(state.relax_and_kick(&options(), iters, end, &AtomicBool::new(false)));
        assert!(state.exact());
        for (p, x) in state.poses.iter().zip(&state.x) {
            let b = shapes[0].bounds(p.rot);
            assert!(p.x + b.lo[0] >= 0. && p.y + b.lo[1] >= 0.);
            assert!(p.x + b.hi[0] <= inst.l && p.y + b.hi[1] <= inst.w);
            assert_eq!(p.x as f32, *x);
        }
        // Nothing moves in a layout without overlap.
        let before: Vec<_> = state.poses.iter().map(|p| (p.x, p.y, p.a)).collect();
        assert_eq!(state.relax(&options(), 400, KICK_CHECK, &|| false), 0.);
        let after: Vec<_> = state.poses.iter().map(|p| (p.x, p.y, p.a)).collect();
        assert_eq!(before, after);
    }

    #[test]
    fn bad_settings_are_refused() {
        assert!(options().valid());
        let bad = |change: &dyn Fn(&mut RelaxOptions)| {
            let mut opts = options();
            change(&mut opts);
            assert!(!opts.valid(), "{opts:?}");
        };
        bad(&|o| o.share = vec![0.5]);
        bad(&|o| o.share = Vec::new());
        bad(&|o| o.kick_pieces = [0, 3]);
        bad(&|o| o.kick_pieces = [3, 1]);
        bad(&|o| o.relax_part = 1.);
        bad(&|o| o.first_iters = 0);
        bad(&|o| o.gap_mm = f64::NAN);
        bad(&|o| o.anneal_T_mm[1] = 0.);
    }
}
