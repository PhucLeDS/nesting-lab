#!/usr/bin/env bash
# Usage (Git Bash): HPFN_KEY=... pack_data.sh TRAIN_DIR
# Encrypts only the inputs named in the two plans into bench/data.enc.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); tmp=$(mktemp -d)
for id in $(grep -hoE '"id": "[0-9]{6}"' "$here"/plan_*_4cpu.json | grep -oE '[0-9]{6}' | sort -u); do
  cp "$1/set_$id.json" "$tmp/"
done
echo "$(ls "$tmp" | wc -l) inputs"
bash "$here/crypt.sh" pack "$tmp" "$here/data.enc"
ls -l "$here/data.enc"
