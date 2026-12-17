from django.core.management.base import BaseCommand, CommandError

from workspace.models import DiscoveryRun, DiscoverySourceConfig
from workspace.services import run_source_discovery


class Command(BaseCommand):
    help = "Run enabled, owner-authorized discovery sources once; suitable for Windows Task Scheduler."

    def add_arguments(self, parser):
        parser.add_argument("--source", help="Run one source by adapter key (for example owner_rss).")

    def handle(self, *args, **options):
        if options["source"]:
            sources = DiscoverySourceConfig.objects.filter(adapter_key=options["source"])
            if not sources.exists():
                raise CommandError("Unknown discovery source adapter key.")
        else:
            sources = DiscoverySourceConfig.objects.filter(enabled=True).order_by("adapter_key")

        if not sources:
            self.stdout.write("No enabled sources to run. Manual discovery remains available.")
            return

        for source in sources:
            run = run_source_discovery(source, run_mode="scheduled")
            summary = (
                f"{source.adapter_key}: {run.get_status_display()} — {run.items_added} added, "
                f"{run.duplicates_skipped} duplicate(s), {run.row_errors} invalid row(s)"
            )
            if run.error_summary:
                summary += f"; {run.error_summary}"
            if run.status == DiscoveryRun.Status.FAILED:
                self.stderr.write(self.style.ERROR(summary))
            elif run.status == DiscoveryRun.Status.SKIPPED:
                self.stdout.write(self.style.WARNING(summary))
            else:
                self.stdout.write(self.style.SUCCESS(summary))

