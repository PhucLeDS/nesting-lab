//! The same work on real pieces with and without `--features measure`. Both builds must print the
//! same line `BITS`, so the hooks change no pose. The clock never ends here and no thread shares.
use super::*;

#[test]
fn same_work_same_bits() {
    use std::hash::{DefaultHasher, Hash, Hasher};
    // Without inputs there is nothing to compare.
    let Ok(files) = std::env::var("MEASURE_CHECK") else {
        return;
    };
    let cancel = AtomicBool::new(false);
    let end = Instant::now() + Duration::from_secs(3600);
    let cancel = &cancel;
    let clock = Clock { end, cancel };
    let opts = PeriodOptions::new(1, 0., 0.);
    for file in files.split(',') {
        let inst = crate::io::read_instance(file).unwrap();
        let Prepared { shapes, angles } = preflight(&inst).unwrap();
        let forms: Vec<_> = (0..shapes.len())
            .map(|i| Form::new(&shapes[i], &angles[i], clock).unwrap())
            .collect();
        let search = Search {
            inst: &inst,
            shapes: &shapes,
            forms: &forms,
            opts: &opts,
        };
        let (begin, mut hash, mut clean) = (Instant::now(), DefaultHasher::new(), 0);
        for (layout, seed) in [(Layout::Cell, 1), (Layout::Cell, 2), (Layout::Open, 3)] {
            let mut set = Vec::new();
            for (t, piece) in inst.types().iter().enumerate() {
                let p = Pose::new(0., 0.5 * inst.w, forms[t].angles[0]);
                set.extend((0..piece.qty).map(|_| (t, p)));
            }
            let free = set.len();
            let sets = if layout == Layout::Cell { 2. } else { 1. };
            let length = sets * inst.set_area() / (0.81 * inst.w);
            let mut pack = Pack::new(&search, set, free, layout, length, seed);
            for i in 0..free {
                if let Some(p) = (0..50).find_map(|_| pack.sample(i, None)) {
                    pack.pose[i] = p;
                }
            }
            for _ in 0..40 {
                let done = pack.clean(PATIENCE / 2, 1, &clock, None);
                for p in &pack.pose {
                    [p.x, p.y, p.a].map(f64::to_bits).hash(&mut hash);
                }
                (pack.length.to_bits(), done).hash(&mut hash);
                clean += usize::from(done);
                match done {
                    true => pack.shorten(0.005 * pack.length),
                    false => pack.swap(),
                }
            }
        }
        let secs = begin.elapsed().as_secs_f64();
        println!("BITS {:016x} clean={clean}", hash.finish());
        println!("SECS {secs:.3}");
    }
}
