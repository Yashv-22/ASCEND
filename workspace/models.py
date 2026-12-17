from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone
from datetime import timedelta


currency_validator = RegexValidator(r"^[A-Z]{3}$", "Use a three-letter ISO currency code.")


def default_discovery_ranking_weights():
    return {
        "buying_signal": 15, "service_alignment": 20, "contract_fit": 15,
        "freshness": 10, "geography": 5, "communication_channel": 10,
        "urgency": 5, "compensation": 7, "scope_clarity": 7,
        "recurring_potential": 2, "delivery_capacity": 2, "risk_indicator": 2,
    }


def default_discovery_rejection_filters():
    return ["employment_only", "freelancer_self_promotion", "irrelevant"]


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Service(TimeStampedModel):
    code = models.CharField(max_length=3, unique=True)
    name = models.CharField(max_length=140)
    category = models.CharField(max_length=80)
    capabilities = models.TextField(blank=True)
    client_value = models.TextField(blank=True)
    deliverables = models.TextField(blank=True)
    exclusions = models.TextField(blank=True)
    assumptions = models.TextField(blank=True)
    discovery_questions = models.TextField(blank=True)
    search_terms = models.TextField(blank=True, help_text="Comma-separated terms used for transparent keyword matching.")
    source_file = models.CharField(max_length=255, blank=True)
    source_page = models.PositiveSmallIntegerField(null=True, blank=True)
    estimated_hours_min = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    estimated_hours_max = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    minimum_rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, validators=[currency_validator], blank=True)
    version = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} · {self.name}"


class ReferenceDocument(TimeStampedModel):
    filename = models.CharField(max_length=255, unique=True)
    sha256 = models.CharField(max_length=64)
    page_count = models.PositiveSmallIntegerField(default=0)
    imported_at = models.DateTimeField(default=timezone.now)
    extraction_status = models.CharField(max_length=32, default="text_extracted")
    notes = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["filename"]


class ReferencePage(models.Model):
    document = models.ForeignKey(ReferenceDocument, on_delete=models.CASCADE, related_name="pages")
    page_number = models.PositiveSmallIntegerField()
    text = models.TextField(blank=True)

    class Meta:
        ordering = ["document__filename", "page_number"]
        constraints = [
            models.UniqueConstraint(fields=["document", "page_number"], name="unique_reference_page_number")
        ]


class ServiceVersion(models.Model):
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    snapshot = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-version"]
        constraints = [models.UniqueConstraint(fields=["service", "version"], name="unique_service_version")]


class CapabilityClaim(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Needs owner review"
        APPROVED = "approved", "Approved for outreach"
        RETIRED = "retired", "Retired"

    text = models.CharField(max_length=500)
    source_document = models.ForeignKey(
        ReferenceDocument, null=True, blank=True, on_delete=models.SET_NULL, related_name="claims"
    )
    source_file = models.CharField(max_length=255, blank=True)
    source_page = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    allowed_audience = models.CharField(max_length=120, blank=True)
    review_note = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["status", "text"]


class SearchPack(TimeStampedModel):
    name = models.CharField(max_length=120, unique=True)
    source_label = models.CharField(max_length=100, default="Manual web search")
    query = models.CharField(max_length=600)
    geography = models.CharField(max_length=100, blank=True)
    language = models.CharField(max_length=60, blank=True)
    freshness_days = models.PositiveSmallIntegerField(null=True, blank=True)
    negative_terms = models.CharField(max_length=300, blank=True)
    services = models.ManyToManyField(Service, blank=True, related_name="search_packs")
    active = models.BooleanField(default=True)
    last_checked = models.DateTimeField(null=True, blank=True)
    last_check_note = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class DiscoverySourceConfig(TimeStampedModel):
    class Category(models.TextChoices):
        MANUAL = "manual", "Manual capture"
        LOCAL_IMPORT = "local_import", "Local file import"
        PUBLIC_API = "public_api", "Public API"
        RSS_ATOM = "rss_atom", "RSS / Atom feed"
        EMAIL_FILE = "email_file", "Owner-selected email file"

    class PermissionStatus(models.TextChoices):
        NOT_REQUIRED = "not_required", "No network permission required"
        REVIEW_REQUIRED = "review_required", "Permission review required"
        VERIFIED = "verified", "Owner recorded permission evidence"
        BLOCKED = "blocked", "Not permitted / disabled"

    adapter_key = models.SlugField(max_length=48, unique=True)
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=16, choices=Category.choices)
    official_docs_url = models.URLField(max_length=500, blank=True)
    policy_url = models.URLField(max_length=500, blank=True)
    acquisition_method = models.CharField(max_length=240)
    authentication_requirements = models.CharField(max_length=160, blank=True)
    financial_cost = models.CharField(max_length=120, default="No paid dependency")
    request_limits = models.CharField(max_length=300, blank=True)
    data_retention_constraints = models.CharField(max_length=300, blank=True)
    last_policy_verified = models.DateField(null=True, blank=True)
    policy_review_notes = models.TextField(blank=True)
    permission_status = models.CharField(max_length=16, choices=PermissionStatus.choices, default=PermissionStatus.REVIEW_REQUIRED)
    permission_evidence = models.TextField(blank=True)
    enabled = models.BooleanField(default=False)
    allowed_domains = models.JSONField(default=list, blank=True)
    configuration = models.JSONField(default=dict, blank=True)
    max_items_per_run = models.PositiveSmallIntegerField(default=100)
    minimum_interval_seconds = models.PositiveSmallIntegerField(default=60)
    timeout_seconds = models.PositiveSmallIntegerField(default=8)
    stale_after_days = models.PositiveSmallIntegerField(default=30)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_failure = models.CharField(max_length=300, blank=True)
    cursor = models.CharField(max_length=240, blank=True)
    etag = models.CharField(max_length=300, blank=True)
    last_modified = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["category", "name"]

    @property
    def requires_network_permission(self):
        return self.category in {self.Category.PUBLIC_API, self.Category.RSS_ATOM}

    def __str__(self):
        return self.name


