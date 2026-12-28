#!/usr/bin/env bash
# Usage: run_part.sh PLAN_JSON BINS_DIR DATA_DIR RUN_DIR [hpfn_lab.py run options]
# Runs one part of the study on this machine: every code of each chosen file, one solver at a time.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
plan=$1; bins=$2; data=$3; run=$4; shift 4
grep -m1 -o avx2 /proc/cpuinfo || { echo "this CPU has no AVX2"; exit 1; }
grep -m1 'model name' /proc/cpuinfo
threads=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["resources"]["threads"])' "$plan")
cpus=$(python3 -c 'import os,sys; print(",".join(map(str, sorted(os.sched_getaffinity(0))[:int(sys.argv[1])])))' "$threads")
chmod +x "$bins"/hpfn_*
# Programs that only some plans need. init stops if a code of the plan needs one that is not here.
more=(); for name in new plain old goc do; do [ ! -f "$bins/hpfn_$name" ] || more+=("--$name" "$bins/hpfn_$name"); done
[ -d "$run" ] || python3 "$here/hpfn_lab.py" init --run "$run" --plan "$plan" --train "$data" \
  --ref "$bins/hpfn_orig" "${more[@]}" --cpu-list "$cpus"
python3 -u "$here/hpfn_lab.py" run --run "$run" "$@"
