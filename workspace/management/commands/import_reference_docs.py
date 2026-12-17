import hashlib
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from pypdf import PdfReader

from workspace.models import ReferenceDocument, ReferencePage


MAX_FILE_BYTES = 15 * 1024 * 1024
MAX_PAGES = 100


class Command(BaseCommand):
    help = "Import owner-supplied PDFs from reference_docs into the local database with page and hash provenance."

    def handle(self, *args, **options):
        folder = Path(settings.BASE_DIR) / "reference_docs"
        if not folder.is_dir():
            raise CommandError(f"Reference folder not found: {folder}")
        files = sorted(folder.glob("*.pdf"))
        if not files:
            self.stdout.write("No PDF files found; nothing imported.")
            return
        page_count = 0
        for path in files:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise CommandError(f"{path.name} exceeds the 15 MB import limit.")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            try:
                reader = PdfReader(path, strict=True)
                if reader.is_encrypted:
                    raise CommandError(f"{path.name} is encrypted; it was not imported.")
                if len(reader.pages) > MAX_PAGES:
                    raise CommandError(f"{path.name} exceeds the {MAX_PAGES}-page import limit.")
                extracted = [page.extract_text() or "" for page in reader.pages]
            except Exception as exc:
                if isinstance(exc, CommandError):
                    raise
                raise CommandError(f"Could not read {path.name}: {exc}") from exc
            with transaction.atomic():
                document, created = ReferenceDocument.objects.get_or_create(
                    filename=path.name,
                    defaults={"sha256": digest, "page_count": len(extracted), "extraction_status": "text_extracted" if any(t.strip() for t in extracted) else "no_text"},
                )
                changed = not created and (document.sha256 != digest or document.page_count != len(extracted))
                if changed:
                    document.sha256 = digest
                    document.page_count = len(extracted)
                    document.extraction_status = "text_extracted" if any(t.strip() for t in extracted) else "no_text"
                    document.notes = "Source file changed; pages were re-extracted. Verify extracted text against the PDF."
                    document.save()
                if created or changed:
                    document.pages.all().delete()
                    ReferencePage.objects.bulk_create([
                        ReferencePage(document=document, page_number=index, text=text)
                        for index, text in enumerate(extracted, start=1)
                    ])
                page_count += len(extracted)
                note = "unchanged" if not (created or changed) else "imported"
                self.stdout.write(f"{path.name}: {len(extracted)} pages, {note}; {document.extraction_status}.")
        self.stdout.write(self.style.SUCCESS(f"Imported or verified {len(files)} source PDF(s) and {page_count} page(s). No OCR performed."))