class DiscoveryRun(TimeStampedModel):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        PARTIAL = "partial", "Completed with row errors"
        FAILED = "failed", "Failed"
        NOT_MODIFIED = "not_modified", "No new items"
        SKIPPED = "skipped", "Skipped by policy or schedule"

    source = models.ForeignKey(DiscoverySourceConfig, on_delete=models.PROTECT, related_name="runs")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING, db_index=True)
    run_mode = models.CharField(max_length=16, default="manual")
    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    items_seen = models.PositiveIntegerField(default=0)
    items_added = models.PositiveIntegerField(default=0)
    duplicates_skipped = models.PositiveIntegerField(default=0)
    row_errors = models.PositiveIntegerField(default=0)
    diagnostics = models.JSONField(default=dict, blank=True)
    error_summary = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-started_at", "-pk"]
        indexes = [models.Index(fields=["source", "started_at"], name="discovery_run_source_idx")]


class DiscoveryItem(TimeStampedModel):
    class EngagementType(models.TextChoices):
        UNKNOWN = "unknown", "Unknown / needs review"
        FREELANCE = "freelance_requirement", "Explicit freelance requirement"
        CONTRACT = "contract_development", "Contract development requirement"
        AGENCY = "agency_subcontract", "Agency subcontracting opportunity"
        TRAINING = "technical_training", "Technical training requirement"
        DIRECT = "direct_prospect", "Potential direct business prospect"
        EXISTING_RELATIONSHIP = "existing_relationship", "Existing relationship"
        REFERRAL = "warm_referral", "Referral"
        EMPLOYMENT = "employment_only", "Employment-only opportunity"
        SELF_PROMOTION = "freelancer_self_promotion", "Freelancer advertising own availability"
        IRRELEVANT = "irrelevant", "Irrelevant content"

    class ReviewStatus(models.TextChoices):
        NEW = "new", "Unreviewed"
        SHORTLISTED = "shortlisted", "Shortlisted"
        INVESTIGATE = "investigate", "Investigate"
        REJECTED = "rejected", "Rejected"
        DUPLICATE = "duplicate", "Duplicate suggestion"
        PROMOTED = "promoted", "Promoted to pipeline"
        ARCHIVED = "archived", "Archived"

    source = models.ForeignKey(DiscoverySourceConfig, null=True, blank=True, on_delete=models.PROTECT, related_name="items")
    run = models.ForeignKey(DiscoveryRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="items")
    source_label_snapshot = models.CharField(max_length=120, blank=True)
    source_record_id = models.CharField(max_length=200, blank=True)
    source_url = models.URLField(max_length=1000, blank=True)
    normalized_url = models.CharField(max_length=1000, blank=True, db_index=True)
    title = models.CharField(max_length=220)
    company_hint = models.CharField(max_length=200, blank=True)
    original_text = models.TextField(blank=True)
    published_at = models.DateTimeField(null=True, blank=True, db_index=True)
    collected_at = models.DateTimeField(default=timezone.now, db_index=True)
    engagement_type = models.CharField(max_length=32, choices=EngagementType.choices, default=EngagementType.UNKNOWN)
    classification_basis = models.CharField(max_length=16, choices=[("unknown", "Unknown"), ("source", "Source explicitly states"), ("owner", "Owner reviewed")], default="unknown")
    technical_requirements = models.JSONField(default=list, blank=True)
    evidence_references = models.JSONField(default=list, blank=True)
    geographic_restriction = models.CharField(max_length=240, blank=True)
    compensation_evidence = models.CharField(max_length=400, blank=True)
    budget_min = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    budget_max = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    contact_channel = models.CharField(max_length=240, blank=True)
    contact_evidence = models.CharField(max_length=400, blank=True)
    review_status = models.CharField(max_length=16, choices=ReviewStatus.choices, default=ReviewStatus.NEW, db_index=True)
    rejection_reason = models.CharField(max_length=240, blank=True)
    owner_notes = models.TextField(blank=True)
    content_fingerprint = models.CharField(max_length=64, db_index=True)
    duplicate_note = models.CharField(max_length=240, blank=True)
    duplicate_of = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="duplicate_suggestions")
    promoted_opportunity = models.ForeignKey("Opportunity", null=True, blank=True, on_delete=models.SET_NULL, related_name="discovery_items")
    matching_opportunity = models.ForeignKey("Opportunity", null=True, blank=True, on_delete=models.SET_NULL, related_name="discovery_duplicate_suggestions")

    class Meta:
        ordering = ["-collected_at", "-pk"]
        indexes = [
            models.Index(fields=["review_status", "published_at"], name="discovery_item_review_idx"),
            models.Index(fields=["source", "collected_at"], name="discovery_item_source_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["source", "source_record_id"], condition=~models.Q(source_record_id=""), name="unique_discovery_source_record"),
            models.CheckConstraint(condition=models.Q(budget_min__isnull=True) | models.Q(budget_max__isnull=True) | models.Q(budget_min__lte=models.F("budget_max")), name="discovery_budget_range_valid"),
        ]

    @property
    def is_stale(self):
        if not self.published_at:
            return None
        days = self.source.stale_after_days if self.source_id else 30
        return self.published_at < timezone.now() - timedelta(days=days)

    def __str__(self):
        return self.title


class AcquisitionRankingConfig(TimeStampedModel):
    singleton_key = models.CharField(max_length=24, unique=True, default="default")
    minimum_score = models.PositiveSmallIntegerField(default=45, validators=[MinValueValidator(0), MaxValueValidator(100)])
    minimum_evidence_factors = models.PositiveSmallIntegerField(default=3, validators=[MinValueValidator(1), MaxValueValidator(12)])
    owner_region = models.CharField(max_length=100, blank=True)
    weekly_capacity_hours = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal("0.00")), MaxValueValidator(Decimal("168.00"))])
    daily_candidate_target = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    daily_manual_outreach_target = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    daily_qualification_target = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(100)])
    weights = models.JSONField(default=default_discovery_ranking_weights)
    excluded_engagement_types = models.JSONField(default=default_discovery_rejection_filters)

    def __str__(self):
        return "Acquisition ranking preferences"


