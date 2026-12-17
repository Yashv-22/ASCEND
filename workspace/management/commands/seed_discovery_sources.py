from datetime import date

from django.core.management.base import BaseCommand

from workspace.models import DiscoverySourceConfig


class Command(BaseCommand):
    help = "Seed source adapter metadata without creating discovery items or enabling network sources."

    def handle(self, *args, **options):
        reviewed = date(2026, 12, 7)
        sources = [
            {
                "adapter_key": "manual_capture",
                "name": "Manual capture",
                "category": DiscoverySourceConfig.Category.MANUAL,
                "acquisition_method": "Owner-entered source URL, excerpt or referral note",
                "authentication_requirements": "None",
                "financial_cost": "No paid dependency",
                "request_limits": "No network requests from ASCEND",
                "data_retention_constraints": "Owner-controlled local record; retain only necessary source evidence",
                "permission_status": DiscoverySourceConfig.PermissionStatus.NOT_REQUIRED,
                "enabled": True,
            },
            {
                "adapter_key": "local_csv",
                "name": "Owner-selected CSV import",
                "category": DiscoverySourceConfig.Category.LOCAL_IMPORT,
                "acquisition_method": "Manual local file selection with row preview",
                "authentication_requirements": "None",
                "financial_cost": "No paid dependency",
                "request_limits": "2 MB; at most 500 items per import",
                "data_retention_constraints": "Parsed candidates are stored locally after explicit confirmation",
                "permission_status": DiscoverySourceConfig.PermissionStatus.NOT_REQUIRED,
                "enabled": True,
            },
            {
                "adapter_key": "local_json",
                "name": "Owner-selected JSON import",
                "category": DiscoverySourceConfig.Category.LOCAL_IMPORT,
                "acquisition_method": "Manual local file selection with item preview",
                "authentication_requirements": "None",
                "financial_cost": "No paid dependency",
                "request_limits": "2 MB; at most 500 items per import",
                "data_retention_constraints": "Parsed candidates are stored locally after explicit confirmation",
                "permission_status": DiscoverySourceConfig.PermissionStatus.NOT_REQUIRED,
                "enabled": True,
            },
            {
                "adapter_key": "owner_email_file",
                "name": "Owner-supplied email / alert file",
                "category": DiscoverySourceConfig.Category.EMAIL_FILE,
                "acquisition_method": "Manual selection of one local .eml file; only readable text is parsed",
                "authentication_requirements": "No connection to an email account",
                "financial_cost": "No paid dependency",
                "request_limits": "2 MB per email; attachments ignored; explicit preview and confirmation",
                "data_retention_constraints": "Locally retain only subject, relevant message excerpt, identifier, date and linked source evidence",
                "permission_status": DiscoverySourceConfig.PermissionStatus.NOT_REQUIRED,
                "enabled": True,
            },
            {
                "adapter_key": "hacker_news_api",
                "name": "Hacker News official API (permission review required)",
                "category": DiscoverySourceConfig.Category.PUBLIC_API,
                "official_docs_url": "https://github.com/HackerNews/API",
                "policy_url": "https://www.ycombinator.com/legal/",
                "acquisition_method": "Read-only official API; owner-supplied thread URL/ID; explicit SEEKING FREELANCER comments only",
                "authentication_requirements": "None stated in API documentation",
                "financial_cost": "No paid plan stated in API documentation",
                "request_limits": "API docs currently state no rate limit; ASCEND keeps a bounded low request cap",
                "data_retention_constraints": "Store only relevant excerpt, source URL, public item ID and timestamp; recheck source freshness",
                "last_policy_verified": reviewed,
                "policy_review_notes": "The API documentation describes public data and endpoints. YC Terms of Use prohibit scraping/data-gathering methods unless expressly authorized. The documentation reviewed does not expressly establish permission for automated commercial prospect discovery, so this adapter remains disabled and permission-unverified.",
                "permission_status": DiscoverySourceConfig.PermissionStatus.REVIEW_REQUIRED,
                "enabled": False,
                "allowed_domains": ["hacker-news.firebaseio.com"],
                "configuration": {"thread_url": "", "comment_limit": 10},
                "max_items_per_run": 10,
                "minimum_interval_seconds": 10,
                "timeout_seconds": 8,
                "stale_after_days": 30,
            },
            {
                "adapter_key": "owner_rss",
                "name": "Owner-authorized RSS / Atom feed (not configured)",
                "category": DiscoverySourceConfig.Category.RSS_ATOM,
                "official_docs_url": "",
                "policy_url": "",
                "acquisition_method": "Owner-authorized, read-only HTTPS RSS / Atom polling",
                "authentication_requirements": "No credentials accepted by ASCEND",
                "financial_cost": "No paid dependency",
                "request_limits": "Owner-configured interval; maximum 100 entries and 1 MB per response",
                "data_retention_constraints": "Store only relevant excerpts and source identifiers; owner reviews freshness",
                "policy_review_notes": "Configure only a feed whose terms explicitly permit this use; ASCEND does not determine legal permission.",
                "permission_status": DiscoverySourceConfig.PermissionStatus.REVIEW_REQUIRED,
                "enabled": False,
                "allowed_domains": [],
                "configuration": {},
                "max_items_per_run": 50,
                "minimum_interval_seconds": 3600,
                "timeout_seconds": 8,
            },
        ]
        created = 0
        for values in sources:
            key = values.pop("adapter_key")
            _, was_created = DiscoverySourceConfig.objects.get_or_create(adapter_key=key, defaults=values)
            created += int(was_created)
        self.stdout.write(self.style.SUCCESS(f"Discovery sources ready; {created} metadata record(s) added. Network adapters remain disabled until owner permission evidence is recorded."))
