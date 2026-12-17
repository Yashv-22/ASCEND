# Architecture

## Application shape

ASCEND is a compact Django monolith with one server-rendered `workspace` app, built-in authentication, SQLite through the ORM and local CSS/vanilla JavaScript. It binds to `127.0.0.1`; there is no public signup, external asset, background worker, crawler, cloud dependency, payment gateway or LLM dependency.

Views validate forms and call short transactional domain functions for discovery runs, duplicate-safe inbox imports, promotion, agency records, stages, manual outreach, scope/quote versions, agreements, projects, invoicing, backup restore and payment allocation. Django templates escape user-entered text by default. Mutations use POST and CSRF. All business routes require sign-in. The owner creates their account interactively; no credential is seeded.

SQLite transactions use `BEGIN IMMEDIATE` with a 20-second busy timeout. SQLite does not implement row-level `select_for_update()` locks; acquiring its writer reservation when an atomic business transaction starts serializes local read-then-write operations across processes. Keep those transactions short and retain database uniqueness and conditional-update guards for idempotency and optimistic concurrency.

Private runtime state lives in ignored `data/` (SQLite, local secret and backups). Supplied business PDFs remain in `reference_docs/`; the import command stores source filename, hash and searchable page text in SQLite. Extraction does not OCR scanned pages. Backup archives include the local DB and private reference documents.

## Acquisition flow (P0)

```mermaid
flowchart LR
  O[Owner] --> S[Manual search packs or local files]
  S --> W[Manual capture or permitted source adapter]
  W --> B[Separate discovery inbox]
  B --> D[Duplicate and source review]
  D --> Q[Explainable acquisition ranking]
  Q -->|Owner confirms| P[Opportunity pipeline]
  P --> R[Editable outreach draft]
  R --> A[Owner confirms actual manual send]
  A --> F[Manual follow-up]
  F --> H[Owner records actual reply]
  H --> C[Owner schedules confirmed discovery call]
  C --> DB[(Local SQLite)]
  S & B & P & R & F --> DB[(Local SQLite)]
```

`DiscoverySourceConfig` holds source-policy evidence, access method, limits, retention, enablement and health. `DiscoveryRun` records success, skips and failures. `DiscoveryItem` preserves source identity, excerpt, unknowns, evidence and review state until an owner promotes it. Manual capture and CSV/JSON/`.eml` imports work offline. The only executable network adapter is owner-configured RSS/Atom: HTTPS, exact host allowlist, public-IP DNS checks, no redirects, bounded timeout/response/item count and XML DTD rejection. The owner attests to permission; ASCEND does not decide it. The Hacker News API source remains disabled because its public API documentation does not resolve permission for commercial prospect discovery.

Manual search packs create links for the owner to inspect. No LinkedIn/Reddit scraping or automated unsolicited messaging is implemented. Service matching and acquisition priority are explainable heuristics, not lead-quality or win-probability predictions. Unknown facts are omitted from scores and shown as unknown.

## Delivery and finance flow (P1)

```mermaid
flowchart LR
  P[Opportunity] --> I[Discovery brief and requirements]
  I --> Q[Versioned quote and private calculator]
  Q --> S[Owner records exact manual send]
  S --> A[Written agreement with approved amount]
  A --> J[Project and milestones]
  J --> N[Draft invoice]
  N --> X[Owner confirms and issues]
  X --> R[Actual receipt and allocation]
  R --> B[Refund, credit, balance and finance view]
  I & Q & A & J & N & R --> DB[(Local SQLite)]
```

Quote floors, owner costs and fees are kept out of the printable proposal. Agreement amount is owner-confirmed net scope excluding tax and client-funded costs. Invoice and receipt currencies remain original; the finance view does not silently convert or combine different currencies. Project start checks fixed-scope milestone totals and agreed upfront-payment terms; an override requires an owner reason.

The intake form keeps a debounced, per-owner and per-tab recovery copy in browser-local storage. Clean forms are never written on navigation. Server saves compare the brief's `updated_at` token and reject stale edits; stale drafts remain until the owner restores, discards or explicitly resolves them. Cross-tab drafts are stored separately and require an owner choice. This browser copy is origin- and browser-specific and is not part of SQLite backups. The current real-browser suite verifies pristine navigation, per-tab autosave and a two-tab stale-version conflict flow. Storage-disabled/quota recovery and logout/relogin behavior remain unverified.

Retainer billing can create due invoice drafts from a project action or `run_recurring_invoice_drafts`. A transaction snapshots each scheduled date, amount and currency, advances the owner-configured cadence, and enforces unique schedule keys. Catch-up per retainer is bounded. The command can be scheduled locally while the computer is running; it does not issue, send or pay invoices.

## Runtime and configuration

- Python 3.14.7, Django 5.2.17, pypdf 6.13.2 and SQLite were inspected in the environment.
- SQLite defaults to `data/ascend.sqlite3`; `ASCEND_DB_PATH` may point elsewhere.
- `ASCEND_SECRET_KEY` overrides the locally persisted `data/secret_key`.
- `ASCEND_DEBUG` defaults to false; `ALLOWED_HOSTS` is loopback-only.
- WhiteNoise serves CSS and JavaScript while `DEBUG=False`. `WHITENOISE_USE_FINDERS` lets the documented local runserver command serve app static assets without a collectstatic deployment step. `runserver_nostatic` prevents Django's development static handler from masking the production-like WhiteNoise path. SecurityMiddleware, CSP, MIME types and `nosniff` protections remain enabled.
- Start the local runtime with `.\start_ascend.ps1`, which checks Django configuration and the required assets before binding the server to `127.0.0.1`. See [README.md](../README.md). Do not expose this local owner application to a LAN or the Internet.

## Known limits

ASCEND v1.0 is an operational beta, not a complete implementation of every specification requirement. Native generation of nine client-facing PDF types, acquisition and finance insights, and a seven-test Playwright suite are recorded in the release history. Automated live opportunity acquisition remains unproven; several browser and commercial edge cases, intake recovery scenarios, analytics measures, and the manual accessibility review remain incomplete or unverified. See [RELEASE_STATUS.md](RELEASE_STATUS.md) for the public summary and limitations. Test counts are historical project evidence; rerun checks against the current checkout before relying on them.
