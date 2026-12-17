"""Owner-recorded lifecycle events bound to immutable finalized PDF bytes."""

from datetime import datetime
from hashlib import sha256
import json

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import DocumentLifecycleEvent, FinalizedDocument


def _event_key(document, kind, occurred_at, evidence, external_reference, related_document):
    payload = {
        "document": document.pk,
        "hash": document.pdf_sha256,
        "kind": kind,
        "occurred_at": occurred_at.isoformat(),
        "evidence": evidence,
        "external_reference": external_reference,
        "related_document": related_document.pk if related_document else None,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


def has_exact_sent_acceptance(document):
    """Return true only when historical acceptance was preceded by a send of the same bytes."""
    for accepted in DocumentLifecycleEvent.objects.filter(
        document=document,
        kind=DocumentLifecycleEvent.Kind.ACCEPTED,
    ).order_by("occurred_at", "pk"):
        if accepted.document_sha256 != document.pdf_sha256:
            continue
        sent = DocumentLifecycleEvent.objects.filter(
            document=document,
            kind=DocumentLifecycleEvent.Kind.SENT,
            document_sha256=accepted.document_sha256,
            occurred_at__lte=accepted.occurred_at,
        ).exists()
        superseded = DocumentLifecycleEvent.objects.filter(
            document=document,
            kind=DocumentLifecycleEvent.Kind.SUPERSEDED,
            occurred_at__lte=accepted.occurred_at,
        ).exists()
        if sent and not superseded:
            return True
    return False


def record_document_lifecycle_event(
    document, *, kind, evidence, occurred_at=None, external_reference="", related_document=None,
):
    """Record use of the exact finalized PDF; repeated identical submissions are idempotent."""
    if kind not in DocumentLifecycleEvent.Kind.values:
        raise ValidationError("Choose a supported document lifecycle event.")
    if not isinstance(document, FinalizedDocument):
        raise ValidationError("Choose an immutable finalized document.")
    evidence = (evidence or "").strip()
    external_reference = (external_reference or "").strip()
    if not evidence:
        raise ValidationError("Record evidence for the actual document event.")
    if sha256(bytes(document.pdf_content)).hexdigest() != document.pdf_sha256:
        raise ValidationError("The stored PDF bytes do not match their finalized SHA-256 hash.")
    if kind == DocumentLifecycleEvent.Kind.SUPERSEDED:
        if not related_document:
            raise ValidationError("Select the later finalized document that superseded this revision.")
        if (
            related_document.pk == document.pk
            or related_document.document_type != document.document_type
            or related_document.source_content_type_id != document.source_content_type_id
            or related_document.source_object_id != document.source_object_id
            or related_document.revision <= document.revision
        ):
            raise ValidationError("A superseding document must be a later revision for the same source and document type.")
    elif related_document:
        raise ValidationError("A related document is only used when recording supersession.")
    occurred_at = occurred_at or timezone.now()
    if timezone.is_naive(occurred_at):
        occurred_at = timezone.make_aware(occurred_at, timezone.get_current_timezone())
    if kind == DocumentLifecycleEvent.Kind.ACCEPTED:
        sent = DocumentLifecycleEvent.objects.filter(
            document=document,
            kind=DocumentLifecycleEvent.Kind.SENT,
            document_sha256=document.pdf_sha256,
            occurred_at__lte=occurred_at,
        ).exists()
        if not sent:
            raise ValidationError("Client acceptance must reference the exact finalized PDF previously recorded as sent.")
        superseded = DocumentLifecycleEvent.objects.filter(
            document=document,
            kind=DocumentLifecycleEvent.Kind.SUPERSEDED,
            occurred_at__lte=occurred_at,
        ).exists()
        if superseded:
            raise ValidationError("A superseded document cannot be recorded as the client's accepted version.")
    if kind == DocumentLifecycleEvent.Kind.SENT and document.document_type in {
        FinalizedDocument.Type.INVOICE, FinalizedDocument.Type.CREDIT_NOTE,
    }:
        issued = DocumentLifecycleEvent.objects.filter(
            document=document,
            kind=DocumentLifecycleEvent.Kind.ISSUED,
            document_sha256=document.pdf_sha256,
            occurred_at__lte=occurred_at,
        ).exists()
        if not issued:
            raise ValidationError("An invoice or credit note must first have an issue event for these exact PDF bytes before it can be recorded as sent.")
    key = _event_key(document, kind, occurred_at, evidence, external_reference, related_document)
    defaults = {
        "document": document,
        "kind": kind,
        "occurred_at": occurred_at,
        "document_sha256": document.pdf_sha256,
        "evidence": evidence,
        "external_reference": external_reference,
        "related_document": related_document,
    }
    try:
        with transaction.atomic():
            event = DocumentLifecycleEvent.objects.create(event_key=key, **defaults)
        return event, True
    except IntegrityError:
        event = DocumentLifecycleEvent.objects.filter(event_key=key).first()
        if event:
            return event, False
        raise
