//! Rows along the whole sheet, stacked from the bottom edge up. Each piece
//! sinks into the row below, so rows of different types interlock.
use super::{Builder, RETRY_STEP_MM, Recipe, Table};
use crate::cad::{
    Rng,
    grid::Facing,
    pattern::Pattern,
    shape::{Outline, Pose, Shape},
};
use serde::Deserialize;
use std::f64::consts::PI;

/// Column width of the skyline.
const COLUMN_MM: f64 = 8.;
/// A piece starts at least this share of its length after the one before.
const ADVANCE: f64 = 0.25;
/// Where no piece fits, look again this much further along.
const SKIP_MM: f64 = 40.;
/// A piece is looked for within this many of its lengths.
const WINDOW: f64 = 1.1;
/// Spread of the score factors for picking rows.
const PICK_SPREAD: f64 = 0.15;
/// Length of a row on trial.
const TRIAL_MM: f64 = 2400.;
/// Grid rows skipped in the first look for a place.
const ROW_STEP: usize = 4;
/// Directions kept per type, best single row first.
const MAX_LANES: usize = 4;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RowFill {
    LongEdge,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GapFill {
    Grid,
}

/// The `rows` section of an experiment config.
#[derive(Clone, Debug, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RowOptions {
    pub fill: RowFill,
    pub gap_fill: GapFill,
    pub grid_mm: f64,
    pub types_per_row: usize,
    pub reflow_sets: usize,
}

impl Default for RowOptions {
    fn default() -> Self {
        Self {
            fill: RowFill::LongEdge,
            gap_fill: GapFill::Grid,
            grid_mm: 1.,
            types_per_row: 2,
            reflow_sets: 3,
        }
    }
}

/// The two angles of one row direction of a pattern.
pub struct Lane {
    facings: Vec<Facing>,
}

/// Row directions of the patterns, the densest single row first.
pub fn lanes(shape: &Shape, patterns: &[Pattern], alternate: bool, width: f64) -> Vec<Lane> {
    let turns = if alternate && shape.disk.is_none() {
        2
    } else {
        1
    };
    let mut all: Vec<(f64, f64, Lane)> = Vec::new();
    for l in patterns {
        for d in [[l.a, 0.], [l.b, l.h], [l.b - l.a, l.h], [l.b + l.a, l.h]] {
            let period = d[0].hypot(d[1]);
            let angle = l.angle - d[1].atan2(d[0]);
            let first = Facing::new(shape, angle);
            // Height per piece of a row, alone or as a nested pair.
            let spacing = l.a * l.h / period;
            let value = shape.area / (period * first.h.min(spacing.max(0.5 * first.h)));
            let same = |a: f64| {
                let d = (a - angle).rem_euclid(PI);
                d.min(PI - d) < 1e-2
            };
            if first.h > width || all.iter().any(|o| same(o.1)) {
                continue;
            }
            let facings = (0..turns)
                .map(|k| Facing::new(shape, angle + PI * k as f64))
                .collect();
            all.push((value, angle, Lane { facings }));
        }
    }
    all.sort_by(|a, b| b.0.total_cmp(&a.0));
    all.truncate(MAX_LANES);
    all.into_iter().map(|(_, _, lane)| lane).collect()
}

/// Highest used point per column.
#[derive(Clone, Default)]
pub struct Skyline(Vec<f64>);

impl Skyline {
    pub fn new(length: f64) -> Self {
        Self(vec![0.; (length / COLUMN_MM) as usize + 2])
    }

    fn columns(&self, from: f64, to: f64) -> std::ops::RangeInclusive<usize> {
        let at = |x: f64| ((x / COLUMN_MM).max(0.) as usize).min(self.0.len() - 1);
        at(from)..=at(to)
    }

    fn lowest(&self, from: f64, to: f64) -> f64 {
        let part = &self.0[self.columns(from, to)];
        part.iter().copied().fold(f64::INFINITY, f64::min)
    }

