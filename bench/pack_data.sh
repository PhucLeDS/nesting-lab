#!/usr/bin/env bash
# Usage (Git Bash): HPFN_KEY=... pack_data.sh TRAIN_DIR [MORE_DIRS...]
# Encrypts only the inputs named in the plans into bench/data.enc.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); tmp=$(mktemp -d)
for id in $(grep -hoE '"id": "[0-9]{6}"' "$here"/plan_*_4cpu.json | grep -oE '[0-9]{6}' | sort -u); do
  for dir in "$@"; do
    [ ! -f "$dir/set_$id.json" ] || cp "$dir/set_$id.json" "$tmp/"
  done
  [ -f "$tmp/set_$id.json" ] || { echo "set_$id.json not found in: $*"; exit 1; }
done
echo "$(ls "$tmp" | wc -l) inputs"
bash "$here/crypt.sh" pack "$tmp" "$here/data.enc"
ls -l "$here/data.enc"
