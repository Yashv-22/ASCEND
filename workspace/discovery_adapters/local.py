import csv
import email.utils
import io
import json
import re
from email import policy
from email.parser import BytesParser
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser

from django.core.exceptions import ValidationError
from django.utils import timezone

from workspace.models import DiscoveryItem
from workspace.services import normalize_url, normalized_text


MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_ITEMS = 500
MAX_EXCERPT_LENGTH = 12000
MAX_REQUIREMENTS = 30
MAX_EVIDENCE_REFERENCES = 10
ALLOWED_FIELDS = {
    "title", "source_record_id", "source_url", "original_text", "source_text", "excerpt",
    "published_at", "published_date", "engagement_type", "company", "company_hint",
    "technical_requirements", "geographic_restriction", "compensation_evidence", "budget_min",
    "budget_max", "currency", "contact_channel", "contact_evidence", "evidence_references",
}


def _parse_datetime(value):
    value = str(value or "").strip()
    if not value:
        return None
    try:
        if len(value) == 10:
            parsed = datetime.combine(date.fromisoformat(value), time.min)
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Use an ISO date or timestamp for publication time.") from exc
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _parse_amount(value, field):
    if value in (None, ""):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a decimal amount.") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{field} must be a non-negative finite amount.")
    if amount.as_tuple().exponent < -2 or amount.adjusted() > 9:
        raise ValueError(f"{field} supports up to 2 decimal places and 12 digits.")
    return amount


def _parse_requirements(value):
    if value in (None, ""):
        return []
    if isinstance(value, str):
        values = [line.strip() for line in re.split(r"[\n;]+", value) if line.strip()]
    elif isinstance(value, list):
        values = [str(item).strip() for item in value if str(item).strip()]
    else:
        raise ValueError("technical_requirements must be a list or text.")
    if len(values) > MAX_REQUIREMENTS or any(len(item) > 240 for item in values):
        raise ValueError("Technical requirements are limited to 30 entries of 240 characters.")
    return values


def _parse_evidence_references(value):
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise ValueError("evidence_references must be a list of labeled URLs.")
    if len(value) > MAX_EVIDENCE_REFERENCES:
        raise ValueError("At most 10 evidence references may be imported per item.")
    result = []
    for reference in value:
        if not isinstance(reference, dict):
            raise ValueError("Each evidence reference must be an object with a label and URL.")
        label = str(reference.get("label", "")).strip()[:120]
        url = str(reference.get("url", "")).strip()
        if not label or not url:
            raise ValueError("Each evidence reference needs a label and URL.")
        normalize_url(url)
        result.append({"label": label, "url": url})
    return result


