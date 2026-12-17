from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from urllib.parse import urlsplit

from .models import (
    Activity,
    AgencyInteraction,
    AgencyOutreachDraft,
    AgencyPartnership,
    Company,
    Contact,
    DiscoveryItem,
    Evidence,
    Opportunity,
)
from .services import evidence_fingerprint, find_duplicate, normalize_url


@transaction.atomic
def save_agency_partnership(form, *, instance=None):
    """Save one agency profile and its owner-supplied company/contact evidence."""
    data = form.cleaned_data
    name = data["company_name"].strip()
    company, _created = Company.objects.get_or_create(name=name)
    existing = AgencyPartnership.objects.filter(company=company).first()
    if existing and (instance is None or existing.pk != instance.pk):
        raise ValidationError("An agency workspace already exists for this company; edit that profile instead.")
    partnership = form.save(commit=False)
    partnership.company = company
    method = (data.get("contact_method") or "").strip()
    if method:
        contact, _contact_created = Contact.objects.get_or_create(
            company=company,
            business_contact_method=method,
            defaults={
                "name": (data.get("contact_name") or "").strip(),
                "role": (data.get("contact_role") or "").strip(),
                "contact_evidence": (data.get("contact_evidence") or "").strip(),
            },
        )
        contact.name = (data.get("contact_name") or "").strip()
        contact.role = (data.get("contact_role") or "").strip()
        contact.contact_evidence = (data.get("contact_evidence") or "").strip()
        contact.save(update_fields=["name", "role", "contact_evidence", "updated_at"])
        partnership.contact = contact
    else:
        partnership.contact = None
    partnership.contact_evidence = (data.get("contact_evidence") or "").strip()
    partnership.save()
    form.save_m2m()
    website_host = urlsplit(partnership.website).hostname if partnership.website else ""
    if website_host and not company.domain:
        company.domain = website_host[:253]
        company.save(update_fields=["domain", "updated_at"])
    return partnership


@transaction.atomic
def record_agency_interaction(partnership, *, kind, summary, evidence_reference="", source_url=""):
    partnership = AgencyPartnership.objects.select_for_update().get(pk=partnership.pk)
    if kind not in AgencyInteraction.Kind.values or kind == AgencyInteraction.Kind.CONTACT_SENT:
        raise ValidationError("Choose an owner-recorded research, reply, meeting, agreement or note event.")
    if not summary.strip():
        raise ValidationError("Record a concise summary of the actual interaction.")
    interaction = AgencyInteraction.objects.create(
        partnership=partnership, kind=kind, summary=summary.strip(),
        evidence_reference=evidence_reference.strip(), source_url=source_url.strip(),
    )
    if kind == AgencyInteraction.Kind.REPLY:
        partnership.status = AgencyPartnership.Status.REPLIED
        partnership.save(update_fields=["status", "updated_at"])
    return interaction


