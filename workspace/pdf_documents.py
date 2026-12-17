"""Safe client-facing PDF snapshots generated and stored locally."""

from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import time
from xml.sax.saxutils import escape

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Max
from django.utils import timezone

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .forms import DISCOVERY_QUESTIONNAIRE_SECTIONS
from .models import (
    AcceptanceRecord,
    Agreement,
    ChangeRequest,
    CreditNote,
    DiscoveryBrief,
    FinalizedDocument,
    Invoice,
    Opportunity,
    OwnerProfile,
    Payment,
    Project,
    QuoteVersion,
    TrainingEngagement,
)


BRAND_INK = colors.HexColor("#12323D")
BRAND_TEAL = colors.HexColor("#0B806F")
BRAND_MIST = colors.HexColor("#EAF3F2")
GRID = colors.HexColor("#D6E0E2")
MUTED = colors.HexColor("#536A70")


SOURCE_MODELS = {
    FinalizedDocument.Type.QUESTIONNAIRE: Opportunity,
    FinalizedDocument.Type.PROPOSAL: QuoteVersion,
    FinalizedDocument.Type.QUOTATION: QuoteVersion,
    FinalizedDocument.Type.STATEMENT_OF_WORK: Agreement,
    FinalizedDocument.Type.SCOPE_AMENDMENT: ChangeRequest,
    FinalizedDocument.Type.HANDOVER: Project,
    FinalizedDocument.Type.INVOICE: Invoice,
    FinalizedDocument.Type.CREDIT_NOTE: CreditNote,
    FinalizedDocument.Type.PAYMENT_RECEIPT: Payment,
}

REFERENCE_PREFIX = {
    FinalizedDocument.Type.QUESTIONNAIRE: "QST",
    FinalizedDocument.Type.PROPOSAL: "PRO",
    FinalizedDocument.Type.QUOTATION: "QUO",
    FinalizedDocument.Type.STATEMENT_OF_WORK: "SOW",
    FinalizedDocument.Type.SCOPE_AMENDMENT: "AMD",
    FinalizedDocument.Type.HANDOVER: "HDO",
    FinalizedDocument.Type.INVOICE: "INV",
    FinalizedDocument.Type.CREDIT_NOTE: "CRN",
    FinalizedDocument.Type.PAYMENT_RECEIPT: "RCT",
}


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        # Django's SQLite adapter may reload DecimalField(…, 2) as a
        # differently-scaled Decimal (0 vs 0.00). Canonical document snapshots
        # must not change merely because a source was reloaded from SQLite.
        return format(value.quantize(Decimal("0.01")), "f")
    return str(value).strip()


def _owner_identity(profile):
    if not profile:
        return {"name": "", "professional_title": "", "legal_name": "", "email": "", "address": "", "website": "", "tax_registration": "", "payment_instructions": ""}
    return {
        "name": _text(profile.display_name or profile.legal_name),
        "professional_title": _text(profile.professional_title),
        "legal_name": _text(profile.legal_name if profile.display_name and profile.legal_name != profile.display_name else ""),
        "email": _text(profile.business_email),
        "address": _text(profile.business_address),
        "website": _text(profile.website),
        "tax_registration": "",
        "payment_instructions": _text(profile.payment_instructions),
    }


def _client_identity(opportunity):
    company = opportunity.company
    contact = opportunity.contact
    return {
        "name": _text(company.name if company else ""),
        "contact": _text(contact.name if contact else ""),
        "address": "",
    }


def _base(document_type, title, source, owner, client, currency="", reference=""):
    return {
        "schema_version": 1,
        "document_type": document_type,
        "title": title,
        "source_reference": _text(reference),
        "source_id": int(source.pk),
        "currency": _text(currency).upper(),
        "owner": owner,
        "client": client,
        "sections": [],
        "items": [],
        "amounts": [],
        "notes": [],
    }


def _section(snapshot, heading, body):
    body = _text(body)
    if body:
        snapshot["sections"].append({"heading": heading, "body": body})


def _quote_opportunity(version):
    return version.quote.opportunity


