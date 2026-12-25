//! Per-type geometry for the CAD core: a signed distance field, boundary
//! samples, interior poles and an overlap depth. The field only steers the
//! search. `apart` measures real edges and is the only test that accepts.
use super::CadOptions;
use crate::{
    Instance, PieceType, Placement,
    geom::{self, Bounds, Point, rotate},
};
use std::f64::consts::{FRAC_PI_2, PI, TAU};

/// Samples per block in the overlap loop. Coordinates of a whole block are
/// computed at once so the compiler can use vector instructions.
const LANES: usize = 8;
/// A pole shallower than this adds nothing to the boundary samples.
const MIN_POLE_MM: f32 = 2.;
/// Boundary samples per piece at most, before every vertex is added.
const MAX_SAMPLES: f64 = 260.;
/// Small circles still need an even ring of samples.
const MIN_CIRCLE_SAMPLES: usize = 16;

/// Position of a piece: its area centroid and its rotation.
#[derive(Clone, Copy, Debug)]
pub struct Pose {
    pub x: f64,
    pub y: f64,
    pub a: f64,
    /// Sine and cosine of `a`.
    pub rot: (f64, f64),
}

impl Pose {
    pub fn new(x: f64, y: f64, a: f64) -> Self {
        Self {
            x,
            y,
            a,
            rot: a.sin_cos(),
        }
    }
}

struct Grid {
    lo: [f32; 2],
    inv: f32,
    nx: usize,
    ny: usize,
    v: Vec<f32>,
}

enum Field {
    Grid(Grid),
    Disk(f32),
}

/// Minimum bounding rectangle. Rotating the piece by `angle` puts its long
/// side `w` on the x axis.
#[derive(Clone, Copy, Debug)]
pub struct Mbr {
    pub angle: f64,
    pub w: f64,
    pub h: f64,
    /// Rectangle center and axis in the piece frame.
    center: Point,
    axis: Point,
}

pub struct Shape {
    pub area: f64,
    /// Largest distance from the centroid.
    pub radius: f64,
    pub centroid: Point,
    /// Vertices around the centroid, empty for a circle.
    pub verts: Vec<Point>,
    pub hull: Vec<Point>,
    pub disk: Option<f64>,
    pub mbr: Mbr,
    /// Interior points and their depth, deepest first.
    pub poles: Vec<(Point, f64)>,
    /// Poles, then boundary samples.
    pub samples: Vec<Point>,
    blocks: Vec<([f32; LANES], [f32; LANES])>,
    field: Field,
}

/// Area centroid in the frame of the input file.
pub fn center(piece: &PieceType) -> Point {
    match piece.radius {
        Some(_) => [0.; 2],
        None => centroid(&piece.verts).1,
    }
}

fn centroid(v: &[Point]) -> (f64, Point) {
    // Work relative to the first vertex to keep digits on shifted input.
    let o = v[0];
    let (mut double, mut c) = (0., [0.; 2]);
    for (a, b) in geom::edges(v) {
        let (a, b) = ([a[0] - o[0], a[1] - o[1]], [b[0] - o[0], b[1] - o[1]]);
        let cross = a[0] * b[1] - b[0] * a[1];
        double += cross;
        c[0] += (a[0] + b[0]) * cross;
        c[1] += (a[1] + b[1]) * cross;
    }
    let k = 1. / (3. * double);
    (0.5 * double.abs(), [o[0] + c[0] * k, o[1] + c[1] * k])
}

