# ASCEND owner operating guide

ASCEND keeps business records on this computer. It does not send outreach, accept work, issue an invoice, or record a payment on your behalf. Use this short path to turn an owner-selected source into a reviewed client conversation.

## First-use checklist

1. Start ASCEND with `.\start_ascend.ps1` and sign in with the owner account created during setup. There is no default password or public signup.
2. Open **Settings** and complete the professional identity you want to use in client documents.
3. Review imported capability claims and approve only statements you can support. Check the canonical 18-service catalogue and choose services that match your current work.
4. Set acquisition preferences and optional daily targets. A target is a reminder; it is not a performance forecast.
5. Review the source policy before enabling any individual RSS/Atom feed. No source is enabled by default. Manual discovery works without a feed or Internet connection.
6. Create a local backup from **Settings** and store it somewhere protected. Backups include the local database and private reference documents. Browser-local intake drafts are not included.

## Daily acquisition workflow

1. Open **Discover** and choose a search pack for freelance requirements, backend/API work, AI integration, automation, bug fixing, agency subcontracting, training, or maintenance. Add service, region, and engagement terms; ASCEND opens your search for you and does not scrape the results.
2. Capture only a result you selected and inspected. Use **Quick capture** for pasted text and a source link, or import an owner-supplied `.eml`, CSV, or JSON file. Bulk imports show a preview and require confirmation. Preserve the original link and source evidence.
3. Review the candidate in the discovery inbox. Correct deterministic field suggestions, classify the engagement, check evidence, and resolve duplicate suggestions. Unknown date, budget, contacts, client intent, and compensation should stay blank until supported.
4. Shortlist or investigate a promising candidate. Promote it to the qualified pipeline only when the evidence supports a genuine freelance, contract, subcontract, training, or direct prospect opportunity. A company profile alone is not evidence of buying demand.
5. Match approved catalogue services and professional evidence. Draft a concise, specific message, check every factual claim, and copy it to your chosen channel. Send it manually. Record a sent event only after you actually send it; record replies and follow-ups as they happen.
6. Use **Today** for due follow-ups, replies, calls, commercial decisions, delivery deadlines, and payment actions. Expand secondary sections when needed. Counts reflect persisted records, not estimates.

## From conversation to collected payment

For a serious lead, tailor a client questionnaire and record actual answers separately from your interpretation. Review stale/conflicting intake drafts before applying them. Prepare the appropriate quote and confirm the currency, model, scope, tax inputs, expenses, discount, and contingency. Owner-entered tax values are not tax advice. Keep negotiation floors private.

Record written agreement evidence and the agreed amount before creating delivery work. Use the project workspace for milestones, worklogs, approved changes, invoices, and payment records. An approved scope change affects future commercial schedules only after you explicitly apply it; historical issued invoices remain unchanged. Recurring runs create drafts only. Record receipts only when money has arrived.

For a technical training agreement, open its project workspace to confirm the curriculum, contracted session count, duration and per-session rate. New agreements require an explicit contractual rate; a quotation target is never copied as the agreed price. Negotiated totals need owner-recorded client evidence, and each contracted session keeps an exact amount allocation so rounding and discounts reconcile. Schedule each session; record whether it was completed, cancelled or rescheduled and enter preparation hours separately. Approved additional sessions require both client approval evidence and an explicit rate. Add only completed, unbilled sessions to a draft invoice. ASCEND checks all previously allocated contracted training lines plus the sessions being added in one transaction and refuses any total above the agreement amount; approved extra sessions remain separate. Once a completed session has a billing snapshot, historical reconciliation cannot overwrite it. Use an approved amendment for changed future terms. ASCEND has no in-app correction workflow for an already saved session snapshot; any exception requires a separate owner-reviewed record with supporting evidence, and the original snapshot must remain preserved. Existing historical training rows are intentionally marked unverified after the new migration: review their original terms, confirm the engagement rate in its curriculum form, and reconcile each completed legacy session's rate and billable amount from evidence before invoicing. ASCEND will not infer those values from an old quote. Issued invoices and delivered-session amounts remain unchanged.

For a client-facing PDF, open its preview, review the contents, and explicitly confirm finalization. If its source terms or professional identity change while rendering, ASCEND rejects the finalization and asks you to refresh and reconfirm the preview. The local snapshot stores exact PDF bytes, a source snapshot, revision, timestamps, and SHA-256 hashes. Downloading or opening a PDF does not send it, create client acceptance, issue an invoice, or record payment. Record issue, manual send, acceptance or supersession as a separate action against the exact finalized document; acceptance requires that exact PDF to have a prior send event and not have been superseded. Older agreements without exact PDF lifecycle evidence remain historical; ASCEND does not synthesize acceptance records for them. The snapshot and event history are included in database backups.

To validate the actual Windows `DEBUG=False` runtime using isolated synthetic data, run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\validate_local_runtime.ps1 -Port 18080`. It refuses an occupied port, verifies the fixture database is a fresh temporary database distinct from the configured owner database, and records HTTP errors separately from network failures. Review the report, screenshots, failure report (if any), and server logs under the temporary path printed by the script. Do not run this check against the active owner database. The owner supplied a passing runtime report on 2026-12-08; this release subsequently added favicon/title checks, so rerun the validator to accept those final changes.

## Discovery and source limits

The assisted workflow supports manual search packs, quick capture, CSV/JSON, and owner-supplied email files. Live validation reached zero external opportunity endpoints and collected zero records; do not interpret the search workflow as proven live automated acquisition. WWR data persistence is not permitted by the reviewed terms. Remote OK use remains unresolved, Remotli could not be reached in the reviewed validation, and Hacker News permission for commercial prospect discovery is not established. Keep those sources disabled. Read the current source research register before changing a source decision.

## Local data safety

This section applies to the local Windows installation. For an optional cloud-hosted copy, review [Render deployment and data handling](DEPLOY_RENDER.md): it is a separate empty database stored by Render, not the local owner database.

- Keep ASCEND bound to `127.0.0.1`; do not expose it to a network.
- Before an update with a new migration, stop ASCEND, create a verified backup with `& .\.venv\Scripts\python.exe manage.py backup_data`, run `& .\.venv\Scripts\python.exe manage.py migrate --noinput`, then restart. Do not migrate while a live server or another ASCEND process is using the database.
- Create a backup before migration or restore work. For restore, stop all ASCEND processes and use `manage.py restore_data <backup.zip> --confirm --app-stopped` only after checking the selected archive. Restore stages and validates data and retains rollback capability.
- Database backups contain sensitive business data and imported reference text. Protect them like client documents.
- Intake autosaves live in browser storage. They are not in SQLite backups. Resolve, export, or discard important browser drafts before changing devices or browser profiles.
- Create a sanitized source archive with `.\.venv\Scripts\python.exe manage.py export_source --output exports/ASCEND-source.zip`. The output path must not already exist. The archive excludes owner data and private reference documents; still scan and protect the archive before sharing.
- Rotate the local Django secret after exposure. Generate a new value with `.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(64))"`, set it as `ASCEND_SECRET_KEY`, then restart ASCEND. Never place a secret in the source tree or export.

For source permissions and restore safeguards, see [Source policy](SOURCE_POLICY.md) and [Source research register](SOURCE_RESEARCH_REGISTER.md). The public release summary lists the known implementation limits in [RELEASE_STATUS.md](RELEASE_STATUS.md).
