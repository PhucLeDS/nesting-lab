//! Densest repeating pattern of one piece type: one piece per cell, or two
//! with the second turned by 180 degrees.
use super::{
    Clock, Rng,
    shape::{Pose, Shape, pen},
};
use std::{f64::consts::PI, time::Instant};

/// Time shares: two independent searches with two pieces per cell, one with one.
const PAIR_SHARES: [f64; 2] = [0.5, 0.3];
const SINGLE_SHARE: f64 = 0.2;
const TRIES_PER_START: usize = 6000;
const TRIES_PER_WEIGHT: usize = 600;
const MBR_START: f64 = 0.4;
const STEP_START: f64 = 0.2;
const STEP_MAX: f64 = 0.5;
const STEP_UP: f64 = 1.3;
const STEP_DOWN: f64 = 0.97;
/// A search this fine has converged. It gets one restart before it ends.
const STEP_MIN: f64 = 2e-5;
const STEP_AGAIN: f64 = 0.05;
const GROW: f64 = 1.0008;
const MAX_GROW: usize = 400;
/// Shortest lattice vector tried, in mm.
const MIN_PERIOD: f64 = 2.;

/// Lattice vectors `(a, 0)` and `(b, h)`. The second piece sits at `(u, v)`.
#[derive(Clone, Copy, Debug)]
pub struct Pattern {
    pub angle: f64,
    pub a: f64,
    pub b: f64,
    pub h: f64,
    pub u: f64,
    pub v: f64,
    pub pieces: usize,
}

impl Pattern {
    pub fn density(&self, shape: &Shape) -> f64 {
        self.pieces as f64 * shape.area / (self.a * self.h)
    }

    fn scale(&mut self, f: f64) {
        for x in [
            &mut self.a,
            &mut self.b,
            &mut self.h,
            &mut self.u,
            &mut self.v,
        ] {
            *x *= f;
        }
    }
}

/// Total overlap per cell. Stop early above `limit`.
pub fn overlap(shape: &Shape, l: &Pattern, gap: f64, limit: f64) -> f64 {
    let first = Pose::new(0., 0., l.angle);
    let second = Pose::new(l.u, l.v, l.angle + PI);
    let reach = 2. * shape.radius + gap;
    let mut sum = 0.;
    let mut pairs = |p: &Pose, q: &Pose, same: bool| {
        // Count rows from the real offset between the pieces. Assuming a small
        // `v` misses neighbors and reports impossible densities.
        let (dx, dy) = (q.x - p.x, q.y - p.y);
        let low = if same {
            0.
        } else {
            ((-reach - dy) / l.h).floor()
        };
        let high = ((reach - dy) / l.h).ceil();
        let mut row = low;
        while row <= high && sum <= limit {
            let y = dy + row * l.h;
            if y.abs() < reach {
                let half = (reach * reach - y * y).sqrt();
                let x = dx + row * l.b;
                let mut k = ((-half - x) / l.a).ceil();
                if same && row == 0. {
                    k = k.max(1.);
                }
                while x + k * l.a <= half && sum <= limit {
                    let off = [row * l.b + k * l.a, row * l.h];
                    sum += pen(shape, p, shape, q, off, gap, limit - sum);
                    k += 1.;
                }
            }
            row += 1.;
        }
    };
    pairs(&first, &first, true);
    if l.pieces == 2 {
        pairs(&first, &second, false);
        pairs(&second, &second, true);
    }
    sum
}

fn mbr_grid(shape: &Shape, pieces: usize, gap: f64) -> Pattern {
    let h = (shape.mbr.h + gap) * pieces as f64;
    Pattern {
        angle: shape.mbr.angle,
        a: shape.mbr.w + gap,
        b: 0.,
        h,
        u: 0.,
        v: h / pieces as f64,
        pieces,
    }
}

fn start(shape: &Shape, pieces: usize, gap: f64, rng: &mut Rng) -> Pattern {
    let np = pieces as f64;
    if rng.unit() < MBR_START {
        // Squash the rows so curved pieces can nest into each other.
        let mut l = mbr_grid(shape, pieces, gap);
        l.angle += PI * rng.below(2) as f64;
        l.h *= 0.35 + 0.7 * rng.unit();
        l.b = (rng.unit() - 0.5) * shape.mbr.w * 0.4;
        l.u = (rng.unit() - 0.5) * shape.mbr.w;
        l.v = l.h / np;
        return l;
    }
    let angle = if rng.unit() < 0.5 {
        shape.mbr.angle + PI / 2. * rng.below(2) as f64 + 0.1 * rng.normal()
    } else {
        2. * PI * rng.unit()
    };
    let a = (0.6 + 1.2 * rng.unit()) * shape.area.sqrt() * np;
    let h = 1.5 * np * shape.area / a;
    Pattern {
        angle,
        a,
        b: rng.unit() * a,
        h,
        u: rng.unit() * a,
        v: rng.unit() * h,
        pieces,
    }
}

