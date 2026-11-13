#!/usr/bin/env bash
# One command: install, then run the demo scenario, the planted defects and the calibration.
# Works with no API keys when the call cache already holds every answer (it is shipped in cache/).
set -euo pipefail
cd "$(dirname "$0")"
# Python 3.11 or newer (macOS's built-in python3 is often 3.9).
PY=${PYTHON:-}
if [ -z "$PY" ]; then
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then PY=$c; break; fi
  done
fi
if [ -z "$PY" ]; then echo "Python 3.11+ is needed. On a Mac: brew install python@3.12" >&2; exit 1; fi
if [ ! -d .venv ]; then "$PY" -m venv .venv; fi
.venv/bin/pip install -q --upgrade pip >/dev/null
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m pytest -q -p no:cacheprovider
if [ "${1:-}" = "test" ]; then exit 0; fi   # ./run.sh test  -> install and run the tests only
.venv/bin/python -m pda "$@" all
echo
echo "Open the reviewer view: runs/PLN-WTR-001_demo.report.html"
