from datetime import date
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .forms import CaptureForm, ClaimForm, InvoiceDraftForm, OutreachDraftForm, QuoteVersionForm
from .imports import preview_csv
from .models import (
    Activity,
    CapabilityClaim,
    Contact,
    Evidence,
    FollowUpTask,
    Agreement,
    ChangeRequest,
    CommercialQuote,
    DiscoveryBrief,
    Invoice,
    Milestone,
    Opportunity,
    OutreachDraft,
    OutreachTemplate,
    Service,
    ServiceVersion,
    Payment,
    PaymentAllocation,
    Project,
    QuoteVersion,
    RecurringEngagement,
    WorkLog,
    WorkLogInvoiceAllocation,
    OwnerProfile,
    InvoiceLine,
    CreditNote,
    FinalizedDocument,
)
from .test_browser_workflows import _BROWSER_TEST_PASSWORD, ensure_browser_fixtures
from .services import (
    business_days_after,
    buying_signal,
    create_capture,
    mark_draft_sent,
    match_services,
    record_reply,
    search_url,
    transition_opportunity,
    create_agreement,
    create_invoice,
    create_project_for_agreement,
    create_quote_version,
    issue_invoice,
    mark_quote_version_sent,
    allocate_payment,
    record_payment,
    record_payment_reversal,
    save_discovery_brief,
    start_project,
    void_invoice,
)


_ISOLATED_TEST_PASSWORD = secrets.token_urlsafe(24)


@override_settings(DEBUG=False, ALLOWED_HOSTS=["testserver"], WHITENOISE_USE_FINDERS=True)
class StaticAssetRuntimeTests(SimpleTestCase):
    def test_local_css_and_javascript_are_served_with_security_headers_when_debug_is_off(self):
        for path, expected_type in [
            ("/static/css/app.css", "text/css"),
            ("/static/js/app.js", "text/javascript"),
        ]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"].split(";")[0], expected_type)
                self.assertEqual(response["X-Content-Type-Options"], "nosniff")
                self.assertIn("default-src 'self'", response["Content-Security-Policy"])
                self.assertTrue(response.streaming)
                self.assertGreater(len(b"".join(response.streaming_content)), 100)


class BrowserFixtureLifecycleTests(TransactionTestCase):
    """Regression for fixtures created after the live-server test database flush."""

    def setUp(self):
        ensure_browser_fixtures()

    def test_owner_and_canonical_services_are_available_before_browser_login(self):
        owner = get_user_model().objects.get(username="browser-owner")
        self.assertTrue(owner.check_password(_BROWSER_TEST_PASSWORD))
        self.assertEqual(Service.objects.count(), 18)


