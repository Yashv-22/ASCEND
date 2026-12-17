from django import forms
from decimal import Decimal
import re
from urllib.parse import urlsplit
from django.core.exceptions import ValidationError
from django.db.models import F
from django.utils import timezone

from .models import (
    AgencyInteraction,
    AgencyOutreachDraft,
    AgencyPartnership,
    CapabilityClaim,
    AcceptanceRecord,
    ChangeRequest,
    Contact,
    Company,
    CommercialQuote,
    DiscoveryBrief,
    DiscoveryCall,
    DiscoveryItem,
    AcquisitionRankingConfig,
    DiscoverySourceConfig,
    Expense,
    FinalizedDocument,
    DocumentLifecycleEvent,
    Invoice,
    Milestone,
    Opportunity,
    Payment,
    PaymentAllocation,
    PaymentReversal,
    Project,
    OutreachDraft,
    OutreachTemplate,
    OwnerProfile,
    QuoteVersion,
    Requirement,
    RecurringEngagement,
    SearchPack,
    Service,
    TrainingEngagement,
    WorkLog,
)
from .services import normalize_url


class CaptureForm(forms.ModelForm):
    company_name = forms.CharField(max_length=200, required=False, label="Company or organization")
    contact_name = forms.CharField(max_length=160, required=False, label="Contact name (if known)")
    contact_role = forms.CharField(max_length=120, required=False, label="Contact role (if known)")
    business_contact_method = forms.CharField(max_length=240, required=False, label="Published business contact method (if known)")
    contact_evidence = forms.CharField(max_length=400, required=False, label="Where this contact method was published")
    source_url = forms.CharField(max_length=1000, required=False, label="Source URL")
    source_text = forms.CharField(
        max_length=6000,
        required=False,
        label="Source excerpt or owner research note",
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    published_date = forms.DateField(required=False, label="Source published date (if known)", widget=forms.DateInput(attrs={"type": "date"}))

    class Meta:
        model = Opportunity
        fields = [
            "title", "kind", "requirement_summary", "source_label", "published_at",
            "budget_min", "budget_max", "currency", "engagement_type", "deadline",
        ]
        widgets = {
            "requirement_summary": forms.Textarea(attrs={"rows": 4}),
            "published_at": forms.HiddenInput(),
            "deadline": forms.DateInput(attrs={"type": "date"}),
            "budget_min": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "budget_max": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
        }
        labels = {"kind": "Opportunity type", "requirement_summary": "What the source actually says", "source_label": "Source / channel label", "engagement_type": "Engagement model (if known)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields.pop("published_at")

    def clean(self):
        cleaned = super().clean()
        url = (cleaned.get("source_url") or "").strip()
        source_text = (cleaned.get("source_text") or "").strip()
        if not url and not source_text:
            raise ValidationError("Add a source URL or an owner-entered research note so this record has provenance.")
        if url:
            try:
                normalize_url(url)
            except ValidationError as exc:
                self.add_error("source_url", exc)
        if cleaned.get("business_contact_method") and not cleaned.get("contact_evidence"):
            self.add_error("contact_evidence", "Record where this business contact method was published.")
        low, high = cleaned.get("budget_min"), cleaned.get("budget_max")
        if low is not None and high is not None and low > high:
            self.add_error("budget_max", "Maximum budget must be at least the minimum.")
        if (low is not None or high is not None) and not cleaned.get("currency"):
            self.add_error("currency", "Set the currency when you enter a budget amount.")
        return cleaned


class CsvUploadForm(forms.Form):
    file = forms.FileField(label="CSV file")

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > 2 * 1024 * 1024:
            raise ValidationError("CSV uploads are limited to 2 MB.")
        if not upload.name.lower().endswith(".csv"):
            raise ValidationError("Choose a .csv file.")
        return upload


class DiscoveryImportForm(forms.Form):
    file = forms.FileField(label="CSV, JSON or owner-supplied email (.eml) file")

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > 2 * 1024 * 1024:
            raise ValidationError("Discovery imports are limited to 2 MB.")
        if not upload.name.lower().endswith((".csv", ".json", ".eml")):
            raise ValidationError("Choose a .csv, .json or .eml file.")
        return upload


class DiscoveryManualCaptureForm(forms.Form):
    title = forms.CharField(max_length=220, label="Opportunity title")
    company_hint = forms.CharField(max_length=200, required=False, label="Company or agency (if explicitly known)")
    source_url = forms.CharField(max_length=1000, required=False, label="Original source URL")
    original_text = forms.CharField(max_length=12000, required=False, label="Relevant excerpt or owner referral note", widget=forms.Textarea(attrs={"rows": 5}))
    engagement_type = forms.ChoiceField(choices=DiscoveryItem.EngagementType.choices, initial=DiscoveryItem.EngagementType.UNKNOWN, label="Owner-reviewed engagement type")
    published_at = forms.DateField(required=False, label="Publication date (if known)", widget=forms.DateInput(attrs={"type": "date"}))
    technical_requirements = forms.CharField(required=False, label="Technical requirements stated by the source (one per line)", widget=forms.Textarea(attrs={"rows": 3}))
    geographic_restriction = forms.CharField(max_length=240, required=False, label="Geographic restriction (if explicit)")
    compensation_evidence = forms.CharField(max_length=400, required=False, label="Compensation wording from the source")
    budget_min = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False, label="Explicit minimum budget")
    budget_max = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False, label="Explicit maximum budget")
    currency = forms.CharField(max_length=3, required=False, label="Currency code")
    contact_channel = forms.CharField(max_length=240, required=False, label="Published business contact channel")
    contact_evidence = forms.CharField(max_length=400, required=False, label="Where the contact channel was published")

    def clean(self):
        data = super().clean()
        source_url = (data.get("source_url") or "").strip()
        text = (data.get("original_text") or "").strip()
        if not source_url and not text:
            raise ValidationError("Add an original source URL or a referral / source excerpt.")
        if source_url:
            try:
                normalize_url(source_url)
            except ValidationError as exc:
                self.add_error("source_url", exc)
        low, high = data.get("budget_min"), data.get("budget_max")
        if low is not None and high is not None and low > high:
            self.add_error("budget_max", "Maximum budget must be at least the minimum.")
        currency = (data.get("currency") or "").strip().upper()
        if currency and not re.fullmatch(r"[A-Z]{3}", currency):
            self.add_error("currency", "Use a three-letter currency code.")
        if (low is not None or high is not None) and not currency:
            self.add_error("currency", "Set the currency when you enter a budget amount.")
        data["currency"] = currency
        if data.get("contact_channel") and not data.get("contact_evidence"):
            self.add_error("contact_evidence", "Record where this business contact channel was published.")
        requirements = [line.strip() for line in (data.get("technical_requirements") or "").splitlines() if line.strip()]
        if len(requirements) > 30 or any(len(item) > 240 for item in requirements):
            self.add_error("technical_requirements", "Use at most 30 requirements, each no longer than 240 characters.")
        data["_requirements"] = requirements
        return data

    def candidate(self):
        from .discovery_adapters.local import normalize_candidate
        data = self.cleaned_data
        candidate = normalize_candidate({
            "title": data["title"],
            "company_hint": data["company_hint"],
            "source_url": data["source_url"],
            "original_text": data["original_text"],
            "engagement_type": data["engagement_type"],
            "published_at": data["published_at"].isoformat() if data["published_at"] else "",
            "technical_requirements": data["_requirements"],
            "geographic_restriction": data["geographic_restriction"],
            "compensation_evidence": data["compensation_evidence"],
            "budget_min": data["budget_min"],
            "budget_max": data["budget_max"],
            "currency": data["currency"],
            "contact_channel": data["contact_channel"],
            "contact_evidence": data["contact_evidence"],
        })
        candidate["classification_basis"] = "owner" if data["engagement_type"] != DiscoveryItem.EngagementType.UNKNOWN else "unknown"
        return candidate


class QuickCaptureReviewForm(DiscoveryManualCaptureForm):
    confirm_classification = forms.BooleanField(
        required=False,
        label="I reviewed and confirm the engagement type selected above",
    )

    def clean(self):
        data = super().clean()
        if data.get("engagement_type") != DiscoveryItem.EngagementType.UNKNOWN and not data.get("confirm_classification"):
            self.add_error("confirm_classification", "Confirm the engagement type yourself, or leave it as Unknown.")
        return data


class QuickCapturePasteForm(forms.Form):
    pasted_content = forms.CharField(
        max_length=12000,
        label="Paste a public announcement, client requirement or agency information",
        widget=forms.Textarea(attrs={"rows": 10, "autocomplete": "off"}),
        help_text="ASCEND analyzes this text locally. It does not fetch links or infer missing budget, date, company or contact facts.",
    )


