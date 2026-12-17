import csv
import json
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .forms import (
    AgencyDraftSendForm,
    AgencyInteractionForm,
    AgencyOutreachDraftForm,
    AgencyPartnershipForm,
    AgencyRequirementPromotionForm,
    CaptureForm,
    ClaimForm,
    AcceptanceForm,
    AgreementForm,
    BriefApprovalForm,
    ContactForm,
    ContactSuppressionForm,
    ChangeRequestForm,
    ChangeApplicationForm,
    ChangeRequestSendForm,
    ChangeRequestDecisionForm,
    CreditNoteForm,
    CreditNoteIssueForm,
    CsvUploadForm,
    DiscoveryImportForm,
    DiscoveryItemReviewForm,
    DiscoveryManualCaptureForm,
    QuickCapturePasteForm,
    QuickCaptureReviewForm,
    DiscoveryRankingConfigForm,
    DiscoveryRSSConfigForm,
    DiscoveryStatusForm,
    DiscoveryPromotionForm,
    DiscoveryMergeForm,
    DiscoveryBriefForm,
    DiscoveryCallForm,
    DiscoveryCallStatusForm,
    ExpenseForm,
    InvoiceDraftForm,
    InvoiceIssueForm,
    InvoiceVoidForm,
    MilestoneForm,
    MarkSentForm,
    OutreachDraftForm,
    OwnerProfileForm,
    PaymentReceiveForm,
    PaymentReversalForm,
    PaymentAllocationForm,
    ProjectStartForm,
    ProjectBlockerForm,
    ProjectCompletionForm,
    ProjectArchiveForm,
    RecurringEngagementForm,
    QuoteSendForm,
    QuoteVersionForm,
    RequirementForm,
    ReplyForm,
    SearchCheckForm,
    SearchPackForm,
    ServiceForm,
    StageChangeForm,
    DISCOVERY_QUESTIONNAIRE_SECTIONS,
    TailoredQuestionnaireForm,
    TemplateForm,
    TrainingEngagementForm,
    TrainingSessionScheduleForm,
    TrainingSessionCompletionForm,
    TrainingSessionCancelForm,
    TrainingSessionRescheduleForm,
    TrainingSessionBillingForm,
    TrainingSessionReconciliationForm,
    DocumentLifecycleEventForm,
    WorkLogForm,
)
from .imports import preview_csv
from .discovery_adapters.local import parse_csv_upload, parse_json_upload
from .quick_capture import parse_pasted_opportunity
from .pdf_documents import build_document_snapshot, document_snapshot_hash, finalize_document, get_document_source, get_source_model
from .analytics import build_business_insights
from .models import (
    AcceptanceRecord,
    AgencyInteraction,
    AgencyOutreachDraft,
    AgencyPartnership,
    AcquisitionRankingConfig,
    Activity,
    Agreement,
    CapabilityClaim,
    Company,
    Contact,
    CommercialQuote,
    CreditNote,
    ChangeApplication,
    ChangeRequest,
    DiscoveryBrief,
    DiscoveryCall,
    DiscoveryItem,
    FinalizedDocument,
    DiscoveryRun,
    DiscoverySourceConfig,
    Expense,
    FollowUpTask,
    Invoice,
    Milestone,
    Opportunity,
    OutreachDraft,
    OutreachTemplate,
    OwnerProfile,
    Payment,
    PaymentAllocation,
    PaymentReversal,
    Project,
    QuoteVersion,
    RecurringEngagement,
    RecurringInvoiceDraft,
    ReferenceDocument,
    SearchPack,
    Service,
    ServiceVersion,
    TrainingEngagement,
    TrainingSession,
    DocumentLifecycleEvent,
)
from .services import (
    ConcurrentDraftConflict,
    buying_signal,
    create_capture,
    find_duplicate,
    mark_draft_sent,
    match_services,
    mark_quote_version_sent,
    record_reply,
    record_search_check,
    allocate_payment,
    create_agreement,
    create_invoice,
    create_project_for_agreement,
    create_quote_version,
    complete_project,
    archive_project,
    create_change_request,
    mark_change_request_sent,
    apply_approved_change,
    record_change_request_decision,
    issue_credit_note,
    finalize_credit_note_issue,
    issue_invoice,
    render_outreach,
    record_milestone_acceptance,
    record_payment,
    record_payment_reversal,
    search_url,
    save_discovery_brief,
    start_project,
    set_project_blocker,
    save_recurring_engagement,
    generate_recurring_invoice_drafts,
    schedule_training_session,
    complete_training_session,
    cancel_training_session,
    reschedule_training_session,
    add_completed_training_sessions_to_invoice,
    reconcile_training_session_billing,
    transition_opportunity,
    void_invoice,
    record_discovery_run,
    run_source_discovery,
    
    set_discovery_status,
    merge_discovery_items,
    promote_discovery_item,
    similar_discovery_items,
    get_acquisition_ranking_config,
    rank_discovery_item,
)
from .agency_services import (
    mark_agency_draft_sent,
    promote_agency_requirement,
    record_agency_interaction,
    save_agency_partnership,
)
from .document_lifecycle import has_exact_sent_acceptance, record_document_lifecycle_event


def _local_midnight(date_value):
    if not date_value:
        return None
    return timezone.make_aware(datetime.combine(date_value, time.min), timezone.get_current_timezone())


def _errors(exc):
    return getattr(exc, "messages", [str(exc)])


def _show_form_errors(request, form, fallback):
    found = False
    for field_name, errors in form.errors.items():
        label = form.fields[field_name].label if field_name in form.fields else "Form"
        for error in errors:
            messages.error(request, f"{label}: {error}")
            found = True
    if not found:
        messages.error(request, fallback)


def _safe_csv_cell(value):
    text = "" if value is None else str(value)
    if re.match(r"^[\ufeff\t\r\n ]*[=+\-@]", text):
        return "'" + text
    return text


@login_required
def today(request):
    today_date = timezone.localdate()
    next_week = today_date + timedelta(days=7)
    now = timezone.now()
    inbox = Opportunity.objects.filter(stage=Opportunity.Stage.INBOX, archived=False).select_related("company").prefetch_related("evidence")[:8]
    open_tasks = FollowUpTask.objects.filter(status=FollowUpTask.Status.OPEN, due_date__lte=today_date).select_related("opportunity", "opportunity__company")[:8]
    waiting = Opportunity.objects.filter(stage=Opportunity.Stage.CONTACTED, archived=False).select_related("company").order_by("updated_at")[:8]
    month_start = today_date.replace(day=1)
    new_qualified = Activity.objects.filter(
        kind=Activity.Kind.STAGE,
        summary__icontains="to Qualified",
        occurred_at__date__gte=month_start,
    ).values("opportunity_id").distinct().count()
    replies = Activity.objects.filter(kind=Activity.Kind.REPLY, occurred_at__date__gte=month_start).values("opportunity_id").distinct().count()
    agreed_month = list(Agreement.objects.filter(created_at__date__gte=month_start).values("currency").annotate(total=Sum("scope_amount")).order_by("currency"))
    cash_month = {}
    for payment in Payment.objects.filter(received_on__gte=month_start, received_on__lte=today_date):
        cash_month[payment.currency] = cash_month.get(payment.currency, Decimal("0.00")) + payment.amount
    for reversal in PaymentReversal.objects.filter(reversed_on__gte=month_start, reversed_on__lte=today_date):
        currency = reversal.allocation.payment.currency
        cash_month[currency] = cash_month.get(currency, Decimal("0.00")) - reversal.amount
    payment_risks = [invoice for invoice in Invoice.objects.filter(status=Invoice.Status.ISSUED, due_date__lt=today_date).select_related("project").order_by("due_date") if invoice.balance_due > 0][:8]
    agency_followups = AgencyPartnership.objects.filter(follow_up_at__lte=today_date).exclude(status__in=[AgencyPartnership.Status.PARTNERED, AgencyPartnership.Status.DECLINED]).select_related("company").order_by("follow_up_at", "company__name")[:8]
    agency_research_queue = AgencyPartnership.objects.filter(
        status__in=[AgencyPartnership.Status.PROSPECT, AgencyPartnership.Status.RESEARCHING, AgencyPartnership.Status.CONTACT_READY],
    ).exclude(follow_up_at__lte=today_date).select_related("company").order_by("updated_at", "company__name")[:8]
    qualified_ready = Opportunity.objects.filter(
        stage__in=[Opportunity.Stage.QUALIFIED, Opportunity.Stage.CONTACT_READY], archived=False,
    ).select_related("company").order_by("-updated_at")[:8]
    outreach_review = OutreachDraft.objects.filter(
        status=OutreachDraft.Status.DRAFT, opportunity__archived=False,
    ).select_related("opportunity", "opportunity__company").order_by("-updated_at")[:8]
    reply_actions = Opportunity.objects.filter(
        stage=Opportunity.Stage.REPLIED, archived=False,
    ).select_related("company").order_by("-updated_at")[:8]
    agency_reply_actions = AgencyPartnership.objects.filter(
        status=AgencyPartnership.Status.REPLIED,
    ).select_related("company").order_by("-updated_at")[:8]
    proposal_decisions = QuoteVersion.objects.filter(
        status=QuoteVersion.Status.SENT,
        quote__status=CommercialQuote.Status.OPEN,
        quote__opportunity__archived=False,
    ).select_related("quote__opportunity", "quote__opportunity__company").order_by("-sent_at", "-updated_at")[:8]
    blocked_projects = Project.objects.filter(
        status=Project.Status.BLOCKED,
    ).select_related("agreement__quote_version__quote__opportunity").order_by("due_date", "-updated_at")[:8]
    milestone_deadlines = Milestone.objects.filter(
        due_date__isnull=False,
        due_date__lte=next_week,
        status__in=[Milestone.Status.PLANNED, Milestone.Status.ACTIVE, Milestone.Status.BLOCKED, Milestone.Status.SUBMITTED],
    ).select_related("project__agreement__quote_version__quote__opportunity").order_by("due_date", "position")[:8]
    upcoming_invoice_candidates = Invoice.objects.filter(
        status=Invoice.Status.ISSUED, due_date__gte=today_date, due_date__lte=next_week,
    ).select_related("project").order_by("due_date", "invoice_number")[:20]
    upcoming_invoices = [invoice for invoice in upcoming_invoice_candidates if invoice.balance_due > 0][:8]
    retainer_reviews = RecurringEngagement.objects.filter(
        active=True, renewal_date__isnull=False, renewal_date__lte=next_week,
    ).select_related("agreement__project", "agreement__quote_version__quote__opportunity").order_by("renewal_date")[:8]
    recurring_draft_reviews = RecurringInvoiceDraft.objects.filter(
        invoice__status=Invoice.Status.DRAFT,
    ).select_related("invoice__project", "recurring_engagement__agreement__quote_version__quote__opportunity").order_by("scheduled_for")[:8]
    upcoming_calls = DiscoveryCall.objects.filter(
        status=DiscoveryCall.Status.SCHEDULED,
        scheduled_at__gte=now,
        scheduled_at__lte=now + timedelta(days=7),
    ).select_related("opportunity", "opportunity__company").order_by("scheduled_at")[:8]
    ranking_config = get_acquisition_ranking_config()
    daily_candidates = DiscoveryItem.objects.filter(collected_at__date=today_date).count()
    daily_manual_outreach = (
        OutreachDraft.objects.filter(status=OutreachDraft.Status.SENT, sent_at__date=today_date).count()
        + AgencyInteraction.objects.filter(kind=AgencyInteraction.Kind.CONTACT_SENT, occurred_at__date=today_date).count()
    )
    daily_qualification = Activity.objects.filter(
        kind=Activity.Kind.STAGE,
        occurred_at__date=today_date,
        summary__endswith="to Qualified",
    ).count() + Activity.objects.filter(
        kind=Activity.Kind.CAPTURED,
        occurred_at__date=today_date,
        summary="Owner promoted from discovery inbox",
        details__contains="initial stage: Qualified.",
    ).count()
    queue_candidates = list(DiscoveryItem.objects.filter(review_status__in=[DiscoveryItem.ReviewStatus.NEW, DiscoveryItem.ReviewStatus.INVESTIGATE]).select_related("source").order_by("-collected_at")[:200])
    for candidate in queue_candidates:
        candidate.ranking = rank_discovery_item(candidate, config=ranking_config)
    discovery_queue = sorted(
        queue_candidates,
        key=lambda candidate: (candidate.ranking["meets_threshold"], candidate.ranking["score"] if candidate.ranking["score"] is not None else -1, candidate.collected_at),
        reverse=True,
    )[:8]
    return render(request, "workspace/today.html", {
        "inbox": inbox,
        "open_tasks": open_tasks,
        "waiting": waiting,
        "waiting_count": Opportunity.objects.filter(stage=Opportunity.Stage.CONTACTED, archived=False).count(),
        "new_qualified": new_qualified,
        "reply_count": replies,
        "month_start": month_start,
        "inbox_count": Opportunity.objects.filter(stage=Opportunity.Stage.INBOX, archived=False).count(),
        "qualified_count": Opportunity.objects.filter(stage=Opportunity.Stage.QUALIFIED, archived=False).count(),
        "agreed_month": agreed_month,
        "cash_month": [{"currency": currency, "total": cash_month[currency]} for currency in sorted(cash_month)],
        "payment_risks": payment_risks,
        "discovery_queue": discovery_queue,
        "discovery_unreviewed_count": DiscoveryItem.objects.filter(review_status=DiscoveryItem.ReviewStatus.NEW).count(),
        "agency_followups": agency_followups,
        "agency_research_queue": agency_research_queue,
        "qualified_ready": qualified_ready,
        "outreach_review": outreach_review,
        "reply_actions": reply_actions,
        "agency_reply_actions": agency_reply_actions,
        "reply_action_count": reply_actions.count() + agency_reply_actions.count(),
        "proposal_decisions": proposal_decisions,
        "blocked_projects": blocked_projects,
        "milestone_deadlines": milestone_deadlines,
        "upcoming_invoices": upcoming_invoices,
        "retainer_reviews": retainer_reviews,
        "recurring_draft_reviews": recurring_draft_reviews,
        "upcoming_calls": upcoming_calls,
        "agency_research_count": AgencyPartnership.objects.filter(status__in=[AgencyPartnership.Status.PROSPECT, AgencyPartnership.Status.RESEARCHING, AgencyPartnership.Status.CONTACT_READY]).count(),
        "daily_progress": [
            {"label": "New discovery records", "actual": daily_candidates, "target": ranking_config.daily_candidate_target},
            {"label": "Owner-reviewed manual outreach", "actual": daily_manual_outreach, "target": ranking_config.daily_manual_outreach_target},
            {"label": "Opportunities qualified", "actual": daily_qualification, "target": ranking_config.daily_qualification_target},
        ],
    })


