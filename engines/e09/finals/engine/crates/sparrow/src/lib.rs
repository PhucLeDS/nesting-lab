#![cfg_attr(feature = "simd", feature(portable_simd))]
#![allow(const_item_mutation)]
#![allow(unused_imports)]

use jagua_rs::Instant;
use numfmt::{Formatter, Precision, Scales};
use std::sync::LazyLock;

pub mod optimizer;
pub mod quantify;
pub mod sample;
pub mod util;
pub mod config;
pub mod eval;
pub mod consts;

pub static EPOCH: LazyLock<Instant> = LazyLock::new(Instant::now);

static FMT: fn() -> Formatter = || -> Formatter {
    Formatter::new()
        .scales(Scales::short())
        .precision(Precision::Significance(3))
};


// KAS: live_svg / only_final_svg feature flags removed together with the svg exporter.

/// Finals: item indices that must never move (locked pieces). Set once per process, before the run.
pub static PINNED: std::sync::OnceLock<std::collections::HashSet<usize>> = std::sync::OnceLock::new();
#[inline]
pub fn is_pinned(item_idx: usize) -> bool { PINNED.get().is_some_and(|p| !p.is_empty() && p.contains(&item_idx)) }