class Company(TimeStampedModel):
    name = models.CharField(max_length=200, db_index=True)
    domain = models.CharField(max_length=253, blank=True)
    region = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Contact(TimeStampedModel):
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL, related_name="contacts")
    name = models.CharField(max_length=160, blank=True)
    role = models.CharField(max_length=120, blank=True)
    business_contact_method = models.CharField(max_length=240, blank=True)
    contact_evidence = models.CharField(max_length=400, blank=True)
    is_suppressed = models.BooleanField(default=False)
    suppression_reason = models.CharField(max_length=180, blank=True)

    def __str__(self):
        return self.name or self.business_contact_method or f"Contact {self.pk}"


class AgencyPartnership(TimeStampedModel):
    class Status(models.TextChoices):
        PROSPECT = "prospect", "Prospective partnership"
        RESEARCHING = "researching", "Researching fit"
        CONTACT_READY = "contact_ready", "Owner-reviewed contact available"
        CONTACTED = "contacted", "Manually contacted"
        REPLIED = "replied", "Reply received"
        DISCUSSION = "discussion", "Partnership discussion"
        PARTNERED = "partnered", "Partnership active"
        PAUSED = "paused", "Paused"
        DECLINED = "declined", "Declined / no fit"

    class DemandStatus(models.TextChoices):
        UNKNOWN = "unknown", "Subcontracting demand unknown"
        PROSPECTIVE = "prospective", "Prospective partner; demand unconfirmed"
        CONFIRMED = "confirmed", "Confirmed subcontracting requirement"
        NOT_SEEKING = "not_seeking", "Evidence says not currently seeking developers"
        EXPIRED = "expired", "Previously observed requirement; recheck"

    class DraftType(models.TextChoices):
        PARTNERSHIP = "partnership", "Prospective agency partnership introduction"
        REQUIREMENT = "requirement", "Response to confirmed subcontracting requirement"

    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="agency_partnership")
    website = models.URLField(max_length=1000, blank=True)
    research_source_url = models.URLField(max_length=1000, blank=True)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="agency_partnerships")
    promoted_opportunity = models.ForeignKey("Opportunity", null=True, blank=True, on_delete=models.SET_NULL, related_name="agency_partnerships")
    contact_evidence = models.CharField(max_length=400, blank=True)
    technology_alignment = models.TextField(blank=True)
    demand_status = models.CharField(max_length=16, choices=DemandStatus.choices, default=DemandStatus.UNKNOWN, db_index=True)
    demand_evidence = models.TextField(blank=True)
    demand_source_url = models.URLField(max_length=1000, blank=True)
    demand_verified_at = models.DateField(null=True, blank=True)
    recurring_work_potential = models.BooleanField(default=False)
    recurring_evidence = models.CharField(max_length=400, blank=True)
    next_action = models.CharField(max_length=200, blank=True)
    follow_up_at = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROSPECT, db_index=True)
    owner_notes = models.TextField(blank=True)
    suggested_services = models.ManyToManyField(Service, blank=True, related_name="agency_partnerships")
    portfolio_claims = models.ManyToManyField(CapabilityClaim, blank=True, related_name="agency_partnerships")

    class Meta:
        ordering = ["follow_up_at", "company__name"]

    def __str__(self):
        return f"Agency partnership: {self.company.name}"


class AgencyInteraction(TimeStampedModel):
    class Kind(models.TextChoices):
        RESEARCH = "research", "Research note"
        CONTACT_SENT = "contact_sent", "Manual contact recorded"
        REPLY = "reply", "Actual reply recorded"
        MEETING = "meeting", "Meeting / call"
        AGREEMENT = "agreement", "Partnership agreement note"
        NOTE = "note", "Owner note"

    partnership = models.ForeignKey(AgencyPartnership, on_delete=models.CASCADE, related_name="interactions")
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.NOTE)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    summary = models.CharField(max_length=280)
    evidence_reference = models.CharField(max_length=400, blank=True)
    source_url = models.URLField(max_length=1000, blank=True)

    class Meta:
        ordering = ["-occurred_at", "-pk"]


class AgencyOutreachDraft(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Manually marked sent"

    partnership = models.ForeignKey(AgencyPartnership, on_delete=models.CASCADE, related_name="outreach_drafts")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="agency_drafts")
    draft_type = models.CharField(max_length=16, choices=AgencyPartnership.DraftType.choices, default=AgencyPartnership.DraftType.PARTNERSHIP)
    subject = models.CharField(max_length=220, blank=True)
    body = models.TextField()
    claims = models.ManyToManyField(CapabilityClaim, blank=True, related_name="agency_drafts")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DRAFT, db_index=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    send_reference = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["-updated_at"]


