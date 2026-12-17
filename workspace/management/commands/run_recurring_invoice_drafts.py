from datetime import date

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from workspace.services import generate_recurring_invoice_drafts


def parse_iso_date(value):
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError("--as-of must use YYYY-MM-DD.") from exc


class Command(BaseCommand):
    help = "Create bounded, idempotent draft invoices for due owner-configured retainers. Drafts are never issued or sent."

    def add_arguments(self, parser):
        parser.add_argument("--as-of", help="Use this local date for a repeatable run (YYYY-MM-DD).")
        parser.add_argument("--max-per-engagement", type=int, default=12, help="Maximum overdue cycles to create per retainer (1-24).")

    def handle(self, *args, **options):
        as_of = parse_iso_date(options["as_of"]) if options["as_of"] else None
        try:
            result = generate_recurring_invoice_drafts(
                as_of=as_of,
                max_per_engagement=options["max_per_engagement"],
            )
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc

        self.stdout.write(self.style.SUCCESS(f"Created {len(result['created'])} recurring invoice draft(s)."))
        for item in result["created"]:
            self.stdout.write(f"Invoice {item['invoice_number']} scheduled for {item['scheduled_for']}; draft only.")
        for item in result["skipped"]:
            self.stderr.write(self.style.WARNING(f"Engagement {item['engagement_id']} skipped: {item['reason']}"))
        for item in result["still_due"]:
            self.stderr.write(self.style.WARNING(f"Engagement {item['engagement_id']} remains due from {item['next_billing_date']}; run again after reviewing."))