class SQLiteFileConcurrencyTests(TransactionTestCase):
    """Exercise invoice numbering from independent processes on a file DB."""

    def test_concurrent_invoice_number_claims_are_unique_in_isolated_sqlite(self):
        from pathlib import Path

        manage_py = Path(__file__).resolve().parents[1] / "manage.py"
        with tempfile.TemporaryDirectory(prefix="ascend-sqlite-concurrency-") as directory:
            root = Path(directory)
            env = os.environ.copy()
            env["ASCEND_DB_PATH"] = str(root / "concurrency.sqlite3")
            env["ASCEND_DATA_DIR"] = str(root / "private-data")
            env["ASCEND_SECRET_KEY"] = "isolated-concurrency-test-only"
            migrated = subprocess.run(
                [sys.executable, str(manage_py), "migrate", "--noinput", "--verbosity", "0"],
                cwd=manage_py.parent, env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(migrated.returncode, 0, migrated.stderr)
            script = (
                "from django.db import transaction\n"
                "from workspace.services import _claim_invoice_number\n"
                "with transaction.atomic():\n"
                "    print(_claim_invoice_number())\n"
            )

            def claim_number(_index):
                result = subprocess.run(
                    [sys.executable, str(manage_py), "shell", "-c", script],
                    cwd=manage_py.parent, env=env, capture_output=True, text=True, timeout=45,
                )
                if result.returncode:
                    raise AssertionError(result.stderr)
                return result.stdout.strip().splitlines()[-1]

            with ThreadPoolExecutor(max_workers=6) as executor:
                numbers = list(executor.map(claim_number, range(12)))

            self.assertEqual(len(set(numbers)), 12)
            self.assertEqual(sorted(int(number.rsplit("-", 1)[1]) for number in numbers), list(range(1, 13)))
            isolated_db = sqlite3.connect(root / "concurrency.sqlite3")
            try:
                self.assertEqual(isolated_db.execute("SELECT next_number FROM workspace_invoicesequence WHERE id = 1").fetchone()[0], 13)
            finally:
                isolated_db.close()

    def test_concurrent_pdf_finalization_is_idempotent_and_allocates_revisions_safely(self):
        from pathlib import Path

        manage_py = Path(__file__).resolve().parents[1] / "manage.py"
        with tempfile.TemporaryDirectory(prefix="ascend-pdf-concurrency-") as directory:
            root = Path(directory)
            env = os.environ.copy()
            env["ASCEND_DB_PATH"] = str(root / "pdf-concurrency.sqlite3")
            env["ASCEND_DATA_DIR"] = str(root / "private-data")
            env["ASCEND_SECRET_KEY"] = "isolated-pdf-concurrency-test-only"
            migrated = subprocess.run(
                [sys.executable, str(manage_py), "migrate", "--noinput", "--verbosity", "0"],
                cwd=manage_py.parent, env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(migrated.returncode, 0, migrated.stderr)
            seed_script = (
                "from workspace.services import create_capture\n"
                "item, _ = create_capture({'title':'Synthetic PDF concurrency request','kind':'active_request',"
                "'requirement_summary':'Synthetic isolated test data','source_url':'https://pdf-concurrency.example.test/request',"
                "'source_text':'Synthetic test excerpt','company_name':'Synthetic PDF Test Client'})\n"
                "print(item.pk)\n"
            )
            seeded = subprocess.run(
                [sys.executable, str(manage_py), "shell", "-c", seed_script],
                cwd=manage_py.parent, env=env, capture_output=True, text=True, timeout=45,
            )
            self.assertEqual(seeded.returncode, 0, seeded.stderr)
            source_pk = int(seeded.stdout.strip().splitlines()[-1])
            worker_script_template = (
                "from workspace.models import Opportunity, FinalizedDocument\n"
                "from workspace.pdf_documents import finalize_document\n"
                "sections = __SECTIONS__\n"
                f"source = Opportunity.objects.get(pk={source_pk})\n"
                "record, created = finalize_document(FinalizedDocument.Type.QUESTIONNAIRE, source, questionnaire_sections=sections)\n"
                "print(json.dumps({'id':record.pk,'revision':record.revision,'created':created,'sha':record.pdf_sha256}))\n"
            )

            def finalize(sections):
                worker_script = "import json\n" + worker_script_template.replace("__SECTIONS__", repr(sections))
                result = subprocess.run(
                    [sys.executable, str(manage_py), "shell", "-c", worker_script],
                    cwd=manage_py.parent, env=env, capture_output=True, text=True, timeout=60,
                )
                if result.returncode:
                    raise AssertionError(result.stderr)
                return json.loads(result.stdout.strip().splitlines()[-1])

            with ThreadPoolExecutor(max_workers=4) as executor:
                identical = list(executor.map(lambda _i: finalize(["contact_business"]), range(4)))
            self.assertEqual(len({item["id"] for item in identical}), 1)
            self.assertEqual(sum(1 for item in identical if item["created"]), 1)
            self.assertEqual(len({item["sha"] for item in identical}), 1)

            with ThreadPoolExecutor(max_workers=2) as executor:
                distinct = list(executor.map(finalize, [["assistance_category"], ["challenge_outcome_users_stage"]]))
            self.assertEqual(sorted(item["revision"] for item in distinct), [2, 3])
            isolated_db = sqlite3.connect(root / "pdf-concurrency.sqlite3")
            try:
                self.assertEqual(isolated_db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(isolated_db.execute(
                    "SELECT COUNT(*), COUNT(DISTINCT revision) FROM workspace_finalizeddocument"
                ).fetchone(), (3, 3))
            finally:
                isolated_db.close()


@override_settings(ALLOWED_HOSTS=["testserver"])
class AscendP0Tests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="owner", password=_ISOLATED_TEST_PASSWORD)
        call_command("seed_services", verbosity=0)
        cls.template = OutreachTemplate.objects.get(name="Short evidence-led introduction")

    def setUp(self):
        self.client.login(username="owner", password=_ISOLATED_TEST_PASSWORD)

    def create_opportunity(self, **overrides):
        data = {
            "title": "Paid FastAPI integration request",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Need help from a contractor to build a paid FastAPI API integration.",
            "source_url": "https://source.example.test/request/123",
            "source_text": "We are looking for a contractor for a paid FastAPI integration.",
            "company_name": "Example Labs",
        }
        data.update(overrides)
        return create_capture(data)[0]

    def test_seed_is_idempotent_and_has_18_canonical_ids(self):
        call_command("seed_services", verbosity=0)
        call_command("seed_services", verbosity=0)
        self.assertEqual(Service.objects.count(), 18)
        self.assertEqual(set(Service.objects.values_list("code", flat=True)), {
            "W01", "W02", "W03", "S01", "S02", "S03", "A01", "A02", "A03",
            "I01", "I02", "I03", "F01", "F02", "F03", "D01", "D02", "D03",
        })

    def test_capture_preserves_evidence_and_duplicate_url_is_not_merged_or_duplicated(self):
        first = self.create_opportunity()
        second, created = create_capture({
            "title": "Renamed capture from same source",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Changed summary that still requires owner review.",
            "source_url": "https://source.example.test/request/123?utm_source=mail#top",
            "source_text": "A conflicting updated excerpt stays with the original record only after review.",
        })
        self.assertFalse(created)
        self.assertEqual(second.pk, first.pk)
        self.assertEqual(Evidence.objects.filter(opportunity=first).count(), 1)
        evidence = first.evidence.get()
        self.assertEqual(evidence.source_url, "https://source.example.test/request/123")
        self.assertEqual(first.budget_min, None)
        self.assertEqual(first.currency, "")

    def test_keyword_matches_are_explainable_and_unknown_need_has_no_match(self):
        fastapi = match_services("Need contractor with FastAPI API integration")
        self.assertTrue(fastapi)
        self.assertEqual(fastapi[0]["service"].code, "S02")
        self.assertIn("fastapi", fastapi[0]["matched_terms"])
        chatbot = match_services("Need an AI chatbot for customer support")
        self.assertIn("A01", [item["service"].code for item in chatbot])
        self.assertEqual(match_services("Not sure what kind of help is needed"), [])

    def test_buying_signal_separates_request_self_promotion_and_employment(self):
        request = self.create_opportunity()
        result = buying_signal(request)
        self.assertTrue(result["explicit_buying_signal"])
        self.assertEqual(result["budget"], "unknown")
        self.assertEqual(result["authority"], "unknown")
        self.assertEqual(result["timeline"], "unknown")
        seller = self.create_opportunity(
            title="Freelancer available",
            requirement_summary="I am seeking work as a freelance developer.",
            source_url="https://source.example.test/seller/1",
            source_text="I am available for work and open to work.",
        )
        self.assertTrue(buying_signal(seller)["seeking_work"])
        job = self.create_opportunity(
            title="Permanent full-time developer position",
            requirement_summary="Looking for a salaried full-time employee.",
            source_url="https://source.example.test/job/1",
            source_text="Permanent role with salary and employment benefits.",
        )
        self.assertTrue(buying_signal(job)["employment"])

    def test_stage_guards_require_review_reason_and_written_agreement(self):
        opportunity = self.create_opportunity()
        transition_opportunity(opportunity, Opportunity.Stage.CONTACT_READY)
        with self.assertRaisesMessage(Exception, "written agreement"):
            transition_opportunity(opportunity, Opportunity.Stage.WON)
        won, changed = transition_opportunity(
            opportunity,
            Opportunity.Stage.WON,
            agreement_reference="Owner verified signed scope REF-01",
        )
        self.assertTrue(changed)
        self.assertEqual(won.stage, Opportunity.Stage.WON)
        self.assertIn("REF-01", won.evidence.order_by("-id").first().source_text)

    def test_contact_ready_blocks_unqualified_signal_and_suppression(self):
        seller = self.create_opportunity(
            title="Freelancer looking for work",
            requirement_summary="Seeking work as a Django developer.",
            source_url="https://source.example.test/self/1",
            source_text="Open to work and seeking work.",
        )
        with self.assertRaisesMessage(Exception, "outside the paid freelance"):
            transition_opportunity(seller, Opportunity.Stage.CONTACT_READY)
        opportunity = self.create_opportunity()
        contact = Contact.objects.create(company=opportunity.company, name="Test Contact", business_contact_method="business@example.test", is_suppressed=True)
        opportunity.contact = contact
        opportunity.save(update_fields=["contact"])
        with self.assertRaisesMessage(Exception, "suppressed"):
            transition_opportunity(opportunity, Opportunity.Stage.CONTACT_READY)

    def test_manual_send_is_explicit_idempotent_and_creates_followup(self):
        opportunity = self.create_opportunity()
        transition_opportunity(opportunity, Opportunity.Stage.CONTACT_READY)
        draft = OutreachDraft.objects.create(opportunity=opportunity, template=self.template, body="Hello. This is a draft.")
        with self.assertRaisesMessage(Exception, "Confirm you have checked"):
            mark_draft_sent(draft, channel="published business email", confirmed=False)
        saved, task, sent = mark_draft_sent(draft, channel="marketplace inbox", confirmed=True, followup_business_days=3)
        self.assertTrue(sent)
        self.assertEqual(saved.status, OutreachDraft.Status.SENT)
        self.assertEqual(opportunity.__class__.objects.get(pk=opportunity.pk).stage, Opportunity.Stage.CONTACTED)
        again, second_task, sent_again = mark_draft_sent(draft, channel="marketplace inbox", confirmed=True)
        self.assertFalse(sent_again)
        self.assertIsNone(second_task)
        self.assertEqual(FollowUpTask.objects.filter(draft=draft).count(), 1)
        self.assertEqual(Activity.objects.filter(opportunity=opportunity, kind=Activity.Kind.SENT).count(), 1)
        self.assertIsNotNone(task)

    def test_business_day_due_date_skips_weekend(self):
        self.assertEqual(business_days_after(date(2026, 12, 4), 1), date(2026, 12, 7))
        self.assertEqual(business_days_after(date(2026, 12, 4), 3), date(2026, 12, 9))

    def test_reply_stops_followup_and_never_marks_won(self):
        opportunity = self.create_opportunity()
        transition_opportunity(opportunity, Opportunity.Stage.CONTACT_READY)
        draft = OutreachDraft.objects.create(opportunity=opportunity, template=self.template, body="An editable draft")
        _, task, _ = mark_draft_sent(draft, channel="marketplace inbox", confirmed=True)
        record_reply(opportunity, summary="They asked for a short discovery conversation.")
        task.refresh_from_db()
        opportunity.refresh_from_db()
        self.assertEqual(task.status, FollowUpTask.Status.STOPPED)
        self.assertEqual(opportunity.stage, Opportunity.Stage.REPLIED)
        self.assertNotEqual(opportunity.stage, Opportunity.Stage.WON)

    def test_only_approved_claims_are_selectable(self):
        approved = CapabilityClaim.objects.create(text="Owner-verified software engineering statement.", status=CapabilityClaim.Status.APPROVED, review_note="Personally verified.")
        draft = CapabilityClaim.objects.create(text="Unverified statement.", status=CapabilityClaim.Status.DRAFT)
        form = OutreachDraftForm()
        self.assertEqual(list(form.fields["claims"].queryset), [approved])
        valid = OutreachDraftForm(data={"template": self.template.pk, "body": "A draft", "claims": [str(approved.pk)]})
        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertEqual(list(valid.cleaned_data["claims"]), [approved])
        self.assertEqual(draft.status, CapabilityClaim.Status.DRAFT)

    def test_csv_preview_reports_valid_duplicate_and_malformed_rows(self):
        content = (
            "title,source_url,source_text,opportunity_type\n"
            "First,https://example.test/1,Need a developer,active_request\n"
            "Duplicate,https://example.test/1,Need a developer again,active_request\n"
            "Bad URL,http://example.test:bad,Need help,active_request\n"
            "Missing source,,,unclassified\n"
            "Too many,https://example.test/2,Need a developer,active_request,extra-value\n"
        ).encode("utf-8")
        uploaded = SimpleUploadedFile("synthetic.csv", content, content_type="text/csv")
        summary = preview_csv(uploaded)
        self.assertEqual(summary["total"], 5)
        self.assertEqual(summary["valid"], 1)
        self.assertEqual(summary["duplicates"], 1)
        self.assertEqual(summary["errors"], 3)

    def test_csv_view_requires_preview_then_imports_only_ready_rows(self):
        content = b"title,source_url,source_text,opportunity_type\nSynthetic request,https://example.test/csv,Need a FastAPI contractor,active_request\n"
        response = self.client.post("/discover/import/", {"file": SimpleUploadedFile("capture.csv", content, content_type="text/csv")})
        self.assertEqual(response.status_code, 200)
        staged = self.client.session["ascend_csv_preview"]
        self.assertContains(response, "Import 1 ready row(s)")
        result = self.client.post("/discover/import/confirm/", {"token": staged["token"]})
        self.assertEqual(result.status_code, 302)
        self.assertTrue(Opportunity.objects.filter(title="Synthetic request").exists())

    def test_pipeline_paginates_large_owner_dataset(self):
        Opportunity.objects.bulk_create([
            Opportunity(title=f"Synthetic capacity record {i:04d}", kind=Opportunity.Kind.UNCLASSIFIED, requirement_summary="Synthetic test-only record without a real business or client.")
            for i in range(101)
        ])
        page_one = self.client.get("/opportunities/?view=list")
        self.assertEqual(page_one.status_code, 200)
        self.assertEqual(len(page_one.context["opportunities"]), 50)
        self.assertEqual(page_one.context["total_count"], 101)
        self.assertContains(page_one, "Page 1 of 3")
        page_three = self.client.get("/opportunities/?view=list&page=3")
        self.assertEqual(len(page_three.context["opportunities"]), 1)

    def test_csv_export_escapes_spreadsheet_formulas(self):
        self.create_opportunity(title="=SUM(1,1)")
        response = self.client.get("/settings/export/?format=csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("'=SUM(1,1)".encode(), response.content)

    def test_full_acquisition_workflow_runs_through_manual_reply(self):
        response = self.client.post("/discover/capture/", {
            "title": "Paid FastAPI contract request",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "A business is looking for a contractor to deliver a paid FastAPI integration.",
            "source_label": "Manual research",
            "source_url": "https://source.example.test/vertical/1",
            "source_text": "Looking for a freelance contractor to build a paid FastAPI integration.",
            "company_name": "Vertical Test Company",
            "currency": "",
        })
        self.assertEqual(response.status_code, 302)
        opportunity = Opportunity.objects.get(title="Paid FastAPI contract request")
        self.assertEqual(opportunity.stage, Opportunity.Stage.INBOX)
        self.assertEqual(opportunity.evidence.count(), 1)

        response = self.client.post(f"/opportunities/{opportunity.pk}/stage/", {"stage": Opportunity.Stage.QUALIFIED})
        self.assertEqual(response.status_code, 302)
        response = self.client.post(f"/opportunities/{opportunity.pk}/stage/", {"stage": Opportunity.Stage.CONTACT_READY})
        self.assertEqual(response.status_code, 302)
        opportunity.refresh_from_db()
        self.assertEqual(opportunity.stage, Opportunity.Stage.CONTACT_READY)

        response = self.client.post(f"/opportunities/{opportunity.pk}/drafts/new/", {
            "template": self.template.pk,
            "subject": "Question about your API request",
            "body": "Hello, I saw your request for a FastAPI integration. Would a short discussion help?\nRegards, [your name]",
        })
        self.assertEqual(response.status_code, 302)
        draft = OutreachDraft.objects.get(opportunity=opportunity)
        self.assertEqual(draft.status, OutreachDraft.Status.DRAFT)

        detail = self.client.get(f"/opportunities/{opportunity.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Saving or copying it does not send a message", html=False)

        response = self.client.post(f"/drafts/{draft.pk}/sent/", {
            "channel": "Marketplace inbox",
            "note": "Owner manually sent after review",
            "followup_business_days": "3",
            "confirmed": "1",
        })
        self.assertEqual(response.status_code, 302)
        opportunity.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(opportunity.stage, Opportunity.Stage.CONTACTED)
        self.assertEqual(draft.status, OutreachDraft.Status.SENT)
        task = FollowUpTask.objects.get(draft=draft)
        self.assertEqual(task.status, FollowUpTask.Status.OPEN)

        response = self.client.post(f"/opportunities/{opportunity.pk}/reply/", {"summary": "Prospect asked about a discovery call."})
        self.assertEqual(response.status_code, 302)
        opportunity.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(opportunity.stage, Opportunity.Stage.REPLIED)
        self.assertEqual(task.status, FollowUpTask.Status.STOPPED)
        self.assertFalse(Activity.objects.filter(opportunity=opportunity, kind=Activity.Kind.SENT, details__icontains="automated").exists())

    def test_contact_opt_out_stops_linked_tasks_and_blocks_future_drafts(self):
        opportunity = self.create_opportunity(
            contact_name="Synthetic Contact",
            business_contact_method="hello@example.test",
            contact_evidence="Business contact page on company site",
        )
        contact = opportunity.contact
        transition_opportunity(opportunity, Opportunity.Stage.CONTACT_READY)
        draft = OutreachDraft.objects.create(opportunity=opportunity, body="An unsent draft")
        mark_draft_sent(draft, channel="published business email", confirmed=True)
        task = FollowUpTask.objects.get(draft=draft)
        response = self.client.post(f"/contacts/{contact.pk}/suppress/", {"reason": "Prospect opted out in a real reply"})
        self.assertEqual(response.status_code, 302)
        contact.refresh_from_db()
        task.refresh_from_db()
        self.assertTrue(contact.is_suppressed)
        self.assertEqual(task.status, FollowUpTask.Status.STOPPED)
        response = self.client.get(f"/opportunities/{opportunity.pk}/drafts/new/")
        self.assertEqual(response.status_code, 302)

    def test_local_pages_are_authenticated_and_render_empty_states(self):
        self.client.logout()
        self.assertEqual(self.client.get("/").status_code, 302)
        self.client.login(username="owner", password=_ISOLATED_TEST_PASSWORD)
        for url in ["/", "/discover/", "/opportunities/", "/clients/", "/knowledge/", "/knowledge/claims/", "/settings/", "/finance/"]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)

    def test_capture_form_rejects_unsafe_source_scheme_and_capture_is_escaped(self):
        form = CaptureForm(data={
            "title": "A test",
            "kind": Opportunity.Kind.UNCLASSIFIED,
            "requirement_summary": "Some research notes",
            "source_url": "javascript:alert(1)",
            "source_text": "Observed manually",
        })
        self.assertFalse(form.is_valid())
        opportunity = self.create_opportunity(title="<script>alert(1)</script>", source_url="https://source.example.test/xss", source_text="Manual source text")
        response = self.client.get(f"/opportunities/{opportunity.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;", html=False)
        self.assertNotContains(response, "<script>alert(1)</script>", html=False)

    def test_profile_data_export_redacts_contact_fields_by_default(self):
        opportunity = self.create_opportunity(contact_name="A Synthetic Contact", business_contact_method="person@example.test")
        response = self.client.get("/settings/export/?format=json")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "person@example.test")
        with_contacts = self.client.get("/settings/export/?format=json&include_contacts=1")
        self.assertContains(with_contacts, "person@example.test")

    def test_search_url_encodes_query_and_uses_fixed_google_domain(self):
        from .models import SearchPack
        pack = SearchPack.objects.create(name="Encoding test", query='"FastAPI" & Django', geography="India / remote", negative_terms="salary,internship", freshness_days=14)
        url = search_url(pack)
        self.assertTrue(url.startswith("https://www.google.com/search?"))
        self.assertIn("%22FastAPI%22", url)
        self.assertNotIn("\n", url)
        self.assertIn("after%3A", url)

    def test_search_url_customizes_owner_selected_services_region_and_exclusions(self):
        from .models import SearchPack
        backend = Service.objects.get(code="S02")
        pack = SearchPack.objects.create(
            name="Synthetic service customization test",
            query='"independent contractor" "API integration"',
            geography="India and remote",
            negative_terms="permanent role, internship",
            freshness_days=None,
        )
        pack.services.add(backend)
        url = search_url(pack)
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(url).query)["q"][0]
        self.assertTrue(url.startswith("https://www.google.com/search?"))
        self.assertIn("India and remote", query)
        self.assertIn('"Python"', query)
        self.assertIn('"REST API"', query)
        self.assertIn("-permanent role", query)
        self.assertIn("-internship", query)
        self.assertIn("independent contractor", query)

    def test_service_edits_preserve_previous_version(self):
        service = Service.objects.get(code="S02")
        old_name = service.name
        response = self.client.post(f"/knowledge/services/{service.code}/edit/", {
            "name": "Backend development & API engineering (owner edit)",
            "category": service.category,
            "capabilities": service.capabilities,
            "client_value": service.client_value,
            "deliverables": service.deliverables,
            "exclusions": service.exclusions,
            "assumptions": service.assumptions,
            "discovery_questions": service.discovery_questions,
            "search_terms": service.search_terms,
            "currency": "",
            "active": "on",
        })
        self.assertEqual(response.status_code, 302)
        service.refresh_from_db()
        self.assertEqual(service.version, 2)
        self.assertEqual(ServiceVersion.objects.get(service=service, version=1).snapshot["name"], old_name)

    def quote_post_data(self, **overrides):
        data = {
            "engagement_model": "fixed", "client_objective": "Implement the stated integration",
            "observed_problem": "The client needs a documented API integration.",
            "approach": "Build, test, document and deploy the agreed integration.",
            "deliverables": "Working integration and deployment notes",
            "acceptance_criteria": "Client confirms successful test response",
            "timeline": "Owner and client to confirm schedule", "assumptions": "Credentials provided by client",
            "exclusions": "External service fees excluded", "maintenance_terms": "Support quoted separately",
            "currency": "INR", "billable_units": "10", "unit_label": "hours", "hours_per_unit": "1",
            "preparation_hours": "2", "target_rate": "1000", "estimate_range_note": "",
            "quote_amount_min": "", "quote_amount_max": "", "contingency_percent": "10",
            "discount_amount": "500", "client_costs": "2000", "client_costs_note": "Client-funded license",
            "tax_amount": "1800", "tax_basis_note": "Owner supplied amount", "estimated_fees": "300",
            "fee_basis_note": "Owner estimate", "estimated_direct_costs": "100", "floor_amount": "8000",
            "floor_override_reason": "", "included_hours": "", "excess_hourly_rate": "",
            "training_sessions": "", "training_session_hours": "", "payment_schedule": "50% advance",
            "validity_until": "2027-01-15", "services": [],
        }
        data.update(overrides)
        return data

    def test_quote_calculator_keeps_client_costs_out_of_net_and_unknown_as_range(self):
        form = QuoteVersionForm(data=self.quote_post_data())
        self.assertTrue(form.is_valid(), form.errors)
        opportunity = self.create_opportunity()
        quote, version = create_quote_version(opportunity, form)
        self.assertEqual(version.labour_value, 10000)
        self.assertEqual(version.contingency_value, 1000)
        self.assertEqual(version.subtotal, 10500)
        self.assertEqual(version.quoted_total, 14300)
        self.assertEqual(version.projected_net, 10100)
        from decimal import Decimal
        self.assertEqual(version.effective_hourly_rate, Decimal("841.67"))
        version.preparation_hours = None
        self.assertIsNone(version.effective_hourly_rate)
        response = self.client.get(f"/quotes/{quote.pk}/versions/{version.pk}/")
        self.assertEqual(response.status_code, 200)
        preview = response.content.decode().split('<article class="panel client-document">', 1)[1].split("</article>", 1)[0]
        self.assertIn("14300.00", preview)
        self.assertNotIn("8000.00", preview)
        self.assertNotIn("10100.00", preview)
        from .pdf_documents import finalize_document
        proposal_pdf, _created = finalize_document(FinalizedDocument.Type.PROPOSAL, version)
        mark_quote_version_sent(version, document=proposal_pdf, sent_reference="test owner action", confirmed=True)
        version.refresh_from_db()
        self.assertEqual(version.status, QuoteVersion.Status.SENT)

        range_form = QuoteVersionForm(data=self.quote_post_data(
            billable_units="", target_rate="", discount_amount="0", client_costs="0", client_costs_note="",
            tax_amount="0", tax_basis_note="", estimated_fees="0", fee_basis_note="", estimated_direct_costs="0",
            floor_amount="", estimate_range_note="Discovery may expand the integration scope",
            quote_amount_min="12000", quote_amount_max="18000",
        ))
        self.assertTrue(range_form.is_valid(), range_form.errors)
        _, ranged = create_quote_version(opportunity, range_form, quote=quote)
        self.assertIsNone(ranged.subtotal)
        self.assertIsNone(ranged.effective_hourly_rate)
        self.assertEqual(ranged.quote_amount_max, 18000)
        version.refresh_from_db()
        self.assertEqual(version.status, QuoteVersion.Status.SUPERSEDED)

        other_opportunity = self.create_opportunity(title="Different synthetic business need", source_url="https://source.example.test/other")
        other_brief = DiscoveryBrief.objects.create(opportunity=other_opportunity, version=1, status=DiscoveryBrief.Status.APPROVED, client_wording="Different scope")
        wrong_scope_form = QuoteVersionForm(data=self.quote_post_data(brief=str(other_brief.pk)), opportunity=opportunity)
        self.assertFalse(wrong_scope_form.is_valid())

        day_form = QuoteVersionForm(data=self.quote_post_data(engagement_model="day", billable_units="2", unit_label="hours", hours_per_unit="8", target_rate="5000"))
        self.assertTrue(day_form.is_valid(), day_form.errors)
        self.assertEqual(day_form.cleaned_data["unit_label"], "day")
        training_form = QuoteVersionForm(data=self.quote_post_data(engagement_model="training", billable_units="", unit_label="hours", hours_per_unit="1", target_rate="5000", preparation_hours="4", training_sessions="2", training_session_hours="3"))
        self.assertTrue(training_form.is_valid(), training_form.errors)
        self.assertEqual(training_form.cleaned_data["billable_units"], Decimal("2"))
        self.assertEqual(training_form.cleaned_data["unit_label"], "session")
        retainer_form = QuoteVersionForm(data=self.quote_post_data(engagement_model="retainer", billable_units="", unit_label="hours", target_rate="15000", preparation_hours="2", included_hours="20", excess_hourly_rate="900"))
        self.assertTrue(retainer_form.is_valid(), retainer_form.errors)
        self.assertEqual(retainer_form.cleaned_data["unit_label"], "month")

    def test_p1_vertical_intake_quote_agreement_project_invoice_and_partial_payment(self):
        today = timezone.localdate()
        opportunity = self.create_opportunity()
        transition_opportunity(opportunity, Opportunity.Stage.QUALIFIED)
        transition_opportunity(opportunity, Opportunity.Stage.DISCOVERY)

        response = self.client.post(f"/opportunities/{opportunity.pk}/intake/", {
            "contact_business": "Client wording: integrate inventory with the order API.",
            "assistance_category": "API integration", "challenge_outcome_users_stage": "Reduce manual order entry.",
            "tools_features_integrations_examples": "Inventory and order API", "platforms_roles_admin": "Admin access by client",
            "ai_automation_triggers_data": "Order event trigger", "issue_impact_repro_changes": "Manual entry takes time",
            "timing_budget": "Timing not stated", "engagement_decision_constraints": "Credentials supplied by client",
            "meeting_preferences": "Not stated", "owner_interpretation": "Need to confirm API rate limits.",
        })
        self.assertEqual(response.status_code, 302)
        brief = opportunity.discovery_briefs.get()
        self.assertEqual(self.client.get(f"/opportunities/{opportunity.pk}/intake/").status_code, 200)
        self.assertIn("Client wording", brief.client_wording)
        self.assertIn("confirm API rate limits", brief.owner_interpretation)
        print_copy = self.client.get(f"/intake/{brief.pk}/client-copy/")
        self.assertEqual(print_copy.status_code, 200)
        self.assertContains(print_copy, "Client wording")
        self.assertNotContains(print_copy, "API rate limits")
        json_copy = self.client.get(f"/intake/{brief.pk}/client-copy/?format=json")
        self.assertEqual(json_copy.status_code, 200)
        self.assertNotContains(json_copy, "owner_interpretation")
        self.client.post(f"/intake/{brief.pk}/requirements/", {
            "requirement_id": "REQ-1", "description": "Orders sync to inventory", "priority": "must",
            "acceptance_criteria": "Test order appears once", "source_evidence": "Client intake",
            "test_method": "Owner and client test", "included_in_scope": "on",
        })
        response = self.client.post(f"/intake/{brief.pk}/status/", {"status": "approved", "approval_evidence": "Client confirmed by email on 2026-12-07"})
        self.assertEqual(response.status_code, 302)
        brief.refresh_from_db()
        self.assertEqual(brief.status, DiscoveryBrief.Status.APPROVED)
        self.assertEqual(brief.requirements.count(), 1)
        revised_intake = {
            "base_updated_at": brief.updated_at.isoformat(),
            "contact_business": "Client wording: integrate inventory with the order API.",
            "assistance_category": "API integration", "challenge_outcome_users_stage": "Reduce manual order entry.",
            "tools_features_integrations_examples": "Inventory and order API", "platforms_roles_admin": "Admin access by client",
            "ai_automation_triggers_data": "Order event trigger", "issue_impact_repro_changes": "Manual entry takes time",
            "timing_budget": "Timing not stated", "engagement_decision_constraints": "Credentials supplied by client",
            "meeting_preferences": "Not stated", "owner_interpretation": "Confirm the API's rate limit before development.",
        }
        self.client.post(f"/opportunities/{opportunity.pk}/intake/", revised_intake)
        revised_brief = opportunity.discovery_briefs.first()
        self.assertEqual(revised_brief.version, 2)
        self.assertEqual(revised_brief.status, DiscoveryBrief.Status.DRAFT)
        self.assertEqual(revised_brief.requirements.count(), 1)

        quote_data = self.quote_post_data(brief=str(brief.pk))
        response = self.client.post(f"/opportunities/{opportunity.pk}/quotes/new/", quote_data)
        self.assertEqual(response.status_code, 302)
        version = QuoteVersion.objects.get(quote__opportunity=opportunity)
        quote = version.quote
        preview = self.client.get(f"/quotes/{quote.pk}/versions/{version.pk}/")
        self.assertEqual(preview.status_code, 200)
        from .pdf_documents import finalize_document
        proposal_pdf, _ = finalize_document(FinalizedDocument.Type.PROPOSAL, version)
        response = self.client.post(f"/quote-versions/{version.pk}/sent/", {
            "document": proposal_pdf.pk, "sent_reference": "Owner sent proposal by email", "confirmed": "on",
        })
        self.assertEqual(response.status_code, 302)
        version.refresh_from_db()
        self.assertEqual(version.status, QuoteVersion.Status.SENT)
        self.assertEqual(self.client.get(f"/quote-versions/{version.pk}/agreement/").status_code, 200)

        response = self.client.post(f"/quote-versions/{version.pk}/agreement/", {
            "reference": "Signed scope ASC-001", "effective_date": (today - timedelta(days=10)).isoformat(),
            "approval_evidence": "Client signed scope by email", "payment_terms": "50% advance",
            "approved_scope": "Integration described in the approved brief.", "scope_amount": "10500",
            "currency": "INR", "negotiated_amount_reason": "", "accepted_document": str(proposal_pdf.pk),
        })
        self.assertEqual(response.status_code, 302)
        agreement = Agreement.objects.get(quote_version=version)
        project = Project.objects.get(agreement=agreement)
        self.assertEqual(self.client.get(f"/projects/{project.pk}/").status_code, 200)
        opportunity.refresh_from_db()
        self.assertEqual(opportunity.stage, Opportunity.Stage.WON)
        self.assertEqual(agreement.scope_amount, 10500)

        response = self.client.post(f"/projects/{project.pk}/milestones/", {
            "position": "1", "title": "Integration delivery", "deliverable": "Tested integration",
            "amount": "10500", "due_date": "2027-01-15", "acceptance_criteria": "Client confirms test order",
            "dependencies": "Client API credentials",
        })
        self.assertEqual(response.status_code, 302)
        milestone = Milestone.objects.get(project=project)
        response = self.client.post(f"/projects/{project.pk}/start/", {"starts_on": "2026-12-07", "due_date": "2027-01-15", "readiness_override_reason": ""})
        self.assertEqual(response.status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.NOT_STARTED)
        response = self.client.post(f"/projects/{project.pk}/start/", {"starts_on": "2026-12-07", "due_date": "2027-01-15", "readiness_override_reason": "Client agreed to start before advance cleared"})
        self.assertEqual(response.status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.ACTIVE)
        response = self.client.post(f"/projects/{project.pk}/worklogs/", {
            "milestone": str(milestone.pk), "worked_on": today.isoformat(), "description": "Synthetic fixed-scope delivery work",
            "hours": "2", "billable": "on", "approved": "on", "approval_evidence": "Synthetic client approval",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(project.work_logs.count(), 1)
        response = self.client.post(f"/milestones/{milestone.pk}/acceptance/", {
            "result": "accepted", "evidence": "Synthetic client confirmed the integration acceptance test.",
        })
        self.assertEqual(response.status_code, 302)

        response = self.client.post(f"/projects/{project.pk}/invoices/new/", {
            "milestone": str(milestone.pk), "client_name_snapshot": "Example Labs", "client_address_snapshot": "",
            "currency": "INR", "tax_amount": "0", "tax_basis_note": "", "issue_date": (today - timedelta(days=10)).isoformat(),
            "due_date": (today - timedelta(days=1)).isoformat(), "line_description": "Integration milestone 1",
            "quantity": "1", "unit_amount": "4000",
        })
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(project=project)
        self.assertEqual(invoice.total, 4000)
        self.assertEqual(self.client.get(f"/invoices/{invoice.pk}/").status_code, 200)
        from .models import OwnerProfile
        OwnerProfile.objects.create(user=get_user_model().objects.get(username="owner"), legal_name="Owner Legal Name", payment_instructions="Bank transfer details supplied by owner")
        response = self.client.post(f"/invoices/{invoice.pk}/issue/", {})
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)
        from .pdf_documents import finalize_document
        invoice_pdf, _ = finalize_document(
            FinalizedDocument.Type.INVOICE, invoice,
            OwnerProfile.objects.get(user=get_user_model().objects.get(username="owner")),
        )
        response = self.client.post(f"/invoices/{invoice.pk}/issue/", {
            "document": invoice_pdf.pk, "evidence": "Owner issued finalized invoice by email",
            "external_reference": "EMAIL-INV-001",
        })
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.ISSUED)
        self.assertTrue(invoice.is_overdue)

        response = self.client.post("/finance/payments/", {
            "received_on": today.isoformat(), "amount": "1500", "currency": "INR", "reference": "BANK-RECEIPT-001",
            "method": "bank transfer", "fees": "0", "note": "Partial advance", "invoice": str(invoice.pk),
            "allocated_amount": "1500",
        })
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.collected_amount, 1500)
        self.assertEqual(invoice.balance_due, 2500)
        self.assertEqual(Payment.objects.get(reference="BANK-RECEIPT-001").amount, 1500)
        self.assertEqual(Agreement.objects.get(pk=agreement.pk).scope_amount, 10500)
        finance_response = self.client.get("/finance/")
        self.assertEqual(finance_response.status_code, 200)
        self.assertContains(finance_response, "1500.00")
        self.assertContains(finance_response, "Overdue")
        self.client.post("/finance/expenses/", {
            "spent_on": today.isoformat(), "description": "Synthetic project expense", "category": "Test",
            "amount": "200", "currency": "INR", "project": str(project.pk), "receipt_reference": "TEST-EXP-1",
        })
        self.assertContains(self.client.get("/finance/"), "200.00")

        allocation = invoice.allocations.get()
        record_payment_reversal(allocation, amount=500, reason="Partial refund agreed", reference="REFUND-001")
        invoice.refresh_from_db()
        self.assertEqual(invoice.collected_amount, 1000)
        self.assertEqual(invoice.balance_due, 3000)
        response = self.client.post(f"/invoices/{invoice.pk}/credit-note/", {
            "reference": "CREDIT-001", "amount": "100", "reason": "Agreed service credit",
            "issued_on": today.isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        credit_note = CreditNote.objects.get(reference="CREDIT-001")
        invoice.refresh_from_db()
        self.assertEqual(credit_note.status, CreditNote.Status.DRAFT)
        self.assertEqual(invoice.balance_due, 3000)
        credit_pdf, _ = finalize_document(FinalizedDocument.Type.CREDIT_NOTE, credit_note)
        response = self.client.post(f"/credit-notes/{credit_note.pk}/issue/", {
            "document": credit_pdf.pk, "evidence": "Owner issued credit note by email",
            "external_reference": "EMAIL-CREDIT-001",
        })
        self.assertEqual(response.status_code, 302)
        credit_note.refresh_from_db()
        self.assertEqual(credit_note.status, CreditNote.Status.ISSUED)
        invoice.refresh_from_db()
        self.assertEqual(invoice.balance_due, 2900)
        overpayment = Payment.objects.create(received_on=date(2026, 12, 11), amount=5000, currency="INR", reference="BANK-RECEIPT-OVER")
        with self.assertRaisesMessage(Exception, "exceeds the invoice balance"):
            allocate_payment(overpayment, invoice, 4000)
        response = self.client.post(f"/projects/{project.pk}/complete/", {
            "handover_summary": "Owner delivered the tested integration and client operating notes.",
            "postmortem": "Record the API rate limit before future estimates.",
        })
        self.assertEqual(response.status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.COMPLETED)
        response = self.client.post(f"/projects/{project.pk}/archive/", {"archive_reason": "Delivery handover completed", "confirmed": "on"})
        self.assertEqual(response.status_code, 302)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.ARCHIVED)
        self.assertContains(self.client.get(f"/projects/{project.pk}/"), "Postmortem")

    def test_retainer_renewal_dates_are_manual_and_visible_as_finance_reminders(self):
        opportunity = self.create_opportunity()
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(
            quote=quote, version=1, engagement_model=QuoteVersion.Engagement.RETAINER,
            currency="INR", billable_units=1, unit_label="month", target_rate=15000,
            preparation_hours=2, included_hours=20, excess_hourly_rate=900,
        )
        agreement = Agreement.objects.create(
            quote_version=version, reference="Retainer agreement test", effective_date=timezone.localdate(),
            approved_scope="Synthetic monthly support", approval_evidence="Synthetic test approval",
            currency="INR", scope_amount=15000,
        )
        project, _ = create_project_for_agreement(agreement)
        self.assertContains(self.client.get(f"/projects/{project.pk}/"), "Retainer billing schedule")

        today = timezone.localdate()
        response = self.client.post(f"/projects/{project.pk}/retainer/", {
            "amount": "15000", "currency": "INR", "cadence": "monthly", "included_hours": "20",
            "excess_hourly_rate": "900", "next_billing_date": today.isoformat(),
            "renewal_date": (today + timedelta(days=30)).isoformat(), "active": "on",
        })
        self.assertEqual(response.status_code, 302)
        tracking = RecurringEngagement.objects.get(agreement=agreement)
        self.assertEqual(tracking.amount, Decimal("15000.00"))
        self.assertEqual(tracking.next_billing_date, today)
        self.assertContains(self.client.get("/finance/"), "Review billing")
        self.assertContains(self.client.get("/finance/"), opportunity.title)

        response = self.client.post(f"/projects/{project.pk}/retainer/", {
            "amount": "15000", "currency": "USD", "cadence": "monthly", "included_hours": "20",
            "excess_hourly_rate": "900", "next_billing_date": today.isoformat(), "active": "on",
        })
        self.assertEqual(response.status_code, 302)
        tracking.refresh_from_db()
        self.assertEqual(tracking.currency, "INR")

    def test_change_request_requires_manual_send_and_evidenced_client_decision(self):
        opportunity = self.create_opportunity()
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(quote=quote, version=1, currency="INR", billable_units=1, target_rate=1000, preparation_hours=0)
        agreement = Agreement.objects.create(
            quote_version=version, reference="Change agreement test", effective_date=timezone.localdate(),
            approved_scope="Synthetic base scope", approval_evidence="Synthetic test approval",
            currency="INR", scope_amount=1000,
        )
        project, _ = create_project_for_agreement(agreement)
        Milestone.objects.create(project=project, position=1, title="Base scope", amount=1000)
        start_project(project, override_reason="No advance payment is stated for this test agreement")

        response = self.client.post(f"/projects/{project.pk}/change-requests/", {
            "title": "Additional report export", "description": "Add CSV export to the agreed reporting page.",
            "schedule_impact": "One additional day", "price_impact": "2000",
        })
        self.assertEqual(response.status_code, 302)
        item = ChangeRequest.objects.get(project=project)
        self.assertEqual(item.status, ChangeRequest.Status.DRAFT)
        self.client.post(f"/change-requests/{item.pk}/decision/", {"status": "approved", "approval_evidence": "Client email"})
        item.refresh_from_db()
        self.assertEqual(item.status, ChangeRequest.Status.DRAFT)
        from .pdf_documents import finalize_document
        proposed_pdf, _ = finalize_document(FinalizedDocument.Type.SCOPE_AMENDMENT, item)

        self.client.post(f"/change-requests/{item.pk}/send/", {"document": proposed_pdf.pk, "sent_reference": "Email sent 07 Dec 2026"})
        item.refresh_from_db()
        self.assertEqual(item.status, ChangeRequest.Status.DRAFT)
        self.client.post(f"/change-requests/{item.pk}/send/", {
            "document": proposed_pdf.pk, "sent_reference": "Email sent 07 Dec 2026", "confirmed": "on",
        })
        item.refresh_from_db()
        self.assertEqual(item.status, ChangeRequest.Status.SENT)
        self.assertEqual(item.sent_reference, "Email sent 07 Dec 2026")

        self.client.post(f"/change-requests/{item.pk}/decision/", {
            "status": "approved", "approval_evidence": "Client approved by email on 07 Dec 2026",
            "accepted_document": proposed_pdf.pk,
        })
        item.refresh_from_db()
        agreement.refresh_from_db()
        self.assertEqual(item.status, ChangeRequest.Status.APPROVED)
        self.assertEqual(item.approval_evidence, "Client approved by email on 07 Dec 2026")
        self.assertEqual(agreement.scope_amount, Decimal("1000.00"))
        self.assertContains(self.client.get(f"/projects/{project.pk}/"), "Update the written agreement")

    def test_hourly_invoice_uses_approved_worklogs_and_void_releases_hours(self):
        opportunity = self.create_opportunity()
        brief = DiscoveryBrief.objects.create(opportunity=opportunity, version=1, status=DiscoveryBrief.Status.APPROVED, client_wording="Approved hourly integration work")
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(
            quote=quote, version=1, brief=brief, engagement_model=QuoteVersion.Engagement.HOURLY,
            currency="INR", billable_units=10, unit_label="hours", target_rate=1000,
            preparation_hours=0, payment_schedule="Invoice approved hours monthly",
        )
        agreement = Agreement.objects.create(
            quote_version=version, reference="Hourly agreement test", effective_date=timezone.localdate(),
            approved_scope="Hourly FastAPI integration support", payment_terms="Monthly invoicing",
            approval_evidence="Synthetic test approval", currency="INR", scope_amount=10000,
        )
        project, _ = create_project_for_agreement(agreement)
        start_project(project, override_reason="No advance payment is stated for this test agreement")
        work_log = WorkLog.objects.create(
            project=project, worked_on=timezone.localdate(), description="Approved integration work",
            hours=4, billable=True, approved=True, approval_evidence="Synthetic owner approval",
        )
        invoice_input = {
            "client_name_snapshot": "Example Labs", "client_address_snapshot": "", "currency": "INR",
            "tax_amount": "0", "tax_basis_note": "", "issue_date": timezone.localdate().isoformat(),
            "due_date": (timezone.localdate() + timedelta(days=14)).isoformat(),
            "line_description": "Approved hourly work", "quantity": "4", "unit_amount": "1000",
            "work_logs": [str(work_log.pk)],
        }
        form = InvoiceDraftForm(data=invoice_input, project=project)
        self.assertTrue(form.is_valid(), form.errors)
        overage_form = InvoiceDraftForm(data={**invoice_input, "quantity": "5"}, project=project)
        self.assertTrue(overage_form.is_valid(), overage_form.errors)
        with self.assertRaisesMessage(Exception, "Invoice hours exceed"):
            create_invoice(project, overage_form)
        invoice = create_invoice(project, form)
        self.assertEqual(invoice.subtotal, 4000)
        allocation = WorkLogInvoiceAllocation.objects.get(invoice_line__invoice=invoice)
        self.assertEqual(allocation.hours, 4)

        void_invoice(invoice, reason="Correcting draft grouping", confirmed=True)
        replacement_form = InvoiceDraftForm(data=invoice_input, project=project)
        self.assertTrue(replacement_form.is_valid(), replacement_form.errors)
        replacement = create_invoice(project, replacement_form)
        self.assertEqual(replacement.status, Invoice.Status.DRAFT)
        active_hours = sum((item.hours for item in WorkLogInvoiceAllocation.objects.filter(work_log=work_log).exclude(invoice_line__invoice__status=Invoice.Status.VOID)), Decimal("0.00"))
        self.assertEqual(active_hours, 4)

    def test_one_actual_receipt_can_be_split_across_multiple_issued_invoices(self):
        opportunity = self.create_opportunity()
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(quote=quote, version=1, currency="INR", billable_units=1, target_rate=1000, preparation_hours=0)
        agreement = Agreement.objects.create(
            quote_version=version, reference="Split receipt fixture", effective_date=timezone.localdate(),
            approved_scope="Synthetic fixed scope", approval_evidence="Synthetic test approval",
            currency="INR", scope_amount=1000,
        )
        project, _ = create_project_for_agreement(agreement)
        first = Invoice.objects.create(invoice_number="SPLIT-TEST-01", project=project, client_name_snapshot="Example Labs", currency="INR", subtotal=500, tax_amount=0, total=500, status=Invoice.Status.ISSUED)
        second = Invoice.objects.create(invoice_number="SPLIT-TEST-02", project=project, client_name_snapshot="Example Labs", currency="INR", subtotal=500, tax_amount=0, total=500, status=Invoice.Status.ISSUED)
        payment = Payment.objects.create(received_on=timezone.localdate(), amount=1000, currency="INR", reference="SPLIT-RECEIPT-001")
        response = self.client.post(f"/finance/payments/{payment.pk}/allocate/", {"invoice": str(first.pk), "amount": "500"})
        self.assertEqual(response.status_code, 302)
        response = self.client.post(f"/finance/payments/{payment.pk}/allocate/", {"invoice": str(second.pk), "amount": "500"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(PaymentAllocation.objects.filter(payment=payment).count(), 2)
        payment.refresh_from_db()
        self.assertEqual(payment.unallocated_amount, 0)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.balance_due, 0)
        self.assertEqual(second.balance_due, 0)


class BackupArchiveTests(TransactionTestCase):
    def test_backup_archive_contains_integrity_checked_sqlite_and_manifest(self):
        from django.test import override_settings
        from .backup import build_backup
        call_command("seed_services", verbosity=0)
        with tempfile.TemporaryDirectory() as temp_dir:
            with override_settings(DATA_DIR=Path(temp_dir)):
                archive_path = build_backup()
            with zipfile.ZipFile(archive_path) as archive:
                self.assertIsNone(archive.testzip())
                manifest = json.loads(archive.read("manifest.json"))
                database_bytes = archive.read("database/ascend.sqlite3")
            self.assertEqual(hashlib.sha256(database_bytes).hexdigest(), manifest["database_sha256"])
            connection = sqlite3.connect(":memory:")
            try:
                connection.deserialize(database_bytes)
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("SELECT count(*) FROM workspace_service").fetchone()[0], 18)
            finally:
                connection.close()

    def test_restore_round_trip_stages_validates_and_keeps_pre_restore_rollback(self):
        from .backup import build_backup, restore_backup
        call_command("seed_services", verbosity=0)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            active_target = root / "isolated-owner-db.sqlite3"
            initial = sqlite3.connect(active_target)
            initial.execute("CREATE TABLE owner_marker (value TEXT)")
            initial.execute("INSERT INTO owner_marker VALUES ('preserve-until-confirmed-restore')")
            initial.commit()
            initial.close()

            with override_settings(DATA_DIR=root / "backup-data"):
                archive = build_backup()
                with self.assertRaisesRegex(RuntimeError, "explicit confirmation"):
                    restore_backup(archive, target_path=active_target)
                result = restore_backup(archive, confirm=True, app_stopped=True, target_path=active_target)

            restored = sqlite3.connect(active_target)
            try:
                self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(restored.execute("SELECT count(*) FROM workspace_service").fetchone()[0], 18)
                self.assertNotIn("owner_marker", {row[0] for row in restored.execute("SELECT name FROM sqlite_master WHERE type='table'")})
            finally:
                restored.close()

            rollback = sqlite3.connect(result["rollback_database"])
            try:
                self.assertEqual(rollback.execute("SELECT value FROM owner_marker").fetchone()[0], "preserve-until-confirmed-restore")
            finally:
                rollback.close()
            self.assertTrue(result["pre_restore_backup"].is_file())

    def test_restore_round_trip_preserves_finalized_pdf_bytes_and_hash(self):
        from django.test import override_settings
        from .backup import build_backup, restore_backup
        from .models import FinalizedDocument
        from .pdf_documents import finalize_document

        opportunity, _ = create_capture({
            "title": "Synthetic backup PDF record",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic isolated restoration fixture.",
            "source_url": "https://backup.example.test/pdf",
            "source_text": "Synthetic fixture only.",
        })
        document, _ = finalize_document(FinalizedDocument.Type.QUESTIONNAIRE, opportunity)
        expected_bytes = bytes(document.pdf_content)
        expected_hash = document.pdf_sha256
        with tempfile.TemporaryDirectory(prefix="ascend-pdf-restore-") as directory:
            root = Path(directory)
            target = root / "isolated-owner-db.sqlite3"
            initial = sqlite3.connect(target)
            initial.execute("CREATE TABLE owner_marker (value TEXT)")
            initial.execute("INSERT INTO owner_marker VALUES ('preserve-until-confirmed-restore')")
            initial.commit()
            initial.close()
            with override_settings(DATA_DIR=root / "backup-data"):
                archive = build_backup()
                result = restore_backup(archive, confirm=True, app_stopped=True, target_path=target)
            restored = sqlite3.connect(result["database"])
            try:
                row = restored.execute(
                    "SELECT pdf_content, pdf_sha256 FROM workspace_finalizeddocument WHERE document_reference = ?",
                    (document.document_reference,),
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row[0], expected_bytes)
                self.assertEqual(row[1], expected_hash)
                self.assertEqual(hashlib.sha256(row[0]).hexdigest(), row[1])
                self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
            finally:
                restored.close()

    def test_restore_rejects_path_traversal_without_changing_target(self):
        from .backup import restore_backup
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "owner.sqlite3"
            connection = sqlite3.connect(target)
            connection.execute("CREATE TABLE marker (value TEXT)")
            connection.execute("INSERT INTO marker VALUES ('still-here')")
            connection.commit()
            connection.close()
            archive_path = root / "malicious.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("../outside.txt", "blocked")
                archive.writestr("manifest.json", "{}")
            with self.assertRaisesRegex(RuntimeError, "unsafe path"):
                restore_backup(archive_path, confirm=True, app_stopped=True, target_path=target)
            connection = sqlite3.connect(target)
            try:
                self.assertEqual(connection.execute("SELECT value FROM marker").fetchone()[0], "still-here")
            finally:
                connection.close()

    def test_restore_rejects_checksum_mismatch_without_changing_target(self):
        from django.test import override_settings
        from .backup import build_backup, restore_backup
        call_command("seed_services", verbosity=0)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with override_settings(DATA_DIR=root / "backup-data"):
                valid_archive = build_backup()
            tampered_archive = root / "tampered-checksum.zip"
            with zipfile.ZipFile(valid_archive, "r") as source:
                manifest = json.loads(source.read("manifest.json"))
                members = {info.filename: source.read(info.filename) for info in source.infolist() if info.filename != "manifest.json"}
            manifest["files"]["database/ascend.sqlite3"] = "0" * 64
            manifest["database_sha256"] = "0" * 64
            with zipfile.ZipFile(tampered_archive, "w", compression=zipfile.ZIP_DEFLATED) as target_archive:
                for name, payload in members.items():
                    target_archive.writestr(name, payload)
                target_archive.writestr("manifest.json", json.dumps(manifest))

            target = root / "active-target.sqlite3"
            connection = sqlite3.connect(target)
            connection.execute("CREATE TABLE marker (value TEXT)")
            connection.execute("INSERT INTO marker VALUES ('still-here')")
            connection.commit()
            connection.close()
            with self.assertRaisesRegex(RuntimeError, "Checksum validation failed"):
                restore_backup(tampered_archive, confirm=True, app_stopped=True, target_path=target)
            connection = sqlite3.connect(target)
            try:
                self.assertEqual(connection.execute("SELECT value FROM marker").fetchone()[0], "still-here")
            finally:
                connection.close()

    def test_restore_rejects_incompatible_database_schema_before_prebackup(self):
        from .backup import restore_backup
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            incompatible_database = root / "unrelated.sqlite3"
            connection = sqlite3.connect(incompatible_database)
            connection.execute("CREATE TABLE unrelated (value TEXT)")
            connection.commit()
            connection.close()
            payload = incompatible_database.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            archive_path = root / "incompatible.zip"
            manifest = {
                "format_version": 1,
                "database_sha256": digest,
                "files": {"database/ascend.sqlite3": digest},
                "reference_documents": [],
            }
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("database/ascend.sqlite3", payload)
                archive.writestr("manifest.json", json.dumps(manifest))

            target = root / "active-target.sqlite3"
            connection = sqlite3.connect(target)
            connection.execute("CREATE TABLE marker (value TEXT)")
            connection.execute("INSERT INTO marker VALUES ('still-here')")
            connection.commit()
            connection.close()
            with self.assertRaisesRegex(RuntimeError, "Django migration history"):
                restore_backup(archive_path, confirm=True, app_stopped=True, target_path=target)
            connection = sqlite3.connect(target)
            try:
                self.assertEqual(connection.execute("SELECT value FROM marker").fetchone()[0], "still-here")
            finally:
                connection.close()


class SourceOnlyExportTests(TestCase):
    def test_source_export_excludes_owner_records_secrets_and_reference_documents(self):
        with tempfile.TemporaryDirectory(prefix="ascend-source-export-") as directory:
            archive_path = Path(directory) / "source.zip"
            call_command("export_source", output=str(archive_path), verbosity=0)
            with zipfile.ZipFile(archive_path) as archive:
                names = archive.namelist()
                manifest = json.loads(archive.read("SOURCE_EXPORT_MANIFEST.json"))

        self.assertIn("workspace/services.py", names)
        self.assertIn("docs/ARCHITECTURE.md", names)
        self.assertIn(".gitignore", names)
        forbidden = ("reference_docs/", "data/", "attachments/", "exports/", "backups/", ".env", "secret_key")
        self.assertFalse(any(any(token in name.casefold() for token in forbidden) for name in names))
        self.assertFalse(any(name.casefold().endswith((".pdf", ".sqlite3", ".sqlite3-wal", ".zip", ".pem", ".key")) for name in names))
        self.assertEqual(len(manifest["files"]), len(names) - 1)


class DiscoveryInboxTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="discovery-owner", password=_ISOLATED_TEST_PASSWORD)
        call_command("seed_services", verbosity=0)
        call_command("seed_discovery_sources", verbosity=0)

    def setUp(self):
        from .models import DiscoverySourceConfig
        self.client.login(username="discovery-owner", password=_ISOLATED_TEST_PASSWORD)
        self.source = DiscoverySourceConfig.objects.get(adapter_key="local_json")

    def test_quick_capture_extracts_only_labeled_evidence_and_keeps_unknowns_blank(self):
        from .models import DiscoveryItem
        from .quick_capture import parse_pasted_opportunity
        text = (
            "Title: Django API integration contractor\n"
            "Company: Example Studio\n"
            "Tech stack: Python, Django; PostgreSQL\n"
            "Location: Remote, EU time zones\n"
            "Budget: EUR 4,000 to 6,000\n"
            "Published: 2026-10-03\n"
            "We are looking for an independent contractor for this paid engagement.\n"
            "https://example.test/contracts/django-api"
        )
        values, explanation = parse_pasted_opportunity(text)
        self.assertEqual(values["title"], "Django API integration contractor")
        self.assertEqual(values["company_hint"], "Example Studio")
        self.assertEqual(values["technical_requirements"], "Python\nDjango\nPostgreSQL")
        self.assertEqual(values["geographic_restriction"], "Remote, EU time zones")
        self.assertEqual(values["compensation_evidence"], "EUR 4,000 to 6,000")
        self.assertEqual(values["source_url"], "https://example.test/contracts/django-api")
        self.assertEqual(values["engagement_type"], DiscoveryItem.EngagementType.FREELANCE)
        self.assertNotIn("budget_min", values)
        self.assertNotIn("contact_channel", values)
        self.assertTrue(explanation)

    def test_quick_capture_requires_owner_confirmation_and_saves_inbox_only(self):
        from .models import DiscoveryItem
        from .quick_capture import parse_pasted_opportunity
        pasted = "Django API integration\nWe need an independent contractor for a fixed paid project. https://example.test/contract"
        initial, _ = parse_pasted_opportunity(pasted)
        review_data = {
            **initial,
            "action": "save",
            "company_hint": "Example Client",
            "technical_requirements": "Django\nREST API",
            "geographic_restriction": "",
            "compensation_evidence": "",
            "budget_min": "",
            "budget_max": "",
            "currency": "",
            "contact_channel": "",
            "contact_evidence": "",
        }
        response = self.client.post("/discover/quick-capture/", review_data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm the engagement type yourself")
        self.assertEqual(DiscoveryItem.objects.count(), 0)

        response = self.client.post("/discover/quick-capture/", {**review_data, "confirm_classification": "on"})
        self.assertRedirects(response, "/discover/inbox/")
        item = DiscoveryItem.objects.get()
        self.assertEqual(item.title, "Django API integration")
        self.assertEqual(item.engagement_type, DiscoveryItem.EngagementType.FREELANCE)
        self.assertEqual(item.classification_basis, "owner")
        self.assertEqual(item.review_status, DiscoveryItem.ReviewStatus.NEW)
        self.assertEqual(item.budget_min, None)
        self.assertEqual(item.published_at, None)
        self.assertEqual(item.contact_channel, "")
        self.assertEqual(item.evidence_references[0]["url"], "https://example.test/contract")
        self.assertEqual(Opportunity.objects.count(), 0)

        response = self.client.post("/discover/quick-capture/", {**review_data, "confirm_classification": "on"})
        self.assertRedirects(response, "/discover/inbox/")
        self.assertEqual(DiscoveryItem.objects.count(), 1)

    @staticmethod
    def candidate(**overrides):
        from .discovery_adapters.local import normalize_candidate
        values = {
            "title": "Contractor requested for a paid Django API integration",
            "source_url": "https://example.test/brief/contract-17",
            "original_text": "We need an independent contractor for paid API integration work.",
            "source_record_id": "contract-17",
        }
        values.update(overrides)
        return normalize_candidate(values)

    def test_json_and_csv_import_validation_preserve_unknowns(self):
        from .discovery_adapters.local import parse_csv_upload, parse_json_upload
        json_upload = SimpleUploadedFile(
            "owner-alert.json",
            json.dumps([{
                "title": "Possible software engagement",
                "source_url": "https://example.test/unknown",
                "original_text": "The client has not stated a budget or a freelancer relationship.",
            }]).encode(),
        )
        rows = parse_json_upload(json_upload)
        self.assertEqual(rows[0]["status"], "ready")
        self.assertIsNone(rows[0]["data"]["published_at"])
        self.assertIsNone(rows[0]["data"]["budget_min"])
        self.assertEqual(rows[0]["data"]["engagement_type"], "unknown")

        csv_upload = SimpleUploadedFile(
            "alerts.csv",
            b"title,source_url,original_text,published_date\nValid,https://example.test/1,Owner supplied alert,\nInvalid,https://example.test/2,Unknown date,not-a-date\n",
        )
        csv_rows = parse_csv_upload(csv_upload)
        self.assertEqual([row["status"] for row in csv_rows], ["ready", "error"])

    def test_import_is_inbox_only_and_repeated_or_cross_source_urls_are_safe(self):
        from .models import DiscoveryItem, DiscoverySourceConfig
        from .services import record_discovery_run
        first_run = record_discovery_run(self.source, items=[self.candidate()], run_mode="import")
        self.assertEqual(first_run.items_added, 1)
        self.assertEqual(DiscoveryItem.objects.count(), 1)
        self.assertEqual(Opportunity.objects.count(), 0)

        repeated = record_discovery_run(self.source, items=[self.candidate()], run_mode="import")
        self.assertEqual(repeated.items_added, 0)
        self.assertEqual(repeated.duplicates_skipped, 1)

        other_source = DiscoverySourceConfig.objects.create(
            adapter_key="synthetic_second_source", name="Synthetic second source",
            category=DiscoverySourceConfig.Category.LOCAL_IMPORT,
            acquisition_method="Synthetic test fixture", permission_status=DiscoverySourceConfig.PermissionStatus.NOT_REQUIRED,
            enabled=True,
        )
        cross_source = record_discovery_run(other_source, items=[self.candidate(source_record_id="other-17")])
        item = DiscoveryItem.objects.get(source=other_source)
        self.assertEqual(cross_source.items_added, 1)
        self.assertEqual(item.review_status, DiscoveryItem.ReviewStatus.DUPLICATE)
        self.assertEqual(item.duplicate_of.source_id, self.source.pk)
        self.assertEqual(Opportunity.objects.count(), 0)

    def test_review_rejection_and_promotion_gates_are_explicit(self):
        from django.core.exceptions import ValidationError
        from .discovery_adapters.local import normalize_candidate
        from .models import Activity, Contact, DiscoveryItem
        from .services import promote_discovery_item, record_discovery_run, set_discovery_status
        item = DiscoveryItem.objects.create(
            source=self.source, title="Possible contract opportunity", source_url="https://example.test/possible",
            normalized_url="https://example.test/possible", original_text="A company is exploring a potential integration.",
            content_fingerprint="a" * 64,
        )
        with self.assertRaises(ValidationError):
            promote_discovery_item(item, stage=Opportunity.Stage.QUALIFIED, confirmed=True)

        set_discovery_status(item, status=DiscoveryItem.ReviewStatus.REJECTED, rejection_reason="Employment only after review", confirmed=True)
        item.refresh_from_db()
        self.assertEqual(item.rejection_reason, "Employment only after review")
        with self.assertRaises(ValidationError):
            promote_discovery_item(item, stage=Opportunity.Stage.RESEARCHING, confirmed=True)

        eligible = normalize_candidate({
            "title": "Independent Django contractor requested",
            "source_url": "https://example.test/paid-request",
            "original_text": "Seeking an independent contractor for a paid Django integration.",
            "engagement_type": DiscoveryItem.EngagementType.FREELANCE,
            "contact_channel": "business contact form at example.test/contact",
            "contact_evidence": "The source posting directs contractors to the published company form.",
            "company": "Synthetic Example Company",
        })
        record_discovery_run(self.source, items=[eligible])
        qualified_item = DiscoveryItem.objects.get(source_url=eligible["source_url"])
        opportunity = promote_discovery_item(
            qualified_item, stage=Opportunity.Stage.QUALIFIED,
            include_published_contact=True, confirmed=True,
        )
        self.assertEqual(opportunity.stage, Opportunity.Stage.QUALIFIED)
        self.assertEqual(opportunity.engagement_type, DiscoveryItem.EngagementType.FREELANCE)
        self.assertEqual(Contact.objects.count(), 1)
        self.assertEqual(Activity.objects.filter(opportunity=opportunity).count(), 1)
        qualified_item.refresh_from_db()
        self.assertEqual(qualified_item.review_status, DiscoveryItem.ReviewStatus.PROMOTED)

    def test_explicit_duplicate_merge_preserves_both_source_records(self):
        from .models import DiscoveryItem
        from .services import merge_discovery_items, similar_discovery_items
        primary = DiscoveryItem.objects.create(
            source=self.source, title="Paid FastAPI integration contractor", source_url="https://example.test/a",
            normalized_url="https://example.test/a", original_text="Need a contractor for a paid FastAPI integration.", content_fingerprint="b" * 64,
        )
        duplicate = DiscoveryItem.objects.create(
            source=self.source, title="Paid FastAPI integration contractor", source_url="https://example.test/b",
            normalized_url="https://example.test/b", original_text="Need a contractor for a paid FastAPI integration.", content_fingerprint="c" * 64,
        )
        self.assertEqual(similar_discovery_items(duplicate)[0]["item"].pk, primary.pk)
        merge_discovery_items(duplicate, primary, confirmed=True)
        duplicate.refresh_from_db()
        self.assertEqual(duplicate.review_status, DiscoveryItem.ReviewStatus.DUPLICATE)
        self.assertEqual(duplicate.duplicate_of_id, primary.pk)
        self.assertEqual(DiscoveryItem.objects.count(), 2)

    def test_authenticated_import_preview_and_confirm_enters_only_discovery_inbox(self):
        from .models import DiscoveryItem
        response = self.client.get("/discover/inbox/")
        self.assertEqual(response.status_code, 200)
        upload = SimpleUploadedFile(
            "local-candidates.csv",
            b"title,source_url,original_text\nPotential API contract,https://example.test/imported,Owner supplied alert excerpt\n",
        )
        preview = self.client.post("/discover/inbox/import/", {"file": upload})
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Add 1 item(s) to review")
        staged = self.client.session["ascend_discovery_preview"]
        confirmed = self.client.post("/discover/inbox/import/confirm/", {"token": staged["token"]})
        self.assertEqual(confirmed.status_code, 302)
        item = DiscoveryItem.objects.get(title="Potential API contract")
        self.assertEqual(item.review_status, DiscoveryItem.ReviewStatus.NEW)
        self.assertEqual(Opportunity.objects.count(), 0)

    def test_manual_capture_enters_central_inbox_before_pipeline(self):
        from .models import DiscoveryItem
        response = self.client.post("/discover/inbox/capture/", {
            "title": "Owner referral for an API integration",
            "source_url": "",
            "original_text": "A former colleague referred a business looking for an integration contractor.",
            "engagement_type": "warm_referral",
        })
        self.assertEqual(response.status_code, 302)
        item = DiscoveryItem.objects.get(title="Owner referral for an API integration")
        self.assertEqual(item.review_status, DiscoveryItem.ReviewStatus.NEW)
        self.assertEqual(item.engagement_type, DiscoveryItem.EngagementType.REFERRAL)
        self.assertEqual(item.classification_basis, "owner")
        self.assertEqual(Opportunity.objects.count(), 0)

    def test_owner_email_file_import_does_not_assume_sender_is_a_business_contact(self):
        from .discovery_adapters.local import parse_eml_upload
        upload = SimpleUploadedFile(
            "alert.eml",
            (
                "From: an-alert@example.test\r\n"
                "To: owner@example.test\r\n"
                "Subject: Contractor sought for an integration\r\n"
                "Date: Sun, 06 Dec 2026 12:00:00 +0000\r\n"
                "Message-ID: <synthetic-alert-1@example.test>\r\n"
                "MIME-Version: 1.0\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n\r\n"
                "A client seeks a paid contract developer. https://publisher.example/brief/1\r\n"
            ).encode(),
        )
        row = parse_eml_upload(upload)[0]
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["data"]["source_url"], "https://publisher.example/brief/1")
        self.assertEqual(row["data"]["published_at"].date().isoformat(), "2026-12-06")
        self.assertEqual(row["data"]["contact_channel"], "")

    def test_rss_parser_is_bounded_text_only_and_rejects_dtds(self):
        from .discovery_adapters.rss import _parse_feed
        body = b'''<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel><item><title>Independent contractor needed</title>
        <link>https://publisher.example/brief/7</link><guid>brief-7</guid>
        <description><![CDATA[<p>Seeking a contractor for a paid API integration.</p><script>ignore me</script>]]></description>
        <pubDate>Sun, 06 Dec 2026 12:00:00 +0000</pubDate></item></channel></rss>'''
        items, invalid, total = _parse_feed(body, 10)
        self.assertEqual((invalid, total), (0, 1))
        self.assertEqual(items[0]["source_record_id"], "brief-7")
        self.assertIn("paid API integration", items[0]["original_text"])
        self.assertNotIn("ignore me", items[0]["original_text"])
        self.assertEqual(items[0]["engagement_type"], "unknown")
        with self.assertRaisesRegex(ValueError, "DTD"):
            _parse_feed(b"<!DOCTYPE feed [<!ENTITY x 'no'>]><rss/>", 10)
        encoded_attack = "<!DOCTYPE feed [<!ENTITY x 'expanded'>]><rss/>".encode("utf-16")
        with self.assertRaisesRegex(ValueError, "DTD"):
            _parse_feed(encoded_attack, 10)
        valid_utf16 = "<?xml version='1.0' encoding='utf-16'?><rss><channel/></rss>".encode("utf-16")
        self.assertEqual(_parse_feed(valid_utf16, 10), ([], 0, 0))

    def test_rss_ssrf_guard_blocks_private_dns_and_does_not_follow_redirects(self):
        from unittest.mock import patch
        from .discovery_adapters.rss import _fetch_feed, _resolve_public_address
        from .models import DiscoverySourceConfig
        source = DiscoverySourceConfig.objects.get(adapter_key="owner_rss")
        source.configuration = {"feed_url": "https://publisher.example/feed.xml"}
        source.allowed_domains = ["publisher.example"]
        private_answer = [(2, 1, 6, "", ("127.0.0.1", 443))]
        with patch("workspace.discovery_adapters.rss.socket.getaddrinfo", return_value=private_answer):
            with self.assertRaisesRegex(OSError, "non-public address"):
                _resolve_public_address("publisher.example")

        class RedirectResponse:
            status = 302
            def getheader(self, name, default=""):
                return default

        class RedirectConnection:
            def request(self, *args, **kwargs):
                self.requested = True
            def getresponse(self):
                return RedirectResponse()
            def close(self):
                pass

        with patch("workspace.discovery_adapters.rss._resolve_public_address", return_value="93.184.216.34"), patch("workspace.discovery_adapters.rss._PinnedHTTPSConnection", return_value=RedirectConnection()):
            with self.assertRaisesRegex(OSError, "redirects are not followed"):
                _fetch_feed(source)

    def test_rss_requires_owner_attestation_and_disabled_sources_never_fetch(self):
        from .models import DiscoveryItem, DiscoveryRun
        from .services import run_source_discovery
        source = __import__("workspace.models", fromlist=["DiscoverySourceConfig"]).DiscoverySourceConfig.objects.get(adapter_key="owner_rss")
        run = run_source_discovery(source)
        self.assertEqual(run.status, DiscoveryRun.Status.SKIPPED)
        self.assertEqual(DiscoveryItem.objects.count(), 0)

    def test_rss_configuration_requires_permission_attestation_and_domain_allowlist(self):
        from .forms import DiscoveryRSSConfigForm
        from .models import DiscoverySourceConfig
        source = DiscoverySourceConfig.objects.get(adapter_key="owner_rss")
        values = {
            "source_key": "owner_rss",
            "source_name": "Synthetic Publisher Feed",
            "feed_url": "https://publisher.example/updates.xml",
            "official_docs_url": "https://publisher.example/developers/feed-guide",
            "policy_url": "https://publisher.example/terms",
            "last_policy_verified": timezone.localdate().isoformat(),
            "permission_evidence": "Publisher documentation permits owner-directed polling of this feed.",
            "minimum_interval_minutes": "30",
            "freshness_days": "14",
            "max_items_per_run": "25",
            "enabled": "on",
        }
        form = DiscoveryRSSConfigForm(values, instance=source)
        self.assertFalse(form.is_valid())
        self.assertIn("permission_confirmed", form.errors)

        form = DiscoveryRSSConfigForm({**values, "permission_confirmed": "on"}, instance=source)
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertTrue(saved.enabled)
        self.assertEqual(saved.allowed_domains, ["publisher.example"])
        self.assertEqual(saved.permission_status, DiscoverySourceConfig.PermissionStatus.VERIFIED)

    def test_multiple_rss_sources_keep_independent_policy_and_run_identity(self):
        from unittest.mock import patch
        from .discovery_adapters.base import DiscoveryBatch
        from .discovery_adapters.local import normalize_candidate
        from .forms import DiscoveryRSSConfigForm
        from .models import DiscoveryRun, DiscoverySourceConfig
        from .services import run_source_discovery

        values = {
            "source_key": "owner_rss_agency_board",
            "source_name": "Synthetic agency board feed",
            "feed_url": "https://agency.example/freelance.xml",
            "official_docs_url": "https://agency.example/developers/feeds",
            "policy_url": "https://agency.example/terms",
            "last_policy_verified": timezone.localdate().isoformat(),
            "permission_evidence": "Synthetic owner review attestation for isolated test data.",
            "minimum_interval_minutes": "45",
            "freshness_days": "21",
            "max_items_per_run": "12",
            "enabled": "on",
            "permission_confirmed": "on",
        }
        form = DiscoveryRSSConfigForm(values)
        self.assertTrue(form.is_valid(), form.errors)
        second = form.save()
        first = DiscoverySourceConfig.objects.get(adapter_key="owner_rss")
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.configuration, {})
        self.assertEqual(second.adapter_key, "owner_rss_agency_board")
        self.assertEqual(second.allowed_domains, ["agency.example"])
        self.assertEqual(second.minimum_interval_seconds, 2700)
        self.assertEqual(second.stale_after_days, 21)

        candidate = normalize_candidate({
            "title": "Synthetic agency contractor requirement",
            "source_url": "https://agency.example/brief/17",
            "original_text": "Synthetic test fixture only.",
            "source_record_id": "synthetic-agency-17",
        })
        with patch("workspace.discovery_adapters.rss.RSSAtomAdapter.discover", return_value=DiscoveryBatch([candidate])) as adapter:
            run = run_source_discovery(second)
        adapter.assert_called_once()
        self.assertEqual(run.status, DiscoveryRun.Status.SUCCEEDED)
        self.assertEqual(run.source.adapter_key, "owner_rss_agency_board")

    def test_rss_adapter_failure_is_recorded_without_importing_records(self):
        from unittest.mock import patch
        from .discovery_adapters.base import DiscoveryBatch
        from .discovery_adapters.local import normalize_candidate
        from .models import DiscoveryItem, DiscoveryRun, DiscoverySourceConfig
        from .services import run_source_discovery
        source = DiscoverySourceConfig.objects.get(adapter_key="owner_rss")
        source.enabled = True
        source.permission_status = DiscoverySourceConfig.PermissionStatus.VERIFIED
        source.permission_evidence = "Synthetic permission attestation for adapter test."
        source.policy_url = "https://publisher.example/terms"
        source.last_policy_verified = timezone.localdate()
        source.allowed_domains = ["publisher.example"]
        source.configuration = {"feed_url": "https://publisher.example/feed.xml"}
        source.save()
        candidate = normalize_candidate({
            "title": "Synthetic paid contract request", "source_url": "https://publisher.example/request/2",
            "original_text": "Synthetic fixture only.", "source_record_id": "synthetic-2",
        })
        with patch("workspace.discovery_adapters.rss.RSSAtomAdapter.discover", return_value=DiscoveryBatch([candidate], etag="test-etag", last_modified="Sun, 06 Dec 2026 12:00:00 GMT")):
            success = run_source_discovery(source)
        self.assertEqual(success.status, DiscoveryRun.Status.SUCCEEDED)
        self.assertEqual(success.items_added, 1)
        source.refresh_from_db()
        self.assertEqual(source.etag, "test-etag")
        self.assertEqual(DiscoveryItem.objects.count(), 1)

        source.last_run_at = None
        source.save(update_fields=["last_run_at"])
        with patch("workspace.discovery_adapters.rss.RSSAtomAdapter.discover", side_effect=ValueError("malformed synthetic feed")):
            failed = run_source_discovery(source)
        self.assertEqual(failed.status, DiscoveryRun.Status.FAILED)
        self.assertEqual(DiscoveryItem.objects.count(), 1)
        self.assertEqual(DiscoveryItem.objects.filter(title="Synthetic paid contract request").count(), 1)
        retry = run_source_discovery(source)
        self.assertEqual(retry.status, DiscoveryRun.Status.SKIPPED)
        self.assertEqual(retry.diagnostics["reason"], "minimum_interval_or_backoff")

    def test_ranking_explains_evidence_filters_without_treating_scores_as_probabilities(self):
        from .models import AcquisitionRankingConfig, DiscoveryItem
        from .services import get_acquisition_ranking_config, rank_discovery_item, record_discovery_run
        config = get_acquisition_ranking_config()
        config.minimum_score = 45
        config.minimum_evidence_factors = 3
        config.owner_region = "India"
        config.weekly_capacity_hours = Decimal("20.00")
        config.save()
        candidate = self.candidate(
            title="Independent FastAPI contractor needed for paid integration",
            original_text="Seeking an independent contractor for a paid FastAPI API integration. Urgent need for ongoing monthly support.",
            engagement_type=DiscoveryItem.EngagementType.FREELANCE,
            technical_requirements=["FastAPI API integration", "Django endpoint"],
            geographic_restriction="Remote worldwide",
            compensation_evidence="The posting says this is a paid engagement.",
            budget_min="1000.00", budget_max="2500.00", currency="USD",
            contact_channel="Published contractor enquiry form",
            contact_evidence="The source posting asks independent contractors to use the enquiry form.",
        )
        record_discovery_run(self.source, items=[candidate])
        item = DiscoveryItem.objects.get(source_record_id="contract-17")
        item.classification_basis = "owner"
        item.published_at = timezone.now()
        item.save(update_fields=["classification_basis", "published_at"])
        result = rank_discovery_item(item, config=config)
        self.assertIsInstance(config, AcquisitionRankingConfig)
        self.assertTrue(result["meets_threshold"])
        self.assertGreaterEqual(result["evidence_factor_count"], 3)
        self.assertEqual(result["score"] >= 0, True)
        self.assertTrue(any(factor["key"] == "service_alignment" and factor["evidence"] for factor in result["factors"]))
        self.assertIn("heuristic", " ".join(factor["basis"] for factor in result["factors"]).lower())

        config.excluded_engagement_types = [DiscoveryItem.EngagementType.FREELANCE]
        config.save()
        filtered = rank_discovery_item(item, config=config)
        self.assertTrue(filtered["excluded"])
        self.assertFalse(filtered["meets_threshold"])
        self.assertIn("Filtered by owner policy", filtered["recommendation"])

    def test_ranking_unknowns_remain_unknown_and_preferences_are_editable(self):
        from .forms import DiscoveryRankingConfigForm
        from .models import AcquisitionRankingConfig, DiscoveryItem
        from .services import get_acquisition_ranking_config, rank_discovery_item
        config = get_acquisition_ranking_config()
        item = DiscoveryItem.objects.create(
            source=self.source,
            title="Potential software project",
            source_url="https://example.test/unknown-budget",
            normalized_url="https://example.test/unknown-budget",
            original_text="",
            content_fingerprint="d" * 64,
        )
        result = rank_discovery_item(item, config=config)
        self.assertIsNone(item.budget_min)
        self.assertIsNone(result["factors"][0]["value"])
        self.assertIn("evidence-backed factors", result["recommendation"])

        form = DiscoveryRankingConfigForm(instance=config)
        payload = dict(form.initial)
        payload.update({
            "minimum_score": "62",
            "minimum_evidence_factors": "4",
            "owner_region": "India",
            "weekly_capacity_hours": "20.00",
            "excluded_engagement_types": [DiscoveryItem.EngagementType.EMPLOYMENT],
        })
        editable = DiscoveryRankingConfigForm(payload, instance=config)
        self.assertTrue(editable.is_valid(), editable.errors)
        saved = editable.save()
        self.assertIsInstance(saved, AcquisitionRankingConfig)
        self.assertEqual(saved.minimum_score, 62)
        self.assertEqual(saved.owner_region, "India")
        self.assertEqual(saved.excluded_engagement_types, [DiscoveryItem.EngagementType.EMPLOYMENT])
        self.assertEqual(self.client.get("/discover/ranking/").status_code, 200)


