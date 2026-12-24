#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
  task_python=''
  for candidate in python3.12 python3.13 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; sys.exit(0 if (3,12)<=sys.version_info[:2]<(3,14) else 1)' 2>/dev/null; then
      task_python="$candidate"
      break
    fi
  done
  if [ -z "$task_python" ]; then
    echo 'Установите Python 3.12 с https://www.python.org/downloads/ и повторите запуск.'
    exit 1
  fi
  "$task_python" -m venv .venv
fi
.venv/bin/python -m pip install -r requirements.txt
if [ ! -x bin/ec-calculator ]; then ./scripts/build.sh; fi
