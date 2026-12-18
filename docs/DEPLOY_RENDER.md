# Optional Render deployment

ASCEND is designed local-first. This optional deployment exposes its login page and application routes on a public `onrender.com` URL, and newly entered business records are stored by Render in the Singapore region. Do not deploy if you need records to remain only on your computer. The deployment starts with a new empty database; it does not upload or import the local owner database.

## Cost and persistence

The included `render.yaml` deliberately uses a paid Starter web service and a 1 GB persistent disk. At the current published Render rates, the baseline is about **$7.25 USD/month before applicable tax** ($7/month compute plus $0.25/GB/month disk). Render can change prices and may apply account, bandwidth, or tax charges; review the Blueprint resource and billing summary before creating it. Free web services lose local files at restart, and free Render Postgres expires after 30 days, so neither is configured for operational business records.

## Create the service from GitHub

1. Ensure `Yashv-22/ASCEND` contains this deployment configuration on the branch you plan to deploy.
2. Sign in to Render and connect the GitHub account that can access that repository.
3. Select **New → Blueprint**, choose `Yashv-22/ASCEND`, and select the intended branch.
4. Review `render.yaml`, the Singapore region, Starter compute, 1 GB disk, and the current billing estimate. Do not confirm resource creation if the displayed price is not acceptable.
5. Create the Blueprint. Render generates `ASCEND_SECRET_KEY`; do not copy it into GitHub or logs. The service runs with `DEBUG=False`, HTTPS redirect, secure cookies, the exact Render host allowlisted, and content-hashed local static files.
6. Wait for the first deploy to finish. Startup applies migrations and runs the idempotent catalogue/source metadata seed. The existing seed keeps network discovery adapters disabled and creates no leads or owner records.
7. In the Render dashboard, open the service Shell and run `python manage.py createsuperuser`. Enter the account details interactively; do not put a password in `render.yaml`, a source file, or a shared log. There is no default account.
8. Open the service's HTTPS URL, sign in, and complete the owner profile. Use a unique, strong password and protect access to the Render account with its available account security controls.

All application routes require login except the sign-in page and static assets. The login URL itself remains reachable from the Internet. ASCEND does not currently provide public signup, multi-factor login, or an external identity provider; use this only as a personally supervised beta, not as a security-audited public service.

## Data handling and backups

- The application creates a fresh SQLite database under `/var/data`. No local database, private reference PDF, backup, credential, or QA record is transferred by deploying code from GitHub.
- The mounted disk preserves its files across app restarts and deploys. Keep one service instance; do not scale this SQLite deployment horizontally.
- Use ASCEND's authenticated backup download after meaningful updates and store the downloaded archive somewhere protected outside Render. Verify backups using the documented restore tooling on an isolated copy. Do not treat GitHub, a Render disk snapshot, or the deployed disk as the only backup.
- To stop billing, stop or delete the Render service and its disk from Render. Export and verify any records first; deleting the disk deletes its stored data.
- Browser-local intake drafts stay in the browser and are not part of the server database backup.

## Operating and changing the deployment

Render automatically rebuilds from the connected branch when its auto-deploy setting is enabled. Review every deployment and migration before applying it to business data. The `startCommand` applies migrations before launching Gunicorn; if a migration or startup fails, investigate Render logs before retrying.

Custom domains require adding the exact host to `ASCEND_ALLOWED_HOSTS` and its HTTPS origin to `ASCEND_CSRF_TRUSTED_ORIGINS` in the Render environment. Do not use `*` or broad wildcard hosts. External discovery sources stay disabled; enabling one still requires the owner's permission review and source-specific evidence.

## Local verification before service creation

From a clean checkout with the project's Python dependencies installed:

```powershell
python manage.py check --deploy
python manage.py collectstatic --noinput
python manage.py check
python manage.py makemigrations --check --dry-run
```

Render installs `requirements-render.txt` during its Linux build; Gunicorn is intentionally separate from the Windows local requirements. `check --deploy` may retain Django's advisory HSTS preload warning because ASCEND does not ask a third party to add the Render hostname to a browser preload list. Never set `DEBUG=True` to silence deployment warnings.
