#!/usr/bin/env bash
# Usage: crypt.sh pack FOLDER OUT.enc   |   crypt.sh open IN.enc FOLDER
# Reads the key from HPFN_KEY. Keeps the organisers' piece outlines out of a public repository.
set -euo pipefail
: "${HPFN_KEY:?HPFN_KEY is not set}"
opt=(-aes-256-cbc -pbkdf2 -iter 200000 -pass env:HPFN_KEY)
case $1 in
  pack) tar -C "$2" -czf - . | openssl enc -salt "${opt[@]}" -out "$3" ;;
  open) mkdir -p "$3"; openssl enc -d "${opt[@]}" -in "$2" | tar -C "$3" -xzf - ;;
  *) echo "unknown action $1"; exit 1 ;;
esac
