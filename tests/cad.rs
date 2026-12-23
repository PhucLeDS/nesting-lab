//! The CAD core: overlap depth, patterns, bit grid and construction limits.
use hpfn::{
    PieceType,
    cad::{
        CadOptions, Clock, Rng,
        grid::{Facing, Sheet},
        parallel, pattern,
        shape::{Outline, Pose, Shape, contact, pen},
    },
    geom::{self, Point, rotate},
    io::read_instance,
};
use std::{
    f64::consts::{PI, TAU},
    sync::atomic::AtomicBool,
    time::{Duration, Instant},
};

fn polygon(verts: &[Point]) -> PieceType {
    PieceType {
        id: "p".into(),
        qty: 1,
        verts: verts.to_vec(),
        radius: None,
    }
}

fn shape(verts: &[Point]) -> Shape {
    Shape::new(&polygon(verts), &CadOptions::default())
}

fn rectangle(w: f64, h: f64) -> Shape {
    shape(&[[0., 0.], [w, 0.], [w, h], [0., h]])
}

fn circle(r: f64) -> Shape {
    let piece = PieceType {
        id: "c".into(),
        qty: 1,
        verts: Vec::new(),
        radius: Some(r),
    };
    Shape::new(&piece, &CadOptions::default())
}

fn depth(a: &Shape, p: &Pose, b: &Shape, q: &Pose, gap: f64) -> f64 {
    pen(a, p, b, q, [0.; 2], gap, f64::INFINITY)
}

/// Every piece of a few files that the solver was not tuned on.
fn training_types() -> Vec<PieceType> {
    ["000000", "000010", "000700"]
        .iter()
        .flat_map(|name| {
            read_instance(format!("data/train/set_{name}.json"))
                .unwrap()
                .types
        })
        .collect()
}

#[test]
fn identical_stacked_pieces_overlap_by_the_pole_radius() {
    let opts = CadOptions::default();
    for piece in training_types() {
        let shape = Shape::new(&piece, &opts);
        let deepest = shape.poles[0].1;
        assert!(deepest > 5., "{}: {deepest}", piece.id);
        for angle in [0., 0.3, 2.] {
            let pose = Pose::new(500., 400., angle);
            let d = depth(&shape, &pose, &shape, &pose, 1.06);
            // The grid step is the only loss between a pole and its reading.
            assert!(d >= deepest - 1e-3, "{}: {d} < {deepest}", piece.id);
        }
    }
}

#[test]
fn parallel_rectangles_beyond_the_gap_do_not_overlap_at_all() {
    let a = rectangle(300., 80.);
    for angle in [0., 0.7, PI / 2.] {
        let p = Pose::new(1000., 700., angle);
        let step = 80. + 1.2;
        let q = Pose::new(1000. - step * angle.sin(), 700. + step * angle.cos(), angle);
        assert_eq!(depth(&a, &p, &a, &q, 1.06), 0.);
        let q = Pose::new(1000. - 80.5 * angle.sin(), 700. + 80.5 * angle.cos(), angle);
        let d = depth(&a, &p, &a, &q, 1.06);
        assert!((d - 0.56).abs() < 0.01, "{d}");
    }
}

#[test]
fn nested_pieces_are_caught_and_notches_are_usable() {
    let frame = rectangle(400., 300.);
    let small = rectangle(20., 20.);
    let at = |x, y| Pose::new(x, y, 0.2);
    let base = Pose::new(500., 500., 0.);
    let d = depth(&frame, &base, &small, &at(500., 500.), 1.06);
    assert!(d > 50., "{d}");
    let outer = Outline::new(&frame, &base);
    assert!(!outer.apart(&Outline::new(&small, &at(500., 500.)), 1.002));

    // A U shape with a 100 mm wide notch, open at the top.
    let u = shape(&[
        [0., 0.],
        [300., 0.],
        [300., 200.],
        [200., 200.],
        [200., 50.],
        [100., 50.],
        [100., 200.],
        [0., 200.],
    ]);
    let block = rectangle(97., 100.);
    let base = Pose::new(u.centroid[0], u.centroid[1], 0.);
    let inside = Pose::new(150., 51.5 + 50., 0.);
    assert_eq!(depth(&u, &base, &block, &inside, 1.06), 0.);
    let (outer, inner) = (Outline::new(&u, &base), Outline::new(&block, &inside));
    assert!(outer.apart(&inner, 1.002) && inner.apart(&outer, 1.002));
    let low = Pose::new(150., 50.5 + 50., 0.);
    assert!(depth(&u, &base, &block, &low, 1.06) > 0.5);
    assert!(!outer.apart(&Outline::new(&block, &low), 1.002));
}