class Opportunity(TimeStampedModel):
    class Kind(models.TextChoices):
        ACTIVE_REQUEST = "active_request", "Active paid request"
        AGENCY = "agency_prospect", "Agency / subcontracting prospect"
        DIRECT = "direct_prospect", "Direct business prospect"
        REFERRAL = "referral", "Warm referral"
        EXISTING = "existing_client", "Existing client"
        TRAINING = "training", "Technical training request"
        UNCLASSIFIED = "unclassified", "Needs classification"

    class Stage(models.TextChoices):
        INBOX = "inbox", "Inbox / review"
        RESEARCHING = "researching", "Researching"
        QUALIFIED = "qualified", "Qualified"
        CONTACT_READY = "contact_ready", "Contact-ready"
        CONTACTED = "contacted", "Contacted"
        REPLIED = "replied", "Replied"
        DISCOVERY = "discovery", "Discovery"
        PROPOSAL = "proposal_sent", "Proposal sent"
        NEGOTIATING = "negotiating", "Negotiating"
        WON = "won", "Won (written agreement recorded)"
        LOST = "lost", "Lost"
        PARKED = "parked", "Parked"
        DISQUALIFIED = "disqualified", "Disqualified"

    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.SET_NULL, related_name="opportunities")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="opportunities")
    title = models.CharField(max_length=220)
    kind = models.CharField(max_length=24, choices=Kind.choices, default=Kind.UNCLASSIFIED)
    requirement_summary = models.TextField()
    stage = models.CharField(max_length=20, choices=Stage.choices, default=Stage.INBOX, db_index=True)
    source_label = models.CharField(max_length=100, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    budget_min = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    budget_max = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, validators=[currency_validator], blank=True)
    engagement_type = models.CharField(max_length=30, blank=True)
    deadline = models.DateField(null=True, blank=True)
    next_action = models.CharField(max_length=200, blank=True)
    next_action_at = models.DateField(null=True, blank=True)
    archived = models.BooleanField(default=False)

    class Meta:
        ordering = ["-updated_at", "title"]
        indexes = [models.Index(fields=["stage", "archived", "updated_at"], name="opp_stage_archive_idx")]

    def __str__(self):
        return self.title


class Evidence(models.Model):
    class Kind(models.TextChoices):
        OBSERVED = "observed", "Observed source fact"
        OWNER_NOTE = "owner_note", "Owner-entered note"
        HYPOTHESIS = "hypothesis", "Hypothesis to verify"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="evidence")
    source_url = models.URLField(max_length=1000, blank=True)
    normalized_url = models.CharField(max_length=1000, blank=True, db_index=True)
    source_text = models.TextField()
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.OBSERVED)
    observed_at = models.DateTimeField(default=timezone.now)
    published_at = models.DateTimeField(null=True, blank=True)
    fingerprint = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        ordering = ["-observed_at", "id"]


class Activity(models.Model):
    class Kind(models.TextChoices):
        CAPTURED = "captured", "Captured"
        STAGE = "stage_changed", "Stage changed"
        DRAFT = "draft_created", "Draft created"
        SENT = "marked_sent", "Manually marked sent"
        REPLY = "reply_recorded", "Reply recorded"
        NOTE = "note_added", "Note added"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="activities")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    summary = models.CharField(max_length=280)
    details = models.TextField(blank=True)

    class Meta:
        ordering = ["-occurred_at", "-pk"]


class DiscoveryCall(TimeStampedModel):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="discovery_calls")
    scheduled_at = models.DateTimeField(db_index=True)
    preparation_notes = models.TextField(blank=True)
    outcome_summary = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SCHEDULED, db_index=True)

    class Meta:
        ordering = ["scheduled_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["opportunity", "scheduled_at"],
                condition=models.Q(status="scheduled"),
                name="unique_scheduled_discovery_call",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["scheduled", "completed", "cancelled"]),
                name="discovery_call_status_valid",
            ),
        ]


class OutreachTemplate(TimeStampedModel):
    name = models.CharField(max_length=120, unique=True)
    body = models.TextField()
    active = models.BooleanField(default=True)
    source_note = models.CharField(max_length=220, blank=True)

    class Meta:
        ordering = ["name"]


