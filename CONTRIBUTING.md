# Contributing

ASCEND is a local-first, single-owner freelance operations application. Contributions should preserve its data safety and manual-review model.

## Before opening a change

1. Keep the change focused on an existing documented requirement or a verified defect.
2. Do not add credentials, owner or client records, private reference documents, production database copies, or raw QA artifacts.
3. Do not add paid APIs, mandatory cloud services, unsolicited messaging, prohibited scraping, or a mandatory LLM dependency.
4. Preserve provenance, owner confirmation, currency separation, and immutable commercial/document history.
5. Add or update focused tests for changed behavior and run the applicable Django checks.

## Local validation

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python manage.py check
& $python manage.py makemigrations --check --dry-run
& $python manage.py test --verbosity 1
```

Browser tests require the optional packages in `requirements-browser.txt` and a locally installed Playwright Chromium browser. State clearly which commands were run and report failures or gaps without implying they passed.
