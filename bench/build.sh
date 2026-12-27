#!/usr/bin/env bash
# Usage: build.sh SOURCE_DIR OUTPUT_FILE [DATA_DIR]
# One place for the build settings, so all binaries are always built the same way.
# With DATA_DIR the program is built twice: codes L00, L31 and GT run on a few of its inputs, and
# the second build uses the profile of these runs. L00 and L31 are the new base and all things to try
# on top of it, GT is there for the search for tiles, which they never run. Any failure on the way
# stops the script.
set -euo pipefail

# The contest build chosen in plan section 10.1: Sparrow's SIMD code needs nightly.
# Never use target-cpu=native: the build machine and the test machine can differ.
TOOLCHAIN="nightly-2026-12-16"                          # rustc 1.102.0-nightly (2c3183f9c)
BUILD_ARGS="--locked --release --features simd -p hpfn --bin hpfn"
FLAGS="-C target-cpu=x86-64-v3"                         # AVX2 and FMA, as in Cargo.toml
PROFILE_RUNS="L00/000045 L00/000417 L31/000133 L31/000434 GT/000045 GT/000434"

[ "$TOOLCHAIN" != SET_ME ] || { echo "Set TOOLCHAIN in bench/build.sh first"; exit 1; }
here=$(dirname "$(realpath "$0")")
src=$(realpath "$1"); mkdir -p "$(dirname "$2")"; out=$(realpath -m "$2")
command -v rustup >/dev/null || {
  curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain none
  . "$HOME/.cargo/env"; }
rustup toolchain install "$TOOLCHAIN" --profile minimal
build() { RUSTFLAGS="$FLAGS${1:+ $1}" CARGO_TARGET_DIR="$src/target-bench" cargo "+$TOOLCHAIN" build $BUILD_ARGS; }

if [ $# -lt 3 ]; then
  cd "$src"; build
else
  data=$(realpath "$3"); pgo="$src/target-bench/pgo"; runs=$(mktemp -d)
  trap 'rm -rf "$runs"' EXIT                            # layouts hold outlines of the inputs
  rm -rf "$pgo"; mkdir -p "$pgo"
  rustup component add llvm-tools --toolchain "$TOOLCHAIN"
  host=$(rustc "+$TOOLCHAIN" -vV | sed -n 's/^host: //p')
  profdata="$(rustc "+$TOOLCHAIN" --print sysroot)/lib/rustlib/$host/bin/llvm-profdata"
  python3 - "$here" "$runs" <<'EOF'
import json, sys
sys.path.insert(0, sys.argv[1])
import hpfn_lab
for name, ids in (("loc7", ("L00", "L31")), ("loc5a", ("GT",))):
    plan = hpfn_lab.load_plan(f"{sys.argv[1]}/plan_{name}_4cpu.json")
    for code in plan["codes"]:
        if code["id"] in ids:
            hpfn_lab.write_json(hpfn_lab.Path(sys.argv[2]) / (code["id"] + ".json"), hpfn_lab.resolved(plan, code))
EOF
  cd "$src"; build "-Cprofile-generate=$pgo/build"      # build scripts leave their profiles there
  for run in $PROFILE_RUNS; do
    code=${run%/*}; f=${run#*/}
    # Messages of the solver stay out of the log, as they may show parts of an input.
    LLVM_PROFILE_FILE="$pgo/run/%p_%m.profraw" target-bench/release/hpfn experiment "$data/set_$f.json" \
      -o "$runs/out.json" --config "$runs/$code.json" --stats "$runs/stats.json" > "$runs/log.txt" 2>&1 ||
      { echo "profile run of $code failed on $f"; exit 1; }
    echo "profile run of $code done on $f"
  done
  "$profdata" merge -o "$pgo/all.profdata" "$pgo"/run/*.profraw
  "$profdata" show "$pgo/all.profdata"
  build "-Cprofile-use=$pgo/all.profdata"
fi
cp target-bench/release/hpfn "$out"
rustc "+$TOOLCHAIN" -Vv
sha256sum "$out"