class DiscoveryRSSConfigForm(forms.Form):
    source_key = forms.SlugField(max_length=48, label="Unique source key", help_text="Use a stable identifier such as owner_rss_python_weekly.")
    source_name = forms.CharField(max_length=120, label="Source name")
    feed_url = forms.URLField(max_length=1000, label="RSS / Atom feed URL", widget=forms.URLInput(attrs={"placeholder": "https://publisher.example/feed.xml"}))
    official_docs_url = forms.URLField(max_length=500, label="Official feed documentation or publisher instructions")
    policy_url = forms.URLField(max_length=500, label="Applicable terms or usage policy")
    last_policy_verified = forms.DateField(label="Date you last reviewed the policy", widget=forms.DateInput(attrs={"type": "date"}))
    permission_evidence = forms.CharField(max_length=4000, label="Why this feed is permitted for this use", widget=forms.Textarea(attrs={"rows": 4}))
    minimum_interval_minutes = forms.IntegerField(min_value=1, max_value=1440, initial=60, label="Minimum polling interval (minutes)")
    freshness_days = forms.IntegerField(min_value=1, max_value=365, initial=30, label="Treat opportunities as stale after (days)")
    max_items_per_run = forms.IntegerField(min_value=1, max_value=100, initial=50, label="Maximum entries per run")
    enabled = forms.BooleanField(required=False, label="Enable owner-initiated polling")
    permission_confirmed = forms.BooleanField(required=False, label="I reviewed the cited policy and have permission for this read-only use")

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        initial = dict(kwargs.pop("initial", {}))
        if instance and instance.pk:
            config = instance.configuration or {}
            initial.setdefault("source_key", instance.adapter_key)
            initial.setdefault("source_name", instance.name)
            initial.setdefault("feed_url", config.get("feed_url", ""))
            initial.setdefault("official_docs_url", instance.official_docs_url)
            initial.setdefault("policy_url", instance.policy_url)
            initial.setdefault("last_policy_verified", instance.last_policy_verified)
            initial.setdefault("permission_evidence", instance.permission_evidence)
            initial.setdefault("minimum_interval_minutes", max(1, instance.minimum_interval_seconds // 60))
            initial.setdefault("freshness_days", instance.stale_after_days)
            initial.setdefault("max_items_per_run", instance.max_items_per_run)
            initial.setdefault("enabled", instance.enabled)
            initial.setdefault("permission_confirmed", instance.permission_status == DiscoverySourceConfig.PermissionStatus.VERIFIED)
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)

    def clean_source_key(self):
        value = self.cleaned_data["source_key"].strip().casefold()
        if self.instance and self.instance.pk and value != self.instance.adapter_key:
            raise ValidationError("An existing source key is fixed. Create a new source identity to change it.")
        if value != "owner_rss" and not value.startswith("owner_rss_"):
            raise ValidationError("RSS source keys must be owner_rss or begin with owner_rss_.")
        duplicates = DiscoverySourceConfig.objects.filter(adapter_key=value)
        if self.instance and self.instance.pk:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if duplicates.exists():
            raise ValidationError("That source key is already in use. Choose another unique key.")
        return value

    def clean_feed_url(self):
        value = self.cleaned_data["feed_url"].strip()
        parts = urlsplit(value)
        if parts.scheme.casefold() != "https" or not parts.hostname or parts.username or parts.password:
            raise ValidationError("Use an HTTPS feed URL without embedded credentials.")
        try:
            if parts.port not in (None, 443):
                raise ValidationError("Only the standard HTTPS port 443 is supported.")
        except ValueError as exc:
            raise ValidationError("The feed URL port is invalid.") from exc
        try:
            import ipaddress
            ipaddress.ip_address(parts.hostname)
        except ValueError:
            pass
        else:
            raise ValidationError("Configure a domain name rather than an IP address.")
        return value

    def clean(self):
        data = super().clean()
        if data.get("enabled") and not data.get("permission_confirmed"):
            self.add_error("permission_confirmed", "Record the owner permission attestation before enabling network polling.")
        if data.get("enabled") and not (data.get("permission_evidence") or "").strip():
            self.add_error("permission_evidence", "Describe the applicable permission evidence before enabling network polling.")
        for field in ("official_docs_url", "policy_url"):
            value = data.get(field)
            if value and urlsplit(value).scheme.casefold() != "https":
                self.add_error(field, "Use an HTTPS documentation or policy URL.")
        if data.get("last_policy_verified") and data["last_policy_verified"] > timezone.localdate():
            self.add_error("last_policy_verified", "The policy review date cannot be in the future.")
        return data

    def save(self):
        source = self.instance or DiscoverySourceConfig()
        old_feed_url = (source.configuration or {}).get("feed_url", "")
        if not source.pk:
            source.adapter_key = self.cleaned_data["source_key"]
        elif self.cleaned_data["source_key"] != source.adapter_key:
            raise ValidationError("An existing source key cannot be changed; create a new source identity instead.")
        parts = urlsplit(self.cleaned_data["feed_url"])
        host = parts.hostname.encode("idna").decode("ascii").casefold().rstrip(".")
        source.name = self.cleaned_data["source_name"].strip()
        source.category = DiscoverySourceConfig.Category.RSS_ATOM
        source.acquisition_method = "Owner-authorized, read-only HTTPS RSS / Atom polling"
        source.authentication_requirements = "No credentials accepted by ASCEND"
        source.financial_cost = "No paid dependency"
        source.request_limits = "Owner-configured interval; maximum 100 entries and 1 MB per response"
        source.data_retention_constraints = "Store only relevant excerpts and source identifiers; owner reviews freshness"
        source.official_docs_url = self.cleaned_data["official_docs_url"]
        source.policy_url = self.cleaned_data["policy_url"]
        source.last_policy_verified = self.cleaned_data["last_policy_verified"]
        source.policy_review_notes = "Owner-provided source policy details; ASCEND does not determine legal permission."
        source.permission_evidence = self.cleaned_data["permission_evidence"].strip() if self.cleaned_data["permission_confirmed"] else ""
        source.permission_status = (
            DiscoverySourceConfig.PermissionStatus.VERIFIED
            if self.cleaned_data["permission_confirmed"]
            else DiscoverySourceConfig.PermissionStatus.REVIEW_REQUIRED
        )
        source.enabled = bool(self.cleaned_data["enabled"] and self.cleaned_data["permission_confirmed"])
        source.allowed_domains = [host]
        source.configuration = {"feed_url": self.cleaned_data["feed_url"]}
        source.minimum_interval_seconds = self.cleaned_data["minimum_interval_minutes"] * 60
        source.max_items_per_run = self.cleaned_data["max_items_per_run"]
        source.stale_after_days = self.cleaned_data["freshness_days"]
        if old_feed_url and old_feed_url != self.cleaned_data["feed_url"]:
            source.cursor = ""
            source.etag = ""
            source.last_modified = ""
            source.last_run_at = None
            source.last_success_at = None
            source.last_failure_at = None
            source.last_failure = ""
        source.save()
        return source
        source.timeout_seconds = 8
        source.save()
        return source


class DiscoveryRankingConfigForm(forms.Form):
    minimum_score = forms.IntegerField(min_value=0, max_value=100, label="Minimum review score (0–100)")
    minimum_evidence_factors = forms.IntegerField(min_value=1, max_value=12, label="Minimum evidence-backed factors")
    owner_region = forms.CharField(max_length=100, required=False, label="Owner region for explicit eligibility checks")
    weekly_capacity_hours = forms.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=168, required=False, label="Owner weekly delivery capacity in hours")
    daily_candidate_target = forms.IntegerField(min_value=0, max_value=100, label="Daily new discovery candidate target (0 disables)")
    daily_manual_outreach_target = forms.IntegerField(min_value=0, max_value=100, label="Daily owner-reviewed manual outreach target (0 disables)")
    daily_qualification_target = forms.IntegerField(min_value=0, max_value=100, label="Daily owner qualification target (0 disables)")
    excluded_engagement_types = forms.MultipleChoiceField(
        choices=[choice for choice in DiscoveryItem.EngagementType.choices if choice[0] != DiscoveryItem.EngagementType.UNKNOWN],
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Engagement types to filter out of recommendations",
    )
    WEIGHT_FIELDS = {
        "buying_signal": "Buying signal",
        "service_alignment": "Service alignment",
        "contract_fit": "Freelance / contract fit",
        "freshness": "Source freshness",
        "geography": "Geographic eligibility",
        "communication_channel": "Communication channel evidence",
        "urgency": "Explicit urgency",
        "compensation": "Compensation evidence",
        "scope_clarity": "Scope clarity",
        "recurring_potential": "Recurring work signal",
        "delivery_capacity": "Owner delivery capacity",
        "risk_indicator": "Commercial risk screen",
    }

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        initial = dict(kwargs.pop("initial", {}))
        initial.setdefault("minimum_score", instance.minimum_score)
        initial.setdefault("minimum_evidence_factors", instance.minimum_evidence_factors)
        initial.setdefault("owner_region", instance.owner_region)
        initial.setdefault("weekly_capacity_hours", instance.weekly_capacity_hours)
        initial.setdefault("daily_candidate_target", instance.daily_candidate_target)
        initial.setdefault("daily_manual_outreach_target", instance.daily_manual_outreach_target)
        initial.setdefault("daily_qualification_target", instance.daily_qualification_target)
        initial.setdefault("excluded_engagement_types", instance.excluded_engagement_types or [])
        for key in self.WEIGHT_FIELDS:
            initial.setdefault(f"weight_{key}", (instance.weights or {}).get(key, 0))
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        for key, label in self.WEIGHT_FIELDS.items():
            self.fields[f"weight_{key}"] = forms.IntegerField(min_value=0, max_value=100, label=f"{label} importance", help_text="Relative weight; all weights are normalized automatically.")

    def clean(self):
        data = super().clean()
        if not any(data.get(f"weight_{key}", 0) for key in self.WEIGHT_FIELDS):
            raise ValidationError("Give at least one ranking factor a non-zero weight.")
        return data

    def save(self):
        instance = self.instance
        instance.minimum_score = self.cleaned_data["minimum_score"]
        instance.minimum_evidence_factors = self.cleaned_data["minimum_evidence_factors"]
        instance.owner_region = self.cleaned_data["owner_region"].strip()
        instance.weekly_capacity_hours = self.cleaned_data["weekly_capacity_hours"]
        instance.daily_candidate_target = self.cleaned_data["daily_candidate_target"]
        instance.daily_manual_outreach_target = self.cleaned_data["daily_manual_outreach_target"]
        instance.daily_qualification_target = self.cleaned_data["daily_qualification_target"]
        instance.excluded_engagement_types = self.cleaned_data["excluded_engagement_types"]
        instance.weights = {key: self.cleaned_data[f"weight_{key}"] for key in self.WEIGHT_FIELDS}
        instance.save()
        return instance