@override_settings(ALLOWED_HOSTS=["testserver"])
class AgencyWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="agency-owner", password=_ISOLATED_TEST_PASSWORD)
        call_command("seed_services", verbosity=0)

    def setUp(self):
        from .models import CapabilityClaim
        self.client.login(username="agency-owner", password=_ISOLATED_TEST_PASSWORD)
        self.claim = CapabilityClaim.objects.create(text="Owner-reviewed backend and API engineering capability", status=CapabilityClaim.Status.APPROVED)

    def save_agency(self, **overrides):
        from .forms import AgencyPartnershipForm
        from .agency_services import save_agency_partnership
        from .models import Service
        data = {
            "company_name": "Synthetic Partner Agency",
            "website": "https://partner.example",
            "research_source_url": "https://partner.example/about",
            "contact_name": "Synthetic Contact",
            "contact_role": "Partnerships",
            "contact_method": "https://partner.example/contact",
            "contact_evidence": "The company website publishes this partnerships form.",
            "technology_alignment": "The public website describes Django and API delivery.",
            "demand_status": "prospective",
            "status": "researching",
            "next_action": "Research contractor partnership evidence",
            "follow_up_at": (timezone.localdate() + timedelta(days=3)).isoformat(),
            "suggested_services": [str(Service.objects.get(code="S02").pk), str(Service.objects.get(code="I03").pk)],
            "portfolio_claims": [str(self.claim.pk)],
            "owner_notes": "Synthetic fixture only.",
        }
        data.update(overrides)
        form = AgencyPartnershipForm(data=data)
        self.assertTrue(form.is_valid(), form.errors)
        return save_agency_partnership(form)

    def test_prospective_agency_is_not_a_confirmed_opportunity_or_fake_pipeline_record(self):
        from .models import AgencyPartnership, Company, Opportunity
        profile = self.save_agency()
        self.assertEqual(profile.demand_status, AgencyPartnership.DemandStatus.PROSPECTIVE)
        self.assertEqual(profile.suggested_services.count(), 2)
        self.assertEqual(profile.portfolio_claims.count(), 1)
        self.assertEqual(Company.objects.count(), 1)
        self.assertEqual(Opportunity.objects.count(), 0)
        self.assertEqual(self.client.get(f"/agencies/{profile.pk}/").status_code, 200)

    def test_confirmed_requirement_requires_source_and_only_owner_promotion_enters_pipeline(self):
        from django.core.exceptions import ValidationError
        from .models import AgencyPartnership, Evidence, Opportunity
        from .agency_services import promote_agency_requirement
        profile = self.save_agency()
        with self.assertRaises(ValidationError):
            promote_agency_requirement(profile, stage=Opportunity.Stage.RESEARCHING, confirmed=True)

        from .forms import AgencyPartnershipForm
        from .agency_services import save_agency_partnership
        from .models import Service
        edit_data = {
            "company_name": profile.company.name,
            "website": profile.website,
            "research_source_url": profile.research_source_url,
            "contact_name": profile.contact.name,
            "contact_role": profile.contact.role,
            "contact_method": profile.contact.business_contact_method,
            "contact_evidence": profile.contact_evidence,
            "technology_alignment": profile.technology_alignment,
            "demand_status": "confirmed",
            "demand_evidence": "We are seeking an independent Python developer for a scoped subcontract project.",
            "demand_source_url": "https://partner.example/contractor-request",
            "demand_verified_at": timezone.localdate().isoformat(),
            "status": "researching",
            "next_action": "Review subcontracting scope",
            "suggested_services": [str(Service.objects.get(code="S02").pk)],
            "portfolio_claims": [str(self.claim.pk)],
        }
        form = AgencyPartnershipForm(data=edit_data, instance=profile)
        self.assertTrue(form.is_valid(), form.errors)
        profile = save_agency_partnership(form, instance=profile)
        self.assertEqual(Opportunity.objects.count(), 0)

        opportunity = promote_agency_requirement(profile, stage=Opportunity.Stage.RESEARCHING, confirmed=True)
        self.assertEqual(Opportunity.objects.count(), 1)
        self.assertEqual(opportunity.kind, Opportunity.Kind.AGENCY)
        self.assertEqual(opportunity.stage, Opportunity.Stage.RESEARCHING)
        self.assertEqual(Evidence.objects.filter(opportunity=opportunity).count(), 1)
        self.assertEqual(promote_agency_requirement(profile, stage=Opportunity.Stage.QUALIFIED, confirmed=True).pk, opportunity.pk)
        self.assertEqual(Opportunity.objects.count(), 1)

    def test_agency_draft_claims_manual_send_optout_and_repeat_contact_guards(self):
        from django.core.exceptions import ValidationError
        from .forms import AgencyOutreachDraftForm
        from .models import AgencyInteraction, AgencyOutreachDraft
        from .agency_services import mark_agency_draft_sent, record_agency_interaction
        profile = self.save_agency()
        def create_draft(subject):
            form = AgencyOutreachDraftForm({
                "draft_type": "partnership",
                "contact": str(profile.contact_id),
                "subject": subject,
                "body": "Hello {{company_name}}. {{approved_claims}} Regards, [Your name]",
                "claims": [str(self.claim.pk)],
                "review_confirmed": "on",
            }, partnership=profile)
            self.assertTrue(form.is_valid(), form.errors)
            return form.save()

        first = create_draft("Partnership enquiry")
        self.assertIn(profile.company.name, first.body)
        self.assertIn(self.claim.text, first.body)
        with self.assertRaises(ValidationError):
            mark_agency_draft_sent(first, send_reference="Email sent", confirmed=False)
        sent = mark_agency_draft_sent(first, send_reference="Owner sent by published contact form on test date", confirmed=True)
        self.assertEqual(sent.status, AgencyOutreachDraft.Status.SENT)
        self.assertEqual(AgencyInteraction.objects.filter(partnership=profile, kind=AgencyInteraction.Kind.CONTACT_SENT).count(), 1)
        self.assertEqual(mark_agency_draft_sent(first, send_reference="Repeated submission", confirmed=True).pk, first.pk)

        second = create_draft("Follow-up attempt")
        with self.assertRaisesMessage(ValidationError, "unresponsive contact"):
            mark_agency_draft_sent(second, send_reference="Would be a repeat", confirmed=True)
        record_agency_interaction(profile, kind=AgencyInteraction.Kind.REPLY, summary="Synthetic reply received and recorded.")
        profile.contact.is_suppressed = True
        profile.contact.save(update_fields=["is_suppressed", "updated_at"])
        with self.assertRaisesMessage(ValidationError, "suppressed"):
            mark_agency_draft_sent(second, send_reference="Opted out", confirmed=True)