fn mbr(hull: &[Point]) -> Mbr {
    let mut best: Option<(f64, Mbr)> = None;
    for (a, b) in geom::edges(hull) {
        let mut angle = -(b[1] - a[1]).atan2(b[0] - a[0]);
        let mut box_ = Bounds::of(hull.iter().map(|&p| rotate(p, angle.sin_cos())));
        let [mut w, mut h] = box_.size();
        if best.as_ref().is_some_and(|(area, _)| w * h >= *area) {
            continue;
        }
        if h > w {
            angle += FRAC_PI_2;
            box_ = Bounds::of(hull.iter().map(|&p| rotate(p, angle.sin_cos())));
            [w, h] = box_.size();
        }
        let mid = [
            0.5 * (box_.lo[0] + box_.hi[0]),
            0.5 * (box_.lo[1] + box_.hi[1]),
        ];
        let back = (-angle).sin_cos();
        best = Some((
            w * h,
            Mbr {
                angle,
                w,
                h,
                center: rotate(mid, back),
                axis: [back.1, back.0],
            },
        ));
    }
    best.expect("a hull has edges").1
}

/// Sides of the smallest box around a piece, as in its `Shape`.
pub fn size(piece: &PieceType) -> [f64; 2] {
    if let Some(r) = piece.radius {
        return [2. * r; 2];
    }
    let verts = around(&piece.verts, centroid(&piece.verts).1);
    let smallest = mbr(&geom::convex_hull(&verts));
    [smallest.w, smallest.h]
}

fn around(verts: &[Point], center: Point) -> Vec<Point> {
    let from = |p: &Point| [p[0] - center[0], p[1] - center[1]];
    verts.iter().map(from).collect()
}

/// Signed distance to the outline, negative inside. Every edge comes with the
/// height of its end, because `ay + dy` can miss that by one rounding step. A row
/// of the grid in between then counts one crossing only, and points far outside
/// the piece look like the inside of it.
fn signed_distance(edges: &[[f64; 6]], x: f64, y: f64) -> f64 {
    let (mut best, mut inside) = (f64::INFINITY, false);
    for &[ax, ay, dx, dy, inv, by] in edges {
        let (px, py) = (x - ax, y - ay);
        let t = ((px * dx + py * dy) * inv).clamp(0., 1.);
        let (ex, ey) = (px - t * dx, py - t * dy);
        best = best.min(ex * ex + ey * ey);
        if (ay > y) != (by > y) && ((dx * py - dy * px > 0.) == (dy > 0.)) {
            inside = !inside;
        }
    }
    let d = best.sqrt();
    if inside { -d } else { d }
}

fn grid(verts: &[Point], opts: &CadOptions) -> Grid {
    let step = opts.sdf_mm;
    let b = Bounds::of(verts.iter().copied());
    let lo = [b.lo[0] - opts.sdf_margin_mm, b.lo[1] - opts.sdf_margin_mm];
    let cells = |i: usize| ((b.size()[i] + 2. * opts.sdf_margin_mm) / step).ceil() as usize + 2;
    let (nx, ny) = (cells(0), cells(1));
    let edges: Vec<_> = geom::edges(verts)
        .map(|(a, b)| {
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            [a[0], a[1], dx, dy, 1. / (dx * dx + dy * dy), b[1]]
        })
        .collect();
    let mut v = Vec::with_capacity(nx * ny);
    for j in 0..ny {
        let y = lo[1] + j as f64 * step;
        v.extend((0..nx).map(|i| signed_distance(&edges, lo[0] + i as f64 * step, y) as f32));
    }
    Grid {
        lo: [lo[0] as f32, lo[1] as f32],
        inv: (1. / step) as f32,
        nx,
        ny,
        v,
    }
}

impl Field {
    /// Value and gradient at a point in the piece frame. Infinite off the grid.
    fn slope(&self, [x, y]: Point) -> (f64, Point) {
        let g = match self {
            Self::Disk(r) => return (x.hypot(y) - f64::from(*r), [x, y]),
            Self::Grid(g) => g,
        };
        let inv = f64::from(g.inv);
        let (fx, fy) = (
            (x - f64::from(g.lo[0])) * inv,
            (y - f64::from(g.lo[1])) * inv,
        );
        if fx < 0. || fy < 0. || fx >= (g.nx - 1) as f64 || fy >= (g.ny - 1) as f64 {
            return (f64::INFINITY, [0.; 2]);
        }
        let k = fy as usize * g.nx + fx as usize;
        let (u, v) = (fx.fract(), fy.fract());
        let [a, b, c, d] = [k, k + 1, k + g.nx, k + g.nx + 1].map(|k| f64::from(g.v[k]));
        let (low, high) = (a + (b - a) * u, c + (d - c) * u);
        let along = (b - a) * (1. - v) + (d - c) * v;
        (low + (high - low) * v, [along, high - low])
    }
}