def _snapshot_for(document_type, source, owner_profile, questionnaire_sections=None):
    owner = _owner_identity(owner_profile)
    if document_type == FinalizedDocument.Type.QUESTIONNAIRE:
        opportunity = source
        snapshot = _base(document_type, "Project discovery questionnaire", source, owner, _client_identity(opportunity), opportunity.currency)
        snapshot["source_reference"] = _text(opportunity.title)
        allowed = set(questionnaire_sections or [code for code, _label, _prompts in DISCOVERY_QUESTIONNAIRE_SECTIONS])
        valid_sections = [
            {"heading": label, "prompts": [_text(prompt) for prompt in prompts]}
            for code, label, prompts in DISCOVERY_QUESTIONNAIRE_SECTIONS if code in allowed
        ]
        if not valid_sections:
            raise ValidationError("Select at least one questionnaire topic before preparing a PDF.")
        snapshot["questionnaire_sections"] = valid_sections
        return snapshot

    if document_type in {FinalizedDocument.Type.PROPOSAL, FinalizedDocument.Type.QUOTATION}:
        version = source
        opportunity = _quote_opportunity(version)
        title = "Project proposal" if document_type == FinalizedDocument.Type.PROPOSAL else "Formal quotation"
        snapshot = _base(document_type, title, version, owner, _client_identity(opportunity), version.currency, f"Quote v{version.version}")
        snapshot["project_title"] = _text(opportunity.title)
        snapshot["revision_source"] = int(version.version)
        snapshot["engagement_model"] = _text(version.get_engagement_model_display())
        snapshot["services"] = [_text(service.name) for service in version.services.all()]
        for heading, value in [
            ("Objective", version.client_objective),
            ("Context", version.observed_problem or opportunity.requirement_summary),
            ("Approach", version.approach),
            ("Deliverables", version.deliverables),
            ("Acceptance criteria", version.acceptance_criteria),
            ("Timeline", version.timeline),
            ("Assumptions", version.assumptions),
            ("Exclusions", version.exclusions),
            ("Payment terms", version.payment_schedule),
            ("Support terms", version.maintenance_terms),
        ]:
            _section(snapshot, heading, value)
        if version.engagement_model in {QuoteVersion.Engagement.HOURLY, QuoteVersion.Engagement.DAY, QuoteVersion.Engagement.TRAINING} and version.target_rate is not None:
            snapshot["unit_rate"] = {
                "amount": _text(version.target_rate),
                "unit": _text(version.unit_label),
            }
        if version.engagement_model == QuoteVersion.Engagement.TRAINING:
            snapshot["training"] = {
                "sessions": version.training_sessions,
                "hours_per_session": _text(version.training_session_hours),
            }
        snapshot["valid_until"] = _text(version.validity_until)
        if version.subtotal is not None:
            snapshot["amounts"] = [
                {"label": "Scope subtotal", "amount": _text(version.subtotal)},
                {"label": "Client-funded external costs", "amount": _text(version.client_costs)},
                {"label": "Owner-entered tax", "amount": _text(version.tax_amount)},
                {"label": "Proposed total", "amount": _text(version.quoted_total), "emphasis": True},
            ]
            if version.client_costs_note:
                snapshot["notes"].append(_text(version.client_costs_note))
            if version.tax_basis_note:
                snapshot["notes"].append("Tax input supplied by the owner: " + _text(version.tax_basis_note))
        elif version.quote_amount_min is not None and version.quote_amount_max is not None:
            snapshot["amounts"] = [
                {"label": "Estimated scope range", "amount": f"{_text(version.quote_amount_min)} – {_text(version.quote_amount_max)}"},
                {"label": "Client-funded external costs", "amount": _text(version.client_costs)},
                {"label": "Owner-entered tax", "amount": _text(version.tax_amount)},
            ]
            if version.estimate_range_note:
                snapshot["notes"].append(_text(version.estimate_range_note))
            if version.tax_basis_note:
                snapshot["notes"].append("Tax input supplied by the owner: " + _text(version.tax_basis_note))
        else:
            raise ValidationError("Add an exact quote amount or complete estimate range before preparing this client PDF.")
        # Private calculator fields (floor, floor reason, fees, direct costs and projected net) are deliberately omitted.
        return snapshot

    if document_type == FinalizedDocument.Type.STATEMENT_OF_WORK:
        agreement = source
        version = agreement.quote_version
        opportunity = _quote_opportunity(version)
        snapshot = _base(document_type, "Statement of work", agreement, owner, _client_identity(opportunity), agreement.currency, agreement.reference)
        snapshot["project_title"] = _text(opportunity.title)
        _section(snapshot, "Approved scope", agreement.approved_scope)
        _section(snapshot, "Deliverables", version.deliverables)
        _section(snapshot, "Acceptance criteria", version.acceptance_criteria)
        _section(snapshot, "Timeline", version.timeline)
        _section(snapshot, "Payment terms", agreement.payment_terms or version.payment_schedule)
        snapshot["effective_date"] = _text(agreement.effective_date)
        snapshot["amounts"] = [{"label": "Agreed scope amount", "amount": _text(agreement.scope_amount), "emphasis": True}]
        try:
            training = agreement.training_engagement
        except TrainingEngagement.DoesNotExist:
            training = None
        if training:
            snapshot["training"] = {
                "sessions": training.contracted_sessions,
                "minutes_per_session": training.session_duration_minutes,
                "rate_per_session": _text(training.rate_per_session),
                "currency": training.currency,
                "curriculum": _text(training.curriculum_reference),
            }
        return snapshot

    if document_type == FinalizedDocument.Type.SCOPE_AMENDMENT:
        change = source
        project = change.project
        agreement = project.agreement
        opportunity = _quote_opportunity(agreement.quote_version)
        applied = getattr(change, "application", None)
        title = "Scope change amendment" if applied else "Proposed scope change"
        snapshot = _base(document_type, title, change, owner, _client_identity(opportunity), agreement.currency, f"Change {change.pk}")
        snapshot["project_title"] = _text(opportunity.title)
        _section(snapshot, "Change", change.description)
        _section(snapshot, "Schedule impact", change.schedule_impact)
        if applied:
            snapshot["amendment_reference"] = _text(applied.application_reference)
            agreement_after = applied.after_snapshot.get("agreement", {})
            snapshot["amounts"] = [{"label": "Revised agreed scope", "amount": _text(agreement_after.get("scope_amount")), "emphasis": True}]
            snapshot["effective_date"] = _text(agreement_after.get("effective_date"))
            snapshot["milestones"] = [
                {"title": _text(item.get("title")), "deliverable": _text(item.get("deliverable")), "amount": _text(item.get("amount")), "due_date": _text(item.get("due_date"))}
                for item in applied.after_snapshot.get("milestones", [])
            ]
        elif change.price_impact is not None:
            snapshot["amounts"] = [{"label": "Proposed price impact", "amount": _text(change.price_impact), "emphasis": True}]
        return snapshot

    if document_type == FinalizedDocument.Type.HANDOVER:
        project = source
        if project.status != Project.Status.COMPLETED:
            raise ValidationError("Record actual project acceptance and complete the project before preparing a handover PDF.")
        agreement = project.agreement
        opportunity = _quote_opportunity(agreement.quote_version)
        snapshot = _base(document_type, "Project handover and acceptance record", project, owner, _client_identity(opportunity), agreement.currency, agreement.reference)
        snapshot["project_title"] = _text(opportunity.title)
        snapshot["effective_date"] = _text(project.due_date)
        snapshot["milestones"] = [
            {"title": _text(item.title), "deliverable": _text(item.deliverable), "amount": _text(item.amount), "due_date": _text(item.due_date), "status": _text(item.get_status_display())}
            for item in project.milestones.order_by("position", "pk")
        ]
        snapshot["acceptance"] = [
            {"milestone": _text(item.milestone.title), "result": _text(item.get_result_display()), "recorded_on": _text(item.recorded_on)}
            for item in AcceptanceRecord.objects.filter(milestone__project=project).select_related("milestone").order_by("recorded_on", "pk")
        ]
        return snapshot

    if document_type == FinalizedDocument.Type.INVOICE:
        invoice = source
        if invoice.status == Invoice.Status.VOID:
            raise ValidationError("A void invoice cannot be finalized as a client PDF.")
        invoice_owner = dict(owner)
        configured_legal_name = _text(getattr(owner_profile, "legal_name", ""))
        configured_tax_id = _text(getattr(owner_profile, "tax_registration", ""))
        invoice_owner["name"] = _text(invoice.owner_name_snapshot) or configured_legal_name or invoice_owner.get("name", "")
        invoice_owner["legal_name"] = _text(invoice.owner_name_snapshot) or configured_legal_name
        invoice_owner["address"] = _text(invoice.owner_address_snapshot) or _text(getattr(owner_profile, "business_address", ""))
        invoice_owner["tax_registration"] = _text(invoice.owner_tax_registration_snapshot) or configured_tax_id
        invoice_owner["payment_instructions"] = _text(invoice.payment_instructions_snapshot) or _text(getattr(owner_profile, "payment_instructions", ""))
        snapshot = _base(document_type, "Invoice", invoice, invoice_owner,
            {"name": _text(invoice.client_name_snapshot), "contact": "", "address": _text(invoice.client_address_snapshot)}, invoice.currency, invoice.invoice_number)
        snapshot["issue_date"] = _text(invoice.issue_date)
        snapshot["due_date"] = _text(invoice.due_date)
        snapshot["items"] = [
            {"description": _text(line.description), "quantity": _text(line.quantity), "unit_amount": _text(line.unit_amount), "total": _text(line.line_total)}
            for line in invoice.lines.order_by("pk")
        ]
        snapshot["amounts"] = [
            {"label": "Subtotal", "amount": _text(invoice.subtotal)},
            {"label": "Owner-entered tax", "amount": _text(invoice.tax_amount)},
            {"label": "Total due", "amount": _text(invoice.total), "emphasis": True},
        ]
        if invoice.tax_basis_note:
            snapshot["notes"].append("Tax input supplied by the owner: " + _text(invoice.tax_basis_note))
        return snapshot

    if document_type == FinalizedDocument.Type.CREDIT_NOTE:
        note = source
        if note.status == CreditNote.Status.VOID:
            raise ValidationError("A void credit note cannot be finalized as a client PDF.")
        invoice = note.invoice
        snapshot = _base(document_type, "Credit note", note, {
            "name": _text(invoice.owner_name_snapshot), "email": "", "address": _text(invoice.owner_address_snapshot),
            "tax_registration": _text(invoice.owner_tax_registration_snapshot), "payment_instructions": "",
        }, {"name": _text(invoice.client_name_snapshot), "contact": "", "address": _text(invoice.client_address_snapshot)}, note.currency, note.reference)
        snapshot["invoice_reference"] = _text(invoice.invoice_number)
        snapshot["effective_date"] = _text(note.issued_on)
        snapshot["amounts"] = [{"label": "Credit amount", "amount": _text(note.amount), "emphasis": True}]
        _section(snapshot, "Reason", note.reason)
        return snapshot

    if document_type == FinalizedDocument.Type.PAYMENT_RECEIPT:
        payment = source
        allocations = list(payment.allocations.select_related("invoice").order_by("pk"))
        client_names = sorted({item.invoice.client_name_snapshot for item in allocations if item.invoice.client_name_snapshot})
        client_name = client_names[0] if len(client_names) == 1 else ("Client account" if allocations else "Payer not recorded")
        snapshot = _base(document_type, "Payment receipt", payment, owner, {"name": client_name, "contact": "", "address": ""}, payment.currency, payment.reference or f"Receipt {payment.pk}")
        snapshot["received_on"] = _text(payment.received_on)
        snapshot["items"] = [
            {"description": f"Payment allocated to invoice {item.invoice.invoice_number}", "quantity": "1", "unit_amount": _text(item.amount), "total": _text(item.amount)}
            for item in allocations
        ]
        snapshot["amounts"] = [{"label": "Actual receipt recorded", "amount": _text(payment.amount), "emphasis": True}]
        if payment.reference:
            snapshot["payment_reference"] = _text(payment.reference)
        if payment.method:
            snapshot["payment_method"] = _text(payment.method)
        return snapshot

    raise ValidationError("Choose a supported client document type.")