@login_required
def discover(request):
    packs = SearchPack.objects.filter(active=True).prefetch_related("services")
    sources = DiscoverySourceConfig.objects.all()
    discovery_items = DiscoveryItem.objects.exclude(review_status__in=[DiscoveryItem.ReviewStatus.ARCHIVED, DiscoveryItem.ReviewStatus.REJECTED, DiscoveryItem.ReviewStatus.PROMOTED]).select_related("source").order_by("-collected_at")[:12]
    return render(request, "workspace/discover.html", {
        "packs": [{"pack": pack, "url": search_url(pack)} for pack in packs],
        "source_counts": {
            "manual": packs.count(),
            "adapter": sources.filter(enabled=True, category__in=[DiscoverySourceConfig.Category.PUBLIC_API, DiscoverySourceConfig.Category.RSS_ATOM]).count(),
            "disabled": sources.filter(enabled=False).count() + SearchPack.objects.filter(active=False).count(),
        },
        "inbox_count": Opportunity.objects.filter(stage=Opportunity.Stage.INBOX, archived=False).count(),
        "recent": Opportunity.objects.filter(stage=Opportunity.Stage.INBOX, archived=False).select_related("company").order_by("-created_at")[:10],
        "discovery_count": DiscoveryItem.objects.exclude(review_status__in=[DiscoveryItem.ReviewStatus.ARCHIVED, DiscoveryItem.ReviewStatus.REJECTED, DiscoveryItem.ReviewStatus.PROMOTED]).count(),
        "discovery_items": discovery_items,
        "source_configs": sources,
    })


@login_required
def discovery_sources(request, source_pk=None):
    is_new_source = request.GET.get("new") == "1" and source_pk is None
    if source_pk is not None:
        source = get_object_or_404(DiscoverySourceConfig, pk=source_pk, category=DiscoverySourceConfig.Category.RSS_ATOM)
    elif is_new_source:
        source = None
    else:
        source, _created = DiscoverySourceConfig.objects.get_or_create(
            adapter_key="owner_rss",
            defaults={
                "name": "Owner-authorized RSS / Atom feed (not configured)",
                "category": DiscoverySourceConfig.Category.RSS_ATOM,
                "acquisition_method": "Owner-authorized, read-only HTTPS RSS / Atom polling",
                "permission_status": DiscoverySourceConfig.PermissionStatus.REVIEW_REQUIRED,
                "enabled": False,
            },
        )
    if request.method == "POST":
        form = DiscoveryRSSConfigForm(request.POST, instance=source)
        if form.is_valid():
            try:
                saved_source = form.save()
            except ValidationError as exc:
                for error in _errors(exc):
                    form.add_error(None, error)
            except IntegrityError:
                form.add_error("source_key", "That source key was saved by another operation. Choose a different key.")
            else:
                messages.success(request, "Feed configuration saved. Owner permission is recorded as your attestation; ASCEND does not independently determine terms or legal permission.")
                return redirect("discovery_source_config", source_pk=saved_source.pk)
        _show_form_errors(request, form, "Review the source configuration.")
    else:
        form = DiscoveryRSSConfigForm(instance=source)
    source_rows = []
    for configured_source in DiscoverySourceConfig.objects.all():
        quality = configured_source.items.aggregate(
            total=Count("pk"),
            unclassified=Count("pk", filter=Q(engagement_type=DiscoveryItem.EngagementType.UNKNOWN)),
            freelance=Count("pk", filter=Q(engagement_type=DiscoveryItem.EngagementType.FREELANCE)),
            employment=Count("pk", filter=Q(engagement_type=DiscoveryItem.EngagementType.EMPLOYMENT)),
            self_promotion=Count("pk", filter=Q(engagement_type=DiscoveryItem.EngagementType.SELF_PROMOTION)),
        )
        configured_source.latest_run = configured_source.runs.first()
        configured_source.quality = quality
        source_rows.append(configured_source)
    return render(request, "workspace/discovery_sources.html", {
        "sources": source_rows,
        "rss_source": source,
        "is_new_source": is_new_source,
        "form": form,
        "recent_runs": DiscoveryRun.objects.select_related("source").order_by("-started_at", "-pk")[:30],
    })


@login_required
def discovery_ranking(request):
    config = get_acquisition_ranking_config()
    if request.method == "POST":
        form = DiscoveryRankingConfigForm(request.POST, instance=config)
        if form.is_valid():
            form.save()
            messages.success(request, "Acquisition ranking preferences saved. Scores are explainable review priorities, not win probabilities; items are never automatically qualified.")
            return redirect("discovery_ranking")
        _show_form_errors(request, form, "Review the ranking preferences.")
    else:
        form = DiscoveryRankingConfigForm(instance=config)
    return render(request, "workspace/discovery_ranking.html", {"form": form, "config": config})


@login_required
def agency_list(request):
    agencies = AgencyPartnership.objects.select_related("company", "contact", "promoted_opportunity").order_by("follow_up_at", "company__name")
    today_date = timezone.localdate()
    return render(request, "workspace/agencies.html", {
        "agencies": agencies,
        "today": today_date,
        "due_count": agencies.filter(follow_up_at__lte=today_date).exclude(status__in=[AgencyPartnership.Status.PARTNERED, AgencyPartnership.Status.DECLINED]).count(),
        "confirmed_count": agencies.filter(demand_status=AgencyPartnership.DemandStatus.CONFIRMED).count(),
    })


@login_required
def agency_edit(request, agency_pk=None):
    instance = get_object_or_404(AgencyPartnership.objects.select_related("company", "contact"), pk=agency_pk) if agency_pk else AgencyPartnership()
    if request.method == "POST":
        form = AgencyPartnershipForm(request.POST, instance=instance)
        if form.is_valid():
            try:
                partnership = save_agency_partnership(form, instance=instance if instance.pk else None)
            except ValidationError as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                messages.success(request, "Agency partnership profile saved. Prospective interest remains separate from confirmed subcontracting demand.")
                return redirect("agency_detail", agency_pk=partnership.pk)
        _show_form_errors(request, form, "Review the agency profile details.")
    else:
        form = AgencyPartnershipForm(instance=instance)
    return render(request, "workspace/agency_edit.html", {"form": form, "agency": instance if instance.pk else None})


@login_required
def agency_detail(request, agency_pk):
    agency = get_object_or_404(
        AgencyPartnership.objects.select_related("company", "contact", "promoted_opportunity").prefetch_related("suggested_services", "portfolio_claims", "interactions", "outreach_drafts__claims"),
        pk=agency_pk,
    )
    initial_type = AgencyPartnership.DraftType.REQUIREMENT if agency.demand_status == AgencyPartnership.DemandStatus.CONFIRMED else AgencyPartnership.DraftType.PARTNERSHIP
    return render(request, "workspace/agency_detail.html", {
        "agency": agency,
        "interaction_form": AgencyInteractionForm(),
        "promotion_form": AgencyRequirementPromotionForm(),
        "draft_type": initial_type,
    })


@login_required
@require_POST
def agency_interaction_add(request, agency_pk):
    agency = get_object_or_404(AgencyPartnership, pk=agency_pk)
    form = AgencyInteractionForm(request.POST)
    if form.is_valid():
        values = form.cleaned_data
        try:
            record_agency_interaction(agency, **values)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Actual agency interaction recorded in local history.")
    else:
        _show_form_errors(request, form, "Review the interaction details.")
    return redirect("agency_detail", agency_pk=agency.pk)


@login_required
def agency_draft_new(request, agency_pk, draft_pk=None):
    agency = get_object_or_404(AgencyPartnership.objects.select_related("company", "contact"), pk=agency_pk)
    draft = get_object_or_404(AgencyOutreachDraft, pk=draft_pk, partnership=agency) if draft_pk else AgencyOutreachDraft()
    if draft.pk and draft.status == AgencyOutreachDraft.Status.SENT:
        messages.error(request, "A manually sent agency draft is immutable; preserve it in the interaction history.")
        return redirect("agency_detail", agency_pk=agency.pk)
    suggested_type = request.GET.get("type")
    if suggested_type not in AgencyPartnership.DraftType.values:
        suggested_type = AgencyPartnership.DraftType.REQUIREMENT if agency.demand_status == AgencyPartnership.DemandStatus.CONFIRMED else AgencyPartnership.DraftType.PARTNERSHIP
    initial = {"draft_type": suggested_type}
    if request.method == "POST":
        form = AgencyOutreachDraftForm(request.POST, partnership=agency, instance=draft)
        if form.is_valid():
            saved_draft = form.save()
            messages.success(request, "Owner-reviewed agency draft saved locally. ASCEND has not sent it.")
            return redirect("agency_detail", agency_pk=agency.pk)
        _show_form_errors(request, form, "Review the draft and selected claims.")
    else:
        form = AgencyOutreachDraftForm(partnership=agency, instance=draft, initial=initial if not draft.pk else None)
    return render(request, "workspace/agency_draft_edit.html", {"agency": agency, "form": form})


