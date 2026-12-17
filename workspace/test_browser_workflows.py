"""Optional Playwright smoke tests; browser tooling is never a runtime dependency."""

import unittest
import secrets
import tempfile
from datetime import timedelta
from functools import wraps
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TransactionTestCase
from django.utils import timezone

from workspace.models import Opportunity
from workspace.services import create_capture

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - depends on optional developer tooling
    PlaywrightError = Exception
    sync_playwright = None

_BROWSER_TEST_PASSWORD = secrets.token_urlsafe(32)


def ensure_browser_fixtures():
    """Create browser fixtures after TransactionTestCase has flushed its database."""
    owner, _created = get_user_model().objects.get_or_create(username="browser-owner")
    owner.set_password(_BROWSER_TEST_PASSWORD)
    owner.save(update_fields=["password"])
    call_command("seed_services", verbosity=0)


def capture_screenshot_on_failure(test_method):
    @wraps(test_method)
    def wrapped(self, *args, **kwargs):
        try:
            return test_method(self, *args, **kwargs)
        except BaseException:
            try:
                safe_name = test_method.__name__
                screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-failures"
                screenshot_dir.mkdir(parents=True, exist_ok=True)
                screenshot = screenshot_dir / f"ascend-browser-failure-{safe_name}.png"
                self.page.screenshot(path=str(screenshot), full_page=True)
            except Exception:
                pass
            raise
    return wrapped