@transaction.atomic
def mark_agency_draft_sent(draft, *, send_reference, confirmed=False):
    draft = AgencyOutreachDraft.objects.select_for_update().select_related("partnership", "partnership__contact", "contact").get(pk=draft.pk)
    if draft.status == AgencyOutreachDraft.Status.SENT:
        return draft
    if not confirmed or not send_reference.strip():
        raise ValidationError("Confirm the actual manual send and record where and when it happened.")
    if not draft.reviewed_at:
        raise ValidationError("Review and save the exact agency message before recording a send.")
    contact = draft.contact or draft.partnership.contact
    if not contact or not contact.business_contact_method:
        raise ValidationError("Select an evidenced published business contact channel before sending.")
    if contact.is_suppressed:
        raise ValidationError("This contact is suppressed; do not send outreach.")
    if not (contact.contact_evidence or draft.partnership.contact_evidence):
        raise ValidationError("The selected contact channel has no publication evidence.")
    previous = AgencyOutreachDraft.objects.filter(contact=contact, status=AgencyOutreachDraft.Status.SENT).exclude(pk=draft.pk).order_by("-sent_at").first()
    if previous:
        reply_since = AgencyInteraction.objects.filter(
            partnership__contact=contact,
            kind=AgencyInteraction.Kind.REPLY,
            occurred_at__gt=previous.sent_at,
        ).exists()
        if not reply_since:
            raise ValidationError("An earlier message to this contact has no recorded reply. Do not repeat outreach to an unresponsive contact.")
    now = timezone.now()
    draft.contact = contact
    draft.status = AgencyOutreachDraft.Status.SENT
    draft.sent_at = now
    draft.send_reference = send_reference.strip()
    draft.save(update_fields=["contact", "status", "sent_at", "send_reference", "updated_at"])
    AgencyInteraction.objects.create(
        partnership=draft.partnership,
        kind=AgencyInteraction.Kind.CONTACT_SENT,
        occurred_at=now,
        summary="Owner manually sent reviewed agency outreach draft",
        evidence_reference=draft.send_reference,
        source_url=draft.partnership.research_source_url,
    )
    if draft.partnership.status not in {AgencyPartnership.Status.PARTNERED, AgencyPartnership.Status.DECLINED}:
        draft.partnership.status = AgencyPartnership.Status.CONTACTED
        draft.partnership.save(update_fields=["status", "updated_at"])
    return draft


@transaction.atomic
def promote_agency_requirement(partnership, *, stage, confirmed=False):
    partnership = AgencyPartnership.objects.select_for_update().select_related("company", "contact", "promoted_opportunity").get(pk=partnership.pk)
    if not confirmed:
        raise ValidationError("Confirm that you reviewed and explicitly promote the agency requirement.")
    if partnership.promoted_opportunity_id:
        return partnership.promoted_opportunity
    if partnership.demand_status != AgencyPartnership.DemandStatus.CONFIRMED:
        raise ValidationError("Prospective partnership interest is not a confirmed subcontracting requirement.")
    if not partnership.demand_evidence.strip() or not partnership.demand_source_url or not partnership.demand_verified_at:
        raise ValidationError("Confirmed demand needs explicit source wording, its original URL and a verification date.")
    if stage not in {Opportunity.Stage.RESEARCHING, Opportunity.Stage.QUALIFIED}:
        raise ValidationError("Choose Researching or owner-qualified as the initial pipeline stage.")
    title = f"Subcontracting requirement — {partnership.company.name}"
    existing = find_duplicate(partnership.demand_source_url, title, partnership.demand_evidence)
    if existing:
        partnership.promoted_opportunity = existing
        partnership.save(update_fields=["promoted_opportunity", "updated_at"])
        return existing
    opportunity = Opportunity.objects.create(
        company=partnership.company,
        contact=partnership.contact,
        title=title,
        kind=Opportunity.Kind.AGENCY,
        requirement_summary=partnership.demand_evidence,
        stage=stage,
        source_label="Confirmed agency subcontracting requirement",
        engagement_type=DiscoveryItem.EngagementType.AGENCY,
    )
    normalized = normalize_url(partnership.demand_source_url)
    fingerprint = evidence_fingerprint(partnership.demand_source_url, title, partnership.demand_evidence)
    Evidence.objects.create(
        opportunity=opportunity,
        source_url=partnership.demand_source_url,
        normalized_url=normalized,
        source_text=partnership.demand_evidence,
        kind=Evidence.Kind.OBSERVED,
        observed_at=timezone.now(),
        fingerprint=fingerprint,
    )
    Activity.objects.create(
        opportunity=opportunity,
        kind=Activity.Kind.CAPTURED,
        summary="Owner promoted a confirmed agency requirement",
        details=f"Agency profile #{partnership.pk}; requirement verification date {partnership.demand_verified_at.isoformat()}.",
    )
    partnership.promoted_opportunity = opportunity
    partnership.save(update_fields=["promoted_opportunity", "updated_at"])
    return opportunity
