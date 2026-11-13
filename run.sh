#!/usr/bin/env bash
# One command: install, then run the demo scenario, the planted defects and the calibration.
# Works with no API keys when the call cache already holds every answer (it is shipped in cache/).
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
if [ ! -d .venv ]; then "$PY" -m venv .venv; fi
.venv/bin/pip install -q --upgrade pip >/dev/null
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m pda "$@" all
echo
echo "Open the reviewer view: runs/PLN-WTR-001_demo.report.html"