def _font_paths():
    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        (windows / "segoeui.ttf", windows / "segoeuib.ttf"),
        (windows / "arial.ttf", windows / "arialbd.ttf"),
    ]
    for regular, bold in candidates:
        if regular.is_file():
            yield regular, bold if bold.is_file() else regular
    try:
        import reportlab
        fonts = Path(reportlab.__file__).parent / "fonts"
        regular, bold = fonts / "Vera.ttf", fonts / "VeraBd.ttf"
        if regular.is_file():
            yield regular, bold if bold.is_file() else regular
    except (ImportError, OSError):
        return


def _ensure_fonts(snapshot):
    regular_name, bold_name = "AscendLocal", "AscendLocal-Bold"
    if regular_name not in pdfmetrics.getRegisteredFontNames():
        for regular, bold in _font_paths():
            try:
                regular_font = TTFont(regular_name, str(regular))
                chars = regular_font.face.charWidths
                if not all(code in chars for code in (0x20B9, 0x20AC, 0x0024)):
                    continue
                pdfmetrics.registerFont(regular_font)
                pdfmetrics.registerFont(TTFont(bold_name, str(bold)))
                pdfmetrics.registerFontFamily(regular_name, normal=regular_name, bold=bold_name, italic=regular_name, boldItalic=bold_name)
                return regular_name, bold_name
            except (OSError, KeyError, ValueError):
                continue
        raise ValidationError("No installed font supports the required INR, EUR and USD symbols. Install a compatible local font such as Segoe UI; ASCEND does not download fonts.")
    return regular_name, bold_name


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def document_snapshot_hash(snapshot):
    return sha256(_canonical_json(snapshot).encode("utf-8")).hexdigest()


