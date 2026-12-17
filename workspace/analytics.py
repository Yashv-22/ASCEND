"""Descriptive business measures built only from persisted ASCEND records.

All money remains grouped by its recorded currency. Period measures use the
owner-selected inclusive date range; current balances and capacity are
explicitly labelled as current-state measures in the returned definitions.
"""

from collections import defaultdict
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from django.db.models import Q
from django.utils import timezone

from .models import (
    Activity,
    AgencyInteraction,
    Agreement,
    CommercialQuote,
    DiscoveryCall,
    DiscoveryItem,
    Expense,
    FollowUpTask,
    Invoice,
    Opportunity,
    OutreachDraft,
    Payment,
    PaymentAllocation,
    PaymentReversal,
    Project,
    QuoteVersion,
    RecurringEngagement,
    RecurringInvoiceDraft,
    WorkLog,
    AcquisitionRankingConfig,
    ChangeApplication,
)

ZERO = Decimal("0.00")
QUALIFIED_STAGES = {
    Opportunity.Stage.QUALIFIED,
    Opportunity.Stage.CONTACT_READY,
    Opportunity.Stage.CONTACTED,
    Opportunity.Stage.REPLIED,
    Opportunity.Stage.DISCOVERY,
    Opportunity.Stage.PROPOSAL,
    Opportunity.Stage.NEGOTIATING,
    Opportunity.Stage.WON,
}


def _sum_by_currency(rows, currency_field, amount_field):
    totals = defaultdict(lambda: ZERO)
    for row in rows:
        totals[getattr(row, currency_field)] += getattr(row, amount_field) or ZERO
    return dict(sorted(totals.items()))


def _add_amount(target, currency, amount):
    target[currency] = target.get(currency, ZERO) + (amount or ZERO)


def _count(queryset):
    return queryset.count()


def _rate(numerator, denominator):
    if not denominator:
        return None
    return round(numerator * 100 / denominator, 1)


def _local_date(value):
    return timezone.localtime(value).date() if timezone.is_aware(value) else value.date()


def _prospect_key(*, company_id=None, record_kind, record_id):
    """Merge opportunity and agency activity for the same recorded company."""
    return ("company", company_id) if company_id else (record_kind, record_id)


def _first_times(rows):
    result = {}
    for key, when in rows:
        if key is None or when is None:
            continue
        previous = result.get(key)
        if previous is None or when < previous:
            result[key] = when
    return result


def _cohort_metric(entrants, outcomes, start, end, observation_days, *, as_of=None):
    """Count matured entrants once and match only outcomes after their entry."""
    as_of = as_of or timezone.now()
    first_entries = _first_times(entrants)
    selected = {
        key: when for key, when in first_entries.items()
        if start <= _local_date(when) <= end
    }
    matured = {
        key: when for key, when in selected.items()
        if when + timedelta(days=observation_days) <= as_of
    }
    outcome_times = defaultdict(list)
    for key, when in outcomes:
        if key is not None and when is not None:
            outcome_times[key].append(when)
    numerator = sum(
        1 for key, entered_at in matured.items()
        if any(entered_at < outcome_at <= entered_at + timedelta(days=observation_days)
               for outcome_at in outcome_times.get(key, ()))
    )
    entered_dates = [_local_date(when) for when in selected.values()]
    return {
        "numerator": numerator,
        "denominator": len(matured),
        "rate": _rate(numerator, len(matured)),
        "cohort_entries": len(selected),
        "immature_excluded": len(selected) - len(matured),
        "cohort_start": start,
        "cohort_end": end,
        "entry_dates_start": min(entered_dates) if entered_dates else None,
        "entry_dates_end": max(entered_dates) if entered_dates else None,
        "observation_days": observation_days,
        "as_of": timezone.localtime(as_of).date(),
        "outcome_boundary": "after entry timestamp through entry timestamp + observation window, inclusive",
    }


def _discovery_cohort_key(item, duplicate_roots, has_duplicates):
    if item.pk in has_duplicates or duplicate_roots[item.pk] != item.pk:
        return ("duplicate-root", duplicate_roots[item.pk])
    if item.normalized_url:
        return ("url", item.normalized_url.casefold())
    if item.content_fingerprint:
        return ("fingerprint", item.content_fingerprint)
    return ("item", item.pk)


