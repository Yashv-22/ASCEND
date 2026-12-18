# ASCEND

**Local-first freelance client acquisition and revenue operations**

ASCEND is a private, single-owner Django application for organizing freelance opportunities from first evidence through outreach, commercial agreement, delivery, invoicing, and recorded payment. It runs on the owner's computer and stores business data in a local SQLite database.

> **Release status:** v1.0 Operational Beta. ASCEND is a usable local application, not a hosted product or a completed implementation of every item in the original specification. See [release status](docs/RELEASE_STATUS.md) for the recorded evidence and known gaps.

## What it does

- **Find and review prospects:** manual search packs, quick capture, owner-supplied CSV, JSON and `.eml` imports, an evidence-preserving discovery inbox, duplicate suggestions, service matching, and a separate agency partnership workspace.
- **Prepare owner-reviewed outreach:** evidence-backed drafts, manually recorded sends, replies, follow-ups, and discovery calls. ASCEND does not send messages.
- **Manage commercial work:** intake briefs, versioned quotes, written-agreement records, projects, milestones, scope amendments, and technical training sessions.
- **Create client documents locally:** questionnaires, proposals, quotations, statements of work, scope amendments, handover records, invoices, credit notes, and payment receipts. Finalized PDFs preserve their source snapshot and exact bytes.
- **Track actual cash:** invoices, partial receipts, allocations, refunds, credits, expenses, fees, and currency-separated summaries. Potential pipeline value is not reported as collected income.

ASCEND does not promise income, infer client intent from a company profile, or treat a heuristic ranking as a probability of winning work. Unknown budgets, dates, contact details, and requirements remain unknown.

## Product principles

- Local-first storage with SQLite; no cloud service is required.
- No mandatory paid APIs, subscriptions, LLMs, or external runtime assets.
- External discovery is opt-in and read-only. Source permission must be reviewed for the intended use; unverified sources remain disabled.
- No unauthorized scraping, contact harvesting, or automated outreach.
- Every outbound message requires owner review and manual sending.
- Supplied business documents, client data, credentials, database files, backups, and QA artifacts are not part of this public source repository.

## Technology

| Area | Implementation |
| --- | --- |
| Application | Python, Django 5.2, server-rendered templates |
| Storage | Local SQLite with Django migrations; optional single-instance Render deployment uses a mounted persistent disk |
| Interface | Local CSS and vanilla JavaScript, served by WhiteNoise |
| Client PDFs | ReportLab Platypus, validated with pypdf |
| Optional browser QA | Playwright and Chromium |

The project has no Node build step, CDN dependency, payment gateway, public signup, or required network service.

## Repository layout

```text
ascend/                 Django project settings and URL configuration
workspace/              Business domain, forms, views, services, migrations, tests
  discovery_adapters/   Bounded local and opt-in RSS/Atom adapters
  management/commands/  Local setup, backup, restore, import, and scheduling commands
templates/              Server-rendered application pages
static/                 Local CSS, JavaScript, and favicon
scripts/                Local runtime and isolated QA tooling
docs/                   Architecture, data model, source policy, and operating guides
```

## Run locally on Windows

Python 3.14 is the validated runtime. Use another Python version only after confirming the pinned dependencies and test suite work there.

```powershell
py -3.14 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
& $python manage.py migrate
& $python manage.py seed_services
& $python manage.py createsuperuser
```

Start the local server with the repository script:

```powershell
.\start_ascend.ps1
```

Then open <http://127.0.0.1:8000/> and sign in with the account created interactively. ASCEND does not ship with a default account or password. The startup script binds to loopback and uses `DEBUG=False`.

For a Python shell that already has the environment set up, the equivalent startup is:

```powershell
& $python manage.py runserver 127.0.0.1:8000
```

For personal local use, keep the server on loopback. The default application remains local-first and does not require cloud services. An optional Render deployment changes where new records are stored and makes the login page Internet-accessible; review its costs and data handling before using it.

### Optional Render hosting

The repository includes a paid, persistent-disk Render Blueprint for an owner-supervised beta. It starts with an empty cloud database and never imports the local owner database. Current baseline cost is about $7.25 USD/month before tax and any usage charges. Render's free filesystem is ephemeral, so it is not configured for business records. Read [Render deployment and data-handling instructions](docs/DEPLOY_RENDER.md) before creating a service.

### Optional private reference documents

The application can import owner-supplied reference PDFs into the local database. Those documents are private and intentionally absent from this repository. Only run `manage.py import_reference_docs` after placing documents you are authorized to use in the locally ignored `reference_docs/` directory. Do not commit those files or share a database or backup containing them.

## Configuration and local data

By default, SQLite data and the generated Django secret are kept under the ignored `data/` directory. Optional environment variables are documented in [`.env.example`](.env.example); the application does not automatically load an `.env` file. Never commit a populated `.env`, `data/` directory, database, backup, client attachment, or generated business document.

The app can be used offline after dependencies are installed, except when the owner deliberately uses an external discovery source. Browser-local intake drafts are stored in that browser and are not part of SQLite backups.

## Tests and local checks

Run the Django checks and regression suite from the repository root:

```powershell
& $python manage.py check
& $python manage.py makemigrations --check --dry-run
& $python manage.py test --verbosity 1
```

The optional real-browser suite is development-only:

```powershell
& $python -m pip install -r requirements-browser.txt
& $python -m playwright install chromium
& $python manage.py test workspace.test_browser_workflows --verbosity 2
```

For an isolated Windows `DEBUG=False` runtime check, use `scripts/validate_local_runtime.ps1`. The persistent synthetic QA scripts and safe handling notes are covered in the [local QA guidance](docs/QA_HANDOFF_PUBLIC.md); QA credentials and artifacts must remain local.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Data model](docs/DATA_MODEL.md)
- [Source and privacy policy](docs/SOURCE_POLICY.md)
- [Source research register](docs/SOURCE_RESEARCH_REGISTER.md)
- [Owner operating guide](docs/OWNER_OPERATIONS.md)
- [Release status and limitations](docs/RELEASE_STATUS.md)
- [Optional Render deployment](docs/DEPLOY_RENDER.md)

## License

No license has been included. Public visibility does not grant permission to use, copy, modify, or redistribute this code. A license can be added after the project owner selects one.

## Security

Do not open a public issue containing credentials, personal data, client records, a database, backup archive, or raw browser trace. See [SECURITY.md](SECURITY.md) for reporting guidance.