impl Grid {
    fn at(&self, fx: f32, fy: f32) -> f32 {
        let (i, j) = (fx as usize, fy as usize);
        let (a, b) = (fx - i as f32, fy - j as f32);
        let k = j * self.nx + i;
        let (low, high) = (&self.v[k..k + 2], &self.v[k + self.nx..k + self.nx + 2]);
        (low[0] * (1. - a) + low[1] * a) * (1. - b) + (high[0] * (1. - a) + high[1] * a) * b
    }

    fn poles(&self, count: usize) -> Vec<(Point, f64)> {
        let step = 1. / self.inv;
        let point = |k: usize| {
            [
                self.lo[0] + (k % self.nx) as f32 * step,
                self.lo[1] + (k / self.nx) as f32 * step,
            ]
        };
        let mut used = vec![false; self.v.len()];
        let mut poles = Vec::new();
        for _ in 0..count {
            let deepest = (0..self.v.len())
                .filter(|&k| !used[k])
                .min_by(|&a, &b| self.v[a].total_cmp(&self.v[b]));
            let Some(k) = deepest.filter(|&k| self.v[k] <= -MIN_POLE_MM) else {
                break;
            };
            let (c, depth) = (point(k), -self.v[k]);
            poles.push(([f64::from(c[0]), f64::from(c[1])], f64::from(depth)));
            for (q, used) in used.iter_mut().enumerate() {
                let p = point(q);
                *used |= (p[0] - c[0]).powi(2) + (p[1] - c[1]).powi(2) < depth * depth;
            }
        }
        poles
    }
}

impl Shape {
    pub fn new(piece: &PieceType, opts: &CadOptions) -> Self {
        let mut shape = match piece.radius {
            Some(r) => Self::circle(r, opts),
            None => Self::polygon(&piece.verts, opts),
        };
        // Pad with the last sample: repeating a point never changes a minimum.
        shape.blocks = shape
            .samples
            .chunks(LANES)
            .map(|c| {
                let pick = |i: usize| std::array::from_fn(|k| c[k.min(c.len() - 1)][i] as f32);
                (pick(0), pick(1))
            })
            .collect();
        shape
    }

    fn circle(r: f64, opts: &CadOptions) -> Self {
        let spacing = opts.sample_mm.max(TAU * r / MAX_SAMPLES);
        let n = ((TAU * r / spacing).ceil() as usize).max(MIN_CIRCLE_SAMPLES);
        let mut samples = vec![[0.; 2]];
        samples.extend((0..n).map(|i| {
            let (s, c) = (TAU * i as f64 / n as f64).sin_cos();
            [r * c, r * s]
        }));
        Self {
            area: PI * r * r,
            radius: r,
            centroid: [0.; 2],
            verts: Vec::new(),
            hull: Vec::new(),
            disk: Some(r),
            mbr: Mbr {
                angle: 0.,
                w: 2. * r,
                h: 2. * r,
                center: [0.; 2],
                axis: [1., 0.],
            },
            poles: vec![([0.; 2], r)],
            samples,
            blocks: Vec::new(),
            field: Field::Disk(r as f32),
        }
    }

