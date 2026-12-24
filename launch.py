"""User launcher: open the local site after readiness; reuse an existing instance."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
port = int(os.environ.get("PORT", "4173"))
url = f"http://127.0.0.1:{port}"


def ready():
    try:
        with urllib.request.urlopen(url + "/api/bootstrap", timeout=2) as response:
            return json.load(response).get("version") == "2.1.0"
    except Exception:
        return False


def open_when_ready():
    for _ in range(100):
        if ready():
            if os.environ.get("EC_NO_BROWSER") != "1":
                webbrowser.open(url)
            return
        time.sleep(0.2)


if ready():
    print("Сайт уже запущен: " + url, flush=True)
    if os.environ.get("EC_NO_BROWSER") != "1":
        webbrowser.open(url)
    raise SystemExit
probe = socket.socket()
try:
    probe.bind(("127.0.0.1", port))
except OSError:
    raise SystemExit(
        f"Порт {port} занят другой программой. Закройте её или запустите PORT=4174 ./start.command"
    )
finally:
    probe.close()
threading.Thread(target=open_when_ready, daemon=True).start()
print("Откройте " + url + "\nДля остановки нажмите Ctrl+C в этом окне.", flush=True)
process = subprocess.Popen([sys.executable, str(ROOT / "app.py")], cwd=ROOT)
try:
    raise SystemExit(process.wait())
except KeyboardInterrupt:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
