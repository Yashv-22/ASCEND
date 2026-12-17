"""Create a source-only archive without local records or owner documents."""

import hashlib
import json
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


ALLOWED_SUFFIXES = {
    ".py", ".md", ".txt", ".html", ".css", ".js", ".json", ".toml",
    ".yml", ".yaml", ".ini", ".cfg", ".ps1", ".bat", ".svg", ".ico",
}
EXCLUDED_DIRECTORIES = {
    ".git", ".venv", "venv", "node_modules", "data", "reference_docs",
    "attachments", "exports", "backups", "tmp", "staticfiles", "__pycache__",
    ".devtools", ".playwright-browsers", "browser-artifacts", "playwright-report",
    "test-results", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}
EXCLUDED_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".zip", ".pdf", ".eml", ".log", ".pem", ".key"}
EXCLUDED_RUNTIME_SUFFIXES = {".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal", ".db-wal", ".db-shm", ".db-journal"}


def _source_files(root):
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root)
        if any(part.casefold() in EXCLUDED_DIRECTORIES for part in relative.parts):
            continue
        name = path.name.casefold()
        suffix = path.suffix.casefold()
        if name == ".env" or name.endswith(".env") or name.startswith(".env.") or name in {"secret_key", "credentials.json"}:
            continue
        if suffix in EXCLUDED_SUFFIXES or any(name.endswith(value) for value in EXCLUDED_RUNTIME_SUFFIXES) or (suffix not in ALLOWED_SUFFIXES and name != ".gitignore"):
            continue
        if any(part.casefold().startswith("ascend-browser-failure-") for part in relative.parts):
            continue
        yield path


class Command(BaseCommand):
    help = "Export source and engineering documentation only; excludes local records, secrets, backups and reference PDFs."

    def add_arguments(self, parser):
        parser.add_argument("--output", help="Archive path (default: exports/ASCEND-source-<UTC timestamp>.zip).")

    def handle(self, *args, **options):
        root = Path(settings.BASE_DIR).resolve()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = Path(options["output"]) if options["output"] else root / "exports" / f"ASCEND-source-{stamp}.zip"
        if not output.is_absolute():
            output = root / output
        output = output.resolve()
        if output.exists():
            raise CommandError("The selected source archive already exists; choose a new output path to avoid overwriting it.")
        output.parent.mkdir(parents=True, exist_ok=True)
        files = sorted(_source_files(root), key=lambda item: item.relative_to(root).as_posix().casefold())
        manifest = {
            "archive_type": "ASCEND source-only export",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": [
                {
                    "path": path.relative_to(root).as_posix(),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
                for path in files
            ],
        }
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="ascend-source-", suffix=".zip", dir=output.parent, delete=False) as temporary:
                temporary_path = Path(temporary.name)
            with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                for path in files:
                    archive.write(path, path.relative_to(root).as_posix())
                archive.writestr("SOURCE_EXPORT_MANIFEST.json", json.dumps(manifest, indent=2, sort_keys=True))
            os.replace(temporary_path, output)
        finally:
            if temporary_path and temporary_path.exists():
                temporary_path.unlink()
        self.stdout.write(self.style.SUCCESS(f"Source-only export created: {output} ({len(files)} source files; local data and owner documents excluded)."))