    fn polygon(input: &[Point], opts: &CadOptions) -> Self {
        let (area, centroid) = centroid(input);
        let verts = around(input, centroid);
        let hull = geom::convex_hull(&verts);
        let grid = grid(&verts, opts);
        let mut poles = grid.poles(opts.poles);
        if poles.is_empty() {
            poles.push((verts[0], 0.));
        }
        let perimeter: f64 = geom::edges(&verts)
            .map(|(a, b)| (b[0] - a[0]).hypot(b[1] - a[1]))
            .sum();
        let spacing = opts.sample_mm.max(perimeter / MAX_SAMPLES);
        let mut samples: Vec<_> = poles.iter().map(|p| p.0).collect();
        for (a, b) in geom::edges(&verts) {
            let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
            let parts = (dx.hypot(dy) / spacing).ceil().max(1.);
            samples.extend((0..parts as usize).map(|q| {
                let t = q as f64 / parts;
                [a[0] + t * dx, a[1] + t * dy]
            }));
        }
        Self {
            area,
            radius: verts.iter().map(|p| p[0].hypot(p[1])).fold(0., f64::max),
            centroid,
            mbr: mbr(&hull),
            hull,
            verts,
            disk: None,
            poles,
            samples,
            blocks: Vec::new(),
            field: Field::Grid(grid),
        }
    }

    /// Bounding box around the centroid at a rotation.
    pub fn bounds(&self, rot: (f64, f64)) -> Bounds {
        match self.disk {
            Some(r) => Bounds {
                lo: [-r, -r],
                hi: [r, r],
            },
            None => Bounds::of(self.hull.iter().map(|&p| rotate(p, rot))),
        }
    }

    pub fn pose(&self, p: &Placement) -> Pose {
        let rot = p.theta.sin_cos();
        let c = rotate(self.centroid, rot);
        Pose {
            x: p.tx + c[0],
            y: p.ty + c[1],
            a: p.theta,
            rot,
        }
    }

    pub fn placement(&self, type_idx: usize, set_id: u32, pose: &Pose) -> Placement {
        let c = rotate(self.centroid, pose.rot);
        Placement {
            type_idx,
            set_id,
            theta: pose.a,
            tx: pose.x - c[0],
            ty: pose.y - c[1],
        }
    }

    /// The sample of `b` deepest in this piece: field value, position on the
    /// sheet, and the way out.
    fn deepest(&self, p: &Pose, b: &Shape, q: &Pose) -> (f64, Point, Point) {
        let (sin, cos) = p.rot;
        let mut best = (f64::INFINITY, [0.; 2], [0.; 2]);
        for s in &b.samples {
            let [x, y] = rotate(*s, q.rot);
            let at = [x + q.x, y + q.y];
            let (value, slope) = self
                .field
                .slope(rotate([at[0] - p.x, at[1] - p.y], (-sin, cos)));
            if value < best.0 {
                best = (value, at, slope);
            }
        }
        (best.0, best.1, rotate(best.2, p.rot))
    }

    /// Smallest field value over the samples of `b`, never above `cap`. Stop
    /// early once it drops below `enough`.
    fn probe(&self, b: &Shape, t: [f32; 2], (s, c): (f32, f32), cap: f32, enough: f32) -> f32 {
        let mut m = cap;
        match &self.field {
            Field::Disk(r) => {
                for (bx, by) in &b.blocks {
                    for k in 0..LANES {
                        let x = c * bx[k] - s * by[k] + t[0];
                        let y = s * bx[k] + c * by[k] + t[1];
                        m = m.min((x * x + y * y).sqrt() - r);
                    }
                    if m < enough {
                        break;
                    }
                }
            }
            Field::Grid(g) => {
                let (ox, oy) = (t[0] - g.lo[0], t[1] - g.lo[1]);
                let (right, top) = ((g.nx - 1) as f32, (g.ny - 1) as f32);
                let (mut fx, mut fy) = ([0f32; LANES], [0f32; LANES]);
                let mut hit = [false; LANES];
                for (bx, by) in &b.blocks {
                    for k in 0..LANES {
                        fx[k] = (c * bx[k] - s * by[k] + ox) * g.inv;
                        fy[k] = (s * bx[k] + c * by[k] + oy) * g.inv;
                        hit[k] = (fx[k] >= 0.) & (fy[k] >= 0.) & (fx[k] < right) & (fy[k] < top);
                    }
                    if hit == [false; LANES] {
                        continue;
                    }
                    for k in 0..LANES {
                        if hit[k] {
                            m = m.min(g.at(fx[k], fy[k]));
                        }
                    }
                    if m < enough {
                        break;
                    }
                }
            }
        }
        m
    }
}

