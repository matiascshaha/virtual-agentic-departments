#!/usr/bin/env bash
# What every change must pass.
set -euo pipefail
python -m pytest -q -p no:cacheprovider
python scripts/check_readme.py