class AgencyPartnershipForm(forms.ModelForm):
    company_name = forms.CharField(max_length=200, label="Agency name")
    contact_name = forms.CharField(max_length=160, required=False, label="Published business contact name")
    contact_role = forms.CharField(max_length=120, required=False, label="Contact role")
    contact_method = forms.CharField(max_length=240, required=False, label="Published business contact channel")

    class Meta:
        model = AgencyPartnership
        fields = [
            "website", "research_source_url", "contact_evidence", "technology_alignment",
            "demand_status", "demand_evidence", "demand_source_url", "demand_verified_at",
            "recurring_work_potential", "recurring_evidence", "suggested_services", "portfolio_claims",
            "status", "next_action", "follow_up_at", "owner_notes",
        ]
        widgets = {
            "technology_alignment": forms.Textarea(attrs={"rows": 3}),
            "demand_evidence": forms.Textarea(attrs={"rows": 4}),
            "demand_verified_at": forms.DateInput(attrs={"type": "date"}),
            "follow_up_at": forms.DateInput(attrs={"type": "date"}),
            "owner_notes": forms.Textarea(attrs={"rows": 3}),
            "suggested_services": forms.CheckboxSelectMultiple,
            "portfolio_claims": forms.CheckboxSelectMultiple,
        }
        labels = {
            "demand_status": "Subcontracting demand evidence status",
            "demand_evidence": "Observed subcontracting requirement wording",
            "demand_source_url": "Source for the demand evidence",
            "recurring_work_potential": "Potential for recurring collaboration (owner interpretation)",
            "suggested_services": "Suggested service combination",
            "portfolio_claims": "Approved professional evidence relevant to this agency",
        }

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        initial = dict(kwargs.pop("initial", {}))
        if instance and instance.pk:
            initial.setdefault("company_name", instance.company.name)
            initial.setdefault("contact_name", instance.contact.name if instance.contact_id else "")
            initial.setdefault("contact_role", instance.contact.role if instance.contact_id else "")
            initial.setdefault("contact_method", instance.contact.business_contact_method if instance.contact_id else "")
        kwargs["initial"] = initial
        super().__init__(*args, instance=instance, **kwargs)
        self.fields["suggested_services"].queryset = Service.objects.filter(active=True).order_by("code")
        self.fields["portfolio_claims"].queryset = CapabilityClaim.objects.filter(status=CapabilityClaim.Status.APPROVED).order_by("text")

    def clean(self):
        data = super().clean()
        company_name = (data.get("company_name") or "").strip()
        if not company_name:
            self.add_error("company_name", "Record the agency name from your research.")
        for field in ("website", "research_source_url", "demand_source_url"):
            value = data.get(field)
            if value:
                try:
                    normalize_url(value)
                except ValidationError as exc:
                    self.add_error(field, exc)
        if data.get("contact_method") and not data.get("contact_evidence"):
            self.add_error("contact_evidence", "Record where this published business contact channel was found.")
        if data.get("status") == AgencyPartnership.Status.CONTACT_READY and not (data.get("contact_method") and data.get("contact_evidence")):
            self.add_error("contact_method", "A contact-ready agency needs a published business channel and its evidence.")
        if data.get("demand_status") == AgencyPartnership.DemandStatus.CONFIRMED:
            if not (data.get("demand_evidence") or "").strip():
                self.add_error("demand_evidence", "Confirmed demand requires the source's explicit wording.")
            if not data.get("demand_source_url"):
                self.add_error("demand_source_url", "Confirmed demand requires an original source URL.")
            if not data.get("demand_verified_at"):
                self.add_error("demand_verified_at", "Record when the requirement was verified.")
        if data.get("demand_verified_at") and data["demand_verified_at"] > timezone.localdate():
            self.add_error("demand_verified_at", "The verification date cannot be in the future.")
        if data.get("recurring_work_potential") and not (data.get("recurring_evidence") or "").strip():
            self.add_error("recurring_evidence", "Record the basis for this owner interpretation.")
        return data


class AgencyInteractionForm(forms.ModelForm):
    kind = forms.ChoiceField(choices=[choice for choice in AgencyInteraction.Kind.choices if choice[0] != AgencyInteraction.Kind.CONTACT_SENT])

    class Meta:
        model = AgencyInteraction
        fields = ["kind", "summary", "evidence_reference", "source_url"]
        widgets = {"summary": forms.TextInput(attrs={"maxlength": 280})}

    def clean_source_url(self):
        value = (self.cleaned_data.get("source_url") or "").strip()
        if value:
            normalize_url(value)
        return value


class AgencyOutreachDraftForm(forms.ModelForm):
    review_confirmed = forms.BooleanField(required=True, label="I reviewed this message and every included claim for this agency")
    contact = forms.ModelChoiceField(queryset=Contact.objects.none(), required=False, label="Published contact channel to use if you manually send")
    claims = forms.ModelMultipleChoiceField(queryset=CapabilityClaim.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label="Approved professional claims to include")

    PARTNERSHIP_TEMPLATE = (
        "Hello,\n\nI’m reaching out to ask whether {{company_name}} works with independent software developers as delivery partners. "
        "I do not know whether you currently need additional support; I would welcome a brief conversation if this is relevant.\n\n"
        "{{approved_claims}}\n\nRegards,\n[Your name]"
    )
    REQUIREMENT_TEMPLATE = (
        "Hello,\n\nI saw your published subcontracting requirement: {{requirement_evidence}}. If it is still open, "
        "I’d be glad to discuss scope, timing and fit.\n\n{{approved_claims}}\n\nRegards,\n[Your name]"
    )

    class Meta:
        model = AgencyOutreachDraft
        fields = ["draft_type", "contact", "subject", "body", "claims"]
        widgets = {"body": forms.Textarea(attrs={"rows": 10})}

    def __init__(self, *args, partnership, instance=None, **kwargs):
        self.partnership = partnership
        initial = dict(kwargs.get("initial") or {})
        has_bound_data = bool(args and args[0] is not None) or kwargs.get("data") is not None
        if not has_bound_data and not (instance and instance.pk):
            draft_type = initial.get("draft_type", AgencyPartnership.DraftType.PARTNERSHIP)
            initial.setdefault("draft_type", draft_type)
            if draft_type == AgencyPartnership.DraftType.REQUIREMENT:
                initial.setdefault("subject", f"Response to subcontracting requirement — {partnership.company.name}")
                initial.setdefault("body", self.REQUIREMENT_TEMPLATE.replace("{{company_name}}", partnership.company.name).replace("{{requirement_evidence}}", partnership.demand_evidence or "[quote a short verified source requirement]"))
            else:
                initial.setdefault("subject", f"Software delivery partnership enquiry — {partnership.company.name}")
                initial.setdefault("body", self.PARTNERSHIP_TEMPLATE.replace("{{company_name}}", partnership.company.name))
            kwargs["initial"] = initial
        super().__init__(*args, instance=instance, **kwargs)
        contacts = Contact.objects.filter(company=partnership.company)
        if partnership.contact_id:
            contacts = contacts | Contact.objects.filter(pk=partnership.contact_id)
        self.fields["contact"].queryset = contacts.distinct().order_by("name", "business_contact_method")
        self.fields["claims"].queryset = CapabilityClaim.objects.filter(status=CapabilityClaim.Status.APPROVED).order_by("text")

    def clean(self):
        data = super().clean()
        contact = data.get("contact")
        if contact and contact.is_suppressed:
            self.add_error("contact", "This contact has opted out or is suppressed; no draft may be sent to them.")
        if data.get("draft_type") == AgencyPartnership.DraftType.REQUIREMENT and self.partnership.demand_status != AgencyPartnership.DemandStatus.CONFIRMED:
            self.add_error("draft_type", "Use the requirement response only after explicit subcontracting demand is confirmed with source evidence.")
        if contact and contact.business_contact_method and not (contact.contact_evidence or self.partnership.contact_evidence):
            self.add_error("contact", "This contact channel has no recorded publication evidence.")
        return data

    def save(self, commit=True):
        draft = super().save(commit=False)
        draft.partnership = self.partnership
        draft.reviewed_at = timezone.now()
        claim_text = "\n".join(claim.text for claim in self.cleaned_data.get("claims", []))
        draft.body = draft.body.replace("{{company_name}}", self.partnership.company.name)
        draft.body = draft.body.replace("{{approved_claims}}", claim_text)
        draft.body = draft.body.replace("{{requirement_evidence}}", self.partnership.demand_evidence)
        if commit:
            draft.save()
            self.save_m2m()
        return draft


class AgencyDraftSendForm(forms.Form):
    send_reference = forms.CharField(max_length=240, label="Where and when you actually sent this message")
    confirmed = forms.BooleanField(required=True, label="I manually sent this exact owner-reviewed draft")


class AgencyRequirementPromotionForm(forms.Form):
    stage = forms.ChoiceField(choices=[(Opportunity.Stage.RESEARCHING, "Promote for research"), (Opportunity.Stage.QUALIFIED, "Promote as owner-qualified")])
    confirmed = forms.BooleanField(required=True, label="I reviewed the confirmed agency requirement and explicitly promote it into the sales pipeline")