def _currency_amount(currency, amount):
    symbols = {"INR": "₹", "USD": "$", "EUR": "€"}
    symbol = symbols.get(currency, currency)
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"))
    except Exception:
        return f"{symbol} {amount}"
    return f"{symbol} {value:,.2f} ({currency})" if symbol != currency else f"{currency} {value:,.2f}"


def _paragraph(text, style):
    safe = escape(_text(text)).replace("\n", "<br/>")
    return Paragraph(safe or "&#160;", style)


def _fit_canvas_text(value, font_name, font_size, max_width):
    text = _text(value)
    if not text:
        return ""
    if pdfmetrics.stringWidth(text, font_name, font_size) <= max_width:
        return text
    suffix = "..."
    while text and pdfmetrics.stringWidth(text + suffix, font_name, font_size) > max_width:
        text = text[:-1]
    return (text.rstrip() + suffix) if text else suffix


def _draw_page(canvas, doc):
    page_width, page_height = A4
    canvas.saveState()
    canvas.setFillColor(BRAND_INK)
    canvas.setFont(doc.ascend_font_bold, 10)
    if doc.professional_identity:
        header_text = _fit_canvas_text(
            doc.professional_identity, doc.ascend_font_bold, 10,
            page_width - doc.leftMargin - doc.rightMargin,
        )
        canvas.drawString(doc.leftMargin, page_height - 13 * mm, header_text)
    canvas.setStrokeColor(GRID)
    canvas.setLineWidth(0.6)
    canvas.line(doc.leftMargin, page_height - 17 * mm, page_width - doc.rightMargin, page_height - 17 * mm)
    canvas.line(doc.leftMargin, 15 * mm, page_width - doc.rightMargin, 15 * mm)
    canvas.setFillColor(MUTED)
    canvas.setFont(doc.ascend_font_regular, 7.5)
    footer_width = page_width - doc.leftMargin - doc.rightMargin - 35 * mm
    footer_text = _fit_canvas_text(doc.footer_identity, doc.ascend_font_regular, 7.5, footer_width)
    canvas.drawString(doc.leftMargin, 10.5 * mm, footer_text)
    canvas.drawRightString(page_width - doc.rightMargin, 10.5 * mm, f"Page {canvas.getPageNumber()}")
    canvas.restoreState()


