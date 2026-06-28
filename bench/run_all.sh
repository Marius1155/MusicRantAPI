#!/usr/bin/env bash
# Full sweep: seed each scale, benchmark it, then draw the figures.
# Usage: bench/run_all.sh [scale ...]   (default: 1000 10000 100000 1000000)
set -euo pipefail
cd "$(dirname "$0")/.."

SCALES=("$@")
[ ${#SCALES[@]} -eq 0 ] && SCALES=(1000 10000 100000 1000000)

for N in "${SCALES[@]}"; do
  echo "############ scale $N ############"
  .venv/bin/python bench/seed.py --users "$N" --clear
  PYTHONPATH=. .venv/bin/python bench/benchmark.py --users-scale "$N" --sample 200
  PYTHONPATH=. .venv/bin/python bench/profile.py --users-scale "$N" --sample 150
done

PYTHONPATH=. .venv/bin/python bench/plot.py
