#!/usr/bin/env bash
# Plain install (no Docker) on Linux, macOS or Raspberry Pi OS. Run from the repository folder:
#   bash scripts/install.sh
set -euo pipefail
cd "$(dirname "$0")/.."
command -v python3 >/dev/null || { echo "Python 3.10+ needed (sudo apt install python3 python3-venv)"; exit 1; }
command -v curl >/dev/null || echo "Note: install curl (sudo apt install curl), needed for Swissmedic and PMDA."
python3 -m venv .venv
.venv/bin/pip install --upgrade pip >/dev/null
.venv/bin/pip install -e pipeline
mkdir -p data
[ -f .env ] || { cp .env.example .env; echo "Created .env: edit it now."; }
echo
echo "Done. Activate with:  source .venv/bin/activate"
echo "Then try:             mri sources   |   mri db init   |   mri extract fda-recall   |   mri dashboard serve"