class OutreachDraft(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Manually marked sent"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="drafts")
    template = models.ForeignKey(OutreachTemplate, null=True, blank=True, on_delete=models.SET_NULL)
    subject = models.CharField(max_length=220, blank=True)
    body = models.TextField()
    claims = models.ManyToManyField(CapabilityClaim, blank=True, related_name="drafts")
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DRAFT, db_index=True)
    channel = models.CharField(max_length=60, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    send_note = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["-updated_at"]


class FollowUpTask(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        DONE = "done", "Completed"
        STOPPED = "stopped", "Stopped after reply / opt-out"
        SNOOZED = "snoozed", "Snoozed"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="followups")
    draft = models.ForeignKey(OutreachDraft, null=True, blank=True, on_delete=models.SET_NULL, related_name="followups")
    due_date = models.DateField(db_index=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    note = models.CharField(max_length=240, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_date", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["draft"], condition=models.Q(draft__isnull=False), name="unique_draft_followup")
        ]


class OwnerProfile(TimeStampedModel):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ascend_profile")
    display_name = models.CharField(max_length=120, blank=True)
    professional_title = models.CharField(max_length=160, blank=True)
    business_email = models.EmailField(blank=True)
    website = models.URLField(max_length=1000, blank=True)
    timezone_name = models.CharField(max_length=64, default="Asia/Kolkata")
    legal_name = models.CharField(max_length=180, blank=True)
    business_address = models.TextField(blank=True)
    tax_registration = models.CharField(max_length=80, blank=True)
    payment_instructions = models.TextField(blank=True)
    monthly_income_target = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    income_target_currency = models.CharField(max_length=3, validators=[currency_validator], blank=True)


class DiscoveryBrief(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        REVIEWED = "reviewed", "Reviewed with client"
        APPROVED = "approved", "Scope approved"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="discovery_briefs")
    version = models.PositiveIntegerField(default=1)
    questionnaire_version = models.CharField(max_length=24, default="1")
    answers = models.JSONField(default=dict, blank=True)
    client_wording = models.TextField(blank=True)
    owner_interpretation = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    approval_evidence = models.CharField(max_length=300, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-version"]
        constraints = [models.UniqueConstraint(fields=["opportunity", "version"], name="unique_brief_version")]


class Requirement(models.Model):
    class Priority(models.TextChoices):
        MUST = "must", "Must have"
        SHOULD = "should", "Should have"
        COULD = "could", "Could have"

    brief = models.ForeignKey(DiscoveryBrief, on_delete=models.CASCADE, related_name="requirements")
    requirement_id = models.CharField(max_length=24)
    description = models.CharField(max_length=500)
    priority = models.CharField(max_length=8, choices=Priority.choices, default=Priority.MUST)
    acceptance_criteria = models.TextField(blank=True)
    source_evidence = models.CharField(max_length=300, blank=True)
    test_method = models.CharField(max_length=240, blank=True)
    included_in_scope = models.BooleanField(default=True)

    class Meta:
        ordering = ["requirement_id"]
        constraints = [models.UniqueConstraint(fields=["brief", "requirement_id"], name="unique_brief_requirement_id")]


class CommercialQuote(TimeStampedModel):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        WON = "won", "Won"
        LOST = "lost", "Lost"
        WITHDRAWN = "withdrawn", "Withdrawn"

    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="quotes")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN, db_index=True)
    outcome_reason = models.CharField(max_length=300, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at"]


class QuoteVersion(TimeStampedModel):
    class Engagement(models.TextChoices):
        FIXED = "fixed", "Fixed scope"
        HOURLY = "hourly", "Hourly"
        DAY = "day", "Day rate"
        MILESTONE = "milestone", "Milestone-based"
        RETAINER = "retainer", "Monthly support / retainer"
        TRAINING = "training", "Technical training"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Manually marked sent"
        ACCEPTED = "accepted", "Accepted in written agreement"
        REJECTED = "rejected", "Rejected"
        SUPERSEDED = "superseded", "Revised by a later version"

    quote = models.ForeignKey(CommercialQuote, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    brief = models.ForeignKey(DiscoveryBrief, null=True, blank=True, on_delete=models.SET_NULL, related_name="quote_versions")
    services = models.ManyToManyField(Service, blank=True, related_name="quote_versions")
    engagement_model = models.CharField(max_length=12, choices=Engagement.choices, default=Engagement.FIXED)
    client_objective = models.TextField(blank=True)
    observed_problem = models.TextField(blank=True)
    approach = models.TextField(blank=True)
    deliverables = models.TextField(blank=True)
    acceptance_criteria = models.TextField(blank=True)
    timeline = models.CharField(max_length=240, blank=True)
    assumptions = models.TextField(blank=True)
    exclusions = models.TextField(blank=True)
    maintenance_terms = models.TextField(blank=True)
    currency = models.CharField(max_length=3, validators=[currency_validator], default="INR")
    billable_units = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    unit_label = models.CharField(max_length=24, default="hours")
    hours_per_unit = models.DecimalField(max_digits=6, decimal_places=2, default=1)
    preparation_hours = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    target_rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    estimate_range_note = models.CharField(max_length=240, blank=True)
    quote_amount_min = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    quote_amount_max = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    floor_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    floor_override_reason = models.CharField(max_length=240, blank=True)
    contingency_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    client_costs = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    client_costs_note = models.CharField(max_length=240, blank=True)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_basis_note = models.CharField(max_length=240, blank=True)
    estimated_fees = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fee_basis_note = models.CharField(max_length=240, blank=True)
    estimated_direct_costs = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    included_hours = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    excess_hourly_rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    training_sessions = models.PositiveSmallIntegerField(null=True, blank=True)
    training_session_hours = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    payment_schedule = models.TextField(blank=True)
    validity_until = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_reference = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["quote", "version"], name="unique_quote_version"),
            models.CheckConstraint(condition=models.Q(contingency_percent__gte=0, contingency_percent__lte=100), name="quote_contingency_percent_range"),
            models.CheckConstraint(condition=models.Q(discount_amount__gte=0, client_costs__gte=0, tax_amount__gte=0, estimated_fees__gte=0, estimated_direct_costs__gte=0), name="quote_nonnegative_money_inputs"),
            models.CheckConstraint(condition=(models.Q(quote_amount_min__isnull=True, quote_amount_max__isnull=True) | models.Q(quote_amount_min__gt=0, quote_amount_max__gte=models.F("quote_amount_min"))), name="quote_amount_range_valid"),
            models.CheckConstraint(condition=(models.Q(billable_units__isnull=True) | models.Q(billable_units__gt=0)), name="quote_positive_units_when_known"),
            models.CheckConstraint(condition=(models.Q(target_rate__isnull=True) | models.Q(target_rate__gt=0)), name="quote_positive_rate_when_known"),
            models.CheckConstraint(condition=models.Q(hours_per_unit__gt=0), name="quote_hours_per_unit_positive"),
        ]

    @property
    def labour_value(self):
        if self.billable_units is None or self.target_rate is None:
            return None
        return (self.billable_units * self.target_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def contingency_value(self):
        if self.labour_value is None:
            return None
        return (self.labour_value * self.contingency_percent / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    @property
    def subtotal(self):
        if self.billable_units is None or self.target_rate is None:
            return None
        return self.labour_value + self.contingency_value - self.discount_amount

    @property
    def quoted_total(self):
        if self.subtotal is None:
            return None
        return self.subtotal + self.client_costs + self.tax_amount

    @property
    def projected_net(self):
        if self.subtotal is None:
            return None
        return self.subtotal - self.estimated_fees - self.estimated_direct_costs

    @property
    def effective_hourly_rate(self):
        if self.projected_net is None or self.preparation_hours is None:
            return None
        if self.engagement_model == self.Engagement.HOURLY:
            delivery_hours = self.billable_units or 0
        elif self.engagement_model == self.Engagement.RETAINER:
            delivery_hours = self.included_hours or 0
        elif self.engagement_model == self.Engagement.TRAINING:
            delivery_hours = (self.billable_units or 0) * (self.training_session_hours or 0)
        else:
            delivery_hours = (self.billable_units or 0) * self.hours_per_unit
        hours = delivery_hours + self.preparation_hours
        return None if hours <= 0 else (self.projected_net / hours).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Agreement(TimeStampedModel):
    quote_version = models.OneToOneField(QuoteVersion, on_delete=models.PROTECT, related_name="agreement")
    reference = models.CharField(max_length=240)
    effective_date = models.DateField()
    approved_scope = models.TextField()
    payment_terms = models.TextField(blank=True)
    approval_evidence = models.CharField(max_length=300)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    scope_amount = models.DecimalField(max_digits=12, decimal_places=2)
    negotiated_amount_reason = models.CharField(max_length=240, blank=True)
    created_by_owner = models.BooleanField(default=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(scope_amount__gt=0), name="agreement_scope_amount_positive")]


class TrainingEngagement(TimeStampedModel):
    """Agreed session terms for a technical training project."""

    agreement = models.OneToOneField(Agreement, on_delete=models.PROTECT, related_name="training_engagement")
    curriculum_reference = models.TextField(blank=True)
    contracted_sessions = models.PositiveSmallIntegerField()
    reserved_contracted_sessions = models.PositiveSmallIntegerField(default=0)
    session_duration_minutes = models.PositiveSmallIntegerField()
    rate_per_session = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    rate_terms_confirmed = models.BooleanField(default=False)
    rate_reconciliation_evidence = models.TextField(blank=True)
    negotiated_discount_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    contracted_slot_amounts = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(contracted_sessions__gt=0), name="training_contract_sessions_positive"),
            models.CheckConstraint(condition=models.Q(reserved_contracted_sessions__lte=models.F("contracted_sessions")), name="training_reserved_within_contract"),
            models.CheckConstraint(condition=models.Q(session_duration_minutes__gt=0), name="training_duration_positive"),
            models.CheckConstraint(condition=models.Q(rate_per_session__gt=0), name="training_rate_positive"),
        ]

    @property
    def completed_contracted_sessions(self):
        return self.sessions.filter(status=TrainingSession.Status.COMPLETED, additional_approved=False).count()

    @property
    def remaining_contracted_sessions(self):
        return max(0, self.contracted_sessions - self.completed_contracted_sessions)