def _canonical_discovery_items():
    """Use one earliest source record for explicit, URL, and exact-content duplicates."""
    rows = list(DiscoveryItem.objects.select_related("source").order_by("collected_at", "pk"))
    parent = {item.pk: item.duplicate_of_id for item in rows}

    def root_id(pk):
        visited = set()
        while parent.get(pk) and pk not in visited:
            visited.add(pk)
            pk = parent[pk]
        return pk

    roots = {item.pk: root_id(item.pk) for item in rows}
    has_duplicates = {root for root, count in Counter(roots.values()).items() if count > 1}
    seen = set()
    result = []
    for item in rows:
        key = _discovery_cohort_key(item, roots, has_duplicates)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def build_business_insights(start: date, end: date):
    """Return period activities separately from matured, prospect-based cohorts."""
    now = timezone.now()
    all_activities = Activity.objects.select_related("opportunity__company")
    stage_events = all_activities.filter(kind=Activity.Kind.STAGE)

    canonical_discoveries = _canonical_discovery_items()
    discoveries = [item for item in canonical_discoveries if start <= _local_date(item.collected_at) <= end]
    qualification_events = list(stage_events.filter(summary__endswith="to Qualified"))
    direct_qualification_events = list(all_activities.filter(
        kind=Activity.Kind.CAPTURED,
        summary="Owner promoted from discovery inbox",
        details__contains="initial stage: Qualified.",
    ))
    qualification_times = defaultdict(list)
    for event in qualification_events + direct_qualification_events:
        qualification_times[event.opportunity_id].append(event.occurred_at)
    first_qualification = _first_times(
        (opportunity_id, when)
        for opportunity_id, times in qualification_times.items()
        for when in times
    )
    opportunities = list(Opportunity.objects.select_related("company").order_by("created_at", "pk"))
    opportunities_by_id = {opportunity.pk: opportunity for opportunity in opportunities}
    qualification_count_by_id = {
        opportunity_id for opportunity_id, when in first_qualification.items()
        if start <= _local_date(when) <= end
    }

    source_rows = defaultdict(lambda: {"source": "", "discovered": 0, "qualified": 0})
    for item in discoveries:
        label = item.source_label_snapshot or (item.source.name if item.source_id else "") or "Owner supplied / source unknown"
        source_rows[label]["source"] = label
        source_rows[label]["discovered"] += 1
    for opportunity_id in qualification_count_by_id:
        opportunity = opportunities_by_id.get(opportunity_id)
        label = (opportunity.source_label if opportunity else "") or "Source not recorded"
        source_rows[label]["source"] = label
        source_rows[label]["qualified"] += 1

    outbound_rows = list(OutreachDraft.objects.filter(status=OutreachDraft.Status.SENT, sent_at__isnull=False).select_related("opportunity__company"))
    agency_contact_rows = list(AgencyInteraction.objects.filter(kind=AgencyInteraction.Kind.CONTACT_SENT).select_related("partnership__company"))
    sent_opportunity_rows = [(row.opportunity_id, row.sent_at) for row in outbound_rows]
    sent_agency_rows = [(row.partnership_id, row.occurred_at) for row in agency_contact_rows]
    opportunity_contact_times = defaultdict(list)
    agency_contact_times = defaultdict(list)
    for key, when in sent_opportunity_rows:
        opportunity_contact_times[key].append(when)
    for key, when in sent_agency_rows:
        agency_contact_times[key].append(when)

    reply_rows = list(all_activities.filter(kind=Activity.Kind.REPLY))
    agency_reply_rows = list(AgencyInteraction.objects.filter(kind=AgencyInteraction.Kind.REPLY).select_related("partnership__company"))
    reply_opportunity_rows = [(row.opportunity_id, row.occurred_at) for row in reply_rows]
    reply_agency_rows = [(row.partnership_id, row.occurred_at) for row in agency_reply_rows]
    period_sends = [when for _key, when in sent_opportunity_rows + sent_agency_rows if start <= _local_date(when) <= end]
    period_replies = [when for _key, when in reply_opportunity_rows + reply_agency_rows if start <= _local_date(when) <= end]
    unique_sent_keys = set()
    prospect_contact_rows = []
    for opportunity_id, when in sent_opportunity_rows:
        opportunity = opportunities_by_id.get(opportunity_id)
        if opportunity:
            key = _prospect_key(company_id=opportunity.company_id, record_kind="opportunity", record_id=opportunity.pk)
            prospect_contact_rows.append((key, when))
            if start <= _local_date(when) <= end:
                unique_sent_keys.add(key)
    for interaction in agency_contact_rows:
        company_id = interaction.partnership.company_id
        agency_id = interaction.partnership_id
        key = _prospect_key(company_id=company_id, record_kind="agency", record_id=agency_id)
        prospect_contact_rows.append((key, interaction.occurred_at))
        if start <= _local_date(interaction.occurred_at) <= end:
            unique_sent_keys.add(key)

    prospect_reply_rows = []
    for reply in reply_rows:
        opportunity = opportunities_by_id.get(reply.opportunity_id)
        if opportunity:
            key = _prospect_key(company_id=opportunity.company_id, record_kind="opportunity", record_id=opportunity.pk)
            prospect_reply_rows.append((key, reply.occurred_at))
    for interaction in agency_reply_rows:
        partnership = interaction.partnership
        key = _prospect_key(company_id=partnership.company_id, record_kind="agency", record_id=partnership.pk)
        prospect_reply_rows.append((key, interaction.occurred_at))

    calls = DiscoveryCall.objects.filter(scheduled_at__date__gte=start, scheduled_at__date__lte=end).exclude(status=DiscoveryCall.Status.CANCELLED)
    opportunity_call_rows = list(DiscoveryCall.objects.exclude(status=DiscoveryCall.Status.CANCELLED).values_list("opportunity_id", "created_at"))
    first_opportunity_contact = _first_times(sent_opportunity_rows)
    first_qualified_rows = list(first_qualification.items())

    proposal_sent_rows = list(QuoteVersion.objects.filter(sent_at__isnull=False).select_related("quote__opportunity"))
    proposal_entrants = _first_times(
        (version.quote.opportunity_id, version.sent_at)
        for version in proposal_sent_rows
    )
    agreement_rows = list(Agreement.objects.select_related("quote_version__quote__opportunity__company").order_by("created_at", "pk"))
    agreement_time_by_version = {agreement.quote_version_id: agreement.created_at for agreement in agreement_rows}
    agreement_times_by_opportunity = defaultdict(list)
    for agreement in agreement_rows:
        agreement_times_by_opportunity[agreement.quote_version.quote.opportunity_id].append(agreement.created_at)
    proposal_acceptance = _cohort_metric(
        proposal_entrants.items(),
        ((key, when) for key, times in agreement_times_by_opportunity.items() for when in times),
        start, end, 60, as_of=now,
    )

    response = _cohort_metric(
        prospect_contact_rows, prospect_reply_rows, start, end, 30, as_of=now,
    )
    discovery_to_qualification = _cohort_metric(
        ((opportunity.pk, opportunity.created_at) for opportunity in opportunities),
        ((key, when) for key, when in first_qualification.items()),
        start, end, 30, as_of=now,
    )
    qualified_to_contacted = _cohort_metric(
        first_qualified_rows, sent_opportunity_rows, start, end, 30, as_of=now,
    )
    contacted_to_call = _cohort_metric(
        first_opportunity_contact.items(), opportunity_call_rows, start, end, 30, as_of=now,
    )
    lead_to_client = _cohort_metric(
        first_qualified_rows,
        ((opportunity_id, agreement.created_at) for agreement in agreement_rows
         for opportunity_id in [agreement.quote_version.quote.opportunity_id]),
        start, end, 90, as_of=now,
    )

    sent_count = sum(1 for when in period_sends)
    reply_count = sum(1 for when in period_replies)
    unique_sent = len(unique_sent_keys)
    unique_replied = response["numerator"]

    won_events = [event for event in stage_events.filter(summary__endswith="to Won") if start <= _local_date(event.occurred_at) <= end]
    lost_events = [event for event in stage_events.filter(summary__endswith="to Lost") if start <= _local_date(event.occurred_at) <= end]
    conversion_days = [
        (_local_date(event.occurred_at) - _local_date(event.opportunity.created_at)).days
        for event in won_events if _local_date(event.occurred_at) >= _local_date(event.opportunity.created_at)
    ]
    median_conversion_days = median(conversion_days) if conversion_days else None

    first_amendment_before = {}
    for application in ChangeApplication.objects.select_related("change_request__project__agreement").order_by("applied_at", "pk"):
        agreement_id = application.change_request.project.agreement_id
        first_amendment_before.setdefault(agreement_id, application.before_snapshot.get("agreement", {}).get("scope_amount"))

    def original_agreed_amount(agreement):
        recorded = first_amendment_before.get(agreement.pk)
        if recorded in (None, ""):
            return agreement.scope_amount
        try:
            return Decimal(str(recorded))
        except Exception:
            return agreement.scope_amount

    agreements_in_period = [agreement for agreement in agreement_rows if start <= _local_date(agreement.created_at) <= end]
    agreed_totals = defaultdict(lambda: ZERO)
    for agreement in agreements_in_period:
        _add_amount(agreed_totals, agreement.currency, original_agreed_amount(agreement))
    agreed = dict(sorted(agreed_totals.items()))
    issued = _sum_by_currency(Invoice.objects.filter(status=Invoice.Status.ISSUED, issue_date__gte=start, issue_date__lte=end), "currency", "total")
    receipts = _sum_by_currency(Payment.objects.filter(received_on__gte=start, received_on__lte=end), "currency", "amount")
    fees = _sum_by_currency(Payment.objects.filter(received_on__gte=start, received_on__lte=end), "currency", "fees")
    refunds = defaultdict(lambda: ZERO)
    for reversal in PaymentReversal.objects.filter(reversed_on__gte=start, reversed_on__lte=end).select_related("allocation__payment"):
        _add_amount(refunds, reversal.allocation.payment.currency, reversal.amount)
    expenses = _sum_by_currency(Expense.objects.filter(spent_on__gte=start, spent_on__lte=end), "currency", "amount")

    outstanding = defaultdict(lambda: ZERO)
    overdue = defaultdict(lambda: ZERO)
    for invoice in Invoice.objects.filter(status=Invoice.Status.ISSUED).select_related("project"):
        balance = max(ZERO, invoice.balance_due)
        if balance:
            _add_amount(outstanding, invoice.currency, balance)
            if invoice.due_date and invoice.due_date < timezone.localdate():
                _add_amount(overdue, invoice.currency, balance)

    loss_reasons = defaultdict(int)
    for quote in CommercialQuote.objects.filter(status=CommercialQuote.Status.LOST, decided_at__date__gte=start, decided_at__date__lte=end):
        loss_reasons[quote.outcome_reason.strip() or "Reason not recorded"] += 1

    quote_history = []
    for version in QuoteVersion.objects.filter(created_at__date__gte=start, created_at__date__lte=end).select_related("quote__opportunity__company", "quote").order_by("-created_at", "-pk"):
        exact_total = version.quoted_total
        if exact_total is not None:
            amount_label = format(exact_total, ".2f")
        elif version.quote_amount_min is not None and version.quote_amount_max is not None:
            amount_label = f"{version.quote_amount_min:.2f} – {version.quote_amount_max:.2f} (range)"
        else:
            amount_label = "Not recorded"
        company = version.quote.opportunity.company
        accepted_at = agreement_time_by_version.get(version.pk)
        decision_at = accepted_at or (version.quote.decided_at if version.quote.status != CommercialQuote.Status.OPEN else None)
        quote_history.append({
            "client": company.name if company else "Client not recorded",
            "opportunity": version.quote.opportunity.title,
            "version": version.version,
            "currency": version.currency,
            "amount": amount_label,
            "status": version.get_status_display(),
            "decision_at": _local_date(decision_at) if decision_at else None,
        })
    negotiated_differences = defaultdict(lambda: {"difference": ZERO, "compared": 0, "not_comparable": 0})
    for agreement in agreements_in_period:
        row = negotiated_differences[agreement.currency]
        quoted_total = agreement.quote_version.quoted_total
        if quoted_total is None or agreement.currency != agreement.quote_version.currency:
            row["not_comparable"] += 1
        else:
            row["difference"] += original_agreed_amount(agreement) - quoted_total
            row["compared"] += 1

    repeat_revenue = defaultdict(lambda: ZERO)
    agreements_seen_by_client = defaultdict(int)
    for agreement in agreement_rows:
        opportunity = agreement.quote_version.quote.opportunity
        key = ("company", opportunity.company_id) if opportunity.company_id else ("opportunity", opportunity.pk)
        if agreements_seen_by_client[key] and start <= _local_date(agreement.created_at) <= end:
            _add_amount(repeat_revenue, agreement.currency, original_agreed_amount(agreement))
        agreements_seen_by_client[key] += 1

    recurring_by_currency = defaultdict(lambda: {"monthly": ZERO, "quarterly": ZERO, "annual": ZERO, "monthly_equivalent": ZERO, "invoiced": ZERO, "collected": ZERO})
    weekly_recurring_hours = ZERO
    for recurring in RecurringEngagement.objects.filter(active=True).select_related("agreement__project"):
        row = recurring_by_currency[recurring.currency]
        row[recurring.cadence] += recurring.amount
        divisor = {RecurringEngagement.CADENCE_MONTHLY: Decimal("1"), RecurringEngagement.CADENCE_QUARTERLY: Decimal("3"), RecurringEngagement.CADENCE_ANNUAL: Decimal("12")}[recurring.cadence]
        row["monthly_equivalent"] += recurring.amount / divisor
        if recurring.included_hours is not None:
            period_weeks = {RecurringEngagement.CADENCE_MONTHLY: Decimal("4.33"), RecurringEngagement.CADENCE_QUARTERLY: Decimal("13"), RecurringEngagement.CADENCE_ANNUAL: Decimal("52")}[recurring.cadence]
            weekly_recurring_hours += recurring.included_hours / period_weeks
    for draft in RecurringInvoiceDraft.objects.filter(
        invoice__status=Invoice.Status.ISSUED,
        invoice__issue_date__gte=start,
        invoice__issue_date__lte=end,
    ).select_related("invoice"):
        recurring_by_currency[draft.invoice.currency]["invoiced"] += draft.invoice.total
    recurring_allocations = PaymentAllocation.objects.filter(invoice__recurring_draft__isnull=False).filter(
        Q(payment__received_on__gte=start, payment__received_on__lte=end)
        | Q(reversals__reversed_on__gte=start, reversals__reversed_on__lte=end)
    ).distinct().select_related("payment", "invoice").prefetch_related("reversals")
    for allocation in recurring_allocations:
        if start <= allocation.payment.received_on <= end:
            recurring_by_currency[allocation.payment.currency]["collected"] += allocation.amount
        reversed_in_window = sum((item.amount for item in allocation.reversals.all() if start <= item.reversed_on <= end), ZERO)
        recurring_by_currency[allocation.payment.currency]["collected"] -= reversed_in_window

    work_hours_by_currency = defaultdict(lambda: ZERO)
    work_hours_by_project_currency = defaultdict(lambda: ZERO)
    for worklog in WorkLog.objects.filter(worked_on__gte=start, worked_on__lte=end).select_related("project__agreement"):
        currency = worklog.project.agreement.currency
        work_hours_by_currency[currency] += worklog.hours
        work_hours_by_project_currency[(worklog.project_id, currency)] += worklog.hours
    cash_by_project_currency = defaultdict(lambda: ZERO)
    fees_by_project_currency = defaultdict(lambda: ZERO)
    project_allocations = PaymentAllocation.objects.filter(invoice__project__isnull=False).filter(
        Q(payment__received_on__gte=start, payment__received_on__lte=end)
        | Q(reversals__reversed_on__gte=start, reversals__reversed_on__lte=end)
    ).distinct().select_related("payment", "invoice__project").prefetch_related("reversals")
    for allocation in project_allocations:
        payment = allocation.payment
        key = (allocation.invoice.project_id, payment.currency)
        if start <= payment.received_on <= end:
            cash_by_project_currency[key] += allocation.amount
            if payment.amount:
                fees_by_project_currency[key] += payment.fees * allocation.amount / payment.amount
        cash_by_project_currency[key] -= sum(
            (reversal.amount for reversal in allocation.reversals.all() if start <= reversal.reversed_on <= end), ZERO,
        )
    project_expenses = defaultdict(lambda: ZERO)
    for expense in Expense.objects.filter(spent_on__gte=start, spent_on__lte=end, project__isnull=False):
        project_expenses[(expense.project_id, expense.currency)] += expense.amount
    actual_effective = {}
    for currency, hours in work_hours_by_currency.items():
        net = ZERO
        for key, project_hours in work_hours_by_project_currency.items():
            project_id, item_currency = key
            if item_currency != currency or not project_hours:
                continue
            net += cash_by_project_currency.get(key, ZERO)
            net -= fees_by_project_currency.get(key, ZERO)
            net -= project_expenses.get(key, ZERO)
        actual_effective[currency] = net / hours if hours else None

    config = AcquisitionRankingConfig.objects.order_by("pk").first()
    weekly_capacity = config.weekly_capacity_hours if config else None
    known_headroom = weekly_capacity - weekly_recurring_hours if weekly_capacity is not None else None
    unknown_project_commitments = Project.objects.exclude(status__in=[Project.Status.COMPLETED, Project.Status.ARCHIVED]).count()

    return {
        "sources": [source_rows[key] for key in sorted(source_rows, key=str.casefold)],
        "acquisition": {
            "discovered": len(discoveries),
            "qualified": len(qualification_count_by_id),
            "qualification_rate": discovery_to_qualification["rate"],
            "outreach": sent_count,
            "unique_sent": unique_sent,
            "replies": reply_count,
            "reply_rate": response["rate"],
            "discovery_calls": calls.count(),
            "proposal_acceptance": proposal_acceptance["rate"],
            "proposal_accepted": proposal_acceptance["numerator"],
            "proposal_decisions": proposal_acceptance["denominator"],
            "won": len({event.opportunity_id for event in won_events}),
            "lost": len({event.opportunity_id for event in lost_events}),
            "median_conversion_days": median_conversion_days,
            "loss_reasons": [{"reason": reason, "count": count} for reason, count in sorted(loss_reasons.items())],
            "cohorts": {
                "response": response,
                "discovery_to_qualification": discovery_to_qualification,
                "qualified_to_contacted": qualified_to_contacted,
                "contacted_to_discovery_call": contacted_to_call,
                "proposal_acceptance": proposal_acceptance,
                "lead_to_client": lead_to_client,
            },
        },
        "finance": {
            "agreed": agreed,
            "issued": issued,
            "receipts": dict(sorted(receipts.items())),
            "refunds": dict(sorted(refunds.items())),
            "fees": fees,
            "expenses": expenses,
            "outstanding": dict(sorted(outstanding.items())),
            "overdue": dict(sorted(overdue.items())),
            "repeat_client_revenue": dict(sorted(repeat_revenue.items())),
            "effective_hourly": dict(sorted(actual_effective.items())),
            "work_hours": dict(sorted(work_hours_by_currency.items())),
        },
        "recurring": {currency: values for currency, values in sorted(recurring_by_currency.items())},
        "pricing": {
            "quote_history": quote_history,
            "negotiated_differences": {currency: values for currency, values in sorted(negotiated_differences.items())},
        },
        "capacity": {
            "configured_weekly_hours": weekly_capacity,
            "known_recurring_hours_weekly": weekly_recurring_hours,
            "known_recurring_headroom": known_headroom,
            "unknown_project_commitments": unknown_project_commitments,
            "complete": False,
        },
        "period": {"start": start, "end": end, "as_of": timezone.localdate()},
    }
