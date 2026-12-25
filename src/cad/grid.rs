//! One-millimeter bit grid of the strip. A set bit means "too close to a
//! placed piece". The grid only proposes positions. Exact edge tests decide.
use super::shape::{Outline, Pose, Shape};
use crate::geom::{self, Point, rotate};

#[derive(Default)]
pub struct Sheet {
    /// Highest usable row. Rows run from 0 to `width` inclusive.
    width: usize,
    /// Highest usable column.
    length: usize,
    words: usize,
    bits: Vec<u64>,
}

/// One rotation of a type, relative to the lower left corner of its box.
#[derive(Clone, Debug)]
pub struct Facing {
    pub angle: f64,
    pub w: f64,
    pub h: f64,
    /// Box corner relative to the centroid.
    pub lo: Point,
    /// Sample points as (row, column) cells.
    cells: Vec<(u32, u32)>,
}

impl Facing {
    pub fn new(shape: &Shape, angle: f64) -> Self {
        let rot = angle.sin_cos();
        let b = shape.bounds(rot);
        let mut cells: Vec<_> = shape
            .samples
            .iter()
            .map(|&p| {
                let [x, y] = rotate(p, rot);
                (
                    (y - b.lo[1] + 0.5).max(0.) as u32,
                    (x - b.lo[0] + 0.5).max(0.) as u32,
                )
            })
            .collect();
        spread(&mut cells);
        let [w, h] = b.size();
        Self {
            angle,
            w,
            h,
            lo: b.lo,
            cells,
        }
    }

    /// Pose with the box corner at (x, y).
    pub fn at(&self, x: f64, y: f64) -> Pose {
        Pose::new(x - self.lo[0], y - self.lo[1], self.angle)
    }

    /// Number of whole-millimeter rows where the box fits the sheet width.
    pub fn rows(&self, width: f64) -> usize {
        let free = width - self.h;
        if free < 0. { 0 } else { free as usize + 1 }
    }
}

/// Put far-apart points next to each other. A blocked word is then full after
/// a few lookups instead of after a walk along one edge.
fn spread(cells: &mut Vec<(u32, u32)>) {
    let mut seen = std::collections::HashSet::new();
    cells.retain(|&c| seen.insert(c));
    let n = cells.len();
    // A stride near the golden section, made coprime to n, visits all indices.
    let gcd = |mut a: usize, mut b: usize| {
        while b > 0 {
            (a, b) = (b, a % b);
        }
        a
    };
    let mut stride = ((n as f64 * 0.618) as usize).max(1);
    while gcd(stride, n) != 1 {
        stride += 1;
    }
    *cells = (0..n).map(|i| cells[i * stride % n]).collect();
}

impl Clone for Sheet {
    fn clone(&self) -> Self {
        let mut copy = Self::default();
        copy.clone_from(self);
        copy
    }

    /// Reuses the buffer.
    fn clone_from(&mut self, other: &Self) {
        (self.width, self.length, self.words) = (other.width, other.length, other.words);
        self.bits.clone_from(&other.bits);
    }
}

impl Sheet {
    pub fn new(width: f64, length: f64) -> Self {
        let (width, length) = (width as usize, length as usize);
        let words = length / 64 + 4;
        Self {
            width,
            length,
            words,
            // One spare row: a box in a fractional width can round up.
            bits: vec![0; (width + 2) * words],
        }
    }

    pub fn clear(&mut self) {
        self.bits.fill(0);
    }

    /// First free column at or after `x`, up to `limit`, for a box corner in
    /// row `y`. Every sample cell must be clear.
    pub fn seek(&self, f: &Facing, y: usize, mut x: usize, limit: usize) -> Option<usize> {
        let stride = 64 * self.words;
        while x <= limit {
            let base = y * stride + x;
            let mut blocked = 0;
            for &(dy, dx) in &f.cells {
                let bit = base + dy as usize * stride + dx as usize;
                let k = bit / 64;
                let shift = (bit % 64) as u32;
                let [low, high] = self.bits[k..k + 2] else {
                    unreachable!()
                };
                blocked |= (low >> shift) | ((high << 1) << (63 - shift));
                if blocked == u64::MAX {
                    break;
                }
            }
            if blocked != u64::MAX {
                x += (!blocked).trailing_zeros() as usize;
                return (x <= limit).then_some(x);
            }
            x += 64;
        }
        None
    }