class TrainingSession(TimeStampedModel):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"
        RESCHEDULED = "rescheduled", "Rescheduled"

    engagement = models.ForeignKey(TrainingEngagement, on_delete=models.CASCADE, related_name="sessions")
    session_number = models.PositiveSmallIntegerField()
    contract_slot = models.PositiveSmallIntegerField(null=True, blank=True)
    rate_snapshot = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    billable_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency_snapshot = models.CharField(max_length=3, blank=True)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SCHEDULED, db_index=True)
    additional_approved = models.BooleanField(default=False)
    approval_evidence = models.CharField(max_length=300, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    actual_duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    preparation_hours = models.DecimalField(max_digits=7, decimal_places=2, default=Decimal("0.00"))
    owner_notes = models.TextField(blank=True)
    cancellation_reason = models.CharField(max_length=240, blank=True)
    rescheduled_from = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="rescheduled_to")

    class Meta:
        ordering = ["scheduled_at", "session_number", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["engagement", "session_number"], name="unique_training_session_number"),
            models.CheckConstraint(condition=models.Q(preparation_hours__gte=0), name="training_prep_hours_nonnegative"),
            models.CheckConstraint(condition=models.Q(actual_duration_minutes__isnull=True) | models.Q(actual_duration_minutes__gt=0), name="training_actual_duration_positive"),
            models.CheckConstraint(condition=models.Q(additional_approved=False) | ~models.Q(approval_evidence=""), name="training_extra_has_approval_evidence"),
            models.CheckConstraint(condition=~models.Q(status="completed") | (models.Q(completed_at__isnull=False) & models.Q(actual_duration_minutes__isnull=False)), name="training_completed_has_actuals"),
        ]


class Project(TimeStampedModel):
    class Status(models.TextChoices):
        NOT_STARTED = "not_started", "Not started"
        ACTIVE = "active", "Active"
        BLOCKED = "blocked", "Blocked"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    agreement = models.OneToOneField(Agreement, on_delete=models.PROTECT, related_name="project")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.NOT_STARTED, db_index=True)
    starts_on = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    blocker = models.TextField(blank=True)
    readiness_override_reason = models.CharField(max_length=300, blank=True)
    archive_note = models.TextField(blank=True)
    postmortem = models.TextField(blank=True)


class Milestone(TimeStampedModel):
    class Status(models.TextChoices):
        PLANNED = "planned", "Planned"
        ACTIVE = "active", "Active"
        BLOCKED = "blocked", "Blocked"
        SUBMITTED = "submitted", "Submitted for acceptance"
        ACCEPTED = "accepted", "Accepted"
        INVOICED = "invoiced", "Invoiced"
        PAID = "paid", "Paid"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="milestones")
    position = models.PositiveSmallIntegerField(default=1)
    title = models.CharField(max_length=180)
    deliverable = models.TextField()
    amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    acceptance_criteria = models.TextField(blank=True)
    dependencies = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLANNED, db_index=True)
    blocker = models.TextField(blank=True)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["project", "position"], name="unique_project_milestone_position"),
            models.CheckConstraint(condition=(models.Q(amount__isnull=True) | models.Q(amount__gte=0)), name="milestone_amount_nonnegative"),
        ]


