import hashlib
import calendar
import re
from difflib import SequenceMatcher
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Max, Q, Sum
from django.utils import timezone

from .models import (
    Activity,
    AcquisitionRankingConfig,
    AcceptanceRecord,
    ChangeApplication,
    ChangeRequest,
    Agreement,
    TrainingEngagement,
    TrainingSession,
    Company,
    Contact,
    CommercialQuote,
    CreditNote,
    DiscoveryBrief,
    DiscoveryItem,
    DiscoveryRun,
    DiscoverySourceConfig,
    Expense,
    Evidence,
    FollowUpTask,
    Invoice,
    InvoiceLine,
    InvoiceSequence,
    FutureInvoiceScheduleItem,
    WorkLogInvoiceAllocation,
    Milestone,
    Opportunity,
    OutreachDraft,
    Payment,
    PaymentAllocation,
    PaymentReversal,
    Project,
    QuoteVersion,
    RecurringEngagement,
    RecurringInvoiceDraft,
    Requirement,
    SearchPack,
    Service,
    WorkLog,
)


ALLOWED_STAGE_MOVES = {
    Opportunity.Stage.INBOX: {
        Opportunity.Stage.RESEARCHING,
        Opportunity.Stage.QUALIFIED,
        Opportunity.Stage.CONTACT_READY,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.DISQUALIFIED,
        Opportunity.Stage.LOST,
    },
    Opportunity.Stage.RESEARCHING: {
        Opportunity.Stage.INBOX,
        Opportunity.Stage.QUALIFIED,
        Opportunity.Stage.CONTACT_READY,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.DISQUALIFIED,
        Opportunity.Stage.LOST,
    },
    Opportunity.Stage.QUALIFIED: {
        Opportunity.Stage.RESEARCHING,
        Opportunity.Stage.CONTACT_READY,
        Opportunity.Stage.REPLIED,
        Opportunity.Stage.DISCOVERY,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.DISQUALIFIED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.CONTACT_READY: {
        Opportunity.Stage.QUALIFIED,
        Opportunity.Stage.CONTACTED,
        Opportunity.Stage.REPLIED,
        Opportunity.Stage.DISCOVERY,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.DISQUALIFIED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.CONTACTED: {
        Opportunity.Stage.REPLIED,
        Opportunity.Stage.DISCOVERY,
        Opportunity.Stage.PROPOSAL,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.REPLIED: {
        Opportunity.Stage.DISCOVERY,
        Opportunity.Stage.PROPOSAL,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.DISCOVERY: {
        Opportunity.Stage.REPLIED,
        Opportunity.Stage.PROPOSAL,
        Opportunity.Stage.NEGOTIATING,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.PROPOSAL: {
        Opportunity.Stage.DISCOVERY,
        Opportunity.Stage.NEGOTIATING,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.NEGOTIATING: {
        Opportunity.Stage.PROPOSAL,
        Opportunity.Stage.PARKED,
        Opportunity.Stage.LOST,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.PARKED: {
        Opportunity.Stage.INBOX,
        Opportunity.Stage.RESEARCHING,
        Opportunity.Stage.QUALIFIED,
        Opportunity.Stage.CONTACT_READY,
        Opportunity.Stage.CONTACTED,
        Opportunity.Stage.REPLIED,
        Opportunity.Stage.DISCOVERY,
        Opportunity.Stage.PROPOSAL,
        Opportunity.Stage.NEGOTIATING,
        Opportunity.Stage.LOST,
        Opportunity.Stage.DISQUALIFIED,
        Opportunity.Stage.WON,
    },
    Opportunity.Stage.LOST: {Opportunity.Stage.PARKED, Opportunity.Stage.RESEARCHING},
    Opportunity.Stage.DISQUALIFIED: set(),
    Opportunity.Stage.WON: set(),
}


class ConcurrentDraftConflict(ValidationError):
    """Raised when an intake draft changed after the owner opened it."""


def normalize_url(url):
    """Normalize an owner-entered link for duplicate detection; never fetch it."""
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValidationError("Source URL has an invalid host or port.") from exc
    if scheme not in {"http", "https"} or not hostname:
        raise ValidationError("Source links must use http or https.")
    if parts.username or parts.password:
        raise ValidationError("Do not include credentials in a source link.")
    host = hostname.lower()
    if port:
        host = f"{host}:{port}"
    path = parts.path.rstrip("/") or "/"
    query = "&".join(sorted(
        item for item in parts.query.split("&")
        if item and not item.lower().startswith(("utm_", "fbclid=", "gclid="))
    ))
    return urlunsplit((scheme, host, path, query, ""))


def normalized_text(value):
    return " ".join((value or "").casefold().split())


def evidence_fingerprint(source_url, title, source_text):
    normalized = normalize_url(source_url)
    key = f"url:{normalized}" if normalized else f"text:{normalized_text(title)}:{normalized_text(source_text)}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def find_duplicate(source_url, title, source_text):
    normalized = normalize_url(source_url)
    if normalized:
        found = Evidence.objects.filter(normalized_url=normalized).select_related("opportunity").first()
        if found:
            return found.opportunity
    fingerprint = evidence_fingerprint(source_url, title, source_text)
    found = Evidence.objects.filter(fingerprint=fingerprint).select_related("opportunity").first()
    return found.opportunity if found else None


@transaction.atomic
def create_capture(data):
    duplicate = find_duplicate(data.get("source_url", ""), data["title"], data["source_text"])
    if duplicate:
        return duplicate, False

    company = None
    company_name = (data.get("company_name") or "").strip()
    if company_name:
        company, _ = Company.objects.get_or_create(name=company_name)

    contact = None
    contact_name = (data.get("contact_name") or "").strip()
    contact_method = (data.get("business_contact_method") or "").strip()
    contact_role = (data.get("contact_role") or "").strip()
    if contact_name or contact_method or contact_role:
        contact = None
        if contact_method:
            contact = Contact.objects.filter(
                company=company,
                business_contact_method__iexact=contact_method,
            ).first()
        if not contact:
            contact = Contact.objects.create(
                company=company,
                name=contact_name,
                role=contact_role,
                business_contact_method=contact_method,
                contact_evidence=(data.get("contact_evidence") or "").strip(),
            )

    opportunity = Opportunity.objects.create(
        company=company,
        contact=contact,
        title=data["title"].strip(),
        kind=data.get("kind") or Opportunity.Kind.UNCLASSIFIED,
        requirement_summary=data["requirement_summary"].strip(),
        source_label=(data.get("source_label") or "").strip(),
        published_at=data.get("published_at"),
        budget_min=data.get("budget_min"),
        budget_max=data.get("budget_max"),
        currency=(data.get("currency") or "").strip().upper(),
        engagement_type=(data.get("engagement_type") or "").strip(),
        deadline=data.get("deadline"),
    )
    url = data.get("source_url", "").strip()
    excerpt = (data.get("source_text") or "").strip()
    if not excerpt:
        excerpt = data["requirement_summary"].strip()
    normalized = normalize_url(url)
    fp = evidence_fingerprint(url, opportunity.title, excerpt)
    Evidence.objects.create(
        opportunity=opportunity,
        source_url=url,
        normalized_url=normalized,
        source_text=excerpt,
        kind=Evidence.Kind.OBSERVED if url else Evidence.Kind.OWNER_NOTE,
        published_at=data.get("published_at"),
        fingerprint=fp,
    )
    Activity.objects.create(
        opportunity=opportunity,
        kind=Activity.Kind.CAPTURED,
        summary="Captured for owner review",
        details=f"Source: {url or 'Owner-entered note'}",
    )
    return opportunity, True


@transaction.atomic
def record_discovery_run(
    source, *, items, row_errors=0, diagnostics=None, run_mode="import",
    run=None, next_cursor="", etag="", last_modified="", not_modified=False,
):
    """Persist source-backed candidates without promoting them to the sales pipeline."""
    source = DiscoverySourceConfig.objects.select_for_update().get(pk=source.pk)
    now = timezone.now()
    if run is None:
        run = DiscoveryRun.objects.create(
            source=source, run_mode=run_mode, status=DiscoveryRun.Status.RUNNING,
            items_seen=len(items) + row_errors, row_errors=row_errors,
            diagnostics=diagnostics or {},
        )
    added = 0
    skipped = 0
    for candidate in ([] if not_modified else items):
        source_id = candidate.get("source_record_id", "")
        existing_source_item = None
        if source_id:
            existing_source_item = DiscoveryItem.objects.filter(source=source, source_record_id=source_id).first()
        if existing_source_item:
            skipped += 1
            continue

        normalized_url = candidate.get("normalized_url", "")
        exact_match = None
        if normalized_url:
            exact_match = DiscoveryItem.objects.filter(normalized_url=normalized_url).order_by("collected_at", "pk").first()
        elif candidate.get("content_fingerprint"):
            exact_match = DiscoveryItem.objects.filter(
                content_fingerprint=candidate["content_fingerprint"],
            ).first()
        if exact_match and exact_match.source_id == source.pk:
            skipped += 1
            continue

        matching_opportunity = None
        if not exact_match:
            matching_opportunity = find_duplicate(
                candidate.get("source_url", ""), candidate.get("title", ""), candidate.get("original_text", ""),
            )
        values = dict(candidate)
        values.update({
            "source": source,
            "run": run,
            "source_label_snapshot": source.name,
            "collected_at": now,
            "review_status": DiscoveryItem.ReviewStatus.DUPLICATE if exact_match or matching_opportunity else DiscoveryItem.ReviewStatus.NEW,
            "duplicate_of": exact_match,
            "duplicate_note": "Same canonical source URL appears in another source." if exact_match and exact_match.source_id != source.pk else "",
            "matching_opportunity": matching_opportunity,
        })
        try:
            with transaction.atomic():
                DiscoveryItem.objects.create(**values)
        except IntegrityError:
            skipped += 1
            continue
        added += 1

    run.items_seen = len(items) + row_errors
    run.items_added = added
    run.duplicates_skipped = skipped
    run.row_errors = row_errors
    run.diagnostics = diagnostics or {}
    run.status = (
        DiscoveryRun.Status.NOT_MODIFIED if not_modified
        else DiscoveryRun.Status.PARTIAL if row_errors
        else DiscoveryRun.Status.SUCCEEDED
    )
    run.finished_at = now
    run.save(update_fields=["items_seen", "items_added", "duplicates_skipped", "row_errors", "diagnostics", "status", "finished_at"])
    source.cursor = str(next_cursor)[:240] if next_cursor else source.cursor
    source.etag = str(etag)[:300] if etag else source.etag
    source.last_modified = str(last_modified)[:120] if last_modified else source.last_modified
    source.last_run_at = run.started_at
    source.last_success_at = now
    source.last_failure_at = now if row_errors else source.last_failure_at
    source.last_failure = f"{row_errors} invalid row(s) in the confirmed import." if row_errors else ""
    source.save(update_fields=["cursor", "etag", "last_modified", "last_run_at", "last_success_at", "last_failure_at", "last_failure", "updated_at"])
    return run


@transaction.atomic
def record_discovery_run_outcome(source, *, status, message="", diagnostics=None, run_mode="manual", run=None):
    """Record a failed or policy-skipped run without mutating discovery items."""
    source = DiscoverySourceConfig.objects.select_for_update().get(pk=source.pk)
    now = timezone.now()
    if run is None:
        run = DiscoveryRun.objects.create(source=source, run_mode=run_mode, status=status, diagnostics=diagnostics or {})
    run.status = status
    run.error_summary = str(message).replace("\r", " ").replace("\n", " ")[:300]
    run.diagnostics = diagnostics or {}
    run.finished_at = now
    run.save(update_fields=["status", "error_summary", "diagnostics", "finished_at"])
    update_fields = ["updated_at"]
    if status == DiscoveryRun.Status.FAILED:
        source.last_run_at = run.started_at
        source.last_failure_at = now
        source.last_failure = run.error_summary
        update_fields.extend(["last_run_at", "last_failure_at", "last_failure"])
    source.save(update_fields=update_fields)
    return run


def run_source_discovery(source, *, run_mode="manual"):
    """Run one explicitly configured, permission-gated network adapter."""
    from .discovery_adapters.rss import RSSAtomAdapter, _require_owner_permission

    source = DiscoverySourceConfig.objects.get(pk=source.pk)
    is_rss_source = (
        source.category == DiscoverySourceConfig.Category.RSS_ATOM
        and (source.adapter_key == RSSAtomAdapter.key or source.adapter_key.startswith(f"{RSSAtomAdapter.key}_"))
    )
    if not is_rss_source:
        return record_discovery_run_outcome(
            source, status=DiscoveryRun.Status.SKIPPED,
            message="No executable adapter is registered for this source; use its documented manual workflow.",
            diagnostics={"reason": "adapter_not_registered"}, run_mode=run_mode,
        )
    try:
        _require_owner_permission(source)
    except ValidationError as exc:
        return record_discovery_run_outcome(
            source, status=DiscoveryRun.Status.SKIPPED,
            message=" ".join(exc.messages), diagnostics={"reason": "source_policy_gate"}, run_mode=run_mode,
        )

    now = timezone.now()
    with transaction.atomic():
        locked = DiscoverySourceConfig.objects.select_for_update().get(pk=source.pk)
        try:
            _require_owner_permission(locked)
        except ValidationError as exc:
            return DiscoveryRun.objects.create(
                source=locked, run_mode=run_mode, status=DiscoveryRun.Status.SKIPPED,
                diagnostics={"reason": "source_policy_gate"},
                error_summary=" ".join(exc.messages)[:300], finished_at=now,
            )
        if locked.last_run_at:
            failures = locked.runs.filter(status=DiscoveryRun.Status.FAILED)
            if locked.last_success_at:
                failures = failures.filter(started_at__gt=locked.last_success_at)
            backoff = min(max(locked.minimum_interval_seconds, 10) * (2 ** min(failures.count(), 5)), 21600)
            age = (now - locked.last_run_at).total_seconds()
            if age < backoff:
                wait = max(1, int(backoff - age))
                return DiscoveryRun.objects.create(
                    source=locked, run_mode=run_mode, status=DiscoveryRun.Status.SKIPPED,
                    diagnostics={"reason": "minimum_interval_or_backoff", "retry_after_seconds": wait},
                    error_summary=f"Source is available to run in approximately {wait} second(s).",
                    finished_at=now,
                )
        run = DiscoveryRun.objects.create(source=locked, run_mode=run_mode, status=DiscoveryRun.Status.RUNNING)
        locked.last_run_at = now
        locked.save(update_fields=["last_run_at", "updated_at"])

    try:
        batch = RSSAtomAdapter().discover(locked, locked.cursor, min(locked.max_items_per_run, 100))
    except Exception as exc:
        messages = getattr(exc, "messages", None)
        safe_message = " ".join(messages) if messages else f"Source request failed ({type(exc).__name__})."
        return record_discovery_run_outcome(
            locked, status=DiscoveryRun.Status.FAILED, message=safe_message,
            diagnostics={"error_type": type(exc).__name__}, run_mode=run_mode, run=run,
        )

    details = dict(batch.diagnostics or {})
    row_errors = int(details.pop("invalid_entries", 0) or 0)
    try:
        return record_discovery_run(
            locked, items=batch.items, row_errors=row_errors, diagnostics=details,
            run_mode=run_mode, run=run, next_cursor=batch.next_cursor,
            etag=batch.etag, last_modified=batch.last_modified, not_modified=batch.not_modified,
        )
    except Exception as exc:
        return record_discovery_run_outcome(
            locked, status=DiscoveryRun.Status.FAILED,
            message=f"Source result could not be committed ({type(exc).__name__}).",
            diagnostics={"error_type": type(exc).__name__, "reason": "persistence_failed"},
            run_mode=run_mode, run=run,
        )


def similar_discovery_items(item, *, limit=5):
    """Return bounded title/text similarity suggestions; never merge automatically."""
    candidates = DiscoveryItem.objects.exclude(pk=item.pk).exclude(review_status=DiscoveryItem.ReviewStatus.DUPLICATE).order_by("-collected_at")[:500]
    title = normalized_text(item.title)
    body = normalized_text(item.original_text)[:500]
    matches = []
    for other in candidates:
        title_ratio = SequenceMatcher(None, title, normalized_text(other.title)).ratio()
        if title_ratio < 0.72:
            continue
        other_body = normalized_text(other.original_text)[:500]
        body_ratio = SequenceMatcher(None, body, other_body).ratio() if body and other_body else 0
        similarity = round(100 * (0.8 * title_ratio + 0.2 * body_ratio))
        if similarity >= 78:
            matches.append({"item": other, "similarity": similarity})
    return sorted(matches, key=lambda row: (-row["similarity"], row["item"].pk))[:limit]


def get_acquisition_ranking_config():
    return AcquisitionRankingConfig.objects.get_or_create(singleton_key="default")[0]


def rank_discovery_item(item, *, config=None):
    """Explainable owner-priority heuristic, not a calibrated win probability."""
    config = config or get_acquisition_ranking_config()
    weights = config.weights if isinstance(config.weights, dict) else {}
    source_text = " ".join(filter(None, [item.title, item.original_text, " ".join(item.technical_requirements or [])]))
    normalized = normalized_text(source_text)
    factors = []

    def add(key, label, value, explanation, evidence="", basis="heuristic"):
        weight = int(weights.get(key, 0))
        factors.append({"key": key, "label": label, "value": value, "weight": weight, "explanation": explanation, "evidence": evidence, "basis": basis})

    signal_values = {
        DiscoveryItem.EngagementType.FREELANCE: 100,
        DiscoveryItem.EngagementType.CONTRACT: 100,
        DiscoveryItem.EngagementType.AGENCY: 90,
        DiscoveryItem.EngagementType.TRAINING: 75,
        DiscoveryItem.EngagementType.DIRECT: 70,
        DiscoveryItem.EngagementType.REFERRAL: 80,
        DiscoveryItem.EngagementType.EXISTING_RELATIONSHIP: 65,
        DiscoveryItem.EngagementType.EMPLOYMENT: 0,
        DiscoveryItem.EngagementType.SELF_PROMOTION: 0,
        DiscoveryItem.EngagementType.IRRELEVANT: 0,
    }
    signal = signal_values.get(item.engagement_type)
    classification_basis = "Owner-reviewed classification" if item.classification_basis == "owner" else "Source label; verify during review"
    add("buying_signal", "Buying signal", signal, classification_basis if signal is not None else "Engagement type is unknown.", item.get_engagement_type_display() if signal is not None else "", "owner-entered" if item.classification_basis == "owner" else "source fact")
    add("contract_fit", "Freelance / contract fit", signal, "Fit is based on the recorded engagement type; it is not a client validation.", item.get_engagement_type_display() if signal is not None else "", "owner-entered" if item.classification_basis == "owner" else "source fact")

    service_matches = match_services(source_text, limit=3) if source_text else []
    if service_matches:
        service_value = max(match["score"] for match in service_matches)
        service_evidence = "; ".join(f"{match['service'].code}: {', '.join(match['matched_terms'][:4])}" for match in service_matches)
        service_explanation = "Catalogue keyword coverage; owner confirms the actual scope and fit."
    elif source_text:
        service_value = 0
        service_evidence = "No canonical service search terms matched the recorded text."
        service_explanation = "No catalogue keyword match was detected; this is not proof the work is outside the services."
    else:
        service_value = None
        service_evidence = ""
        service_explanation = "No technical source text is available."
    add("service_alignment", "Service alignment", service_value, service_explanation, service_evidence)

    if item.published_at:
        days = max(1, item.source.stale_after_days if item.source_id else 30)
        age = (timezone.now() - item.published_at).total_seconds() / 86400
        freshness = 0 if age < -1 else max(0, min(100, round(100 * (1 - age / days))))
        freshness_explanation = "Recency falls linearly over the configured stale window; recheck the original source."
        if age < -1:
            freshness_explanation = "The publication date is in the future; verify the source timestamp."
        freshness_evidence = f"Published {item.published_at.isoformat()}; stale window {days} days."
    else:
        freshness, freshness_explanation, freshness_evidence = None, "Publication date is unknown.", ""
    add("freshness", "Source freshness", freshness, freshness_explanation, freshness_evidence)

    restriction = normalized_text(item.geographic_restriction)
    region = normalized_text(config.owner_region)
    if not restriction or not region:
        geography, geography_explanation, geography_evidence = None, "A source restriction or owner region is missing.", ""
    elif any(word in restriction for word in ("worldwide", "global", "any country")):
        geography, geography_explanation, geography_evidence = 100, "The source explicitly describes broad geographic access.", item.geographic_restriction
    elif region in restriction:
        geography, geography_explanation, geography_evidence = 100, "Owner region appears in the source restriction.", item.geographic_restriction
    elif "remote" in restriction and not re.search(r"\b(?:only|must|based in)\b", restriction):
        geography, geography_explanation, geography_evidence = 70, "The source says remote; owner-region eligibility still needs review.", item.geographic_restriction
    else:
        geography, geography_explanation, geography_evidence = 0, "The stated restriction does not match the configured owner region.", item.geographic_restriction
    add("geography", "Geographic eligibility", geography, geography_explanation, geography_evidence)

    if item.contact_channel and item.contact_evidence:
        channel, channel_explanation, channel_evidence = 100, "A published business channel and its evidence are recorded; owner must review suitability and opt-out status.", item.contact_evidence
    elif item.contact_channel:
        channel, channel_explanation, channel_evidence = 0, "A contact channel lacks publication evidence.", "Evidence required before contact use."
    else:
        channel, channel_explanation, channel_evidence = None, "No legitimate communication channel is recorded.", ""
    add("communication_channel", "Legitimate communication channel", channel, channel_explanation, channel_evidence, "owner-entered")

    urgency_pattern = r"\b(?:urgent|asap|immediate|deadline|within\s+\d+\s+(?:days?|weeks?)|by\s+\d{1,2}\s+[a-z]+)\b"
    urgency_match = re.search(urgency_pattern, normalized)
    urgency = 100 if urgency_match else 0 if item.original_text else None
    add("urgency", "Explicit urgency", urgency, "Heuristic search for explicit timing terms in the saved excerpt." if item.original_text else "Source text is unavailable.", urgency_match.group(0) if urgency_match else ("No timing phrase detected in the saved excerpt." if item.original_text else ""))

    compensation_pattern = r"\b(?:paid|payment|budget|rate|compensation|per\s+hour|fixed\s+fee)\b"
    compensation_match = re.search(compensation_pattern, normalized)
    if item.budget_min is not None or item.budget_max is not None:
        compensation, compensation_evidence = 100, f"Explicit amount: {item.currency} {item.budget_min or 'unknown'}–{item.budget_max or 'unknown'}."
    elif item.compensation_evidence or compensation_match:
        compensation, compensation_evidence = 100, item.compensation_evidence or compensation_match.group(0)
    else:
        compensation, compensation_evidence = None, ""
    add("compensation", "Explicit compensation evidence", compensation, "Budget or payment language is recorded; no missing amount is estimated." if compensation is not None else "Compensation is unknown.", compensation_evidence, "source fact" if compensation is not None else "unknown")

    requirements = item.technical_requirements or []
    scope_clarity = min(100, 25 * len(requirements)) if requirements else None
    add("scope_clarity", "Scope clarity", scope_clarity, "Based only on owner/source-recorded technical requirements; scope still needs discovery." if requirements else "No technical requirements have been extracted or confirmed.", "; ".join(requirements[:5]))

    recurring_terms = re.findall(r"\b(?:ongoing|monthly|retainer|maintenance|long[- ]term|repeat contract)\b", normalized)
    recurring = 100 if recurring_terms else None
    add("recurring_potential", "Recurring collaboration signal", recurring, "Explicit recurring-work wording appears in the source excerpt." if recurring_terms else "No recurring-work evidence is recorded.", ", ".join(dict.fromkeys(recurring_terms)))

    if config.weekly_capacity_hours is None:
        capacity, capacity_explanation, capacity_evidence = None, "Owner weekly delivery capacity is not configured.", ""
    else:
        from django.db.models import Sum
        used = WorkLog.objects.filter(worked_on__gte=timezone.localdate() - timedelta(days=6)).aggregate(total=Sum("hours"))["total"] or Decimal("0")
        available = max(Decimal("0"), config.weekly_capacity_hours - used)
        capacity = round(100 * available / config.weekly_capacity_hours) if config.weekly_capacity_hours else 0
        capacity_explanation = "Estimated from owner-entered weekly capacity less hours logged in the last seven days; scheduled commitments are not modeled."
        capacity_evidence = f"{config.weekly_capacity_hours} hours/week configured; {used} hours logged; {available} hours remain by this simple estimate."
    add("delivery_capacity", "Owner delivery capacity", capacity, capacity_explanation, capacity_evidence, "owner-entered" if capacity is not None else "unknown")

    risky_terms = [term for term in ("unpaid", "for exposure", "commission only", "free trial", "no budget", "pay only if successful") if term in normalized]
    if item.original_text:
        risk_indicator = 0 if risky_terms else 100
        risk_explanation = "Keyword screen found possible commercial risk language; owner must inspect the exact source." if risky_terms else "No configured risk phrase matched the excerpt; this is not commercial due diligence."
        risk_evidence = ", ".join(risky_terms) if risky_terms else "No configured risk phrase detected."
    else:
        risk_indicator, risk_explanation, risk_evidence = None, "Source text is unavailable for a risk screen.", ""
    add("risk_indicator", "Commercial risk text screen", risk_indicator, risk_explanation, risk_evidence)

    weighted = [factor for factor in factors if factor["value"] is not None and factor["weight"] > 0]
    total_weight = sum(max(0, int(weight)) for weight in weights.values())
    used_weight = sum(factor["weight"] for factor in weighted)
    score = round(sum(factor["value"] * factor["weight"] for factor in weighted) / used_weight) if used_weight else None
    coverage = round(100 * used_weight / total_weight) if total_weight else 0
    excluded = item.engagement_type in set(config.excluded_engagement_types or [])
    hard_excluded = item.engagement_type in {
        DiscoveryItem.EngagementType.EMPLOYMENT,
        DiscoveryItem.EngagementType.SELF_PROMOTION,
        DiscoveryItem.EngagementType.IRRELEVANT,
    }
    enough_evidence = len(weighted) >= config.minimum_evidence_factors
    meets_threshold = bool(score is not None and score >= config.minimum_score and enough_evidence and not excluded and not hard_excluded)
    band = "High review priority" if score is not None and score >= 75 else "Review" if score is not None and score >= 50 else "Low evidence fit" if score is not None else "Needs more evidence"
    if excluded or hard_excluded:
        recommendation = "Filtered by owner policy; no automatic pipeline change was made."
    elif not enough_evidence:
        recommendation = f"Needs at least {config.minimum_evidence_factors} evidence-backed factors before ranking can meet the threshold."
    elif meets_threshold:
        recommendation = "Meets the owner-configured review threshold; owner qualification is still required."
    else:
        recommendation = "Below the owner-configured review threshold; owner may investigate or change the settings."
    return {
        "score": score,
        "band": band,
        "coverage": coverage,
        "evidence_factor_count": len(weighted),
        "meets_threshold": meets_threshold,
        "excluded": excluded or hard_excluded,
        "recommendation": recommendation,
        "factors": factors,
        "weights_total": total_weight,
    }


@transaction.atomic
def set_discovery_status(item, *, status, rejection_reason="", confirmed=False):
    item = DiscoveryItem.objects.select_for_update().get(pk=item.pk)
    allowed = {
        DiscoveryItem.ReviewStatus.SHORTLISTED,
        DiscoveryItem.ReviewStatus.INVESTIGATE,
        DiscoveryItem.ReviewStatus.REJECTED,
        DiscoveryItem.ReviewStatus.ARCHIVED,
    }
    if not confirmed or status not in allowed:
        raise ValidationError("Confirm a valid owner review action.")
    if item.review_status in {DiscoveryItem.ReviewStatus.PROMOTED, DiscoveryItem.ReviewStatus.DUPLICATE}:
        raise ValidationError("Promoted and duplicate records cannot be reclassified from this action.")
    if status == DiscoveryItem.ReviewStatus.REJECTED and not rejection_reason.strip():
        raise ValidationError("Record a rejection reason before rejecting a candidate.")
    item.review_status = status
    item.rejection_reason = rejection_reason.strip() if status == DiscoveryItem.ReviewStatus.REJECTED else ""
    item.save(update_fields=["review_status", "rejection_reason", "updated_at"])
    return item


@transaction.atomic
def merge_discovery_items(item, duplicate_of, *, confirmed=False):
    item = DiscoveryItem.objects.select_for_update().get(pk=item.pk)
    keep = DiscoveryItem.objects.select_for_update().get(pk=duplicate_of.pk)
    if not confirmed or item.pk == keep.pk:
        raise ValidationError("Confirm a merge into a different discovery item.")
    if item.review_status in {DiscoveryItem.ReviewStatus.PROMOTED, DiscoveryItem.ReviewStatus.ARCHIVED}:
        raise ValidationError("Promoted or archived items cannot be merged from the inbox.")
    if item.review_status == DiscoveryItem.ReviewStatus.DUPLICATE or keep.review_status == DiscoveryItem.ReviewStatus.DUPLICATE:
        raise ValidationError("Choose a primary item rather than another duplicate suggestion.")
    item.review_status = DiscoveryItem.ReviewStatus.DUPLICATE
    item.duplicate_of = keep
    item.duplicate_note = f"Owner-confirmed duplicate of discovery item #{keep.pk}."
    item.save(update_fields=["review_status", "duplicate_of", "duplicate_note", "updated_at"])
    return item


@transaction.atomic
def promote_discovery_item(item, *, stage, include_published_contact=False, confirmed=False):
    item = DiscoveryItem.objects.select_for_update().select_related("source", "matching_opportunity").get(pk=item.pk)
    if not confirmed:
        raise ValidationError("Confirm that you reviewed and are promoting this item.")
    if item.review_status in {DiscoveryItem.ReviewStatus.PROMOTED, DiscoveryItem.ReviewStatus.REJECTED, DiscoveryItem.ReviewStatus.DUPLICATE, DiscoveryItem.ReviewStatus.ARCHIVED}:
        raise ValidationError("This item cannot be promoted in its current review state.")
    if stage not in {Opportunity.Stage.RESEARCHING, Opportunity.Stage.QUALIFIED}:
        raise ValidationError("Choose Researching or owner-qualified as the initial pipeline stage.")
    excluded = {
        DiscoveryItem.EngagementType.EMPLOYMENT,
        DiscoveryItem.EngagementType.SELF_PROMOTION,
        DiscoveryItem.EngagementType.IRRELEVANT,
    }
    if item.engagement_type in excluded:
        raise ValidationError("Employment-only, freelancer self-promotion and irrelevant content stay out of the client pipeline.")
    if item.engagement_type == DiscoveryItem.EngagementType.UNKNOWN and stage == Opportunity.Stage.QUALIFIED:
        raise ValidationError("Review and classify the engagement type before promoting as qualified.")
    if item.matching_opportunity_id:
        item.review_status = DiscoveryItem.ReviewStatus.DUPLICATE
        item.duplicate_note = f"Linked to existing pipeline opportunity #{item.matching_opportunity_id}."
        item.save(update_fields=["review_status", "duplicate_note", "updated_at"])
        return item.matching_opportunity
    existing = find_duplicate(item.source_url, item.title, item.original_text)
    if existing:
        item.matching_opportunity = existing
        item.review_status = DiscoveryItem.ReviewStatus.DUPLICATE
        item.duplicate_note = f"Linked to existing pipeline opportunity #{existing.pk} during owner review."
        item.save(update_fields=["matching_opportunity", "review_status", "duplicate_note", "updated_at"])
        return existing
    if include_published_contact and not (item.contact_channel and item.contact_evidence):
        raise ValidationError("A contact can be created only from a recorded published business channel and its evidence.")

    company = None
    if item.company_hint:
        company, _ = Company.objects.get_or_create(name=item.company_hint)
    contact = None
    if include_published_contact:
        contact, _ = Contact.objects.get_or_create(
            company=company,
            business_contact_method=item.contact_channel,
            defaults={"contact_evidence": item.contact_evidence},
        )

    kind_map = {
        DiscoveryItem.EngagementType.FREELANCE: Opportunity.Kind.ACTIVE_REQUEST,
        DiscoveryItem.EngagementType.CONTRACT: Opportunity.Kind.ACTIVE_REQUEST,
        DiscoveryItem.EngagementType.AGENCY: Opportunity.Kind.AGENCY,
        DiscoveryItem.EngagementType.TRAINING: Opportunity.Kind.TRAINING,
        DiscoveryItem.EngagementType.DIRECT: Opportunity.Kind.DIRECT,
        DiscoveryItem.EngagementType.REFERRAL: Opportunity.Kind.REFERRAL,
        DiscoveryItem.EngagementType.EXISTING_RELATIONSHIP: Opportunity.Kind.EXISTING,
    }
    opportunity = Opportunity.objects.create(
        company=company,
        contact=contact,
        title=item.title,
        kind=kind_map.get(item.engagement_type, Opportunity.Kind.UNCLASSIFIED),
        requirement_summary=item.original_text or item.title,
        stage=stage,
        source_label=item.source_label_snapshot,
        published_at=item.published_at,
        budget_min=item.budget_min,
        budget_max=item.budget_max,
        currency=item.currency,
        engagement_type=item.engagement_type,
    )
    if item.source_url or item.original_text:
        excerpt = item.original_text or item.title
        fingerprint = evidence_fingerprint(item.source_url, item.title, excerpt)
        if not Evidence.objects.filter(fingerprint=fingerprint).exists():
            Evidence.objects.create(
                opportunity=opportunity,
                source_url=item.source_url,
                normalized_url=item.normalized_url,
                source_text=excerpt,
                kind=Evidence.Kind.OBSERVED if item.source_url else Evidence.Kind.OWNER_NOTE,
                observed_at=item.collected_at,
                published_at=item.published_at,
                fingerprint=fingerprint,
            )
    for reference in item.evidence_references:
        fingerprint = evidence_fingerprint(reference["url"], reference["label"], reference["label"])
        if Evidence.objects.filter(fingerprint=fingerprint).exists():
            continue
        Evidence.objects.create(
            opportunity=opportunity,
            source_url=reference["url"],
            normalized_url=normalize_url(reference["url"]),
            source_text=reference["label"],
            kind=Evidence.Kind.OBSERVED,
            fingerprint=fingerprint,
        )
    Activity.objects.create(
        opportunity=opportunity,
        kind=Activity.Kind.CAPTURED,
        summary="Owner promoted from discovery inbox",
        details=f"Discovery item #{item.pk}; initial stage: {opportunity.get_stage_display()}.",
    )
    item.review_status = DiscoveryItem.ReviewStatus.PROMOTED
    item.promoted_opportunity = opportunity
    item.save(update_fields=["review_status", "promoted_opportunity", "updated_at"])
    return opportunity


def match_services(text, limit=6):
    haystack = normalized_text(text)
    results = []
    for service in Service.objects.filter(active=True):
        terms = [normalized_text(x) for x in service.search_terms.split(",") if normalized_text(x)]
        terms = list(dict.fromkeys(terms))
        hits = [term for term in terms if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", haystack)]
        if not hits:
            continue
        coverage = round(100 * len(hits) / max(len(terms), 1))
        results.append({"service": service, "score": coverage, "matched_terms": hits, "total_terms": len(terms)})
    return sorted(results, key=lambda item: (-item["score"], item["service"].code))[:limit]


def buying_signal(opportunity):
    text = normalized_text(" ".join([
        opportunity.title,
        opportunity.requirement_summary,
        *[item.source_text for item in opportunity.evidence.all()[:3]],
    ]))
    seeking_work = bool(re.search(r"\b(seeking work|open to work|available for work|offering my services|looking for work)\b", text))
    employment = bool(re.search(r"\b(full[ -]?time|permanent role|salaried|salary|employment position)\b", text))
    buying_words = ("looking for", "hiring", "need a", "need help", "seeking a developer", "seeking freelancer", "contract developer", "paid project", "request for proposal", "rfp")
    explicit = any(word in text for word in buying_words)
    published = next((item.published_at for item in opportunity.evidence.all() if item.published_at), None)
    stale = bool(published and published < timezone.now() - timedelta(days=30))
    blockers = []
    if seeking_work:
        blockers.append("Source appears to advertise a freelancer's services rather than buy work.")
    if employment:
        blockers.append("Source appears to describe salaried/permanent employment, outside ASCEND's scope.")
    if stale:
        blockers.append("The source is over 30 days old; recheck that it is still open before contact.")
    if not explicit:
        blockers.append("No explicit buying signal was detected; review the source manually.")
    return {
        "explicit_buying_signal": explicit and not seeking_work and not employment,
        "seeking_work": seeking_work,
        "employment": employment,
        "stale": stale,
        "blockers": blockers,
        "budget": "known" if opportunity.budget_min is not None or opportunity.budget_max is not None else "unknown",
        "authority": "unknown",
        "need": "recorded" if opportunity.requirement_summary.strip() else "unknown",
        "timeline": "deadline recorded" if opportunity.deadline else "unknown",
        "score_note": "Rule-based advisory only; unknown factors are not counted as zero or inferred.",
    }


def search_url(pack):
    query_parts = [pack.query.strip()]
    if pack.geography.strip():
        query_parts.append(pack.geography.strip())
    selected_terms = []
    selected_services = pack.services.filter(active=True).order_by("code") if pack.pk else []
    for service in selected_services:
        for term in service.search_terms.split(","):
            term = term.strip()
            if term and term.casefold() not in " ".join(query_parts).casefold() and term.casefold() not in {item.casefold() for item in selected_terms}:
                selected_terms.append(term)
            if len(selected_terms) >= 8:
                break
        if len(selected_terms) >= 8:
            break
    if selected_terms:
        query_parts.append("(" + " OR ".join(f'"{term}"' for term in selected_terms) + ")")
    if pack.negative_terms.strip():
        query_parts.extend(f"-{term.strip()}" for term in pack.negative_terms.split(",") if term.strip())
    if pack.freshness_days:
        after = timezone.localdate() - timedelta(days=pack.freshness_days)
        query_parts.append(f"after:{after.isoformat()}")
    query = " ".join(query_parts)
    return "https://www.google.com/search?" + urlencode({"q": query})


def business_days_after(start_date, days):
    day = start_date
    remaining = max(1, int(days))
    while remaining:
        day += timedelta(days=1)
        if day.weekday() < 5:
            remaining -= 1
    return day


@transaction.atomic
def transition_opportunity(opportunity, new_stage, *, reason="", agreement_reference=""):
    opportunity = Opportunity.objects.select_for_update().get(pk=opportunity.pk)
    if new_stage not in dict(Opportunity.Stage.choices):
        raise ValidationError("Choose a valid pipeline stage.")
    if new_stage == opportunity.stage:
        return opportunity, False
    old_stage = opportunity.stage
    if new_stage not in ALLOWED_STAGE_MOVES.get(opportunity.stage, set()):
        raise ValidationError(f"The stage cannot move from {Opportunity.Stage(old_stage).label} to {Opportunity.Stage(new_stage).label}.")
    if new_stage == Opportunity.Stage.WON and not agreement_reference.strip():
        raise ValidationError("A won opportunity needs a written agreement or approved-scope reference.")
    if new_stage == Opportunity.Stage.CONTACT_READY:
        signal = buying_signal(opportunity)
        if opportunity.contact_id and opportunity.contact.is_suppressed:
            raise ValidationError("A suppressed contact cannot be marked contact-ready.")
        if signal["seeking_work"] or signal["employment"]:
            raise ValidationError("This source is outside the paid freelance opportunity scope.")
        needs_override = not signal["explicit_buying_signal"] or signal["stale"]
        if needs_override and not reason.strip():
            raise ValidationError("Add a source-review reason to override an unclear or stale buying signal.")
    opportunity.stage = new_stage
    opportunity.save(update_fields=["stage", "updated_at"])
    detail = reason.strip()
    if new_stage == Opportunity.Stage.WON:
        evidence_text = f"Written agreement / approved-scope reference: {agreement_reference.strip()}"
        Evidence.objects.create(opportunity=opportunity, source_text=evidence_text, kind=Evidence.Kind.OWNER_NOTE)
        detail = f"{detail}\n{evidence_text}".strip()
    Activity.objects.create(
        opportunity=opportunity,
        kind=Activity.Kind.STAGE,
        summary=f"Moved from {Opportunity.Stage(old_stage).label} to {Opportunity.Stage(new_stage).label}",
        details=detail,
    )
    return opportunity, True


def render_outreach(template, opportunity, claims, owner_name=""):
    claim_lines = "\n".join(f"- {claim.text}" for claim in claims if claim.status == claim.Status.APPROVED)
    company_name = opportunity.company.name if opportunity.company_id else ""
    replacements = {
        "{{company}}": company_name or "[company name not recorded]",
        "{{requirement}}": opportunity.requirement_summary.strip() or "[requirement to confirm]",
        "{{approved_claims}}": claim_lines or "",
        "{{owner_name}}": owner_name.strip() or "[your name]",
    }
    result = template.body
    for marker, value in replacements.items():
        result = result.replace(marker, value)
    return result


@transaction.atomic
def mark_draft_sent(draft, *, channel, note="", followup_business_days=3, confirmed=False):
    draft = OutreachDraft.objects.select_for_update().select_related("opportunity__contact").get(pk=draft.pk)
    if draft.status == OutreachDraft.Status.SENT:
        return draft, None, False
    if not confirmed:
        raise ValidationError("Confirm you have checked the message, the prospect is still open, and the channel is appropriate.")
    if not channel.strip():
        raise ValidationError("Record the channel you actually used.")
    contact = draft.opportunity.contact
    if contact and contact.is_suppressed:
        raise ValidationError("This contact is suppressed. Do not contact them.")
    if draft.opportunity.stage not in {Opportunity.Stage.CONTACT_READY, Opportunity.Stage.CONTACTED}:
        raise ValidationError("Review and qualify this opportunity as contact-ready before recording an outreach send.")
    signal = buying_signal(draft.opportunity)
    if signal["seeking_work"] or signal["employment"]:
        raise ValidationError("This source appears out of scope. Reclassify it before any contact.")
    sent_at = timezone.now()
    draft.status = OutreachDraft.Status.SENT
    draft.channel = channel.strip()
    draft.sent_at = sent_at
    draft.send_note = note.strip()
    draft.save(update_fields=["status", "channel", "sent_at", "send_note", "updated_at"])
    task, _ = FollowUpTask.objects.get_or_create(
        draft=draft,
        defaults={
            "opportunity": draft.opportunity,
            "due_date": business_days_after(timezone.localtime(sent_at).date(), followup_business_days),
        },
    )
    Activity.objects.create(
        opportunity=draft.opportunity,
        kind=Activity.Kind.SENT,
        summary=f"Owner marked sent via {draft.channel}",
        details=note.strip(),
    )
    if draft.opportunity.stage == Opportunity.Stage.CONTACT_READY:
        transition_opportunity(draft.opportunity, Opportunity.Stage.CONTACTED, reason="Owner confirmed a manual send.")
    return draft, task, True


@transaction.atomic
def record_reply(opportunity, *, summary):
    summary = summary.strip()
    if not summary:
        raise ValidationError("Add a short note about the reply before recording it.")
    Opportunity.objects.select_for_update().get(pk=opportunity.pk)
    opportunity.refresh_from_db()
    if opportunity.stage == Opportunity.Stage.WON:
        raise ValidationError("Record this as an activity; a won contract should remain in the won stage.")
    if opportunity.stage not in {Opportunity.Stage.REPLIED, Opportunity.Stage.DISCOVERY, Opportunity.Stage.PROPOSAL, Opportunity.Stage.NEGOTIATING}:
        transition_opportunity(opportunity, Opportunity.Stage.REPLIED, reason="Owner recorded an actual reply.")
    FollowUpTask.objects.filter(
        opportunity=opportunity, status__in=[FollowUpTask.Status.OPEN, FollowUpTask.Status.SNOOZED]
    ).update(status=FollowUpTask.Status.STOPPED, completed_at=timezone.now(), note="Stopped after reply")
    return Activity.objects.create(
        opportunity=opportunity,
        kind=Activity.Kind.REPLY,
        summary="Owner recorded a reply",
        details=summary,
    )


def record_search_check(pack, note=""):
    pack.last_checked = timezone.now()
    pack.last_check_note = note.strip()[:250]
    pack.save(update_fields=["last_checked", "last_check_note", "updated_at"])


@transaction.atomic
def save_discovery_brief(opportunity, data, brief=None, expected_updated_at=None):
    opportunity = Opportunity.objects.select_for_update().get(pk=opportunity.pk)
    latest = opportunity.discovery_briefs.select_for_update().order_by("-version").first()
    current_token = latest.updated_at.isoformat() if latest else ""
    if expected_updated_at != current_token:
        raise ConcurrentDraftConflict("A newer intake version was saved after this page was opened.")

    answers = {
        key: value for key, value in data.items()
        if key not in {"owner_interpretation", "base_updated_at", "conflict_resolution_token"}
    }
    if brief:
        if brief.opportunity_id != opportunity.pk:
            raise ValidationError("This discovery brief belongs to another opportunity.")
        if not latest or latest.pk != brief.pk:
            raise ConcurrentDraftConflict("This is no longer the latest editable intake version.")
        if brief.status == DiscoveryBrief.Status.APPROVED:
            raise ValidationError("Approved discovery briefs are immutable. Create a new version to revise the scope.")
        saved = DiscoveryBrief.objects.filter(
            pk=brief.pk,
            updated_at=latest.updated_at,
            status__in=[DiscoveryBrief.Status.DRAFT, DiscoveryBrief.Status.REVIEWED],
        ).update(
            answers=answers,
            client_wording="\n\n".join(value for value in answers.values() if value),
            owner_interpretation=data.get("owner_interpretation", ""),
            updated_at=timezone.now(),
        )
        if saved != 1:
            raise ConcurrentDraftConflict("The intake changed while it was being saved. Review the latest copy before applying yours.")
        brief.refresh_from_db()
        return brief
    version = (latest.version if latest else 0) + 1
    brief = DiscoveryBrief.objects.create(
        opportunity=opportunity,
        version=version,
        answers=answers,
        client_wording="\n\n".join(value for value in answers.values() if value),
        owner_interpretation=data.get("owner_interpretation", ""),
    )
    previous = opportunity.discovery_briefs.filter(status=DiscoveryBrief.Status.APPROVED).order_by("-version").first()
    if previous:
        Requirement.objects.bulk_create([
            Requirement(
                brief=brief, requirement_id=item.requirement_id, description=item.description,
                priority=item.priority, acceptance_criteria=item.acceptance_criteria,
                source_evidence=item.source_evidence, test_method=item.test_method,
                included_in_scope=item.included_in_scope,
            ) for item in previous.requirements.all()
        ])
    return brief


@transaction.atomic
def create_quote_version(opportunity, form, *, quote=None, brief=None):
    if quote and quote.opportunity_id != opportunity.pk:
        raise ValidationError("This quote belongs to a different opportunity.")
    if quote and quote.status != CommercialQuote.Status.OPEN:
        raise ValidationError("Create a new quote record after a decided quote; do not rewrite its history.")
    if brief and brief.status != DiscoveryBrief.Status.APPROVED:
        raise ValidationError("Only a client-approved scope snapshot can be attached to a quote.")
    if brief and brief.opportunity_id != opportunity.pk:
        raise ValidationError("A quote cannot use another opportunity's private scope brief.")
    if not quote:
        quote = CommercialQuote.objects.create(opportunity=opportunity)
    if quote.versions.filter(status__in=[QuoteVersion.Status.DRAFT]).exists():
        raise ValidationError("Save or withdraw the current draft before creating another version.")
    latest = quote.versions.order_by("-version").first()
    if latest and latest.status != QuoteVersion.Status.SENT:
        raise ValidationError("A revision must follow an exact version you manually marked sent.")
    if latest:
        latest.status = QuoteVersion.Status.SUPERSEDED
        latest.save(update_fields=["status", "updated_at"])
    version_number = (latest.version if latest else 0) + 1
    version = form.save(commit=False)
    version.quote = quote
    version.version = version_number
    version.brief = brief or form.cleaned_data.get("brief")
    version.status = QuoteVersion.Status.DRAFT
    version.save()
    form.save_m2m()
    return quote, version


def _verify_finalized_document(document, *, source, allowed_types, owner_profile=None):
    from hashlib import sha256
    from .pdf_documents import build_document_snapshot, document_snapshot_hash

    if document.document_type not in allowed_types:
        raise ValidationError("Choose a finalized PDF of the required document type.")
    if document.source_content_type_id is None or document.source_object_id != source.pk:
        raise ValidationError("The finalized PDF belongs to a different business record.")
    if document.source_content_type.model_class() != type(source):
        raise ValidationError("The finalized PDF source type does not match this business record.")
    if sha256(bytes(document.pdf_content)).hexdigest() != document.pdf_sha256:
        raise ValidationError("The finalized PDF bytes do not match their recorded content hash.")
    from .models import DocumentLifecycleEvent
    if DocumentLifecycleEvent.objects.filter(document=document, kind=DocumentLifecycleEvent.Kind.SUPERSEDED).exists():
        raise ValidationError("This finalized document has been superseded and cannot be used for a new issue, send, or acceptance event.")
    current_snapshot = build_document_snapshot(document.document_type, source, owner_profile)
    current_hash = document_snapshot_hash(current_snapshot)
    if current_hash != document.source_snapshot_sha256:
        raise ValidationError("The business record changed after this PDF was finalized. Review and finalize the current version before proceeding.")
    return document


def _verify_accepted_document(document, *, source, allowed_types):
    """Validate the immutable bytes and source identity of the exact document already sent."""
    from hashlib import sha256

    if document.document_type not in allowed_types:
        raise ValidationError("Choose a finalized PDF of the required document type.")
    if document.source_content_type_id is None or document.source_object_id != source.pk:
        raise ValidationError("The finalized PDF belongs to a different business record.")
    if document.source_content_type.model_class() != type(source):
        raise ValidationError("The finalized PDF source type does not match this business record.")
    if sha256(bytes(document.pdf_content)).hexdigest() != document.pdf_sha256:
        raise ValidationError("The PDF bytes do not match the finalized content hash.")
    _require_exact_sent_document(document)
    return document


def _require_exact_sent_document(document, *, when=None):
    """Require a prior send event for these immutable bytes, not just the source record."""
    from .models import DocumentLifecycleEvent

    when = when or timezone.now()
    sent = DocumentLifecycleEvent.objects.filter(
        document=document,
        kind=DocumentLifecycleEvent.Kind.SENT,
        document_sha256=document.pdf_sha256,
        occurred_at__lte=when,
    ).exists()
    if not sent:
        raise ValidationError("Record client approval only against the exact finalized PDF previously marked sent.")
    if DocumentLifecycleEvent.objects.filter(
        document=document,
        kind=DocumentLifecycleEvent.Kind.SUPERSEDED,
        occurred_at__lte=when,
    ).exists():
        raise ValidationError("The selected PDF was superseded before this approval; use the sent current revision.")
    return document


def _training_amount_slots(total, count):
    cents = int((Decimal(total) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    base, remainder = divmod(cents, count)
    return {str(slot): f"{Decimal(base + (1 if slot <= remainder else 0)) / Decimal('100'):.2f}" for slot in range(1, count + 1)}


@transaction.atomic
def mark_quote_version_sent(version, *, document, owner_profile=None, sent_reference="", confirmed=False):
    version = QuoteVersion.objects.select_for_update().select_related("quote", "quote__opportunity").get(pk=version.pk)
    if version.status != QuoteVersion.Status.DRAFT:
        raise ValidationError("Only an unsent draft version can be marked sent.")
    if not confirmed:
        raise ValidationError("Confirm you manually sent this exact client-facing version.")
    total = version.quoted_total
    has_range = version.quote_amount_min is not None and version.quote_amount_max is not None and version.quote_amount_min > 0
    if (total is None or total <= 0) and not has_range:
        raise ValidationError("A client-facing quote needs a positive owner-entered exact amount or complete price range.")
    document = _verify_finalized_document(
        document, source=version,
        allowed_types={"proposal", "quotation"},
        owner_profile=owner_profile,
    )
    version.status = QuoteVersion.Status.SENT
    version.sent_at = timezone.now()
    version.sent_reference = sent_reference.strip()
    version.save(update_fields=["status", "sent_at", "sent_reference", "updated_at"])
    from .document_lifecycle import record_document_lifecycle_event
    record_document_lifecycle_event(
        document, kind="sent", evidence="Owner confirmed this exact finalized PDF was manually sent.",
        occurred_at=version.sent_at, external_reference=sent_reference,
    )
    Activity.objects.create(
        opportunity=version.quote.opportunity,
        kind=Activity.Kind.NOTE,
        summary=f"Quote v{version.version} manually marked sent",
        details=sent_reference.strip(),
    )
    return version


@transaction.atomic
def create_agreement(version, *, reference, effective_date, approved_scope, payment_terms, approval_evidence, scope_amount, currency, negotiated_amount_reason="", accepted_document=None, owner_profile=None, training_rate_per_session=None, training_rate_reconciliation_evidence="", training_terms_confirmed=False):
    version = QuoteVersion.objects.select_for_update().select_related("quote__opportunity").get(pk=version.pk)
    if version.status != QuoteVersion.Status.SENT:
        raise ValidationError("Record an agreement only against the exact quote version you manually sent.")
    if not reference.strip() or not approval_evidence.strip() or not approved_scope.strip():
        raise ValidationError("Record the written reference, approval evidence and approved scope.")
    amount = Decimal(scope_amount)
    if amount <= 0:
        raise ValidationError("Agreement scope amount must be positive and excludes tax and client-funded costs.")
    if currency != version.currency:
        raise ValidationError("Agreement currency must match the exact sent quote version.")
    if not accepted_document:
        raise ValidationError("Select the exact finalized proposal or quotation the client accepted.")
    accepted_document = _verify_accepted_document(
        accepted_document, source=version, allowed_types={"proposal", "quotation"},
    )
    training_values = None
    if version.engagement_model == QuoteVersion.Engagement.TRAINING:
        if not version.training_sessions or not version.training_session_hours:
            raise ValidationError("Training agreements need a contracted session count and duration from the accepted terms.")
        if training_rate_per_session is None or Decimal(training_rate_per_session) <= 0 or not training_terms_confirmed:
            raise ValidationError("Enter and explicitly confirm the session rate from the accepted client terms; quotation target rates are not contractual rates.")
        minutes = version.training_session_hours * Decimal("60")
        if minutes != minutes.to_integral_value() or minutes <= 0:
            raise ValidationError("Training session duration must resolve to a whole number of minutes.")
        gross_session_total = (Decimal(training_rate_per_session) * version.training_sessions).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if amount > gross_session_total:
            raise ValidationError("The agreed training amount exceeds the explicit per-session terms. Record a separate approved allocation before creating the agreement.")
        if amount != gross_session_total and not (training_rate_reconciliation_evidence or "").strip():
            raise ValidationError("Record client-agreed discount/reconciliation evidence before allocating a training agreement total across sessions.")
        training_values = {
            "curriculum_reference": (version.deliverables or version.client_objective).strip(),
            "contracted_sessions": version.training_sessions,
            "session_duration_minutes": int(minutes),
            "rate_per_session": Decimal(training_rate_per_session),
            "currency": version.currency,
            "rate_terms_confirmed": True,
            "rate_reconciliation_evidence": (training_rate_reconciliation_evidence or "").strip(),
            "negotiated_discount_total": gross_session_total - amount,
            "contracted_slot_amounts": _training_amount_slots(amount, version.training_sessions),
        }
    if version.subtotal is not None and amount != version.subtotal and not negotiated_amount_reason.strip():
        raise ValidationError("Record the owner-confirmed reason the agreed amount differs from the quoted net scope amount.")
    agreement, created = Agreement.objects.get_or_create(
        quote_version=version,
        defaults={
            "reference": reference.strip(),
            "effective_date": effective_date,
            "approved_scope": approved_scope.strip(),
            "payment_terms": payment_terms.strip(),
            "approval_evidence": approval_evidence.strip(),
            "currency": version.currency,
            "scope_amount": amount,
            "negotiated_amount_reason": negotiated_amount_reason.strip(),
        },
    )
    if not created:
        raise ValidationError("An agreement is already recorded for this quote version.")
    if training_values:
        TrainingEngagement.objects.create(agreement=agreement, **training_values)
    version.status = QuoteVersion.Status.ACCEPTED
    version.save(update_fields=["status", "updated_at"])
    version.quote.status = CommercialQuote.Status.WON
    version.quote.decided_at = timezone.now()
    version.quote.save(update_fields=["status", "decided_at", "updated_at"])
    transition_opportunity(
        version.quote.opportunity,
        Opportunity.Stage.WON,
        reason="Owner recorded a written agreement against a sent quote version.",
        agreement_reference=f"{reference.strip()} · {approval_evidence.strip()}",
    )
    if accepted_document:
        from .document_lifecycle import record_document_lifecycle_event
        record_document_lifecycle_event(
            accepted_document, kind="accepted", evidence=approval_evidence,
            occurred_at=timezone.now(), external_reference=reference,
        )
    return agreement


@transaction.atomic
def schedule_training_session(engagement, *, scheduled_at, preparation_hours=Decimal("0.00"), additional_approved=False, approval_evidence="", owner_notes="", rescheduled_from=None, rate_per_session=None):
    engagement = TrainingEngagement.objects.select_related("agreement").get(pk=engagement.pk)
    if not engagement.rate_terms_confirmed:
        raise ValidationError("Confirm the contractual session rate from the client-approved terms before scheduling or billing training.")
    evidence = (approval_evidence or "").strip()
    if additional_approved and not evidence:
        raise ValidationError("Record the client approval evidence before scheduling an additional session.")
    if additional_approved and not rescheduled_from and (rate_per_session is None or Decimal(rate_per_session) <= 0):
        raise ValidationError("An additional session requires its own explicitly approved positive rate.")
    if rescheduled_from and (rescheduled_from.engagement_id != engagement.pk or rescheduled_from.status != TrainingSession.Status.RESCHEDULED):
        raise ValidationError("The source session is not eligible for rescheduling.")
    if rescheduled_from and rescheduled_from.additional_approved != additional_approved:
        raise ValidationError("A rescheduled session must preserve its original contracted or approved-extra status.")
    if not additional_approved and not rescheduled_from:
        reserved = TrainingEngagement.objects.filter(
            pk=engagement.pk, reserved_contracted_sessions__lt=F("contracted_sessions"),
        ).update(reserved_contracted_sessions=F("reserved_contracted_sessions") + 1, updated_at=timezone.now())
        if reserved != 1:
            raise ValidationError("All contracted sessions are already scheduled or completed. Record client approval for any additional session.")
    if rescheduled_from:
        if rescheduled_from.rate_snapshot is None or rescheduled_from.billable_amount is None or not rescheduled_from.currency_snapshot:
            raise ValidationError("This historical session has no verified rate snapshot. Reconcile its client-approved terms before rescheduling.")
        contract_slot = rescheduled_from.contract_slot
        rate_snapshot = rescheduled_from.rate_snapshot
        billable_amount = rescheduled_from.billable_amount
        currency_snapshot = rescheduled_from.currency_snapshot
    elif additional_approved:
        contract_slot = None
        rate_snapshot = Decimal(rate_per_session).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        billable_amount = rate_snapshot
        currency_snapshot = engagement.currency
    else:
        occupied = set(engagement.sessions.filter(
            additional_approved=False,
            status__in=[TrainingSession.Status.SCHEDULED, TrainingSession.Status.COMPLETED],
            contract_slot__isnull=False,
        ).values_list("contract_slot", flat=True))
        contract_slot = next((slot for slot in range(1, engagement.contracted_sessions + 1) if slot not in occupied), None)
        if contract_slot is None:
            raise ValidationError("No unreserved contractual session slot is available; reload the training plan.")
        slot_amount = engagement.contracted_slot_amounts.get(str(contract_slot))
        if slot_amount is None:
            raise ValidationError("The contract has no owner-confirmed allocation for this session slot. Reconcile training terms before scheduling.")
        billable_amount = Decimal(slot_amount)
        rate_snapshot = engagement.rate_per_session
        currency_snapshot = engagement.currency
    last_number = engagement.sessions.aggregate(value=Max("session_number"))["value"] or 0
    return TrainingSession.objects.create(
        engagement=engagement,
        session_number=last_number + 1,
        contract_slot=contract_slot,
        rate_snapshot=rate_snapshot,
        billable_amount=billable_amount,
        currency_snapshot=currency_snapshot,
        scheduled_at=scheduled_at,
        preparation_hours=preparation_hours,
        additional_approved=additional_approved,
        approval_evidence=evidence,
        owner_notes=(owner_notes or "").strip(),
        rescheduled_from=rescheduled_from,
    )


@transaction.atomic
def complete_training_session(session, *, actual_duration_minutes, preparation_hours, completed_at=None, owner_notes=""):
    item = TrainingSession.objects.get(pk=session.pk)
    if item.status != TrainingSession.Status.SCHEDULED:
        raise ValidationError("Only a scheduled training session can be completed.")
    if actual_duration_minutes <= 0:
        raise ValidationError("Record a positive actual teaching duration in minutes.")
    if not item.additional_approved:
        completed = item.engagement.sessions.filter(
            status=TrainingSession.Status.COMPLETED, additional_approved=False,
        ).count()
        if completed >= item.engagement.contracted_sessions:
            raise ValidationError("The contracted session allowance is already complete.")
    completed_at = completed_at or timezone.now()
    updated = TrainingSession.objects.filter(pk=item.pk, status=TrainingSession.Status.SCHEDULED).update(
        status=TrainingSession.Status.COMPLETED,
        completed_at=completed_at,
        actual_duration_minutes=actual_duration_minutes,
        preparation_hours=preparation_hours,
        owner_notes=(owner_notes or item.owner_notes).strip(),
        updated_at=timezone.now(),
    )
    if updated != 1:
        raise ValidationError("This training session changed concurrently. Reload and review it.")
    item.refresh_from_db()
    return item


@transaction.atomic
def cancel_training_session(session, *, reason):
    item = TrainingSession.objects.get(pk=session.pk)
    if item.status != TrainingSession.Status.SCHEDULED:
        raise ValidationError("Only a scheduled training session can be cancelled.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Record why the training session was cancelled.")
    updated = TrainingSession.objects.filter(pk=item.pk, status=TrainingSession.Status.SCHEDULED).update(
        status=TrainingSession.Status.CANCELLED, cancellation_reason=reason, updated_at=timezone.now(),
    )
    if updated != 1:
        raise ValidationError("This training session changed concurrently. Reload and review it.")
    if not item.additional_approved:
        TrainingEngagement.objects.filter(
            pk=item.engagement_id, reserved_contracted_sessions__gt=0,
        ).update(reserved_contracted_sessions=F("reserved_contracted_sessions") - 1, updated_at=timezone.now())
    return item


@transaction.atomic
def reschedule_training_session(session, *, scheduled_at, reason):
    item = TrainingSession.objects.select_related("engagement").get(pk=session.pk)
    if item.status != TrainingSession.Status.SCHEDULED:
        raise ValidationError("Only a scheduled training session can be rescheduled.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Record a reason for rescheduling the training session.")
    owner_notes = (item.owner_notes + f"\nRescheduled: {reason}").strip()
    updated = TrainingSession.objects.filter(pk=item.pk, status=TrainingSession.Status.SCHEDULED).update(
        status=TrainingSession.Status.RESCHEDULED,
        owner_notes=owner_notes,
        updated_at=timezone.now(),
    )
    if updated != 1:
        raise ValidationError("This training session changed concurrently. Reload and review it.")
    item.status = TrainingSession.Status.RESCHEDULED
    return schedule_training_session(
        item.engagement, scheduled_at=scheduled_at, preparation_hours=item.preparation_hours,
        additional_approved=item.additional_approved, approval_evidence=item.approval_evidence,
        owner_notes=owner_notes, rescheduled_from=item,
    )


@transaction.atomic
def add_completed_training_sessions_to_invoice(engagement, invoice):
    engagement = TrainingEngagement.objects.select_related("agreement").get(pk=engagement.pk)
    if not engagement.rate_terms_confirmed:
        raise ValidationError("Training rate terms are unverified. Confirm the client-agreed rate before billing historical sessions.")
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError("Training sessions can only be added to a draft invoice.")
    if invoice.project.agreement_id != engagement.agreement_id:
        raise ValidationError("Choose a draft invoice for this training agreement.")
    if invoice.currency != engagement.currency:
        raise ValidationError("Training engagement and invoice currencies must match.")
    sessions = list(engagement.sessions.filter(
        status=TrainingSession.Status.COMPLETED, invoice_line__isnull=True,
    ).order_by("completed_at", "session_number", "pk"))
    if not sessions:
        raise ValidationError("There are no completed, unbilled training sessions to add.")
    # The invoice line uniqueness constraint prevents billing a single session
    # twice, but it cannot protect the agreement-wide amount when multiple
    # reconciled sessions are added together. Recheck the full contracted
    # allocation inside this transaction immediately before writing any lines.
    # Explicitly approved additional sessions are separate commercial scope.
    contracted_already_billed = engagement.sessions.filter(
        additional_approved=False, invoice_line__isnull=False,
    ).aggregate(total=Sum("invoice_line__line_total"))["total"] or Decimal("0.00")
    amount = Decimal("0.00")
    contracted_amount = Decimal("0.00")
    lines = []
    for session in sessions:
        if session.additional_approved and not session.approval_evidence.strip():
            raise ValidationError("An additional session is missing its approval evidence and cannot be billed.")
        if session.rate_snapshot is None or session.billable_amount is None or not session.currency_snapshot:
            raise ValidationError("A completed session has no agreed rate snapshot. Owner-confirm its original terms before billing; ASCEND will not infer a rate from an old quotation or current engagement rate.")
        if session.currency_snapshot != invoice.currency or session.currency_snapshot != engagement.currency:
            raise ValidationError("The session's recorded currency does not match the engagement and invoice currency.")
        session_date = timezone.localtime(session.completed_at).date().isoformat() if session.completed_at else "date not recorded"
        allocation_note = " · agreed contract allocation" if session.billable_amount != session.rate_snapshot else ""
        lines.append(InvoiceLine(
            invoice=invoice,
            training_session=session,
            description=f"Technical training session {session.session_number} · {session_date}{allocation_note}",
            quantity=Decimal("1.00"),
            unit_amount=session.billable_amount,
            line_total=session.billable_amount,
        ))
        amount += session.billable_amount
        if not session.additional_approved:
            contracted_amount += session.billable_amount
    contractual_limit = engagement.agreement.scope_amount
    if contracted_already_billed + contracted_amount > contractual_limit:
        raise ValidationError(
            "These completed training sessions would exceed the contracted training amount "
            f"({contracted_already_billed + contracted_amount:.2f} > {contractual_limit:.2f}). "
            "Review the agreement or record an approved scope amendment before billing."
        )
    InvoiceLine.objects.bulk_create(lines)
    updated = Invoice.objects.filter(pk=invoice.pk, status=Invoice.Status.DRAFT).update(
        subtotal=F("subtotal") + amount,
        total=F("total") + amount,
    )
    if updated != 1:
        raise ValidationError("The invoice changed before training lines could be added. Reload and review it.")
    return len(lines), amount


@transaction.atomic
def reconcile_training_session_billing(session, *, rate_per_session, billable_amount, evidence, confirmed=False):
    item = TrainingSession.objects.select_related("engagement__agreement").get(pk=session.pk)
    if item.status != TrainingSession.Status.COMPLETED or hasattr(item, "invoice_line"):
        raise ValidationError("Only a completed, unbilled session can receive an owner-confirmed billing reconciliation.")
    if item.rate_snapshot is not None or item.billable_amount is not None or item.currency_snapshot:
        raise ValidationError(
            "This completed session already has a billing snapshot. This reconciliation action cannot overwrite "
            "it; use an approved amendment for future terms and preserve separate audit evidence for any correction."
        )
    if not confirmed or not (evidence or "").strip():
        raise ValidationError("Confirm the rate and billable amount against client-approved evidence.")
    rate = _change_money(rate_per_session, label="contractual training rate")
    amount = _change_money(billable_amount, label="session billable amount")
    if item.additional_approved and not item.approval_evidence.strip():
        raise ValidationError("An additional session needs its original client approval evidence before reconciliation.")
    if not item.additional_approved:
        already_billed = item.engagement.sessions.filter(
            additional_approved=False, invoice_line__isnull=False,
        ).aggregate(total=Sum("invoice_line__line_total"))["total"] or Decimal("0.00")
        other_reconciled = item.engagement.sessions.filter(
            additional_approved=False,
            status=TrainingSession.Status.COMPLETED,
            invoice_line__isnull=True,
            billable_amount__isnull=False,
        ).exclude(pk=item.pk).aggregate(total=Sum("billable_amount"))["total"] or Decimal("0.00")
        if already_billed + other_reconciled + amount > item.engagement.agreement.scope_amount:
            raise ValidationError("This session allocation would exceed the training agreement amount after prior invoiced sessions.")
    item.rate_snapshot = rate
    item.billable_amount = amount
    item.currency_snapshot = item.engagement.currency
    item.owner_notes = (item.owner_notes + f"\nBilling reconciliation: {evidence.strip()}").strip()
    item.save(update_fields=["rate_snapshot", "billable_amount", "currency_snapshot", "owner_notes", "updated_at"])
    return item


@transaction.atomic
def create_project_for_agreement(agreement):
    project, created = Project.objects.get_or_create(agreement=agreement)
    return project, created


@transaction.atomic
def start_project(project, *, starts_on=None, due_date=None, override_reason=""):
    project = Project.objects.select_for_update().select_related("agreement__quote_version").get(pk=project.pk)
    if project.status != Project.Status.NOT_STARTED:
        raise ValidationError("Only a not-started project can be started.")
    version = project.agreement.quote_version
    if version.engagement_model != QuoteVersion.Engagement.HOURLY:
        milestones = list(project.milestones.all())
        if not milestones:
            raise ValidationError("Add owner-confirmed delivery milestones before starting this fixed-scope project.")
        if any(item.amount is None for item in milestones):
            raise ValidationError("Set an amount for every fixed-scope milestone.")
        total = sum((item.amount for item in milestones), Decimal("0.00"))
        if total != project.agreement.scope_amount:
            raise ValidationError(f"Fixed-scope milestone amounts total {total}; agreed net scope is {project.agreement.scope_amount} {project.agreement.currency}.")
    if not project.agreement.payment_terms.strip() and not override_reason.strip():
        raise ValidationError("Record the agreed payment terms or an owner reason to start without them.")
    terms = project.agreement.payment_terms.casefold()
    if any(word in terms for word in ("advance", "deposit", "upfront")):
        received = sum((invoice.collected_amount for invoice in project.invoices.filter(status=Invoice.Status.ISSUED)), Decimal("0.00"))
        percentage = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", terms)
        required = (project.agreement.scope_amount * Decimal(percentage.group(1)) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if percentage else Decimal("0.01")
        if received < required and not override_reason.strip():
            label = f"{percentage.group(1)}% advance" if percentage else "an advance / deposit"
            raise ValidationError(f"Agreed payment terms require {label} before start; recorded collected receipts are {received} {project.agreement.currency}. Record the payment or an owner override reason.")
    project.starts_on = starts_on or timezone.localdate()
    project.due_date = due_date
    project.readiness_override_reason = override_reason.strip()
    project.status = Project.Status.ACTIVE
    project.save(update_fields=["starts_on", "due_date", "readiness_override_reason", "status", "updated_at"])
    return project


@transaction.atomic
def set_project_blocker(project, *, blocker):
    project = Project.objects.select_for_update().get(pk=project.pk)
    if project.status not in {Project.Status.ACTIVE, Project.Status.BLOCKED}:
        raise ValidationError("Only an active project can be blocked or resumed.")
    project.blocker = blocker.strip()
    project.status = Project.Status.BLOCKED if project.blocker else Project.Status.ACTIVE
    project.save(update_fields=["blocker", "status", "updated_at"])
    return project


@transaction.atomic
def complete_project(project, *, handover_summary, postmortem=""):
    project = Project.objects.select_for_update().get(pk=project.pk)
    if project.status != Project.Status.ACTIVE:
        raise ValidationError("Only an active project can be completed; resolve or resume its blocker first.")
    if not handover_summary.strip():
        raise ValidationError("Record the actual client handover before completing the project.")
    milestones = list(project.milestones.all())
    for milestone in milestones:
        if not milestone.acceptance_records.filter(result=AcceptanceRecord.Result.ACCEPTED).exists():
            raise ValidationError(f"Record client acceptance for milestone {milestone.position} before completing this project.")
    if not milestones and not project.work_logs.exists():
        raise ValidationError("Record delivered work or an owner-confirmed handover before completing this project.")
    project.status = Project.Status.COMPLETED
    project.archive_note = handover_summary.strip()
    project.postmortem = postmortem.strip()
    project.save(update_fields=["status", "archive_note", "postmortem", "updated_at"])
    return project


@transaction.atomic
def archive_project(project, *, reason, confirmed=False):
    project = Project.objects.select_for_update().get(pk=project.pk)
    if project.status == Project.Status.ARCHIVED:
        return project, False
    if project.status != Project.Status.COMPLETED:
        raise ValidationError("Complete and record handover before archiving this project.")
    if not confirmed or not reason.strip():
        raise ValidationError("Confirm the archive action and record why the completed project is being archived.")
    project.archive_note = f"{project.archive_note}\n\nArchive: {reason.strip()}".strip()
    project.status = Project.Status.ARCHIVED
    project.save(update_fields=["archive_note", "status", "updated_at"])
    return project, True


@transaction.atomic
def create_change_request(project, form):
    project = Project.objects.select_for_update().get(pk=project.pk)
    if project.status not in [Project.Status.ACTIVE, Project.Status.BLOCKED]:
        raise ValidationError("Change requests can only be added while delivery is active or blocked.")
    change_request = form.save(commit=False)
    change_request.project = project
    change_request.save()
    return change_request


@transaction.atomic
def mark_change_request_sent(change_request, *, document, owner_profile=None, sent_reference, confirmed=False):
    item = ChangeRequest.objects.select_for_update().select_related("project").get(pk=change_request.pk)
    if item.status != ChangeRequest.Status.DRAFT:
        raise ValidationError("Only a draft change request can be manually marked sent.")
    if item.project.status not in [Project.Status.ACTIVE, Project.Status.BLOCKED]:
        raise ValidationError("Change requests cannot be sent after project delivery is completed or archived.")
    if not confirmed or not sent_reference.strip():
        raise ValidationError("Confirm that you manually sent this version and record where it was sent.")
    document = _verify_finalized_document(
        document, source=item, allowed_types={"scope_amendment"}, owner_profile=owner_profile,
    )
    item.sent_reference = sent_reference.strip()
    item.status = ChangeRequest.Status.SENT
    item.save(update_fields=["sent_reference", "status", "updated_at"])
    from .document_lifecycle import record_document_lifecycle_event
    record_document_lifecycle_event(
        document, kind="sent", evidence="Owner confirmed manually sending this exact proposed scope-change PDF.",
        occurred_at=item.updated_at, external_reference=sent_reference,
    )
    return item


@transaction.atomic
def record_change_request_decision(change_request, *, status, approval_evidence, accepted_document=None, owner_profile=None):
    item = ChangeRequest.objects.select_for_update().get(pk=change_request.pk)
    if item.status != ChangeRequest.Status.SENT:
        raise ValidationError("Only a manually sent change request can receive a client decision.")
    if status not in [ChangeRequest.Status.APPROVED, ChangeRequest.Status.REJECTED]:
        raise ValidationError("Record an approval or rejection from the client.")
    if not approval_evidence.strip():
        raise ValidationError("Record how and when the client made this decision.")
    if status == ChangeRequest.Status.APPROVED:
        if not accepted_document:
            raise ValidationError("Select the exact finalized proposed document that the client approved.")
        accepted_document = _verify_accepted_document(
            accepted_document, source=item, allowed_types={"scope_amendment"},
        )
    item.status = status
    item.approval_evidence = approval_evidence.strip()
    item.save(update_fields=["status", "approval_evidence", "updated_at"])
    if status == ChangeRequest.Status.APPROVED and accepted_document:
        from .document_lifecycle import record_document_lifecycle_event
        record_document_lifecycle_event(
            accepted_document, kind="accepted", evidence=approval_evidence,
            occurred_at=item.updated_at, external_reference=item.sent_reference,
        )
    return item


def _scope_change_snapshot(project):
    agreement = project.agreement
    training = TrainingEngagement.objects.filter(agreement=agreement).first()
    return {
        "agreement": {
            "reference": agreement.reference,
            "effective_date": agreement.effective_date.isoformat(),
            "approved_scope": agreement.approved_scope,
            "payment_terms": agreement.payment_terms,
            "currency": agreement.currency,
            "scope_amount": str(agreement.scope_amount),
        },
        "project": {"due_date": project.due_date.isoformat() if project.due_date else None},
        "milestones": [
            {
                "id": milestone.pk, "position": milestone.position, "title": milestone.title,
                "deliverable": milestone.deliverable, "amount": str(milestone.amount) if milestone.amount is not None else None,
                "due_date": milestone.due_date.isoformat() if milestone.due_date else None,
                "acceptance_criteria": milestone.acceptance_criteria, "dependencies": milestone.dependencies,
                "status": milestone.status,
            }
            for milestone in project.milestones.order_by("position", "pk")
        ],
        "invoices": [
            {
                "id": invoice.pk, "invoice_number": invoice.invoice_number, "status": invoice.status,
                "currency": invoice.currency, "subtotal": str(invoice.subtotal), "tax_amount": str(invoice.tax_amount),
                "total": str(invoice.total), "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
            }
            for invoice in project.invoices.order_by("pk")
        ],
        "future_invoice_schedule": [
            {
                "id": item.pk, "planned_on": item.planned_on.isoformat(), "description": item.description,
                "amount": str(item.amount), "currency": item.currency, "milestone_id": item.milestone_id,
                "status": item.status, "source_application_id": item.source_application_id,
            }
            for item in project.future_invoice_schedule.order_by("planned_on", "pk")
        ],
        "training": ({
            "contracted_sessions": training.contracted_sessions,
            "rate_per_session": str(training.rate_per_session),
            "currency": training.currency,
            "rate_terms_confirmed": training.rate_terms_confirmed,
            "negotiated_discount_total": str(training.negotiated_discount_total),
            "contracted_slot_amounts": training.contracted_slot_amounts,
            "session_snapshots": [
                {"id": session.pk, "status": session.status, "slot": session.contract_slot,
                 "rate": str(session.rate_snapshot) if session.rate_snapshot is not None else None,
                 "amount": str(session.billable_amount) if session.billable_amount is not None else None,
                 "currency": session.currency_snapshot}
                for session in training.sessions.order_by("pk")
            ],
        } if training else None),
    }


def _change_money(raw, *, allow_none=False, allow_zero=False, label="amount"):
    if raw in (None, "") and allow_none:
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError(f"Enter a valid {label}.") from exc
    if not value.is_finite():
        raise ValidationError(f"Enter a finite {label}.")
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if value != rounded:
        raise ValidationError(f"Use no more than two decimal places for {label}.")
    if rounded < 0 or (rounded == 0 and not allow_zero):
        requirement = "nonnegative" if allow_zero else "greater than zero"
        raise ValidationError(f"The {label} must be {requirement}.")
    return rounded


@transaction.atomic
def apply_approved_change(
    change_request, *, revised_scope, revised_scope_amount, project_due_date,
    milestone_updates, future_invoice_schedule, application_reference, confirmed=False,
    revised_training_sessions=None, revised_training_rate=None, training_rate_evidence="",
):
    item = ChangeRequest.objects.select_for_update().select_related("project__agreement__quote_version__quote__opportunity").get(pk=change_request.pk)
    project = Project.objects.select_for_update().get(pk=item.project_id)
    agreement = Agreement.objects.select_for_update().get(pk=project.agreement_id)
    project.agreement = agreement
    if item.status != ChangeRequest.Status.APPROVED:
        raise ValidationError("Only a client-approved change request can be applied.")
    if ChangeApplication.objects.filter(change_request=item).exists():
        raise ValidationError("This approved change has already been applied. Create a new change request for another revision.")
    if project.status not in {Project.Status.ACTIVE, Project.Status.BLOCKED}:
        raise ValidationError("Changes can be applied only while project delivery is active or blocked.")
    if not confirmed or not (application_reference or "").strip():
        raise ValidationError("Confirm the application and record the signed amendment or verified client approval reference.")
    scope = (revised_scope or "").strip()
    if not scope:
        raise ValidationError("Record the complete approved scope after this change.")
    new_amount = _change_money(revised_scope_amount, label="revised agreed scope amount")
    if item.price_impact is not None and (new_amount - agreement.scope_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != item.price_impact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
        raise ValidationError("The revised agreement amount does not match the recorded client-approved price impact.")
    if project_due_date and project.starts_on and project_due_date < project.starts_on:
        raise ValidationError("The revised project due date cannot be before its recorded start date.")
    if project_due_date and project_due_date < timezone.localdate():
        raise ValidationError("Choose a future project due date or leave it blank if the amendment sets no due date.")
    training = TrainingEngagement.objects.select_for_update().filter(agreement=agreement).first()
    training_slot_amounts = None
    training_rate_value = None
    training_session_count = None
    if training:
        if (revised_training_sessions is None) != (revised_training_rate is None):
            raise ValidationError("A training amendment must explicitly establish both session count and rate.")
        terms_changed = (
            revised_training_sessions is not None
            and (revised_training_sessions != training.contracted_sessions or Decimal(revised_training_rate) != training.rate_per_session)
        )
        amount_changed = new_amount != agreement.scope_amount
        if (not training.rate_terms_confirmed or terms_changed or amount_changed) and (
            revised_training_sessions is None or not (training_rate_evidence or "").strip()
        ):
            raise ValidationError("Owner confirmation from the approved amendment must include the explicit contracted session count, session rate and supporting evidence.")
        training_session_count = revised_training_sessions or training.contracted_sessions
        training_rate_value = Decimal(revised_training_rate) if revised_training_rate is not None else training.rate_per_session
        if not training.rate_terms_confirmed and revised_training_rate is None:
            raise ValidationError("Historical training terms are unverified. Reconcile the original client-approved count and rate before applying an amendment.")
        contractual_gross = (training_rate_value * training_session_count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if new_amount > contractual_gross:
            raise ValidationError("The amended training amount exceeds explicit session-rate terms. Add a separate approved scope allocation before applying it.")
        if new_amount != contractual_gross and not (training_rate_evidence or "").strip():
            raise ValidationError("Record evidence for the approved training discount/reconciliation before applying the amendment.")
        if training_session_count < training.reserved_contracted_sessions:
            raise ValidationError("The revised contracted session count cannot be below sessions already scheduled or completed.")
        historical_sessions = list(training.sessions.filter(additional_approved=False).filter(
            Q(status=TrainingSession.Status.COMPLETED) | Q(invoice_line__isnull=False),
        ).exclude(status=TrainingSession.Status.RESCHEDULED).order_by("pk"))
        if any(session.billable_amount is None or session.contract_slot is None for session in historical_sessions):
            raise ValidationError("A completed or invoiced historical session has no verified amount. Reconcile those sessions before changing the training agreement.")
        historical_slots = {session.contract_slot for session in historical_sessions}
        if historical_slots and max(historical_slots) > training_session_count:
            raise ValidationError("The revised contracted session count cannot remove a delivered or invoiced session slot.")
        historical_total = sum((session.billable_amount for session in historical_sessions), Decimal("0.00"))
        remaining_amount = new_amount - historical_total
        future_slots = [slot for slot in range(1, training_session_count + 1) if slot not in historical_slots]
        if remaining_amount < 0 or (not future_slots and remaining_amount != 0):
            raise ValidationError("The amended training total cannot reconcile with delivered/invoiced sessions. Owner review is required.")
        if future_slots:
            allocated = _training_amount_slots(remaining_amount, len(future_slots))
            training_slot_amounts = {str(slot): allocated[str(index)] for index, slot in enumerate(future_slots, start=1)}
        else:
            training_slot_amounts = {}
    if not isinstance(milestone_updates, list) or not isinstance(future_invoice_schedule, list):
        raise ValidationError("Milestone and invoice schedule updates must each be JSON lists.")
    if len(milestone_updates) > 100 or len(future_invoice_schedule) > 100:
        raise ValidationError("A single change application may include at most 100 milestone or invoice schedule rows.")

    planned_milestones = list(Milestone.objects.select_for_update().filter(project=project, status=Milestone.Status.PLANNED).order_by("position", "pk"))
    planned_by_id = {milestone.pk: milestone for milestone in planned_milestones}
    normalized_milestones = {}
    for raw in milestone_updates:
        if not isinstance(raw, dict):
            raise ValidationError("Each milestone update must be a JSON object.")
        if isinstance(raw.get("id"), bool):
            raise ValidationError("Each milestone update needs the ID of a currently planned milestone.")
        try:
            milestone_id = int(raw.get("id"))
        except (TypeError, ValueError) as exc:
            raise ValidationError("Each milestone update needs the ID of a currently planned milestone.") from exc
        if milestone_id in normalized_milestones or milestone_id not in planned_by_id:
            raise ValidationError("Milestone updates must list every planned milestone exactly once and cannot revise a worked, accepted or invoiced milestone.")
        milestone = planned_by_id[milestone_id]
        if milestone.work_logs.exists() or milestone.acceptance_records.exists() or milestone.invoices.exists():
            raise ValidationError(f"Milestone {milestone.position} has delivery or invoice history and cannot be rewritten by this change.")
        title = str(raw.get("title") or "").strip()
        deliverable = str(raw.get("deliverable") or "").strip()
        acceptance = str(raw.get("acceptance_criteria") or "").strip()
        dependencies = str(raw.get("dependencies") or "").strip()
        if not title or len(title) > 180 or not deliverable:
            raise ValidationError("Every planned milestone needs a title and deliverable within the saved field limits.")
        if len(acceptance) > 4000 or len(dependencies) > 1000:
            raise ValidationError("Milestone acceptance and dependency text exceed the supported length.")
        amount = _change_money(raw.get("amount"), allow_none=True, allow_zero=True, label="milestone amount")
        due_date = None
        if raw.get("due_date"):
            try:
                due_date = date.fromisoformat(str(raw["due_date"]))
            except ValueError as exc:
                raise ValidationError("Enter milestone due dates in YYYY-MM-DD format.") from exc
            if due_date < timezone.localdate():
                raise ValidationError("A revised planned milestone due date cannot be in the past.")
        normalized_milestones[milestone_id] = {
            "instance": milestone, "title": title, "deliverable": deliverable, "amount": amount,
            "due_date": due_date, "acceptance_criteria": acceptance, "dependencies": dependencies,
        }
    if set(normalized_milestones) != set(planned_by_id):
        raise ValidationError("Include every currently planned milestone in the replacement plan; use [] only when none are planned.")

    engagement_model = agreement.quote_version.engagement_model
    fixed_scope = engagement_model in {QuoteVersion.Engagement.FIXED, QuoteVersion.Engagement.MILESTONE}
    if fixed_scope:
        if any(milestone.amount is None for milestone in project.milestones.exclude(status=Milestone.Status.PLANNED)):
            raise ValidationError("A historical milestone has no recorded amount; resolve the scope allocation before applying this change.")
        milestone_total = sum(
            (milestone.amount for milestone in project.milestones.exclude(status=Milestone.Status.PLANNED)),
            Decimal("0.00"),
        ) + sum((values["amount"] for values in normalized_milestones.values() if values["amount"] is not None), Decimal("0.00"))
        if any(values["amount"] is None for values in normalized_milestones.values()) or milestone_total != new_amount:
            raise ValidationError(f"Revised milestone amounts must total the revised agreed scope amount ({new_amount} {agreement.currency}).")

    existing_milestones = {milestone.pk: milestone for milestone in project.milestones.all()}
    normalized_schedule = []
    for raw in future_invoice_schedule:
        if not isinstance(raw, dict):
            raise ValidationError("Each future invoice schedule entry must be a JSON object.")
        try:
            planned_on = date.fromisoformat(str(raw.get("planned_on", "")))
        except ValueError as exc:
            raise ValidationError("Enter planned invoice dates in YYYY-MM-DD format.") from exc
        if planned_on < timezone.localdate():
            raise ValidationError("Future invoice schedule dates cannot be in the past.")
        description = str(raw.get("description") or "").strip()
        if not description or len(description) > 240:
            raise ValidationError("Each planned invoice needs a short description.")
        amount = _change_money(raw.get("amount"), label="planned invoice amount")
        milestone_id = raw.get("milestone_id")
        milestone = None
        if milestone_id not in (None, ""):
            try:
                milestone = existing_milestones[int(milestone_id)]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValidationError("A planned invoice milestone must belong to this project.") from exc
        normalized_schedule.append({
            "planned_on": planned_on, "description": description, "amount": amount,
            "milestone": milestone,
        })

    if project.invoices.filter(status=Invoice.Status.DRAFT).exists():
        raise ValidationError("Void or issue existing invoice drafts before applying the change, then review a fresh future schedule.")
    if fixed_scope:
        issued = project.invoices.filter(status=Invoice.Status.ISSUED).aggregate(total=Sum("subtotal"))["total"] or Decimal("0.00")
        remaining = new_amount - issued
        planned_total = sum((row["amount"] for row in normalized_schedule), Decimal("0.00"))
        if remaining < 0:
            raise ValidationError("The revised contract amount cannot be less than net invoices already issued.")
        if normalized_schedule and planned_total != remaining:
            raise ValidationError(f"Future invoice amounts must total the revised scope remaining after issued invoices ({remaining} {agreement.currency}).")

    before = _scope_change_snapshot(project)
    agreement.approved_scope = scope
    agreement.scope_amount = new_amount
    agreement.save(update_fields=["approved_scope", "scope_amount", "updated_at"])
    if training:
        terms_changed = (training_session_count != training.contracted_sessions or training_rate_value != training.rate_per_session)
        training.contracted_sessions = training_session_count
        training.rate_per_session = training_rate_value
        training.rate_terms_confirmed = True
        training.rate_reconciliation_evidence = (training_rate_evidence or training.rate_reconciliation_evidence).strip()
        training.negotiated_discount_total = (training_rate_value * training_session_count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) - new_amount
        training.contracted_slot_amounts = training_slot_amounts or {}
        training.save(update_fields=["contracted_sessions", "rate_per_session", "rate_terms_confirmed", "rate_reconciliation_evidence", "negotiated_discount_total", "contracted_slot_amounts", "updated_at"])
        for session in training.sessions.filter(additional_approved=False, status=TrainingSession.Status.SCHEDULED, invoice_line__isnull=True):
            if session.contract_slot and str(session.contract_slot) in training.contracted_slot_amounts:
                session.rate_snapshot = training_rate_value
                session.billable_amount = Decimal(training.contracted_slot_amounts[str(session.contract_slot)])
                session.currency_snapshot = training.currency
                session.save(update_fields=["rate_snapshot", "billable_amount", "currency_snapshot", "updated_at"])
    project.due_date = project_due_date
    project.save(update_fields=["due_date", "updated_at"])
    for values in normalized_milestones.values():
        milestone = values["instance"]
        milestone.title = values["title"]
        milestone.deliverable = values["deliverable"]
        milestone.amount = values["amount"]
        milestone.due_date = values["due_date"]
        milestone.acceptance_criteria = values["acceptance_criteria"]
        milestone.dependencies = values["dependencies"]
        milestone.save(update_fields=["title", "deliverable", "amount", "due_date", "acceptance_criteria", "dependencies", "updated_at"])
    now = timezone.now()
    project.future_invoice_schedule.filter(status=FutureInvoiceScheduleItem.Status.PLANNED).update(
        status=FutureInvoiceScheduleItem.Status.SUPERSEDED, updated_at=now,
    )
    application = ChangeApplication.objects.create(
        change_request=item, application_reference=application_reference.strip(), applied_at=now,
        before_snapshot=before,
    )
    for row in normalized_schedule:
        FutureInvoiceScheduleItem.objects.create(
            project=project, planned_on=row["planned_on"], description=row["description"],
            amount=row["amount"], currency=agreement.currency, milestone=row["milestone"],
            source_application=application,
        )
    application.after_snapshot = _scope_change_snapshot(project)
    application.save(update_fields=["after_snapshot", "updated_at"])
    Activity.objects.create(
        opportunity=agreement.quote_version.quote.opportunity,
        kind=Activity.Kind.NOTE,
        summary="Approved scope change explicitly applied",
        details=f"Change request #{item.pk}; amendment reference: {application.application_reference}; revised amount: {agreement.currency} {new_amount}.",
    )
    return application


@transaction.atomic
def save_recurring_engagement(agreement, form):
    agreement = Agreement.objects.select_for_update().select_related("quote_version").get(pk=agreement.pk)
    if agreement.quote_version.engagement_model != QuoteVersion.Engagement.RETAINER:
        raise ValidationError("Only an agreement created from a retainer quote can have renewal tracking.")
    if form.cleaned_data["currency"] != agreement.currency:
        raise ValidationError("Recurring engagement currency must match its written agreement.")
    recurring = form.save(commit=False)
    recurring.agreement = agreement
    recurring.save()
    return recurring


def _advance_billing_date(value, cadence):
    month_steps = {
        RecurringEngagement.CADENCE_MONTHLY: 1,
        RecurringEngagement.CADENCE_QUARTERLY: 3,
        RecurringEngagement.CADENCE_ANNUAL: 12,
    }
    if cadence not in month_steps:
        raise ValidationError("Choose a supported monthly, quarterly or annual billing cadence.")
    target_month_index = value.year * 12 + value.month - 1 + month_steps[cadence]
    target_year, target_month_zero_indexed = divmod(target_month_index, 12)
    target_month = target_month_zero_indexed + 1
    target_day = min(value.day, calendar.monthrange(target_year, target_month)[1])
    return date(target_year, target_month, target_day)


def _claim_invoice_number():
    sequence, _ = InvoiceSequence.objects.select_for_update().get_or_create(pk=1)
    number = f"ASC-{timezone.localdate():%Y}-{sequence.next_number:04d}"
    sequence.next_number += 1
    sequence.save(update_fields=["next_number"])
    return number


def generate_recurring_invoice_drafts(*, as_of=None, recurring_engagement_ids=None, max_per_engagement=12):
    """Create bounded, duplicate-safe invoice drafts for due owner-configured retainers."""
    as_of = as_of or timezone.localdate()
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValidationError("The recurring draft generation date must be a date.")
    if not 1 <= max_per_engagement <= 24:
        raise ValidationError("The per-engagement catch-up limit must be between 1 and 24.")
    ids = RecurringEngagement.objects.filter(active=True, next_billing_date__lte=as_of)
    if recurring_engagement_ids is not None:
        ids = ids.filter(pk__in=recurring_engagement_ids)

    result = {"created": [], "skipped": [], "still_due": []}
    for recurring_id in ids.values_list("pk", flat=True).order_by("pk"):
        with transaction.atomic():
            recurring = RecurringEngagement.objects.select_for_update().select_related(
                "agreement__quote_version__quote__opportunity__company",
            ).get(pk=recurring_id)
            if not recurring.active:
                continue
            agreement = recurring.agreement
            if agreement.quote_version.engagement_model != QuoteVersion.Engagement.RETAINER:
                result["skipped"].append({"engagement_id": recurring.pk, "reason": "Agreement is not a retainer quote."})
                continue
            if recurring.currency != agreement.currency or recurring.amount <= 0:
                result["skipped"].append({"engagement_id": recurring.pk, "reason": "Recurring amount or currency needs owner review."})
                continue
            if recurring.cadence not in {choice[0] for choice in RecurringEngagement.CADENCE_CHOICES}:
                result["skipped"].append({"engagement_id": recurring.pk, "reason": "Unsupported cadence; review the schedule before creating drafts."})
                continue
            project = Project.objects.filter(agreement=agreement).first()
            if not project:
                result["skipped"].append({"engagement_id": recurring.pk, "reason": "No project exists for this written agreement."})
                continue

            generated = 0
            while recurring.active and recurring.next_billing_date <= as_of and generated < max_per_engagement:
                scheduled_for = recurring.next_billing_date
                existing = RecurringInvoiceDraft.objects.filter(
                    recurring_engagement=recurring, scheduled_for=scheduled_for,
                ).first()
                next_date = _advance_billing_date(scheduled_for, recurring.cadence)
                if existing:
                    recurring.next_billing_date = next_date
                    recurring.save(update_fields=["next_billing_date", "updated_at"])
                    continue

                amount = recurring.amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                client = agreement.quote_version.quote.opportunity.company
                invoice = Invoice.objects.create(
                    invoice_number=_claim_invoice_number(),
                    project=project,
                    client_name_snapshot=client.name if client else "",
                    currency=recurring.currency,
                    subtotal=amount,
                    tax_amount=Decimal("0.00"),
                    total=amount,
                    status=Invoice.Status.DRAFT,
                )
                InvoiceLine.objects.create(
                    invoice=invoice,
                    description=f"Recurring retainer fee scheduled for {scheduled_for.isoformat()}",
                    quantity=Decimal("1.00"),
                    unit_amount=amount,
                    line_total=amount,
                )
                RecurringInvoiceDraft.objects.create(
                    recurring_engagement=recurring,
                    scheduled_for=scheduled_for,
                    amount_snapshot=amount,
                    currency_snapshot=recurring.currency,
                    invoice=invoice,
                )
                recurring.next_billing_date = next_date
                recurring.save(update_fields=["next_billing_date", "updated_at"])
                result["created"].append({
                    "engagement_id": recurring.pk,
                    "invoice_id": invoice.pk,
                    "invoice_number": invoice.invoice_number,
                    "scheduled_for": scheduled_for,
                })
                generated += 1

            if recurring.next_billing_date <= as_of:
                result["still_due"].append({
                    "engagement_id": recurring.pk,
                    "next_billing_date": recurring.next_billing_date,
                })
    return result


@transaction.atomic
def record_milestone_acceptance(milestone, *, result, evidence):
    milestone = Milestone.objects.select_for_update().get(pk=milestone.pk)
    if not evidence.strip():
        raise ValidationError("Record the client's acceptance or requested-change evidence.")
    record = AcceptanceRecord.objects.create(milestone=milestone, result=result, evidence=evidence.strip())
    milestone.status = Milestone.Status.ACCEPTED if result == AcceptanceRecord.Result.ACCEPTED else Milestone.Status.ACTIVE
    milestone.save(update_fields=["status", "updated_at"])
    return record


@transaction.atomic
def create_invoice(project, form):
    project = Project.objects.select_for_update().select_related("agreement").get(pk=project.pk)
    data = form.cleaned_data
    milestone = data.get("milestone")
    if data["currency"] != project.agreement.currency:
        raise ValidationError("Invoice currency must match the signed agreement. No implicit FX conversion is used.")
    if milestone and milestone.project_id != project.pk:
        raise ValidationError("The selected milestone belongs to another project.")
    line_total = (data["quantity"] * data["unit_amount"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    subtotal = line_total
    hourly = project.agreement.quote_version.engagement_model == QuoteVersion.Engagement.HOURLY
    logs = list(data.get("work_logs") or [])
    available_by_log = {}
    if hourly:
        if milestone:
            raise ValidationError("Hourly invoices use approved work logs, not fixed-scope milestone amounts.")
        agreed_rate = project.agreement.quote_version.target_rate
        if agreed_rate is None or data["unit_amount"] != agreed_rate:
            raise ValidationError("Hourly invoice rate must match the owner-approved rate in the exact signed quote version.")
        if not logs:
            raise ValidationError("Select approved billable work logs before creating an hourly invoice.")
        for work_log in WorkLog.objects.select_for_update().filter(pk__in=[item.pk for item in logs], project=project, approved=True, billable=True):
            used = sum((item.hours for item in WorkLogInvoiceAllocation.objects.filter(work_log=work_log).exclude(invoice_line__invoice__status=Invoice.Status.VOID)), Decimal("0.00"))
            available_by_log[work_log.pk] = work_log.hours - used
        if len(available_by_log) != len(logs) or any(hours <= 0 for hours in available_by_log.values()):
            raise ValidationError("Every selected work log must belong to this project and have approved, unbilled billable hours.")
        available = sum(available_by_log.values(), Decimal("0.00"))
        if data["quantity"] > available:
            raise ValidationError(f"Invoice hours exceed selected approved, uninvoiced time ({available} hours).")
    if milestone:
        already_invoiced = sum((item.subtotal for item in milestone.invoices.filter(status__in=[Invoice.Status.DRAFT, Invoice.Status.ISSUED])), Decimal("0.00"))
        remaining = (milestone.amount or Decimal("0.00")) - already_invoiced
        if subtotal > remaining:
            raise ValidationError(f"This invoice would exceed the milestone's remaining uninvoiced amount of {remaining} {project.agreement.currency}.")
    invoice = form.save(commit=False)
    invoice.project = project
    invoice.invoice_number = _claim_invoice_number()
    invoice.subtotal = subtotal
    invoice.total = subtotal + data.get("tax_amount", Decimal("0.00"))
    invoice.status = Invoice.Status.DRAFT
    invoice.save()
    line = InvoiceLine.objects.create(invoice=invoice, description=data["line_description"].strip(), quantity=data["quantity"], unit_amount=data["unit_amount"], line_total=line_total)
    if hourly:
        remaining = data["quantity"]
        for work_log in logs:
            available_hours = available_by_log[work_log.pk]
            allocated_hours = min(remaining, available_hours)
            if allocated_hours > 0:
                WorkLogInvoiceAllocation.objects.create(work_log=work_log, invoice_line=line, hours=allocated_hours)
                remaining -= allocated_hours
            if remaining == 0:
                break
    return invoice


@transaction.atomic
def void_invoice(invoice, *, reason, confirmed=False):
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status == Invoice.Status.VOID:
        return invoice, False
    if invoice.status not in {Invoice.Status.DRAFT, Invoice.Status.ISSUED}:
        raise ValidationError("Only a draft or unpaid issued invoice can be voided.")
    if not confirmed:
        raise ValidationError("Confirm the invoice has no actual collected payment or issued credit note before voiding.")
    if not reason.strip():
        raise ValidationError("Record a reason for voiding this invoice.")
    if invoice.allocations.exists() or invoice.credit_notes.filter(status=CreditNote.Status.ISSUED).exists():
        raise ValidationError("An invoice with collected cash or issued credit cannot be voided; record the appropriate refund or credit workflow.")
    invoice.status = Invoice.Status.VOID
    invoice.void_reason = reason.strip()
    invoice.save(update_fields=["status", "void_reason", "updated_at"])
    return invoice, True


@transaction.atomic
def issue_invoice(invoice, *, owner_profile, document, evidence, external_reference=""):
    invoice = Invoice.objects.select_for_update().select_related("project__agreement", "milestone").get(pk=invoice.pk)
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError("Only a draft invoice can be issued.")
    if not owner_profile.legal_name.strip() or not owner_profile.payment_instructions.strip():
        raise ValidationError("Confirm the legal invoice name and payment instructions in Settings before issuing.")
    evidence = (evidence or "").strip()
    if not evidence:
        raise ValidationError("Record how the finalized invoice was formally issued.")
    if not invoice.client_name_snapshot.strip():
        raise ValidationError("Confirm the client identity before issuing this invoice.")
    if not invoice.issue_date or not invoice.due_date or invoice.due_date < invoice.issue_date:
        raise ValidationError("Set a valid issue date and due date before issuing.")
    if invoice.issue_date > timezone.localdate():
        raise ValidationError("An invoice cannot be issued with a future issue date.")
    lines = list(invoice.lines.all())
    if not lines or sum((line.line_total for line in lines), Decimal("0.00")) != invoice.subtotal:
        raise ValidationError("Invoice items must add up exactly to the invoice subtotal.")
    invoice.owner_name_snapshot = owner_profile.legal_name.strip()
    invoice.owner_address_snapshot = owner_profile.business_address.strip()
    invoice.owner_tax_registration_snapshot = owner_profile.tax_registration.strip()
    invoice.payment_instructions_snapshot = owner_profile.payment_instructions.strip()
    document = _verify_finalized_document(
        document, source=invoice, allowed_types={"invoice"}, owner_profile=owner_profile,
    )
    invoice.issued_at = timezone.now()
    invoice.status = Invoice.Status.ISSUED
    invoice.save(update_fields=["owner_name_snapshot", "owner_address_snapshot", "owner_tax_registration_snapshot", "payment_instructions_snapshot", "issued_at", "status", "updated_at"])
    if invoice.milestone:
        invoice.milestone.status = Milestone.Status.INVOICED
        invoice.milestone.save(update_fields=["status", "updated_at"])
    from .document_lifecycle import record_document_lifecycle_event
    record_document_lifecycle_event(
        document, kind="issued", evidence=evidence,
        occurred_at=invoice.issued_at, external_reference=external_reference,
    )
    return invoice


@transaction.atomic
def allocate_payment(payment, invoice, amount):
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    amount = Decimal(amount)
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError("Payments can only be allocated to an issued invoice.")
    if payment.currency != invoice.currency:
        raise ValidationError("Receipt and invoice currencies must match.")
    if amount <= 0:
        raise ValidationError("Allocation must be greater than zero.")
    if PaymentAllocation.objects.filter(payment=payment, invoice=invoice).exists():
        raise ValidationError("This receipt is already allocated to this invoice; use a new receipt record for a separate payment.")
    if amount > payment.unallocated_amount:
        raise ValidationError("Allocation exceeds the unallocated part of this actual receipt.")
    if amount > invoice.balance_due:
        raise ValidationError("Allocation exceeds the invoice balance; record any overpayment separately as an unapplied receipt.")
    allocation = PaymentAllocation.objects.create(payment=payment, invoice=invoice, amount=amount)
    if invoice.balance_due == 0 and invoice.collected_amount >= invoice.total and invoice.milestone:
        invoice.milestone.status = Milestone.Status.PAID
        invoice.milestone.save(update_fields=["status", "updated_at"])
    return allocation


@transaction.atomic
def record_payment(data):
    payment = Payment.objects.create(
        received_on=data["received_on"],
        amount=data["amount"],
        currency=data["currency"],
        reference=data.get("reference") or None,
        method=data.get("method", ""),
        fees=data.get("fees", 0),
        note=data.get("note", "").strip(),
    )
    invoice = data.get("invoice")
    allocated_amount = data.get("allocated_amount") or Decimal("0.00")
    if invoice and allocated_amount:
        allocate_payment(payment, invoice, allocated_amount)
    return payment


@transaction.atomic
def record_payment_reversal(allocation, *, amount, reason, reference="", reversed_on=None):
    allocation = PaymentAllocation.objects.select_for_update().select_related("payment", "invoice").get(pk=allocation.pk)
    amount = Decimal(amount)
    already_reversed = sum((item.amount for item in allocation.reversals.all()), Decimal("0.00"))
    if amount <= 0 or amount > allocation.amount - already_reversed:
        raise ValidationError("Reversal must be positive and no greater than the still-collected allocated amount.")
    if not reason.strip():
        raise ValidationError("Record why a refund or credit was issued.")
    reversed_on = reversed_on or timezone.localdate()
    if reversed_on > timezone.localdate():
        raise ValidationError("A refund cannot be recorded with a future date.")
    reversal = PaymentReversal.objects.create(allocation=allocation, amount=amount, reason=reason.strip(), reference=reference.strip(), reversed_on=reversed_on)
    if allocation.invoice.milestone and allocation.invoice.milestone.status == Milestone.Status.PAID and allocation.invoice.collected_amount < allocation.invoice.total:
        allocation.invoice.milestone.status = Milestone.Status.INVOICED
        allocation.invoice.milestone.save(update_fields=["status", "updated_at"])
    return reversal


@transaction.atomic
def issue_credit_note(invoice, *, reference, amount, reason, issued_on):
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    amount = Decimal(amount)
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError("A credit note can only adjust an issued invoice.")
    if amount <= 0 or amount > invoice.balance_due:
        raise ValidationError("Credit must be positive and cannot exceed the unpaid invoice balance.")
    if issued_on and issued_on > timezone.localdate():
        raise ValidationError("A credit note cannot be issued with a future date.")
    if not reference.strip() or not reason.strip():
        raise ValidationError("Record a credit note reference and reason.")
    return CreditNote.objects.create(
        invoice=invoice,
        reference=reference.strip(),
        amount=amount,
        currency=invoice.currency,
        reason=reason.strip(),
        issued_on=issued_on,
        status=CreditNote.Status.DRAFT,
    )


@transaction.atomic
def finalize_credit_note_issue(credit_note, *, document, evidence, external_reference="", owner_profile=None):
    credit_note = CreditNote.objects.select_for_update().select_related("invoice").get(pk=credit_note.pk)
    invoice = Invoice.objects.select_for_update().get(pk=credit_note.invoice_id)
    if credit_note.status != CreditNote.Status.DRAFT:
        raise ValidationError("Only a draft credit note can be issued.")
    if invoice.status != Invoice.Status.ISSUED:
        raise ValidationError("A credit note can only adjust an issued invoice.")
    if credit_note.amount <= 0 or credit_note.amount > invoice.balance_due:
        raise ValidationError("Credit must be positive and cannot exceed the current unpaid invoice balance.")
    if not credit_note.issued_on or credit_note.issued_on > timezone.localdate():
        raise ValidationError("Set a valid non-future credit note issue date.")
    evidence = (evidence or "").strip()
    if not evidence:
        raise ValidationError("Record how this finalized credit note was formally issued.")
    document = _verify_finalized_document(
        document, source=credit_note, allowed_types={"credit_note"}, owner_profile=owner_profile,
    )
    credit_note.status = CreditNote.Status.ISSUED
    credit_note.save(update_fields=["status"])
    from .document_lifecycle import record_document_lifecycle_event
    record_document_lifecycle_event(
        document, kind="issued", evidence=evidence,
        occurred_at=timezone.now(), external_reference=external_reference,
    )
    return credit_note
