"""Exercise the production console against deterministic, local monitoring responses."""

import json
import os
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import which
from urllib.request import urlopen

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

day = "2026-12-21"
at = day + "T12:00:00+01:00"
coverage = {"start_date": day, "end_date": day}
freshness = {
    "state": "current",
    "latest_transaction_at": at,
    "last_processed_at": at,
    "last_published_at": at,
    "worker_heartbeat_at": at,
    "data_available": True,
}
context = {
    "version": "v1",
    "timezone": "Africa/Algiers",
    "filters": coverage,
    "coverage": coverage,
    "freshness": freshness,
    "evaluated_through": day,
}
change = threading.Event()


def status(i):
    return {
        "ingestion": {
            "ingestion_worker": "running",
            "published": at,
            "processed": at,
            "received": 30,
            "insights": None,
            "profiling": None,
        },
        "detection": {
            "mode": "database",
            "run_id": "run",
            "state": "current",
            "target_cutoff": day,
            "completed_through": day,
            "pending": False,
        },
        "replay": None,
        "intraday": {"state": "current", "id": str(i), "day": day},
    }


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/api/live/events":
            assert self.headers.get("Authorization") == "Bearer browser-fixture"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                self.wfile.write(("data: " + json.dumps(status(1)) + "\n\n").encode())
                self.wfile.flush()
                time.sleep(2)
                change.set()
                self.wfile.write(("data: " + json.dumps(status(2)) + "\n\n").encode())
                self.wfile.flush()
                time.sleep(6)
            except BrokenPipeError:
                pass
            return
        if not path.startswith("/api/"):
            if path != "/" and not path.startswith("/assets/"):
                self.path = "/"
            return super().do_GET()
        kpis = {
            "transactions": 30,
            "accepted_value": 4200,
            "rejection_rate": 0,
            "anomalous_days": 0,
            "merchants_affected": 0,
            "episodes": 0,
        }
        answer = {
            "/api/auth/me": {
                "subject": "backend",
                "authentication": "backend_token",
                "role": "admin",
            },
            "/api/data/status": context,
            "/api/live/status": status(2 if change.is_set() else 1),
            "/api/live/metrics": {
                "payments_per_second": 20,
                "publication_p95_ms": 600,
                "pending_publications": 0,
            },
            "/api/filters": {
                "context": context,
                "merchant_ids": ["MER-1"],
                "merchant_categories": [],
                "payment_channels": [],
                "source_splits": ["live"],
                "transaction_statuses": [],
            },
            "/api/ops/overview/summary": {
                "context": context,
                "transaction_scope": None,
                "kpis": {"current": kpis, "previous": None, "change": {}},
                "situation": {
                    "level": "calm",
                    "headline": "No confirmed incidents",
                    "details": [],
                },
                "daily": [
                    {
                        "date": day,
                        "actual": 30,
                        "expected": 30,
                        "low": 25,
                        "high": 35,
                        "flagged_merchants": 0,
                        "holiday": None,
                    }
                ],
                "priorities": [],
                "merchant_health": {"Healthy": 1},
            },
            "/api/transactions": {
                "context": context,
                "total": 0,
                "limit": 10,
                "offset": 0,
                "items": [],
            },
            "/api/assistant/status": {
                "available": False,
                "message": "Test fixture",
                "languages": [],
            },
            "/api/detection/intraday": {
                "state": "current",
                "day": day,
                "evaluated_through": at,
                "items": [
                    {
                        "merchant_id": "MER-1",
                        "merchant_category": "Retail",
                        "state": "scored",
                        "signal": "DROP_VOLUME" if change.is_set() else None,
                        "count": 1,
                        "declined": 0,
                        "reference_days": 6,
                        "baseline_source": "extended_same_weekday",
                        "reference_start": "2026-09-07",
                        "reference_end": "2026-10-12",
                        "expected_count": 30,
                        "expected_rejection_rate": 0,
                    }
                ],
            },
            "/api/forecast": {
                "merchant_id": "MER-1",
                "history": [],
                "forecast": [],
                "metrics": {},
                "alerts": [],
            },
        }.get(path, {})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(answer).encode())


server = ThreadingHTTPServer(
    ("127.0.0.1", 0),
    partial(Handler, directory=Path(__file__).resolve().parents[1] / "dist"),
)
threading.Thread(target=server.serve_forever, daemon=True).start()
browser = (
    os.environ.get("CHROMIUM_BINARY") or which("chromium") or which("google-chrome")
)
if not browser:
    raise SystemExit(
        "Install Chromium or set CHROMIUM_BINARY to run the browser smoke test."
    )
with tempfile.TemporaryDirectory(
    prefix="technocraft-chromium-", ignore_cleanup_errors=True
) as profile:
    chrome = subprocess.Popen(
        [
            browser,
            "--headless",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--disable-background-networking",
            f"--user-data-dir={profile}",
            "--remote-debugging-port=0",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        activePort = Path(profile) / "DevToolsActivePort"
        for _ in range(150):
            if activePort.exists():
                break
            time.sleep(0.1)
        port = activePort.read_text().splitlines()[0]
        tabs = json.load(urlopen(f"http://127.0.0.1:{port}/json", timeout=4))
        with connect(tabs[0]["webSocketDebuggerUrl"]) as ws:
            next_id = 0

            def call(method, **params):
                global next_id
                next_id += 1
                ws.send(json.dumps({"id": next_id, "method": method, "params": params}))
                while True:
                    row = json.loads(ws.recv(timeout=10))
                    if row.get("id") == next_id:
                        if "error" in row:
                            raise AssertionError(row["error"])
                        return row["result"]

            def await_text(phrase, seconds=20):
                for _ in range(seconds * 5):
                    result = (
                        call(
                            "Runtime.evaluate",
                            expression="document.body.innerText",
                            returnByValue=True,
                        )
                        .get("result", {})
                        .get("value", "")
                    )
                    if phrase in result:
                        return result
                    time.sleep(0.2)
                raise AssertionError(f"{phrase!r} missing from:\n{result}")

            call("Page.enable")
            call("Emulation.setTimezoneOverride", timezoneId="America/New_York")
            call(
                "Page.addScriptToEvaluateOnNewDocument",
                source='sessionStorage.setItem("satim.operator-token","browser-fixture")',
            )
            address = f"http://127.0.0.1:{server.server_port}"
            call("Page.navigate", url=address + "/")
            await_text("Network overview")
            call(
                "Emulation.setDeviceMetricsOverride",
                width=390,
                height=844,
                deviceScaleFactor=1,
                mobile=True,
            )
            rendered = await_text("Unusual drop in volume")
            assert "12:00:00 (Algiers)" in rendered
            assert "All quiet" not in rendered
            assert "1 provisional warning" in rendered
            assert "Older matching weekdays · 6 comparable days" in rendered
            assert (
                call(
                    "Runtime.evaluate",
                    expression="document.querySelectorAll('h1').length",
                    returnByValue=True,
                )["result"]["value"]
                == 1
            )
            call("Page.navigate", url=address + "/forecast?merchant=MER-1")
            await_text("This merchant has no forecast")
            with suppress(ConnectionClosed):
                call("Browser.close")
            print(
                "Chromium verified authenticated streaming, a changing warning, Algiers time, and the forecast empty state."
            )
    finally:
        try:
            chrome.wait(timeout=5)
        except subprocess.TimeoutExpired:
            chrome.terminate()
            chrome.wait(timeout=15)
