// Chương trình thử cho moc.rs: làm vài việc giả có thời lượng biết trước. Tham số "giet": quay mãi để bên ngoài giết.
#[path = "moc.rs"]
mod moc;
fn quay(ms: u64) {
    let t = std::time::Instant::now();
    while t.elapsed().as_millis() < ms as u128 {
        std::hint::spin_loop();
    }
}
fn viec(mai: bool) {
    let _l = moc::trong_loi("chinh", moc::SETUP);
    quay(20);
    loop {
        let mut d = moc::thu("chinh", 1, 12.5);
        for _ in 0..50 {
            moc::vao(moc::NEAR);
            moc::gia(false);
            moc::gia(true);
            quay(1);
            {
                let _t = moc::trong(moc::REAL_EDGES);
                moc::dem(moc::REAL_CHECKS, 1);
            }
            moc::doi([4., 2., 2., 1., 0.]);
        }
        moc::dem(moc::ROUNDS, 1);
        moc::vao(moc::PLAN);
        d.so("con_chong", f64::NAN).tho("duoc", true);
        drop(d);
        if !mai {
            return;
        }
    }
}
fn main() {
    let mai = std::env::args().nth(1).as_deref() == Some("giet");
    moc::mark("read", "read");
    moc::route("bo_lenh", "a\"vx2\\");
    let mut n = moc::dong("nest");
    n.chu("ai", "chinh").so("bo", 3usize).tho("phoi", "[[\"M\",3]]");
    moc::nho(moc::toi(), 99.5);
    let l: Vec<_> = (0..3).map(|_| std::thread::spawn(move || viec(mai))).collect();
    for l in l {
        l.join().unwrap();
    }
    {
        let _p = moc::trong_loi("phu", moc::LP);
        quay(5);
    }
    drop(n);
    moc::x("plan", ",\"from\":\"thu\",\"vai_mm\":1.5");
    moc::mark("exit", "idle");
    moc::xa();
    std::process::exit(0);
}