@override_settings(ALLOWED_HOSTS=["testserver"])
class TodayAcquisitionTargetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="today-owner", password=_ISOLATED_TEST_PASSWORD)
        call_command("seed_services", verbosity=0)

    def setUp(self):
        self.client.login(username="today-owner", password=_ISOLATED_TEST_PASSWORD)

    def test_daily_targets_are_owner_configured_and_dashboard_counts_recorded_actions(self):
        from .models import Company, DiscoveryItem, DiscoverySourceConfig
        from .services import get_acquisition_ranking_config
        config = get_acquisition_ranking_config()
        config.daily_candidate_target = 4
        config.daily_manual_outreach_target = 2
        config.daily_qualification_target = 1
        config.save()

        source = DiscoverySourceConfig.objects.get(adapter_key="manual_capture")
        DiscoveryItem.objects.create(
            source=source, title="Synthetic opportunity for target test",
            original_text="Isolated test fixture only.", content_fingerprint="d" * 64,
            collected_at=timezone.now(),
        )
        company = Company.objects.create(name="Synthetic target test company")
        opportunity = Opportunity.objects.create(
            company=company, title="Synthetic qualified opportunity", requirement_summary="Test-only record.",
            stage=Opportunity.Stage.QUALIFIED,
        )
        Activity.objects.create(
            opportunity=opportunity, kind=Activity.Kind.STAGE,
            summary="Moved from Researching to Qualified", occurred_at=timezone.now(),
        )
        OutreachDraft.objects.create(
            opportunity=opportunity, body="Synthetic, test-only draft.",
            status=OutreachDraft.Status.SENT, sent_at=timezone.now(), channel="test fixture",
        )

        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        progress = {metric["label"]: metric for metric in response.context["daily_progress"]}
        self.assertEqual((progress["New discovery records"]["actual"], progress["New discovery records"]["target"]), (1, 4))
        self.assertEqual((progress["Owner-reviewed manual outreach"]["actual"], progress["Owner-reviewed manual outreach"]["target"]), (1, 2))
        self.assertEqual((progress["Opportunities qualified"]["actual"], progress["Opportunities qualified"]["target"]), (1, 1))
        self.assertContains(response, "Today's acquisition activity")

    def test_ranking_form_persists_daily_targets(self):
        from .forms import DiscoveryRankingConfigForm
        from .services import get_acquisition_ranking_config
        config = get_acquisition_ranking_config()
        data = {
            "minimum_score": "45", "minimum_evidence_factors": "3", "owner_region": "",
            "weekly_capacity_hours": "", "daily_candidate_target": "5",
            "daily_manual_outreach_target": "3", "daily_qualification_target": "2",
        }
        data.update({f"weight_{key}": "10" for key in DiscoveryRankingConfigForm.WEIGHT_FIELDS})
        response = self.client.post("/discover/ranking/", data)
        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertEqual((config.daily_candidate_target, config.daily_manual_outreach_target, config.daily_qualification_target), (5, 3, 2))

    def test_today_surfaces_recorded_acquisition_actions_with_owner_record_links(self):
        from .models import AgencyPartnership, Company

        company = Company.objects.create(name="Synthetic dashboard company")
        agency = AgencyPartnership.objects.create(
            company=company, status=AgencyPartnership.Status.RESEARCHING,
        )
        qualified = Opportunity.objects.create(
            company=company, title="Synthetic qualified dashboard lead",
            requirement_summary="Test-only record.", stage=Opportunity.Stage.QUALIFIED,
        )
        draft = OutreachDraft.objects.create(
            opportunity=qualified, body="Synthetic owner-review draft only.",
        )
        replied = Opportunity.objects.create(
            company=company, title="Synthetic reply needing action",
            requirement_summary="Test-only record.", stage=Opportunity.Stage.REPLIED,
        )
        proposal = Opportunity.objects.create(
            company=company, title="Synthetic sent proposal awaiting decision",
            requirement_summary="Test-only record.", stage=Opportunity.Stage.PROPOSAL,
        )
        quote = CommercialQuote.objects.create(opportunity=proposal)
        sent_version = QuoteVersion.objects.create(
            quote=quote, version=1, status=QuoteVersion.Status.SENT,
            sent_at=timezone.now(), currency="INR",
        )

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["qualified_ready"]), [qualified])
        self.assertEqual(list(response.context["outreach_review"]), [draft])
        self.assertEqual(list(response.context["reply_actions"]), [replied])
        self.assertEqual(list(response.context["proposal_decisions"]), [sent_version])
        self.assertEqual(list(response.context["agency_research_queue"]), [agency])
        self.assertContains(response, "Synthetic qualified dashboard lead")
        self.assertContains(response, "Synthetic reply needing action")
        self.assertContains(response, "Synthetic sent proposal awaiting decision")
        self.assertContains(response, "Agency prospects to research")
        self.assertContains(response, "Drafts awaiting owner review")

    def test_today_links_agency_prospects_requiring_research(self):
        from .models import AgencyPartnership, Company
        company = Company.objects.create(name="Synthetic agency research prospect")
        agency = AgencyPartnership.objects.create(
            company=company, status=AgencyPartnership.Status.PROSPECT,
        )
        response = self.client.get("/")
        self.assertEqual(list(response.context["agency_research_queue"]), [agency])
        self.assertContains(response, "Synthetic agency research prospect")

    def test_promotion_race_persists_duplicate_link_without_creating_pipeline_record(self):
        from .models import Company, DiscoveryItem, DiscoverySourceConfig
        from .services import promote_discovery_item
        source = DiscoverySourceConfig.objects.get(adapter_key="manual_capture")
        company = Company.objects.create(name="Synthetic existing pipeline company")
        source_url = "https://example.test/existing-paid-request"
        existing = Opportunity.objects.create(
            company=company, title="Paid Django API contractor request",
            requirement_summary="Seeking an independent contractor for a paid Django API integration.",
            source_label="Synthetic fixture", stage=Opportunity.Stage.RESEARCHING,
        )
        Evidence.objects.create(
            opportunity=existing, source_url=source_url, normalized_url=source_url,
            source_text="Seeking an independent contractor for a paid Django API integration.",
            kind=Evidence.Kind.OBSERVED, fingerprint="f" * 64,
        )
        item = DiscoveryItem.objects.create(
            source=source, title="Paid Django API contractor request",
            source_url=source_url, normalized_url=source_url,
            original_text="Seeking an independent contractor for a paid Django API integration.",
            content_fingerprint="e" * 64, engagement_type=DiscoveryItem.EngagementType.FREELANCE,
        )
        linked = promote_discovery_item(item, stage=Opportunity.Stage.RESEARCHING, confirmed=True)
        self.assertEqual(linked.pk, existing.pk)
        item.refresh_from_db()
        self.assertEqual(item.review_status, DiscoveryItem.ReviewStatus.DUPLICATE)
        self.assertEqual(item.matching_opportunity_id, existing.pk)
        self.assertEqual(Opportunity.objects.count(), 1)