def render_document_pdf(snapshot, *, document_reference, revision, generated_at):
    regular, bold = _ensure_fonts(snapshot)
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, title=snapshot["title"], author=snapshot.get("owner", {}).get("name") or "",
        leftMargin=19 * mm, rightMargin=19 * mm, topMargin=24 * mm, bottomMargin=22 * mm,
    )
    doc.ascend_font_regular = regular
    doc.ascend_font_bold = bold
    doc.professional_identity = snapshot.get("owner", {}).get("name") or ""
    doc.footer_identity = snapshot.get("owner", {}).get("website") or ""
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="AscendTitle", parent=styles["Title"], fontName=bold, fontSize=22, leading=27, textColor=BRAND_INK, alignment=TA_LEFT, spaceAfter=7 * mm))
    styles.add(ParagraphStyle(name="AscendSection", parent=styles["Heading2"], fontName=bold, fontSize=12, leading=15, textColor=BRAND_TEAL, spaceBefore=5 * mm, spaceAfter=2 * mm, keepWithNext=True))
    styles.add(ParagraphStyle(name="AscendBody", parent=styles["BodyText"], fontName=regular, fontSize=9, leading=13, textColor=BRAND_INK, spaceAfter=2 * mm, splitLongWords=True))
    styles.add(ParagraphStyle(name="AscendSmall", parent=styles["BodyText"], fontName=regular, fontSize=7.7, leading=10.5, textColor=MUTED, spaceAfter=1.5 * mm, splitLongWords=True))
    styles.add(ParagraphStyle(name="AscendTable", parent=styles["BodyText"], fontName=regular, fontSize=8.2, leading=11, textColor=BRAND_INK, splitLongWords=True))
    styles.add(ParagraphStyle(name="AscendTableRight", parent=styles["AscendTable"], alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name="AscendTableBold", parent=styles["AscendTable"], fontName=bold))

    story = []
    story.append(_paragraph(snapshot["title"], styles["AscendTitle"]))
    header_rows = [
        ["Document reference", document_reference],
        ["Revision", str(revision)],
        ["Generated", generated_at.astimezone(timezone.get_current_timezone()).strftime("%d %b %Y %H:%M %Z")],
    ]
    metadata = Table([[ _paragraph(k, styles["AscendSmall"]), _paragraph(v, styles["AscendSmall"]) ] for k, v in header_rows], colWidths=[42 * mm, 118 * mm])
    metadata.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), BRAND_MIST), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LINEBELOW", (0, 0), (-1, -1), 0.3, GRID),
    ]))
    story.extend([metadata, Spacer(1, 5 * mm)])

    owner = snapshot.get("owner", {})
    client = snapshot.get("client", {})
    identity_rows = []
    owner_lines = [owner.get("name"), owner.get("professional_title"), owner.get("legal_name"), owner.get("email"), owner.get("address"), owner.get("website"), owner.get("tax_registration")]
    client_lines = [client.get("name"), client.get("contact"), client.get("address")]
    if any(owner_lines):
        identity_rows.append([_paragraph("Prepared by", styles["AscendTableBold"]), _paragraph("Client", styles["AscendTableBold"])])
        identity_rows.append([_paragraph("\n".join(_text(line) for line in owner_lines if line), styles["AscendTable"]), _paragraph("\n".join(_text(line) for line in client_lines if line), styles["AscendTable"])])
    elif any(client_lines):
        identity_rows.append([_paragraph("Client", styles["AscendTableBold"]), ""])
        identity_rows.append([_paragraph("\n".join(_text(line) for line in client_lines if line), styles["AscendTable"]), ""])
    if identity_rows:
        identities = Table(identity_rows, colWidths=[80 * mm, 80 * mm])
        identities.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), BRAND_MIST), ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BOX", (0, 0), (-1, -1), 0.4, GRID), ("INNERGRID", (0, 0), (-1, -1), 0.3, GRID),
            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.extend([identities, Spacer(1, 4 * mm)])

    if snapshot.get("project_title"):
        story.append(_paragraph("Engagement: " + snapshot["project_title"], styles["AscendBody"]))
    if snapshot.get("engagement_model"):
        story.append(_paragraph("Engagement model: " + snapshot["engagement_model"], styles["AscendBody"]))
    if snapshot.get("services"):
        story.append(_paragraph("Services: " + ", ".join(snapshot["services"]), styles["AscendBody"]))
    if snapshot.get("unit_rate"):
        unit = snapshot["unit_rate"]
        story.append(_paragraph("Rate: " + _currency_amount(snapshot["currency"], unit["amount"]) + " per " + (unit.get("unit") or "unit"), styles["AscendBody"]))
    if snapshot.get("training"):
        training = snapshot["training"]
        if training.get("sessions"):
            story.append(_paragraph(f"Contracted sessions: {training['sessions']}", styles["AscendBody"]))
        if training.get("hours_per_session"):
            story.append(_paragraph("Duration per session: " + training["hours_per_session"] + " hours", styles["AscendBody"]))
        if training.get("minutes_per_session"):
            story.append(_paragraph(f"Duration per session: {training['minutes_per_session']} minutes", styles["AscendBody"]))
        if training.get("rate_per_session"):
            story.append(_paragraph("Agreed rate per session: " + _currency_amount(training.get("currency", snapshot.get("currency", "")), training["rate_per_session"]), styles["AscendBody"]))
        if training.get("curriculum"):
            story.append(_paragraph("Curriculum: " + training["curriculum"], styles["AscendBody"]))
    for key, label in [("effective_date", "Effective date"), ("issue_date", "Issue date"), ("due_date", "Due date"), ("received_on", "Receipt date"), ("valid_until", "Valid until")]:
        if snapshot.get(key):
            story.append(_paragraph(f"{label}: {snapshot[key]}", styles["AscendSmall"]))

    if snapshot.get("questionnaire_sections"):
        for section in snapshot["questionnaire_sections"]:
            story.append(_paragraph(section["heading"], styles["AscendSection"]))
            for prompt in section["prompts"]:
                story.append(_paragraph(prompt, styles["AscendBody"]))
                answer = Table([[""]], colWidths=[160 * mm], rowHeights=[9 * mm])
                answer.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.45, GRID)]))
                story.extend([answer, Spacer(1, 1.5 * mm)])

    for section in snapshot.get("sections", []):
        story.append(_paragraph(section["heading"], styles["AscendSection"]))
        story.append(_paragraph(section["body"], styles["AscendBody"]))

    milestones = snapshot.get("milestones", [])
    if milestones:
        story.append(_paragraph("Milestones and delivery items", styles["AscendSection"]))
        rows = [[_paragraph("Milestone", styles["AscendTableBold"]), _paragraph("Deliverable", styles["AscendTableBold"]), _paragraph("Amount / status", styles["AscendTableBold"]), _paragraph("Due", styles["AscendTableBold"])]]
        for item in milestones:
            amount = _currency_amount(snapshot.get("currency", ""), item["amount"]) if item.get("amount") else (item.get("status") or "Not priced")
            rows.append([_paragraph(item.get("title"), styles["AscendTable"]), _paragraph(item.get("deliverable"), styles["AscendTable"]), _paragraph(amount, styles["AscendTable"]), _paragraph(item.get("due_date"), styles["AscendTable"] )])
        story.append(_long_table(rows, [35 * mm, 72 * mm, 33 * mm, 20 * mm]))

    if snapshot.get("acceptance"):
        story.append(_paragraph("Recorded acceptance", styles["AscendSection"]))
        for item in snapshot["acceptance"]:
            story.append(_paragraph(f"{item['milestone']} · {item['result']} · {item['recorded_on']}", styles["AscendBody"]))

    if snapshot.get("items"):
        story.append(_paragraph("Items", styles["AscendSection"]))
        rows = [[_paragraph(label, styles["AscendTableBold"]) for label in ("Description", "Qty", "Unit amount", "Line total")]]
        for item in snapshot["items"]:
            rows.append([
                _paragraph(item.get("description"), styles["AscendTable"]),
                _paragraph(item.get("quantity"), styles["AscendTableRight"]),
                _paragraph(_currency_amount(snapshot.get("currency", ""), item.get("unit_amount", "0")), styles["AscendTableRight"]),
                _paragraph(_currency_amount(snapshot.get("currency", ""), item.get("total", "0")), styles["AscendTableRight"]),
            ])
        story.append(_long_table(rows, [76 * mm, 18 * mm, 34 * mm, 32 * mm]))

    if snapshot.get("amounts"):
        story.append(_paragraph("Commercial summary", styles["AscendSection"]))
        amount_rows = []
        for item in snapshot["amounts"]:
            label_style = styles["AscendTableBold"] if item.get("emphasis") else styles["AscendTable"]
            amount_style = styles["AscendTableBold"] if item.get("emphasis") else styles["AscendTableRight"]
            amount_rows.append([_paragraph(item["label"], label_style), _paragraph(_currency_amount(snapshot.get("currency", ""), item["amount"]), amount_style)])
        amount_table = Table(amount_rows, colWidths=[98 * mm, 62 * mm], hAlign="LEFT")
        amount_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.3, GRID),
            ("BACKGROUND", (0, -1), (-1, -1), BRAND_MIST), ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        story.append(amount_table)

    payment_instructions = snapshot.get("payment_instructions") or owner.get("payment_instructions")
    payment_document_types = {
        FinalizedDocument.Type.INVOICE, FinalizedDocument.Type.CREDIT_NOTE,
        FinalizedDocument.Type.PAYMENT_RECEIPT,
    }
    if payment_instructions and snapshot.get("document_type") in payment_document_types:
        story.append(_paragraph("Payment instructions", styles["AscendSection"]))
        story.append(_paragraph(payment_instructions, styles["AscendBody"]))
    if snapshot.get("notes"):
        story.append(_paragraph("Notes", styles["AscendSection"]))
        for note in snapshot["notes"]:
            story.append(_paragraph(note, styles["AscendSmall"]))

    doc.build(story, onFirstPage=_draw_page, onLaterPages=_draw_page)
    data = buffer.getvalue()
    _validate_pdf(data, document_reference)
    return data