    /// Block every cell closer than `gap` to a placed piece.
    pub fn stamp(&mut self, piece: &Outline, gap: f64) {
        let bottom = |y: f64| y.ceil().max(0.) as usize;
        let top = self.width;
        if let Some(r) = piece.disk {
            let [x, y] = piece.center;
            let reach = r + gap;
            for row in bottom(y - reach)..=((y + reach).max(0.) as usize).min(top) {
                let dy = row as f64 - y;
                let half = (reach * reach - dy * dy).max(0.).sqrt();
                self.block(row, x - half, x + half);
            }
            return;
        }
        // The border: a slice through all points within `gap` of one edge is
        // one interval. Its ends lie on a round cap or on a shifted edge.
        for (a, b) in geom::edges(&piece.verts) {
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let k = gap / dx.hypot(dy);
            let shift = [-dy * k, dx * k];
            let (lo, hi) = (a[1].min(b[1]) - gap, a[1].max(b[1]) + gap);
            for row in bottom(lo)..=(hi.max(0.) as usize).min(top) {
                let y = row as f64;
                let (mut left, mut right) = (f64::INFINITY, f64::NEG_INFINITY);
                for c in [a, b] {
                    let rest = gap * gap - (y - c[1]) * (y - c[1]);
                    if rest > 0. {
                        let half = rest.sqrt();
                        left = left.min(c[0] - half);
                        right = right.max(c[0] + half);
                    }
                }
                for side in [-1., 1.] {
                    let t = (y - a[1] - side * shift[1]) / dy;
                    if (0. ..=1.).contains(&t) {
                        let x = a[0] + side * shift[0] + t * dx;
                        left = left.min(x);
                        right = right.max(x);
                    }
                }
                self.block(row, left, right);
            }
        }
        // The inside, between pairs of crossings.
        let b = piece.bounds;
        let mut cuts = Vec::with_capacity(8);
        for row in bottom(b.lo[1])..=(b.hi[1].max(0.) as usize).min(top) {
            let y = row as f64;
            cuts.clear();
            cuts.extend(
                geom::edges(&piece.verts)
                    .filter(|(p, q)| (p[1] > y) != (q[1] > y))
                    .map(|(p, q)| p[0] + (y - p[1]) / (q[1] - p[1]) * (q[0] - p[0])),
            );
            cuts.sort_unstable_by(f64::total_cmp);
            for pair in cuts.chunks_exact(2) {
                self.block(row, pair[0], pair[1]);
            }
        }
    }

    /// Set the cells with left <= x <= right.
    fn block(&mut self, y: usize, left: f64, right: f64) {
        let (x0, x1) = (left.ceil().max(0.), right.floor().min(self.length as f64));
        if x0 <= x1 {
            self.fill(y, x0 as usize, x1 as usize);
        }
    }

    fn fill(&mut self, y: usize, x0: usize, x1: usize) {
        let row = &mut self.bits[y * self.words..(y + 1) * self.words];
        let (first, last) = (x0 / 64, x1 / 64);
        let head = u64::MAX << (x0 % 64);
        let tail = u64::MAX >> (63 - x1 % 64);
        if first == last {
            row[first] |= head & tail;
            return;
        }
        row[first] |= head;
        row[first + 1..last].fill(u64::MAX);
        row[last] |= tail;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        cad::{CadOptions, shape},
        io::parse_instance,
    };

    /// The lowest corner of these triangles lies on a row of the distance grid,
    /// up to rounding. Half of that row, far outside the piece, once counted as
    /// inside and gave sample points there. `seek` then read behind the last row.
    #[test]
    fn a_corner_on_a_row_of_the_distance_grid_gives_no_sample_outside() {
        for [a, b, c, d] in [
            [55, 101, 0, 251],
            [119, 73, 0, 292],
            [214, 84, 119, 278],
            [227, 54, 35, 326],
        ] {
            let inst = parse_instance(&format!(
                r#"{{"L":600,"W":400,"pieces":[
                    {{"id":"t","quantity":1,"vertices":[[0,0],[{a},{b}],[{c},{d}]]}}]}}"#
            ))
            .unwrap();
            let shape = &shape::prepare(&inst, &CadOptions::default(), 1)[0];
            for k in 0..72 {
                let f = Facing::new(shape, k as f64 * 5f64.to_radians());
                let (top, right) = ((f.h + 0.5) as u32, (f.w + 0.5) as u32);
                assert!(f.cells.iter().all(|&(y, x)| y <= top && x <= right));
                let last = f.rows(inst.w) - 1;
                let limit = (inst.l - f.w) as usize;
                assert_eq!(
                    Sheet::new(inst.w, inst.l).seek(&f, last, limit, limit),
                    Some(limit)
                );
            }
        }
    }
}