@override_settings(ALLOWED_HOSTS=["testserver"])
@override_settings(ALLOWED_HOSTS=["testserver"])
class DiscoveryCallTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="call-owner", password=_ISOLATED_TEST_PASSWORD)
        from .models import Company
        cls.company = Company.objects.create(name="Synthetic discovery call client")
        cls.opportunity = Opportunity.objects.create(
            company=cls.company, title="Synthetic discovery call opportunity",
            requirement_summary="Test-only appointment fixture.", stage=Opportunity.Stage.DISCOVERY,
        )

    def setUp(self):
        self.client.login(username="call-owner", password=_ISOLATED_TEST_PASSWORD)

    def _form_time(self, offset):
        scheduled = timezone.localtime(timezone.now() + offset).replace(second=0, microsecond=0)
        return scheduled, scheduled.strftime("%Y-%m-%dT%H:%M")

    def _schedule(self, scheduled_value, notes="Synthetic private preparation note", follow=False):
        return self.client.post(
            f"/opportunities/{self.opportunity.pk}/discovery-calls/",
            {"scheduled_at": scheduled_value, "preparation_notes": notes},
            follow=follow,
        )

    def test_owner_can_schedule_call_and_today_links_it(self):
        scheduled, value = self._form_time(timedelta(days=2))
        response = self._schedule(value)
        self.assertEqual(response.status_code, 302)
        call = self.opportunity.discovery_calls.get()
        self.assertEqual(call.scheduled_at, scheduled)
        self.assertEqual(call.status, call.Status.SCHEDULED)

        today_response = self.client.get("/")
        self.assertEqual(list(today_response.context["upcoming_calls"]), [call])
        self.assertContains(today_response, "Synthetic discovery call opportunity")
        detail_response = self.client.get(f"/opportunities/{self.opportunity.pk}/")
        self.assertContains(detail_response, "Synthetic private preparation note")

    def test_duplicate_scheduled_submission_is_idempotently_rejected(self):
        _scheduled, value = self._form_time(timedelta(days=3))
        self._schedule(value)
        response = self._schedule(value, follow=True)
        self.assertEqual(self.opportunity.discovery_calls.count(), 1)
        self.assertContains(response, "already scheduled")

    def test_completed_call_is_removed_from_upcoming_today_actions(self):
        _scheduled, value = self._form_time(timedelta(days=1))
        self._schedule(value)
        call = self.opportunity.discovery_calls.get()
        response = self.client.post(
            f"/discovery-calls/{call.pk}/status/",
            {"status": "completed", "outcome_summary": "Synthetic outcome recorded by owner."},
        )
        self.assertEqual(response.status_code, 302)
        call.refresh_from_db()
        self.assertEqual(call.status, call.Status.COMPLETED)
        self.assertEqual(call.outcome_summary, "Synthetic outcome recorded by owner.")
        self.assertEqual(self.client.get("/").context["upcoming_calls"].count(), 0)

    def test_past_appointment_is_rejected(self):
        _scheduled, value = self._form_time(-timedelta(hours=1))
        response = self._schedule(value, follow=True)
        self.assertEqual(self.opportunity.discovery_calls.count(), 0)
        self.assertContains(response, "Choose a future time")

    def test_call_mutations_require_authentication(self):
        _scheduled, value = self._form_time(timedelta(days=1))
        self.client.logout()
        response = self._schedule(value)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)


class ChangeApplicationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="change-owner", password=_ISOLATED_TEST_PASSWORD)
        call_command("seed_services", verbosity=0)

    def setUp(self):
        self.client.login(username="change-owner", password=_ISOLATED_TEST_PASSWORD)
        self.project, self.request, self.historical_milestone, self.planned_milestone, self.issued_invoice, self.old_schedule = self.create_project_and_request()

    def create_project_and_request(self, *, approved=True):
        from .models import ChangeRequest, FutureInvoiceScheduleItem
        today = timezone.localdate()
        opportunity, _ = create_capture({
            "title": "Synthetic change-application opportunity",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic fixed-scope project for an isolated test.",
            "source_url": "https://example.test/change-application",
            "source_text": "Synthetic fixture only.",
        })
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(
            quote=quote, version=1, engagement_model=QuoteVersion.Engagement.FIXED,
            currency="INR", status=QuoteVersion.Status.ACCEPTED,
        )
        agreement = Agreement.objects.create(
            quote_version=version, reference="SYNTHETIC-AGREEMENT-01", effective_date=today - timedelta(days=10),
            approved_scope="Original synthetic scope", approval_evidence="Synthetic written approval",
            currency="INR", scope_amount=Decimal("10000.00"), payment_terms="",
        )
        project = Project.objects.create(
            agreement=agreement, status=Project.Status.ACTIVE, starts_on=today - timedelta(days=2),
            due_date=today + timedelta(days=20),
        )
        historical = Milestone.objects.create(
            project=project, position=1, title="Completed setup", deliverable="Accepted setup",
            amount=Decimal("2000.00"), due_date=today - timedelta(days=1), status=Milestone.Status.INVOICED,
        )
        planned = Milestone.objects.create(
            project=project, position=2, title="Remaining integration", deliverable="Original remaining delivery",
            amount=Decimal("8000.00"), due_date=today + timedelta(days=20),
            acceptance_criteria="Client confirms integration", status=Milestone.Status.PLANNED,
        )
        invoice = Invoice.objects.create(
            invoice_number=f"ASC-SYNTHETIC-{project.pk:04d}", project=project, milestone=historical,
            client_name_snapshot="Synthetic Client", currency="INR", subtotal=Decimal("2000.00"),
            tax_amount=Decimal("0.00"), total=Decimal("2000.00"), issue_date=today - timedelta(days=1),
            due_date=today + timedelta(days=10), status=Invoice.Status.ISSUED, issued_at=timezone.now(),
        )
        old_schedule = FutureInvoiceScheduleItem.objects.create(
            project=project, milestone=planned, planned_on=today + timedelta(days=20),
            description="Original future milestone invoice", amount=Decimal("8000.00"), currency="INR",
        )
        change = ChangeRequest.objects.create(
            project=project, title="Add a second integration phase", description="Synthetic added work.",
            schedule_impact="Move the project due date later.", price_impact=Decimal("2000.00"),
        )
        from .services import mark_change_request_sent, record_change_request_decision
        from .pdf_documents import finalize_document
        amendment_pdf, _ = finalize_document(FinalizedDocument.Type.SCOPE_AMENDMENT, change)
        mark_change_request_sent(change, document=amendment_pdf, sent_reference="Synthetic test send record", confirmed=True)
        if approved:
            record_change_request_decision(
                change, status=ChangeRequest.Status.APPROVED,
                approval_evidence="Synthetic client approval dated today.",
                accepted_document=amendment_pdf,
            )
        return project, change, historical, planned, invoice, old_schedule

    def application_data(self, *, planned_amount="10000.00", schedule_amount="10000.00"):
        today = timezone.localdate()
        return {
            "revised_scope": "Original synthetic scope plus the client-approved second integration phase.",
            "revised_scope_amount": "12000.00",
            "project_due_date": (today + timedelta(days=45)).isoformat(),
            "milestone_updates": json.dumps([{
                "id": self.planned_milestone.pk, "title": "Remaining integration and phase two",
                "deliverable": "Tested original integration plus the approved second phase",
                "amount": planned_amount,
                "due_date": (today + timedelta(days=45)).isoformat(),
                "acceptance_criteria": "Client confirms both integration phases",
                "dependencies": "Client supplies test credentials",
            }]),
            "future_invoice_schedule": json.dumps([{
                "planned_on": (today + timedelta(days=45)).isoformat(),
                "description": "Remaining approved scope after issued invoice",
                "amount": schedule_amount,
                "milestone_id": self.planned_milestone.pk,
            }]),
            "application_reference": "Synthetic signed amendment reference AM-02",
            "confirmed": "on",
        }

    def test_owner_applies_approved_change_and_preserves_invoice_history(self):
        from .models import ChangeApplication, FutureInvoiceScheduleItem, DocumentLifecycleEvent
        from .pdf_documents import finalize_document
        proposed_pdf = FinalizedDocument.objects.get(document_type=FinalizedDocument.Type.SCOPE_AMENDMENT)
        proposed_bytes = bytes(proposed_pdf.pdf_content)
        self.assertTrue(DocumentLifecycleEvent.objects.filter(document=proposed_pdf, kind=DocumentLifecycleEvent.Kind.SENT).exists())
        self.assertTrue(DocumentLifecycleEvent.objects.filter(document=proposed_pdf, kind=DocumentLifecycleEvent.Kind.ACCEPTED).exists())
        response = self.client.get(f"/projects/{self.project.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Apply approved change and save audit")

        response = self.client.post(f"/change-requests/{self.request.pk}/apply/", self.application_data())
        self.assertEqual(response.status_code, 302)
        application = ChangeApplication.objects.get(change_request=self.request)
        self.project.refresh_from_db()
        self.project.agreement.refresh_from_db()
        self.planned_milestone.refresh_from_db()
        self.issued_invoice.refresh_from_db()
        self.old_schedule.refresh_from_db()
        self.assertEqual(self.project.agreement.scope_amount, Decimal("12000.00"))
        self.assertEqual(self.project.agreement.approved_scope, "Original synthetic scope plus the client-approved second integration phase.")
        self.assertEqual(self.project.due_date, timezone.localdate() + timedelta(days=45))
        self.assertEqual(self.planned_milestone.amount, Decimal("10000.00"))
        self.assertEqual(self.planned_milestone.status, Milestone.Status.PLANNED)
        self.assertEqual(self.historical_milestone.amount, Decimal("2000.00"))
        self.assertEqual(self.issued_invoice.status, Invoice.Status.ISSUED)
        self.assertEqual((self.issued_invoice.subtotal, self.issued_invoice.total), (Decimal("2000.00"), Decimal("2000.00")))
        self.assertEqual(self.old_schedule.status, FutureInvoiceScheduleItem.Status.SUPERSEDED)
        current_schedule = FutureInvoiceScheduleItem.objects.get(status=FutureInvoiceScheduleItem.Status.PLANNED)
        self.assertEqual(current_schedule.amount, Decimal("10000.00"))
        self.assertEqual(application.before_snapshot["agreement"]["scope_amount"], "10000.00")
        self.assertEqual(application.after_snapshot["agreement"]["scope_amount"], "12000.00")
        self.assertEqual(application.before_snapshot["invoices"], application.after_snapshot["invoices"])
        amended_pdf, created = finalize_document(FinalizedDocument.Type.SCOPE_AMENDMENT, self.request)
        self.assertTrue(created)
        self.assertEqual(amended_pdf.revision, 2)
        proposed_pdf.refresh_from_db()
        self.assertEqual(bytes(proposed_pdf.pdf_content), proposed_bytes)
        self.assertEqual(self.client.get(f"/projects/{self.project.pk}/").status_code, 200)

        from .services import apply_approved_change
        from django.core.exceptions import ValidationError
        with self.assertRaisesMessage(ValidationError, "already been applied"):
            apply_approved_change(self.request, **{
                "revised_scope": "Duplicate synthetic amendment", "revised_scope_amount": Decimal("12000.00"),
                "project_due_date": self.project.due_date, "milestone_updates": [],
                "future_invoice_schedule": [], "application_reference": "Duplicate synthetic reference", "confirmed": True,
            })
        self.assertEqual(ChangeApplication.objects.count(), 1)

    def test_invalid_milestone_total_rolls_back_all_application_changes(self):
        from django.core.exceptions import ValidationError
        from .models import ChangeApplication, FutureInvoiceScheduleItem
        from .services import apply_approved_change
        data = self.application_data(planned_amount="9000.00", schedule_amount="10000.00")
        data["milestone_updates"] = json.loads(data["milestone_updates"])
        data["future_invoice_schedule"] = json.loads(data["future_invoice_schedule"])
        with self.assertRaisesMessage(ValidationError, "milestone amounts must total"):
            apply_approved_change(
                self.request,
                revised_scope=data["revised_scope"], revised_scope_amount=Decimal(data["revised_scope_amount"]),
                project_due_date=timezone.localdate() + timedelta(days=45),
                milestone_updates=data["milestone_updates"], future_invoice_schedule=data["future_invoice_schedule"],
                application_reference=data["application_reference"], confirmed=True,
            )
        self.project.refresh_from_db()
        self.project.agreement.refresh_from_db()
        self.planned_milestone.refresh_from_db()
        self.old_schedule.refresh_from_db()
        self.assertEqual(self.project.agreement.scope_amount, Decimal("10000.00"))
        self.assertEqual(self.project.due_date, timezone.localdate() + timedelta(days=20))
        self.assertEqual(self.planned_milestone.amount, Decimal("8000.00"))
        self.assertEqual(self.old_schedule.status, FutureInvoiceScheduleItem.Status.PLANNED)
        self.assertFalse(ChangeApplication.objects.filter(change_request=self.request).exists())

    def test_future_invoice_schedule_must_match_unissued_fixed_scope_balance(self):
        from django.core.exceptions import ValidationError
        from .models import ChangeApplication, FutureInvoiceScheduleItem
        from .services import apply_approved_change
        data = self.application_data(schedule_amount="9000.00")
        with self.assertRaisesMessage(ValidationError, "Future invoice amounts must total"):
            apply_approved_change(
                self.request,
                revised_scope=data["revised_scope"], revised_scope_amount=Decimal(data["revised_scope_amount"]),
                project_due_date=timezone.localdate() + timedelta(days=45),
                milestone_updates=json.loads(data["milestone_updates"]),
                future_invoice_schedule=json.loads(data["future_invoice_schedule"]),
                application_reference=data["application_reference"], confirmed=True,
            )
        self.project.agreement.refresh_from_db()
        self.old_schedule.refresh_from_db()
        self.assertEqual(self.project.agreement.scope_amount, Decimal("10000.00"))
        self.assertEqual(self.old_schedule.status, FutureInvoiceScheduleItem.Status.PLANNED)
        self.assertFalse(ChangeApplication.objects.filter(change_request=self.request).exists())

    def test_unapproved_change_cannot_be_applied(self):
        from django.core.exceptions import ValidationError
        from .services import apply_approved_change
        project, change, historical, planned, invoice, old_schedule = self.create_project_and_request(approved=False)
        with self.assertRaisesMessage(ValidationError, "Only a client-approved"):
            apply_approved_change(
                change, revised_scope="Unapproved", revised_scope_amount=Decimal("12000.00"),
                project_due_date=timezone.localdate() + timedelta(days=45), milestone_updates=[],
                future_invoice_schedule=[], application_reference="No approval", confirmed=True,
            )
        project.agreement.refresh_from_db()
        self.assertEqual(project.agreement.scope_amount, Decimal("10000.00"))


@override_settings(ALLOWED_HOSTS=["testserver"])
class IntakeDraftRecoveryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="intake-owner", password=_ISOLATED_TEST_PASSWORD)

    def setUp(self):
        self.client.login(username="intake-owner", password=_ISOLATED_TEST_PASSWORD)
        self.opportunity, _ = create_capture({
            "title": "Synthetic intake conflict fixture",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic requirement for intake concurrency tests.",
            "source_url": "https://source.example.test/intake-conflict",
            "source_text": "Synthetic text only; not a production client record.",
        })

    def intake_data(self, **overrides):
        data = {
            "base_updated_at": "",
            "contact_business": "Owner draft: discuss an inventory integration.",
            "assistance_category": "API integration",
            "challenge_outcome_users_stage": "Client wording needs confirmation.",
            "tools_features_integrations_examples": "Existing API details unknown.",
            "platforms_roles_admin": "Not yet stated.",
            "ai_automation_triggers_data": "Not applicable or unknown.",
            "issue_impact_repro_changes": "Not yet stated.",
            "timing_budget": "Budget unknown.",
            "engagement_decision_constraints": "Engagement model unknown.",
            "meeting_preferences": "Not yet stated.",
            "owner_interpretation": "Confirm decision process and API limits.",
        }
        data.update(overrides)
        return data

    def test_stale_draft_is_preserved_until_owner_reviews_and_resolves_conflict(self):
        intake_url = f"/opportunities/{self.opportunity.pk}/intake/"
        initial = self.client.get(intake_url)
        self.assertEqual(initial.status_code, 200)
        self.assertContains(initial, "data-intake-autosave")
        self.assertEqual(initial.context["form"]["base_updated_at"].value(), "")

        first_save = self.client.post(intake_url, self.intake_data())
        self.assertEqual(first_save.status_code, 302)
        brief = self.opportunity.discovery_briefs.get()
        stale_token = brief.updated_at.isoformat()

        DiscoveryBrief.objects.filter(pk=brief.pk).update(
            answers={"contact_business": "Newer server copy: inventory work is paused."},
            client_wording="Newer server copy: inventory work is paused.",
            updated_at=timezone.now() + timedelta(seconds=2),
        )
        current = DiscoveryBrief.objects.get(pk=brief.pk)
        stale_data = self.intake_data(
            base_updated_at=stale_token,
            contact_business="Older browser draft: start the inventory integration now.",
        )
        conflict = self.client.post(intake_url, stale_data)
        self.assertEqual(conflict.status_code, 200)
        self.assertContains(conflict, "Latest saved intake for comparison")
        self.assertContains(conflict, "Use my submitted draft after reviewing the saved copy")
        self.assertEqual(conflict.context["form"]["contact_business"].value(), stale_data["contact_business"])
        current.refresh_from_db()
        self.assertEqual(current.answers["contact_business"], "Newer server copy: inventory work is paused.")

        resolution = dict(
            stale_data,
            conflict_resolution_token=current.updated_at.isoformat(),
            resolve_conflict="yes",
        )
        resolved = self.client.post(intake_url, resolution)
        self.assertEqual(resolved.status_code, 302)
        current.refresh_from_db()
        self.assertEqual(current.answers["contact_business"], stale_data["contact_business"])
        self.assertEqual(current.owner_interpretation, stale_data["owner_interpretation"])

    def test_questionnaire_export_selects_topics_and_excludes_saved_or_internal_content(self):
        brief = DiscoveryBrief.objects.create(
            opportunity=self.opportunity,
            version=1,
            answers={"contact_business": "Saved private answer that is not questionnaire content."},
            client_wording="Saved private answer that is not questionnaire content.",
            owner_interpretation="Internal hypothesis that must never appear in the client export.",
        )
        intake_url = f"/opportunities/{self.opportunity.pk}/intake/"
        self.assertContains(self.client.get(intake_url), "Tailor a blank client questionnaire")
        export_url = f"/opportunities/{self.opportunity.pk}/questionnaire/"
        initial = self.client.get(export_url)
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(len(initial.context["form"]["sections"].value()), 10)

        selected = ["assistance_category", "timing_budget"]
        rendered = self.client.get(export_url, {"generate": "1", "sections": selected})
        self.assertEqual(rendered.status_code, 200)
        self.assertContains(rendered, "What kind of software development or technical assistance are you seeking?")
        self.assertContains(rendered, "what budget range and currency has been approved")
        self.assertNotContains(rendered, "Internal hypothesis")
        self.assertNotContains(rendered, "Saved private answer")
        self.assertNotContains(rendered, "Synthetic browser intake check")
        self.assertContains(rendered, "This questionnaire records no answers in ASCEND")

        exported = self.client.get(export_url, {"generate": "1", "format": "json", "sections": selected})
        payload = json.loads(exported.content)
        self.assertEqual([item["code"] for item in payload["sections"]], selected)
        self.assertNotIn("Internal hypothesis", exported.content.decode())
        self.assertNotIn("Saved private answer", exported.content.decode())
        self.assertEqual(brief.version, 1)

        empty = self.client.get(export_url, {"generate": "1"})
        self.assertEqual(empty.status_code, 200)
        self.assertContains(empty, "Choose at least one topic")
        self.assertFalse(empty.context["generated"])


