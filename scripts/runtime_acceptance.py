"""Prepare and exercise a synthetic DEBUG=False ASCEND runtime.

Only the PowerShell wrapper should call this helper. Fixture creation refuses
to use a database outside the wrapper's newly allocated artifact directory.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from django.utils import timezone

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ascend.settings")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from playwright.sync_api import sync_playwright

from workspace.models import Agreement, CommercialQuote, Invoice, Milestone, Opportunity, Project, QuoteVersion
from workspace.services import create_capture


def prepare(output_path: Path) -> None:
    if not os.environ.get("ASCEND_RUNTIME_PASSWORD"):
        raise ImproperlyConfigured("ASCEND_RUNTIME_PASSWORD must be set by the isolated PowerShell wrapper.")
    requested_database = Path(os.environ.get("ASCEND_DB_PATH", "")).resolve()
    configured_database = Path(connection.settings_dict["NAME"]).resolve()
    guard_value = os.environ.get("ASCEND_RUNTIME_ACTIVE_DB_GUARD")
    if not guard_value:
        raise ImproperlyConfigured("The active-owner database isolation guard is missing.")
    guarded_owner_database = Path(guard_value).resolve()
    artifact_root = output_path.resolve().parent
    expected_database = (artifact_root / "data" / "isolated-runtime.sqlite3").resolve()
    expected_data_directory = (artifact_root / "data").resolve()
    if configured_database != requested_database or requested_database == guarded_owner_database:
        raise ImproperlyConfigured("Refusing to create runtime fixtures outside the isolated synthetic database.")
    if configured_database != expected_database or Path(settings.DATA_DIR).resolve() != expected_data_directory:
        raise ImproperlyConfigured("Runtime database and data directory must be inside the newly allocated artifact directory.")

    User = get_user_model()
    if User.objects.filter(username="ascend-runtime-check").exists():
        raise ImproperlyConfigured("Refusing to reuse a database that already contains the runtime fixture account.")
    User.objects.create_user(username="ascend-runtime-check", password=os.environ["ASCEND_RUNTIME_PASSWORD"])
    opportunity, _ = create_capture({
        "title": "Synthetic runtime validation opportunity",
        "kind": Opportunity.Kind.ACTIVE_REQUEST,
        "requirement_summary": "Synthetic isolated runtime smoke-test data; not a real lead.",
        "source_url": "https://example.test/ascend-runtime-validation",
        "source_text": "Synthetic test fixture only.",
        "company_name": "Synthetic Runtime Validation Client",
    })
    quote = CommercialQuote.objects.create(opportunity=opportunity)
    version = QuoteVersion.objects.create(
        quote=quote,
        version=1,
        engagement_model=QuoteVersion.Engagement.FIXED,
        currency="INR",
        billable_units="1.00",
        unit_label="project",
        hours_per_unit="1.00",
        target_rate="2500.00",
        deliverables="Synthetic runtime validation deliverable.",
    )
    agreement = Agreement.objects.create(
        quote_version=version,
        reference="SYNTHETIC-RUNTIME-AGREEMENT",
        effective_date=timezone.localdate(),
        approved_scope="Synthetic isolated runtime validation scope.",
        approval_evidence="Synthetic test fixture only.",
        currency="INR",
        scope_amount="2500.00",
    )
    project = Project.objects.create(agreement=agreement)
    Milestone.objects.create(
        project=project,
        position=1,
        title="Synthetic runtime milestone",
        deliverable="Synthetic validation output.",
        amount="2500.00",
    )
    invoice = Invoice.objects.create(
        invoice_number="SYN-RUNTIME-001",
        project=project,
        client_name_snapshot="Synthetic Runtime Validation Client",
        currency="INR",
        subtotal="2500.00",
        tax_amount="0.00",
        total="2500.00",
    )
    output_path.write_text(json.dumps({
        "opportunity": opportunity.pk,
        "quote": quote.pk,
        "version": version.pk,
        "project": project.pk,
        "invoice": invoice.pk,
    }), encoding="utf-8")


def verify(base_url: str, artifact_dir: Path, fixture_path: Path) -> None:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    assets: dict[str, dict] = {}
    pages: list[dict] = []
    page_errors: list[str] = []
    console_errors: list[str] = []
    failed_requests: list[str] = []
    request_failures: list[dict] = []
    cancelled_requests: list[dict] = []
    successful_browser_assets: set[str] = set()
    http_errors: list[dict] = []
    screenshots: list[str] = []
    authenticated_identity = None
    browser = context = page = None
    report = {
        "status": "running", "assets": assets, "pages": pages,
        "page_errors": page_errors, "console_errors": console_errors,
        "failed_requests": failed_requests, "cancelled_requests": cancelled_requests,
        "http_errors": http_errors,
        "failures": failures, "screenshots": screenshots,
        "authenticated_identity": authenticated_identity, "artifacts": str(artifact_dir),
    }

    def note_http_error(status: int, url: str, method: str = "GET") -> None:
        http_errors.append({"status": status, "url": url, "method": method})

    def on_response(response) -> None:
        if response.status >= 400:
            note_http_error(response.status, response.url, response.request.method)
        elif response.url.split("?", 1)[0].endswith(("/static/css/app.css", "/static/js/app.js", "/favicon.ico")):
            successful_browser_assets.add(response.url)

    def on_request_failed(request) -> None:
        request_failures.append({
            "method": request.method,
            "url": request.url,
            "failure": request.failure or "unknown failure",
        })

    def write_report() -> None:
        report["status"] = "passed" if not failures else "failed"
        report["authenticated_identity"] = authenticated_identity
        (artifact_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    try:
        fixtures = json.loads(fixture_path.read_text(encoding="utf-8"))
        asset_expectations = {
            "/static/css/app.css": ({"text/css"}, None),
            "/static/js/app.js": ({"application/javascript", "text/javascript"}, None),
            "/favicon.ico": ({"image/x-icon", "image/vnd.microsoft.icon"}, b"\x00\x00\x01\x00"),
        }
        for path, (expected_mimes, signature) in asset_expectations.items():
            try:
                with urllib.request.urlopen(base_url + path, timeout=5) as response:
                    content_type = response.headers.get_content_type()
                    body = response.read(8192)
                    assets[path] = {"status": response.status, "content_type": content_type}
                    if response.status >= 400:
                        note_http_error(response.status, base_url + path)
                    if response.status != 200:
                        failures.append(f"{path} returned HTTP {response.status}")
                    if content_type not in expected_mimes:
                        failures.append(f"{path} MIME was {content_type}, expected one of {sorted(expected_mimes)}")
                    if signature and not body.startswith(signature):
                        failures.append(f"{path} did not return the expected ICO file signature")
            except urllib.error.HTTPError as exc:
                content_type = exc.headers.get_content_type() if exc.headers else None
                assets[path] = {"status": exc.code, "content_type": content_type}
                note_http_error(exc.code, base_url + path)
                failures.append(f"{path} returned HTTP {exc.code}")
            except Exception as exc:
                failed_requests.append(f"GET {base_url + path}: {exc}")
                failures.append(f"Could not reach {path}: {exc}")

        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                page = context.new_page()
                page.on("response", on_response)
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
                page.on("requestfailed", on_request_failed)
                login_response = page.goto(base_url + "/accounts/login/", wait_until="networkidle")
                if not login_response or login_response.status != 200:
                    failures.append(f"Login form did not return HTTP 200: {login_response.status if login_response else 'no response'}")
                page.get_by_label("Username").fill("ascend-runtime-check")
                page.get_by_label("Password").fill(os.environ["ASCEND_RUNTIME_PASSWORD"])
                page.get_by_role("button", name="Sign in locally").click()
                page.get_by_role("heading", name="Today", exact=True).wait_for()
                if "/accounts/login/" in page.url:
                    failures.append("Login completed but the browser remained on the login route.")
                authenticated_identity = page.locator(".username").inner_text().strip()
                if authenticated_identity != "ascend-runtime-check":
                    failures.append(f"Authenticated page identity was {authenticated_identity!r}, expected ascend-runtime-check.")

                page.goto(base_url + "/discover/inbox/capture/", wait_until="networkidle")
                page.get_by_label("Opportunity title").fill("Synthetic runtime capture workflow")
                page.get_by_label("Original source URL").fill("https://example.test/ascend-runtime-capture")
                page.get_by_label("Relevant excerpt or owner referral note").fill("Synthetic isolated smoke-test capture; not a real client request.")
                page.get_by_label("Owner-reviewed engagement type").select_option("freelance_requirement")
                page.get_by_role("button", name="Save to discovery inbox").click()
                page.get_by_role("heading", name="Opportunity discovery inbox", exact=True).wait_for()
                page.get_by_text("Synthetic runtime capture workflow", exact=True).wait_for()

                routes = [
                    ("today", "/"), ("discover", "/discover/"),
                    ("capture", "/discover/inbox/capture/"), ("agencies", "/agencies/"),
                    ("pipeline", "/opportunities/"), ("clients", "/clients/"),
                    ("quote", f"/quotes/{fixtures['quote']}/versions/{fixtures['version']}/"),
                    ("proposal_preview", f"/documents/preview/proposal/{fixtures['version']}/"),
                    ("project", f"/projects/{fixtures['project']}/"),
                    ("invoice", f"/invoices/{fixtures['invoice']}/"), ("finance", "/finance/"),
                    ("insights", "/insights/"), ("settings", "/settings/"),
                ]
                for name, path in routes:
                    response = page.goto(base_url + path, wait_until="networkidle")
                    if not response or response.status != 200:
                        failures.append(f"{name} returned HTTP {response.status if response else 'no response'} for {path}")
                    if "/accounts/login/" in page.url:
                        failures.append(f"{name} redirected to login; authenticated access was lost.")
                    if page.locator(".username").inner_text().strip() != "ascend-runtime-check":
                        failures.append(f"{name} did not render the synthetic owner identity.")
                    if not page.locator("body").inner_text().strip():
                        failures.append(f"{name} rendered an empty body")
                    pages.append({"name": name, "status": response.status if response else None, "url": page.url, "title": page.title()})
                    screenshot = artifact_dir / f"{name}-desktop.png"
                    page.screenshot(path=str(screenshot), full_page=True)
                    screenshots.append(str(screenshot))
                    if name == "agencies" and page.title() != "Agency partnerships · ASCEND":
                        failures.append(f"Agency page title was {page.title()!r}; expected one ASCEND suffix.")
                    if name == "today":
                        computed = page.locator("body").evaluate("node => { const sidebar = document.querySelector('.sidebar'); const control = document.querySelector('button, .button'); return {font: getComputedStyle(node).fontFamily, color: getComputedStyle(node).color, background: getComputedStyle(node).backgroundColor, sidebarBackground: sidebar && getComputedStyle(sidebar).backgroundColor, sidebarColor: sidebar && getComputedStyle(sidebar).color, controlBackground: control && getComputedStyle(control).backgroundColor, cssRules: [...document.styleSheets].reduce((n, sheet) => n + (sheet.cssRules?.length || 0), 0)}; }")
                        if not computed["font"] or computed["cssRules"] == 0 or not computed["sidebarBackground"]:
                            failures.append(f"Computed styles indicate missing CSS: {computed}")
                        pages[-1]["computed_styles"] = computed
                        for width in (768, 390):
                            page.set_viewport_size({"width": width, "height": 900})
                            screenshot = artifact_dir / f"today-{width}.png"
                            page.screenshot(path=str(screenshot), full_page=True)
                            screenshots.append(str(screenshot))
                            if page.evaluate("document.documentElement.scrollWidth") > width:
                                failures.append(f"Today overflows horizontally at {width}px")
                        page.set_viewport_size({"width": 1280, "height": 900})
            except Exception as exc:
                failures.append(f"Unexpected runtime acceptance exception: {type(exc).__name__}: {exc}")
                if page is not None:
                    try:
                        screenshot = artifact_dir / "acceptance-failure.png"
                        page.screenshot(path=str(screenshot), full_page=True)
                        screenshots.append(str(screenshot))
                    except Exception as screenshot_exc:
                        failures.append(f"Could not preserve failure screenshot: {screenshot_exc}")
            finally:
                # Playwright sync resources are bound to this context's event loop.
                # Close them before leaving `with sync_playwright()` so shutdown
                # cannot report a false failure after a successful browser run.
                for resource in (context, browser):
                    if resource is not None:
                        try:
                            resource.close()
                        except Exception as exc:
                            failures.append(f"Browser cleanup failed: {exc}")
                context = browser = page = None
    except Exception as exc:
        failures.append(f"Unexpected runtime acceptance exception: {type(exc).__name__}: {exc}")
        if page is not None:
            try:
                screenshot = artifact_dir / "acceptance-failure.png"
                page.screenshot(path=str(screenshot), full_page=True)
                screenshots.append(str(screenshot))
            except Exception as screenshot_exc:
                failures.append(f"Could not preserve failure screenshot: {screenshot_exc}")
    finally:
        for item in request_failures:
            # Chromium can cancel a duplicate static request while replacing a
            # document. Report that event separately only when the same asset
            # also completed successfully in this browser session; an asset
            # that never loaded, or any other aborted request, remains a failure.
            asset_url = item["url"].split("?", 1)[0]
            is_static_asset = asset_url.endswith(("/static/css/app.css", "/static/js/app.js", "/favicon.ico"))
            if "ERR_ABORTED" in item["failure"] and is_static_asset and item["url"] in successful_browser_assets:
                cancelled_requests.append(item)
            else:
                failed_requests.append(f"{item['method']} {item['url']}: {item['failure']}")
        if page_errors:
            failures.append("JavaScript page errors: " + "; ".join(page_errors))
        if console_errors:
            failures.append("Browser console errors: " + " | ".join(console_errors))
        if http_errors:
            failures.append("HTTP 4xx/5xx responses: " + " | ".join(f"{item['status']} {item['method']} {item['url']}" for item in http_errors))
        if failed_requests:
            failures.append("Failed network requests: " + " | ".join(failed_requests))
        report["status"] = "passed" if not failures else "failed"
        report["authenticated_identity"] = authenticated_identity
        (artifact_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(json.dumps(report, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    command = sys.argv[1]
    try:
        if command == "prepare":
            prepare(Path(sys.argv[2]))
        elif command == "verify":
            verify(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        else:
            raise SystemExit("Use prepare or verify")
    except Exception as exc:
        if command == "verify" and len(sys.argv) > 3:
            candidate = Path(sys.argv[3]).resolve()
        elif command == "prepare" and len(sys.argv) > 2:
            candidate = Path(sys.argv[2]).resolve().parent
        else:
            candidate = Path(os.environ.get("ASCEND_RUNTIME_ARTIFACT_ROOT", REPOSITORY_ROOT / "tmp")).resolve()
        candidate.mkdir(parents=True, exist_ok=True)
        failure = {
            "status": "failed", "stage": command, "exception": type(exc).__name__,
            "message": str(exc),
            "artifacts": os.environ.get("ASCEND_RUNTIME_ARTIFACT_ROOT", str(candidate)),
        }
        (candidate / "failure.json").write_text(json.dumps(failure, indent=2), encoding="utf-8")
        print(json.dumps(failure, indent=2), file=sys.stderr)
        raise