class AcceptanceRecord(TimeStampedModel):
    class Result(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        CHANGES = "changes_requested", "Changes requested"

    milestone = models.ForeignKey(Milestone, on_delete=models.CASCADE, related_name="acceptance_records")
    result = models.CharField(max_length=20, choices=Result.choices)
    evidence = models.TextField()
    recorded_on = models.DateField(default=timezone.localdate)


class WorkLog(TimeStampedModel):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="work_logs")
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.SET_NULL, related_name="work_logs")
    worked_on = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=300)
    hours = models.DecimalField(max_digits=7, decimal_places=2)
    billable = models.BooleanField(default=True)
    approved = models.BooleanField(default=False)
    approval_evidence = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(hours__gt=0), name="worklog_hours_positive")]


class ChangeRequest(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SENT = "sent", "Manually marked sent"
        APPROVED = "approved", "Client approval recorded"
        REJECTED = "rejected", "Rejected"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="change_requests")
    quote_version = models.ForeignKey(QuoteVersion, null=True, blank=True, on_delete=models.PROTECT)
    title = models.CharField(max_length=180)
    description = models.TextField()
    schedule_impact = models.CharField(max_length=240, blank=True)
    price_impact = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    sent_reference = models.CharField(max_length=240, blank=True)
    approval_evidence = models.CharField(max_length=300, blank=True)


class ChangeApplication(TimeStampedModel):
    """Immutable before/after record for one explicit application of an approved change."""

    change_request = models.OneToOneField(ChangeRequest, on_delete=models.PROTECT, related_name="application")
    application_reference = models.CharField(max_length=300)
    applied_at = models.DateTimeField(default=timezone.now, db_index=True)
    before_snapshot = models.JSONField()
    after_snapshot = models.JSONField(default=dict, blank=True)


class FutureInvoiceScheduleItem(TimeStampedModel):
    class Status(models.TextChoices):
        PLANNED = "planned", "Planned"
        SUPERSEDED = "superseded", "Superseded by an applied change"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="future_invoice_schedule")
    planned_on = models.DateField()
    description = models.CharField(max_length=240)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.PROTECT, related_name="future_invoice_schedule")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PLANNED, db_index=True)
    source_application = models.ForeignKey(ChangeApplication, null=True, blank=True, on_delete=models.PROTECT, related_name="invoice_schedule_items")

    class Meta:
        ordering = ["planned_on", "pk"]
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="future_invoice_schedule_amount_positive")]


class InvoiceSequence(models.Model):
    next_number = models.PositiveIntegerField(default=1)


class Invoice(TimeStampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ISSUED = "issued", "Issued"
        VOID = "void", "Void"

    invoice_number = models.CharField(max_length=40, unique=True)
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="invoices")
    milestone = models.ForeignKey(Milestone, null=True, blank=True, on_delete=models.PROTECT, related_name="invoices")
    client_name_snapshot = models.CharField(max_length=200)
    client_address_snapshot = models.TextField(blank=True)
    owner_name_snapshot = models.CharField(max_length=180, blank=True)
    owner_address_snapshot = models.TextField(blank=True)
    owner_tax_registration_snapshot = models.CharField(max_length=80, blank=True)
    payment_instructions_snapshot = models.TextField(blank=True)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_basis_note = models.CharField(max_length=240, blank=True)
    total = models.DecimalField(max_digits=12, decimal_places=2)
    issue_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DRAFT, db_index=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["-created_at", "invoice_number"]
        constraints = [
            models.CheckConstraint(condition=models.Q(subtotal__gte=0, tax_amount__gte=0, total__gte=0), name="invoice_nonnegative_amounts"),
            models.CheckConstraint(condition=models.Q(total=models.F("subtotal") + models.F("tax_amount")), name="invoice_total_matches_lines_and_tax"),
        ]

    @property
    def collected_amount(self):
        allocated = sum((allocation.amount for allocation in self.allocations.all()), Decimal("0.00"))
        reversed_amount = sum((reversal.amount for reversal in PaymentReversal.objects.filter(allocation__invoice=self)), Decimal("0.00"))
        return allocated - reversed_amount

    @property
    def balance_due(self):
        credits = sum((note.amount for note in self.credit_notes.filter(status=CreditNote.Status.ISSUED)), Decimal("0.00"))
        return self.total - credits - self.collected_amount

    @property
    def is_overdue(self):
        return self.status == self.Status.ISSUED and self.due_date is not None and self.due_date < timezone.localdate() and self.balance_due > 0


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    training_session = models.OneToOneField("TrainingSession", null=True, blank=True, on_delete=models.PROTECT, related_name="invoice_line")
    description = models.CharField(max_length=300)
    quantity = models.DecimalField(max_digits=8, decimal_places=2, default=1)
    unit_amount = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=12, decimal_places=2)


class WorkLogInvoiceAllocation(models.Model):
    work_log = models.ForeignKey(WorkLog, on_delete=models.PROTECT, related_name="invoice_allocations")
    invoice_line = models.ForeignKey(InvoiceLine, on_delete=models.PROTECT, related_name="worklog_allocations")
    hours = models.DecimalField(max_digits=7, decimal_places=2)
    allocated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["work_log", "invoice_line"], name="unique_worklog_invoice_line"),
            models.CheckConstraint(condition=models.Q(hours__gt=0), name="positive_worklog_invoice_hours"),
        ]


class Payment(TimeStampedModel):
    received_on = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    reference = models.CharField(max_length=120, unique=True, null=True, blank=True)
    method = models.CharField(max_length=60, blank=True)
    fees = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    note = models.CharField(max_length=240, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0, fees__gte=0), name="payment_positive_amount_nonnegative_fees"),
            models.CheckConstraint(condition=models.Q(fees__lte=models.F("amount")), name="payment_fees_not_over_amount"),
        ]

    @property
    def refunded_amount(self):
        return sum((item.amount for item in PaymentReversal.objects.filter(allocation__payment=self)), Decimal("0.00"))

    @property
    def net_amount(self):
        return self.amount - self.refunded_amount

    @property
    def unallocated_amount(self):
        allocated = sum((item.amount for item in self.allocations.all()), Decimal("0.00"))
        return self.amount - allocated


