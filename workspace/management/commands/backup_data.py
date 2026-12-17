from django.core.management.base import BaseCommand, CommandError

from workspace.backup import build_backup


class Command(BaseCommand):
    help = "Create and integrity-check a local SQLite and reference-PDF backup archive."

    def handle(self, *args, **options):
        try:
            path = build_backup()
        except Exception as exc:
            raise CommandError(f"Backup failed: {exc}") from exc
        self.stdout.write(self.style.SUCCESS(f"Created verified local backup: {path}"))