class DiscoveryItemReviewForm(forms.ModelForm):
    technical_requirements_text = forms.CharField(required=False, label="Technical requirements stated in the source (one per line)", widget=forms.Textarea(attrs={"rows": 4}))

    class Meta:
        model = DiscoveryItem
        fields = ["company_hint", "engagement_type", "geographic_restriction", "compensation_evidence", "budget_min", "budget_max", "currency", "contact_channel", "contact_evidence", "owner_notes"]
        widgets = {"owner_notes": forms.Textarea(attrs={"rows": 3}), "geographic_restriction": forms.Textarea(attrs={"rows": 2})}
        labels = {"engagement_type": "Owner-reviewed engagement type", "budget_min": "Explicit minimum budget", "budget_max": "Explicit maximum budget", "contact_channel": "Published business contact channel"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields["technical_requirements_text"].initial = "\n".join(self.instance.technical_requirements or [])

    def clean(self):
        data = super().clean()
        low, high = data.get("budget_min"), data.get("budget_max")
        if low is not None and high is not None and low > high:
            self.add_error("budget_max", "Maximum budget must be at least minimum budget.")
        if (low is not None or high is not None) and not data.get("currency"):
            self.add_error("currency", "Set the currency for an explicit budget amount.")
        if data.get("contact_channel") and not data.get("contact_evidence"):
            self.add_error("contact_evidence", "Record where this business contact channel was published for this purpose.")
        requirements = [line.strip() for line in data.get("technical_requirements_text", "").splitlines() if line.strip()]
        if len(requirements) > 30 or any(len(item) > 240 for item in requirements):
            self.add_error("technical_requirements_text", "Use at most 30 requirements, each no longer than 240 characters.")
        data["_technical_requirements"] = requirements
        return data

    def clean_currency(self):
        value = (self.cleaned_data.get("currency") or "").strip().upper()
        if value and not re.fullmatch(r"[A-Z]{3}", value):
            raise ValidationError("Enter a three-letter currency code.")
        return value

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.technical_requirements = self.cleaned_data.get("_technical_requirements", [])
        instance.classification_basis = "owner" if instance.engagement_type != DiscoveryItem.EngagementType.UNKNOWN else "unknown"
        if commit:
            instance.save()
        return instance


class DiscoveryStatusForm(forms.Form):
    review_status = forms.ChoiceField(choices=[
        (DiscoveryItem.ReviewStatus.SHORTLISTED, "Shortlist"),
        (DiscoveryItem.ReviewStatus.INVESTIGATE, "Investigate"),
        (DiscoveryItem.ReviewStatus.REJECTED, "Reject"),
        (DiscoveryItem.ReviewStatus.ARCHIVED, "Archive"),
    ])
    rejection_reason = forms.CharField(max_length=240, required=False, label="Rejection reason (required when rejecting)")
    confirmed = forms.BooleanField(required=True, label="I reviewed this item and confirm the selected disposition.")

    def clean(self):
        data = super().clean()
        if data.get("review_status") == DiscoveryItem.ReviewStatus.REJECTED and not data.get("rejection_reason", "").strip():
            self.add_error("rejection_reason", "Record a reason so rejected sources can be learned from.")
        return data


class DiscoveryPromotionForm(forms.Form):
    stage = forms.ChoiceField(choices=[(Opportunity.Stage.RESEARCHING, "Promote for research"), (Opportunity.Stage.QUALIFIED, "Promote as owner-qualified")], label="Pipeline stage")
    include_published_contact = forms.BooleanField(required=False, label="Create a contact from the published business channel and its evidence")
    confirmed = forms.BooleanField(required=True, label="I reviewed the source and am explicitly promoting this item to the sales pipeline.")


class DiscoveryMergeForm(forms.Form):
    duplicate_of = forms.ModelChoiceField(queryset=DiscoveryItem.objects.none(), label="Keep this discovery item")
    confirmed = forms.BooleanField(required=True, label="I compared the evidence and confirm these records refer to the same opportunity.")

    def __init__(self, *args, item=None, **kwargs):
        super().__init__(*args, **kwargs)
        if item and item.pk:
            self.fields["duplicate_of"].queryset = DiscoveryItem.objects.exclude(pk=item.pk).exclude(review_status=DiscoveryItem.ReviewStatus.DUPLICATE).order_by("-collected_at")[:250]


class StageChangeForm(forms.Form):
    stage = forms.ChoiceField(choices=Opportunity.Stage.choices, label="Move to stage")
    reason = forms.CharField(max_length=500, required=False, label="Reason / evidence note", widget=forms.Textarea(attrs={"rows": 2}))
    agreement_reference = forms.CharField(max_length=300, required=False, label="Written agreement or approved scope reference", help_text="Required before marking won.")


class SearchPackForm(forms.ModelForm):
    class Meta:
        model = SearchPack
        fields = ["name", "source_label", "query", "geography", "language", "freshness_days", "negative_terms", "services", "active"]
        widgets = {"query": forms.Textarea(attrs={"rows": 2}), "services": forms.CheckboxSelectMultiple()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["query"].help_text = "Keep the buying signal and engagement terms explicit (for example, freelance, contract, training or maintenance). Search runs only when you open the prepared Google link."
        self.fields["geography"].help_text = "Add the region or time-zone restriction you want in the manual search."
        self.fields["services"].help_text = "Selected catalogue services add a small set of their approved search terms to the manual query."


class SearchCheckForm(forms.Form):
    note = forms.CharField(max_length=250, required=False, label="What did you observe?", widget=forms.TextInput(attrs={"placeholder": "No result, relevant request, source blocked…"}))


class OutreachDraftForm(forms.ModelForm):
    class Meta:
        model = OutreachDraft
        fields = ["template", "subject", "body", "claims"]
        widgets = {"body": forms.Textarea(attrs={"rows": 12}), "claims": forms.CheckboxSelectMultiple()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["template"].queryset = OutreachTemplate.objects.filter(active=True)
        self.fields["claims"].queryset = CapabilityClaim.objects.filter(status=CapabilityClaim.Status.APPROVED)
        self.fields["template"].required = False
        self.fields["claims"].required = False

    def clean_claims(self):
        claims = self.cleaned_data.get("claims")
        if claims and claims.exclude(status=CapabilityClaim.Status.APPROVED).exists():
            raise ValidationError("Only owner-approved claims may appear in an outreach draft.")
        return claims


class MarkSentForm(forms.Form):
    channel = forms.CharField(max_length=60, label="Channel used", help_text="For example: marketplace inbox, published business email, or referral introduction.")
    note = forms.CharField(max_length=240, required=False, label="Send note (optional)")
    followup_business_days = forms.IntegerField(min_value=1, max_value=20, initial=3, label="Follow up in business days")
    confirmed = forms.BooleanField(
        required=True,
        label="I reviewed this draft, rechecked that the request is still open, and confirmed this channel is appropriate with no opt-out.",
    )


class ReplyForm(forms.Form):
    summary = forms.CharField(max_length=1000, label="What did they say?", widget=forms.Textarea(attrs={"rows": 3}))


class DiscoveryCallForm(forms.ModelForm):
    class Meta:
        model = DiscoveryCall
        fields = ["scheduled_at", "preparation_notes"]
        labels = {
            "scheduled_at": "Discovery call date and time",
            "preparation_notes": "Owner preparation notes (private)",
        }
        widgets = {
            "scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "preparation_notes": forms.Textarea(attrs={"rows": 3}),
        }
        help_texts = {
            "scheduled_at": "Enter the confirmed appointment time in your local timezone.",
            "preparation_notes": "Internal notes for your preparation; these are not shared with the client.",
        }

    def clean_scheduled_at(self):
        scheduled_at = self.cleaned_data["scheduled_at"]
        if scheduled_at <= timezone.now():
            raise ValidationError("Choose a future time. Record completed conversations in the opportunity activity history.")
        return scheduled_at


class DiscoveryCallStatusForm(forms.Form):
    status = forms.ChoiceField(choices=[
        (DiscoveryCall.Status.COMPLETED, "Completed"),
        (DiscoveryCall.Status.CANCELLED, "Cancelled"),
    ])
    outcome_summary = forms.CharField(max_length=1000, required=False, label="Outcome summary (optional)", widget=forms.Textarea(attrs={"rows": 2}))


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = ["name", "category", "capabilities", "client_value", "deliverables", "exclusions", "assumptions", "discovery_questions", "search_terms", "estimated_hours_min", "estimated_hours_max", "minimum_rate", "currency", "active"]
        widgets = {name: forms.Textarea(attrs={"rows": 3}) for name in ["capabilities", "client_value", "deliverables", "exclusions", "assumptions", "discovery_questions", "search_terms"]}

    def clean(self):
        data = super().clean()
        if data.get("estimated_hours_min") is not None and data.get("estimated_hours_max") is not None and data["estimated_hours_min"] > data["estimated_hours_max"]:
            self.add_error("estimated_hours_max", "Maximum effort must be at least the minimum.")
        if data.get("minimum_rate") is not None and not data.get("currency"):
            self.add_error("currency", "Set the currency when you set a minimum rate.")
        return data


class ClaimForm(forms.ModelForm):
    class Meta:
        model = CapabilityClaim
        fields = ["text", "source_file", "source_page", "status", "allowed_audience", "review_note"]
        widgets = {"review_note": forms.Textarea(attrs={"rows": 2})}

    def clean(self):
        data = super().clean()
        if data.get("status") == CapabilityClaim.Status.APPROVED and not (data.get("source_file") and data.get("source_page") or data.get("review_note")):
            raise ValidationError("An approved claim needs a source page or an owner verification note.")
        return data


class TemplateForm(forms.ModelForm):
    class Meta:
        model = OutreachTemplate
        fields = ["name", "body", "source_note", "active"]
        widgets = {"body": forms.Textarea(attrs={"rows": 10})}


class OwnerProfileForm(forms.ModelForm):
    class Meta:
        model = OwnerProfile
        fields = ["display_name", "professional_title", "business_email", "website", "timezone_name", "legal_name", "business_address", "tax_registration", "payment_instructions", "monthly_income_target", "income_target_currency"]
        widgets = {"business_address": forms.Textarea(attrs={"rows": 3}), "payment_instructions": forms.Textarea(attrs={"rows": 3})}


class TrainingEngagementForm(forms.ModelForm):
    rate_per_session = forms.DecimalField(
        max_digits=12, decimal_places=2, required=False, min_value=Decimal("0.01"),
        label="Owner-confirmed contractual rate per session",
        help_text="For historical engagements awaiting rate review, copy the rate from the agreed client terms. ASCEND will not infer it from an old quotation.",
    )
    rate_confirmation_evidence = forms.CharField(
        max_length=1000, required=False, label="Evidence for the confirmed session rate and any discount",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta:
        model = TrainingEngagement
        fields = ["curriculum_reference"]
        widgets = {"curriculum_reference": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.rate_terms_confirmed:
            # A verified rate can only change through an approved amendment.
            self.fields.pop("rate_per_session", None)
            self.fields.pop("rate_confirmation_evidence", None)
        else:
            self.initial["rate_per_session"] = ""

    def clean(self):
        data = super().clean()
        rate = data.get("rate_per_session")
        evidence = (data.get("rate_confirmation_evidence") or "").strip()
        if rate is not None:
            agreement_total = self.instance.agreement.scope_amount
            quoted_total = rate * self.instance.contracted_sessions
            if quoted_total < agreement_total:
                self.add_error("rate_per_session", "The agreed training amount exceeds the session rate total. Record an explicit session or other-scope allocation before billing.")
            elif quoted_total != agreement_total and not evidence:
                self.add_error("rate_confirmation_evidence", "Record the client-agreed discount/reconciliation evidence for this rate.")
        if evidence and rate is None:
            self.add_error("rate_per_session", "Enter the owner-confirmed contractual rate supported by this evidence.")
        return data

    def save(self, commit=True):
        obj = super().save(commit=False)
        rate = self.cleaned_data.get("rate_per_session")
        if rate is not None:
            gross = rate * obj.contracted_sessions
            obj.rate_per_session = rate
            obj.rate_terms_confirmed = True
            obj.rate_reconciliation_evidence = (self.cleaned_data.get("rate_confirmation_evidence") or "").strip()
            obj.negotiated_discount_total = gross - obj.agreement.scope_amount
            cents = int((obj.agreement.scope_amount * 100).quantize(Decimal("1")))
            base, remainder = divmod(cents, obj.contracted_sessions)
            obj.contracted_slot_amounts = {
                str(slot): f"{Decimal(base + (1 if slot <= remainder else 0)) / Decimal('100'):.2f}"
                for slot in range(1, obj.contracted_sessions + 1)
            }
        if commit:
            obj.save()
        return obj


class TrainingSessionScheduleForm(forms.Form):
    scheduled_at = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    preparation_hours = forms.DecimalField(max_digits=7, decimal_places=2, min_value=Decimal("0.00"), initial=Decimal("0.00"))
    additional_approved = forms.BooleanField(required=False, label="This is an additional client-approved session")
    approval_evidence = forms.CharField(max_length=300, required=False, label="Evidence for additional session")
    rate_per_session = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False, label="Owner-confirmed rate for this additional session")
    owner_notes = forms.CharField(max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("additional_approved") and not cleaned.get("approval_evidence", "").strip():
            self.add_error("approval_evidence", "Record the client approval evidence for an additional billable session.")
        if cleaned.get("additional_approved") and cleaned.get("rate_per_session") is None:
            self.add_error("rate_per_session", "Enter the explicitly approved rate for this additional session.")
        if not cleaned.get("additional_approved") and cleaned.get("rate_per_session") is not None:
            self.add_error("rate_per_session", "A separate rate is only entered for an approved additional session.")
        return cleaned


class TrainingSessionCompletionForm(forms.Form):
    actual_duration_minutes = forms.IntegerField(min_value=1, max_value=1440)
    preparation_hours = forms.DecimalField(max_digits=7, decimal_places=2, min_value=Decimal("0.00"))
    completed_at = forms.DateTimeField(required=False, widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    owner_notes = forms.CharField(max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 2}))


class TrainingSessionCancelForm(forms.Form):
    cancellation_reason = forms.CharField(max_length=240)


class TrainingSessionRescheduleForm(forms.Form):
    scheduled_at = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    reason = forms.CharField(max_length=240)


class TrainingSessionBillingForm(forms.Form):
    invoice = forms.ModelChoiceField(queryset=Invoice.objects.none(), label="Draft invoice")

    def __init__(self, *args, invoices=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["invoice"].queryset = invoices if invoices is not None else Invoice.objects.none()


class TrainingSessionReconciliationForm(forms.Form):
    rate_per_session = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), label="Rate stated in the client-approved terms")
    billable_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), label="Owner-confirmed amount billable for this completed session")
    evidence = forms.CharField(max_length=1000, label="Contract or client approval evidence", widget=forms.Textarea(attrs={"rows": 2}))
    confirmed = forms.BooleanField(required=True, label="I verified both amounts and the engagement currency against the client-approved terms.")

    def clean_evidence(self):
        value = self.cleaned_data["evidence"].strip()
        if not value:
            raise ValidationError("Record the client-approved terms supporting this reconciliation.")
        return value


class InvoiceIssueForm(forms.Form):
    document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), label="Finalized invoice PDF")
    evidence = forms.CharField(max_length=1000, label="Issue evidence", widget=forms.Textarea(attrs={"rows": 2}), help_text="Record how this invoice was formally issued. ASCEND does not send it for you.")
    external_reference = forms.CharField(max_length=240, required=False, label="External issue reference")

    def __init__(self, *args, invoice, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["document"].queryset = FinalizedDocument.objects.filter(
            document_type=FinalizedDocument.Type.INVOICE,
            source_content_type__app_label="workspace",
            source_content_type__model="invoice",
            source_object_id=invoice.pk,
        ).order_by("-revision")


class CreditNoteIssueForm(forms.Form):
    document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), label="Finalized credit note PDF")
    evidence = forms.CharField(max_length=1000, label="Issue evidence", widget=forms.Textarea(attrs={"rows": 2}))
    external_reference = forms.CharField(max_length=240, required=False, label="External issue reference")

    def __init__(self, *args, credit_note, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["document"].queryset = FinalizedDocument.objects.filter(
            document_type=FinalizedDocument.Type.CREDIT_NOTE,
            source_content_type__app_label="workspace",
            source_content_type__model="creditnote",
            source_object_id=credit_note.pk,
        ).order_by("-revision")


class DocumentLifecycleEventForm(forms.Form):
    kind = forms.ChoiceField(choices=[])
    occurred_at = forms.DateTimeField(widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    evidence = forms.CharField(max_length=4000, widget=forms.Textarea(attrs={"rows": 3}), label="Evidence of the actual event")
    external_reference = forms.CharField(max_length=240, required=False)
    related_document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), required=False, label="Later revision that supersedes this one")

    def __init__(self, *args, document, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import DocumentLifecycleEvent
        self.fields["kind"].choices = DocumentLifecycleEvent.Kind.choices
        self.fields["related_document"].queryset = FinalizedDocument.objects.filter(
            document_type=document.document_type,
            source_content_type_id=document.source_content_type_id,
            source_object_id=document.source_object_id,
            revision__gt=document.revision,
        ).order_by("revision")
        self.fields["occurred_at"].initial = timezone.localtime().replace(second=0, microsecond=0)

    def clean(self):
        cleaned = super().clean()
        from .models import DocumentLifecycleEvent
        needs_related = cleaned.get("kind") == DocumentLifecycleEvent.Kind.SUPERSEDED
        if needs_related and not cleaned.get("related_document"):
            self.add_error("related_document", "Select the later document revision that superseded this one.")
        if not needs_related and cleaned.get("related_document"):
            self.add_error("related_document", "A related document is only used when recording supersession.")
        return cleaned


class ContactForm(forms.ModelForm):
    class Meta:
        model = Contact
        fields = ["company", "name", "role", "business_contact_method", "contact_evidence"]

    def clean(self):
        data = super().clean()
        if data.get("business_contact_method") and not data.get("contact_evidence"):
            raise ValidationError("Record where this business contact method was published.")
        return data


class ContactSuppressionForm(forms.Form):
    reason = forms.CharField(max_length=180, label="Opt-out / suppression reason", widget=forms.TextInput(attrs={"placeholder": "Client asked not to be contacted"}))


class DiscoveryBriefForm(forms.Form):
    base_updated_at = forms.CharField(required=False, widget=forms.HiddenInput)
    conflict_resolution_token = forms.CharField(required=False, widget=forms.HiddenInput)
    contact_business = forms.CharField(max_length=3000, required=False, label="1. Contact & business overview", widget=forms.Textarea(attrs={"rows": 3}))
    assistance_category = forms.CharField(max_length=2000, required=False, label="2. Assistance sought", widget=forms.Textarea(attrs={"rows": 3}))
    challenge_outcome_users_stage = forms.CharField(max_length=4000, required=False, label="3. Business challenge, outcome, users and current project stage", widget=forms.Textarea(attrs={"rows": 4}))
    tools_features_integrations_examples = forms.CharField(max_length=4000, required=False, label="4. Current tools, must-have workflows, integrations and references", widget=forms.Textarea(attrs={"rows": 4}))
    platforms_roles_admin = forms.CharField(max_length=3000, required=False, label="5. Platforms, roles, dashboards and admin needs", widget=forms.Textarea(attrs={"rows": 3}))
    ai_automation_triggers_data = forms.CharField(max_length=3000, required=False, label="6. AI / automation outcomes, triggers and data sources", widget=forms.Textarea(attrs={"rows": 3}))
    issue_impact_repro_changes = forms.CharField(max_length=3000, required=False, label="7. Existing issue, impact, reproduction and recent changes", widget=forms.Textarea(attrs={"rows": 3}))
    timing_budget = forms.CharField(max_length=2000, required=False, label="8. Timing and budget as stated by the client", widget=forms.Textarea(attrs={"rows": 3}))
    engagement_decision_constraints = forms.CharField(max_length=3000, required=False, label="9. Engagement, decision makers, constraints and open questions", widget=forms.Textarea(attrs={"rows": 3}))
    meeting_preferences = forms.CharField(max_length=1500, required=False, label="10. Discovery meeting preferences", widget=forms.Textarea(attrs={"rows": 2}))
    owner_interpretation = forms.CharField(max_length=5000, required=False, label="Owner interpretation and open questions", widget=forms.Textarea(attrs={"rows": 4}))

    def __init__(self, *args, brief=None, **kwargs):
        self.brief = brief
        initial = dict(kwargs.pop("initial", {}))
        if brief:
            initial.update(brief.answers or {})
            initial["owner_interpretation"] = brief.owner_interpretation
        kwargs["initial"] = initial
        super().__init__(*args, **kwargs)


DISCOVERY_QUESTIONNAIRE_SECTIONS = (
    ("contact_business", "Contact and business overview", (
        "What business name and website should we use in project communications?",
        "Who is the main project contact, and what is their role?",
        "What does the business provide, and who are the intended users?",
    )),
    ("assistance_category", "Assistance sought", (
        "What kind of software development or technical assistance are you seeking?",
        "What outcome would make this engagement useful to your business?",
        "Do you have a preferred engagement model or working arrangement?",
    )),
    ("challenge_outcome_users_stage", "Challenge, outcome, users and project stage", (
        "What business problem or opportunity should the work address?",
        "Who is affected, and what should be easier or different after delivery?",
        "What has already been completed, and what stage is the project at?",
    )),
    ("tools_features_integrations_examples", "Tools, workflows and integrations", (
        "Which tools, services or systems are involved today?",
        "Which workflows or features are essential for the first useful release?",
        "Are there examples, API documentation or reference systems we should review?",
    )),
    ("platforms_roles_admin", "Platforms, roles and administration", (
        "Which platforms or devices need to be supported?",
        "What user roles and permissions are needed?",
        "What reporting, dashboard or administration tasks should be supported?",
    )),
    ("ai_automation_triggers_data", "Automation, triggers and data", (
        "Which repetitive tasks, if any, should be automated?",
        "What event or schedule should start each workflow?",
        "Which data sources are involved, and where should a person review or approve results?",
    )),
    ("issue_impact_repro_changes", "Existing issue and impact", (
        "What is happening now, and what did you expect to happen?",
        "What steps reproduce the issue, and who is affected?",
        "What changed recently that may help explain it?",
    )),
    ("timing_budget", "Timing and budget", (
        "Is there a preferred start date or external deadline? What sets that date?",
        "If you are comfortable sharing it, what budget range and currency has been approved?",
        "Are there procurement, payment or scheduling constraints we should know about?",
    )),
    ("engagement_decision_constraints", "Engagement, decision process and constraints", (
        "Who will review the work and make scope or acceptance decisions?",
        "What engagement model, approval steps or procurement requirements apply?",
        "Are there access, privacy, security, hosting or compliance constraints?",
    )),
    ("meeting_preferences", "Discovery meeting preferences", (
        "Would a discovery meeting be useful? If so, what days, times and time zone work?",
        "Which meeting channel do you prefer, and who should attend?",
        "What questions would you like the meeting to answer?",
    )),
)


class TailoredQuestionnaireForm(forms.Form):
    sections = forms.MultipleChoiceField(
        choices=[(code, label) for code, label, _prompts in DISCOVERY_QUESTIONNAIRE_SECTIONS],
        required=False,
        label="Topics to include",
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {"sections": [code for code, _label, _prompts in DISCOVERY_QUESTIONNAIRE_SECTIONS]})
        super().__init__(*args, **kwargs)

    def clean_sections(self):
        sections = self.cleaned_data["sections"]
        if not sections:
            raise ValidationError("Choose at least one topic for the questionnaire.")
        return sections


class BriefApprovalForm(forms.Form):
    status = forms.ChoiceField(choices=DiscoveryBrief.Status.choices)
    approval_evidence = forms.CharField(max_length=300, required=False, label="Approval evidence / date reference")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("status") == DiscoveryBrief.Status.APPROVED and not cleaned.get("approval_evidence", "").strip():
            self.add_error("approval_evidence", "Record how and when the client approved this scope.")
        return cleaned


class RequirementForm(forms.ModelForm):
    class Meta:
        model = Requirement
        fields = ["requirement_id", "description", "priority", "acceptance_criteria", "source_evidence", "test_method", "included_in_scope"]
        widgets = {"acceptance_criteria": forms.Textarea(attrs={"rows": 3}), "source_evidence": forms.Textarea(attrs={"rows": 2})}


class QuoteVersionForm(forms.ModelForm):
    class Meta:
        model = QuoteVersion
        fields = [
            "brief", "services", "engagement_model", "client_objective", "observed_problem", "approach",
            "deliverables", "acceptance_criteria", "timeline", "assumptions", "exclusions", "maintenance_terms",
            "currency", "billable_units", "unit_label", "hours_per_unit", "preparation_hours", "target_rate",
            "estimate_range_note", "quote_amount_min", "quote_amount_max", "contingency_percent", "discount_amount", "client_costs", "client_costs_note", "tax_amount",
            "tax_basis_note", "estimated_fees", "fee_basis_note", "estimated_direct_costs", "floor_amount",
            "floor_override_reason", "included_hours", "excess_hourly_rate", "training_sessions",
            "training_session_hours", "payment_schedule", "validity_until",
        ]
        widgets = {
            "services": forms.CheckboxSelectMultiple(),
            "client_objective": forms.Textarea(attrs={"rows": 2}),
            "observed_problem": forms.Textarea(attrs={"rows": 2}),
            "approach": forms.Textarea(attrs={"rows": 3}),
            "deliverables": forms.Textarea(attrs={"rows": 3}),
            "acceptance_criteria": forms.Textarea(attrs={"rows": 3}),
            "assumptions": forms.Textarea(attrs={"rows": 2}),
            "exclusions": forms.Textarea(attrs={"rows": 2}),
            "maintenance_terms": forms.Textarea(attrs={"rows": 2}),
            "payment_schedule": forms.Textarea(attrs={"rows": 2}),
            "validity_until": forms.DateInput(attrs={"type": "date"}),
            "estimate_range_note": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "billable_units": "Estimated billable units (hours, days, months or sessions)",
            "hours_per_unit": "Owner-entered work hours per unit",
            "preparation_hours": "Non-billable / preparation hours",
            "target_rate": "Target price per unit",
            "floor_amount": "Private quote floor (never shown to client)",
            "estimated_direct_costs": "Estimated business costs (excluding client-funded costs)",
            "client_costs": "Explicit client-funded third-party costs",
            "estimated_fees": "Owner-estimated payment / platform fees",
        }

    def __init__(self, *args, opportunity=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["brief"].required = False
        self.fields["brief"].queryset = DiscoveryBrief.objects.filter(status=DiscoveryBrief.Status.APPROVED, opportunity=opportunity) if opportunity else DiscoveryBrief.objects.filter(status=DiscoveryBrief.Status.APPROVED)
        if opportunity:
            self.fields["brief"].required = True
        self.fields["services"].required = False
        self.fields["currency"].initial = "INR"
        for name, field in self.fields.items():
            if isinstance(field, forms.DecimalField):
                field.min_value = Decimal("0")

    def clean(self):
        data = super().clean()
        if not data:
            return data
        model = data.get("engagement_model")
        units = data.get("billable_units")
        rate = data.get("target_rate")
        if model == QuoteVersion.Engagement.RETAINER and rate and rate > 0:
            units = data["billable_units"] = Decimal("1")
            data["unit_label"] = "month"
        if model == QuoteVersion.Engagement.HOURLY:
            data["unit_label"] = "hour"
        if model == QuoteVersion.Engagement.DAY:
            data["unit_label"] = "day"
        if model == QuoteVersion.Engagement.MILESTONE:
            data["unit_label"] = "milestone"
        if model == QuoteVersion.Engagement.TRAINING and data.get("training_sessions") and data.get("training_session_hours") and rate and rate > 0:
            units = data["billable_units"] = Decimal(data["training_sessions"])
            data["unit_label"] = "session"
            data["hours_per_unit"] = data["training_session_hours"]
        has_exact_model = units is not None and rate is not None and units > 0 and rate > 0
        has_range = data.get("quote_amount_min") is not None and data.get("quote_amount_max") is not None
        if not has_exact_model and not has_range:
            self.add_error("estimate_range_note", "Enter an exact owner estimate or a client-facing price range with its assumptions.")
        if (data.get("quote_amount_min") is None) != (data.get("quote_amount_max") is None):
            self.add_error("quote_amount_max", "Enter both ends of the client-facing estimate range.")
        if has_range and data["quote_amount_min"] > data["quote_amount_max"]:
            self.add_error("quote_amount_max", "Maximum estimate must be at least the minimum.")
        if has_range and data["quote_amount_min"] <= 0:
            self.add_error("quote_amount_min", "Minimum estimate must be greater than zero.")
        if (units is None) != (rate is None):
            self.add_error("billable_units", "For an exact model, enter both effort and rate; otherwise provide a price range.")
        if units is not None and units <= 0:
            self.add_error("billable_units", "Effort must be greater than zero.")
        if rate is not None and rate <= 0:
            self.add_error("target_rate", "Rate must be greater than zero.")
        if model == QuoteVersion.Engagement.DAY and data.get("hours_per_unit", 0) <= 0:
            self.add_error("hours_per_unit", "Enter the expected work hours in a day for effective-rate calculations.")
        if model == QuoteVersion.Engagement.RETAINER:
            if not data.get("included_hours") or data["included_hours"] <= 0:
                self.add_error("included_hours", "Enter the monthly hours included by this retainer.")
            if not data.get("excess_hourly_rate"):
                self.add_error("excess_hourly_rate", "Set the owner-approved excess hourly rate.")
            if data.get("target_rate") and data.get("target_rate") > 0:
                data["billable_units"] = Decimal("1")
                data["unit_label"] = "month"
        if model == QuoteVersion.Engagement.TRAINING:
            if not data.get("training_sessions") or not data.get("training_session_hours"):
                self.add_error("training_sessions", "Set the number and duration of sessions; preparation time is separate.")
            elif data.get("target_rate") and data.get("target_rate") > 0:
                data["billable_units"] = Decimal(data["training_sessions"])
                data["unit_label"] = "session"
                data["hours_per_unit"] = data["training_session_hours"]
        if data.get("client_costs", 0) > 0 and not data.get("client_costs_note", "").strip():
            self.add_error("client_costs_note", "Describe the third-party cost funded by the client.")
        if data.get("tax_amount", 0) > 0 and not data.get("tax_basis_note", "").strip():
            self.add_error("tax_basis_note", "Enter the owner-supplied tax amount's basis; ASCEND does not calculate tax compliance.")
        if data.get("estimated_fees", 0) > 0 and not data.get("fee_basis_note", "").strip():
            self.add_error("fee_basis_note", "State the basis for this owner-estimated fee.")
        if has_exact_model and data.get("discount_amount", 0) > 0 and data.get("discount_amount", 0) > data.get("target_rate", 0) * data.get("billable_units", 0) * (1 + (data.get("contingency_percent", 0) or 0) / 100):
            self.add_error("discount_amount", "Discount cannot exceed the modeled labor and contingency subtotal.")
        if data.get("floor_amount") is not None:
            if has_exact_model:
                labor = (data.get("target_rate") or 0) * (data.get("billable_units") or 0)
                modeled_amount = labor + labor * (data.get("contingency_percent") or 0) / 100 - (data.get("discount_amount") or 0)
            elif has_range:
                modeled_amount = data["quote_amount_min"]
            else:
                modeled_amount = None
            if modeled_amount is not None and modeled_amount < data["floor_amount"] and not data.get("floor_override_reason", "").strip():
                self.add_error("floor_override_reason", "Enter an owner-only reason to quote below your private floor.")
        if data.get("contingency_percent", 0) > 100:
            self.add_error("contingency_percent", "Contingency percent must be between 0 and 100.")
        return data


class QuoteSendForm(forms.Form):
    document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), label="Exact finalized proposal or quotation PDF")
    sent_reference = forms.CharField(max_length=240, required=False, label="Where / how you sent it")
    confirmed = forms.BooleanField(required=True, label="I manually sent this exact version and preserved its client-facing copy.")

    def __init__(self, *args, version=None, **kwargs):
        super().__init__(*args, **kwargs)
        if version is not None:
            self.fields["document"].queryset = FinalizedDocument.objects.filter(
                document_type__in=[FinalizedDocument.Type.PROPOSAL, FinalizedDocument.Type.QUOTATION],
                source_content_type__app_label="workspace",
                source_content_type__model="quoteversion",
                source_object_id=version.pk,
            ).order_by("-created_at")