/// A push along the normal by the depth separates the pieces.
#[test]
fn contacts_point_the_way_out() {
    let gap = 1.12;
    let (brick, disk) = (rectangle(100., 40.), circle(30.));
    for turn in [0., 0.4, 2.] {
        let at = |x: f64, y: f64, a: f64| {
            let [x, y] = rotate([x, y], f64::sin_cos(turn));
            Pose::new(500. + x, 300. + y, a + turn)
        };
        let origin = at(0., 0., 0.);
        let cases = [
            (&brick, &brick, at(10., 35., 0.), [0., 1.], 5.),
            (&brick, &brick, at(-95., 3., 0.), [-1., 0.], 5.),
            (&brick, &disk, at(20., -45., 0.), [0., -1.], 5.),
            (&disk, &disk, at(57., 0., 0.), [1., 0.], 3.),
        ];
        for (a, b, q, normal, depth) in cases {
            let c = contact(a, &origin, b, &q, gap).unwrap();
            assert_eq!(c.depth, pen(a, &origin, b, &q, [0.; 2], gap, f64::INFINITY));
            assert!((c.depth - depth - gap).abs() < 0.1, "{c:?}");
            let n = rotate(normal, f64::sin_cos(turn));
            assert!(n[0] * c.normal[0] + n[1] * c.normal[1] > 0.99, "{c:?}");
            let push = c.depth + 0.1;
            let (x, y) = (q.x + push * c.normal[0], q.y + push * c.normal[1]);
            assert!(contact(a, &origin, b, &Pose { x, y, ..q }, gap).is_none());
            // The other way round, the same push frees the other piece.
            let back = contact(b, &q, a, &origin, gap).unwrap();
            assert!(back.normal[0] * c.normal[0] + back.normal[1] * c.normal[1] < -0.99);
        }
    }
}

#[test]
fn circles_meet_circles_and_polygons() {
    let (a, b) = (circle(50.), circle(30.));
    let r = rectangle(200., 100.);
    let origin = Pose::new(0., 0., 0.);
    for turn in 0..16 {
        let (s, c) = (TAU * f64::from(turn) / 16.).sin_cos();
        let at = |d: f64| Pose::new(d * c, d * s, 1.);
        assert_eq!(depth(&a, &origin, &b, &at(81.2), 1.06), 0.);
        // Even ring samples keep the reading close to the real depth.
        let d = depth(&a, &origin, &b, &at(75.), 1.06);
        assert!((d - 6.06).abs() < 0.3, "{d}");
        let (x, y) = (Outline::new(&a, &origin), Outline::new(&b, &at(81.01)));
        assert!(x.apart(&y, 1.002));
        assert!(!x.apart(&Outline::new(&b, &at(80.99)), 1.002));
    }
    let above = |gap: f64| Pose::new(0., 50. + 30. + gap, 0.);
    assert_eq!(depth(&r, &origin, &b, &above(1.2), 1.06), 0.);
    assert!(depth(&r, &origin, &b, &above(-5.), 1.06) > 5.5);
    assert!(Outline::new(&r, &origin).apart(&Outline::new(&b, &above(1.01)), 1.002));
    assert!(!Outline::new(&r, &origin).apart(&Outline::new(&b, &above(0.99)), 1.002));
}

#[test]
fn outlines_agree_with_the_reference_distance() {
    let opts = CadOptions::default();
    let shapes: Vec<_> = training_types()
        .iter()
        .map(|t| Shape::new(t, &opts))
        .collect();
    let mut rng = Rng::new(3);
    let mut near = 0;
    for _ in 0..4000 {
        let (a, b) = (
            &shapes[rng.below(shapes.len())],
            &shapes[rng.below(shapes.len())],
        );
        let p = Pose::new(0., 0., TAU * rng.unit());
        let reach = (0.2 + 0.9 * rng.unit()) * (a.radius + b.radius);
        let (s, c) = (TAU * rng.unit()).sin_cos();
        let q = Pose::new(reach * c, reach * s, TAU * rng.unit());
        let world = |shape: &Shape, pose: &Pose| -> Vec<Point> {
            shape
                .verts
                .iter()
                .map(|&v| {
                    let [x, y] = geom::rotate(v, pose.rot);
                    [x + pose.x, y + pose.y]
                })
                .collect()
        };
        let exact = geom::polygon_distance(&world(a, &p), &world(b, &q));
        near += usize::from(exact < 20.);
        let (x, y) = (Outline::new(a, &p), Outline::new(b, &q));
        for gap in [1.002, 5., 40.] {
            assert_eq!(x.apart(&y, gap), exact >= gap, "distance {exact}");
        }
    }
    assert!(near > 500, "{near}");
}