def _long_table(rows, widths):
    table = LongTable(rows, colWidths=widths, repeatRows=1, splitByRow=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND_MIST), ("TEXTCOLOR", (0, 0), (-1, 0), BRAND_INK),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("GRID", (0, 0), (-1, -1), 0.35, GRID),
        ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return table


def _validate_pdf(data, document_reference):
    if not data.startswith(b"%PDF-"):
        raise ValidationError("PDF generation did not produce a valid PDF header.")
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if not reader.pages:
            raise ValidationError("Generated PDF contains no pages.")
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:
        if isinstance(exc, ValidationError):
            raise
        raise ValidationError("Generated PDF could not be reopened for structural validation.") from exc
    if document_reference not in extracted:
        raise ValidationError("Generated PDF reference could not be verified after text extraction.")
    return len(reader.pages), extracted


def get_source_model(document_type):
    try:
        return SOURCE_MODELS[document_type]
    except KeyError as exc:
        raise ValidationError("Unsupported document type.") from exc


def get_document_source(document_type, source_pk):
    model = get_source_model(document_type)
    querysets = {
        Opportunity: Opportunity.objects.select_related("company", "contact"),
        QuoteVersion: QuoteVersion.objects.select_related("quote__opportunity__company", "quote__opportunity__contact").prefetch_related("services"),
        Agreement: Agreement.objects.select_related("quote_version__quote__opportunity__company", "quote_version__quote__opportunity__contact").prefetch_related("quote_version__services"),
        ChangeRequest: ChangeRequest.objects.select_related("project__agreement__quote_version__quote__opportunity__company", "project__agreement__quote_version__quote__opportunity__contact"),
        Project: Project.objects.select_related("agreement__quote_version__quote__opportunity__company", "agreement__quote_version__quote__opportunity__contact").prefetch_related("milestones"),
        Invoice: Invoice.objects.select_related("project__agreement__quote_version__quote__opportunity__company", "project__agreement__quote_version__quote__opportunity__contact").prefetch_related("lines"),
        CreditNote: CreditNote.objects.select_related("invoice__project__agreement__quote_version__quote__opportunity__company", "invoice__project__agreement__quote_version__quote__opportunity__contact"),
        Payment: Payment.objects.prefetch_related("allocations__invoice"),
    }
    try:
        return querysets[model].get(pk=source_pk)
    except model.DoesNotExist:
        raise