class AgreementForm(forms.Form):
    reference = forms.CharField(max_length=240, label="Written agreement or approved scope reference")
    effective_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    approval_evidence = forms.CharField(max_length=300, label="Approval evidence", widget=forms.Textarea(attrs={"rows": 2}))
    payment_terms = forms.CharField(max_length=2000, required=False, label="Agreed payment terms", widget=forms.Textarea(attrs={"rows": 3}))
    approved_scope = forms.CharField(max_length=6000, label="Approved scope snapshot", widget=forms.Textarea(attrs={"rows": 6}))
    scope_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), label="Owner-confirmed agreed net scope amount (tax and client-funded costs excluded)")
    currency = forms.CharField(max_length=3, initial="INR")
    negotiated_amount_reason = forms.CharField(max_length=240, required=False, label="Reason amount differs from quote (if applicable)")
    accepted_document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), required=True, label="Exact finalized proposal/quotation the client accepted")

    def __init__(self, *args, version=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.version = version
        if version is not None:
            sent_document_ids = DocumentLifecycleEvent.objects.filter(
                kind=DocumentLifecycleEvent.Kind.SENT,
                document_sha256=F("document__pdf_sha256"),
            ).values("document_id")
            superseded_document_ids = DocumentLifecycleEvent.objects.filter(
                kind=DocumentLifecycleEvent.Kind.SUPERSEDED,
            ).values("document_id")
            self.fields["accepted_document"].queryset = FinalizedDocument.objects.filter(
                document_type__in=[FinalizedDocument.Type.PROPOSAL, FinalizedDocument.Type.QUOTATION],
                source_content_type__app_label="workspace",
                source_content_type__model="quoteversion",
                source_object_id=version.pk,
                pk__in=sent_document_ids,
            ).exclude(pk__in=superseded_document_ids).order_by("-created_at")
            if version.engagement_model == QuoteVersion.Engagement.TRAINING:
                self.fields["training_rate_per_session"] = forms.DecimalField(
                    max_digits=12, decimal_places=2, min_value=Decimal("0.01"),
                    label="Explicitly agreed rate per contracted training session",
                )
                self.fields["training_rate_reconciliation_evidence"] = forms.CharField(
                    max_length=1000, required=False, label="Client-agreed discount or rate reconciliation evidence",
                    widget=forms.Textarea(attrs={"rows": 2}),
                )
                self.fields["training_terms_confirmed"] = forms.BooleanField(
                    required=True, label="I verified this session rate and amount against the client's agreed terms.",
                )

    def clean(self):
        data = super().clean()
        if "training_rate_per_session" in self.fields:
            quote_sessions = getattr(self.version, "training_sessions", None)
            rate = data.get("training_rate_per_session")
            amount = data.get("scope_amount")
            if quote_sessions and rate is not None and amount is not None:
                gross = rate * quote_sessions
                if amount > gross:
                    self.add_error("scope_amount", "Training scope exceeds the explicitly agreed session rates; record a separate approved allocation before creating this agreement.")
                elif amount != gross and not (data.get("training_rate_reconciliation_evidence") or "").strip():
                    self.add_error("training_rate_reconciliation_evidence", "Record the client-agreed training discount/reconciliation evidence.")
            if not data.get("training_terms_confirmed"):
                self.add_error("training_terms_confirmed", "Confirm the contractual training rate against client-approved terms.")
        return data

    def clean_currency(self):
        value = self.cleaned_data["currency"].strip().upper()
        if len(value) != 3 or not value.isalpha() or not value.isascii():
            raise ValidationError("Use a three-letter ISO currency code.")
        return value


class MilestoneForm(forms.ModelForm):
    class Meta:
        model = Milestone
        fields = ["position", "title", "deliverable", "amount", "due_date", "acceptance_criteria", "dependencies"]
        widgets = {"due_date": forms.DateInput(attrs={"type": "date"}), "deliverable": forms.Textarea(attrs={"rows": 3}), "acceptance_criteria": forms.Textarea(attrs={"rows": 3})}

    def clean_amount(self):
        amount = self.cleaned_data.get("amount")
        if amount is not None and amount < 0:
            raise ValidationError("Milestone amount cannot be negative.")
        return amount


class ProjectStartForm(forms.Form):
    starts_on = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))
    readiness_override_reason = forms.CharField(max_length=300, required=False, label="Reason to start without the agreed payment arrangement being met", widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        data = super().clean()
        if data.get("starts_on") and data.get("due_date") and data["due_date"] < data["starts_on"]:
            self.add_error("due_date", "Project due date cannot be before its start date.")
        return data


class ProjectBlockerForm(forms.Form):
    blocker = forms.CharField(max_length=2000, required=False, label="Current blocker (leave empty to mark unblocked)", widget=forms.Textarea(attrs={"rows": 2}))


class ProjectCompletionForm(forms.Form):
    handover_summary = forms.CharField(max_length=3000, label="Client handover summary", widget=forms.Textarea(attrs={"rows": 3}))
    postmortem = forms.CharField(max_length=3000, required=False, label="Reusable delivery lessons", widget=forms.Textarea(attrs={"rows": 3}))


class ProjectArchiveForm(forms.Form):
    archive_reason = forms.CharField(max_length=300, label="Why archive this completed project")
    confirmed = forms.BooleanField(required=True, label="I confirmed the project is complete and retained its delivery history.")


class ChangeRequestForm(forms.ModelForm):
    class Meta:
        model = ChangeRequest
        fields = ["title", "description", "schedule_impact", "price_impact"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3}), "schedule_impact": forms.Textarea(attrs={"rows": 2})}