/// Densities measured on the prototype with 4 to 12 seconds per type.
#[test]
fn patterns_reach_the_reference_densities() {
    let cases = [
        ("000000", "piece1", 0.906, 0.942),
        ("000000", "piece2", 0.917, 0.949),
        ("000000", "piece4", 0.880, 0.939),
        ("000700", "piece1", 0.922, 0.953),
        ("000700", "piece2", 0.804, 0.912),
        ("000700", "piece3", 0.837, 0.899),
        ("000029", "piece4", 0.872, 0.),
    ];
    let never = AtomicBool::new(false);
    let found = parallel(cases.len(), 7, |i| {
        let (file, id, single, pair) = cases[i];
        let inst = read_instance(format!("data/train/set_{file}.json")).unwrap();
        let piece = inst.types.iter().find(|t| t.id == id).unwrap();
        let shape = Shape::new(piece, &CadOptions::default());
        let clock = Clock {
            end: Instant::now() + Duration::from_secs(20),
            cancel: &never,
        };
        let all = pattern::find(&shape, true, 1.2, 12., 1, clock);
        let best = |pieces| {
            all.iter()
                .filter(|l| l.pieces == pieces)
                .map(|l| l.density(&shape))
                .fold(0., f64::max)
        };
        // Check each pattern on real edges over a block of copies.
        for l in &all {
            assert!(l.density(&shape) < 1.);
            let copies: Vec<_> = (-3..=3)
                .flat_map(|j| (-3..=3).map(move |k| (f64::from(j), f64::from(k))))
                .flat_map(|(j, k)| {
                    let (x, y) = (k * l.a + j * l.b, j * l.h);
                    let first = Pose::new(x, y, l.angle);
                    let second = Pose::new(x + l.u, y + l.v, l.angle + PI);
                    [first, second].into_iter().take(l.pieces)
                })
                .map(|p| Outline::new(&shape, &p))
                .collect();
            for (n, a) in copies.iter().enumerate() {
                assert!(copies[..n].iter().all(|b| a.apart(b, 1.)), "{file} {id}");
            }
        }
        (best(1), best(2), single, pair)
    });
    for ((file, id, ..), (one, two, single, pair)) in cases.iter().zip(found) {
        println!("{file} {id}: single {one:.3} ({single}) pair {two:.3} ({pair})");
        assert!(one >= single - 0.015, "{file} {id}: {one} < {single}");
        assert!(two >= pair - 0.015, "{file} {id}: {two} < {pair}");
    }
}

#[test]
fn grid_proposals_that_pass_the_exact_test_keep_the_gap() {
    let opts = CadOptions::default();
    let types = training_types();
    let shapes: Vec<_> = types.iter().map(|t| Shape::new(t, &opts)).collect();
    let mut rng = Rng::new(11);
    let (width, length) = (1500., 1400.);
    let (mut proposed, mut accepted, mut positions) = (0, 0, 0);
    while positions < 10_000 {
        // Scatter a few separate pieces, then probe the free space.
        let mut sheet = Sheet::new(width, 3000.);
        let mut placed: Vec<(usize, Pose)> = Vec::new();
        for _ in 0..12 {
            let t = rng.below(shapes.len());
            let f = Facing::new(&shapes[t], TAU * rng.unit());
            let pose = f.at(rng.unit() * length, rng.unit() * (width - f.h).max(0.));
            let o = Outline::new(&shapes[t], &pose);
            let clear = |&(k, ref q): &(usize, Pose)| o.apart(&Outline::new(&shapes[k], q), 2.);
            if f.h < width && placed.iter().all(clear) {
                sheet.stamp(&o, opts.stamp_gap_mm);
                placed.push((t, pose));
            }
        }
        for _ in 0..500 {
            positions += 1;
            let t = rng.below(shapes.len());
            let f = Facing::new(&shapes[t], TAU * rng.unit());
            let Some(rows) = f.rows(width).checked_sub(1) else {
                continue;
            };
            let (x, y) = (rng.below(length as usize), rng.below(rows + 1));
            let free = sheet.seek(&f, y, x, x) == Some(x);
            let pose = f.at(x as f64, y as f64);
            let world = |k: usize, pose: &Pose| -> Vec<Point> {
                shapes[k]
                    .verts
                    .iter()
                    .map(|&v| {
                        let [x, y] = geom::rotate(v, pose.rot);
                        [x + pose.x, y + pose.y]
                    })
                    .collect()
            };
            let mine = world(t, &pose);
            let distance = placed
                .iter()
                .map(|(k, q)| geom::polygon_distance(&mine, &world(*k, q)))
                .fold(f64::INFINITY, f64::min);
            let o = Outline::new(&shapes[t], &pose);
            let exact = placed
                .iter()
                .all(|(k, q)| o.apart(&Outline::new(&shapes[*k], q), opts.exact_gap_mm));
            proposed += usize::from(free);
            if free && exact {
                accepted += 1;
                assert!(distance >= 1., "{distance}");
            }
            // The grid may only refuse positions that are close to a piece.
            assert!(free || distance < 3.5, "refused at distance {distance}");
        }
    }
    println!("{positions} positions, {proposed} proposed, {accepted} accepted");
    assert!(accepted > 1000);
    assert!(proposed - accepted < proposed / 20);
}