class PaymentAllocation(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="allocations")
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="allocations")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    allocated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["payment", "invoice"], name="unique_payment_invoice_allocation"),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_payment_allocation"),
        ]


class PaymentReversal(models.Model):
    allocation = models.ForeignKey(PaymentAllocation, on_delete=models.PROTECT, related_name="reversals")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reference = models.CharField(max_length=120, blank=True)
    reason = models.CharField(max_length=240)
    reversed_on = models.DateField(default=timezone.localdate)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="positive_payment_reversal")]


class CreditNote(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ISSUED = "issued", "Issued"
        VOID = "void", "Void"

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="credit_notes")
    reference = models.CharField(max_length=120, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    reason = models.CharField(max_length=240)
    issued_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="credit_note_positive_amount")]


class Expense(TimeStampedModel):
    spent_on = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=200)
    category = models.CharField(max_length=80, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.SET_NULL, related_name="expenses")
    receipt_reference = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name="expense_positive_amount")]


class RecurringEngagement(TimeStampedModel):
    CADENCE_MONTHLY = "monthly"
    CADENCE_QUARTERLY = "quarterly"
    CADENCE_ANNUAL = "annual"
    CADENCE_CHOICES = [
        (CADENCE_MONTHLY, "Monthly"),
        (CADENCE_QUARTERLY, "Quarterly"),
        (CADENCE_ANNUAL, "Annually"),
    ]

    agreement = models.OneToOneField(Agreement, on_delete=models.PROTECT, related_name="recurring_engagement")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, validators=[currency_validator])
    cadence = models.CharField(max_length=12, choices=CADENCE_CHOICES, default=CADENCE_MONTHLY)
    included_hours = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    excess_hourly_rate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    next_billing_date = models.DateField()
    renewal_date = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)


class RecurringInvoiceDraft(TimeStampedModel):
    recurring_engagement = models.ForeignKey(RecurringEngagement, on_delete=models.PROTECT, related_name="drafts")
    scheduled_for = models.DateField()
    amount_snapshot = models.DecimalField(max_digits=12, decimal_places=2)
    currency_snapshot = models.CharField(max_length=3, validators=[currency_validator])
    invoice = models.OneToOneField(Invoice, on_delete=models.PROTECT, related_name="recurring_draft")

    class Meta:
        ordering = ["scheduled_for", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["recurring_engagement", "scheduled_for"], name="unique_recurring_draft_schedule"),
            models.CheckConstraint(condition=models.Q(amount_snapshot__gt=0), name="recurring_draft_amount_positive"),
        ]


class FinalizedDocument(TimeStampedModel):
    """Immutable local PDF bytes and the exact safe source snapshot used to create them."""

    class Type(models.TextChoices):
        QUESTIONNAIRE = "questionnaire", "Client questionnaire"
        PROPOSAL = "proposal", "Project proposal"
        QUOTATION = "quotation", "Formal quotation"
        STATEMENT_OF_WORK = "statement_of_work", "Statement of work"
        SCOPE_AMENDMENT = "scope_amendment", "Scope amendment"
        HANDOVER = "handover", "Project handover"
        INVOICE = "invoice", "Invoice"
        CREDIT_NOTE = "credit_note", "Credit note"
        PAYMENT_RECEIPT = "payment_receipt", "Payment receipt"

    document_type = models.CharField(max_length=24, choices=Type.choices, db_index=True)
    document_reference = models.CharField(max_length=48, unique=True)
    revision = models.PositiveIntegerField()
    source_content_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    source_object_id = models.PositiveBigIntegerField()
    source_object = GenericForeignKey("source_content_type", "source_object_id")
    source_snapshot = models.JSONField()
    source_snapshot_sha256 = models.CharField(max_length=64)
    pdf_content = models.BinaryField()
    pdf_sha256 = models.CharField(max_length=64)
    issued_at = models.DateTimeField(null=True, blank=True, help_text="Only set when the source record independently records issue/send status.")

    class Meta:
        ordering = ["document_type", "source_content_type_id", "source_object_id", "revision"]
        constraints = [
            models.UniqueConstraint(fields=["document_type", "source_content_type", "source_object_id", "revision"], name="unique_document_source_revision"),
            models.UniqueConstraint(fields=["document_type", "source_content_type", "source_object_id", "source_snapshot_sha256"], name="unique_document_source_snapshot"),
            models.CheckConstraint(condition=models.Q(revision__gt=0), name="finalized_document_revision_positive"),
        ]

    def save(self, *args, **kwargs):
        if self.pk and not self._state.adding and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Finalized document snapshots are immutable; create a new revision instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Finalized document snapshots cannot be deleted from the application.")


class DocumentLifecycleEvent(TimeStampedModel):
    """Owner-recorded use of an immutable PDF, linked to its exact content hash."""

    class Kind(models.TextChoices):
        ISSUED = "issued", "Issued"
        SENT = "sent", "Manually sent"
        ACCEPTED = "accepted", "Client acceptance recorded"
        SUPERSEDED = "superseded", "Superseded by a later revision"

    document = models.ForeignKey(FinalizedDocument, on_delete=models.PROTECT, related_name="lifecycle_events")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    document_sha256 = models.CharField(max_length=64)
    evidence = models.TextField()
    external_reference = models.CharField(max_length=240, blank=True)
    related_document = models.ForeignKey(FinalizedDocument, null=True, blank=True, on_delete=models.PROTECT, related_name="supersession_events")
    event_key = models.CharField(max_length=64, unique=True)

    class Meta:
        ordering = ["occurred_at", "pk"]

    def save(self, *args, **kwargs):
        if self.pk and not self._state.adding and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Document lifecycle events are immutable; add a correction event with evidence.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Document lifecycle history cannot be deleted from the application.")


