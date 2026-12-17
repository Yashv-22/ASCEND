# Data model

All records are stored in local SQLite. Money uses `Decimal` and a three-letter currency code; unknown values remain null rather than zero. Date/time fields use the owner's configured timezone. User text is kept escaped on output.

## Acquisition

- **Service / ServiceVersion** — Canonical owner-editable service catalogue with prior snapshots.
- **ReferenceDocument / ReferencePage** — Source filename, SHA-256, page count and extracted page text. Scanned pages are not OCRed.
- **CapabilityClaim** — Sourced claim with explicit owner approval before use in outreach.
- **SearchPack** — Owner-maintained query and filter that creates a manual browser search link.
- **DiscoverySourceConfig / DiscoveryRun** — Source identity, category, docs and policy URLs, owner permission evidence, acquisition method, authentication/cost notes, request limits, retention, last policy verification, opt-in state, bounded polling configuration, synchronization cursor and health history.
- **DiscoveryItem** — Separate pre-pipeline inbox record with source URL/ID, source text, publication and collection time, explicit engagement classification, extracted technical requirements, evidence references, geographic/compensation/contact facts, review state, rejection reason and duplicate links. Exact repeats are skipped; cross-source and near duplicates remain reviewable. Promotion requires an explicit owner action.
- **AcquisitionRankingConfig** — Owner-configurable heuristic weights, evidence threshold, exclusion filters, region, weekly capacity and daily acquisition targets. It stores no win probability.
- **AgencyPartnership / AgencyInteraction / AgencyOutreachDraft** — Prospective agency relationship separated from confirmed subcontract demand, with source evidence, published contact evidence, service and portfolio alignment, interactions, follow-up, reviewed drafts and manually recorded sends.
- **Company / Contact** — Separated, optional records. A contact method requires published provenance; opt-out suppresses future contact.
- **Opportunity / Evidence / Activity** — Lead stage, source facts and history. A won stage requires a recorded written agreement reference in P0; P1 creates an Agreement record from a sent quote.
- **OutreachDraft / FollowUpTask** — Local draft and owner-controlled manual follow-up. Saving or copying does not send; reply and opt-out stop reminders.
- **DiscoveryCall** — Owner-entered appointment linked to one opportunity, with scheduled time, private preparation notes, completion/cancellation state and optional outcome summary. A conditional uniqueness constraint prevents repeated scheduled submissions for the same opportunity/time. Scheduling does not send an invitation.

## Scope, commercial terms and delivery

- **DiscoveryBrief** — Ten optional intake sections saved as a versioned JSON snapshot with separate client wording and owner interpretation. Approval evidence and date freeze the version. Saves use the latest `updated_at` value as an optimistic conflict token; stale browser submissions are preserved for explicit review. The browser-local recovery copy is not a database record or included in SQLite backups.
- The blank client questionnaire export is generated from owner-selected generic topics, does not contain DiscoveryBrief data, and is not persisted. Printable HTML and JSON exports are supported; finalized questionnaire PDFs are stored as immutable documents with their snapshots and content hashes.
- **Requirement** — Scoped requirement with priority, source, test method, acceptance criteria and included/excluded flag.
- **CommercialQuote / QuoteVersion** — Revision history, service selections, exact inputs or an explicit estimate range, payment terms, client costs and owner-only calculator inputs. Only owner-confirmed manual send status advances the commercial workflow.
- **Agreement** — Written reference, approval evidence, owner-confirmed currency and net scope amount. It is linked to one exact sent QuoteVersion.
- **Project / Milestone / AcceptanceRecord / WorkLog / ChangeRequest** — Delivery scope, due dates, dependencies, acceptance evidence, hours and manually sent / decided change requests. Work logs require evidence when marked approved. An approved change is not applied automatically.
- **ChangeApplication** — One-time, transactional owner application of an approved change request. Stores before/after agreement, project, milestone, invoice and schedule snapshots plus the signed amendment / verification reference. Repeat application is blocked; another revision needs another approved request.
- **FutureInvoiceScheduleItem** — Owner-maintained planned invoice date, amount, currency, description and optional milestone. Applying a revised schedule marks prior unissued plans superseded and creates replacement plans. These records do not create, issue or send invoices.

## Invoices and cash

- **InvoiceSequence / Invoice / InvoiceLine** — Local invoice numbering, editable draft, issue details, identity snapshots, owner-supplied tax and item lines. Issuance requires confirmed owner/client identity, valid dates and owner payment instructions.
- **WorkLogInvoiceAllocation** — Hours from approved billable work logs assigned to invoice lines. Voided drafts release their hours for a replacement invoice.
- **Payment / PaymentAllocation / PaymentReversal** — Actual receipt, original currency, fee, invoice allocation and explicit refund. Partial receipts affect balance; an allocation cannot exceed the receipt or invoice balance.
- **CreditNote** — Separate explicit adjustment to an unpaid issued invoice. It changes invoice balance but does not count as cash received.
- **Expense** — Actual owner-entered business cost kept separate from contract values, invoices, receipt cash and processor fees.
- **RecurringEngagement** — Owner-maintained retainer amount, currency, monthly/quarterly/annual cadence, next billing date, renewal review date and active state. Finance shows a review reminder.
- **RecurringInvoiceDraft** — Idempotency and schedule snapshot linking an owner-configured billing date, amount and currency to one local Invoice. Draft generation advances the recurrence date transactionally. Invoice issue/due dates and tax remain unset for owner review; generation never sends or marks the invoice issued or paid. Unique engagement/date constraints prevent duplicate schedule entries. This table records scheduled invoice dates, not guaranteed service coverage periods.

## Integrity and reporting rules

Database constraints protect unique versions, positive agreement amounts, nonnegative quote inputs and amount ranges, milestone positions, invoice total arithmetic and positive receipts/allocations/refunds. Transactional services enforce cross-record rules such as fixed milestone totals, exact quote-to-agreement currency, same-currency payment allocation, no over-allocation, and refund/credit limits. Scope-change application verifies approved status, amendment evidence, price impact, pending milestone totals and any replacement invoice schedule against issued net invoices. Historical milestone records with work, acceptance or invoices cannot be rewritten by this workflow.

Source imports are previewed and duplicate-safe. A prospective agency or discovery candidate does not become a confirmed client until owner promotion. RSS run failures are stored separately from candidate records. Restore stages an archive in a temporary location, validates manifest and checksums, SQLite integrity, foreign keys and schema migrations, then creates a pre-restore backup and rollback database before replacing a stopped local database.

The finance view groups by original currency. It never adds INR to USD or infers an exchange rate. Agreed scope, issued invoices, actual receipts, refunds, fees and expenses are separate quantities; quote, contract and invoice amounts are not added together as revenue.