class ChangeRequestSendForm(forms.Form):
    document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), label="Finalized proposed scope-change PDF")
    sent_reference = forms.CharField(max_length=240, label="Where / how you sent this change request")
    confirmed = forms.BooleanField(required=True, label="I sent this change request manually and recorded the client-facing version.")

    def __init__(self, *args, change_request=None, **kwargs):
        super().__init__(*args, **kwargs)
        if change_request is not None:
            self.fields["document"].queryset = FinalizedDocument.objects.filter(
                document_type=FinalizedDocument.Type.SCOPE_AMENDMENT,
                source_content_type__app_label="workspace",
                source_content_type__model="changerequest",
                source_object_id=change_request.pk,
            ).order_by("-revision")


class ChangeRequestDecisionForm(forms.Form):
    status = forms.ChoiceField(choices=[(ChangeRequest.Status.APPROVED, "Client approved"), (ChangeRequest.Status.REJECTED, "Client rejected")])
    approval_evidence = forms.CharField(max_length=300, label="Client decision evidence and date")
    accepted_document = forms.ModelChoiceField(queryset=FinalizedDocument.objects.none(), required=False, label="Exact finalized document the client approved")

    def __init__(self, *args, change_request=None, **kwargs):
        super().__init__(*args, **kwargs)
        if change_request is not None:
            sent_document_ids = DocumentLifecycleEvent.objects.filter(
                kind=DocumentLifecycleEvent.Kind.SENT,
                document_sha256=F("document__pdf_sha256"),
            ).values("document_id")
            superseded_document_ids = DocumentLifecycleEvent.objects.filter(
                kind=DocumentLifecycleEvent.Kind.SUPERSEDED,
            ).values("document_id")
            self.fields["accepted_document"].queryset = FinalizedDocument.objects.filter(
                document_type=FinalizedDocument.Type.SCOPE_AMENDMENT,
                source_content_type__app_label="workspace",
                source_content_type__model="changerequest",
                source_object_id=change_request.pk,
                pk__in=sent_document_ids,
            ).exclude(pk__in=superseded_document_ids).order_by("-revision")

    def clean(self):
        data = super().clean()
        if data.get("status") == ChangeRequest.Status.APPROVED and not data.get("accepted_document"):
            self.add_error("accepted_document", "Select the exact finalized document that the client approved.")
        return data

    def clean_approval_evidence(self):
        value = self.cleaned_data["approval_evidence"].strip()
        if not value:
            raise ValidationError("Record how and when the client made this decision.")
        return value


