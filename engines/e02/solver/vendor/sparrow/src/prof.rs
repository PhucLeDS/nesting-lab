//! Cycle counters for profiling (feature `prof`; free otherwise)
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
pub const N: usize = 12;
pub const NAMES: [&str; N] = ["total", "eval", "transform", "surrogate", "poly", "quantify", "move_item(update tracker)", "copies(load/save/restore)", "change_period/reset", "weights", "partner", "eval_new"];
pub static T: [AtomicU64; N] = [const { AtomicU64::new(0) }; N];
pub static C: [AtomicU64; N] = [const { AtomicU64::new(0) }; N];
#[inline(always)] pub fn now() -> u64 { if cfg!(feature = "prof") { unsafe { std::arch::x86_64::_rdtsc() } } else { 0 } }
#[inline(always)] pub fn add(i: usize, t: u64) { if cfg!(feature = "prof") { T[i].fetch_add(now() - t, Relaxed); C[i].fetch_add(1, Relaxed); } }
pub fn show() { if cfg!(feature = "prof") {
    let tot = T[0].load(Relaxed).max(1) as f64;
    for i in 0..N { let (t, c) = (T[i].load(Relaxed), C[i].load(Relaxed)); eprintln!("PROF {:28} {:5.1}%  calls {c}  cycles/call {}", NAMES[i], t as f64 / tot * 100.0, t / c.max(1)); }
} }