/// True when the two bounding rectangles alone prove a clearance of `gap`.
fn boxes_apart(a: &Shape, p: &Pose, b: &Shape, q: &Pose, d: Point, gap: f64) -> bool {
    let (ua, ub) = (rotate(a.mbr.axis, p.rot), rotate(b.mbr.axis, q.rot));
    let (ca, cb) = (rotate(a.mbr.center, p.rot), rotate(b.mbr.center, q.rot));
    let c = [d[0] + cb[0] - ca[0], d[1] + cb[1] - ca[1]];
    // Cosine and sine between the two boxes project one half size on the other.
    let cos = (ua[0] * ub[0] + ua[1] * ub[1]).abs();
    let sin = (ua[0] * ub[1] - ua[1] * ub[0]).abs();
    let (aw, ah, bw, bh) = (0.5 * a.mbr.w, 0.5 * a.mbr.h, 0.5 * b.mbr.w, 0.5 * b.mbr.h);
    let along = |u: Point| (c[0] * u[0] + c[1] * u[1]).abs();
    let across = |u: Point| (c[1] * u[0] - c[0] * u[1]).abs();
    along(ua) >= aw + bw * cos + bh * sin + gap
        || across(ua) >= ah + bw * sin + bh * cos + gap
        || along(ub) >= bw + aw * cos + ah * sin + gap
        || across(ub) >= bh + aw * sin + ah * cos + gap
}

/// Overlap depth in mm of two pieces that must keep `gap`, zero when they do.
/// `b` is shifted by `off`. Any value above `limit` only means "above limit".
pub fn pen(a: &Shape, p: &Pose, b: &Shape, q: &Pose, off: Point, gap: f64, limit: f64) -> f64 {
    let d = [q.x + off[0] - p.x, q.y + off[1] - p.y];
    let reach = a.radius + b.radius + gap;
    if d[0] * d[0] + d[1] * d[1] >= reach * reach || boxes_apart(a, p, b, q, d, gap) {
        return 0.;
    }
    // Everything below compares f32 with f32. Mixing in the f64 gap would turn
    // its rounding error into a tiny overlap for every close pair.
    let g = gap as f32;
    let enough = g - limit.min(1e9) as f32;
    let ((ps, pc), (qs, qc)) = (p.rot, q.rot);
    let (s, c) = ((pc * qs - ps * qc) as f32, (pc * qc + ps * qs) as f32);
    let into = |(sin, cos): (f64, f64), d: Point| {
        [
            (cos * d[0] + sin * d[1]) as f32,
            (cos * d[1] - sin * d[0]) as f32,
        ]
    };
    let mut m = a.probe(b, into(p.rot, d), (s, c), g, enough);
    if m >= enough {
        m = m.min(b.probe(a, into(q.rot, [-d[0], -d[1]]), (-s, c), m, enough));
    }
    f64::from(g - m)
}

/// Where two pieces overlap most.
#[derive(Clone, Copy, Debug)]
pub struct Contact {
    pub depth: f64,
    /// Sheet coordinates.
    pub at: Point,
    /// Direction that frees the second piece.
    pub normal: Point,
}