class ChangeApplicationForm(forms.Form):
    revised_scope = forms.CharField(max_length=6000, label="Current approved scope after this change", widget=forms.Textarea(attrs={"rows": 5}))
    revised_scope_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), label="Revised agreed net scope amount")
    project_due_date = forms.DateField(required=False, label="Revised project due date", widget=forms.DateInput(attrs={"type": "date"}))
    milestone_updates = forms.JSONField(required=False, label="Complete replacement plan for planned milestones (JSON)", widget=forms.Textarea(attrs={"rows": 9, "spellcheck": "false"}), help_text="Edit every currently planned milestone by ID. Keep accepted, invoiced or worked milestones unchanged. Use [] when there are no planned milestones.")
    future_invoice_schedule = forms.JSONField(required=False, label="Replacement future invoice schedule (JSON)", widget=forms.Textarea(attrs={"rows": 7, "spellcheck": "false"}), help_text="Each entry uses planned_on, description, amount and optional milestone_id. Use [] to remove all unissued schedule items. This creates plans only; it never issues or sends invoices.")
    application_reference = forms.CharField(max_length=300, label="Signed amendment / owner verification reference", widget=forms.Textarea(attrs={"rows": 2}))
    confirmed = forms.BooleanField(required=True, label="I verified the client's approved amendment and explicitly apply these changes.")

    def __init__(self, *args, change_request=None, **kwargs):
        self.change_request = change_request
        training = None
        if change_request:
            project = change_request.project
            agreement = project.agreement
            initial = dict(kwargs.pop("initial", {}))
            try:
                training = agreement.training_engagement
            except TrainingEngagement.DoesNotExist:
                training = None
            if training:
                if training.rate_terms_confirmed:
                    initial.setdefault("revised_training_sessions", training.contracted_sessions)
                    initial.setdefault("revised_training_rate", training.rate_per_session)
                    initial.setdefault("training_rate_evidence", training.rate_reconciliation_evidence)
            initial.setdefault("revised_scope", agreement.approved_scope)
            initial.setdefault("revised_scope_amount", agreement.scope_amount)
            initial.setdefault("project_due_date", project.due_date)
            initial.setdefault("milestone_updates", [
                {
                    "id": item.pk, "title": item.title, "deliverable": item.deliverable,
                    "amount": str(item.amount) if item.amount is not None else None,
                    "due_date": item.due_date.isoformat() if item.due_date else None,
                    "acceptance_criteria": item.acceptance_criteria, "dependencies": item.dependencies,
                }
                for item in project.milestones.filter(status=Milestone.Status.PLANNED).order_by("position", "pk")
            ])
            initial.setdefault("future_invoice_schedule", [
                {
                    "planned_on": item.planned_on.isoformat(), "description": item.description,
                    "amount": str(item.amount), "milestone_id": item.milestone_id,
                }
                for item in project.future_invoice_schedule.filter(status="planned").order_by("planned_on", "pk")
            ])
            kwargs["initial"] = initial
        super().__init__(*args, **kwargs)
        if training:
            self.fields["revised_training_sessions"] = forms.IntegerField(min_value=1, max_value=999, required=False, label="Revised contracted training sessions")
            self.fields["revised_training_rate"] = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False, label="Explicitly agreed rate per revised training session")
            self.fields["training_rate_evidence"] = forms.CharField(max_length=1000, required=False, label="Evidence for the approved training terms", widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        data = super().clean()
        if "revised_training_sessions" in self.fields:
            if (data.get("revised_training_sessions") is None) != (data.get("revised_training_rate") is None):
                self.add_error("revised_training_rate", "Enter both the revised contracted session count and explicitly agreed session rate.")
        return data

    def clean_milestone_updates(self):
        value = self.cleaned_data.get("milestone_updates")
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValidationError("Enter a JSON list of planned milestone updates.")
        return value

    def clean_future_invoice_schedule(self):
        value = self.cleaned_data.get("future_invoice_schedule")
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValidationError("Enter a JSON list of future invoice schedule entries.")
        return value

    def clean_revised_scope(self):
        value = self.cleaned_data["revised_scope"].strip()
        if not value:
            raise ValidationError("Record the complete approved scope after this change.")
        return value

    def clean_application_reference(self):
        value = self.cleaned_data["application_reference"].strip()
        if not value:
            raise ValidationError("Record the signed amendment or owner-verified client approval reference.")
        return value


class AcceptanceForm(forms.Form):
    result = forms.ChoiceField(choices=AcceptanceRecord.Result.choices)
    evidence = forms.CharField(max_length=2000, label="Client acceptance or requested change evidence", widget=forms.Textarea(attrs={"rows": 3}))


class WorkLogForm(forms.ModelForm):
    class Meta:
        model = WorkLog
        fields = ["milestone", "worked_on", "description", "hours", "billable", "approved", "approval_evidence"]
        widgets = {"worked_on": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        if project:
            self.fields["milestone"].queryset = project.milestones.all()

    def clean_hours(self):
        hours = self.cleaned_data["hours"]
        if hours <= 0:
            raise ValidationError("Record a positive number of hours.")
        return hours

    def clean(self):
        data = super().clean()
        if data.get("approved") and not data.get("approval_evidence", "").strip():
            self.add_error("approval_evidence", "Record who approved this billable work and how.")
        return data


class InvoiceDraftForm(forms.ModelForm):
    line_description = forms.CharField(max_length=300, label="Invoice item / deliverable")
    quantity = forms.DecimalField(max_digits=8, decimal_places=2, min_value=Decimal("0.01"), initial=1)
    unit_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"), label="Unit amount")
    work_logs = forms.ModelMultipleChoiceField(queryset=WorkLog.objects.none(), required=False, label="Approved billable work logs")

    class Meta:
        model = Invoice
        fields = ["milestone", "client_name_snapshot", "client_address_snapshot", "currency", "tax_amount", "tax_basis_note", "issue_date", "due_date"]
        widgets = {"client_address_snapshot": forms.Textarea(attrs={"rows": 2}), "issue_date": forms.DateInput(attrs={"type": "date"}), "due_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, project=None, **kwargs):
        self.project = project
        super().__init__(*args, **kwargs)
        if project:
            self.fields["milestone"].queryset = project.milestones.all()
            if project.agreement.quote_version.engagement_model == QuoteVersion.Engagement.HOURLY:
                self.fields["work_logs"].queryset = project.work_logs.filter(approved=True, billable=True).order_by("worked_on", "pk")
                self.fields["work_logs"].required = True
                self.fields["work_logs"].widget = forms.CheckboxSelectMultiple()
                self.fields["work_logs"].help_text = "Only approved, billable hours can be invoiced. Previously invoiced hours are excluded by validation."
            else:
                self.fields.pop("work_logs")
        else:
            self.fields["milestone"].queryset = Milestone.objects.none()

    def clean(self):
        data = super().clean()
        if data.get("tax_amount", 0) > 0 and not data.get("tax_basis_note", "").strip():
            self.add_error("tax_basis_note", "Record the owner-supplied tax basis; ASCEND does not calculate tax obligations.")
        if data.get("issue_date") and data.get("due_date") and data["due_date"] < data["issue_date"]:
            self.add_error("due_date", "Due date cannot be before the invoice issue date.")
        if data.get("issue_date") and data["issue_date"] > timezone.localdate():
            self.add_error("issue_date", "An invoice issue date cannot be in the future.")
        if self.project and self.project.agreement.quote_version.engagement_model == QuoteVersion.Engagement.HOURLY and not data.get("work_logs"):
            self.add_error("work_logs", "Select approved, billable work logs for hourly invoicing.")
        return data


class PaymentReceiveForm(forms.ModelForm):
    invoice = forms.ModelChoiceField(queryset=Invoice.objects.none(), required=False, label="Allocate to invoice (optional)")
    allocated_amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0"), required=False, label="Amount allocated to this invoice")

    class Meta:
        model = Payment
        fields = ["received_on", "amount", "currency", "reference", "method", "fees", "note"]
        widgets = {"received_on": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["invoice"].queryset = Invoice.objects.filter(status=Invoice.Status.ISSUED)

    def clean(self):
        data = super().clean()
        allocation = data.get("allocated_amount") or Decimal("0")
        if data.get("received_on") and data["received_on"] > timezone.localdate():
            self.add_error("received_on", "An actual receipt date cannot be in the future.")
        if data.get("amount") is not None and allocation > data["amount"]:
            self.add_error("allocated_amount", "Allocation cannot exceed this receipt.")
        if allocation and not data.get("invoice"):
            self.add_error("invoice", "Choose an invoice for this allocation.")
        if data.get("invoice") and data.get("currency") != data["invoice"].currency:
            self.add_error("currency", "Payment and invoice currencies must match; record the original currency without an assumed FX rate.")
        return data


class PaymentAllocationForm(forms.Form):
    invoice = forms.ModelChoiceField(queryset=Invoice.objects.none(), label="Issued invoice")
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), label="Receipt amount to allocate")

    def __init__(self, *args, payment=None, **kwargs):
        super().__init__(*args, **kwargs)
        if payment:
            self.fields["invoice"].queryset = Invoice.objects.filter(
                status=Invoice.Status.ISSUED, currency=payment.currency,
            ).exclude(allocations__payment=payment).order_by("due_date", "invoice_number")


class PaymentReversalForm(forms.ModelForm):
    class Meta:
        model = PaymentReversal
        fields = ["allocation", "amount", "reference", "reason", "reversed_on"]
        widgets = {"reversed_on": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, invoice=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["allocation"].queryset = PaymentAllocation.objects.filter(invoice=invoice) if invoice else PaymentAllocation.objects.none()

    def clean_reversed_on(self):
        value = self.cleaned_data["reversed_on"]
        if value > timezone.localdate():
            raise ValidationError("A refund date cannot be in the future.")
        return value


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ["spent_on", "description", "category", "amount", "currency", "project", "receipt_reference"]
        widgets = {"spent_on": forms.DateInput(attrs={"type": "date"})}


class RecurringEngagementForm(forms.ModelForm):
    class Meta:
        model = RecurringEngagement
        fields = ["amount", "currency", "cadence", "included_hours", "excess_hourly_rate", "next_billing_date", "renewal_date", "active"]
        widgets = {"next_billing_date": forms.DateInput(attrs={"type": "date"}), "renewal_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, agreement=None, **kwargs):
        self.agreement = agreement
        super().__init__(*args, **kwargs)
        if agreement:
            self.fields["currency"].initial = agreement.currency

    def clean(self):
        data = super().clean()
        if self.agreement and data.get("currency") != self.agreement.currency:
            self.add_error("currency", "Recurring engagement currency must match its written agreement.")
        if data.get("next_billing_date") and data.get("renewal_date") and data["renewal_date"] < data["next_billing_date"]:
            self.add_error("renewal_date", "Renewal date cannot be before the next billing date.")
        return data

    def clean_amount(self):
        value = self.cleaned_data["amount"]
        if value <= 0:
            raise ValidationError("Recurring billing amount must be greater than zero.")
        return value


class CreditNoteForm(forms.Form):
    reference = forms.CharField(max_length=120, label="Credit note reference")
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    reason = forms.CharField(max_length=240, widget=forms.Textarea(attrs={"rows": 2}))
    issued_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))

    def clean_issued_on(self):
        value = self.cleaned_data["issued_on"]
        if value > timezone.localdate():
            raise ValidationError("A credit note issue date cannot be in the future.")
        return value


class InvoiceVoidForm(forms.Form):
    reason = forms.CharField(max_length=240, label="Reason to void this invoice", widget=forms.Textarea(attrs={"rows": 2}))
    confirmed = forms.BooleanField(required=True, label="I confirmed this invoice has no collected payment or issued credit note.")

