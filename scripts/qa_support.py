"""Guarded helpers for ASCEND's local synthetic QA database only.

This module refuses to initialize Django unless the process has the expected
isolated QA paths. It intentionally prints aggregate metadata only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
QA_USERNAME = "ascend-qa-owner"
SAFE_SOURCE_KEYS = {"manual_capture", "local_csv", "local_json", "owner_email_file"}


def _resolved(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = REPOSITORY_ROOT / path
    return path.resolve()


def _overlaps(first: Path, second: Path) -> bool:
    first = first.resolve()
    second = second.resolve()
    return first == second or first in second.parents or second in first.parents


def _preflight() -> tuple[Path, Path, Path, Path]:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = str(Path.home() / "AppData" / "Local")
    expected_root = _resolved(Path(local_app_data) / "ASCEND-QA")
    qa_root_raw = os.environ.get("ASCEND_QA_ROOT", "")
    database_raw = os.environ.get("ASCEND_DB_PATH", "")
    data_raw = os.environ.get("ASCEND_DATA_DIR", "")
    owner_database_raw = os.environ.get("ASCEND_QA_ACTIVE_DB", "")
    owner_data_raw = os.environ.get("ASCEND_QA_ACTIVE_DATA_DIR", "")
    if not all((qa_root_raw, database_raw, data_raw, owner_database_raw, owner_data_raw)):
        raise RuntimeError("QA environment guards are missing. Run scripts/start_qa_instance.ps1; refusing to initialize Django.")

    qa_root = _resolved(qa_root_raw)
    database = _resolved(database_raw)
    data_dir = _resolved(data_raw)
    owner_database = _resolved(owner_database_raw)
    owner_data = _resolved(owner_data_raw)
    expected_database = (expected_root / "database" / "ascend-qa.sqlite3").resolve()
    expected_data = (expected_root / "appdata").resolve()
    if qa_root != expected_root or database != expected_database or data_dir != expected_data:
        raise RuntimeError("Resolved QA paths differ from the fixed local QA layout; refusing database access.")
    if _overlaps(qa_root, owner_database) or _overlaps(qa_root, owner_data) or database == owner_database:
        raise RuntimeError("The isolated QA directory overlaps an active owner data path; refusing database access.")

    marker = qa_root / ".ascend-qa-root"
    if not marker.is_file():
        raise RuntimeError("The isolated QA root marker is missing; refusing database access.")
    if os.environ.get("DJANGO_SETTINGS_MODULE") not in (None, "ascend.settings"):
        raise RuntimeError("Unexpected Django settings module; refusing database access.")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "ascend.settings")
    os.environ["ASCEND_QA_EXPECTED_DB"] = str(expected_database)
    return qa_root, database, data_dir, owner_database


QA_ROOT, QA_DATABASE, QA_DATA, ACTIVE_OWNER_DATABASE = _preflight()
sys.path.insert(0, str(REPOSITORY_ROOT))

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from django.utils import timezone  # noqa: E402
from workspace.models import (  # noqa: E402
    AgencyPartnership,
    Agreement,
    CommercialQuote,
    DiscoveryItem,
    DiscoverySourceConfig,
    Expense,
    Invoice,
    Opportunity,
    Payment,
    Project,
    QuoteVersion,
    Service,
    SearchPack,
)


def _assert_configured_database() -> None:
    configured = Path(connection.settings_dict["NAME"]).resolve()
    if configured != QA_DATABASE or configured == ACTIVE_OWNER_DATABASE:
        raise RuntimeError("Django's configured database is not the guarded QA database.")
    if Path(settings.DATA_DIR).resolve() != QA_DATA:
        raise RuntimeError("Django's configured data directory is not the guarded QA directory.")
    if not str(configured).startswith(str(QA_ROOT) + os.sep):
        raise RuntimeError("The configured database escaped the QA root.")


def _assert_external_sources_disabled() -> None:
    enabled = list(DiscoverySourceConfig.objects.filter(enabled=True).values_list("adapter_key", flat=True))
    unexpected = sorted(set(enabled) - SAFE_SOURCE_KEYS)
    if unexpected:
        raise RuntimeError("External discovery source(s) are enabled in QA; disable them in the isolated DB before starting: " + ", ".join(unexpected))


def ensure_owner() -> None:
    _assert_configured_database()
    password = os.environ.get("ASCEND_QA_OWNER_PASSWORD", "")
    if len(password) < 32:
        raise RuntimeError("QA owner password is missing or too short; no account was created.")
    User = get_user_model()
    owner = User.objects.filter(**{User.USERNAME_FIELD: QA_USERNAME}).first()
    if owner is None:
        User.objects.create_user(**{User.USERNAME_FIELD: QA_USERNAME, "password": password})
        return
    if not owner.check_password(password):
        raise RuntimeError("The existing QA account does not match the private local credential file. Use the explicit QA reset procedure rather than silently changing its password.")


def verify_setup() -> dict:
    _assert_configured_database()
    _assert_external_sources_disabled()
    counts = {
        "services": Service.objects.count(),
        "search_packs": SearchPack.objects.count(),
        "enabled_discovery_adapters": DiscoverySourceConfig.objects.filter(enabled=True).count(),
        "enabled_non_network_sources": DiscoverySourceConfig.objects.filter(enabled=True, adapter_key__in=SAFE_SOURCE_KEYS).count(),
    }
    if counts["services"] != 18 or counts["search_packs"] != 12:
        raise RuntimeError(f"QA catalogue verification failed: {counts}")
    return counts


def _assert_fixture_workspace_empty() -> None:
    counts = {
        "discovery_items": DiscoveryItem.objects.count(),
        "opportunities": Opportunity.objects.count(),
        "agencies": AgencyPartnership.objects.count(),
        "quotes": CommercialQuote.objects.count(),
        "agreements": Agreement.objects.count(),
        "projects": Project.objects.count(),
        "invoices": Invoice.objects.count(),
        "payments": Payment.objects.count(),
        "expenses": Expense.objects.count(),
    }
    if any(counts.values()):
        raise RuntimeError("QA fixture preparation requires a fresh business workspace. Existing synthetic data was preserved; inspect it or use reset_qa_instance.ps1 -ConfirmResetQA. Counts: " + json.dumps(counts, sort_keys=True))


def _create_opportunities(count: int) -> None:
    objects = []
    for index in range(1, count + 1):
        objects.append(Opportunity(
            title=f"Synthetic QA opportunity {index:04d}",
            kind=Opportunity.Kind.UNCLASSIFIED,
            requirement_summary="Synthetic QA fixture only. This record does not describe real client demand.",
            stage=Opportunity.Stage.INBOX,
            source_label="Synthetic QA fixture",
            engagement_type="",
        ))
    Opportunity.objects.bulk_create(objects, batch_size=200)


def _create_small_fixture() -> dict:
    _create_opportunities(12)
    now = timezone.now()
    items = []
    for index in range(1, 7):
        title = f"Synthetic QA discovery item {index:03d}"
        evidence = f"Synthetic QA content {index:03d}; no real requirement or compensation is asserted."
        items.append(DiscoveryItem(
            source_label_snapshot="Synthetic QA fixture",
            title=title,
            original_text=evidence,
            collected_at=now - timedelta(hours=index),
            engagement_type=DiscoveryItem.EngagementType.UNKNOWN,
            classification_basis="unknown",
            review_status=DiscoveryItem.ReviewStatus.NEW,
            content_fingerprint=hashlib.sha256((title + evidence).encode("utf-8")).hexdigest(),
        ))
    DiscoveryItem.objects.bulk_create(items)
    return {"opportunities_created": 12, "discovery_items_created": 6, "successful_outcomes_seeded": 0}


def _create_commercial_history() -> dict:
    """Create a clearly synthetic financial history for read-only metric checks.

    This profile intentionally contains a previously agreed synthetic project,
    issued synthetic invoice and partial synthetic receipt. Use it for data and
    analytics inspection, not to verify UI workflows that create those records.
    """
    from workspace.models import (
        FinalizedDocument,
        InvoiceLine,
        Milestone,
        OwnerProfile,
    )
    from workspace.pdf_documents import finalize_document
    from workspace.services import create_agreement, issue_invoice, mark_quote_version_sent, record_payment, record_payment_reversal

    today = timezone.localdate()
    owner = get_user_model().objects.get(**{get_user_model().USERNAME_FIELD: QA_USERNAME})
    profile = OwnerProfile.objects.create(
        user=owner,
        display_name="Synthetic QA Owner",
        professional_title="Synthetic QA profile",
        legal_name="Synthetic QA Business",
        business_email="qa-owner@example.invalid",
        payment_instructions="Synthetic payment instructions; no real account details.",
    )
    opportunity = Opportunity.objects.create(
        title="Synthetic QA commercial history",
        kind=Opportunity.Kind.DIRECT,
        requirement_summary="Synthetic QA fixture only; not real client demand.",
        stage=Opportunity.Stage.QUALIFIED,
        source_label="Synthetic QA fixture",
    )
    quote = CommercialQuote.objects.create(opportunity=opportunity)
    version = QuoteVersion.objects.create(
        quote=quote,
        version=1,
        engagement_model=QuoteVersion.Engagement.FIXED,
        currency="INR",
        billable_units=Decimal("10.00"),
        unit_label="hour",
        hours_per_unit=Decimal("1.00"),
        target_rate=Decimal("5000.00"),
        preparation_hours=Decimal("2.00"),
        deliverables="Synthetic QA deliverable.",
        status=QuoteVersion.Status.DRAFT,
    )
    proposal, _ = finalize_document(FinalizedDocument.Type.PROPOSAL, version, profile)
    mark_quote_version_sent(
        version,
        document=proposal,
        owner_profile=profile,
        sent_reference="Synthetic QA fixture event; no external message was sent.",
        confirmed=True,
    )
    agreement = create_agreement(
        version,
        reference="QA-HISTORY-AGREEMENT-001",
        effective_date=today - timedelta(days=30),
        approved_scope="Synthetic QA historical scope.",
        payment_terms="50% advance; synthetic test record.",
        approval_evidence="Synthetic QA fixture record only; no real client accepted these terms.",
        scope_amount=Decimal("50000.00"),
        currency="INR",
        accepted_document=proposal,
    )
    project = Project.objects.get(agreement=agreement)
    project.status = Project.Status.ACTIVE
    project.starts_on = today - timedelta(days=20)
    project.due_date = today + timedelta(days=10)
    project.save(update_fields=["status", "starts_on", "due_date", "updated_at"])
    milestone = Milestone.objects.create(
        project=project,
        position=1,
        title="Synthetic QA milestone",
        deliverable="Synthetic QA delivery item.",
        amount=Decimal("50000.00"),
        due_date=today + timedelta(days=10),
    )
    invoice = Invoice.objects.create(
        invoice_number="QA-HISTORY-INV-001",
        project=project,
        milestone=milestone,
        client_name_snapshot="Synthetic QA Client",
        owner_name_snapshot=profile.legal_name,
        payment_instructions_snapshot=profile.payment_instructions,
        currency="INR",
        subtotal=Decimal("50000.00"),
        tax_amount=Decimal("0.00"),
        total=Decimal("50000.00"),
        issue_date=today - timedelta(days=15),
        due_date=today - timedelta(days=5),
    )
    InvoiceLine.objects.create(
        invoice=invoice,
        description="Synthetic QA milestone billing",
        quantity=Decimal("1.00"),
        unit_amount=Decimal("50000.00"),
        line_total=Decimal("50000.00"),
    )
    document, _ = finalize_document(FinalizedDocument.Type.INVOICE, invoice, profile)
    issue_invoice(
        invoice,
        owner_profile=profile,
        document=document,
        evidence="Synthetic fixture event; no document was sent externally.",
        external_reference="QA-SYNTHETIC-ISSUE-001",
    )
    payment = record_payment({
        "received_on": today - timedelta(days=3),
        "amount": Decimal("20000.00"),
        "currency": "INR",
        "reference": "QA-HISTORY-RECEIPT-001",
        "method": "Synthetic test record",
        "fees": Decimal("100.00"),
        "note": "Synthetic QA partial receipt; no money was received.",
        "invoice": invoice,
        "allocated_amount": Decimal("20000.00"),
    })
    allocation = payment.allocations.get()
    record_payment_reversal(
        allocation,
        amount=Decimal("2000.00"),
        reason="Synthetic QA refund record; no money was returned.",
        reference="QA-HISTORY-REVERSAL-001",
        reversed_on=today - timedelta(days=1),
    )
    Expense.objects.create(
        spent_on=today - timedelta(days=7),
        description="Synthetic QA project expense",
        category="QA fixture",
        amount=Decimal("1250.00"),
        currency="INR",
        project=project,
        receipt_reference="QA-SYNTHETIC-EXPENSE-001",
    )
    return {
        "opportunities_created": 1,
        "agreements_created": 1,
        "projects_created": 1,
        "issued_invoices_created": 1,
        "synthetic_receipt_amount": "20000.00 INR",
        "synthetic_reversal_amount": "2000.00 INR",
        "successful_outcomes_seeded": "commercial-history-only; do not use for UI journey acceptance",
    }


def prepare_fixture(mode: str) -> dict:
    _assert_configured_database()
    verify_setup()
    if mode == "empty":
        return inspect_database()
    _assert_fixture_workspace_empty()
    with transaction.atomic():
        if mode == "small":
            result = _create_small_fixture()
        elif mode == "100":
            _create_opportunities(100)
            result = {"opportunities_created": 100, "successful_outcomes_seeded": 0}
        elif mode == "1000":
            _create_opportunities(1000)
            result = {"opportunities_created": 1000, "successful_outcomes_seeded": 0}
        elif mode == "commercial-history":
            result = _create_commercial_history()
        else:
            raise ValueError(f"Unsupported fixture mode: {mode}")
    fixture_result = {"mode": mode, **result, "database": "isolated QA database", "external_sources_enabled": 0}
    manifest_path = QA_ROOT / "fixture-state.json"
    temporary_path = manifest_path.with_suffix(".json.tmp")
    temporary_path.write_text(json.dumps({"created_at": timezone.now().isoformat(), **fixture_result}, indent=2), encoding="utf-8")
    temporary_path.replace(manifest_path)
    return fixture_result


def inspect_database() -> dict:
    _assert_configured_database()
    db_path = QA_DATABASE
    if not db_path.is_file():
        raise RuntimeError("The isolated QA database does not exist yet.")
    with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5) as raw:
        integrity = [row[0] for row in raw.execute("PRAGMA integrity_check")]
        foreign_key_violations = [list(row) for row in raw.execute("PRAGMA foreign_key_check")]
        workspace_tables = int(raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'workspace_%'").fetchone()[0])

    from workspace.models import (
        DiscoveryItem,
        FinalizedDocument,
        InvoiceLine,
        PaymentAllocation,
        PaymentReversal,
        TrainingSession,
        WorkLog,
    )

    counts = {
        "services": Service.objects.count(),
        "search_packs": SearchPack.objects.count(),
        "discovery_items": DiscoveryItem.objects.count(),
        "opportunities": Opportunity.objects.count(),
        "agencies": AgencyPartnership.objects.count(),
        "quotes": CommercialQuote.objects.count(),
        "quote_versions": QuoteVersion.objects.count(),
        "agreements": Agreement.objects.count(),
        "projects": Project.objects.count(),
        "invoices": Invoice.objects.count(),
        "invoice_lines": InvoiceLine.objects.count(),
        "payments": Payment.objects.count(),
        "payment_allocations": PaymentAllocation.objects.count(),
        "payment_reversals": PaymentReversal.objects.count(),
        "expenses": Expense.objects.count(),
        "training_sessions": TrainingSession.objects.count(),
        "finalized_documents": FinalizedDocument.objects.count(),
        "enabled_external_discovery_sources": DiscoverySourceConfig.objects.filter(enabled=True).exclude(adapter_key__in=SAFE_SOURCE_KEYS).count(),
    }
    currencies = sorted(set(Invoice.objects.values_list("currency", flat=True)) | set(Payment.objects.values_list("currency", flat=True)) | set(Expense.objects.values_list("currency", flat=True)))
    finance = {}
    for currency in currencies:
        invoice_qs = Invoice.objects.filter(currency=currency)
        payment_qs = Payment.objects.filter(currency=currency)
        expense_qs = Expense.objects.filter(currency=currency)
        agreement_qs = Agreement.objects.filter(currency=currency)
        quote_versions = QuoteVersion.objects.filter(currency=currency)
        issued_total = sum((item.total for item in invoice_qs.filter(status=Invoice.Status.ISSUED)), Decimal("0.00"))
        outstanding = sum((item.balance_due for item in invoice_qs.filter(status=Invoice.Status.ISSUED)), Decimal("0.00"))
        agreed_total = sum((item.scope_amount for item in agreement_qs), Decimal("0.00"))
        quoted_total = sum((item.quoted_total for item in quote_versions if item.quoted_total is not None), Decimal("0.00"))
        collected = Decimal("0.00")
        for item in payment_qs:
            collected += item.amount - item.refunded_amount
        allocated = Decimal("0.00")
        for item in PaymentAllocation.objects.filter(payment__currency=currency):
            allocated += item.amount - sum((rev.amount for rev in item.reversals.all()), Decimal("0.00"))
        expenses = sum(expense_qs.values_list("amount", flat=True), Decimal("0.00"))
        fees = sum(payment_qs.values_list("fees", flat=True), Decimal("0.00"))
        finance[currency] = {
            "quoted_total": f"{quoted_total:.2f}",
            "agreed_contract_total": f"{agreed_total:.2f}",
            "issued_invoice_total": f"{issued_total:.2f}",
            "outstanding_issued_balance": f"{outstanding:.2f}",
            "payment_receipts_less_reversals": f"{collected:.2f}",
            "allocated_receipts_less_reversals": f"{allocated:.2f}",
            "expenses": f"{expenses:.2f}",
            "payment_fees": f"{fees:.2f}",
            "invoice_count": invoice_qs.count(),
            "payment_count": payment_qs.count(),
            "expense_count": expense_qs.count(),
        }
    try:
        from django.db.migrations.recorder import MigrationRecorder
        migrations = sorted(MigrationRecorder(connection).applied_migrations())
        latest_workspace_migration = max((name for app, name in migrations if app == "workspace"), default=None)
    except Exception:
        latest_workspace_migration = None
    return {
        "database_path": "isolated QA database (path intentionally omitted)",
        "integrity_check": integrity,
        "foreign_key_violation_count": len(foreign_key_violations),
        "workspace_table_count": workspace_tables,
        "latest_workspace_migration": latest_workspace_migration,
        "counts": counts,
        "financial_totals_by_currency": finance,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Guarded local QA fixture and read-only inspection utilities.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ensure-owner")
    commands.add_parser("verify")
    fixture = commands.add_parser("fixture")
    fixture.add_argument("--mode", choices=("empty", "small", "100", "1000", "commercial-history"), required=True)
    commands.add_parser("inspect")
    args = parser.parse_args()
    if args.command == "ensure-owner":
        ensure_owner()
        result = {"status": "verified", "username": QA_USERNAME, "password": "stored in local restricted QA credential file"}
    elif args.command == "verify":
        result = verify_setup()
    elif args.command == "fixture":
        result = prepare_fixture(args.mode)
    else:
        result = inspect_database()
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # No row values, credentials, cookies, or business text are included.
        print(json.dumps({"status": "failed", "error_type": type(error).__name__, "message": str(error)}, indent=2), file=sys.stderr)
        raise SystemExit(1)