def normalize_candidate(raw):
    if not isinstance(raw, dict):
        raise ValueError("Each item must be an object.")
    source = {str(key).strip().casefold(): value for key, value in raw.items()}
    extras = set(source) - ALLOWED_FIELDS
    if extras:
        raise ValueError("Unexpected field(s): " + ", ".join(sorted(extras)[:8]))
    title = str(source.get("title") or "").strip()
    original_text = str(source.get("original_text") or source.get("source_text") or source.get("excerpt") or "").strip()
    source_url = str(source.get("source_url") or "").strip()
    if not title:
        raise ValueError("Missing title.")
    if not source_url and not original_text:
        raise ValueError("Provide a source URL or relevant source text / owner note.")
    normalized_url = normalize_url(source_url) if source_url else ""
    if len(title) > 220 or len(source_url) > 1000 or len(original_text) > MAX_EXCERPT_LENGTH:
        raise ValueError("Title, source URL or source excerpt exceeds the import limit.")
    engagement = str(source.get("engagement_type") or DiscoveryItem.EngagementType.UNKNOWN).strip()
    if engagement not in DiscoveryItem.EngagementType.values:
        raise ValueError("Unknown engagement_type. Leave it blank or use a supported explicit type.")
    currency = str(source.get("currency") or "").strip().upper()
    if currency and not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("currency must be a three-letter ISO code.")
    budget_min = _parse_amount(source.get("budget_min"), "budget_min")
    budget_max = _parse_amount(source.get("budget_max"), "budget_max")
    if budget_min is not None and budget_max is not None and budget_min > budget_max:
        raise ValueError("budget_min cannot exceed budget_max.")
    if (budget_min is not None or budget_max is not None) and not currency:
        raise ValueError("currency is required when an explicit budget amount is provided.")
    contact_channel = str(source.get("contact_channel") or "").strip()
    contact_evidence = str(source.get("contact_evidence") or "").strip()
    if len(contact_channel) > 240 or len(contact_evidence) > 400:
        raise ValueError("Contact channel or evidence exceeds its import limit.")
    if contact_channel and not contact_evidence:
        raise ValueError("A published business contact channel needs its evidence reference.")
    published = _parse_datetime(source.get("published_at") or source.get("published_date"))
    requirements = _parse_requirements(source.get("technical_requirements"))
    evidence_refs = _parse_evidence_references(source.get("evidence_references"))
    company_hint = str(source.get("company_hint") or source.get("company") or "").strip()
    if len(company_hint) > 200:
        raise ValueError("company_hint exceeds 200 characters.")
    source_record_id = str(source.get("source_record_id") or "").strip()
    if len(source_record_id) > 200:
        raise ValueError("source_record_id exceeds 200 characters.")
    geo = str(source.get("geographic_restriction") or "").strip()
    comp = str(source.get("compensation_evidence") or "").strip()
    if len(geo) > 240 or len(comp) > 400:
        raise ValueError("Geographic or compensation evidence exceeds its import limit.")
    fingerprint_basis = f"{normalized_url}\n{normalized_text(title)}\n{normalized_text(original_text)}"
    import hashlib
    fingerprint = hashlib.sha256(fingerprint_basis.encode("utf-8")).hexdigest()
    return {
        "title": title,
        "company_hint": company_hint,
        "source_record_id": source_record_id,
        "source_url": source_url,
        "normalized_url": normalized_url,
        "original_text": original_text,
        "published_at": published,
        "engagement_type": engagement,
        "classification_basis": "source" if engagement != DiscoveryItem.EngagementType.UNKNOWN else "unknown",
        "technical_requirements": requirements,
        "evidence_references": evidence_refs,
        "geographic_restriction": geo,
        "compensation_evidence": comp,
        "budget_min": budget_min,
        "budget_max": budget_max,
        "currency": currency,
        "contact_channel": contact_channel,
        "contact_evidence": contact_evidence,
        "content_fingerprint": fingerprint,
    }