    fn raise(&mut self, piece: &Outline) {
        let b = piece.bounds;
        let columns = self.columns(b.lo[0], b.hi[0]);
        if let Some(r) = piece.disk {
            for k in columns {
                let x = ((k as f64 + 0.5) * COLUMN_MM - piece.center[0]).clamp(-r, r);
                self.0[k] = self.0[k].max(piece.center[1] + (r * r - x * x).sqrt());
            }
            return;
        }
        for (p, q) in crate::geom::edges(&piece.verts) {
            let (p, q) = if p[0] <= q[0] { (p, q) } else { (q, p) };
            let slope = (q[1] - p[1]) / (q[0] - p[0]).max(1e-9);
            for k in self.columns(p[0], q[0]) {
                let x = ((k as f64 + 0.5) * COLUMN_MM).clamp(p[0], q[0]);
                self.0[k] = self.0[k].max(p[1] + (x - p[0]) * slope);
            }
        }
    }

    fn area_above(&self, old: &Self) -> f64 {
        let rise = self.0.iter().zip(&old.0).map(|(a, b)| a - b);
        COLUMN_MM * rise.sum::<f64>()
    }
}

/// One row: a type with its direction, and what follows when that one ends.
pub type Row = Vec<(usize, usize)>;

/// How a worker lays rows. It changes between two builds.
#[derive(Clone, Debug)]
pub struct RowRecipe {
    /// Rows from the bottom up. When empty, the builder picks them one by one.
    pub rows: Vec<Row>,
    /// Price of a gap along the row, against height.
    pull: Vec<f64>,
    /// Score factor per type for picking rows.
    weight: Vec<f64>,
    /// Row direction per type for picking rows.
    lane: Vec<usize>,
    /// Types that get no rows of their own.
    small: Vec<bool>,
    /// Rows end here, between the sheet end and the strip to beat.
    reach: f64,
}

impl RowRecipe {
    pub fn new(small: Vec<bool>) -> Self {
        let n = small.len();
        Self {
            rows: Vec::new(),
            pull: vec![1.; n],
            weight: vec![1.; n],
            lane: vec![0; n],
            small,
            reach: 0.5,
        }
    }

    /// Have all rows picked again, with other preferences.
    pub fn restart(&mut self, lanes: &[Vec<Lane>], rng: &mut Rng) {
        self.rows.clear();
        for w in &mut self.weight {
            *w = (PICK_SPREAD * rng.normal()).exp();
        }
        for p in &mut self.pull {
            *p = (0.5 * rng.normal() + 0.3).exp();
        }
        for (l, lanes) in self.lane.iter_mut().zip(lanes) {
            *l = if lanes.is_empty() || rng.unit() < 0.6 {
                0
            } else {
                rng.below(lanes.len())
            };
        }
        self.reach = rng.unit();
    }

    /// Change one row, or how rows are laid.
    pub fn change(&mut self, lanes: &[Vec<Lane>], rng: &mut Rng) {
        let types: Vec<_> = (0..lanes.len())
            .filter(|&t| !self.small[t] && !lanes[t].is_empty())
            .collect();
        if types.is_empty() {
            return;
        }
        let pick = |rng: &mut Rng| {
            let t = types[rng.below(types.len())];
            // The first directions are the likely ones.
            let some = 1 + rng.below(lanes[t].len());
            (t, rng.below(some))
        };
        let n = self.rows.len();
        if n == 0 {
            return self.restart(lanes, rng);
        }
        let i = rng.below(n);
        match rng.below(10) {
            0 => self.rows.swap(i, rng.below(n)),
            1 | 2 => self.rows.swap(i, (i + 1) % n),
            3 => self.rows[i][0] = pick(rng),
            4 => self.rows.insert(i, vec![pick(rng)]),
            5 => drop(self.rows.remove(i)),
            6 => {
                self.rows[i].truncate(1);
                if rng.below(4) > 0 {
                    let next = pick(rng);
                    self.rows[i].push(next);
                }
            }
            7 => {
                let t = self.rows[i][0].0;
                self.rows[i][0].1 = rng.below(lanes[t].len());
            }
            8 => self.pull[self.rows[i][0].0] = (0.7 * rng.normal() + 0.4).exp(),
            _ => self.reach = rng.unit(),
        }
    }
}

