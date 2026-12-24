#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c 'import numpy,pandas,catboost,openpyxl,truststore' >/dev/null 2>&1; then
  ./scripts/setup.sh
fi
if [ ! -x bin/ec-calculator ]; then ./scripts/build.sh; fi
exec .venv/bin/python launch.py
