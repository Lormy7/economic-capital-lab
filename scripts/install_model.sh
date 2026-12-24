#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then ./scripts/setup.sh; fi
.venv/bin/python -m pip install -r requirements-llm.txt
.venv/bin/python - <<'PY'
from pathlib import Path
from capital.curves import fetch
import os, urllib.request, ssl, truststore
path=Path('models/qwen2.5-0.5b-instruct-q4_k_m.gguf')
if path.is_file()and path.stat().st_size==491400032:
    print('Локальная модель уже установлена.');raise SystemExit
path.parent.mkdir(exist_ok=True)
url='https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf'
temporary=path.with_suffix('.download')
print('Загрузка официальной модели Qwen, около 491 МБ…',flush=True)
with urllib.request.urlopen(url,timeout=60,context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))as source,temporary.open('wb')as target:
    while True:
        chunk=source.read(1024*1024)
        if not chunk:break
        target.write(chunk)
if temporary.stat().st_size!=491400032:
    raise SystemExit('Размер модели отличается от ожидаемого. Загрузка не активирована.')
temporary.replace(path)
print('Модель установлена.')
PY
