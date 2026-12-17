import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import Opportunity
from .services import find_duplicate, normalize_url, normalized_text


MAX_CSV_ROWS = 500
ALLOWED_HEADERS = {
    "title", "opportunity_type", "company", "contact_name", "contact_role",
    "business_contact_method", "contact_evidence", "source_url", "source_text",
    "requirement_summary", "source_label", "published_date", "budget_min", "budget_max",
    "currency", "engagement_type", "deadline",
}


def _clean_row(raw, number):
    row = {
        str(k or "").strip().casefold(): str(v or "").strip()
        for k, v in raw.items()
        if k is not None
    }
    extras = sorted(set(row) - ALLOWED_HEADERS - {""})
    errors = []
    if extras:
        errors.append("Unexpected column(s): " + ", ".join(extras))
    if raw.get(None):
        errors.append("This row has more values than the header defines.")
    title = row.get("title", "")
    url = row.get("source_url", "")
    source_text = row.get("source_text", "")
    summary = row.get("requirement_summary", "") or source_text
    if not title:
        errors.append("Missing title.")
    if not url and not source_text:
        errors.append("Add source_url or source_text as provenance.")
    normalized = ""
    if url:
        try:
            normalized = normalize_url(url)
        except ValidationError as exc:
            errors.append("Invalid source_url: " + "; ".join(exc.messages))

    kinds = dict(Opportunity.Kind.choices)
    kind = row.get("opportunity_type", "") or Opportunity.Kind.UNCLASSIFIED
    if kind not in kinds:
        errors.append(f"Unknown opportunity_type '{kind}'. Use one of: {', '.join(kinds)}.")

    parsed = {"title": title, "kind": kind, "requirement_summary": summary, "source_url": url, "source_text": source_text, "company_name": row.get("company", ""), "contact_name": row.get("contact_name", ""), "contact_role": row.get("contact_role", ""), "business_contact_method": row.get("business_contact_method", ""), "contact_evidence": row.get("contact_evidence", ""), "source_label": row.get("source_label", ""), "engagement_type": row.get("engagement_type", ""), "currency": row.get("currency", "").upper()}
    max_lengths = {
        "title": 220, "source_url": 1000, "company_name": 200, "contact_name": 160,
        "contact_role": 120, "business_contact_method": 240, "contact_evidence": 400,
        "source_label": 100, "engagement_type": 30, "source_text": 6000,
        "requirement_summary": 6000,
    }
    for field, limit in max_lengths.items():
        if len(parsed.get(field, "")) > limit:
            errors.append(f"{field} exceeds the {limit}-character import limit.")
    if parsed["business_contact_method"] and not parsed["contact_evidence"]:
        errors.append("contact_evidence is required when a business contact method is provided.")
    for field, key in [("published_date", "published_at"), ("deadline", "deadline")]:
        value = row.get(field, "")
        if value:
            try:
                parsed_date = datetime.strptime(value, "%Y-%m-%d").date()
                parsed[key] = parsed_date.isoformat()
            except ValueError:
                errors.append(f"{field} must use YYYY-MM-DD.")
    for field in ("budget_min", "budget_max"):
        value = row.get(field, "")
        if value:
            try:
                amount = Decimal(value)
                if amount < 0 or not amount.is_finite():
                    raise InvalidOperation
                parsed[field] = amount
            except (InvalidOperation, ValueError):
                errors.append(f"{field} must be a non-negative decimal amount.")
    if parsed.get("budget_min") is not None and parsed.get("budget_max") is not None and parsed["budget_min"] > parsed["budget_max"]:
        errors.append("budget_max must be at least budget_min.")
    if (parsed.get("budget_min") is not None or parsed.get("budget_max") is not None) and not parsed["currency"]:
        errors.append("currency is required when a budget is provided.")
    if parsed["currency"] and not re.fullmatch(r"[A-Z]{3}", parsed["currency"]):
        errors.append("currency must be a three-letter ISO code.")

    duplicate = None
    if not errors and title and (url or source_text):
        duplicate = find_duplicate(url, title, source_text or summary)
    return {"row_number": number, "data": parsed, "errors": errors, "normalized_url": normalized, "duplicate_id": duplicate.pk if duplicate else None, "duplicate_title": duplicate.title if duplicate else ""}


def preview_csv(upload):
    try:
        content = upload.read(2 * 1024 * 1024 + 1)
        if len(content) > 2 * 1024 * 1024:
            raise ValidationError("CSV uploads are limited to 2 MB.")
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("CSV must be UTF-8 encoded.") from exc
    stream = io.StringIO(text, newline="")
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise ValidationError("CSV needs a header row.")
    headers = [str(name or "").strip().casefold() for name in reader.fieldnames]
    if len(headers) != len(set(headers)):
        raise ValidationError("CSV contains duplicate header names.")
    if "title" not in headers:
        raise ValidationError("CSV must include a title column.")
    rows = []
    within_batch = {}
    for number, raw in enumerate(reader, start=2):
        if len(rows) >= MAX_CSV_ROWS:
            raise ValidationError(f"CSV is limited to {MAX_CSV_ROWS} data rows.")
        item = _clean_row(raw, number)
        data = item["data"]
        fingerprint_key = item["normalized_url"] or "text:" + normalized_text(data["title"]) + ":" + normalized_text(data["source_text"])
        if item["errors"]:
            item["status"] = "error"
        elif item["duplicate_id"]:
            item["status"] = "duplicate"
        elif fingerprint_key in within_batch:
            item["status"] = "duplicate"
            item["duplicate_title"] = data["title"]
            item["duplicate_row"] = within_batch[fingerprint_key]
        else:
            item["status"] = "valid"
            within_batch[fingerprint_key] = item["row_number"]
        rows.append(item)
    return {"rows": rows, "filename": upload.name, "total": len(rows), "valid": sum(r["status"] == "valid" for r in rows), "duplicates": sum(r["status"] == "duplicate" for r in rows), "errors": sum(r["status"] == "error" for r in rows)}