@override_settings(ALLOWED_HOSTS=["testserver"])
class RecurringInvoiceDraftTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="billing-owner", password=_ISOLATED_TEST_PASSWORD)

    def setUp(self):
        self.client.login(username="billing-owner", password=_ISOLATED_TEST_PASSWORD)

    def create_retainer(self, *, next_billing_date, cadence="monthly", active=True):
        opportunity, _ = create_capture({
            "title": "Synthetic retainer draft test",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic test for owner-configured recurring drafts.",
            "source_url": "https://source.example.test/recurring-draft",
            "source_text": "Synthetic fixture only.",
        })
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(
            quote=quote,
            version=1,
            engagement_model=QuoteVersion.Engagement.RETAINER,
            currency="INR",
            billable_units=Decimal("1.00"),
            unit_label="month",
            target_rate=Decimal("12500.00"),
            included_hours=Decimal("15.00"),
            excess_hourly_rate=Decimal("900.00"),
        )
        agreement = Agreement.objects.create(
            quote_version=version,
            reference="Synthetic recurring agreement",
            effective_date=date(2026, 1, 1),
            approved_scope="Synthetic retainer support scope",
            approval_evidence="Synthetic test fixture",
            currency="INR",
            scope_amount=Decimal("12500.00"),
        )
        project, _created = create_project_for_agreement(agreement)
        tracking = RecurringEngagement.objects.create(
            agreement=agreement,
            amount=Decimal("12500.00"),
            currency="INR",
            cadence=cadence,
            included_hours=Decimal("15.00"),
            excess_hourly_rate=Decimal("900.00"),
            next_billing_date=next_billing_date,
            active=active,
        )
        return project, tracking

    def test_due_periods_create_only_draft_invoices_and_repeated_runs_are_idempotent(self):
        from .models import RecurringInvoiceDraft
        from .services import generate_recurring_invoice_drafts

        project, tracking = self.create_retainer(next_billing_date=date(2026, 1, 31))
        first = generate_recurring_invoice_drafts(as_of=date(2026, 4, 30))
        self.assertEqual([row["scheduled_for"] for row in first["created"]], [
            date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 28), date(2026, 4, 28),
        ])
        self.assertEqual(len(first["created"]), 4)
        self.assertEqual(Invoice.objects.filter(project=project).count(), 4)
        self.assertEqual(RecurringInvoiceDraft.objects.filter(recurring_engagement=tracking).count(), 4)
        for schedule in RecurringInvoiceDraft.objects.filter(recurring_engagement=tracking).select_related("invoice"):
            invoice = schedule.invoice
            self.assertEqual(invoice.status, Invoice.Status.DRAFT)
            self.assertIsNone(invoice.issue_date)
            self.assertIsNone(invoice.due_date)
            self.assertIsNone(invoice.issued_at)
            self.assertEqual((invoice.subtotal, invoice.tax_amount, invoice.total), (
                Decimal("12500.00"), Decimal("0.00"), Decimal("12500.00"),
            ))
            self.assertEqual(invoice.lines.count(), 1)
        tracking.refresh_from_db()
        self.assertEqual(tracking.next_billing_date, date(2026, 5, 28))

        second = generate_recurring_invoice_drafts(as_of=date(2026, 4, 30))
        self.assertEqual(second["created"], [])
        self.assertEqual(Invoice.objects.filter(project=project).count(), 4)

    def test_cadence_advancement_handles_calendar_boundaries_without_overflow(self):
        from .services import _advance_billing_date
        self.assertEqual(_advance_billing_date(date(2026, 1, 31), "monthly"), date(2026, 2, 28))
        self.assertEqual(_advance_billing_date(date(2026, 12, 31), "quarterly"), date(2027, 3, 31))
        self.assertEqual(_advance_billing_date(date(2024, 2, 29), "annual"), date(2025, 2, 28))

    def test_catchup_is_bounded_and_owner_action_requires_confirmation(self):
        from .services import generate_recurring_invoice_drafts
        project, tracking = self.create_retainer(next_billing_date=date(2026, 1, 1))
        bounded = generate_recurring_invoice_drafts(
            as_of=date(2026, 6, 30), recurring_engagement_ids=[tracking.pk], max_per_engagement=2,
        )
        self.assertEqual(len(bounded["created"]), 2)
        self.assertEqual(bounded["still_due"][0]["next_billing_date"], date(2026, 3, 1))

        RecurringEngagement.objects.filter(pk=tracking.pk).update(next_billing_date=timezone.localdate())
        url = f"/projects/{project.pk}/retainer/drafts/"
        unconfirmed = self.client.post(url, {})
        self.assertEqual(unconfirmed.status_code, 302)
        self.assertEqual(Invoice.objects.filter(project=project).count(), 2)
        confirmed = self.client.post(url, {"confirmed": "on"})
        self.assertEqual(confirmed.status_code, 302)
        self.assertEqual(Invoice.objects.filter(project=project).count(), 3)
        self.assertContains(self.client.get(f"/projects/{project.pk}/"), "Generated draft history")

    def test_inactive_or_not_yet_due_schedules_do_not_create_or_advance(self):
        from .services import generate_recurring_invoice_drafts
        project, tracking = self.create_retainer(next_billing_date=date(2027, 1, 1), active=False)
        result = generate_recurring_invoice_drafts(as_of=date(2026, 12, 31), recurring_engagement_ids=[tracking.pk])
        self.assertEqual(result["created"], [])
        self.assertEqual(Invoice.objects.filter(project=project).count(), 0)
        tracking.refresh_from_db()
        self.assertEqual(tracking.next_billing_date, date(2027, 1, 1))

    def test_management_command_creates_local_draft_only(self):
        project, tracking = self.create_retainer(next_billing_date=date(2026, 1, 1))
        output = StringIO()
        call_command("run_recurring_invoice_drafts", "--as-of", "2026-01-01", stdout=output)
        self.assertIn("Created 1 recurring invoice draft(s)", output.getvalue())
        invoice = Invoice.objects.get(project=project)
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)
        self.assertIsNone(invoice.issued_at)
        self.assertEqual(tracking.drafts.count(), 1)


class NativePDFDocumentsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="pdf-owner", password=_ISOLATED_TEST_PASSWORD)

    def setUp(self):
        self.client.login(username="pdf-owner", password=_ISOLATED_TEST_PASSWORD)
        self.profile = OwnerProfile.objects.create(
            user=get_user_model().objects.get(username="pdf-owner"),
            display_name="Synthetic Owner",
            legal_name="Synthetic Owner Legal",
            business_email="owner@example.test",
            business_address="Example Street, Test City",
            payment_instructions="Synthetic bank transfer instructions",
        )
        self.opportunity, self.quote_version, self.agreement, self.project, self.change, self.invoice, self.credit_note, self.payment = self.create_sources()

    def create_sources(self):
        from .models import Agreement, ChangeRequest, CreditNote, Invoice, InvoiceLine, Payment, Project

        opportunity, _created = create_capture({
            "title": "Synthetic Unicode API delivery",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic approved project for PDF acceptance tests.",
            "source_url": "https://example.test/synthetic-pdf",
            "source_text": "Synthetic source text only.",
            "company_name": "Café Example Labs",
        })
        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(
            quote=quote, version=1, currency="INR", engagement_model=QuoteVersion.Engagement.FIXED,
            client_objective="Deliver a Unicode-safe API integration.",
            observed_problem="Synthetic client context.", approach="Build and validate the integration.",
            deliverables="Django API, tests and operator notes.", acceptance_criteria="Owner-confirmed acceptance criteria.",
            billable_units=Decimal("5.00"), unit_label="hours", target_rate=Decimal("2500.00"),
            floor_amount=Decimal("500.00"), floor_override_reason="PRIVATE FLOOR - NEVER EXPORT",
            estimated_fees=Decimal("350.00"), fee_basis_note="PRIVATE FEE NOTE - NEVER EXPORT",
            estimated_direct_costs=Decimal("100.00"),
            client_costs=Decimal("250.00"), client_costs_note="Client-funded hosting plan",
            tax_amount=Decimal("0.00"), payment_schedule="50% advance, balance at handover.",
        )
        agreement = Agreement.objects.create(
            quote_version=version, reference="SYNTHETIC-AGREEMENT-1", effective_date=date(2026, 12, 1),
            approved_scope="Synthetic approved scope for PDF tests.", payment_terms="50% advance.",
            approval_evidence="Synthetic written approval reference.", currency="INR", scope_amount=Decimal("12500.00"),
        )
        project = Project.objects.create(agreement=agreement, status=Project.Status.COMPLETED, due_date=date(2026, 12, 6))
        change = ChangeRequest.objects.create(
            project=project, quote_version=version, title="Synthetic approved change",
            description="Add a documented API health endpoint.", schedule_impact="One additional delivery day.",
            price_impact=Decimal("1000.00"), status=ChangeRequest.Status.APPROVED,
            approval_evidence="Synthetic client decision reference.",
        )
        invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-PDF-INV-1", project=project,
            client_name_snapshot="Café Example Labs", client_address_snapshot="Client address from test fixture",
            owner_name_snapshot="Synthetic Owner Legal", owner_address_snapshot="Owner address from test fixture",
            owner_tax_registration_snapshot="TEST-TAX-1", payment_instructions_snapshot="Synthetic invoice payment instructions",
            currency="INR", subtotal=Decimal("12500.00"), tax_amount=Decimal("0.00"), total=Decimal("12500.00"),
            issue_date=date(2026, 12, 1), due_date=date(2026, 12, 15), status=Invoice.Status.ISSUED,
            issued_at=timezone.now(),
        )
        InvoiceLine.objects.create(invoice=invoice, description="Synthetic API implementation", quantity=Decimal("1.00"), unit_amount=Decimal("12500.00"), line_total=Decimal("12500.00"))
        credit_note = CreditNote.objects.create(invoice=invoice, reference="SYNTHETIC-CREDIT-1", amount=Decimal("500.00"), currency="INR", reason="Synthetic adjustment", status=CreditNote.Status.ISSUED, issued_on=date(2026, 12, 4))
        payment = Payment.objects.create(received_on=date(2026, 12, 3), amount=Decimal("6000.00"), currency="INR", reference="SYNTHETIC-RECEIPT-1", method="Bank transfer", fees=Decimal("0.00"))
        return opportunity, version, agreement, project, change, invoice, credit_note, payment

    def test_all_nine_document_types_finalize_and_reopen_with_exact_hashes(self):
        from io import BytesIO
        from hashlib import sha256
        from pypdf import PdfReader
        from .models import AcceptanceRecord, Milestone
        from .pdf_documents import finalize_document

        milestone = Milestone.objects.create(project=self.project, position=1, title="Synthetic completed milestone", deliverable="A completed sample deliverable", amount=Decimal("12500.00"), status=Milestone.Status.ACCEPTED)
        AcceptanceRecord.objects.create(milestone=milestone, result=AcceptanceRecord.Result.ACCEPTED, evidence="Synthetic acceptance evidence.", recorded_on=date(2026, 12, 5))
        sources = [
            (FinalizedDocument.Type.QUESTIONNAIRE, self.opportunity),
            (FinalizedDocument.Type.PROPOSAL, self.quote_version),
            (FinalizedDocument.Type.QUOTATION, self.quote_version),
            (FinalizedDocument.Type.STATEMENT_OF_WORK, self.agreement),
            (FinalizedDocument.Type.SCOPE_AMENDMENT, self.change),
            (FinalizedDocument.Type.HANDOVER, self.project),
            (FinalizedDocument.Type.INVOICE, self.invoice),
            (FinalizedDocument.Type.CREDIT_NOTE, self.credit_note),
            (FinalizedDocument.Type.PAYMENT_RECEIPT, self.payment),
        ]
        for document_type, source in sources:
            with self.subTest(document_type=document_type):
                document, created = finalize_document(document_type, source, self.profile)
                self.assertTrue(created)
                pdf_bytes = bytes(document.pdf_content)
                self.assertEqual(sha256(pdf_bytes).hexdigest(), document.pdf_sha256)
                reader = PdfReader(BytesIO(pdf_bytes), strict=True)
                self.assertGreaterEqual(len(reader.pages), 1)
                extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
                self.assertIn(document.document_reference, extracted)
                self.assertNotIn("PRIVATE FLOOR", extracted)
                self.assertNotIn("PRIVATE FEE NOTE", extracted)
        self.assertEqual(FinalizedDocument.objects.count(), 9)

    def test_exact_repeat_is_idempotent_and_source_revision_keeps_old_pdf_bytes(self):
        from hashlib import sha256
        from django.core.exceptions import ValidationError
        from .pdf_documents import finalize_document

        first, created = finalize_document(FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile)
        self.assertTrue(created)
        original_bytes = bytes(first.pdf_content)
        duplicate, created = finalize_document(FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile)
        self.assertFalse(created)
        self.assertEqual(duplicate.pk, first.pk)
        first.source_snapshot["title"] = "Tampered"
        with self.assertRaises(ValidationError):
            first.save()
        with self.assertRaises(ValidationError):
            first.delete()

        self.quote_version.deliverables = "Revised deliverables with a verified Unicode note: Café résumé."
        self.quote_version.save(update_fields=["deliverables", "updated_at"])
        second, created = finalize_document(FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile)
        self.assertTrue(created)
        self.assertEqual(second.revision, 2)
        first.refresh_from_db()
        self.assertEqual(bytes(first.pdf_content), original_bytes)
        self.assertEqual(sha256(original_bytes).hexdigest(), first.pdf_sha256)

    def test_authenticated_preview_confirmation_and_local_download(self):
        from pypdf import PdfReader
        from io import BytesIO

        preview_url = f"/documents/preview/quotation/{self.quote_version.pk}/"
        preview = self.client.get(preview_url)
        self.assertEqual(preview.status_code, 200)
        self.assertNotContains(preview, "PRIVATE FLOOR - NEVER EXPORT")
        self.assertEqual(FinalizedDocument.objects.count(), 0)
        rejected = self.client.post(preview_url, {"preview_snapshot_sha256": preview.context["snapshot_hash"]})
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(FinalizedDocument.objects.count(), 0)
        saved = self.client.post(preview_url, {
            "preview_snapshot_sha256": preview.context["snapshot_hash"], "confirmed": "on",
        })
        self.assertEqual(saved.status_code, 302)
        document = FinalizedDocument.objects.get(document_type=FinalizedDocument.Type.QUOTATION)
        detail = self.client.get(saved.url)
        self.assertEqual(detail.status_code, 200)
        downloaded = self.client.get(f"/documents/{document.pk}/pdf/")
        self.assertEqual(downloaded.status_code, 200)
        self.assertEqual(downloaded["Content-Type"], "application/pdf")
        self.assertIn("attachment", downloaded["Content-Disposition"])
        self.assertEqual(downloaded.content, bytes(document.pdf_content))
        inline = self.client.get(f"/documents/{document.pk}/pdf/?inline=1")
        self.assertIn("inline", inline["Content-Disposition"])
        self.assertEqual(len(PdfReader(BytesIO(inline.content)).pages), 1)

    def test_source_change_after_preview_requires_review_before_finalization(self):
        preview_url = f"/documents/preview/proposal/{self.quote_version.pk}/"
        preview = self.client.get(preview_url)
        self.quote_version.deliverables = "Changed after preview; synthetic revision needs owner review."
        self.quote_version.save(update_fields=["deliverables", "updated_at"])
        response = self.client.post(preview_url, {
            "preview_snapshot_sha256": preview.context["snapshot_hash"], "confirmed": "on",
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(FinalizedDocument.objects.count(), 0)
        self.assertContains(response, "changed after this preview", status_code=409)

    def test_source_change_during_pdf_render_requires_a_new_preview(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError
        from .pdf_documents import build_document_snapshot, document_snapshot_hash, finalize_document, get_document_source, render_document_pdf

        persisted = get_document_source(FinalizedDocument.Type.PROPOSAL, self.quote_version.pk)
        preview_hash = document_snapshot_hash(build_document_snapshot(FinalizedDocument.Type.PROPOSAL, persisted, self.profile))
        original_renderer = render_document_pdf

        def change_source_then_render(*args, **kwargs):
            QuoteVersion.objects.filter(pk=self.quote_version.pk).update(deliverables="Synthetic terms changed while rendering")
            return original_renderer(*args, **kwargs)

        with patch("workspace.pdf_documents.render_document_pdf", side_effect=change_source_then_render):
            with self.assertRaisesMessage(ValidationError, "changed while the PDF was rendering"):
                finalize_document(
                    FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile,
                    expected_source_hash=preview_hash,
                )
        self.assertEqual(FinalizedDocument.objects.count(), 0)

    def test_finalization_failures_leave_no_partial_document_and_preview_hash_is_enforced(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError
        from django.db import IntegrityError
        from .pdf_documents import build_document_snapshot, document_snapshot_hash, finalize_document, get_document_source

        persisted_quote = get_document_source(FinalizedDocument.Type.PROPOSAL, self.quote_version.pk)
        expected = document_snapshot_hash(build_document_snapshot(FinalizedDocument.Type.PROPOSAL, persisted_quote, self.profile))
        with patch("workspace.pdf_documents.render_document_pdf", side_effect=RuntimeError("synthetic renderer failure")):
            with self.assertRaises(RuntimeError):
                finalize_document(FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile)
        self.assertEqual(FinalizedDocument.objects.count(), 0)
        with patch("workspace.pdf_documents.FinalizedDocument.objects.create", side_effect=IntegrityError("synthetic persistence failure")):
            with self.assertRaises(IntegrityError):
                finalize_document(FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile)
        self.assertEqual(FinalizedDocument.objects.count(), 0)
        with self.assertRaises(ValidationError):
            finalize_document(
                FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile,
                expected_source_hash="0" * 64,
            )
        self.assertEqual(FinalizedDocument.objects.count(), 0)
        document, created = finalize_document(
            FinalizedDocument.Type.PROPOSAL, self.quote_version, self.profile,
            expected_source_hash=expected,
        )
        self.assertTrue(created)
        self.assertEqual(document.source_snapshot_sha256, expected)

    def test_currency_symbols_unicode_and_long_paginated_table(self):
        from io import BytesIO
        from pypdf import PdfReader
        from .pdf_documents import render_document_pdf

        expected = {"INR": "₹", "USD": "$", "EUR": "€"}
        for currency, symbol in expected.items():
            snapshot = {
                "title": "Unicode quotation", "currency": currency,
                "owner": {"name": "Synthetic Owner", "email": "", "address": ""},
                "client": {"name": "Café Example Labs", "contact": "", "address": ""},
                "sections": [{"heading": "Scope", "body": "Café résumé — API delivery. " + ("Detailed text for pagination. " * 30)}],
                "items": [], "amounts": [{"label": "Quoted total", "amount": "1200.50", "emphasis": True}],
                "milestones": [{"title": f"Phase {index}", "deliverable": "Unicode café output. " + ("Long deliverable detail. " * 18), "amount": "50.00", "due_date": "2026-12-20"} for index in range(60)],
                "notes": [],
            }
            data = render_document_pdf(snapshot, document_reference=f"ASC-{currency}-SYNTHETIC", revision=1, generated_at=timezone.now())
            reader = PdfReader(BytesIO(data), strict=True)
            extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
            self.assertGreater(len(reader.pages), 2)
            self.assertIn(symbol, extracted)
            self.assertIn("Café", extracted)
            self.assertIn("Phase 59", extracted)


@override_settings(ALLOWED_HOSTS=["testserver"])
class BusinessInsightsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        get_user_model().objects.create_user(username="insights-owner", password=_ISOLATED_TEST_PASSWORD)

    def setUp(self):
        self.client.login(username="insights-owner", password=_ISOLATED_TEST_PASSWORD)

    def test_empty_period_renders_explicit_empty_states_and_rejects_bad_dates_safely(self):
        today = timezone.localdate()
        response = self.client.get("/insights/", {"start": "not-a-date", "end": today.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Start date must use YYYY-MM-DD")
        self.assertContains(response, "No discovery or qualification activity is recorded")
        self.assertContains(response, "No contracts, invoices, receipts, refunds, fees or expenses")

    def test_recorded_activity_and_financial_measures_are_currency_separated(self):
        from hashlib import sha256
        from .models import (
            AcquisitionRankingConfig, DiscoveryCall, DiscoveryItem, DiscoverySourceConfig,
            Expense, InvoiceLine, PaymentAllocation, PaymentReversal, RecurringInvoiceDraft,
        )
        from .services import create_project_for_agreement

        today = timezone.localdate()
        opportunity, _ = create_capture({
            "title": "Synthetic analytics opportunity",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic test evidence only.",
            "source_url": "https://analytics.example.test/lead",
            "source_text": "Synthetic source text.",
            "company_name": "Synthetic Analytics Client",
        })
        Opportunity.objects.filter(pk=opportunity.pk).update(source_label="Owner alert email", stage=Opportunity.Stage.QUALIFIED)
        opportunity.refresh_from_db()
        source = DiscoverySourceConfig.objects.create(
            adapter_key="synthetic-analytics", name="Synthetic source",
            category=DiscoverySourceConfig.Category.LOCAL_IMPORT, acquisition_method="Isolated test fixture",
        )
        DiscoveryItem.objects.create(
            source=source, source_label_snapshot="Owner alert email", title="Synthetic discovery record",
            content_fingerprint=sha256(b"synthetic analytics record").hexdigest(),
            collected_at=timezone.now(), engagement_type=DiscoveryItem.EngagementType.CONTRACT,
        )
        Activity.objects.create(opportunity=opportunity, kind=Activity.Kind.STAGE, summary="Moved from Researching fit to Qualified")
        Activity.objects.create(opportunity=opportunity, kind=Activity.Kind.SENT, summary="Manually marked sent")
        Activity.objects.create(opportunity=opportunity, kind=Activity.Kind.REPLY, summary="Owner recorded a reply")
        DiscoveryCall.objects.create(opportunity=opportunity, scheduled_at=timezone.now() + timedelta(hours=1))

        quote = CommercialQuote.objects.create(opportunity=opportunity)
        version = QuoteVersion.objects.create(
            quote=quote, version=1, status=QuoteVersion.Status.ACCEPTED,
            engagement_model=QuoteVersion.Engagement.HOURLY, currency="EUR",
            billable_units=Decimal("10.00"), target_rate=Decimal("100.00"),
        )
        agreement = Agreement.objects.create(
            quote_version=version, reference="Synthetic EUR agreement", effective_date=today,
            approved_scope="Synthetic test scope", approval_evidence="Synthetic written approval",
            currency="EUR", scope_amount=Decimal("1000.00"),
        )
        project, _ = create_project_for_agreement(agreement)
        invoice = Invoice.objects.create(
            invoice_number="SYN-ANALYTICS-001", project=project,
            client_name_snapshot="Synthetic Analytics Client", owner_name_snapshot="Synthetic Owner",
            currency="EUR", subtotal=Decimal("1000.00"), tax_amount=Decimal("0.00"), total=Decimal("1000.00"),
            issue_date=today, due_date=today - timedelta(days=1), status=Invoice.Status.ISSUED, issued_at=timezone.now(),
        )
        InvoiceLine.objects.create(invoice=invoice, description="Synthetic delivery", quantity=1, unit_amount=1000, line_total=1000)
        payment = Payment.objects.create(received_on=today, amount=Decimal("400.00"), currency="EUR", fees=Decimal("8.00"), reference="SYN-ANALYTICS-PAYMENT")
        allocation = PaymentAllocation.objects.create(payment=payment, invoice=invoice, amount=Decimal("400.00"))
        PaymentReversal.objects.create(allocation=allocation, amount=Decimal("100.00"), reason="Synthetic test refund", reversed_on=today)
        old_payment = Payment.objects.create(
            received_on=today.replace(day=1) - timedelta(days=1), amount=Decimal("100.00"),
            currency="EUR", reference="SYN-ANALYTICS-OLD-PAYMENT",
        )
        old_allocation = PaymentAllocation.objects.create(payment=old_payment, invoice=invoice, amount=Decimal("100.00"))
        PaymentReversal.objects.create(allocation=old_allocation, amount=Decimal("50.00"), reason="Synthetic cross-period refund", reversed_on=today)
        Expense.objects.create(spent_on=today, description="Synthetic linked expense", amount=Decimal("50.00"), currency="EUR", project=project)
        WorkLog.objects.create(project=project, worked_on=today, description="Synthetic delivery hours", hours=Decimal("10.00"), billable=True, approved=True)
        recurring = RecurringEngagement.objects.create(
            agreement=agreement, amount=Decimal("300.00"), currency="EUR", cadence=RecurringEngagement.CADENCE_QUARTERLY,
            included_hours=Decimal("12.00"), next_billing_date=today + timedelta(days=30),
        )
        RecurringInvoiceDraft.objects.create(
            recurring_engagement=recurring, scheduled_for=today,
            amount_snapshot=Decimal("1000.00"), currency_snapshot="EUR", invoice=invoice,
        )
        AcquisitionRankingConfig.objects.create(weekly_capacity_hours=Decimal("30.00"))

        response = self.client.get("/insights/", {"start": today.replace(day=1).isoformat(), "end": today.isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["insights"]["acquisition"]["discovered"], 1)
        self.assertEqual(response.context["insights"]["acquisition"]["qualified"], 1)
        self.assertEqual(response.context["insights"]["finance"]["agreed"], {"EUR": Decimal("1000.00")})
        self.assertEqual(response.context["insights"]["finance"]["receipts"], {"EUR": Decimal("400.00")})
        self.assertEqual(response.context["insights"]["finance"]["refunds"], {"EUR": Decimal("150.00")})
        self.assertEqual(response.context["insights"]["finance"]["outstanding"], {"EUR": Decimal("650.00")})
        self.assertEqual(response.context["insights"]["finance"]["overdue"], {"EUR": Decimal("650.00")})
        self.assertEqual(response.context["insights"]["finance"]["effective_hourly"]["EUR"].quantize(Decimal("0.01")), Decimal("19.20"))
        self.assertEqual(response.context["insights"]["recurring"]["EUR"]["monthly_equivalent"], Decimal("100.00"))
        self.assertEqual(response.context["insights"]["recurring"]["EUR"]["invoiced"], Decimal("1000.00"))
        self.assertEqual(response.context["insights"]["recurring"]["EUR"]["collected"], Decimal("250.00"))
        self.assertEqual(response.context["insights"]["pricing"]["quote_history"][0]["amount"], "1000.00")
        self.assertEqual(response.context["insights"]["pricing"]["negotiated_differences"]["EUR"]["compared"], 1)
        self.assertEqual(response.context["insights"]["pricing"]["negotiated_differences"]["EUR"]["difference"], Decimal("0.00"))
        self.assertEqual(response.context["insights"]["capacity"]["known_recurring_hours_weekly"], Decimal("12.00") / Decimal("13"))
        self.assertContains(response, "No forecast or win probability is inferred")

    def test_matured_cohorts_match_replies_to_first_contact_and_deduplicate_repeat_sends(self):
        from .analytics import build_business_insights
        from .models import DiscoveryItem, QuoteVersion

        now = timezone.now()
        today = timezone.localdate()
        start, end = today - timedelta(days=100), today

        def captured(title, company, created_days_ago, source):
            opportunity, _ = create_capture({
                "title": title, "kind": Opportunity.Kind.ACTIVE_REQUEST,
                "requirement_summary": "Synthetic cohort evidence.",
                "source_url": f"https://cohort.example.test/{title.replace(' ', '-').lower()}",
                "source_text": "Synthetic cohort fixture.", "company_name": company,
            })
            Opportunity.objects.filter(pk=opportunity.pk).update(
                created_at=now - timedelta(days=created_days_ago), source_label=source,
            )
            return opportunity

        first = captured("First synthetic opportunity", "Synthetic Shared Prospect", 48, "Alert Alpha")
        repeat = captured("Second synthetic opportunity", "Synthetic Shared Prospect", 22, "Alert Alpha")
        unrelated = captured("Unrelated synthetic prospect", "Synthetic Other Prospect", 42, "Manual Search")
        recent = captured("Recent synthetic prospect", "Synthetic Recent Prospect", 5, "Manual Search")

        def sent(opportunity, days_ago):
            OutreachDraft.objects.create(
                opportunity=opportunity, body="Synthetic manually sent fixture.",
                status=OutreachDraft.Status.SENT, sent_at=now - timedelta(days=days_ago),
            )

        sent(first, 46)
        sent(repeat, 20)
        sent(repeat, 15)
        sent(unrelated, 40)
        sent(recent, 4)
        Activity.objects.create(
            opportunity=first, kind=Activity.Kind.REPLY, summary="Synthetic reply after first contact",
            occurred_at=now - timedelta(days=41),
        )
        Activity.objects.create(
            opportunity=unrelated, kind=Activity.Kind.REPLY, summary="Synthetic reply before first contact",
            occurred_at=now - timedelta(days=45),
        )

        response = build_business_insights(start, end)["acquisition"]
        cohort = response["cohorts"]["response"]
        self.assertEqual((cohort["numerator"], cohort["denominator"]), (1, 2))
        self.assertEqual(cohort["rate"], 50.0)
        self.assertEqual(cohort["immature_excluded"], 1)
        self.assertEqual(response["unique_sent"], 3)
        self.assertEqual(response["replies"], 2)

        # A reply unrelated to the first-contact observation window must not inflate the cohort.
        Activity.objects.filter(opportunity=first, kind=Activity.Kind.REPLY).update(occurred_at=now - timedelta(days=80))
        no_matched_reply = build_business_insights(start, end)["acquisition"]["cohorts"]["response"]
        self.assertEqual((no_matched_reply["numerator"], no_matched_reply["denominator"]), (0, 2))

        # Each unique prospect contributes once even when more than one opportunity is recorded.
        self.assertEqual(repeat.company_id, first.company_id)

    def test_direct_qualified_promotions_reconcile_source_totals_and_cohort_outcomes(self):
        from hashlib import sha256
        from .analytics import build_business_insights
        from .models import DiscoveryItem

        now = timezone.now()
        today = timezone.localdate()
        start, end = today - timedelta(days=70), today
        first, _ = create_capture({
            "title": "Synthetic direct-qualified lead", "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic direct promotion.", "source_url": "https://qualified.example.test/first",
            "source_text": "Synthetic first record.", "company_name": "Synthetic Qualified One",
        })
        second, _ = create_capture({
            "title": "Synthetic transitioned lead", "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic stage transition.", "source_url": "https://qualified.example.test/second",
            "source_text": "Synthetic second record.", "company_name": "Synthetic Qualified Two",
        })
        recent, _ = create_capture({
            "title": "Synthetic recent lead", "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic immature lead.", "source_url": "https://qualified.example.test/recent",
            "source_text": "Synthetic recent record.", "company_name": "Synthetic Qualified Three",
        })
        for opportunity, days, source in [(first, 50, "Alert A"), (second, 45, "Alert B"), (recent, 4, "Alert A")]:
            Opportunity.objects.filter(pk=opportunity.pk).update(created_at=now - timedelta(days=days), source_label=source)
        Activity.objects.create(
            opportunity=first, kind=Activity.Kind.CAPTURED, summary="Owner promoted from discovery inbox",
            details="Discovery item #1; initial stage: Qualified.", occurred_at=now - timedelta(days=49),
        )
        Activity.objects.create(
            opportunity=second, kind=Activity.Kind.STAGE, summary="Moved from Researching fit to Qualified",
            occurred_at=now - timedelta(days=44),
        )
        Activity.objects.create(
            opportunity=recent, kind=Activity.Kind.CAPTURED, summary="Owner promoted from discovery inbox",
            details="Discovery item #2; initial stage: Qualified.", occurred_at=now - timedelta(days=3),
        )
        fingerprint = sha256(b"synthetic duplicate item").hexdigest()
        DiscoveryItem.objects.create(
            title="Synthetic discovery duplicate one", content_fingerprint=fingerprint,
            normalized_url="https://qualified.example.test/source", source_url="https://qualified.example.test/source",
            source_label_snapshot="Alert A", collected_at=now - timedelta(days=50),
        )
        DiscoveryItem.objects.create(
            title="Synthetic discovery duplicate two", content_fingerprint=sha256(b"different fixture hash").hexdigest(),
            normalized_url="https://qualified.example.test/source", source_url="https://qualified.example.test/source",
            source_label_snapshot="Alert B", collected_at=now - timedelta(days=2),
        )
        insights = build_business_insights(start, end)
        acquisition = insights["acquisition"]
        self.assertEqual(acquisition["qualified"], 3)
        self.assertEqual(sum(row["qualified"] for row in insights["sources"]), acquisition["qualified"])
        self.assertEqual(acquisition["discovered"], 1)
        cohort = acquisition["cohorts"]["discovery_to_qualification"]
        self.assertEqual((cohort["numerator"], cohort["denominator"], cohort["immature_excluded"]), (2, 2, 1))
        self.assertIsNone(build_business_insights(today, today - timedelta(days=1))["acquisition"]["cohorts"]["response"]["rate"])

    def test_proposal_acceptance_uses_sent_cohort_and_agreement_timestamp(self):
        from .analytics import build_business_insights
        from .models import CommercialQuote, QuoteVersion

        now = timezone.now()
        today = timezone.localdate()
        start, end = today - timedelta(days=160), today
        opportunities = []
        for index, days_ago in enumerate((130, 120, 5), start=1):
            opportunity, _ = create_capture({
                "title": f"Synthetic proposal cohort {index}", "kind": Opportunity.Kind.ACTIVE_REQUEST,
                "requirement_summary": "Synthetic proposal cohort.",
                "source_url": f"https://proposal-cohort.example.test/{index}",
                "source_text": "Synthetic fixture.", "company_name": f"Synthetic Proposal Client {index}",
            })
            Opportunity.objects.filter(pk=opportunity.pk).update(created_at=now - timedelta(days=days_ago))
            Activity.objects.create(
                opportunity=opportunity, kind=Activity.Kind.STAGE,
                summary="Moved from Researching fit to Qualified",
                occurred_at=now - timedelta(days=days_ago - 2),
            )
            opportunities.append(opportunity)

        versions = []
        for index, (opportunity, sent_days) in enumerate(zip(opportunities, (115, 100, 3)), start=1):
            quote = CommercialQuote.objects.create(opportunity=opportunity)
            version = QuoteVersion.objects.create(
                quote=quote, version=1, status=QuoteVersion.Status.ACCEPTED if index == 1 else QuoteVersion.Status.SENT,
                currency="INR", billable_units=Decimal("1.00"), target_rate=Decimal("1000.00"),
                sent_at=now - timedelta(days=sent_days),
            )
            QuoteVersion.objects.filter(pk=version.pk).update(created_at=now - timedelta(days=sent_days))
            versions.append(version)
        accepted = Agreement.objects.create(
            quote_version=versions[0], reference="Synthetic accepted proposal cohort",
            effective_date=today - timedelta(days=80), approved_scope="Synthetic scope",
            approval_evidence="Synthetic written evidence", currency="INR", scope_amount=Decimal("1000.00"),
        )
        Agreement.objects.filter(pk=accepted.pk).update(created_at=now - timedelta(days=80))

        acquisition = build_business_insights(start, end)["acquisition"]
        proposal = acquisition["cohorts"]["proposal_acceptance"]
        self.assertEqual((proposal["numerator"], proposal["denominator"], proposal["immature_excluded"]), (1, 2, 1))
        self.assertEqual(proposal["rate"], 50.0)
        lead = acquisition["cohorts"]["lead_to_client"]
        self.assertEqual((lead["numerator"], lead["denominator"], lead["immature_excluded"]), (1, 2, 1))

    def test_repeat_client_and_agreed_value_do_not_restate_earlier_agreements(self):
        from .analytics import build_business_insights
        from .models import ChangeApplication, ChangeRequest, CommercialQuote, Project, QuoteVersion

        today = timezone.localdate()
        now = timezone.now()
        first, _ = create_capture({
            "title": "Synthetic first contract", "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic agreement history.", "source_url": "https://repeat.example.test/first",
            "source_text": "Synthetic first record.", "company_name": "Synthetic Repeat Client",
        })
        second, _ = create_capture({
            "title": "Synthetic second contract", "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic agreement history.", "source_url": "https://repeat.example.test/second",
            "source_text": "Synthetic second record.", "company_name": "Synthetic Repeat Client",
        })
        agreements = []
        for index, (opportunity, amount) in enumerate(((first, "1000.00"), (second, "2000.00")), start=1):
            quote = CommercialQuote.objects.create(opportunity=opportunity)
            version = QuoteVersion.objects.create(
                quote=quote, version=1, currency="INR", billable_units=Decimal("1.00"),
                target_rate=Decimal(amount),
            )
            agreement = Agreement.objects.create(
                quote_version=version, reference=f"Synthetic repeat agreement {index}",
                effective_date=today, approved_scope="Synthetic scope", approval_evidence="Synthetic evidence",
                currency="INR", scope_amount=Decimal(amount),
            )
            agreements.append(agreement)
        Agreement.objects.filter(pk=agreements[0].pk).update(created_at=now - timedelta(days=100), scope_amount=Decimal("1500.00"))
        Agreement.objects.filter(pk=agreements[1].pk).update(created_at=now - timedelta(days=1))
        project = Project.objects.create(agreement=agreements[0])
        change = ChangeRequest.objects.create(
            project=project, title="Synthetic approved amendment", description="Synthetic scope change",
            status=ChangeRequest.Status.APPROVED,
        )
        ChangeApplication.objects.create(
            change_request=change, application_reference="Synthetic amendment history",
            before_snapshot={"agreement": {"scope_amount": "1000.00"}},
            after_snapshot={"agreement": {"scope_amount": "1500.00"}},
            applied_at=now - timedelta(days=20),
        )

        first_period = build_business_insights(today - timedelta(days=110), today - timedelta(days=90))
        self.assertEqual(first_period["finance"]["agreed"], {"INR": Decimal("1000.00")})
        self.assertEqual(first_period["finance"]["repeat_client_revenue"], {})
        second_period = build_business_insights(today - timedelta(days=5), today)
        self.assertEqual(second_period["finance"]["agreed"], {"INR": Decimal("2000.00")})
        self.assertEqual(second_period["finance"]["repeat_client_revenue"], {"INR": Decimal("2000.00")})


class CommercialModelAcceptanceTests(TestCase):
    def setUp(self):
        opportunity, _ = create_capture({
            "title": "Synthetic commercial acceptance fixture",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic test only.",
            "source_url": "https://commercial.example.test/scope",
            "source_text": "Synthetic test fixture.",
            "company_name": "Synthetic Commercial Client",
        })
        self.opportunity = opportunity

    def _version(self, *, model, version=1, currency="INR", **kwargs):
        quote = CommercialQuote.objects.create(opportunity=self.opportunity)
        defaults = {
            "quote": quote,
            "version": version,
            "engagement_model": model,
            "currency": currency,
            "billable_units": Decimal("1.00"),
            "unit_label": "unit",
            "hours_per_unit": Decimal("1.00"),
            "preparation_hours": Decimal("0.00"),
            "target_rate": Decimal("100.00"),
        }
        defaults.update(kwargs)
        return QuoteVersion.objects.create(**defaults)

    def test_fixed_hourly_daily_training_and_retainer_value_and_effective_rate(self):
        fixed = self._version(
            model=QuoteVersion.Engagement.FIXED, currency="EUR", billable_units=Decimal("1.00"),
            target_rate=Decimal("0.05"), contingency_percent=Decimal("10.00"), discount_amount=Decimal("0.01"),
            client_costs=Decimal("3.33"), tax_amount=Decimal("1.11"), preparation_hours=Decimal("1.00"),
        )
        self.assertEqual(fixed.labour_value, Decimal("0.05"))
        self.assertEqual(fixed.contingency_value, Decimal("0.01"))
        self.assertEqual(fixed.subtotal, Decimal("0.05"))
        self.assertEqual(fixed.quoted_total, Decimal("4.49"))
        self.assertEqual(fixed.effective_hourly_rate, Decimal("0.03"))

        hourly = self._version(
            model=QuoteVersion.Engagement.HOURLY, currency="USD", billable_units=Decimal("12.00"),
            target_rate=Decimal("80.00"), preparation_hours=Decimal("2.00"),
        )
        self.assertEqual(hourly.quoted_total, Decimal("960.00"))
        self.assertEqual(hourly.effective_hourly_rate, Decimal("68.57"))

        daily = self._version(
            model=QuoteVersion.Engagement.DAY, version=2, billable_units=Decimal("3.00"),
            unit_label="day", hours_per_unit=Decimal("8.00"), target_rate=Decimal("500.00"),
            preparation_hours=Decimal("4.00"),
        )
        self.assertEqual(daily.quoted_total, Decimal("1500.00"))
        self.assertEqual(daily.effective_hourly_rate, Decimal("53.57"))

        training = self._version(
            model=QuoteVersion.Engagement.TRAINING, version=3, currency="EUR", billable_units=Decimal("3.00"),
            unit_label="session", hours_per_unit=Decimal("2.50"), target_rate=Decimal("2000.00"),
            training_sessions=3, training_session_hours=Decimal("2.50"), preparation_hours=Decimal("5.00"),
        )
        self.assertEqual(training.quoted_total, Decimal("6000.00"))
        self.assertEqual(training.effective_hourly_rate, Decimal("480.00"))

        retainer = self._version(
            model=QuoteVersion.Engagement.RETAINER, version=4, currency="INR", billable_units=Decimal("1.00"),
            unit_label="month", target_rate=Decimal("15000.00"), included_hours=Decimal("20.00"),
            preparation_hours=Decimal("2.00"),
        )
        self.assertEqual(retainer.quoted_total, Decimal("15000.00"))
        self.assertEqual(retainer.effective_hourly_rate, Decimal("681.82"))

    def test_monthly_quarterly_and_annual_recurring_values_keep_currency_separate(self):
        from .models import RecurringEngagement

        expected = [("monthly", "INR", "12000.00"), ("quarterly", "USD", "3000.00"), ("annual", "EUR", "24000.00")]
        for index, (cadence, currency, amount) in enumerate(expected, start=1):
            version = self._version(
                model=QuoteVersion.Engagement.RETAINER, version=10 + index, currency=currency,
                billable_units=Decimal("1.00"), unit_label="month", target_rate=Decimal(amount),
                included_hours=Decimal("12.00"),
            )
            agreement = Agreement.objects.create(
                quote_version=version, reference=f"Synthetic {cadence} {index}", effective_date=timezone.localdate(),
                approved_scope=f"Synthetic {cadence} scope", approval_evidence="Synthetic written approval",
                currency=currency, scope_amount=Decimal(amount),
            )
            engagement = RecurringEngagement.objects.create(
                agreement=agreement, amount=Decimal(amount), currency=currency, cadence=cadence,
                included_hours=Decimal("12.00"), next_billing_date=timezone.localdate() + timedelta(days=30),
            )
            self.assertEqual(engagement.currency, currency)
            self.assertEqual(engagement.amount, Decimal(amount))


class TrainingAndDocumentLifecycleTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user(username="training-owner", password=_ISOLATED_TEST_PASSWORD)
        self.client.login(username="training-owner", password=_ISOLATED_TEST_PASSWORD)
        self.opportunity, _ = create_capture({
            "title": "Synthetic training delivery",
            "kind": Opportunity.Kind.ACTIVE_REQUEST,
            "requirement_summary": "Synthetic training agreement fixture.",
            "source_url": "https://training.example.test/request",
            "source_text": "Synthetic test data only.",
            "company_name": "Synthetic Training Client",
        })
        quote = CommercialQuote.objects.create(opportunity=self.opportunity)
        self.version = QuoteVersion.objects.create(
            quote=quote, version=1, engagement_model=QuoteVersion.Engagement.TRAINING,
            currency="INR", training_sessions=2, training_session_hours=Decimal("2.00"),
            billable_units=Decimal("2.00"), unit_label="session", hours_per_unit=Decimal("2.00"),
            target_rate=Decimal("2500.00"), deliverables="Synthetic Python training curriculum",
        )
        self.agreement = Agreement.objects.create(
            quote_version=self.version, reference="SYNTHETIC-TRAINING-AGREEMENT",
            effective_date=timezone.localdate(), approved_scope="Two Python training sessions",
            approval_evidence="Synthetic approval fixture", currency="INR", scope_amount=Decimal("5000.00"),
        )
        from .models import TrainingEngagement
        self.engagement = TrainingEngagement.objects.create(
            agreement=self.agreement, curriculum_reference="Python APIs and testing",
            contracted_sessions=2, session_duration_minutes=120,
            rate_per_session=Decimal("2500.00"), currency="INR",
            rate_terms_confirmed=True, contracted_slot_amounts={"1": "2500.00", "2": "2500.00"},
        )
        self.project = Project.objects.create(agreement=self.agreement, status=Project.Status.ACTIVE)

    def test_training_schedule_reschedule_completion_and_idempotent_billing(self):
        from .models import TrainingSession
        from .services import (
            add_completed_training_sessions_to_invoice, cancel_training_session,
            complete_training_session, reschedule_training_session,
            schedule_training_session,
        )
        from django.core.exceptions import ValidationError

        first = schedule_training_session(
            self.engagement, scheduled_at=timezone.now() + timedelta(days=2),
            preparation_hours=Decimal("1.50"),
        )
        rescheduled = reschedule_training_session(
            first, scheduled_at=timezone.now() + timedelta(days=3),
            reason="Synthetic client schedule change",
        )
        first.refresh_from_db()
        self.assertEqual(first.status, TrainingSession.Status.RESCHEDULED)
        self.assertEqual(rescheduled.rescheduled_from_id, first.pk)
        self.assertEqual(self.engagement.__class__.objects.get(pk=self.engagement.pk).reserved_contracted_sessions, 1)
        completed = complete_training_session(
            rescheduled, actual_duration_minutes=115, preparation_hours=Decimal("2.00"),
            owner_notes="Preparation recorded separately from teaching.",
        )
        self.assertEqual(completed.actual_duration_minutes, 115)
        self.assertEqual(completed.preparation_hours, Decimal("2.00"))
        self.assertEqual(self.engagement.__class__.objects.get(pk=self.engagement.pk).remaining_contracted_sessions, 1)

        second = schedule_training_session(self.engagement, scheduled_at=timezone.now() + timedelta(days=5))
        cancel_training_session(second, reason="Synthetic cancellation")
        self.engagement.rate_per_session = Decimal("9999.00")
        self.engagement.save(update_fields=["rate_per_session", "updated_at"])
        draft = Invoice.objects.create(
            invoice_number="SYNTHETIC-TRAINING-DRAFT", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("0.00"), tax_amount=Decimal("0.00"), total=Decimal("0.00"),
        )
        count, amount = add_completed_training_sessions_to_invoice(self.engagement, draft)
        self.assertEqual((count, amount), (1, Decimal("2500.00")))
        draft.refresh_from_db()
        self.assertEqual(draft.total, Decimal("2500.00"))
        self.assertEqual(draft.lines.filter(training_session=completed).count(), 1)
        self.assertEqual(self.client.get(f"/invoices/{draft.pk}/").status_code, 200)
        with self.assertRaises(ValidationError):
            add_completed_training_sessions_to_invoice(self.engagement, draft)
        self.assertEqual(draft.lines.count(), 1)

    def test_training_agreement_uses_explicit_contract_rate_and_discounted_allocations(self):
        from django.core.exceptions import ValidationError
        from .pdf_documents import finalize_document
        from .services import create_agreement, create_project_for_agreement, mark_quote_version_sent, schedule_training_session, complete_training_session, add_completed_training_sessions_to_invoice
        from .services import transition_opportunity
        from .models import Opportunity

        transition_opportunity(self.opportunity, Opportunity.Stage.QUALIFIED, reason="Synthetic acquisition review completed.")

        quote = CommercialQuote.objects.create(opportunity=self.opportunity)
        version = QuoteVersion.objects.create(
            quote=quote, version=1, engagement_model=QuoteVersion.Engagement.TRAINING,
            currency="INR", training_sessions=2, training_session_hours=Decimal("2.00"),
            billable_units=Decimal("2.00"), unit_label="session", hours_per_unit=Decimal("2.00"),
            target_rate=Decimal("2500.00"), deliverables="Synthetic negotiated training curriculum",
        )
        document, _ = finalize_document(FinalizedDocument.Type.PROPOSAL, version)
        mark_quote_version_sent(version, document=document, sent_reference="Synthetic manual send", confirmed=True)
        with self.assertRaisesMessage(ValidationError, "explicitly confirm"):
            create_agreement(
                version, reference="SYNTHETIC-TRAINING-AGREEMENT-2", effective_date=timezone.localdate(),
                approved_scope="Two contracted training sessions", payment_terms="Net 14",
                approval_evidence="Synthetic written approval", scope_amount=Decimal("3600.00"), currency="INR",
                negotiated_amount_reason="Synthetic negotiated discount", accepted_document=document,
                training_rate_per_session=Decimal("2000.00"),
                training_rate_reconciliation_evidence="Client-approved 400 INR discount across the two sessions.",
                training_terms_confirmed=False,
            )
        agreement = create_agreement(
            version, reference="SYNTHETIC-TRAINING-AGREEMENT-2", effective_date=timezone.localdate(),
            approved_scope="Two contracted training sessions", payment_terms="Net 14",
            approval_evidence="Synthetic written approval", scope_amount=Decimal("3600.00"), currency="INR",
            negotiated_amount_reason="Synthetic negotiated discount", accepted_document=document,
            training_rate_per_session=Decimal("2000.00"),
            training_rate_reconciliation_evidence="Client-approved 400 INR discount across the two sessions.",
            training_terms_confirmed=True,
        )
        engagement = agreement.training_engagement
        self.assertEqual(engagement.rate_per_session, Decimal("2000.00"))
        self.assertNotEqual(engagement.rate_per_session, version.target_rate)
        self.assertEqual(engagement.negotiated_discount_total, Decimal("400.00"))
        self.assertEqual(sum(Decimal(value) for value in engagement.contracted_slot_amounts.values()), Decimal("3600.00"))
        project, _ = create_project_for_agreement(agreement)
        session = schedule_training_session(engagement, scheduled_at=timezone.now() + timedelta(days=1))
        self.assertEqual(session.billable_amount, Decimal("1800.00"))
        complete_training_session(session, actual_duration_minutes=120, preparation_hours=Decimal("0.50"))
        invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-NEGOTIATED-TRAINING", project=project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("0.00"), tax_amount=Decimal("0.00"), total=Decimal("0.00"),
        )
        count, total = add_completed_training_sessions_to_invoice(engagement, invoice)
        self.assertEqual((count, total), (1, Decimal("1800.00")))
        self.assertEqual(invoice.lines.get().unit_amount, Decimal("1800.00"))

    def test_training_additional_session_requires_and_uses_its_explicit_rate(self):
        from django.core.exceptions import ValidationError
        from .models import TrainingSession
        from .services import schedule_training_session, complete_training_session, add_completed_training_sessions_to_invoice

        with self.assertRaisesMessage(ValidationError, "explicitly approved positive rate"):
            schedule_training_session(
                self.engagement, scheduled_at=timezone.now() + timedelta(days=1),
                additional_approved=True, approval_evidence="Synthetic approval evidence",
            )
        # Consume the entire contracted amount first. An separately approved
        # additional session must remain billable outside that allocation.
        contracted_invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-CONTRACTED-TRAINING-FULL", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("5000.00"), tax_amount=Decimal("0.00"), total=Decimal("5000.00"),
            status=Invoice.Status.ISSUED,
        )
        for slot in (1, 2):
            contracted = TrainingSession.objects.create(
                engagement=self.engagement, session_number=slot, contract_slot=slot,
                status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
                actual_duration_minutes=120, rate_snapshot=Decimal("2500.00"),
                billable_amount=Decimal("2500.00"), currency_snapshot="INR",
            )
            InvoiceLine.objects.create(
                invoice=contracted_invoice, training_session=contracted,
                description=f"Synthetic contracted training session {slot}",
                quantity=Decimal("1.00"), unit_amount=Decimal("2500.00"), line_total=Decimal("2500.00"),
            )
        session = schedule_training_session(
            self.engagement, scheduled_at=timezone.now() + timedelta(days=1),
            additional_approved=True, approval_evidence="Synthetic approval evidence",
            rate_per_session=Decimal("3200.00"),
        )
        complete_training_session(session, actual_duration_minutes=120, preparation_hours=Decimal("1.00"))
        invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-EXTRA-TRAINING", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("0.00"), tax_amount=Decimal("0.00"), total=Decimal("0.00"),
        )
        count, amount = add_completed_training_sessions_to_invoice(self.engagement, invoice)
        self.assertEqual((count, amount), (1, Decimal("3200.00")))
        self.assertEqual(invoice.lines.get(training_session=session).unit_amount, Decimal("3200.00"))

    def test_contractual_training_aggregate_is_checked_when_billing_multiple_reconciled_sessions(self):
        from django.core.exceptions import ValidationError
        from django.db.models import Sum
        from .models import TrainingSession
        from .services import add_completed_training_sessions_to_invoice

        self.agreement.scope_amount = Decimal("10000.00")
        self.agreement.save(update_fields=["scope_amount", "updated_at"])
        self.engagement.contracted_sessions = 3
        self.engagement.save(update_fields=["contracted_sessions", "updated_at"])
        previous = TrainingSession.objects.create(
            engagement=self.engagement, session_number=1, contract_slot=1,
            status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
            actual_duration_minutes=120, rate_snapshot=Decimal("8000.00"),
            billable_amount=Decimal("8000.00"), currency_snapshot="INR",
        )
        prior_invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-TRAINING-PRIOR-8000", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("8000.00"), tax_amount=Decimal("0.00"), total=Decimal("8000.00"),
            status=Invoice.Status.ISSUED,
        )
        InvoiceLine.objects.create(
            invoice=prior_invoice, training_session=previous, description="Prior contracted sessions",
            quantity=Decimal("1.00"), unit_amount=Decimal("8000.00"), line_total=Decimal("8000.00"),
        )
        for slot in (2, 3):
            TrainingSession.objects.create(
                engagement=self.engagement, session_number=slot, contract_slot=slot,
                status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
                actual_duration_minutes=120, rate_snapshot=Decimal("1500.00"),
                billable_amount=Decimal("1500.00"), currency_snapshot="INR",
                owner_notes="Owner-confirmed historical allocation fixture.",
            )
        draft = Invoice.objects.create(
            invoice_number="SYNTHETIC-TRAINING-OVER-ALLOCATION", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("125.00"), tax_amount=Decimal("0.00"), total=Decimal("125.00"),
        )

        with self.assertRaisesMessage(ValidationError, "would exceed the contracted training amount"):
            add_completed_training_sessions_to_invoice(self.engagement, draft)

        draft.refresh_from_db()
        self.assertEqual(draft.total, Decimal("125.00"))
        self.assertFalse(draft.lines.exists())
        self.assertEqual(
            InvoiceLine.objects.filter(training_session__engagement=self.engagement).aggregate(total=Sum("line_total"))["total"],
            Decimal("8000.00"),
        )

    def test_training_reconciliation_counts_other_unbilled_allocations_and_never_rewrites_snapshot(self):
        from django.core.exceptions import ValidationError
        from .models import TrainingSession
        from .services import reconcile_training_session_billing

        self.agreement.scope_amount = Decimal("10000.00")
        self.agreement.save(update_fields=["scope_amount", "updated_at"])
        self.engagement.contracted_sessions = 3
        self.engagement.save(update_fields=["contracted_sessions", "updated_at"])
        previous = TrainingSession.objects.create(
            engagement=self.engagement, session_number=1, contract_slot=1,
            status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
            actual_duration_minutes=120, rate_snapshot=Decimal("8000.00"),
            billable_amount=Decimal("8000.00"), currency_snapshot="INR",
        )
        prior_invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-TRAINING-RECONCILE-PRIOR", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("8000.00"), tax_amount=Decimal("0.00"), total=Decimal("8000.00"),
        )
        InvoiceLine.objects.create(
            invoice=prior_invoice, training_session=previous, description="Prior contracted allocation",
            quantity=Decimal("1.00"), unit_amount=Decimal("8000.00"), line_total=Decimal("8000.00"),
        )
        verified = TrainingSession.objects.create(
            engagement=self.engagement, session_number=2, contract_slot=2,
            status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
            actual_duration_minutes=120, rate_snapshot=Decimal("2500.00"),
            billable_amount=Decimal("1500.00"), currency_snapshot="INR",
            owner_notes="Billing reconciliation: original client-approved evidence.",
        )
        pending = TrainingSession.objects.create(
            engagement=self.engagement, session_number=3, contract_slot=3,
            status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
            actual_duration_minutes=120,
        )

        with self.assertRaisesMessage(ValidationError, "already has a billing snapshot"):
            reconcile_training_session_billing(
                verified, rate_per_session=Decimal("2500.00"), billable_amount=Decimal("2500.00"),
                evidence="Attempted silent correction must be rejected.", confirmed=True,
            )
        with self.assertRaisesMessage(ValidationError, "exceed the training agreement amount"):
            reconcile_training_session_billing(
                pending, rate_per_session=Decimal("1500.00"), billable_amount=Decimal("1500.00"),
                evidence="A second contracted allocation would exceed the remaining amount.", confirmed=True,
            )

        verified.refresh_from_db()
        self.assertEqual(verified.rate_snapshot, Decimal("2500.00"))
        self.assertEqual(verified.billable_amount, Decimal("1500.00"))
        self.assertIn("original client-approved evidence", verified.owner_notes)
        pending.refresh_from_db()
        self.assertIsNone(pending.billable_amount)

    def test_training_slot_rounding_reconciles_exactly_to_agreement_amount(self):
        from .services import _training_amount_slots
        amounts = _training_amount_slots(Decimal("4999.99"), 2)
        self.assertEqual(amounts, {"1": "2500.00", "2": "2499.99"})
        self.assertEqual(sum(Decimal(value) for value in amounts.values()), Decimal("4999.99"))

    def test_historical_training_session_requires_explicit_owner_reconciliation(self):
        from django.core.exceptions import ValidationError
        from .forms import TrainingEngagementForm
        from .models import TrainingSession
        from .services import add_completed_training_sessions_to_invoice, reconcile_training_session_billing

        self.engagement.rate_terms_confirmed = False
        self.engagement.contracted_slot_amounts = {}
        self.engagement.save(update_fields=["rate_terms_confirmed", "contracted_slot_amounts", "updated_at"])
        self.assertContains(self.client.get(f"/projects/{self.project.pk}/"), "historical rate requires verification")
        self.assertContains(self.client.get(f"/projects/{self.project.pk}/"), "Owner-confirmed contractual rate per session")
        legacy_session = TrainingSession.objects.create(
            engagement=self.engagement, session_number=1, contract_slot=1,
            status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
            actual_duration_minutes=120,
        )
        invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-LEGACY-TRAINING", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("0.00"), tax_amount=Decimal("0.00"), total=Decimal("0.00"),
        )
        with self.assertRaisesMessage(ValidationError, "unverified"):
            add_completed_training_sessions_to_invoice(self.engagement, invoice)

        form = TrainingEngagementForm({
            "curriculum_reference": "Synthetic reviewed Python curriculum",
            "rate_per_session": "2500.00",
            "rate_confirmation_evidence": "Synthetic signed agreement confirms INR 2500 per session.",
        }, instance=self.engagement)
        self.assertTrue(form.is_valid(), form.errors)
        self.engagement = form.save()
        reconcile_training_session_billing(
            legacy_session, rate_per_session=Decimal("2500.00"),
            billable_amount=Decimal("2500.00"),
            evidence="Synthetic signed agreement and completed-session record confirm this amount.",
            confirmed=True,
        )
        count, amount = add_completed_training_sessions_to_invoice(self.engagement, invoice)
        self.assertEqual((count, amount), (1, Decimal("2500.00")))

    def test_approved_training_amendment_revises_future_terms_and_preserves_invoiced_session(self):
        from .document_lifecycle import record_document_lifecycle_event
        from .models import ChangeRequest, DocumentLifecycleEvent, TrainingSession
        from .pdf_documents import finalize_document
        from .services import (
            apply_approved_change, mark_change_request_sent,
            record_change_request_decision,
        )

        delivered = TrainingSession.objects.create(
            engagement=self.engagement, session_number=1, contract_slot=1,
            status=TrainingSession.Status.COMPLETED, completed_at=timezone.now(),
            actual_duration_minutes=120, rate_snapshot=Decimal("2500.00"),
            billable_amount=Decimal("2500.00"), currency_snapshot="INR",
        )
        self.engagement.reserved_contracted_sessions = 1
        self.engagement.save(update_fields=["reserved_contracted_sessions", "updated_at"])
        issued = Invoice.objects.create(
            invoice_number="SYNTHETIC-TRAINING-AMENDMENT-PAID", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("2500.00"), tax_amount=Decimal("0.00"), total=Decimal("2500.00"),
            status=Invoice.Status.ISSUED,
        )
        InvoiceLine.objects.create(
            invoice=issued, training_session=delivered, description="Prior delivered session",
            quantity=Decimal("1.00"), unit_amount=Decimal("2500.00"), line_total=Decimal("2500.00"),
        )
        change = ChangeRequest.objects.create(
            project=self.project, title="Add one training session",
            description="Synthetic client-approved training amendment.", price_impact=Decimal("500.00"),
        )
        amendment, _ = finalize_document(FinalizedDocument.Type.SCOPE_AMENDMENT, change)
        mark_change_request_sent(change, document=amendment, sent_reference="Synthetic exact amendment send", confirmed=True)
        record_change_request_decision(
            change, status=ChangeRequest.Status.APPROVED,
            approval_evidence="Synthetic client approval for revised training rate and amount.",
            accepted_document=amendment,
        )
        application = apply_approved_change(
            change, revised_scope="Two sessions, with the future session at the amended rate.",
            revised_scope_amount=Decimal("5500.00"), project_due_date=None,
            milestone_updates=[], future_invoice_schedule=[],
            application_reference="SYNTHETIC-TRAINING-AMENDMENT-APPLIED", confirmed=True,
            revised_training_sessions=2, revised_training_rate=Decimal("3000.00"),
            training_rate_evidence="Client-approved revised rate of INR 3000 per session; prior delivered session retained at its original rate.",
        )
        self.engagement.refresh_from_db()
        delivered.refresh_from_db()
        self.assertEqual(application.after_snapshot["training"]["rate_per_session"], "3000.00")
        self.assertEqual(self.engagement.rate_per_session, Decimal("3000.00"))
        self.assertEqual(self.engagement.contracted_sessions, 2)
        self.assertEqual(self.engagement.contracted_slot_amounts, {"2": "3000.00"})
        self.assertEqual(delivered.billable_amount, Decimal("2500.00"))
        self.assertEqual(issued.lines.get(training_session=delivered).line_total, Decimal("2500.00"))

    def test_quote_manual_send_binds_exact_finalized_pdf_and_hash(self):
        from django.core.exceptions import ValidationError
        from .forms import AgreementForm
        from .document_lifecycle import record_document_lifecycle_event
        from .models import DocumentLifecycleEvent
        from .pdf_documents import finalize_document

        profile = OwnerProfile.objects.create(
            user=get_user_model().objects.create_user(username="lifecycle-owner", password=_ISOLATED_TEST_PASSWORD),
            display_name="Synthetic Professional", professional_title="Software Developer",
            business_email="owner@example.test",
        )
        finalized, created = finalize_document(FinalizedDocument.Type.PROPOSAL, self.version, profile)
        self.assertTrue(created)
        self.assertFalse(AgreementForm(version=self.version).fields["accepted_document"].queryset.exists())
        with self.assertRaisesMessage(ValidationError, "previously recorded as sent"):
            record_document_lifecycle_event(
                finalized, kind="accepted", evidence="Synthetic attempted approval before send",
            )
        from .pdf_documents import build_document_snapshot, document_snapshot_hash, get_document_source
        fresh_version = get_document_source(FinalizedDocument.Type.PROPOSAL, self.version.pk)
        self.assertEqual(finalized.source_snapshot_sha256, document_snapshot_hash(build_document_snapshot(FinalizedDocument.Type.PROPOSAL, fresh_version, profile)))
        sent = mark_quote_version_sent(
            self.version, document=finalized, owner_profile=profile,
            sent_reference="Synthetic manual email reference", confirmed=True,
        )
        event = DocumentLifecycleEvent.objects.get(document=finalized, kind=DocumentLifecycleEvent.Kind.SENT)
        self.assertEqual(event.document_sha256, finalized.pdf_sha256)
        self.assertEqual(bytes(finalized.pdf_content), bytes(FinalizedDocument.objects.get(pk=finalized.pk).pdf_content))
        duplicate, created = record_document_lifecycle_event(
            finalized, kind=DocumentLifecycleEvent.Kind.SENT,
            evidence=event.evidence, occurred_at=event.occurred_at,
            external_reference=event.external_reference,
        )
        self.assertFalse(created)
        self.assertEqual(duplicate.pk, event.pk)
        self.assertEqual(sent.status, QuoteVersion.Status.SENT)
        self.assertEqual(list(AgreementForm(version=self.version).fields["accepted_document"].queryset), [finalized])

    def test_superseded_or_unsent_pdf_cannot_receive_acceptance(self):
        from django.core.exceptions import ValidationError
        from .document_lifecycle import record_document_lifecycle_event
        from .models import DocumentLifecycleEvent
        from .pdf_documents import finalize_document

        first, _ = finalize_document(FinalizedDocument.Type.PROPOSAL, self.version)
        sent_at = timezone.now()
        record_document_lifecycle_event(
            first, kind=DocumentLifecycleEvent.Kind.SENT,
            evidence="Synthetic exact PDF sent", occurred_at=sent_at,
        )
        self.version.deliverables = "Synthetic replacement proposal revision"
        self.version.save(update_fields=["deliverables", "updated_at"])
        second, _ = finalize_document(FinalizedDocument.Type.PROPOSAL, self.version)
        record_document_lifecycle_event(
            first, kind=DocumentLifecycleEvent.Kind.SUPERSEDED,
            evidence="Synthetic replacement PDF issued for review", occurred_at=sent_at + timedelta(seconds=1),
            related_document=second,
        )
        with self.assertRaisesMessage(ValidationError, "superseded"):
            record_document_lifecycle_event(
                first, kind=DocumentLifecycleEvent.Kind.ACCEPTED,
                evidence="Synthetic late approval", occurred_at=sent_at + timedelta(seconds=2),
            )

    def test_invoice_issue_requires_and_records_exact_finalized_invoice(self):
        from .models import DocumentLifecycleEvent
        from .pdf_documents import finalize_document

        owner = get_user_model().objects.create_user(username="invoice-lifecycle-owner", password=_ISOLATED_TEST_PASSWORD)
        profile = OwnerProfile.objects.create(
            user=owner, display_name="Synthetic Professional", legal_name="Synthetic Legal Entity",
            business_email="owner@example.test", business_address="Synthetic address",
            payment_instructions="Synthetic bank payment instructions",
        )
        invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-ISSUE-LIFECYCLE", project=self.project,
            client_name_snapshot="Synthetic Training Client", currency="INR",
            subtotal=Decimal("2500.00"), tax_amount=Decimal("0.00"), total=Decimal("2500.00"),
            issue_date=timezone.localdate() - timedelta(days=1), due_date=timezone.localdate() + timedelta(days=14),
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Synthetic training session", quantity=Decimal("1.00"),
            unit_amount=Decimal("2500.00"), line_total=Decimal("2500.00"),
        )
        document, _ = finalize_document(FinalizedDocument.Type.INVOICE, invoice, profile)
        original_pdf = bytes(document.pdf_content)
        issue_invoice(
            invoice, owner_profile=profile, document=document,
            evidence="Synthetic owner issue record", external_reference="SYNTHETIC-ISSUE-1",
        )
        invoice.refresh_from_db()
        event = DocumentLifecycleEvent.objects.get(document=document, kind=DocumentLifecycleEvent.Kind.ISSUED)
        self.assertEqual(invoice.status, Invoice.Status.ISSUED)
        self.assertEqual(event.document_sha256, document.pdf_sha256)
        self.assertEqual(bytes(document.pdf_content), original_pdf)

    def test_credit_note_is_draft_until_exact_pdf_is_issued(self):
        from .models import CreditNote, DocumentLifecycleEvent
        from .pdf_documents import finalize_document
        from .services import finalize_credit_note_issue, issue_credit_note

        invoice = Invoice.objects.create(
            invoice_number="SYNTHETIC-CREDIT-ISSUE", project=self.project,
            client_name_snapshot="Synthetic Training Client", owner_name_snapshot="Synthetic Professional",
            payment_instructions_snapshot="Synthetic payment details", currency="INR",
            subtotal=Decimal("1000.00"), tax_amount=Decimal("0.00"), total=Decimal("1000.00"),
            issue_date=timezone.localdate() - timedelta(days=5), due_date=timezone.localdate() + timedelta(days=10),
            status=Invoice.Status.ISSUED,
        )
        InvoiceLine.objects.create(
            invoice=invoice, description="Synthetic service", quantity=Decimal("1.00"),
            unit_amount=Decimal("1000.00"), line_total=Decimal("1000.00"),
        )
        note = issue_credit_note(
            invoice, reference="SYNTHETIC-CREDIT-DRAFT", amount=Decimal("200.00"),
            reason="Synthetic correction", issued_on=timezone.localdate(),
        )
        self.assertEqual(note.status, CreditNote.Status.DRAFT)
        self.assertEqual(invoice.balance_due, Decimal("1000.00"))
        document, _ = finalize_document(FinalizedDocument.Type.CREDIT_NOTE, note)
        original_pdf = bytes(document.pdf_content)
        finalize_credit_note_issue(
            note, document=document, evidence="Synthetic formal issue evidence",
            external_reference="SYNTHETIC-CREDIT-ISSUE-1",
        )
        note.refresh_from_db()
        invoice.refresh_from_db()
        event = DocumentLifecycleEvent.objects.get(document=document, kind=DocumentLifecycleEvent.Kind.ISSUED)
        self.assertEqual(note.status, CreditNote.Status.ISSUED)
        self.assertEqual(invoice.balance_due, Decimal("800.00"))
        self.assertEqual(event.document_sha256, document.pdf_sha256)
        self.assertEqual(bytes(document.pdf_content), original_pdf)


class RuntimeAssetResponseTests(SimpleTestCase):
    def test_root_favicon_returns_an_ico_response(self):
        response = self.client.get("/favicon.ico")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/x-icon")
        payload = b"".join(response.streaming_content) if response.streaming else response.content
        self.assertTrue(payload.startswith(b"\x00\x00\x01\x00"))