def parse_csv_upload(upload):
    content = upload.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise ValidationError("Import files are limited to 2 MB.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("CSV must use UTF-8 encoding.") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames or "title" not in {str(name or "").strip().casefold() for name in reader.fieldnames}:
        raise ValidationError("CSV needs a title header.")
    normalized_headers = [str(name or "").strip().casefold() for name in reader.fieldnames]
    if len(normalized_headers) != len(set(normalized_headers)):
        raise ValidationError("CSV contains duplicate header names.")
    results = []
    for row_number, raw in enumerate(reader, start=2):
        if len(results) >= MAX_IMPORT_ITEMS:
            raise ValidationError(f"Imports are limited to {MAX_IMPORT_ITEMS} rows.")
        errors = []
        if raw.get(None):
            errors.append("This row has more values than the header defines.")
        try:
            item = normalize_candidate(raw)
        except (ValueError, ValidationError) as exc:
            errors.extend(getattr(exc, "messages", [str(exc)]))
            item = {"title": str(raw.get("title", ""))[:220]}
        results.append({"row_number": row_number, "data": item, "errors": errors, "status": "error" if errors else "ready"})
    return results


def parse_json_upload(upload):
    content = upload.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise ValidationError("Import files are limited to 2 MB.")
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("JSON must be valid UTF-8 JSON.") from exc
    if isinstance(payload, dict):
        unknown = set(payload) - {"items", "schema_version", "source"}
        if unknown:
            raise ValidationError("JSON root contains unsupported fields: " + ", ".join(sorted(unknown)[:8]))
        rows = payload.get("items")
    else:
        rows = payload
    if not isinstance(rows, list):
        raise ValidationError("JSON must contain an array of items, or an object with an items array.")
    if len(rows) > MAX_IMPORT_ITEMS:
        raise ValidationError(f"Imports are limited to {MAX_IMPORT_ITEMS} items.")
    results = []
    for row_number, raw in enumerate(rows, start=1):
        errors = []
        try:
            item = normalize_candidate(raw)
        except (ValueError, ValidationError) as exc:
            errors.extend(getattr(exc, "messages", [str(exc)]))
            item = {"title": str(raw.get("title", ""))[:220] if isinstance(raw, dict) else ""}
        results.append({"row_number": row_number, "data": item, "errors": errors, "status": "error" if errors else "ready"})
    return results


class _EmailHTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in {"script", "style"}:
            self.skip_depth += 1

    def handle_endtag(self, tag):
        if tag.casefold() in {"script", "style"} and self.skip_depth:
            self.skip_depth -= 1

    def handle_data(self, data):
        if not self.skip_depth and data.strip():
            self.parts.append(" ".join(data.split()))


def parse_eml_upload(upload):
    """Extract one owner-selected email's subject, plain body and provenance locally."""
    content = upload.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise ValidationError("Email files are limited to 2 MB.")
    try:
        message = BytesParser(policy=policy.default).parsebytes(content)
    except Exception as exc:
        raise ValidationError("This is not a readable .eml message.") from exc
    title = str(message.get("Subject", "")).strip()
    if not title:
        raise ValidationError("The email must have a subject so the review item is identifiable.")
    title = title[:220]
    text_parts = []
    html_parts = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.get_content_disposition() == "attachment":
            continue
        content_type = part.get_content_type().casefold()
        if content_type not in {"text/plain", "text/html"}:
            continue
        try:
            body = part.get_content()
        except (LookupError, UnicodeError, KeyError):
            continue
        if not isinstance(body, str):
            continue
        if content_type == "text/plain":
            text_parts.append(body)
        else:
            parser = _EmailHTMLText()
            parser.feed(body)
            parser.close()
            html_parts.append(" ".join(parser.parts))
    original_text = "\n\n".join(text_parts).strip() or "\n\n".join(html_parts).strip()
    original_text = original_text[:MAX_EXCERPT_LENGTH]
    if not original_text:
        raise ValidationError("The email has no readable plain-text or HTML body; attachments are not imported.")
    published = None
    try:
        published = email.utils.parsedate_to_datetime(str(message.get("Date", "")))
    except (TypeError, ValueError, OverflowError):
        pass
    if published and timezone.is_naive(published):
        published = published.replace(tzinfo=timezone.get_current_timezone())
    links = []
    for match in re.finditer(r"https?://[^\s<>\"']+", original_text, re.IGNORECASE):
        candidate_url = match.group(0).rstrip(".,);]}")
        try:
            canonical = normalize_url(candidate_url)
        except ValidationError:
            continue
        if canonical not in {item["url"] for item in links}:
            links.append({"label": f"Link from owner-supplied email ({len(links) + 1})", "url": candidate_url})
        if len(links) >= MAX_EVIDENCE_REFERENCES:
            break
    source_url = links[0]["url"] if links else ""
    candidate = normalize_candidate({
        "title": title,
        "source_record_id": str(message.get("Message-ID", "")).strip()[:200],
        "source_url": source_url,
        "original_text": original_text,
        "published_at": published,
        "evidence_references": links,
    })
    return [{"row_number": 1, "data": candidate, "errors": [], "status": "ready"}]