@login_required
@require_POST
def agency_draft_sent(request, draft_pk):
    draft = get_object_or_404(AgencyOutreachDraft.objects.select_related("partnership"), pk=draft_pk)
    form = AgencyDraftSendForm(request.POST)
    if form.is_valid():
        try:
            mark_agency_draft_sent(draft, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Manual send confirmation recorded; no message was sent by ASCEND.")
    else:
        _show_form_errors(request, form, "Confirm the actual manual send.")
    return redirect("agency_detail", agency_pk=draft.partnership_id)


@login_required
@require_POST
def agency_requirement_promote(request, agency_pk):
    agency = get_object_or_404(AgencyPartnership, pk=agency_pk)
    form = AgencyRequirementPromotionForm(request.POST)
    if form.is_valid():
        try:
            opportunity = promote_agency_requirement(agency, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Owner-confirmed agency requirement promoted with its source evidence.")
            return redirect("opportunity_detail", pk=opportunity.pk)
    else:
        _show_form_errors(request, form, "Review and confirm the requirement promotion.")
    return redirect("agency_detail", agency_pk=agency.pk)


@login_required
@require_POST
def discovery_source_run(request, source_pk):
    source = get_object_or_404(DiscoverySourceConfig, pk=source_pk)
    run = run_source_discovery(source, run_mode="manual")
    if run.status in {DiscoveryRun.Status.SUCCEEDED, DiscoveryRun.Status.PARTIAL}:
        messages.success(request, f"Discovery run {run.get_status_display().lower()}: {run.items_added} new inbox item(s); {run.duplicates_skipped} duplicate(s) skipped.")
    elif run.status == DiscoveryRun.Status.NOT_MODIFIED:
        messages.success(request, "Discovery source reports no changes since the last successful run.")
    elif run.status == DiscoveryRun.Status.SKIPPED:
        messages.warning(request, run.error_summary or "Discovery run skipped by source policy or polling schedule.")
    else:
        messages.error(request, run.error_summary or "Discovery source failed. Existing records were not changed.")
    return redirect("discovery_sources")


def _discovery_source(adapter_key):
    source = DiscoverySourceConfig.objects.filter(adapter_key=adapter_key).first()
    if source:
        return source
    from django.core.management import call_command
    call_command("seed_discovery_sources", verbosity=0)
    return get_object_or_404(DiscoverySourceConfig, adapter_key=adapter_key)


def _preview_discovery_duplicates(rows, source):
    seen = {}
    for row in rows:
        if row["status"] != "ready":
            continue
        data = row["data"]
        existing = None
        if data.get("source_record_id"):
            existing = DiscoveryItem.objects.filter(source=source, source_record_id=data["source_record_id"]).first()
        if not existing and data.get("normalized_url"):
            existing = DiscoveryItem.objects.filter(source=source, normalized_url=data["normalized_url"]).first()
        if not existing and not data.get("normalized_url"):
            existing = DiscoveryItem.objects.filter(source=source, content_fingerprint=data["content_fingerprint"]).first()
        if existing:
            row["status"] = "duplicate"
            row["duplicate_id"] = existing.pk
            row["duplicate_title"] = existing.title
            continue
        cross_source_match = None
        if data.get("normalized_url"):
            cross_source_match = DiscoveryItem.objects.exclude(source=source).filter(normalized_url=data["normalized_url"]).order_by("collected_at", "pk").first()
        elif data.get("content_fingerprint"):
            cross_source_match = DiscoveryItem.objects.exclude(source=source).filter(content_fingerprint=data["content_fingerprint"]).order_by("collected_at", "pk").first()
        if cross_source_match:
            row["status"] = "possible_duplicate"
            row["duplicate_id"] = cross_source_match.pk
            row["duplicate_title"] = cross_source_match.title
        key = data.get("source_record_id") or data.get("normalized_url") or data["content_fingerprint"]
        if key in seen:
            row["status"] = "duplicate"
            row["duplicate_row"] = seen[key]
        else:
            seen[key] = row["row_number"]
    return rows


@login_required
def discovery_inbox(request):
    items = DiscoveryItem.objects.select_related("source", "duplicate_of", "matching_opportunity", "promoted_opportunity")
    status = request.GET.get("status", "")
    engagement_type = request.GET.get("type", "")
    source_id = request.GET.get("source", "")
    query = request.GET.get("q", "").strip()
    if status in DiscoveryItem.ReviewStatus.values:
        items = items.filter(review_status=status)
    if engagement_type in DiscoveryItem.EngagementType.values:
        items = items.filter(engagement_type=engagement_type)
    if source_id.isdigit():
        items = items.filter(source_id=int(source_id))
    if query:
        items = items.filter(Q(title__icontains=query) | Q(original_text__icontains=query) | Q(company_hint__icontains=query))
    counts = {value: DiscoveryItem.objects.filter(review_status=value).count() for value, _label in DiscoveryItem.ReviewStatus.choices}
    page = Paginator(items.order_by("-collected_at", "-pk"), 50).get_page(request.GET.get("page"))
    ranking_config = get_acquisition_ranking_config()
    for item in page.object_list:
        item.ranking = rank_discovery_item(item, config=ranking_config)
    return render(request, "workspace/discovery_inbox.html", {
        "page": page,
        "items": page.object_list,
        "counts": counts,
        "status_choices": DiscoveryItem.ReviewStatus.choices,
        "engagement_choices": DiscoveryItem.EngagementType.choices,
        "sources": DiscoverySourceConfig.objects.all(),
        "selected_status": status,
        "selected_type": engagement_type,
        "selected_source": source_id,
        "query": query,
        "ranking_config": ranking_config,
    })


@login_required
def discovery_import(request):
    if request.method == "POST":
        form = DiscoveryImportForm(request.POST, request.FILES)
        if form.is_valid():
            upload = form.cleaned_data["file"]
            extension = upload.name.lower().rsplit(".", 1)[-1]
            adapter_key = {"csv": "local_csv", "json": "local_json", "eml": "owner_email_file"}[extension]
            source = _discovery_source(adapter_key)
            try:
                if extension == "csv":
                    rows = parse_csv_upload(upload)
                elif extension == "json":
                    rows = parse_json_upload(upload)
                else:
                    from .discovery_adapters.local import parse_eml_upload
                    rows = parse_eml_upload(upload)
            except ValidationError as exc:
                for error in _errors(exc):
                    form.add_error("file", error)
            else:
                rows = _preview_discovery_duplicates(rows, source)
                for row in rows:
                    serialized = {}
                    for key, value in row["data"].items():
                        if isinstance(value, Decimal):
                            value = str(value)
                        elif hasattr(value, "isoformat"):
                            value = value.isoformat()
                        serialized[key] = value
                    row["data"] = serialized
                counts = {
                    "total": len(rows),
                    "ready": sum(row["status"] in {"ready", "possible_duplicate"} for row in rows),
                    "duplicates": sum(row["status"] == "duplicate" for row in rows),
                    "possible_duplicates": sum(row["status"] == "possible_duplicate" for row in rows),
                    "errors": sum(row["status"] == "error" for row in rows),
                }
                token = timezone.now().strftime("%Y%m%d%H%M%S%f")
                request.session["ascend_discovery_preview"] = {
                    "token": token, "filename": upload.name, "adapter_key": source.adapter_key,
                    "rows": rows, "counts": counts,
                }
                request.session.modified = True
                return render(request, "workspace/discovery_import_preview.html", request.session["ascend_discovery_preview"])
    else:
        form = DiscoveryImportForm()
    return render(request, "workspace/discovery_import.html", {"form": form})


@login_required
def discovery_manual_capture(request):
    source = _discovery_source("manual_capture")
    if request.method == "POST":
        form = DiscoveryManualCaptureForm(request.POST)
        if form.is_valid():
            try:
                run = record_discovery_run(source, items=[form.candidate()], run_mode="manual")
            except (IntegrityError, ValidationError) as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                if run.items_added:
                    messages.success(request, "Manual candidate saved to the discovery inbox. Review and explicitly promote it before it enters the sales pipeline.")
                else:
                    messages.warning(request, "This manual candidate matched an existing source record and was not duplicated.")
                return redirect("discovery_inbox")
        _show_form_errors(request, form, "Review the source details.")
    else:
        form = DiscoveryManualCaptureForm()
    return render(request, "workspace/discovery_manual_capture.html", {"form": form})


@login_required
def discovery_quick_capture(request):
    """Owner-pasted text is parsed locally, reviewed, then saved to the inbox."""
    paste_form = QuickCapturePasteForm()
    review_form = None
    suggestion_explanation = ""
    stage = "paste"

    if request.method == "POST" and request.POST.get("action") == "analyze":
        paste_form = QuickCapturePasteForm(request.POST)
        if paste_form.is_valid():
            values, suggestion_explanation = parse_pasted_opportunity(paste_form.cleaned_data["pasted_content"])
            review_form = QuickCaptureReviewForm(initial=values)
            stage = "review"
    elif request.method == "POST" and request.POST.get("action") == "save":
        stage = "review"
        review_form = QuickCaptureReviewForm(request.POST)
        suggestion_explanation = parse_pasted_opportunity(request.POST.get("original_text", ""))[1]
        if review_form.is_valid():
            try:
                candidate = review_form.candidate()
                if candidate.get("source_url"):
                    candidate["evidence_references"] = [{"label": "Owner-pasted original source", "url": candidate["source_url"]}]
                run = record_discovery_run(
                    _discovery_source("manual_capture"), items=[candidate], run_mode="manual",
                )
            except (IntegrityError, ValidationError, ValueError) as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                if run.items_added:
                    messages.success(request, "Reviewed capture saved to the discovery inbox. Verify the source and explicitly promote it before pipeline work.")
                else:
                    messages.warning(request, "This capture matched an existing record and was not duplicated.")
                return redirect("discovery_inbox")
    elif request.method == "POST":
        paste_form = QuickCapturePasteForm(request.POST)
        if not paste_form.is_valid():
            stage = "paste"

    return render(request, "workspace/discovery_quick_capture.html", {
        "paste_form": paste_form,
        "review_form": review_form,
        "suggestion_explanation": suggestion_explanation,
        "stage": stage,
    })


@login_required
@require_POST
def discovery_import_confirm(request):
    staged = request.session.get("ascend_discovery_preview")
    if not staged or request.POST.get("token") != staged.get("token"):
        messages.error(request, "The discovery import preview expired. Select the file again to review current duplicates.")
        return redirect("discovery_import")
    source = get_object_or_404(DiscoverySourceConfig, adapter_key=staged["adapter_key"], enabled=True)
    items = []
    for row in staged["rows"]:
        if row["status"] not in {"ready", "possible_duplicate"}:
            continue
        data = dict(row["data"])
        if data.get("published_at"):
            published = datetime.fromisoformat(data["published_at"])
            data["published_at"] = timezone.make_aware(published, timezone.get_current_timezone()) if timezone.is_naive(published) else published
        for key in ("budget_min", "budget_max"):
            data[key] = Decimal(data[key]) if data.get(key) not in (None, "") else None
        items.append(data)
    error_count = staged["counts"]["errors"]
    try:
        run = record_discovery_run(
            source, items=items, row_errors=error_count,
            diagnostics={"filename": staged["filename"], "format": staged["adapter_key"], "confirmed_preview": True},
        )
    except (IntegrityError, ValidationError) as exc:
        for error in _errors(exc):
            messages.error(request, error)
        return redirect("discovery_import")
    request.session.pop("ascend_discovery_preview", None)
    messages.success(request, f"Import complete: {run.items_added} item(s) added to discovery review.")
    if run.duplicates_skipped:
        messages.warning(request, f"{run.duplicates_skipped} repeated item(s) were skipped; cross-source duplicates remain linked for owner review.")
    if run.row_errors:
        messages.warning(request, f"{run.row_errors} invalid row(s) were excluded; see the preview for row details.")
    return redirect("discovery_inbox")


@login_required
def discovery_item_detail(request, discovery_pk):
    item = get_object_or_404(DiscoveryItem.objects.select_related("source", "duplicate_of", "matching_opportunity", "promoted_opportunity", "run"), pk=discovery_pk)
    ranking_config = get_acquisition_ranking_config()
    return render(request, "workspace/discovery_item_detail.html", {
        "item": item,
        "review_form": DiscoveryItemReviewForm(instance=item),
        "status_form": DiscoveryStatusForm(),
        "promotion_form": DiscoveryPromotionForm(),
        "merge_form": DiscoveryMergeForm(item=item),
        "similar_items": similar_discovery_items(item),
        "service_matches": match_services(item.original_text, limit=6),
        "ranking": rank_discovery_item(item, config=ranking_config),
        "ranking_config": ranking_config,
    })


@login_required
@require_POST
def discovery_item_update(request, discovery_pk):
    item = get_object_or_404(DiscoveryItem, pk=discovery_pk)
    if item.review_status in {DiscoveryItem.ReviewStatus.PROMOTED, DiscoveryItem.ReviewStatus.DUPLICATE, DiscoveryItem.ReviewStatus.ARCHIVED}:
        messages.error(request, "This item is locked in its current review state.")
        return redirect("discovery_item_detail", discovery_pk=item.pk)
    form = DiscoveryItemReviewForm(request.POST, instance=item)
    if form.is_valid():
        form.save()
        messages.success(request, "Owner review notes and explicit source facts saved.")
    else:
        _show_form_errors(request, form, "Review the item details.")
    return redirect("discovery_item_detail", discovery_pk=item.pk)


@login_required
@require_POST
def discovery_item_status(request, discovery_pk):
    item = get_object_or_404(DiscoveryItem, pk=discovery_pk)
    form = DiscoveryStatusForm(request.POST)
    if form.is_valid():
        try:
            set_discovery_status(
                item,
                status=form.cleaned_data["review_status"],
                rejection_reason=form.cleaned_data["rejection_reason"],
                confirmed=form.cleaned_data["confirmed"],
            )
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, f"Discovery item marked {dict(DiscoveryItem.ReviewStatus.choices)[form.cleaned_data['review_status']].lower()}.")
    else:
        _show_form_errors(request, form, "Review and confirm the selected action.")
    return redirect("discovery_item_detail", discovery_pk=item.pk)


@login_required
@require_POST
def discovery_item_merge(request, discovery_pk):
    item = get_object_or_404(DiscoveryItem, pk=discovery_pk)
    form = DiscoveryMergeForm(request.POST, item=item)
    if form.is_valid():
        try:
            merge_discovery_items(item, form.cleaned_data["duplicate_of"], confirmed=form.cleaned_data["confirmed"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Duplicate relationship recorded. Both source records and their provenance remain available.")
    else:
        _show_form_errors(request, form, "Choose a primary record and confirm the duplicate relationship.")
    return redirect("discovery_item_detail", discovery_pk=item.pk)


@login_required
@require_POST
def discovery_item_promote(request, discovery_pk):
    item = get_object_or_404(DiscoveryItem, pk=discovery_pk)
    form = DiscoveryPromotionForm(request.POST)
    if form.is_valid():
        try:
            opportunity = promote_discovery_item(item, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            item.refresh_from_db()
            if item.review_status == DiscoveryItem.ReviewStatus.DUPLICATE:
                messages.warning(request, f"This discovery item is linked to existing pipeline opportunity: {opportunity.title}. No new opportunity was created.")
                return redirect("discovery_item_detail", discovery_pk=item.pk)
            messages.success(request, "Owner-reviewed item promoted. No contact was sent.")
            return redirect("opportunity_detail", pk=opportunity.pk)
    else:
        _show_form_errors(request, form, "Review the source and confirm promotion.")
    return redirect("discovery_item_detail", discovery_pk=item.pk)


@login_required
def capture(request):
    if request.method == "POST":
        form = CaptureForm(request.POST)
        if form.is_valid():
            values = form.cleaned_data
            payload = dict(values)
            payload["published_at"] = _local_midnight(values.get("published_date"))
            try:
                opportunity, created = create_capture(payload)
            except (ValidationError, IntegrityError) as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                if created:
                    messages.success(request, "Capture saved with its source evidence. Review the service matches before qualifying it.")
                else:
                    messages.warning(request, f"This source may already be captured: {opportunity.title}. No new record was created.")
                return redirect("opportunity_detail", pk=opportunity.pk)
    else:
        form = CaptureForm(initial={"kind": Opportunity.Kind.UNCLASSIFIED, "currency": "INR"})
    return render(request, "workspace/capture.html", {"form": form})


@login_required
def csv_import(request):
    if request.method == "POST":
        form = CsvUploadForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                summary = preview_csv(form.cleaned_data["file"])
            except ValidationError as exc:
                for error in _errors(exc):
                    form.add_error("file", error)
            else:
                rows = summary["rows"]
                session_rows = []
                for row in rows:
                    data = dict(row["data"])
                    for key, value in list(data.items()):
                        if isinstance(value, Decimal):
                            data[key] = str(value)
                    session_rows.append({**row, "data": data})
                token = timezone.now().strftime("%Y%m%d%H%M%S%f")
                request.session["ascend_csv_preview"] = {
                    "token": token,
                    "filename": summary["filename"],
                    "rows": session_rows,
                    "counts": {key: summary[key] for key in ("total", "valid", "duplicates", "errors")},
                }
                request.session.modified = True
                return render(request, "workspace/csv_preview.html", request.session["ascend_csv_preview"])
    else:
        form = CsvUploadForm()
    return render(request, "workspace/csv_upload.html", {"form": form})


def _import_types(data):
    clean = dict(data)
    if clean.get("published_at"):
        clean["published_at"] = timezone.make_aware(datetime.fromisoformat(clean["published_at"]), timezone.get_current_timezone())
    if clean.get("deadline"):
        clean["deadline"] = datetime.fromisoformat(clean["deadline"]).date()
    for key in ("budget_min", "budget_max"):
        if clean.get(key) not in (None, ""):
            clean[key] = Decimal(clean[key])
        else:
            clean[key] = None
    return clean


@login_required
@require_POST
def csv_confirm(request):
    staged = request.session.get("ascend_csv_preview")
    if not staged or request.POST.get("token") != staged.get("token"):
        messages.error(request, "The import preview expired. Upload the CSV again to review current duplicates.")
        return redirect("csv_import")
    created, duplicates, failed = 0, 0, []
    with transaction.atomic():
        for row in staged["rows"]:
            if row["status"] != "valid":
                continue
            data = _import_types(row["data"])
            duplicate = find_duplicate(data.get("source_url", ""), data["title"], data.get("source_text", "") or data.get("requirement_summary", ""))
            if duplicate:
                duplicates += 1
                continue
            try:
                _, was_created = create_capture(data)
            except (ValidationError, IntegrityError) as exc:
                failed.append(f"Row {row['row_number']}: {'; '.join(_errors(exc))}")
            else:
                created += int(was_created)
                duplicates += int(not was_created)
    del request.session["ascend_csv_preview"]
    if created:
        messages.success(request, f"Imported {created} reviewed row(s).")
    if duplicates:
        messages.warning(request, f"Skipped {duplicates} duplicate row(s); existing provenance was preserved.")
    for error in failed[:5]:
        messages.error(request, error)
    return redirect("discover")


@login_required
def search_pack_edit(request, pk=None):
    pack = get_object_or_404(SearchPack, pk=pk) if pk else None
    if request.method == "POST":
        form = SearchPackForm(request.POST, instance=pack)
        if form.is_valid():
            saved = form.save()
            messages.success(request, "Manual search pack saved.")
            return redirect("discover")
    else:
        form = SearchPackForm(instance=pack)
    return render(request, "workspace/search_pack_form.html", {"form": form, "pack": pack})


@login_required
@require_POST
def search_pack_check(request, pk):
    pack = get_object_or_404(SearchPack, pk=pk)
    form = SearchCheckForm(request.POST)
    if form.is_valid():
        record_search_check(pack, form.cleaned_data["note"])
        messages.success(request, "Manual source check recorded. This logs your review only; ASCEND did not read the results.")
    return redirect("discover")


@login_required
def pipeline(request):
    base = Opportunity.objects.filter(archived=False).select_related("company", "contact").prefetch_related("evidence")
    opportunities = base
    stage_filter = request.GET.get("stage", "")
    search = request.GET.get("q", "").strip()
    if stage_filter in dict(Opportunity.Stage.choices):
        opportunities = opportunities.filter(stage=stage_filter)
    if search:
        opportunities = opportunities.filter(Q(title__icontains=search) | Q(requirement_summary__icontains=search) | Q(company__name__icontains=search))
    counts = {item["stage"]: item["total"] for item in Opportunity.objects.filter(archived=False).values("stage").annotate(total=Count("pk"))}
    total = opportunities.count()
    page_obj = Paginator(opportunities.order_by("stage", "-updated_at"), 50).get_page(request.GET.get("page"))
    rows = list(page_obj.object_list)
    active_stages = [value for value, _ in Opportunity.Stage.choices if value not in {Opportunity.Stage.WON, Opportunity.Stage.LOST, Opportunity.Stage.PARKED, Opportunity.Stage.DISQUALIFIED}]
    columns = [{"value": value, "label": dict(Opportunity.Stage.choices)[value], "total": counts.get(value, 0), "items": [item for item in rows if item.stage == value]} for value in active_stages]
    return render(request, "workspace/pipeline.html", {
        "opportunities": rows,
        "columns": columns,
        "stages": Opportunity.Stage.choices,
        "stage_filter": stage_filter,
        "search": search,
        "counts": counts,
        "view_mode": request.GET.get("view", "board"),
        "page_obj": page_obj,
        "total_count": total,
    })


@login_required
def clients(request):
    companies = Company.objects.annotate(
        opportunity_count=Count("opportunities", filter=Q(opportunities__archived=False))
    ).prefetch_related("contacts", "opportunities")
    contacts = Contact.objects.select_related("company").order_by("company__name", "name")
    return render(request, "workspace/clients.html", {"companies": companies, "contacts": contacts})


@login_required
def opportunity_detail(request, pk):
    opportunity = get_object_or_404(
        Opportunity.objects.select_related("company", "contact").prefetch_related(
            "evidence", "activities", "drafts__claims", "followups", "discovery_calls"
        ),
        pk=pk,
    )
    evidence_text = " ".join(item.source_text for item in opportunity.evidence.all())
    matches = match_services(f"{opportunity.title} {opportunity.requirement_summary} {evidence_text}")
    try:
        stage_form = StageChangeForm(initial={"stage": opportunity.stage})
    except Exception:
        stage_form = StageChangeForm()
    return render(request, "workspace/opportunity_detail.html", {
        "opportunity": opportunity,
        "matches": matches,
        "qualification": buying_signal(opportunity),
        "stage_form": stage_form,
        "reply_form": ReplyForm(),
        "open_tasks": opportunity.followups.exclude(status=FollowUpTask.Status.STOPPED),
        "drafts": opportunity.drafts.all(),
        "discovery_calls": opportunity.discovery_calls.all(),
        "discovery_call_form": DiscoveryCallForm(),
    })


@login_required
@require_POST
def discovery_call_add(request, pk):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    form = DiscoveryCallForm(request.POST)
    if form.is_valid():
        try:
            with transaction.atomic():
                call = form.save(commit=False)
                call.opportunity = opportunity
                call.save()
        except IntegrityError:
            messages.warning(request, "A call is already scheduled for this opportunity at that time. Review the existing appointment before changing it.")
        else:
            messages.success(request, "Discovery call scheduled. No invitation or message was sent by ASCEND.")
    else:
        _show_form_errors(request, form, "Review the discovery call date and time.")
    return redirect("opportunity_detail", pk=opportunity.pk)


@login_required
@require_POST
def discovery_call_status(request, call_pk):
    call = get_object_or_404(DiscoveryCall.objects.select_related("opportunity"), pk=call_pk)
    form = DiscoveryCallStatusForm(request.POST)
    if not form.is_valid():
        _show_form_errors(request, form, "Choose a valid discovery call status.")
    elif call.status != DiscoveryCall.Status.SCHEDULED:
        messages.warning(request, "This discovery call is no longer scheduled; its status was not changed.")
    else:
        changed = DiscoveryCall.objects.filter(pk=call.pk, status=DiscoveryCall.Status.SCHEDULED).update(
            status=form.cleaned_data["status"],
            outcome_summary=form.cleaned_data["outcome_summary"],
            updated_at=timezone.now(),
        )
        if changed:
            messages.success(request, f"Discovery call marked {form.cleaned_data['status']}.")
        else:
            messages.warning(request, "The call changed in another request; refresh and review its current status.")
    return redirect("opportunity_detail", pk=call.opportunity_id)


@login_required
def opportunity_contact_edit(request, pk):
    opportunity = get_object_or_404(Opportunity.objects.select_related("company", "contact"), pk=pk)
    contact = opportunity.contact
    initial = {"company": opportunity.company} if opportunity.company_id else {}
    if request.method == "POST":
        form = ContactForm(request.POST, instance=contact)
        if form.is_valid():
            saved = form.save()
            opportunity.contact = saved
            opportunity.company = saved.company
            Opportunity.objects.filter(contact=saved).exclude(company=saved.company).update(company=saved.company)
            opportunity.save(update_fields=["contact", "company", "updated_at"])
            messages.success(request, "Contact record saved with its published method and evidence.")
            return redirect("opportunity_detail", pk=pk)
    else:
        form = ContactForm(instance=contact, initial=initial)
    return render(request, "workspace/contact_form.html", {"form": form, "opportunity": opportunity, "contact": contact})


@login_required
@require_POST
def contact_suppress(request, pk):
    contact = get_object_or_404(Contact, pk=pk)
    form = ContactSuppressionForm(request.POST)
    if form.is_valid():
        if contact.is_suppressed:
            messages.info(request, "This contact is already suppressed.")
        else:
            contact.is_suppressed = True
            contact.suppression_reason = form.cleaned_data["reason"].strip()
            contact.save(update_fields=["is_suppressed", "suppression_reason", "updated_at"])
            opportunities = Opportunity.objects.filter(contact=contact)
            FollowUpTask.objects.filter(
                opportunity__in=opportunities,
                status__in=[FollowUpTask.Status.OPEN, FollowUpTask.Status.SNOOZED],
            ).update(status=FollowUpTask.Status.STOPPED, completed_at=timezone.now(), note="Stopped after opt-out")
            Activity.objects.bulk_create([
                Activity(opportunity=item, kind=Activity.Kind.NOTE, summary="Contact suppression recorded", details=contact.suppression_reason)
                for item in opportunities
            ])
            messages.success(request, "Contact suppressed across linked opportunities; open follow-ups stopped and future drafts/sends are blocked.")
    else:
        for error in form.errors.get("reason", []):
            messages.error(request, error)
    opportunity = Opportunity.objects.filter(contact=contact).first()
    return redirect("opportunity_detail", pk=opportunity.pk) if opportunity else redirect("clients")


@login_required
@require_POST
def opportunity_stage(request, pk):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    form = StageChangeForm(request.POST)
    if form.is_valid():
        try:
            opportunity, changed = transition_opportunity(
                opportunity,
                form.cleaned_data["stage"],
                reason=form.cleaned_data["reason"],
                agreement_reference=form.cleaned_data["agreement_reference"],
            )
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            if changed:
                messages.success(request, "Opportunity stage updated with an activity record.")
            else:
                messages.info(request, "No stage change was needed.")
    else:
        for error in form.errors.get("stage", []):
            messages.error(request, error)
    return redirect("opportunity_detail", pk=pk)


@login_required
def draft_edit(request, pk, draft_pk=None):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    if not draft_pk and opportunity.contact_id and opportunity.contact.is_suppressed:
        messages.error(request, "This contact is suppressed; ASCEND blocks new drafts and sends.")
        return redirect("opportunity_detail", pk=pk)
    draft = get_object_or_404(OutreachDraft, pk=draft_pk, opportunity=opportunity) if draft_pk else None
    if draft and draft.status == OutreachDraft.Status.SENT:
        messages.error(request, "Sent drafts are preserved. Create a new draft version if a change is needed.")
        return redirect("opportunity_detail", pk=pk)
    if request.method == "POST":
        form = OutreachDraftForm(request.POST, instance=draft)
        if form.is_valid():
            saved = form.save(commit=False)
            saved.opportunity = opportunity
            for claim in form.cleaned_data["claims"]:
                if claim.text not in saved.body:
                    saved.body = saved.body.rstrip() + f"\n\n{claim.text}"
            saved.save()
            form.save_m2m()
            if not draft:
                Activity.objects.create(opportunity=opportunity, kind=Activity.Kind.DRAFT, summary="Outreach draft created; not sent")
            messages.success(request, "Draft saved locally. Saving or copying it does not send a message.")
            return redirect("opportunity_detail", pk=pk)
    else:
        template_id = request.GET.get("template")
        template = OutreachTemplate.objects.filter(pk=template_id, active=True).first() if template_id else OutreachTemplate.objects.filter(active=True).first()
        owner_profile = OwnerProfile.objects.filter(user=request.user).first()
        owner_name = owner_profile.display_name if owner_profile else ""
        initial = {"template": template}
        if template:
            initial["body"] = render_outreach(template, opportunity, [], owner_name)
        form = OutreachDraftForm(instance=draft, initial=initial)
    return render(request, "workspace/draft_form.html", {"form": form, "opportunity": opportunity, "draft": draft})


@login_required
@require_POST
def draft_mark_sent(request, pk):
    draft = get_object_or_404(OutreachDraft.objects.select_related("opportunity"), pk=pk)
    form = MarkSentForm(request.POST)
    if form.is_valid():
        try:
            _, task, sent = mark_draft_sent(
                draft,
                channel=form.cleaned_data["channel"],
                note=form.cleaned_data["note"],
                followup_business_days=form.cleaned_data["followup_business_days"],
                confirmed=form.cleaned_data["confirmed"],
            )
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            if sent:
                messages.success(request, f"Manual send recorded. Follow-up is due {task.due_date:%d %b %Y}.")
            else:
                messages.info(request, "This draft was already marked sent; no duplicate follow-up was created.")
    else:
        for error in form.errors.get("confirmed", []) + form.errors.get("channel", []):
            messages.error(request, error)
    return redirect("opportunity_detail", pk=draft.opportunity_id)


@login_required
@require_POST
def opportunity_reply(request, pk):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    form = ReplyForm(request.POST)
    if form.is_valid():
        try:
            record_reply(opportunity, summary=form.cleaned_data["summary"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Reply recorded. Open follow-ups for this opportunity were stopped.")
    return redirect("opportunity_detail", pk=pk)


@login_required
@require_POST
def followup_action(request, pk, action):
    task = get_object_or_404(FollowUpTask.objects.select_related("opportunity"), pk=pk)
    if task.status != FollowUpTask.Status.OPEN:
        messages.info(request, "This follow-up is already closed or stopped.")
    elif action == "complete":
        task.status = FollowUpTask.Status.DONE
        task.completed_at = timezone.now()
        task.save(update_fields=["status", "completed_at", "updated_at"])
        Activity.objects.create(opportunity=task.opportunity, kind=Activity.Kind.NOTE, summary="Follow-up task completed", details=task.note)
        messages.success(request, "Follow-up marked complete.")
    elif action == "snooze":
        from .services import business_days_after
        task.due_date = business_days_after(timezone.localdate(), 2)
        task.status = FollowUpTask.Status.OPEN
        task.note = "Snoozed by owner"
        task.save(update_fields=["due_date", "status", "note", "updated_at"])
        messages.success(request, f"Follow-up moved to {task.due_date:%d %b %Y}.")
    else:
        raise Http404
    return redirect(request.POST.get("next") or "today")


@login_required
def knowledge(request):
    services = Service.objects.all()
    claims = CapabilityClaim.objects.select_related("source_document")
    documents = ReferenceDocument.objects.all()
    templates = OutreachTemplate.objects.all()
    return render(request, "workspace/knowledge.html", {"services": services, "claims": claims, "draft_claim_count": claims.filter(status=CapabilityClaim.Status.DRAFT).count(), "documents": documents, "templates": templates})


@login_required
def service_edit(request, code):
    service = get_object_or_404(Service, code=code)
    if request.method == "POST":
        previous_snapshot = _service_snapshot(service)
        form = ServiceForm(request.POST, instance=service)
        if form.is_valid():
            changed = bool(form.changed_data)
            saved = form.save(commit=False)
            if changed:
                ServiceVersion.objects.get_or_create(
                    service=service,
                    version=service.version,
                    defaults={"snapshot": previous_snapshot},
                )
                saved.version = service.version + 1
            saved.save()
            messages.success(request, f"{service.code} service details saved as version {saved.version}.")
            return redirect("knowledge")
    else:
        form = ServiceForm(instance=service)
    return render(request, "workspace/service_form.html", {"form": form, "service": service, "versions": service.versions.all()})


def _service_snapshot(service):
    fields = ["name", "category", "capabilities", "client_value", "deliverables", "exclusions", "assumptions", "discovery_questions", "search_terms", "estimated_hours_min", "estimated_hours_max", "minimum_rate", "currency", "active"]
    return {name: (str(getattr(service, name)) if getattr(service, name) is not None else None) for name in fields}


@login_required
def claims(request):
    items = CapabilityClaim.objects.select_related("source_document")
    return render(request, "workspace/claims.html", {"claims": items})


@login_required
def claim_edit(request, pk=None):
    claim = get_object_or_404(CapabilityClaim, pk=pk) if pk else None
    if request.method == "POST":
        form = ClaimForm(request.POST, instance=claim)
        if form.is_valid():
            saved = form.save()
            messages.success(request, "Capability claim saved. It can appear in drafts only when its owner status is approved.")
            return redirect("claims")
    else:
        form = ClaimForm(instance=claim, initial={"status": CapabilityClaim.Status.DRAFT})
    return render(request, "workspace/claim_form.html", {"form": form, "claim": claim})


@login_required
def template_list(request):
    return render(request, "workspace/templates_list.html", {"templates": OutreachTemplate.objects.all()})


@login_required
def template_edit(request, pk=None):
    template = get_object_or_404(OutreachTemplate, pk=pk) if pk else None
    if request.method == "POST":
        form = TemplateForm(request.POST, instance=template)
        if form.is_valid():
            form.save()
            messages.success(request, "Outreach template saved. It never sends messages automatically.")
            return redirect("template_list")
    else:
        form = TemplateForm(instance=template)
    return render(request, "workspace/template_form.html", {"form": form, "template": template})


@login_required
def documents(request):
    return render(request, "workspace/documents.html", {"documents": ReferenceDocument.objects.prefetch_related("pages")})


def _document_back_url(document_type, source):
    if document_type == FinalizedDocument.Type.QUESTIONNAIRE:
        return reverse("opportunity_detail", args=[source.pk])
    if document_type in {FinalizedDocument.Type.PROPOSAL, FinalizedDocument.Type.QUOTATION}:
        return reverse("quote_detail", args=[source.quote_id, source.pk])
    if document_type == FinalizedDocument.Type.STATEMENT_OF_WORK:
        return reverse("project_detail", args=[source.project.pk])
    if document_type == FinalizedDocument.Type.SCOPE_AMENDMENT:
        return reverse("project_detail", args=[source.project_id])
    if document_type == FinalizedDocument.Type.HANDOVER:
        return reverse("project_detail", args=[source.pk])
    if document_type == FinalizedDocument.Type.INVOICE:
        return reverse("invoice_detail", args=[source.pk])
    if document_type == FinalizedDocument.Type.CREDIT_NOTE:
        return reverse("invoice_detail", args=[source.invoice_id])
    return reverse("finance")


@login_required
@require_http_methods(["GET", "POST"])
def document_preview(request, document_type, source_pk):
    try:
        model = get_source_model(document_type)
    except ValidationError as exc:
        raise Http404 from exc
    try:
        source = get_document_source(document_type, source_pk)
    except model.DoesNotExist as exc:
        raise Http404 from exc

    sections = request.POST.getlist("section") if request.method == "POST" else request.GET.getlist("section")
    if document_type == FinalizedDocument.Type.QUESTIONNAIRE and not sections:
        sections = [code for code, _label, _prompts in DISCOVERY_QUESTIONNAIRE_SECTIONS]
    profile = OwnerProfile.objects.filter(user=request.user).first()
    try:
        snapshot = build_document_snapshot(document_type, source, profile, sections)
    except ValidationError as exc:
        return render(request, "workspace/document_preview.html", {
            "document_type": document_type, "source": source,
            "back_url": _document_back_url(document_type, source),
            "error_messages": _errors(exc), "selected_sections": sections,
        }, status=400)

    snapshot_hash = document_snapshot_hash(snapshot)
    if request.method == "POST":
        if request.POST.get("preview_snapshot_sha256") != snapshot_hash:
            return render(request, "workspace/document_preview.html", {
                "document_type": document_type, "source": source, "snapshot": snapshot,
                "snapshot_hash": snapshot_hash, "back_url": _document_back_url(document_type, source),
                "selected_sections": sections,
                "error_messages": ["The source facts or terms changed after this preview. Review the refreshed preview and confirm the new version before finalizing."],
            }, status=409)
        if request.POST.get("confirmed") != "on":
            return render(request, "workspace/document_preview.html", {
                "document_type": document_type, "source": source, "snapshot": snapshot, "snapshot_hash": snapshot_hash,
                "back_url": _document_back_url(document_type, source), "selected_sections": sections,
                "error_messages": ["Review the client-facing preview and confirm before saving an immutable PDF."],
            }, status=400)
        try:
            document, created = finalize_document(
                document_type, source, profile, sections,
                expected_source_hash=snapshot_hash,
            )
        except (ValidationError, IntegrityError) as exc:
            errors = _errors(exc) if isinstance(exc, ValidationError) else ["A repeated document submission conflicted. Reload this preview and try once."]
            return render(request, "workspace/document_preview.html", {
                "document_type": document_type, "source": source, "snapshot": snapshot, "snapshot_hash": snapshot_hash,
                "back_url": _document_back_url(document_type, source), "selected_sections": sections,
                "error_messages": errors,
            }, status=400)
        messages.success(request, "Immutable PDF snapshot saved." if created else "This exact PDF snapshot already exists; the saved copy was reopened.")
        return redirect("finalized_document_detail", document_pk=document.pk)

    return render(request, "workspace/document_preview.html", {
        "document_type": document_type, "source": source, "snapshot": snapshot, "snapshot_hash": snapshot_hash,
        "back_url": _document_back_url(document_type, source), "selected_sections": sections,
    })


@login_required
def finalized_document_detail(request, document_pk):
    document = get_object_or_404(FinalizedDocument, pk=document_pk)
    source_model = document.source_content_type.model
    allowed_kinds = [DocumentLifecycleEvent.Kind.SUPERSEDED]
    source = document.source_object
    if source_model == "invoice" and source and source.status == Invoice.Status.ISSUED:
        allowed_kinds.append(DocumentLifecycleEvent.Kind.SENT)
    elif source_model == "creditnote" and source and source.status == CreditNote.Status.ISSUED:
        allowed_kinds.append(DocumentLifecycleEvent.Kind.SENT)
    elif source_model == "changerequest" and source and source.status == ChangeRequest.Status.APPROVED:
        allowed_kinds.append(DocumentLifecycleEvent.Kind.SENT)
    elif document.document_type in {
        FinalizedDocument.Type.QUESTIONNAIRE,
        FinalizedDocument.Type.STATEMENT_OF_WORK,
        FinalizedDocument.Type.HANDOVER,
        FinalizedDocument.Type.PAYMENT_RECEIPT,
    }:
        allowed_kinds.extend([DocumentLifecycleEvent.Kind.SENT, DocumentLifecycleEvent.Kind.ACCEPTED])
    allowed_choices = [(kind, DocumentLifecycleEvent.Kind(kind).label) for kind in allowed_kinds]
    if request.method == "POST":
        form = DocumentLifecycleEventForm(request.POST, document=document)
        form.fields["kind"].choices = allowed_choices
        if form.is_valid():
            data = form.cleaned_data
            try:
                event, created = record_document_lifecycle_event(
                    document, kind=data["kind"], occurred_at=data["occurred_at"],
                    evidence=data["evidence"], external_reference=data["external_reference"],
                    related_document=data["related_document"],
                )
            except ValidationError as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                messages.success(request, f"{event.get_kind_display()} recorded for this exact PDF hash." if created else "That exact document event was already recorded.")
                return redirect("finalized_document_detail", document_pk=document.pk)
        _show_form_errors(request, form, "Review the document event evidence and revision.")
    else:
        form = DocumentLifecycleEventForm(document=document)
        form.fields["kind"].choices = allowed_choices
    return render(request, "workspace/finalized_document.html", {
        "document": document, "events": document.lifecycle_events.select_related("related_document"),
        "event_form": form,
    })


@login_required
def finalized_document_download(request, document_pk):
    document = get_object_or_404(FinalizedDocument, pk=document_pk)
    inline = request.GET.get("inline") == "1"
    disposition = "inline" if inline else "attachment"
    response = HttpResponse(bytes(document.pdf_content), content_type="application/pdf")
    response["Content-Disposition"] = f'{disposition}; filename="{document.document_reference}.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def settings_view(request):
    profile, _ = OwnerProfile.objects.get_or_create(user=request.user)
    if request.method == "POST":
        form = OwnerProfileForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "Owner profile saved locally. Legal invoice identity and payment instructions are copied onto an invoice only when you issue it.")
            return redirect("settings")
    else:
        form = OwnerProfileForm(instance=profile)
    return render(request, "workspace/settings.html", {"form": form, "database_name": "local SQLite", "pdf_count": ReferenceDocument.objects.count()})


@login_required
def export_data(request):
    include_contacts = request.GET.get("include_contacts") == "1"
    format_name = request.GET.get("format", "json").lower()
    opportunities = Opportunity.objects.select_related("company", "contact").prefetch_related("evidence", "activities").order_by("pk")
    if format_name == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="ascend-opportunities.csv"'
        writer = csv.writer(response)
        writer.writerow(["schema_version", "title", "kind", "stage", "requirement_summary", "company", "contact_name", "contact_method", "source_urls", "currency", "budget_min", "budget_max", "created_at"])
        for opportunity in opportunities:
            urls = ";".join(item.source_url for item in opportunity.evidence.all() if item.source_url)
            writer.writerow([_safe_csv_cell(value) for value in ["1", opportunity.title, opportunity.kind, opportunity.stage, opportunity.requirement_summary, opportunity.company.name if opportunity.company_id else "", opportunity.contact.name if include_contacts and opportunity.contact_id else "", opportunity.contact.business_contact_method if include_contacts and opportunity.contact_id else "", urls, opportunity.currency, opportunity.budget_min if opportunity.budget_min is not None else "", opportunity.budget_max if opportunity.budget_max is not None else "", opportunity.created_at.isoformat()]])
        return response
    payload = {
        "schema_version": 1,
        "exported_at": timezone.now().isoformat(),
        "redaction": {"contact_fields_included": include_contacts, "source_excerpt_included": False},
        "opportunities": [],
    }
    for opportunity in opportunities:
        payload["opportunities"].append({
            "id": opportunity.pk,
            "title": opportunity.title,
            "kind": opportunity.kind,
            "stage": opportunity.stage,
            "requirement_summary": opportunity.requirement_summary,
            "company": opportunity.company.name if opportunity.company_id else None,
            "contact": ({"name": opportunity.contact.name, "role": opportunity.contact.role, "business_contact_method": opportunity.contact.business_contact_method} if include_contacts and opportunity.contact_id else None),
            "evidence": [{"source_url": item.source_url, "observed_at": item.observed_at.isoformat()} for item in opportunity.evidence.all()],
            "currency": opportunity.currency or None,
            "budget_min": str(opportunity.budget_min) if opportunity.budget_min is not None else None,
            "budget_max": str(opportunity.budget_max) if opportunity.budget_max is not None else None,
            "created_at": opportunity.created_at.isoformat(),
        })
    response = HttpResponse(json.dumps(payload, ensure_ascii=False, indent=2), content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="ascend-export-v1.json"'
    return response


@login_required
@require_POST
def create_backup(request):
    from .backup import build_backup
    try:
        path = build_backup()
    except Exception as exc:
        messages.error(request, f"Backup failed: {exc}")
        return redirect("settings")
    with path.open("rb") as stream:
        response = HttpResponse(stream.read(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{path.name}"'
    messages.success(request, "Local backup archive created and integrity-checked.")
    return response


@login_required
def discovery_intake(request, pk):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    latest = opportunity.discovery_briefs.first()
    brief = latest if latest and latest.status != DiscoveryBrief.Status.APPROVED else None
    conflict_snapshot = None
    if request.method == "POST":
        form = DiscoveryBriefForm(request.POST, brief=brief)
        if form.is_valid():
            resolving_conflict = request.POST.get("resolve_conflict") == "yes"
            expected_updated_at = (
                form.cleaned_data.get("conflict_resolution_token", "")
                if resolving_conflict else form.cleaned_data.get("base_updated_at", "")
            )
            try:
                saved = save_discovery_brief(
                    opportunity, form.cleaned_data, brief=brief,
                    expected_updated_at=expected_updated_at,
                )
            except ConcurrentDraftConflict as exc:
                latest = opportunity.discovery_briefs.first()
                brief = latest if latest and latest.status != DiscoveryBrief.Status.APPROVED else None
                data = request.POST.copy()
                data["conflict_resolution_token"] = latest.updated_at.isoformat() if latest else ""
                form = DiscoveryBriefForm(data, brief=brief)
                form.add_error(None, "A newer saved intake exists. Compare its values below. Your submitted draft is preserved here; choose the explicit review action only if you want to apply it.")
                conflict_snapshot = {
                    **((latest.answers or {}) if latest else {}),
                    "owner_interpretation": latest.owner_interpretation if latest else "",
                }
                if not latest:
                    conflict_snapshot = {"note": "No saved intake exists in the current version."}
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, f"Discovery brief v{saved.version} saved locally. Client wording and owner interpretation remain separate.")
                return redirect(f"{reverse('discovery_intake', kwargs={'pk': pk})}?saved=1")
    else:
        initial = {
            "base_updated_at": latest.updated_at.isoformat() if latest else "",
            "conflict_resolution_token": "",
        }
        if latest and latest.status == DiscoveryBrief.Status.APPROVED:
            initial.update(latest.answers)
            initial["owner_interpretation"] = latest.owner_interpretation
        form = DiscoveryBriefForm(brief=brief, initial=initial)
    requirements = latest.requirements.all() if latest else []
    section_fields = ["contact_business", "assistance_category", "challenge_outcome_users_stage", "tools_features_integrations_examples", "platforms_roles_admin", "ai_automation_triggers_data", "issue_impact_repro_changes", "timing_budget", "engagement_decision_constraints", "meeting_preferences"]
    missing_answers = [DiscoveryBriefForm.base_fields[name].label for name in section_fields if latest and not ((latest.answers or {}).get(name) or "").strip()] if latest else [DiscoveryBriefForm.base_fields[name].label for name in section_fields]
    return render(request, "workspace/intake.html", {
        "opportunity": opportunity, "brief": brief, "latest": latest, "form": form,
        "approval_form": BriefApprovalForm(initial={"status": latest.status if latest else DiscoveryBrief.Status.DRAFT}),
        "requirement_form": RequirementForm(), "requirements": requirements,
        "brief_history": opportunity.discovery_briefs.all(),
        "missing_answers": missing_answers,
        "conflict_snapshot": conflict_snapshot,
    })


@login_required
def client_intake_copy(request, brief_pk):
    brief = get_object_or_404(DiscoveryBrief.objects.select_related("opportunity").prefetch_related("requirements"), pk=brief_pk)
    fields = ["contact_business", "assistance_category", "challenge_outcome_users_stage", "tools_features_integrations_examples", "platforms_roles_admin", "ai_automation_triggers_data", "issue_impact_repro_changes", "timing_budget", "engagement_decision_constraints", "meeting_preferences"]
    sections = [{"label": DiscoveryBriefForm.base_fields[name].label, "answer": (brief.answers or {}).get(name, "").strip() or "Not provided"} for name in fields]
    if request.GET.get("format") == "json":
        payload = {
            "schema_version": 1,
            "brief_version": brief.version,
            "opportunity": brief.opportunity.title,
            "sections": sections,
            "requirements": [{"id": item.requirement_id, "description": item.description, "priority": item.priority, "acceptance_criteria": item.acceptance_criteria, "included_in_scope": item.included_in_scope} for item in brief.requirements.all()],
        }
        response = HttpResponse(json.dumps(payload, ensure_ascii=False, indent=2), content_type="application/json; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="ascend-intake-v{brief.version}.json"'
        return response
    return render(request, "workspace/client_intake_copy.html", {"brief": brief, "sections": sections})


@login_required
def questionnaire_export(request, pk):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    generating = "generate" in request.GET
    form = TailoredQuestionnaireForm(request.GET if generating else None)
    sections = []
    json_export_url = ""
    pdf_export_url = ""
    if generating and form.is_valid():
        selected = set(form.cleaned_data["sections"])
        sections = [
            {"code": code, "label": label, "prompts": prompts}
            for code, label, prompts in DISCOVERY_QUESTIONNAIRE_SECTIONS if code in selected
        ]
        output_format = request.GET.get("format", "html").lower()
        if output_format == "json":
            payload = {
                "schema_version": 1,
                "document": "Project discovery questionnaire",
                "privacy_note": "Do not include passwords, API keys, payment card numbers or production secrets.",
                "sections": sections,
            }
            response = HttpResponse(json.dumps(payload, ensure_ascii=False, indent=2), content_type="application/json; charset=utf-8")
            response["Content-Disposition"] = 'attachment; filename="ascend-discovery-questionnaire.json"'
            return response
        if output_format != "html":
            form.add_error(None, "Choose a supported questionnaire format.")
            sections = []
        else:
            query = urlencode([("generate", "1"), ("format", "json"), *[("sections", item["code"]) for item in sections]])
            json_export_url = f"?{query}"
            pdf_query = urlencode([("section", item["code"]) for item in sections])
            pdf_export_url = reverse("document_preview", args=[FinalizedDocument.Type.QUESTIONNAIRE, opportunity.pk]) + (f"?{pdf_query}" if pdf_query else "")
    return render(request, "workspace/questionnaire_export.html", {
        "opportunity": opportunity,
        "form": form,
        "sections": sections,
        "json_export_url": json_export_url,
        "pdf_export_url": pdf_export_url,
        "selected_sections": [item["code"] for item in sections],
        "generated": bool(sections),
    })


@login_required
@require_POST
def brief_status(request, brief_pk):
    brief = get_object_or_404(DiscoveryBrief.objects.select_related("opportunity"), pk=brief_pk)
    if brief.status == DiscoveryBrief.Status.APPROVED:
        messages.error(request, "Approved briefs are immutable. Start a new version to revise scope.")
        return redirect("discovery_intake", pk=brief.opportunity_id)
    form = BriefApprovalForm(request.POST)
    if form.is_valid():
        new_status = form.cleaned_data["status"]
        if new_status == DiscoveryBrief.Status.APPROVED and not (brief.client_wording.strip() or brief.requirements.exists()):
            messages.error(request, "Add client wording or a scoped requirement before recording approval.")
        else:
            brief.status = new_status
            brief.approval_evidence = form.cleaned_data["approval_evidence"].strip()
            brief.approved_at = timezone.now() if new_status == DiscoveryBrief.Status.APPROVED else None
            brief.save(update_fields=["status", "approval_evidence", "approved_at", "updated_at"])
            messages.success(request, f"Discovery brief v{brief.version} marked {brief.get_status_display().lower()}.")
    else:
        for error in form.errors.get("approval_evidence", []):
            messages.error(request, error)
    return redirect("discovery_intake", pk=brief.opportunity_id)


@login_required
@require_POST
def requirement_add(request, brief_pk, requirement_pk=None):
    brief = get_object_or_404(DiscoveryBrief, pk=brief_pk)
    if brief.status == DiscoveryBrief.Status.APPROVED:
        messages.error(request, "Approved scope is immutable. Create a new intake version before changing requirements.")
        return redirect("discovery_intake", pk=brief.opportunity_id)
    instance = get_object_or_404(brief.requirements, pk=requirement_pk) if requirement_pk else None
    form = RequirementForm(request.POST, instance=instance)
    if form.is_valid():
        item = form.save(commit=False)
        item.brief = brief
        try:
            item.save()
        except IntegrityError:
            messages.error(request, "That requirement ID already exists in this brief.")
        else:
            messages.success(request, f"Requirement {item.requirement_id} saved with its acceptance criteria and evidence.")
    else:
        _show_form_errors(request, form, "Review the requirement fields and try again.")
    return redirect("discovery_intake", pk=brief.opportunity_id)


@login_required
def quote_new(request, pk):
    opportunity = get_object_or_404(Opportunity, pk=pk)
    quote = opportunity.quotes.filter(status=CommercialQuote.Status.OPEN).order_by("-created_at").first()
    approved = opportunity.discovery_briefs.filter(status=DiscoveryBrief.Status.APPROVED).first()
    latest = quote.versions.first() if quote else None
    editable_draft = latest if latest and latest.status == QuoteVersion.Status.DRAFT else None
    if request.method == "POST":
        form = QuoteVersionForm(request.POST, instance=editable_draft, opportunity=opportunity)
        if form.is_valid():
            if editable_draft:
                version = form.save(commit=False)
                version.brief = form.cleaned_data.get("brief") or approved
                version.save()
                form.save_m2m()
                messages.success(request, f"Quote v{version.version} draft updated locally; earlier sent revisions remain preserved.")
                return redirect("quote_detail", quote_pk=quote.pk, version_pk=version.pk)
            else:
                try:
                    quote, version = create_quote_version(opportunity, form, quote=quote, brief=form.cleaned_data.get("brief") or approved)
                except ValidationError as exc:
                    for error in _errors(exc):
                        messages.error(request, error)
                else:
                    messages.success(request, f"Quote v{version.version} saved as a local draft. The client-facing preview omits private pricing fields.")
                    return redirect("quote_detail", quote_pk=quote.pk, version_pk=version.pk)
    else:
        if editable_draft:
            form = QuoteVersionForm(instance=editable_draft, opportunity=opportunity)
        elif latest and latest.status == QuoteVersion.Status.SENT:
            form = QuoteVersionForm(instance=latest, opportunity=opportunity)
        else:
            form = QuoteVersionForm(initial={"brief": approved, "currency": opportunity.currency or "INR", "observed_problem": opportunity.requirement_summary}, opportunity=opportunity)
    return render(request, "workspace/quote_form.html", {"form": form, "opportunity": opportunity, "quote": quote})


@login_required
def quote_detail(request, quote_pk, version_pk):
    version = get_object_or_404(QuoteVersion.objects.select_related("quote__opportunity", "brief").prefetch_related("services"), pk=version_pk, quote_id=quote_pk)
    return render(request, "workspace/quote_detail.html", {"version": version, "opportunity": version.quote.opportunity, "send_form": QuoteSendForm(version=version)})


@login_required
@require_POST
def quote_mark_sent(request, version_pk):
    version = get_object_or_404(QuoteVersion.objects.select_related("quote__opportunity"), pk=version_pk)
    form = QuoteSendForm(request.POST, version=version)
    if form.is_valid():
        try:
            owner_profile = OwnerProfile.objects.filter(user=request.user).first()
            mark_quote_version_sent(version, document=form.cleaned_data["document"], owner_profile=owner_profile, sent_reference=form.cleaned_data["sent_reference"], confirmed=form.cleaned_data["confirmed"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Exact quote revision marked sent by owner. ASCEND did not send it.")
    else:
        messages.error(request, "Confirm you manually sent this exact quote revision.")
    return redirect("quote_detail", quote_pk=version.quote_id, version_pk=version.pk)


@login_required
def agreement_new(request, version_pk):
    version = get_object_or_404(QuoteVersion.objects.select_related("quote__opportunity"), pk=version_pk)
    if version.status != QuoteVersion.Status.SENT:
        messages.error(request, "Only an exact quote revision marked manually sent can have an agreement recorded.")
        return redirect("quote_detail", quote_pk=version.quote_id, version_pk=version.pk)
    if request.method == "POST":
        form = AgreementForm(request.POST, version=version)
        if form.is_valid():
            try:
                agreement = create_agreement(version, owner_profile=OwnerProfile.objects.filter(user=request.user).first(), **form.cleaned_data)
                project, _ = create_project_for_agreement(agreement)
            except ValidationError as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                messages.success(request, "Written agreement recorded. A local project workspace is ready for milestones.")
                return redirect("project_detail", project_pk=project.pk)
    else:
        form = AgreementForm(initial={"currency": version.currency, "scope_amount": version.subtotal}, version=version)
    return render(request, "workspace/agreement_form.html", {"form": form, "version": version, "opportunity": version.quote.opportunity})


@login_required
def project_detail(request, project_pk):
    project = get_object_or_404(Project.objects.select_related("agreement__quote_version__quote__opportunity").prefetch_related("milestones__acceptance_records", "work_logs", "invoices__lines"), pk=project_pk)
    recurring_engagement = RecurringEngagement.objects.filter(agreement=project.agreement).first()
    change_requests = list(project.change_requests.select_related("project").order_by("created_at"))
    applications = {
        application.change_request_id: application
        for application in ChangeApplication.objects.filter(change_request__project=project).order_by("applied_at", "pk")
    }
    training = TrainingEngagement.objects.filter(agreement=project.agreement).first()
    acceptance_document_recorded = any(
        has_exact_sent_acceptance(document)
        for document in FinalizedDocument.objects.filter(
            document_type__in=[FinalizedDocument.Type.PROPOSAL, FinalizedDocument.Type.QUOTATION],
            source_content_type__app_label="workspace",
            source_content_type__model="quoteversion",
            source_object_id=project.agreement.quote_version_id,
        )
    )
    training_sessions = list(training.sessions.order_by("scheduled_at", "session_number") if training else [])
    draft_invoices = project.invoices.filter(status=Invoice.Status.DRAFT).order_by("-created_at")
    return render(request, "workspace/project_detail.html", {
        "project": project, "start_form": ProjectStartForm(), "milestone_form": MilestoneForm(),
        "acceptance_document_recorded": acceptance_document_recorded,
        "blocker_form": ProjectBlockerForm(initial={"blocker": project.blocker}),
        "completion_form": ProjectCompletionForm(), "archive_form": ProjectArchiveForm(),
        "recurring_engagement": recurring_engagement,
        "recurring_form": RecurringEngagementForm(instance=recurring_engagement, agreement=project.agreement),
        "recurring_invoice_drafts": recurring_engagement.drafts.select_related("invoice") if recurring_engagement else [],
        "change_request_form": ChangeRequestForm(),
        "change_request_rows": [{
            "request": item, "send_form": ChangeRequestSendForm(change_request=item), "decision_form": ChangeRequestDecisionForm(change_request=item),
            "application": applications.get(item.pk),
            "apply_form": ChangeApplicationForm(change_request=item) if item.status == ChangeRequest.Status.APPROVED and item.pk not in applications else None,
        } for item in change_requests],
        "future_invoice_schedule": project.future_invoice_schedule.filter(status="planned").select_related("milestone"),
        "acceptance_forms": {item.pk: AcceptanceForm() for item in project.milestones.all()},
        "worklog_form": WorkLogForm(project=project),
        "training_engagement": training,
        "training_form": TrainingEngagementForm(instance=training) if training else None,
        "training_schedule_form": TrainingSessionScheduleForm(),
        "training_sessions": training_sessions,
        "training_session_rows": [{
            "item": item,
            "forms": {
                "complete": TrainingSessionCompletionForm(initial={"actual_duration_minutes": item.engagement.session_duration_minutes, "preparation_hours": item.preparation_hours}),
                "cancel": TrainingSessionCancelForm(),
                "reschedule": TrainingSessionRescheduleForm(),
                "reconcile_billing": TrainingSessionReconciliationForm() if item.status == TrainingSession.Status.COMPLETED and item.billable_amount is None and not hasattr(item, "invoice_line") else None,
            },
        } for item in training_sessions],
        "training_billing_form": TrainingSessionBillingForm(invoices=draft_invoices),
        "training_billing_available": draft_invoices.exists(),
    })


@login_required
@require_POST
def training_curriculum_save(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    engagement = get_object_or_404(TrainingEngagement, agreement=project.agreement)
    form = TrainingEngagementForm(request.POST, instance=engagement)
    if form.is_valid():
        saved = form.save()
        messages.success(request, "Training curriculum saved." if not saved.rate_terms_confirmed else "Training curriculum and explicitly confirmed contractual rate terms saved.")
    else:
        _show_form_errors(request, form, "Review the curriculum reference.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def training_session_schedule(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    engagement = get_object_or_404(TrainingEngagement, agreement=project.agreement)
    form = TrainingSessionScheduleForm(request.POST)
    if form.is_valid():
        try:
            schedule_training_session(engagement, **form.cleaned_data)
        except (ValidationError, IntegrityError) as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Training session scheduled. Teaching time and preparation time are tracked separately.")
    else:
        _show_form_errors(request, form, "Review the training schedule and approval evidence.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def training_session_reconcile(request, session_pk):
    session = get_object_or_404(TrainingSession.objects.select_related("engagement__agreement"), pk=session_pk)
    form = TrainingSessionReconciliationForm(request.POST)
    if form.is_valid():
        try:
            reconcile_training_session_billing(session, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "The completed session now has an owner-confirmed immutable billing snapshot.")
    else:
        _show_form_errors(request, form, "Review the historical session terms and reconciliation evidence.")
    return redirect("project_detail", project_pk=session.engagement.agreement.project.pk)


@login_required
@require_POST
def training_session_action(request, session_pk, action):
    session = get_object_or_404(TrainingSession.objects.select_related("engagement__agreement__project"), pk=session_pk)
    project = session.engagement.agreement.project
    forms = {
        "complete": TrainingSessionCompletionForm,
        "cancel": TrainingSessionCancelForm,
        "reschedule": TrainingSessionRescheduleForm,
    }
    form_class = forms.get(action)
    if not form_class:
        raise Http404
    form = form_class(request.POST)
    if form.is_valid():
        try:
            if action == "complete":
                complete_training_session(session, **form.cleaned_data)
            elif action == "cancel":
                cancel_training_session(session, reason=form.cleaned_data["cancellation_reason"])
            else:
                reschedule_training_session(session, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, {"complete": "Completed teaching session recorded.", "cancel": "Session cancellation recorded.", "reschedule": "Session rescheduled with its history preserved."}[action])
    else:
        _show_form_errors(request, form, "Review the training session details.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def training_sessions_bill(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    engagement = get_object_or_404(TrainingEngagement, agreement=project.agreement)
    form = TrainingSessionBillingForm(request.POST, invoices=project.invoices.filter(status=Invoice.Status.DRAFT))
    if form.is_valid():
        try:
            count, amount = add_completed_training_sessions_to_invoice(engagement, form.cleaned_data["invoice"])
        except (ValidationError, IntegrityError) as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, f"Added {count} completed training session(s) totaling {amount} {engagement.currency} to the draft invoice.")
            return redirect("invoice_detail", invoice_pk=form.cleaned_data["invoice"].pk)
    else:
        _show_form_errors(request, form, "Choose a draft invoice and review the completed sessions.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def project_blocker(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    form = ProjectBlockerForm(request.POST)
    if form.is_valid():
        try:
            updated = set_project_blocker(project, blocker=form.cleaned_data["blocker"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Project blocker recorded." if updated.status == Project.Status.BLOCKED else "Project marked unblocked and active.")
    else:
        _show_form_errors(request, form, "Add or clear the project blocker.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def project_complete(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    form = ProjectCompletionForm(request.POST)
    if form.is_valid():
        try:
            complete_project(project, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Client handover recorded and project marked completed.")
    else:
        _show_form_errors(request, form, "Record the actual handover before completing the project.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def project_archive(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    form = ProjectArchiveForm(request.POST)
    if form.is_valid():
        try:
            _, changed = archive_project(project, reason=form.cleaned_data["archive_reason"], confirmed=form.cleaned_data["confirmed"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Project archived with its handover and postmortem preserved." if changed else "Project was already archived.")
    else:
        _show_form_errors(request, form, "Confirm and explain the archive action.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def recurring_engagement_save(request, project_pk):
    project = get_object_or_404(Project.objects.select_related("agreement__quote_version"), pk=project_pk)
    existing = RecurringEngagement.objects.filter(agreement=project.agreement).first()
    form = RecurringEngagementForm(request.POST, instance=existing, agreement=project.agreement)
    if form.is_valid():
        try:
            recurring = save_recurring_engagement(project.agreement, form)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, f"Manual renewal tracking saved. Next billing date: {recurring.next_billing_date:%d %b %Y}; ASCEND will not auto-issue invoices.")
    else:
        _show_form_errors(request, form, "Review the retainer amount and dates.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def recurring_invoice_drafts_now(request, project_pk):
    project = get_object_or_404(Project.objects.select_related("agreement"), pk=project_pk)
    recurring = get_object_or_404(RecurringEngagement, agreement=project.agreement)
    if request.POST.get("confirmed") != "on":
        messages.error(request, "Confirm that you want ASCEND to create due invoice drafts. Drafts are not issued or sent.")
    else:
        try:
            result = generate_recurring_invoice_drafts(recurring_engagement_ids=[recurring.pk])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            count = len(result["created"])
            messages.success(request, f"Created {count} due invoice draft(s). They remain unissued and unsent.")
            for item in result["skipped"]:
                messages.warning(request, item["reason"])
            if result["still_due"]:
                messages.warning(request, "Additional past-due periods remain; run draft creation again after reviewing the schedule.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def change_request_add(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    form = ChangeRequestForm(request.POST)
    if form.is_valid():
        try:
            item = create_change_request(project, form)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, f"Change request {item.title} saved as a draft.")
    else:
        _show_form_errors(request, form, "Review the requested scope and commercial impact.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def change_request_send(request, change_request_pk):
    item = get_object_or_404(ChangeRequest.objects.select_related("project"), pk=change_request_pk)
    form = ChangeRequestSendForm(request.POST, change_request=item)
    if form.is_valid():
        try:
            mark_change_request_sent(
                item, document=form.cleaned_data["document"],
                owner_profile=OwnerProfile.objects.filter(user=request.user).first(),
                sent_reference=form.cleaned_data["sent_reference"], confirmed=form.cleaned_data["confirmed"],
            )
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Change request manually marked sent; no message was sent by ASCEND.")
    else:
        _show_form_errors(request, form, "Confirm a manual send and record its channel.")
    return redirect("project_detail", project_pk=item.project_id)


@login_required
@require_POST
def change_request_decision(request, change_request_pk):
    item = get_object_or_404(ChangeRequest.objects.select_related("project"), pk=change_request_pk)
    form = ChangeRequestDecisionForm(request.POST, change_request=item)
    if form.is_valid():
        try:
            record_change_request_decision(
                item, status=form.cleaned_data["status"], approval_evidence=form.cleaned_data["approval_evidence"],
                accepted_document=form.cleaned_data["accepted_document"],
                owner_profile=OwnerProfile.objects.filter(user=request.user).first(),
            )
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Client decision recorded. Update the written agreement and milestones before delivering approved extra work.")
    else:
        _show_form_errors(request, form, "Record the client's decision evidence.")
    return redirect("project_detail", project_pk=item.project_id)


@login_required
@require_POST
def change_request_apply(request, change_request_pk):
    item = get_object_or_404(ChangeRequest.objects.select_related("project__agreement__quote_version__quote__opportunity"), pk=change_request_pk)
    form = ChangeApplicationForm(request.POST, change_request=item)
    if form.is_valid():
        try:
            application = apply_approved_change(item, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, f"Approved change applied and audited as {application.application_reference}. Issued invoices were preserved.")
    else:
        _show_form_errors(request, form, "Review the full amended scope, milestones and future invoice schedule.")
    return redirect("project_detail", project_pk=item.project_id)


@login_required
@require_POST
def milestone_add(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    form = MilestoneForm(request.POST)
    if form.is_valid():
        item = form.save(commit=False)
        item.project = project
        try:
            item.save()
        except IntegrityError:
            messages.error(request, "That milestone position already exists. Choose another position.")
        else:
            messages.success(request, "Delivery milestone added.")
    else:
        _show_form_errors(request, form, "Review milestone fields and try again.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def project_start(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    form = ProjectStartForm(request.POST)
    if form.is_valid():
        try:
            start_project(project, starts_on=form.cleaned_data["starts_on"], due_date=form.cleaned_data["due_date"], override_reason=form.cleaned_data["readiness_override_reason"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Project marked active. Payment readiness and any override are recorded.")
    else:
        _show_form_errors(request, form, "Review project start dates and try again.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
@require_POST
def milestone_acceptance(request, milestone_pk):
    milestone = get_object_or_404(Milestone.objects.select_related("project"), pk=milestone_pk)
    form = AcceptanceForm(request.POST)
    if form.is_valid():
        record_milestone_acceptance(milestone, **form.cleaned_data)
        messages.success(request, "Acceptance or requested changes recorded with evidence.")
    else:
        _show_form_errors(request, form, "Add actual client acceptance or change-request evidence.")
    return redirect("project_detail", project_pk=milestone.project_id)


@login_required
@require_POST
def worklog_add(request, project_pk):
    project = get_object_or_404(Project, pk=project_pk)
    if project.status != Project.Status.ACTIVE:
        messages.error(request, "Work can be logged only while the project is active.")
        return redirect("project_detail", project_pk=project.pk)
    form = WorkLogForm(request.POST, project=project)
    if form.is_valid():
        item = form.save(commit=False)
        item.project = project
        if item.approved and not item.approval_evidence.strip():
            form.add_error("approval_evidence", "Record the approval evidence for billable work.")
        else:
            item.save()
            messages.success(request, "Work log entry saved. Logged hours are not treated as approved until evidence is recorded.")
            return redirect("project_detail", project_pk=project.pk)
    _show_form_errors(request, form, "Review the work log fields and approval evidence.")
    return redirect("project_detail", project_pk=project.pk)


@login_required
def invoice_new(request, project_pk):
    project = get_object_or_404(Project.objects.select_related("agreement"), pk=project_pk)
    if request.method == "POST":
        form = InvoiceDraftForm(request.POST, project=project)
        if form.is_valid():
            try:
                invoice = create_invoice(project, form)
            except ValidationError as exc:
                for error in _errors(exc):
                    messages.error(request, error)
            else:
                messages.success(request, f"Draft invoice {invoice.invoice_number} created; it has not been issued.")
                return redirect("invoice_detail", invoice_pk=invoice.pk)
    else:
        form = InvoiceDraftForm(project=project, initial={"currency": project.agreement.currency, "client_name_snapshot": project.agreement.quote_version.quote.opportunity.company.name if project.agreement.quote_version.quote.opportunity.company_id else ""})
    return render(request, "workspace/invoice_form.html", {"form": form, "project": project})


@login_required
def invoice_detail(request, invoice_pk):
    invoice = get_object_or_404(Invoice.objects.select_related("project", "milestone").prefetch_related("lines", "allocations__payment", "credit_notes"), pk=invoice_pk)
    profile = OwnerProfile.objects.filter(user=request.user).first()
    can_void = invoice.status in {Invoice.Status.DRAFT, Invoice.Status.ISSUED} and not invoice.allocations.exists() and not invoice.credit_notes.filter(status=CreditNote.Status.ISSUED).exists()
    credit_note_rows = [{
        "note": note,
        "issue_form": CreditNoteIssueForm(credit_note=note) if note.status == CreditNote.Status.DRAFT else None,
    } for note in invoice.credit_notes.order_by("issued_on", "pk")]
    return render(request, "workspace/invoice_detail.html", {
        "invoice": invoice,
        "can_issue": bool(profile and profile.legal_name and profile.payment_instructions),
        "can_void": can_void, "void_form": InvoiceVoidForm(),
        "refund_form": PaymentReversalForm(invoice=invoice),
        "credit_note_form": CreditNoteForm(), "issue_form": InvoiceIssueForm(invoice=invoice),
        "credit_note_rows": credit_note_rows,
    })


@login_required
@require_POST
def invoice_issue(request, invoice_pk):
    invoice = get_object_or_404(Invoice, pk=invoice_pk)
    profile, _ = OwnerProfile.objects.get_or_create(user=request.user)
    form = InvoiceIssueForm(request.POST, invoice=invoice)
    if not form.is_valid():
        _show_form_errors(request, form, "Select the finalized invoice PDF and record how it was formally issued.")
        return redirect("invoice_detail", invoice_pk=invoice.pk)
    try:
        issue_invoice(
            invoice, owner_profile=profile, document=form.cleaned_data["document"],
            evidence=form.cleaned_data["evidence"], external_reference=form.cleaned_data["external_reference"],
        )
    except ValidationError as exc:
        for error in _errors(exc):
            messages.error(request, error)
    else:
        messages.success(request, f"Invoice {invoice.invoice_number} marked issued. The exact finalized PDF and issue evidence are linked in its document history.")
    return redirect("invoice_detail", invoice_pk=invoice.pk)


@login_required
@require_POST
def invoice_void(request, invoice_pk):
    invoice = get_object_or_404(Invoice, pk=invoice_pk)
    form = InvoiceVoidForm(request.POST)
    if form.is_valid():
        try:
            _, changed = void_invoice(invoice, reason=form.cleaned_data["reason"], confirmed=form.cleaned_data["confirmed"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Invoice voided. Draft allocations are excluded from billed hours." if changed else "Invoice was already void.")
    else:
        _show_form_errors(request, form, "Confirm why this invoice is being voided.")
    return redirect("invoice_detail", invoice_pk=invoice.pk)


@login_required
def finance(request):
    payments = list(Payment.objects.prefetch_related("allocations"))
    collections = {}
    fees = {}
    for payment in payments:
        collections[payment.currency] = collections.get(payment.currency, Decimal("0.00")) + payment.net_amount
        fees[payment.currency] = fees.get(payment.currency, Decimal("0.00")) + payment.fees
    contracts = Agreement.objects.values("currency").annotate(total=Sum("scope_amount")).order_by("currency")
    issued = Invoice.objects.filter(status=Invoice.Status.ISSUED).values("currency").annotate(total=Sum("total")).order_by("currency")
    expenses = Expense.objects.values("currency").annotate(total=Sum("amount")).order_by("currency")
    renewals = RecurringEngagement.objects.filter(active=True).select_related("agreement__quote_version__quote__opportunity").order_by("next_billing_date")
    finance_totals = {}
    def empty_row(currency):
        return {"currency": currency, "contracts": Decimal("0"), "issued": Decimal("0"), "collections": Decimal("0"), "fees": Decimal("0"), "expenses": Decimal("0")}
    for rows, key in [(contracts, "contracts"), (issued, "issued"), (expenses, "expenses")]:
        for item in rows:
            finance_totals.setdefault(item["currency"], empty_row(item["currency"]))[key] = item["total"] or Decimal("0")
    for currency in set(collections) | set(fees):
        finance_totals.setdefault(currency, empty_row(currency))
        finance_totals[currency]["collections"] = collections.get(currency, Decimal("0"))
        finance_totals[currency]["fees"] = fees.get(currency, Decimal("0"))
    return render(request, "workspace/finance.html", {
        "finance_rows": [finance_totals[key] for key in sorted(finance_totals)],
        "invoices": Invoice.objects.select_related("project__agreement__quote_version__quote__opportunity").order_by("-created_at"),
        "payments": [{"payment": item, "allocation_form": PaymentAllocationForm(payment=item)} for item in payments], "payment_form": PaymentReceiveForm(), "expense_form": ExpenseForm(),
        "renewals": renewals,
        "today": timezone.localdate(),
    })


@login_required
def insights(request):
    """Show descriptive business measures for an owner-selected date window."""
    today = timezone.localdate()
    default_start = today - timedelta(days=89)
    start = default_start
    end = today
    errors = []
    for key, default in (("start", default_start), ("end", today)):
        raw = request.GET.get(key)
        if not raw:
            continue
        try:
            parsed = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            errors.append(f"{key.title()} date must use YYYY-MM-DD.")
            continue
        if key == "start":
            start = parsed
        else:
            end = parsed
    if start > end:
        errors.append("Start date must be on or before end date.")
        start, end = default_start, today
    data = build_business_insights(start, end)
    finance = data["finance"]
    currencies = set()
    for values in [finance["agreed"], finance["issued"], finance["receipts"], finance["refunds"], finance["fees"], finance["expenses"], finance["outstanding"], finance["overdue"]]:
        currencies.update(values)
    finance_rows = []
    for currency in sorted(currencies):
        row = {key: finance[key].get(currency, Decimal("0.00")) for key in ["agreed", "issued", "receipts", "refunds", "fees", "expenses", "outstanding", "overdue"]}
        row["currency"] = currency
        row["net_cash"] = row["receipts"] - row["refunds"] - row["fees"] - row["expenses"]
        finance_rows.append(row)
    recurring_rows = [dict(currency=currency, **values) for currency, values in data["recurring"].items()]
    repeat_rows = [dict(currency=currency, total=amount) for currency, amount in finance["repeat_client_revenue"].items()]
    effective_rows = [
        {"currency": currency, "hours": hours, "rate": finance["effective_hourly"].get(currency)}
        for currency, hours in finance["work_hours"].items()
    ]
    return render(request, "workspace/insights.html", {
        "insights": data,
        "date_errors": errors,
        "finance_rows": finance_rows,
        "recurring_rows": recurring_rows,
        "repeat_rows": repeat_rows,
        "effective_rows": effective_rows,
    })


@login_required
@require_POST
def payment_add(request):
    form = PaymentReceiveForm(request.POST)
    if form.is_valid():
        try:
            payment = record_payment(form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        except IntegrityError:
            messages.error(request, "That receipt reference is already recorded. Check the bank or payment record before retrying.")
        else:
            messages.success(request, f"Actual receipt {payment.amount} {payment.currency} recorded on {payment.received_on:%d %b %Y}.")
            return redirect("finance")
    else:
        _show_form_errors(request, form, "Review the actual receipt fields and currency allocation.")
    return redirect("finance")


@login_required
@require_POST
def payment_allocate(request, payment_pk):
    payment = get_object_or_404(Payment, pk=payment_pk)
    form = PaymentAllocationForm(request.POST, payment=payment)
    if form.is_valid():
        try:
            allocation = allocate_payment(payment, form.cleaned_data["invoice"], form.cleaned_data["amount"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, f"Allocated {allocation.amount} {payment.currency} to invoice {allocation.invoice.invoice_number}.")
            return redirect("finance")
    else:
        _show_form_errors(request, form, "Review the receipt allocation and currency.")
    return redirect("finance")


@login_required
@require_POST
def payment_refund(request, invoice_pk):
    invoice = get_object_or_404(Invoice, pk=invoice_pk)
    form = PaymentReversalForm(request.POST, invoice=invoice)
    if form.is_valid():
        data = form.cleaned_data
        try:
            record_payment_reversal(data["allocation"], amount=data["amount"], reason=data["reason"], reference=data["reference"], reversed_on=data["reversed_on"])
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        else:
            messages.success(request, "Refund recorded against the actual receipt. The invoice balance was restored.")
            return redirect("invoice_detail", invoice_pk=invoice.pk)
    else:
        _show_form_errors(request, form, "Review the refund amount and reason.")
    return redirect("invoice_detail", invoice_pk=invoice.pk)


@login_required
@require_POST
def invoice_credit_note(request, invoice_pk):
    invoice = get_object_or_404(Invoice, pk=invoice_pk)
    form = CreditNoteForm(request.POST)
    if form.is_valid():
        try:
            issue_credit_note(invoice, **form.cleaned_data)
        except ValidationError as exc:
            for error in _errors(exc):
                messages.error(request, error)
        except IntegrityError:
            messages.error(request, "That credit note reference is already recorded.")
        else:
            messages.success(request, "Credit note draft saved. Review and finalize its PDF, then record issue evidence; no cash refund is implied.")
            return redirect("invoice_detail", invoice_pk=invoice.pk)
    else:
        _show_form_errors(request, form, "Review the credit note amount, reason and date.")
    return redirect("invoice_detail", invoice_pk=invoice.pk)


@login_required
@require_POST
def credit_note_issue(request, credit_note_pk):
    note = get_object_or_404(CreditNote.objects.select_related("invoice"), pk=credit_note_pk)
    form = CreditNoteIssueForm(request.POST, credit_note=note)
    if not form.is_valid():
        _show_form_errors(request, form, "Select the finalized credit note PDF and record its actual issue evidence.")
        return redirect("invoice_detail", invoice_pk=note.invoice_id)
    profile = OwnerProfile.objects.filter(user=request.user).first()
    try:
        finalize_credit_note_issue(
            note, document=form.cleaned_data["document"], evidence=form.cleaned_data["evidence"],
            external_reference=form.cleaned_data["external_reference"], owner_profile=profile,
        )
    except ValidationError as exc:
        for error in _errors(exc):
            messages.error(request, error)
    else:
        messages.success(request, "Credit note issued against the exact finalized PDF. No cash refund was recorded.")
    return redirect("invoice_detail", invoice_pk=note.invoice_id)


@login_required
@require_POST
def expense_add(request):
    form = ExpenseForm(request.POST)
    if form.is_valid():
        form.save()
        messages.success(request, "Business expense recorded separately from invoice revenue and cash receipts.")
    else:
        _show_form_errors(request, form, "Review the expense fields and currency.")
    return redirect("finance")