/// State to return to after a trial row.
struct Mark {
    placed: usize,
    len: f64,
}

impl Table<'_> {
    fn undo(&mut self, mark: &Mark) {
        self.sheet.clone_from(&self.below);
        self.skyline.clone_from(&self.edge);
        for column in &mut self.bins {
            while column.last().is_some_and(|c| c.0 as usize >= mark.placed) {
                column.pop();
            }
        }
        self.placed.truncate(mark.placed);
        self.len = mark.len;
    }

    fn seat_piece(&mut self, t: usize, pose: Pose) {
        self.place(t, pose);
        let k = self.placed.len() - 1;
        self.skyline.raise(&self.outlines[k]);
    }

    /// Cheapest free spot from `from` on: low, and close to the piece before.
    fn seat(
        &mut self,
        t: usize,
        f: &Facing,
        from: f64,
        end: f64,
        pull: f64,
    ) -> Option<(f64, Pose)> {
        let rows = f.rows(self.kit.inst.w).checked_sub(1)?;
        let first = from.ceil().max(0.) as usize;
        let last = (end - f.w).floor();
        if last < first as f64 {
            return None;
        }
        let last = (last as usize).min(first + (WINDOW * f.w) as usize);
        let floor = self.skyline.lowest(first as f64, last as f64 + f.w) as usize;
        let (along, up) = (pull * f.h, f.w);
        let mut best: Option<(f64, usize, Pose)> = None;
        // Every few rows first, then all rows around the best one.
        for fine in [false, true] {
            let (low, high) = match &best {
                None if fine => return None,
                None => (floor, rows),
                Some((_, y, _)) => (floor.max(y + 1 - ROW_STEP), rows.min(y + ROW_STEP - 1)),
            };
            for y in (low..=high).step_by(if fine { 1 } else { ROW_STEP }) {
                let most = best.as_ref().map_or(f64::INFINITY, |b| b.0);
                let base = up * (y - floor) as f64;
                if base >= most {
                    break;
                }
                let limit = last.min(first + ((most - base) / along).min(1e6) as usize);
                let mut x = first;
                while let Some(found) = self.sheet.seek(f, y, x, limit) {
                    let cost = base + along * (found - first) as f64;
                    if cost >= most {
                        break;
                    }
                    let pose = f.at(found as f64, y as f64);
                    if self.free(t, &pose) {
                        best = Some((cost, y, pose));
                        break;
                    }
                    x = found + RETRY_STEP_MM;
                }
            }
        }
        best.map(|(cost, _, pose)| (up * floor as f64 + cost, pose))
    }

    /// Lay up to `count` pieces from `from` to `end`. Returns the number laid
    /// and where the row stopped.
    fn lay(
        &mut self,
        t: usize,
        lane: usize,
        count: usize,
        from: f64,
        end: f64,
        pull: f64,
    ) -> (usize, f64) {
        let kit = self.kit;
        let (mut from, mut stop) = (from, from);
        let mut done = 0;
        while done < count && !self.over() {
            let mut best: Option<(f64, &Facing, Pose)> = None;
            for f in &kit.lanes[t][lane].facings {
                if let Some((cost, pose)) = self.seat(t, f, from, end, pull)
                    && best.as_ref().is_none_or(|b| cost < b.0)
                {
                    best = Some((cost, f, pose));
                }
            }
            let Some((_, f, pose)) = best else {
                from += SKIP_MM;
                if from >= end {
                    break;
                }
                continue;
            };
            let pose = self.slide(t, f, pose, -1.);
            from = pose.x + f.lo[0] + ADVANCE * f.w;
            stop = from;
            self.seat_piece(t, pose);
            done += 1;
        }
        (done, stop)
    }

    /// Lay one row of the pieces that are left. Returns the area laid times the
    /// weights.
    fn row(&mut self, row: &Row, recipe: &RowRecipe, left: &mut [usize], end: f64) -> f64 {
        let (mut from, mut value) = (0., 0.);
        for &(t, lane) in row {
            let (count, stop) = self.lay(t, lane, left[t], from, end, recipe.pull[t]);
            left[t] -= count;
            value += recipe.weight[t] * count as f64 * self.kit.shapes[t].area;
            from = stop;
        }
        value
    }

    /// The row with the most area for the height it takes.
    fn pick_row(&mut self, recipe: &RowRecipe, left: &[usize], end: f64) -> Option<Row> {
        let kit = self.kit;
        self.below.clone_from(&self.sheet);
        self.edge.clone_from(&self.skyline);
        let mark = Mark {
            placed: self.placed.len(),
            len: self.len,
        };
        let mut best: Option<(f64, Row)> = None;
        let open = |t: usize| left[t] > 0 && !recipe.small[t] && !kit.lanes[t].is_empty();
        for t in (0..left.len()).filter(|&t| open(t)) {
            let next = (0..left.len()).filter(|&u| u != t && open(u));
            let next = next.max_by(|&a, &b| kit.shapes[a].area.total_cmp(&kit.shapes[b].area));
            let row: Row = [Some(t), next]
                .into_iter()
                .flatten()
                .take(kit.rows.types_per_row)
                .map(|t| (t, recipe.lane[t]))
                .collect();
            let value = self.row(&row, recipe, &mut left.to_vec(), end.min(TRIAL_MM));
            let score = value / self.skyline.area_above(&self.edge).max(1.);
            self.undo(&mark);
            if value > 0. && best.as_ref().is_none_or(|b| score > b.0) {
                best = Some((score, row));
            }
        }
        best.map(|b| b.1)
    }

    /// First column where `fill` should look for room for a type: anywhere for
    /// small pieces, and where the rows leave enough height for the others.
    pub fn room(&self, t: usize, recipe: &Recipe) -> usize {
        if recipe.rows.small[t] {
            return 0;
        }
        let heights = self.kit.facings[t].iter().map(|f| f.h);
        let top = self.kit.inst.w - heights.fold(f64::INFINITY, f64::min);
        let free = self.skyline.0.iter().position(|&y| y <= top);
        free.map_or(0, |k| (k as f64 * COLUMN_MM) as usize)
    }

    /// Stack rows. The rest is up to `fill`.
    pub fn rows(&mut self, recipe: &Recipe, left: &mut [usize]) -> bool {
        let r = &recipe.rows;
        let full = self.kit.inst.l;
        let far = if self.limit.is_finite() {
            self.limit
        } else {
            1.1 * full
        };
        let end = full + r.reach * (far - full).max(0.);
        self.skyline = Skyline::new(self.cap);
        self.used.clear();
        let picking = r.rows.is_empty();
        for i in 0.. {
            if self.over() {
                return false;
            }
            let row = if picking {
                self.pick_row(r, left, end)
            } else {
                r.rows.get(i).cloned()
            };
            let Some(row) = row else { break };
            let before = self.placed.len();
            self.row(&row, r, left, end);
            if self.placed.len() > before {
                self.used.push(row);
            }
        }
        true
    }

    /// Take the last sets off the end and fill it again in another order. Keep
    /// the shorter strip.
    pub fn reflow(&mut self, recipe: &Recipe, rng: &mut Rng) {
        let kit = self.kit;
        let old = (self.placed.clone(), self.len);
        let right = |(t, pose): (usize, Pose)| pose.x + kit.shapes[t].bounds(pose.rot).hi[0];
        let mut stay = old.0.clone();
        stay.sort_by(|&a, &b| right(b).total_cmp(&right(a)));
        let mut left = vec![0; kit.shapes.len()];
        stay.retain(|&(t, _)| {
            let full = left[t] == kit.rows.reflow_sets * kit.inst.types[t].qty as usize;
            left[t] += usize::from(!full);
            full
        });
        self.clear();
        self.skyline = Skyline::new(self.cap);
        for (t, pose) in stay {
            self.seat_piece(t, pose);
        }
        let mut again = recipe.clone();
        for _ in 0..1 + rng.below(3) {
            again.change(Builder::Left, kit, rng);
        }
        let limit = std::mem::replace(&mut self.limit, old.1);
        let done = self.fill_all(&again, &left, Builder::Rows);
        self.limit = limit;
        if !done || self.len >= old.1 {
            (self.placed, self.len) = old;
        }
    }
}