/// The deepest overlap of two pieces, as deep as `pen` says.
pub fn contact(a: &Shape, p: &Pose, b: &Shape, q: &Pose, gap: f64) -> Option<Contact> {
    let d = [q.x - p.x, q.y - p.y];
    let depth = pen(a, p, b, q, [0.; 2], gap, f64::INFINITY);
    if depth <= 0. {
        return None;
    }
    let one = a.deepest(p, b, q);
    let two = b.deepest(q, a, p);
    let (_, at, out) = if one.0 <= two.0 { one } else { two };
    let sign = if one.0 <= two.0 { 1. } else { -1. };
    let length = out[0].hypot(out[1]);
    let normal = if length > 1e-6 {
        [sign * out[0] / length, sign * out[1] / length]
    } else {
        // On a ridge of the field. Any direction out will do.
        let length = d[0].hypot(d[1]);
        if length > 1e-6 {
            [d[0] / length, d[1] / length]
        } else {
            [1., 0.]
        }
    };
    Some(Contact { depth, at, normal })
}

/// A placed outline in sheet coordinates for exact checks.
#[derive(Clone, Debug)]
pub struct Outline {
    pub bounds: Bounds,
    pub center: Point,
    pub disk: Option<f64>,
    pub verts: Vec<Point>,
}

impl Default for Outline {
    fn default() -> Self {
        Self {
            bounds: Bounds {
                lo: [0.; 2],
                hi: [0.; 2],
            },
            center: [0.; 2],
            disk: None,
            verts: Vec::new(),
        }
    }
}

impl Outline {
    pub fn new(shape: &Shape, pose: &Pose) -> Self {
        let mut o = Self::default();
        o.set(shape, pose);
        o
    }

    /// Reuse the buffer: builders move one candidate many times.
    pub fn set(&mut self, shape: &Shape, pose: &Pose) {
        self.center = [pose.x, pose.y];
        self.disk = shape.disk;
        self.verts.clear();
        self.verts.extend(shape.verts.iter().map(|&v| {
            let [x, y] = rotate(v, pose.rot);
            [x + pose.x, y + pose.y]
        }));
        self.bounds = match shape.disk {
            Some(r) => Bounds {
                lo: [pose.x - r, pose.y - r],
                hi: [pose.x + r, pose.y + r],
            },
            None => Bounds::of(self.verts.iter().copied()),
        };
    }

    /// Exact test on the real edges: is the clearance at least `gap`?
    pub fn apart(&self, b: &Self, gap: f64) -> bool {
        let g2 = gap * gap;
        if self.bounds.distance2(b.bounds) >= g2 {
            return true;
        }
        match (self.disk, b.disk) {
            (Some(r), Some(s)) => geom::circle_distance(self.center, r, b.center, s) >= gap,
            (Some(r), None) => geom::circle_polygon_distance(self.center, r, &b.verts) >= gap,
            (None, Some(s)) => geom::circle_polygon_distance(b.center, s, &self.verts) >= gap,
            (None, None) => {
                for (p, q) in geom::edges(&self.verts) {
                    let e = Bounds::of([p, q]);
                    if e.distance2(b.bounds) >= g2 {
                        continue;
                    }
                    for (u, v) in geom::edges(&b.verts) {
                        if u[0].max(v[0]) + gap <= e.lo[0]
                            || u[0].min(v[0]) >= e.hi[0] + gap
                            || u[1].max(v[1]) + gap <= e.lo[1]
                            || u[1].min(v[1]) >= e.hi[1] + gap
                        {
                            continue;
                        }
                        if geom::segment_distance2(p, q, u, v) < g2 {
                            return false;
                        }
                    }
                }
                !geom::contains(&self.verts, b.verts[0]) && !geom::contains(&b.verts, self.verts[0])
            }
        }
    }
}

/// Prepare every type, one thread per type up to `threads`.
pub fn prepare(inst: &Instance, opts: &CadOptions, threads: usize) -> Vec<Shape> {
    super::parallel(inst.types.len(), threads, |i| {
        Shape::new(&inst.types[i], opts)
    })
}