fn mutate(l: &Pattern, step: f64, unit: f64, rng: &mut Rng) -> Pattern {
    let mut q = *l;
    let shift = step * unit;
    let stretch = |q: &mut Pattern, rng: &mut Rng| {
        q.a *= (0.3 * step * rng.normal()).exp();
        q.h *= (0.3 * step * rng.normal()).exp();
    };
    match rng.below(4) {
        0 => q.angle += 0.5 * step * rng.normal(),
        1 => stretch(&mut q, rng),
        2 => q.b += shift * rng.normal(),
        _ => {
            q.u += shift * rng.normal();
            q.v += shift * rng.normal();
        }
    }
    if rng.unit() < 0.4 {
        stretch(&mut q, rng);
        q.u += 0.5 * shift * rng.normal();
        q.v += 0.5 * shift * rng.normal();
    }
    q
}

/// Best legal pattern found before `clock` runs out. The first start is the
/// bounding-rectangle grid, which is always legal.
pub fn search(shape: &Shape, pieces: usize, gap: f64, seed: u64, clock: Clock) -> Option<Pattern> {
    let mut rng = Rng::new(seed);
    let unit = shape.area.sqrt();
    let mut best: Option<Pattern> = None;
    let mut first = true;
    while first || !clock.out() {
        let mut l = if first {
            mbr_grid(shape, pieces, gap)
        } else {
            start(shape, pieces, gap, &mut rng)
        };
        first = false;
        let size = |l: &Pattern| 1. / l.density(shape);
        let mut weight = 1.;
        let mut cost = size(&l) + weight * overlap(shape, &l, gap, f64::INFINITY) / unit;
        let (mut step, mut refined) = (STEP_START, false);
        for it in 0..TRIES_PER_START {
            if clock.out() {
                break;
            }
            if it % TRIES_PER_WEIGHT == TRIES_PER_WEIGHT - 1 {
                weight *= 2.;
                cost = size(&l) + weight * overlap(shape, &l, gap, f64::INFINITY) / unit;
            }
            let q = mutate(&l, step, unit, &mut rng);
            if q.a < MIN_PERIOD || q.h < MIN_PERIOD {
                continue;
            }
            let base = size(&q);
            let next = if base > cost {
                f64::INFINITY
            } else {
                base + weight * overlap(shape, &q, gap, (cost - base) * unit / weight) / unit
            };
            if next <= cost {
                (l, cost) = (q, next);
                step = (step * STEP_UP).min(STEP_MAX);
                refined = false;
            } else {
                step *= STEP_DOWN;
                if step < STEP_MIN {
                    if refined {
                        break;
                    }
                    refined = true;
                    step = STEP_AGAIN;
                }
            }
        }
        for _ in 0..MAX_GROW {
            if overlap(shape, &l, gap, 0.) == 0. {
                if best.is_none_or(|b| l.density(shape) > b.density(shape)) {
                    best = Some(l);
                }
                break;
            }
            l.scale(GROW);
        }
    }
    best
}

/// Two patterns with alternating rows and one with a single direction, or only
/// the latter when `alternate` is off.
pub fn find(
    shape: &Shape,
    alternate: bool,
    gap: f64,
    secs: f64,
    seed: u64,
    clock: Clock,
) -> Vec<Pattern> {
    let begin = Instant::now();
    let mut jobs = Vec::new();
    if alternate {
        jobs.extend(PAIR_SHARES.map(|share| (2, share)));
    }
    jobs.push((1, if alternate { SINGLE_SHARE } else { 1. }));
    let mut used = 0.;
    let mut found = Vec::new();
    for (i, (pieces, share)) in jobs.into_iter().enumerate() {
        used += share;
        let end = begin + std::time::Duration::from_secs_f64(secs * used);
        let clock = Clock {
            end: end.min(clock.end),
            ..clock
        };
        found.extend(search(shape, pieces, gap, seed + 1000 * i as u64, clock));
    }
    found
}
