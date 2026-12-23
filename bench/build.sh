#!/usr/bin/env bash
# Usage: build.sh SOURCE_DIR OUTPUT_FILE
# One place for the build settings, so both binaries are always built the same way.
set -euo pipefail

# The contest build chosen in plan section 10.1: Sparrow's SIMD code needs nightly.
# Never use target-cpu=native: the build machine and the test machine can differ.
TOOLCHAIN="nightly-2026-12-16"                          # rustc 1.102.0-nightly (2c3183f9c)
BUILD_ARGS="--locked --release --features simd -p hpfn --bin hpfn"
export RUSTFLAGS="-C target-cpu=x86-64-v3"              # AVX2 and FMA, as in Cargo.toml

[ "$TOOLCHAIN" != SET_ME ] || { echo "Set TOOLCHAIN in bench/build.sh first"; exit 1; }
src=$(realpath "$1"); mkdir -p "$(dirname "$2")"; out=$(realpath -m "$2")
command -v rustup >/dev/null || {
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none
  . "$HOME/.cargo/env"; }
rustup toolchain install "$TOOLCHAIN" --profile minimal
cd "$src"
CARGO_TARGET_DIR="$src/target-bench" cargo "+$TOOLCHAIN" build $BUILD_ARGS
cp target-bench/release/hpfn "$out"
rustc "+$TOOLCHAIN" -Vv | head -3
sha256sum "$out"