def build_document_snapshot(document_type, source, owner_profile=None, questionnaire_sections=None):
    return _snapshot_for(document_type, source, owner_profile, questionnaire_sections)


def finalize_document(document_type, source, owner_profile=None, questionnaire_sections=None, *, expected_source_hash=None):
    if document_type not in SOURCE_MODELS or not isinstance(source, SOURCE_MODELS[document_type]):
        raise ValidationError("The selected source record does not match this document type.")
    # Finalize a snapshot of persisted facts, not unsaved/default-scaled model
    # attributes on a caller's in-memory instance.
    source = get_document_source(document_type, source.pk)
    source_snapshot = build_document_snapshot(document_type, source, owner_profile, questionnaire_sections)
    source_hash = document_snapshot_hash(source_snapshot)
    if expected_source_hash and expected_source_hash != source_hash:
        raise ValidationError("The source changed after preview. Review the current version before finalizing it.")
    content_type = ContentType.objects.get_for_model(source, for_concrete_model=True)
    identity = {
        "document_type": document_type,
        "source_content_type": content_type,
        "source_object_id": source.pk,
    }
    for attempt in range(4):
        existing = FinalizedDocument.objects.filter(
            **identity, source_snapshot_sha256=source_hash,
        ).first()
        if existing:
            return existing, False

        current = FinalizedDocument.objects.filter(**identity).aggregate(
            max_revision=Max("revision"),
        )["max_revision"] or 0
        revision = current + 1
        generated_at = timezone.now()
        reference = f"{REFERENCE_PREFIX[document_type]}-{generated_at:%Y%m%d}-{secrets.token_hex(4).upper()}"
        persisted_snapshot = {
            **source_snapshot,
            "document_reference": reference,
            "revision": revision,
            "generated_at": generated_at.isoformat(),
            # Finalization is not an issue, send, or acceptance event.
            "issued_at": "",
        }
        # PDF rendering can take appreciable time. Do it before obtaining
        # SQLite's writer reservation; keep the transaction to the checks and
        # insert only.
        pdf = render_document_pdf(
            persisted_snapshot, document_reference=reference,
            revision=revision, generated_at=generated_at,
        )
        try:
            with transaction.atomic():
                # Re-read both business facts and owner identity after rendering.
                # SQLite's writer transaction then prevents another write from
                # slipping between this comparison and the immutable insert.
                committed_source = get_document_source(document_type, source.pk)
                if owner_profile is not None:
                    try:
                        committed_owner = OwnerProfile.objects.get(pk=owner_profile.pk)
                    except OwnerProfile.DoesNotExist:
                        committed_owner = None
                else:
                    committed_owner = None
                committed_snapshot = build_document_snapshot(
                    document_type, committed_source, committed_owner, questionnaire_sections,
                )
                if document_snapshot_hash(committed_snapshot) != source_hash:
                    raise ValidationError("The source or professional identity changed while the PDF was rendering. Refresh the preview and confirm the current terms before finalizing.")
                existing = FinalizedDocument.objects.filter(
                    **identity, source_snapshot_sha256=source_hash,
                ).first()
                if existing:
                    return existing, False
                current_in_transaction = FinalizedDocument.objects.filter(**identity).aggregate(
                    max_revision=Max("revision"),
                )["max_revision"] or 0
                if current_in_transaction != current:
                    # Another revision landed while this PDF was being rendered.
                    # Leave the transaction quickly and render with its revision.
                    continue
                # Keep a savepoint around the insert. If a concurrent writer wins a
                # unique constraint, the savepoint exits before an outer query/retry.
                with transaction.atomic():
                    record = FinalizedDocument.objects.create(
                        document_type=document_type,
                        document_reference=reference,
                        revision=revision,
                        source_content_type=content_type,
                        source_object_id=source.pk,
                        source_snapshot=persisted_snapshot,
                        source_snapshot_sha256=source_hash,
                        pdf_content=pdf,
                        pdf_sha256=sha256(pdf).hexdigest(),
                        issued_at=None,
                    )
            return record, True
        except IntegrityError:
            # The transaction has exited cleanly. Never query inside the atomic
            # block that was marked broken by the failed unique insert.
            existing = FinalizedDocument.objects.filter(
                **identity, source_snapshot_sha256=source_hash,
            ).first()
            if existing:
                return existing, False
            if attempt == 3:
                raise
        except OperationalError as exc:
            message = str(exc).casefold()
            if not any(marker in message for marker in ("database is locked", "database is busy", "locked")) or attempt == 3:
                raise
        time.sleep(min(0.05 * (attempt + 1), 0.2))
    raise IntegrityError("Could not safely allocate a document revision after bounded retries.")

