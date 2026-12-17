"""Local-only Playwright diagnostics for the isolated ASCEND QA instance.

The recorder intentionally stores no request headers, cookies, form values,
response bodies or page text. Raw traces stay under the local QA data root.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright


def default_root() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return (Path(local) / "ASCEND-QA").resolve()


def validate_target(url: str, root: Path) -> str:
    parsed = urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.port != 18081:
        raise ValueError("Diagnostics are restricted to http://127.0.0.1:18081 on this machine.")
    if not (root / ".ascend-qa-root").is_file():
        raise ValueError("Isolated QA root marker is missing. Start the guarded QA instance first.")
    return f"http://127.0.0.1:18081"


def clean_url(url: str) -> dict:
    parsed = urlsplit(url)
    return {"origin": f"{parsed.scheme}://{parsed.netloc}", "path": parsed.path or "/"}


def redact_text(text: str, limit: int = 1200) -> str:
    text = text[:limit]
    text = re.sub(r"(?i)(password|passwd|secret|token|authorization|cookie|sessionid)(\s*[=:]\s*)([^\s,;]+)", r"\1\2[REDACTED]", text)
    text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", text)
    text = re.sub(r"[A-Za-z0-9_-]{32,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "[REDACTED_TOKEN]", text)
    return text


class Recorder:
    def __init__(self, root: Path, base_url: str):
        self.session_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        self.directory = root / "artifacts" / "browser-diagnostics" / self.session_id
        self.raw_dir = self.directory / "raw"
        self.screenshots_dir = self.directory / "screenshots"
        self.shareable_dir = self.directory / "shareable"
        for path in (self.directory, self.raw_dir, self.screenshots_dir, self.shareable_dir):
            path.mkdir(parents=True, exist_ok=True)
        self.events_path = self.raw_dir / "events.jsonl"
        self.report_path = self.raw_dir / "report.json"
        self.shareable_path = self.shareable_dir / "summary.json"
        self.lock = threading.Lock()
        self.request_started: dict[int, float] = {}
        self.counts: Counter[str] = Counter()
        self.console_levels: Counter[str] = Counter()
        self.errors: list[dict] = []
        self.http_errors: list[dict] = []
        self.external_domains: set[str] = set()
        self.timings: list[float] = []
        self.static_assets: list[dict] = []
        self.screenshots: list[str] = []
        self.failures: list[dict] = []
        self.page_loads: list[dict] = []
        self.base_url = base_url
        self.started = datetime.now(timezone.utc).isoformat()
        self.finished: str | None = None
        self._write_reports()

    def event(self, kind: str, **data) -> None:
        record = {"at": datetime.now(timezone.utc).isoformat(), "kind": kind, **data}
        with self.lock:
            with self.events_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                stream.flush()
            self.counts[kind] += 1
            self._write_reports()

    def failure(self, area: str, message: str) -> None:
        item = {"area": area, "error": redact_text(message, 500), "at": datetime.now(timezone.utc).isoformat()}
        self.failures.append(item)
        self.event("diagnostic_failure", **item)

    def attach(self, page) -> None:
        page.set_default_timeout(8000)
        page.set_default_navigation_timeout(12000)

        def route_handler(route):
            host = (urlsplit(route.request.url).hostname or "").lower()
            if host not in {"127.0.0.1", "localhost"}:
                self.external_domains.add(host)
                self.event("external_request_blocked", domain=host, method=route.request.method, **clean_url(route.request.url))
                try:
                    route.abort()
                except Exception as exc:
                    self.failure("external_request_block", type(exc).__name__)
                return
            try:
                route.continue_()
            except Exception as exc:
                self.failure("request_route", type(exc).__name__)

        page.route("**/*", route_handler)
        page.on("request", lambda request: self._on_request(request))
        page.on("response", lambda response: self._on_response(response))
        page.on("requestfailed", lambda request: self._on_request_failed(request))
        page.on("console", lambda message: self._on_console(message))
        page.on("pageerror", lambda error: self._on_page_error(error))
        page.on("load", lambda: self._on_load(page, "load"))
        page.on("domcontentloaded", lambda: self._on_load(page, "domcontentloaded"))

    def _on_request(self, request) -> None:
        self.request_started[id(request)] = time.perf_counter()
        parsed = urlsplit(request.url)
        self.event("request", method=request.method, resource_type=request.resource_type, **clean_url(request.url))
        if parsed.hostname and parsed.hostname not in {"127.0.0.1", "localhost"}:
            self.external_domains.add(parsed.hostname.lower())

    def _on_response(self, response) -> None:
        request = response.request
        elapsed = None
        start = self.request_started.get(id(request))
        if start is not None:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            self.timings.append(elapsed)
        headers = response.headers
        content_type = headers.get("content-type", "")
        record = {
            "status": response.status,
            "method": request.method,
            "resource_type": request.resource_type,
            "content_type": content_type.split(";", 1)[0].strip().lower(),
            "request_to_headers_ms": elapsed,
            **clean_url(response.url),
        }
        if urlsplit(response.url).path.startswith("/static/") or urlsplit(response.url).path == "/favicon.ico":
            self.static_assets.append(record)
            self.event("static_asset_response", **record)
        else:
            self.event("response", **record)
        if response.status >= 400:
            self.http_errors.append(record)
            self.event("http_error", **record)

    def _on_request_failed(self, request) -> None:
        host = (urlsplit(request.url).hostname or "").lower()
        if host not in {"127.0.0.1", "localhost"}:
            return  # The external request was intentionally blocked and logged separately.
        self.event("request_failed", method=request.method, resource_type=request.resource_type,
                   error=redact_text(request.failure or "unknown failure", 400), **clean_url(request.url))

    def _on_console(self, message) -> None:
        level = message.type.lower()
        if level in {"warning", "warn"}:
            level = "warning"
        self.console_levels[level] += 1
        self.event("console_message", level=level, text=redact_text(message.text))

    def _on_page_error(self, error) -> None:
        item = {"type": type(error).__name__, "message": redact_text(str(error), 1000)}
        self.errors.append(item)
        self.event("unhandled_page_error", **item)

    def _on_load(self, page, event_name: str) -> None:
        try:
            timing = page.evaluate("""() => {
              const n = performance.getEntriesByType('navigation')[0];
              return n ? {dom_content_loaded_ms: Math.round(n.domContentLoadedEventEnd),
                load_event_ms: Math.round(n.loadEventEnd), response_start_ms: Math.round(n.responseStart),
                transfer_size_bytes: n.transferSize || 0} : null;
            }""")
            if timing:
                item = {"event": event_name, **clean_url(page.url), **timing}
                self.page_loads.append(item)
                self.event("page_load_timing", **item)
        except Exception as exc:
            self.failure("page_timing", type(exc).__name__)

    def screenshot(self, page, label: str) -> Path | None:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", label).strip("-")[:80] or "page"
        target = self.screenshots_dir / f"{len(self.screenshots) + 1:03d}-{safe}.png"
        try:
            page.screenshot(path=str(target), full_page=True, timeout=10000, animations="disabled")
            self.screenshots.append(target.name)
            self.event("screenshot", file=target.name, **clean_url(page.url))
            return target
        except Exception as exc:
            self.failure("screenshot", f"{type(exc).__name__}: {exc}")
            return None

    def collect_server_exceptions(self, root: Path) -> None:
        manifest_path = root / "qa-instance.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig")) if manifest_path.is_file() else {}
        except Exception as exc:
            self.failure("server_manifest_read", type(exc).__name__)
            manifest = {}
        for key, fallback in (("server_stdout", "server.stdout.log"), ("server_stderr", "server.stderr.log")):
            path = Path(manifest.get(key, root / "logs" / fallback)).resolve()
            if path.parent != (root / "logs").resolve():
                self.failure("server_log_path", "Recorded server log path is outside the isolated QA logs directory.")
                continue
            filename = path.name
            if not path.is_file():
                continue
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                matches = []
                for number, line in enumerate(lines, 1):
                    if "Internal Server Error" in line or "Traceback (most recent call last)" in line:
                        matches.append({"file": filename, "line": number, "text": redact_text(line, 500)})
                    elif matches and len(matches) < 6 and re.search(r"\b(Error|Exception|ImproperlyConfigured|OperationalError|IntegrityError|ValidationError)\b", line):
                        matches.append({"file": filename, "line": number, "text": redact_text(line, 500)})
                for match in matches:
                    self.event("server_exception", **match)
            except Exception as exc:
                self.failure("server_log_read", f"{filename}: {type(exc).__name__}")

    def _write_reports(self) -> None:
        if self.finished is None:
            self.finished = None
        local = {
            "status": "running" if self.finished is None else ("failed" if self.failures or self.http_errors or self.errors else "completed"),
            "session_id": self.session_id,
            "started_at": self.started,
            "finished_at": self.finished,
            "target": self.base_url,
            "event_counts": dict(self.counts),
            "console_counts": dict(self.console_levels),
            "unhandled_page_errors": self.errors,
            "http_errors": self.http_errors,
            "external_domains_blocked": sorted(self.external_domains),
            "request_to_response_ms": {
                "count": len(self.timings),
                "median": _percentile(self.timings, 0.5),
                "p95": _percentile(self.timings, 0.95),
                "max": max(self.timings) if self.timings else None,
            },
            "static_assets": self.static_assets,
            "page_load_timings": self.page_loads,
            "screenshots": self.screenshots,
            "diagnostic_failures": self.failures,
            "raw_trace": "raw/trace.zip (local-only; may contain synthetic QA session metadata)",
            "raw_events": "raw/events.jsonl (local-only)",
        }
        shareable = {
            "status": local["status"],
            "started_at": self.started,
            "finished_at": self.finished,
            "event_counts": dict(self.counts),
            "console_counts": dict(self.console_levels),
            "unhandled_page_error_count": len(self.errors),
            "http_error_count": len(self.http_errors),
            "external_domains_blocked": sorted(self.external_domains),
            "request_to_response_ms": local["request_to_response_ms"],
            "static_asset_count": len(self.static_assets),
            "screenshots_captured": len(self.screenshots),
            "diagnostic_failure_count": len(self.failures),
            "redaction": "No page text, form values, request/response headers or bodies, cookies, tokens, screenshots, raw trace or business-record values are included.",
        }
        try:
            _atomic_json(self.report_path, local)
        except Exception as exc:
            # Preserve event JSONL if a report write fails.
            print(f"Could not refresh report.json: {type(exc).__name__}", file=sys.stderr)
        try:
            _atomic_json(self.shareable_path, shareable)
        except Exception as exc:
            print(f"Could not refresh shareable summary: {type(exc).__name__}", file=sys.stderr)

    def finish(self, root: Path, context=None) -> None:
        self.collect_server_exceptions(root)
        if context is not None:
            try:
                context.tracing.stop(path=str(self.raw_dir / "trace.zip"))
                self.event("trace_saved", file="trace.zip", shareable=False)
            except Exception as exc:
                self.failure("trace", f"{type(exc).__name__}: {exc}")
        self.finished = datetime.now(timezone.utc).isoformat()
        self._write_reports()


def _atomic_json(path: Path, value: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _percentile(values: list[float], fraction: float):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return round(ordered[index], 2)


def load_credentials(path: Path) -> tuple[str, str]:
    if not path.is_file():
        raise FileNotFoundError(f"Local QA credentials not found: {path}")
    values = {}
    for line in path.read_text(encoding="ascii").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    if values.get("username") != "ascend-qa-owner" or len(values.get("password", "")) < 32:
        raise ValueError("The local QA credential file is malformed.")
    return values["username"], values["password"]


def run(args) -> int:
    root = (args.root or default_root()).resolve()
    base_url = validate_target(args.url, root)
    session = Recorder(root, base_url)
    browser = context = page = None
    failures = []
    finalized = False
    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(headless=args.mode == "smoke")
                context = browser.new_context(viewport={"width": args.width, "height": args.height})
                # Start tracing after any synthetic login so the password entry itself
                # is never written to the Playwright trace. Telemetry listeners attach
                # before the first navigation.
                page = context.new_page()
                session.attach(page)
                try:
                    page.goto(base_url + "/accounts/login/", wait_until="domcontentloaded", timeout=12000)
                except Exception as exc:
                    session.failure("login_navigation", f"{type(exc).__name__}: {exc}")
                expected_username = "ascend-qa-owner"
                if args.mode == "smoke":
                    username, password = load_credentials(root / "qa-login.txt")
                    expected_username = username
                    page.get_by_label("Username").fill(username)
                    page.get_by_label("Password").fill(password)
                    page.get_by_role("button", name="Sign in locally").click(timeout=8000)
                    page.locator(".username").wait_for(state="visible", timeout=8000)
                    password = ""  # Do not retain credential text beyond login.
                    if page.locator(".username").inner_text().strip() != expected_username:
                        raise ValueError("Smoke login did not reach the expected synthetic QA account.")
                else:
                    print(f"Instrumented browser is open at {base_url}. Sign in only with the synthetic username {expected_username}.")
                    print("Use only synthetic data. Do not enter real owner/client records. External domains are blocked by this harness.")
                    print("Tracing starts only after the synthetic account is visible. In this terminal: press Enter to capture a screenshot; type q then Enter to finish.")
                    page.locator(".username").wait_for(state="visible", timeout=120000)
                    if page.locator(".username").inner_text().strip() != expected_username:
                        raise ValueError("Interactive session did not reach the expected synthetic QA account.")
                context.tracing.start(screenshots=False, snapshots=False, sources=False)
                if args.mode == "smoke":
                    routes = args.path or ["/", "/discover/", "/agencies/", "/opportunities/", "/clients/", "/finance/", "/insights/", "/settings/"]
                    for route in routes:
                        if not route.startswith("/") or ".." in route:
                            raise ValueError(f"Unsafe route path: {route!r}")
                        try:
                            response = page.goto(base_url + route, wait_until="domcontentloaded", timeout=12000)
                            if not response:
                                failures.append(f"No response for {route}")
                            if not page.locator(".username").is_visible() or page.locator(".username").inner_text().strip() != expected_username:
                                failures.append(f"Expected synthetic owner identity was not visible on {route}")
                                session.failure("authenticated_identity", f"Identity missing on {route}")
                            session.screenshot(page, route.strip("/") or "today")
                        except Exception as exc:
                            failures.append(f"{route}: {type(exc).__name__}: {exc}")
                            session.failure("smoke_route", f"{route}: {type(exc).__name__}")
                else:
                    print("The instrumented session is authenticated. Evidence is written incrementally; tracing began only after the login action completed.")
                    while True:
                        try:
                            command = input("QA diagnostics [Enter=screenshot, q=finish]: ").strip().lower()
                        except EOFError:
                            command = "q"
                        if command == "q":
                            break
                        session.screenshot(page, f"manual-{len(session.screenshots) + 1}")
                if session.http_errors:
                    failures.append(f"Unexpected HTTP errors: {len(session.http_errors)}")
                if session.errors:
                    failures.append(f"Unhandled page errors: {len(session.errors)}")
                if session.external_domains:
                    failures.append(f"External domain requests were blocked: {', '.join(sorted(session.external_domains))}")
                if session.failures:
                    failures.append(f"Diagnostics failures recorded: {len(session.failures)}")
            finally:
                # Trace stop and browser cleanup must happen before sync_playwright
                # exits and shuts down the browser's event loop.
                session.finish(root, context)
                finalized = True
                if context is not None:
                    try:
                        context.close()
                    except Exception as exc:
                        session.failure("browser_context_cleanup", type(exc).__name__)
                if browser is not None:
                    try:
                        browser.close()
                    except Exception as exc:
                        session.failure("browser_cleanup", type(exc).__name__)
    except KeyboardInterrupt:
        session.event("session_interrupted", reason="keyboard_interrupt")
        failures.append("Session interrupted by operator.")
    except Exception as exc:
        session.failure("harness", f"{type(exc).__name__}: {exc}")
        failures.append(f"{type(exc).__name__}: {exc}")
    finally:
        if not finalized:
            session.finish(root, None)
        session.finished = datetime.now(timezone.utc).isoformat()
        session._write_reports()
        print(f"QA diagnostics artifacts: {session.directory}")
        print(f"Sanitized shareable summary: {session.shareable_path}")
    return 1 if failures or session.failures or session.http_errors or session.errors or session.external_domains else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Local-only ASCEND QA browser diagnostics. Raw evidence stays on this machine.")
    parser.add_argument("mode", choices=("interactive", "smoke"))
    parser.add_argument("--url", default="http://127.0.0.1:18081")
    parser.add_argument("--root", type=Path, help="QA root; must contain the ASCEND QA marker.")
    parser.add_argument("--width", type=int, default=1365)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--path", action="append", help="Additional path for smoke mode; may be repeated.")
    args = parser.parse_args()
    if not 320 <= args.width <= 3840 or not 480 <= args.height <= 2160:
        parser.error("Viewport must be between 320x480 and 3840x2160.")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
