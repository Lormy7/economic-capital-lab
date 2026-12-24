"""Python transport to the actual compiled Rust engine; no duplicate Python calculator."""

from __future__ import annotations
import atexit
import json
import os
import queue
import subprocess
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SETTINGS = {
    "projection": "last_known",
    "floating_discount": "base",
    "annuity": "monthly",
    "nii_months": 12,
    "parallelism": 2,
}


class Engine:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.responses = None

    def close(self):
        if self.process:
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
            for stream in [self.process.stdin, self.process.stdout]:
                if stream:
                    stream.close()
            self.process = None

    def _start(self):
        binary = Path(os.environ.get("EC_CALCULATOR", ROOT / "bin" / "ec-calculator"))
        if not binary.is_file():
            binary = ROOT / "calculator" / "target" / "release" / "ec-calculator"
        if not binary.is_file():
            raise RuntimeError(
                "Rust-калькулятор не собран. Запустите scripts/build.sh или start.command."
            )
        self.process = subprocess.Popen(
            [str(binary)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self.responses = queue.Queue()
        process, responses = self.process, self.responses

        def reader():
            for line in process.stdout:
                responses.put(line)
            responses.put(None)

        threading.Thread(target=reader, daemon=True).start()

    def request(self, payload: dict, timeout: int = 180) -> dict:
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.close()
                self._start()
            try:
                self.process.stdin.write(
                    json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n"
                )
                self.process.stdin.flush()
                line = self.responses.get(timeout=timeout)
                if line is None:
                    self.close()
                    raise RuntimeError("Rust-калькулятор неожиданно завершился")
                result = json.loads(line)
            except (queue.Empty, BrokenPipeError, OSError) as exc:
                self.close()
                raise RuntimeError(
                    "Калькулятор не ответил за отведённое время"
                ) from exc
            if not result.get("ok"):
                errors = result.get("errors", [])
                message = result.get("error") or "; ".join(
                    f"{r.get('deal_id', '')}: {r['message']}" for r in errors[:8]
                )
                raise ValueError(message or "Не удалось рассчитать портфель")
            return result

    def evaluate(
        self,
        snapshot: dict,
        scenarios: list,
        fixings: list,
        settings=None,
        detail=False,
    ):
        opts = {**DEFAULT_SETTINGS, **(settings or {}), "detail": detail}
        return self.request(
            {
                "as_of": snapshot["date"],
                "trades": snapshot["trades"],
                "scenarios": scenarios,
                "fixings": fixings,
                "settings": opts,
                "indicator_curve": snapshot.get("indicator_curve", []),
            }
        )


engine = Engine()
atexit.register(engine.close)
