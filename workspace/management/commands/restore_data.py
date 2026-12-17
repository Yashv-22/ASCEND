from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from workspace.backup import restore_backup


class Command(BaseCommand):
    help = "Safely validate and restore a local ASCEND SQLite backup archive."

    def add_arguments(self, parser):
        parser.add_argument("archive", help="Path to a verified ASCEND backup .zip archive.")
        parser.add_argument("--confirm", action="store_true", help="Confirm replacement of the local SQLite database.")
        parser.add_argument("--app-stopped", action="store_true", help="Confirm all ASCEND server and management processes using this database are stopped.")

    def handle(self, *args, **options):
        try:
            result = restore_backup(
                Path(options["archive"]),
                confirm=options["confirm"],
                app_stopped=options["app_stopped"],
            )
        except (OSError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"Restored and verified database: {result['database']}"))
        self.stdout.write(f"Pre-restore backup archive: {result['pre_restore_backup']}")
        self.stdout.write(f"Rollback database retained at: {result['rollback_database']}")