@unittest.skipUnless(sync_playwright, "Optional Playwright package is not installed; see requirements-browser.txt")
class AcquisitionBrowserWorkflowTests(StaticLiveServerTestCase):
    """Exercise the local acquisition path in a real browser with synthetic records."""

    @classmethod
    def setUpClass(cls):
        # Django starts the isolated live-server test DB here, but Playwright is
        # deliberately not started until per-test DB setup and fixture creation finish.
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        # Each per-test Playwright loop has already been closed in tearDown,
        # before TransactionTestCase performs its database cleanup.
        super().tearDownClass()

    def _close_browser_resources(self):
        try:
            if getattr(self, "context", None):
                self.context.close()
        finally:
            try:
                if getattr(self, "browser", None):
                    self.browser.close()
            finally:
                if getattr(self, "playwright", None):
                    self.playwright.stop()

    def setUp(self):
        # TransactionTestCase flushes before setUp(). Do all synchronous ORM
        # fixture work before starting Playwright's sync API event loop.
        ensure_browser_fixtures()
        owner = get_user_model().objects.get(username="browser-owner")
        self.owner_id = owner.pk
        from workspace.models import Service
        self.service_count = Service.objects.count()
        self.intake_opportunity = None
        self.pdf_quote_version = None
        self.training_project_id = None
        self.training_invoice_id = None
        self.discovery_call_time = timezone.localtime(timezone.now() + timedelta(days=2)).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M")
        if self._testMethodName == "test_intake_drafts_are_tab_scoped_and_stale_versions_need_owner_resolution":
            opportunity, _ = create_capture({
                "title": "Synthetic browser intake opportunity",
                "kind": Opportunity.Kind.ACTIVE_REQUEST,
                "requirement_summary": "Synthetic paid Django contract fixture for browser validation.",
                "source_url": "https://example.test/synthetic-intake",
                "source_text": "Synthetic test fixture only.",
                "company_name": "Synthetic Intake Client",
            })
            opportunity.stage = Opportunity.Stage.QUALIFIED
            opportunity.save(update_fields=["stage"])
            self.intake_opportunity = opportunity
        elif self._testMethodName == "test_native_pdf_preview_finalize_and_manual_download":
            from decimal import Decimal
            from workspace.models import CommercialQuote, QuoteVersion

            opportunity, _ = create_capture({
                "title": "Synthetic browser native-PDF quotation",
                "kind": Opportunity.Kind.ACTIVE_REQUEST,
                "requirement_summary": "Synthetic test requirement for a browser PDF preview.",
                "source_url": "https://example.test/synthetic-browser-pdf",
                "source_text": "Synthetic test fixture only.",
                "company_name": "Synthetic Browser PDF Client",
            })
            quote = CommercialQuote.objects.create(opportunity=opportunity)
            self.pdf_quote_version = QuoteVersion.objects.create(
                quote=quote, version=1, currency="INR", engagement_model=QuoteVersion.Engagement.FIXED,
                client_objective="Synthetic browser proposal objective.",
                deliverables="A safe synthetic PDF from reviewed source fields.",
                billable_units=Decimal("2.00"), target_rate=Decimal("1000.00"),
                floor_amount=Decimal("100.00"), floor_override_reason="SYNTHETIC PRIVATE FLOOR",
            )
            from workspace.models import OwnerProfile
            OwnerProfile.objects.create(user=owner, display_name="Synthetic Browser Owner", legal_name="Synthetic Browser Owner")
        elif self._testMethodName == "test_training_session_lifecycle_and_draft_billing_in_browser":
            from decimal import Decimal
            from workspace.models import Agreement, CommercialQuote, Invoice, Project, QuoteVersion, TrainingEngagement

            opportunity, _ = create_capture({
                "title": "Synthetic browser Python training engagement",
                "kind": Opportunity.Kind.ACTIVE_REQUEST,
                "requirement_summary": "Synthetic training lifecycle browser fixture.",
                "source_url": "https://example.test/synthetic-training-browser",
                "source_text": "Synthetic test fixture only.",
                "company_name": "Synthetic Browser Training Client",
            })
            quote = CommercialQuote.objects.create(opportunity=opportunity)
            version = QuoteVersion.objects.create(
                quote=quote, version=1, engagement_model=QuoteVersion.Engagement.TRAINING,
                currency="INR", billable_units=Decimal("1.00"), unit_label="session",
                hours_per_unit=Decimal("2.00"), target_rate=Decimal("1200.00"),
                training_sessions=1, training_session_hours=Decimal("2.00"),
                deliverables="Synthetic Python API training curriculum",
            )
            agreement = Agreement.objects.create(
                quote_version=version, reference="SYNTHETIC-BROWSER-TRAINING-AGREEMENT",
                effective_date=timezone.localdate(), approved_scope="One synthetic training session",
                approval_evidence="Synthetic owner test approval", currency="INR", scope_amount=Decimal("1200.00"),
            )
            TrainingEngagement.objects.create(
                agreement=agreement, curriculum_reference="Python API testing",
                contracted_sessions=1, session_duration_minutes=120,
                rate_per_session=Decimal("1200.00"), currency="INR",
                rate_terms_confirmed=True, contracted_slot_amounts={"1": "1200.00"},
            )
            project = Project.objects.create(agreement=agreement, status=Project.Status.ACTIVE)
            invoice = Invoice.objects.create(
                invoice_number="SYNTHETIC-BROWSER-TRAINING-DRAFT", project=project,
                client_name_snapshot="Synthetic Browser Training Client", currency="INR",
                subtotal=Decimal("0.00"), tax_amount=Decimal("0.00"), total=Decimal("0.00"),
            )
            self.training_project_id = project.pk
            self.training_invoice_id = invoice.pk

        self.playwright = None
        self.browser = None
        self.context = None
        try:
            self.playwright = sync_playwright().start()
            self.browser = self.playwright.chromium.launch(headless=True)
            self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
            self.page = self.context.new_page()
            self.page_errors = []
            self.console_errors = []
            self.failed_requests = []
            self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
            self.page.on("console", lambda message: self.console_errors.append(message.text) if message.type == "error" else None)
            self.page.on("requestfailed", lambda request: self.failed_requests.append(f"{request.method} {request.url}: {request.failure}"))
        except BaseException:
            self._close_browser_resources()
            raise

    def tearDown(self):
        if getattr(self._outcome, "success", True) is False:
            try:
                safe_name = self.id().rsplit(".", 1)[-1]
                screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-failures"
                screenshot_dir.mkdir(parents=True, exist_ok=True)
                self.page.screenshot(path=str(screenshot_dir / f"ascend-browser-failure-{safe_name}.png"), full_page=True)
            except Exception:
                pass
        self._close_browser_resources()

    def test_owner_and_service_fixtures_exist_before_browser_navigation(self):
        self.assertTrue(self.owner_id)
        self.assertEqual(self.service_count, 18)

    @capture_screenshot_on_failure
    def test_agency_creation_keeps_demand_prospective_and_records_manual_send(self):
        page = self.page
        page.goto(f"{self.live_server_url}/accounts/login/")
        page.get_by_label("Username").fill("browser-owner")
        page.get_by_label("Password").fill(_BROWSER_TEST_PASSWORD)
        page.get_by_role("button", name="Sign in locally").click()
        page.get_by_role("heading", name="Today", exact=True).wait_for()

        page.goto(f"{self.live_server_url}/agencies/")
        self.assertEqual(page.title(), "Agency partnerships · ASCEND")
        page.goto(f"{self.live_server_url}/agencies/new/")
        page.get_by_label("Agency name").fill("Synthetic Browser Agency")
        page.get_by_label("Research source URL").fill("https://example.test/synthetic-agency")
        page.get_by_label("Published business contact channel").fill("partnership@example.test")
        page.get_by_label("Contact evidence").fill("Synthetic test fixture publication evidence")
        page.get_by_role("button", name="Save owner research").click()
        page.get_by_role("heading", name="Synthetic Browser Agency", exact=False).wait_for()
        self.assertIn("No current subcontracting requirement is verified.", page.locator("body").inner_text())

        page.get_by_role("link", name="Draft partnership introduction").click()
        page.get_by_label("I reviewed this message and every included claim for this agency").check()
        page.get_by_role("button", name="Save reviewed draft").click()
        page.get_by_text("I do not know whether you currently need additional support", exact=False).wait_for()
        page.get_by_label("Where and when you actually sent this draft").fill("Synthetic browser workflow confirmation")
        page.get_by_label("I manually sent this exact reviewed draft").check()
        page.get_by_role("button", name="Record manual send").click()
        screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-workflows"
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(screenshot_dir / "agency-manual-send.png"), full_page=True)
        detail_text = page.locator("body").inner_text()
        self.assertIn("Synthetic browser workflow confirmation", detail_text)
        self.assertIn("Manually marked sent", detail_text)
        self.assertEqual(self.page_errors, [], f"Browser JavaScript errors: {self.page_errors}")
        self.assertEqual(self.console_errors, [], f"Browser console errors: {self.console_errors}")

    @capture_screenshot_on_failure
    def test_native_pdf_preview_finalize_and_manual_download(self):
        from workspace.models import FinalizedDocument

        page = self.page
        page.goto(f"{self.live_server_url}/accounts/login/")
        page.get_by_label("Username").fill("browser-owner")
        page.get_by_label("Password").fill(_BROWSER_TEST_PASSWORD)
        page.get_by_role("button", name="Sign in locally").click()
        page.get_by_role("heading", name="Today", exact=True).wait_for()

        version = self.pdf_quote_version
        preview_url = f"{self.live_server_url}/quotes/{version.quote_id}/versions/{version.pk}/"
        page.goto(preview_url)
        self.assertNotIn("SYNTHETIC PRIVATE FLOOR", page.locator("body").inner_text())
        page.get_by_role("link", name="Preview proposal PDF").click()
        page.get_by_role("heading", name="Project proposal").wait_for()
        screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-workflows"
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        for label, width in (("desktop", 1280), ("tablet", 768), ("mobile", 390)):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            page.screenshot(path=str(screenshot_dir / f"pdf-proposal-preview-{label}.png"), full_page=True)
        page.get_by_label("I reviewed this client-facing document and confirm the source facts and commercial terms.").check()
        page.get_by_role("button", name="Finalize and save PDF").click()
        page.get_by_text("Immutable local PDF snapshot", exact=False).wait_for()
        self.assertIn("PDF SHA-256", page.locator("body").inner_text())
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390, "Finalized-document hashes must not create mobile page overflow.")
        page.screenshot(path=str(screenshot_dir / "pdf-finalized-snapshot.png"), full_page=True)
        with page.expect_download() as download_info:
            page.get_by_role("link", name="Download PDF").click()
        download = download_info.value
        self.assertTrue(download.suggested_filename.endswith(".pdf"))
        downloaded_path = download.path()
        self.assertTrue(downloaded_path)
        self.assertTrue(Path(downloaded_path).read_bytes().startswith(b"%PDF-"))
        self.assertEqual(self.page_errors, [], f"Browser JavaScript errors: {self.page_errors}")
        self.assertEqual(self.console_errors, [], f"Browser console errors: {self.console_errors}")
        # Chromium may report a download response as an aborted navigation even
        # though the browser has successfully handed the PDF to its download manager.
        expected_download_abort = [item for item in self.failed_requests if "/documents/" in item and "/pdf/" in item and "ERR_ABORTED" in item]
        unexpected_failures = [item for item in self.failed_requests if item not in expected_download_abort]
        self.assertLessEqual(len(expected_download_abort), 1, f"Repeated PDF download failures: {self.failed_requests}")
        self.assertEqual(unexpected_failures, [], f"Failed browser requests: {unexpected_failures}")

        # Stop Playwright before direct ORM assertions; transaction cleanup also runs after this.
        self._close_browser_resources()
        self.playwright = self.browser = self.context = None
        document = FinalizedDocument.objects.get(document_type=FinalizedDocument.Type.PROPOSAL)
        self.assertEqual(document.source_object_id, version.pk)
        self.assertNotIn("SYNTHETIC PRIVATE FLOOR", str(document.source_snapshot))

    @capture_screenshot_on_failure
    def test_training_session_lifecycle_and_draft_billing_in_browser(self):
        from pathlib import Path
        from workspace.models import InvoiceLine

        page = self.page
        page.goto(f"{self.live_server_url}/accounts/login/")
        page.get_by_label("Username").fill("browser-owner")
        page.get_by_label("Password").fill(_BROWSER_TEST_PASSWORD)
        page.get_by_role("button", name="Sign in locally").click()
        page.get_by_role("heading", name="Today", exact=True).wait_for()
        project_url = f"{self.live_server_url}/projects/{self.training_project_id}/"
        page.goto(project_url)
        page.get_by_role("heading", name="Technical training sessions").wait_for()
        schedule_form = page.locator(f'form[action$="/projects/{self.training_project_id}/training/sessions/"]')
        schedule_form.locator('input[name="scheduled_at"]').fill(self.discovery_call_time)
        schedule_form.locator('input[name="preparation_hours"]').fill("1.50")
        schedule_form.get_by_role("button", name="Schedule session").click()
        page.get_by_text("Training session scheduled.", exact=False).wait_for()
        page.get_by_text("Session #1", exact=False).wait_for()
        screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-workflows"
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        for label, width in (("desktop", 1280), ("tablet", 768), ("mobile", 390)):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            page.screenshot(path=str(screenshot_dir / f"training-session-scheduled-{label}.png"), full_page=True)

        page.get_by_text("Record session outcome", exact=True).click()
        complete_form = page.locator('form[action$="/complete/"]')
        complete_form.locator('input[name="actual_duration_minutes"]').fill("115")
        complete_form.locator('input[name="preparation_hours"]').fill("2.00")
        complete_form.get_by_role("button", name="Record completed teaching").click()
        page.get_by_text("Completed teaching session recorded.", exact=False).wait_for()
        self.assertIn("115 minutes teaching", page.locator("body").inner_text())
        billing_form = page.locator(f'form[action$="/projects/{self.training_project_id}/training/bill/"]')
        billing_form.locator('select[name="invoice"]').select_option(str(self.training_invoice_id))
        billing_form.get_by_role("button", name="Add completed sessions to draft invoice").click()
        page.get_by_role("heading", name="Invoice SYNTHETIC-BROWSER-TRAINING-DRAFT").wait_for()
        self.assertIn("1200.00", page.locator("body").inner_text())
        self._close_browser_resources()
        self.playwright = self.browser = self.context = None
        self.assertEqual(InvoiceLine.objects.filter(invoice_id=self.training_invoice_id).count(), 1)
        self.assertEqual(self.page_errors, [], f"Browser JavaScript errors: {self.page_errors}")
        self.assertEqual(self.console_errors, [], f"Browser console errors: {self.console_errors}")

    @capture_screenshot_on_failure
    def test_quick_capture_requires_owner_review_and_dashboard_sections_are_accessible(self):
        page = self.page
        page.goto(f"{self.live_server_url}/accounts/login/")
        page.get_by_label("Username").fill("browser-owner")
        page.get_by_label("Password").fill(_BROWSER_TEST_PASSWORD)
        page.get_by_role("button", name="Sign in locally").click()
        page.get_by_role("heading", name="Today", exact=True).wait_for()

        contrast = page.locator(".sidebar .top-actions button.tertiary").evaluate("""el => {
          const rgb = value => value.match(/[\\d.]+/g).slice(0, 3).map(Number).map(c => {
            c /= 255; return c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4;
          });
          const luminance = value => { const c = rgb(value); return .2126*c[0] + .7152*c[1] + .0722*c[2]; };
          const fg = getComputedStyle(el).color, bg = getComputedStyle(el.closest('.sidebar')).backgroundColor;
          const values = [luminance(fg), luminance(bg)].sort((a,b) => b-a);
          return (values[0] + .05) / (values[1] + .05);
        }""")
        self.assertGreaterEqual(contrast, 4.5, f"Sidebar sign-out contrast was {contrast:.2f}:1")

        details = page.locator("details.action-group").first
        summary = details.locator("summary")
        summary.focus()
        page.keyboard.press("Enter")
        self.assertTrue(details.evaluate("el => el.open"), "Priority sections must be keyboard expandable.")

        page.goto(f"{self.live_server_url}/discover/quick-capture/")
        source_text = (
            "Title: Synthetic browser Python API contract\n"
            "Company: Synthetic browser client\n"
            "Tech stack: Python, Django\n"
            "Budget: Unknown\n"
            "We need an independent contractor for a paid API integration.\n"
            "https://example.test/browser-quick-capture"
        )
        page.get_by_label("Paste a public announcement, client requirement or agency information").fill(source_text)
        page.get_by_role("button", name="Analyze locally").click()
        page.get_by_label("Opportunity title").wait_for()
        self.assertEqual(page.get_by_label("Company or agency (if explicitly known)").input_value(), "Synthetic browser client")
        self.assertEqual(page.get_by_label("Explicit minimum budget").input_value(), "")
        screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-workflows"
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        for label, width in (("desktop", 1280), ("tablet", 768), ("mobile", 390)):
            page.set_viewport_size({"width": width, "height": 900})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            page.screenshot(path=str(screenshot_dir / f"quick-capture-review-{label}.png"), full_page=True)
        page.get_by_role("button", name="Confirm and save to inbox").click()
        page.get_by_text("Confirm the engagement type yourself", exact=False).wait_for()
        page.get_by_label("I reviewed and confirm the engagement type selected above").check()
        page.get_by_role("button", name="Confirm and save to inbox").click()
        page.get_by_role("heading", name="Opportunity discovery inbox", exact=True).wait_for()
        page.get_by_role("link", name="Synthetic browser Python API contract").wait_for()
        page.screenshot(path=str(screenshot_dir / "quick-capture-inbox.png"), full_page=True)
        self.assertEqual(self.page_errors, [], f"Browser JavaScript errors: {self.page_errors}")
        self.assertEqual(self.console_errors, [], f"Browser console errors: {self.console_errors}")
        self.assertEqual(self.failed_requests, [], f"Failed browser requests: {self.failed_requests}")

    @capture_screenshot_on_failure
    def test_intake_drafts_are_tab_scoped_and_stale_versions_need_owner_resolution(self):
        opportunity = self.intake_opportunity
        page = self.page
        page.goto(f"{self.live_server_url}/accounts/login/")
        page.get_by_label("Username").fill("browser-owner")
        page.get_by_label("Password").fill(_BROWSER_TEST_PASSWORD)
        page.get_by_role("button", name="Sign in locally").click()
        page.get_by_role("heading", name="Today", exact=True).wait_for()

        intake_url = f"{self.live_server_url}/opportunities/{opportunity.pk}/intake/"
        prefix = f"ascend:intake:{self.owner_id}:{opportunity.pk}:"
        page.goto(intake_url)
        page.locator('[data-draft-status][data-state="clean"]').wait_for()
        page.goto(f"{self.live_server_url}/opportunities/")
        self.assertEqual(page.evaluate("prefix => Object.keys(localStorage).filter(key => key.startsWith(prefix)).length", prefix), 0)

        page.goto(intake_url)
        page.locator('[name="contact_business"]').fill("Synthetic first-tab notes")
        page.locator('[data-draft-status][data-state="saved-locally"]').wait_for()

        second_tab = self.context.new_page()
        second_tab.on("pageerror", lambda error: self.page_errors.append(str(error)))
        second_tab.on("console", lambda message: self.console_errors.append(message.text) if message.type == "error" else None)
        second_tab.on("requestfailed", lambda request: self.failed_requests.append(f"{request.method} {request.url}: {request.failure}"))
        second_tab.goto(intake_url)
        second_tab.locator('[data-draft-status][data-state="conflict-requiring-resolution"]').wait_for()
        second_tab.get_by_role("button", name="Restore browser draft").click()
        second_tab.locator('[name="contact_business"]').wait_for()
        self.assertEqual(second_tab.locator('[name="contact_business"]').input_value(), "Synthetic first-tab notes")
        if second_tab.get_by_role("button", name="Continue with this tab's draft").is_visible():
            second_tab.get_by_role("button", name="Continue with this tab's draft").click()
        second_tab.get_by_role("button", name="Save intake draft").click()
        try:
            second_tab.locator('[data-draft-status][data-state="server-saved"]').wait_for(timeout=5000)
        except Exception as exc:
            screenshot = Path(tempfile.gettempdir()) / "ascend-browser-failure-intake-save.png"
            second_tab.screenshot(path=str(screenshot), full_page=True)
            current_state = second_tab.locator("[data-draft-status]").get_attribute("data-state")
            self.fail(f"The first intake save did not reach server-saved: state={current_state}; url={second_tab.url}; screenshot={screenshot}; page={second_tab.locator('body').inner_text()}")

        page.locator('[name="contact_business"]').fill("Synthetic stale-tab revision")
        page.get_by_role("button", name="Continue with this tab's draft").click()
        page.get_by_role("button", name="Save intake draft").click()
        page.get_by_text("Latest saved intake for comparison").wait_for()
        page.locator('[data-draft-status][data-state="conflict-requiring-resolution"]').wait_for()
        page.get_by_role("button", name="Use my submitted draft after reviewing the saved copy").click()
        page.locator('[data-draft-status][data-state="server-saved"]').wait_for()
        self.assertEqual(page.locator('[name="contact_business"]').input_value(), "Synthetic stale-tab revision")
        self.assertEqual(self.page_errors, [], f"Browser JavaScript errors: {self.page_errors}")
        self.assertEqual(self.console_errors, [], f"Browser console errors: {self.console_errors}")
        self.assertEqual(self.failed_requests, [], f"Failed browser requests: {self.failed_requests}")
        second_tab.close()

    @capture_screenshot_on_failure
    def test_login_capture_filter_review_promote_pipeline_and_logout(self):
        page = self.page
        page.goto(f"{self.live_server_url}/accounts/login/")
        page.get_by_label("Username").fill("browser-owner")
        page.get_by_label("Password").fill(_BROWSER_TEST_PASSWORD)
        page.get_by_role("button", name="Sign in locally").click()
        page.get_by_role("heading", name="Today", exact=True).wait_for()

        for width in (1280, 768, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"{self.live_server_url}/")
            page.get_by_role("heading", name="Today", exact=True).wait_for()
            page.goto(f"{self.live_server_url}/discover/inbox/")
            page.get_by_role("heading", name="Opportunity discovery inbox").wait_for()
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), width,
                f"The document overflows horizontally at {width}px.",
            )

        page.goto(f"{self.live_server_url}/discover/inbox/capture/")
        page.get_by_label("Opportunity title").fill("Synthetic browser contractor request")
        page.get_by_label("Original source URL").fill("https://example.test/browser-request")
        page.get_by_label("Relevant excerpt or owner referral note").fill(
            "A business explicitly seeks an independent contractor for paid Django API development."
        )
        page.get_by_label("Owner-reviewed engagement type").select_option("freelance_requirement")
        page.get_by_role("button", name="Save to discovery inbox").click()
        page.get_by_role("heading", name="Opportunity discovery inbox", exact=True).wait_for()
        page.get_by_text("Manual candidate saved to the discovery inbox", exact=False).wait_for()

        page.goto(f"{self.live_server_url}/discover/inbox/?status=new&type=freelance_requirement")
        page.get_by_role("cell", name="Synthetic browser contractor request").wait_for()
        page.get_by_role("link", name="Synthetic browser contractor request").click()
        page.locator('form[action$="/status/"] select[name="review_status"]').select_option("shortlisted")
        page.locator('form[action$="/status/"] input[name="confirmed"]').check()
        page.locator('form[action$="/status/"] button[type="submit"]').click()
        page.get_by_text("Shortlisted", exact=True).wait_for()

        promotion = page.locator('form[action$="/promote/"]')
        promotion.locator('select[name="stage"]').select_option("researching")
        promotion.locator('input[name="confirmed"]').check()
        promotion.locator('button[type="submit"]').click()
        page.get_by_role("heading", name="Synthetic browser contractor request").wait_for()
        page.locator(".page-head .meta .badge.info").filter(has_text="Researching").wait_for()

        stage_form = page.locator('form[action$="/stage/"]')
        stage_form.locator('select[name="stage"]').select_option("qualified")
        stage_form.locator('button[type="submit"]').click()
        page.locator(".page-head .meta .badge.info").filter(has_text="Qualified").wait_for()

        page.goto(f"{self.live_server_url}/")
        page.locator("details.action-group").first.locator("summary").click()
        page.get_by_role("heading", name="Qualified leads awaiting outreach").wait_for()
        for width in (1280, 768, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"{self.live_server_url}/")
            page.locator("details.action-group").first.locator("summary").click()
            page.get_by_role("heading", name="Qualified leads awaiting outreach").wait_for()
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), width,
                f"The populated Today action centre overflows horizontally at {width}px.",
            )
            screenshot_dir = Path(__file__).resolve().parents[1] / "tmp" / "browser-workflows"
            screenshot_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(screenshot_dir / f"today-qualified-{width}.png"), full_page=True)
        page.get_by_role("link", name="Synthetic browser contractor request", exact=True).click()
        page.get_by_role("heading", name="Synthetic browser contractor request", exact=True).wait_for()
        page.get_by_label("Move to stage").select_option("contact_ready")
        page.get_by_label("Reason / evidence note").fill("Owner reviewed the explicit paid contractor requirement and source freshness.")
        page.get_by_role("button", name="Save stage").click()
        page.locator(".page-head .meta .badge.info").filter(has_text="Contact-ready").wait_for()
        draft_link = page.get_by_role("link", name="Prepare outreach draft")
        self.assertTrue(draft_link.is_visible())
        draft_path = draft_link.get_attribute("href")
        self.assertIn("/drafts/new/", draft_path)
        draft_link.click()
        page.wait_for_url("**/drafts/new/", timeout=5000)
        try:
            page.get_by_role("heading", name="Prepare outreach draft").wait_for(timeout=5000)
        except PlaywrightError as exc:
            self.fail(f"Outreach draft page failed: url={page.url}; title={page.title()}; body={page.locator('body').inner_text()[:1000]}; browser_error={exc}")
        page.get_by_label("Subject").fill("Synthetic browser reply to a contract request")
        page.get_by_label("Body").fill("Thank you for sharing this requirement. I would be glad to discuss the stated API scope.")
        page.get_by_role("button", name="Save draft").click()
        page.get_by_text("Draft saved locally.", exact=False).wait_for()

        sent_form = page.locator('form[action$="/sent/"]')
        sent_form.locator('input[name="channel"]').fill("Synthetic manually reviewed channel")
        sent_form.locator('input[name="followup_business_days"]').fill("3")
        sent_form.locator('input[name="confirmed"]').check()
        sent_form.get_by_role("button", name="I sent this manually").click()
        page.get_by_text("Manual send recorded.", exact=False).wait_for()

        reply_form = page.locator('form[action$="/reply/"]')
        reply_form.locator('textarea[name="summary"]').fill("Synthetic client reply inviting a scope discussion.")
        reply_form.get_by_role("button", name="Record actual reply").click()
        page.get_by_text("Reply recorded.", exact=False).wait_for()
        page.locator(".page-head .meta .badge.info").filter(has_text="Replied").wait_for()

        page.get_by_label("Discovery call date and time").fill(self.discovery_call_time)
        page.get_by_label("Owner preparation notes (private)").fill("Synthetic browser call preparation note.")
        page.get_by_role("button", name="Schedule discovery call").click()
        page.get_by_text("Discovery call scheduled.", exact=False).wait_for()
        page.goto(f"{self.live_server_url}/")
        page.locator("details.action-group").nth(1).locator("summary").click()
        page.get_by_text("Discovery calls in the next 7 days", exact=False).wait_for()
        page.get_by_role("heading", name="Replies requiring action").wait_for()
        for width in (1280, 768, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"{self.live_server_url}/")
            page.locator("details.action-group").nth(1).locator("summary").click()
            page.get_by_text("Discovery calls in the next 7 days", exact=False).wait_for()
            page.get_by_role("heading", name="Replies requiring action").wait_for()
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), width,
                f"The Today call action overflows horizontally at {width}px.",
            )
        matching_links = page.get_by_role("link", name="Synthetic browser contractor request", exact=True)
        self.assertEqual(matching_links.count(), 2, "The reply and scheduled call action should each link to the opportunity.")
        matching_links.last.click()
        page.get_by_role("heading", name="Synthetic browser contractor request", exact=True).wait_for()

        page.locator('form[action*="logout"] button[type="submit"]').click()
        page.get_by_role("heading", name="Sign in").wait_for()
        self.assertEqual(self.page_errors, [], f"Browser JavaScript errors: {self.page_errors}")
        self.assertEqual(self.console_errors, [], f"Browser console errors: {self.console_errors}")
        self.assertEqual(self.failed_requests, [], f"Failed browser requests: {self.failed_requests}")
