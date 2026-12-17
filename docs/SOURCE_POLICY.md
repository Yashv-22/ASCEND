# Source and outreach policy

## Trusted knowledge

The three PDFs in `reference_docs/` are owner-supplied source material. Their text can be imported locally with `py manage.py import_reference_docs`; source filename, SHA-256 and page number are retained. Extraction is not proof of layout fidelity and does not OCR scanned pages. Correct extracted content through an owner review before relying on it.

The capability statement describes six broad areas: websites/digital products; custom software/apps; backend/APIs; AI systems; automation/CRM/integrations; fixes/optimization/deployment. Its project examples, metrics and personal contact details must not be placed in outbound messages without owner approval. The catalogue contains the canonical 18 services W01-W03, S01-S03, A01-A03, I01-I03, F01-F03 and D01-D03. The questionnaire provides ten optional intake sections; it is a source for the later intake UI, not a collection of client answers.

## Discovery boundaries

- Manual search packs open an owner-inspected URL and do not read search results. Manual capture and owner-selected CSV, JSON and `.eml` files are the offline paths into the discovery inbox.
- The RSS/Atom adapter is opt-in per source. Configure it only after the owner has reviewed the publisher's current technical documentation and usage policy and records explicit permission evidence and a verification date. Public accessibility alone is not permission. Each feed is restricted to one exact HTTPS host, port 443, public DNS addresses, no credentials, no redirects, bounded timeout/body/item count and text-only parsing. Recheck applicable terms before enabling or continuing a feed. RSS content remains untrusted and every item requires owner review.
- Hacker News remains disabled and non-executable in the current build. Its [official API documentation](https://github.com/HackerNews/API) describes public read endpoints, while the [Y Combinator terms](https://www.ycombinator.com/legal/) discuss restrictions on unauthorized scraping and data-gathering. The documentation review did not establish permission for automated commercial prospect discovery; do not enable it on API availability alone. No live Hacker News request has been made.
- LinkedIn automation/scraping, Google result scraping, unauthorized commercial Reddit collection, GitHub email harvesting, CAPTCHA/protection bypass, paid marketplace credits and automated unsolicited messages are prohibited.
- A directory or agency website is not evidence that it is hiring. Record the observed buying signal, URL, excerpt and date; leave unknown details blank.
- Passive owner-directed page inspection only. No vulnerability scans, load tests or claims of defects without evidence and authorization.
- Contact only via an appropriate published business channel and applicable platform rules, law and opt-outs. The app does not certify legal compliance.
- No bulk email, SMTP sender, tracking pixel, account rotation or autonomous outbound integration.

## Claims and untrusted input

Imported/external text is untrusted and rendered as text. It cannot create approved capability claims or change the product's trusted instructions. New claims start as drafts with source and page when available. Outbound drafts can include only owner-approved claims. Owner reviews the message and manually sends it outside ASCEND. Copying text never records a send. Recording an opt-out suppresses draft/send readiness and follow-up work.

## Data handling

The database and backup folder are local and Git-ignored. Do not commit business records, reference PDFs, generated outreach, secrets or backup archives. Keep only necessary source excerpts. JSON/CSV export supports portability; contact fields are redacted by default. Restore validates and stages the archive, checks hashes, SQLite integrity, foreign keys and schema compatibility, makes a pre-restore backup and keeps a rollback copy. It requires the owner to select the archive, confirm the operation and stop all ASCEND processes. Backups contain sensitive local data and should be stored on a device with appropriate OS permissions/disk encryption.
