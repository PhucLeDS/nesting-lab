#!/usr/bin/env bash
# One command to run everything: ./run.sh      (open http://localhost:8700)
# Builds what is missing (Python packages, the Rust engine, the web app), then starts the server.
# Settings come from environment variables, see server/settings.py (CUTPLAN_PORT, CUTPLAN_CORES, CUTPLAN_DATA_DIR, ENGINE_BIN, ...).
set -euo pipefail
cd "$(dirname "$0")"
export PATH="$PATH:/opt/homebrew/opt/rustup/bin:$HOME/.cargo/bin"
say() { printf '\033[1m==> %s\033[0m\n' "$*"; }

# 1. Python environment (an existing .venv here or one level up is reused; PYTHON=... overrides)
if [ -n "${PYTHON:-}" ]; then PY="$PYTHON"
elif [ -x .venv/bin/python ]; then PY=.venv/bin/python
elif [ -x ../.venv/bin/python ]; then PY=../.venv/bin/python
else say "Creating .venv"; python3 -m venv .venv; PY=.venv/bin/python; fi
if ! "$PY" -c "import fastapi, uvicorn, numpy, scipy, shapely" 2>/dev/null; then say "Installing Python packages"; "$PY" -m pip install -q -r requirements.txt; fi

# 2. Nesting engine
export ENGINE_BIN="${ENGINE_BIN:-$PWD/engine/target/release/marker}"
if [ ! -x "$ENGINE_BIN" ]; then
  command -v cargo >/dev/null || { echo "Missing the nesting engine and cargo. Install Rust (https://rustup.rs) or set ENGINE_BIN." >&2; exit 1; }
  say "Building the engine (first time takes a few minutes)"; (cd engine && cargo build --release --locked -p marker)
fi
# On Linux x86-64 a second build for AVX2 (x86-64-v3, +27 to +34 % search speed) next to the first one; the server uses it only when the CPU has the flags and a test run works.
if [ "$ENGINE_BIN" = "$PWD/engine/target/release/marker" ] && [ ! -x "$ENGINE_BIN-v3" ] && [ "$(uname -s)" = "Linux" ] && [ "$(uname -m)" = "x86_64" ] && command -v cargo >/dev/null; then
  say "Building the AVX2 engine"; (cd engine && RUSTFLAGS="-C target-cpu=x86-64-v3" CARGO_TARGET_DIR="$PWD/target-v3" cargo build --release --locked -p marker && cp target-v3/release/marker target/release/marker-v3) || echo "AVX2 build failed, using the baseline engine." >&2
fi

# 3. Web app
if [ ! -f web/dist/index.html ]; then
  if command -v npm >/dev/null; then say "Building the web app"; (cd web && npm ci --no-audit --no-fund && npm run build)
  else echo "Warning: npm not found, the web app is not built. The API still runs (docs at /api/docs)." >&2; fi
fi

say "Starting on port ${CUTPLAN_PORT:-8700}"
exec "$PY" -m server
