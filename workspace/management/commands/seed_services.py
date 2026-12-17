from django.core.management.base import BaseCommand
from django.core.management import call_command

from workspace.models import OutreachTemplate, SearchPack, Service


CATALOGUE_FILE = "Yashvardhan_Mishra_Software_Development_Service_Catalogue.pdf"
GENERAL_CAVEAT = "Indicative service descriptions only. Final scope, deliverables, fees, third-party costs, technology choices, ownership, support and acceptance criteria are confirmed in writing for each project."

SERVICES = [
    ("W01", "Business website development & redesign", "Websites & application development", "Business websites, landing pages, service pages, CMS-backed content, enquiries and booking forms.", "Present your business clearly and make it easier for customers to find and contact you.", "Responsive site, agreed pages and forms, configured hosting or deployment guidance, basic technical SEO.", "business website, website redesign, landing page, CMS, enquiry form, booking form, responsive website"),
    ("W02", "E-commerce & transactional websites", "Websites & application development", "Product catalogues, carts, appointment flows, payment gateway integration, order workflows and admin features.", "Reduce manual order handling and support a smoother, more convenient customer journey.", "Agreed storefront or booking flow, payment or order integration, testing and handover notes.", "e-commerce, ecommerce, online store, shopping cart, booking flow, payment gateway, order workflow"),
    ("W03", "Web & mobile application development", "Websites & application development", "Web apps, progressive web apps, app interfaces, authentication, user accounts, notifications and dashboards.", "Turn an idea or operational need into a usable digital product; mobile platform scope is confirmed at discovery.", "Working application or agreed app modules, integrated backend where required, test and release documentation.", "web app, mobile application, progressive web app, user accounts, dashboard, Android, iOS"),
    ("S01", "Custom software & business applications", "Custom software & backend systems", "Internal tools, dashboards, customer portals, operations systems, MVPs and role-based workflows.", "Centralize business processes and build functionality around your specific requirements.", "Configured application, approved modules and business rules, role permissions, code and technical handover as scoped.", "custom software, business application, internal tool, operations system, customer portal, MVP, workflow"),
    ("S02", "Backend development & API engineering", "Custom software & backend systems", "Business logic, REST APIs, authentication, authorization, background jobs, database connectivity and error handling.", "Enable reliable data processing and make frontends, apps and external systems work together.", "Backend service, agreed endpoints, API documentation, configuration and validation evidence.", "backend, API, REST API, Django, FastAPI, Python, authentication, authorization, database, background job"),
    ("S03", "Database, reporting & data workflows", "Custom software & backend systems", "Data models, database queries, import/export, migrations, dashboards and scheduled reports.", "Improve data consistency, reduce repetitive reporting work and support informed decisions.", "Agreed database schema, data-processing scripts or reports, migration and backup guidance where applicable.", "database, PostgreSQL, SQLite, reporting, data workflow, data import, migration, dashboard, scheduled report"),
    ("A01", "AI chatbot & conversational systems", "AI systems & intelligent applications", "FAQ and support chatbots, lead capture, conversational interfaces, human handoff and multi-channel integrations where supported.", "Support faster responses and reduce repetitive questions while retaining a human escalation path.", "Configured chatbot, conversation logic, approved knowledge sources, test scenarios and usage guidance.", "AI chatbot, conversational, FAQ bot, customer support, human handoff, lead capture, chatbot"),
    ("A02", "Knowledge assistants & document intelligence", "AI systems & intelligent applications", "Document Q&A, summarization, retrieval-augmented generation (RAG), extraction and structured classification.", "Help teams find information, summarize material and process documents more efficiently.", "Knowledge processing pipeline or assistant, agreed retrieval and evaluation approach, configuration and limitations.", "knowledge assistant, document Q&A, document intelligence, RAG, retrieval augmented generation, summarization, extraction"),
    ("A03", "AI-powered tools & agentic workflows", "AI systems & intelligent applications", "LLM API integration, prompt design, structured outputs, tool use, human approval, evaluations and safeguards.", "Extend existing tools with intelligent assistance while controlling data, costs and higher-risk actions.", "AI-enabled feature or workflow, integration logic, test results and monitoring or usage documentation as agreed.", "AI workflow, LLM integration, agentic workflow, structured output, human approval, prompt design, AI tool"),
    ("I01", "Business process & AI automation", "Automation & systems integration", "Workflow orchestration, trigger-action logic, document handling, alerts, notifications, approvals and scheduled jobs.", "Free time from repeatable work and improve consistency across multi-step business processes.", "Configured workflow, exception and retry handling, test scenarios, operating instructions and manual controls as agreed.", "business process automation, workflow automation, AI automation, trigger action, approvals, alerts, scheduled job"),
    ("I02", "CRM setup, customization & integration", "Automation & systems integration", "Lead capture, CRM records, pipelines, field mapping, workflow triggers, follow-ups and authorized data synchronization.", "Reduce duplicate entry and help sales teams manage enquiries, follow-ups and customer records.", "Agreed CRM integration or configuration, mapped fields, tested flows and documentation.", "CRM, customer relationship management, lead capture, sales pipeline, CRM integration, field mapping, CRM workflow"),
    ("I03", "Third-party API & platform integrations", "Automation & systems integration", "REST APIs, webhooks, payment and communication services, authentication, sync, error handling and rate-limit management.", "Create connected workflows and reduce the need for manual data transfer between tools.", "Working integration, data mappings, configuration requirements, validation evidence and maintenance notes.", "API integration, third-party API, webhook, platform integration, data sync, payment integration, rate limit"),
    ("F01", "Software issue diagnosis & bug fixing", "Bug fixes & modernization", "Reproduction, log/code review, root-cause analysis, error correction, regression testing and approved release.", "Restore intended functionality and reduce disruption from the addressed defect.", "Issue assessment, agreed correction where feasible, test results and release or remediation notes.", "bug fix, software issue, debugging, root cause, error correction, regression test, Django bug, API bug"),
    ("F02", "Performance & reliability optimization", "Bug fixes & modernization", "Frontend loading, backend response times, database queries, caching, error patterns and resource usage.", "Improve responsiveness and operational reliability within the agreed scope.", "Performance assessment, prioritized improvements, implemented changes and before/after checks where measurable.", "performance optimization, reliability, slow website, response time, database query, caching, bottleneck"),
    ("F03", "Feature enhancements & software modernization", "Bug fixes & modernization", "New modules, UI changes, code refactoring, framework or dependency updates, migration planning and incremental improvements.", "Adapt software as your business evolves without unnecessarily replacing the whole system.", "Approved feature or upgrade, integration and regression testing, updated documentation and release notes.", "feature enhancement, software modernization, refactor, framework upgrade, dependency update, legacy software, migration"),
    ("D01", "Deployment & hosting configuration", "Deployment, quality & support", "Server/VPS or cloud setup as applicable, domain/DNS, SSL, environment configuration, release procedures and CI/CD where scoped.", "Move approved software into use with a documented deployment approach.", "Deployed application or deployment setup, configuration and recovery notes, release verification.", "deployment, hosting, VPS, AWS, domain, DNS, SSL, CI/CD, release"),
    ("D02", "Software testing & technical assessment", "Deployment, quality & support", "Functional, integration, regression, browser/device, performance and baseline security checks where applicable.", "Identify issues early and support informed decisions about release readiness.", "Test findings, reproducible defect list, prioritized recommendations and validation results as scoped.", "software testing, QA, technical assessment, integration test, regression testing, release readiness"),
    ("D03", "Maintenance & ongoing technical support", "Deployment, quality & support", "Defect triage, dependency updates, configuration changes, monitoring setup, small enhancements and technical advice.", "Keep important software maintainable and provide a defined path for future improvements.", "Agreed maintenance tasks, issue records, update notes and support reporting as applicable.", "maintenance, ongoing support, technical support, defect triage, monitoring, dependency update, retainer"),
]

SEARCH_PACKS = [
    ("Active Python contract requests", "Google manual search", 'site:linkedin.com/posts "freelance" "Python"', "Global", "English", 14, "employment, salary, internship"),
    ("Automation and software requests", "Google manual search", '"looking for" "freelance" "FastAPI" OR "Django" OR "automation"', "Global", "English", 14, "employment, salary, internship"),
    ("Agency partnership research", "Google manual search", '"software development agency" "Python" "partner" OR "white label" "development" "subcontract"', "India and remote", "English", 45, "jobs, hiring full time"),
    ("Paid backend fixes", "Google manual search", '"need help" "Django" "bug" "paid" OR "API integration" "contract"', "Global", "English", 30, "salary, permanent role"),
    ("Manual community research", "Google manual search", 'site:reddit.com "looking for" "developer" "automation"', "Global", "English", 14, "seeking work, hiring post"),
    ("Explicit freelance software requirements", "Google manual search", '"seeking an independent contractor" OR "freelance developer wanted" OR "looking for a freelancer" paid', "India and remote", "English", 14, "employment, employee, salary, internship, seeking work"),
    ("AI integration projects", "Google manual search", '"need an AI integration" OR "LLM integration project" OR "RAG developer contract"', "India and remote", "English", 21, "employment, salary, internship, seeking work"),
    ("API integration contracts", "Google manual search", '"API integration" "contract" OR "freelance" "paid project"', "India and remote", "English", 21, "full-time, permanent, employee, seeking work"),
    ("Website and application builds", "Google manual search", '"website development project" OR "web application contract" "freelance"', "India and remote", "English", 21, "employment, salary, internship, seeking work"),
    ("Corporate technical training demand", "Google manual search", '"Python training" OR "AI engineering workshop" "trainer required" OR "corporate training"', "India", "English", 45, "training jobs, instructor vacancy, seeking work"),
    ("Maintenance and support contracts", "Google manual search", '"software maintenance contract" OR "Django support retainer" OR "ongoing application support"', "India and remote", "English", 30, "employment, salary, internship, seeking work"),
    ("Software bug-fixing engagements", "Google manual search", '"paid bug fix" OR "Django bug fixing" OR "contract software remediation"', "India and remote", "English", 21, "employment, salary, internship, seeking work"),
]

SEARCH_PACK_SERVICES = {
    "Explicit freelance software requirements": ["S01", "S02", "S03"],
    "AI integration projects": ["A01", "A02", "A03"],
    "API integration contracts": ["S02", "I01", "I02"],
    "Website and application builds": ["W01", "W02", "W03"],
    "Corporate technical training demand": ["S02", "A01", "A02"],
    "Maintenance and support contracts": ["D01", "D03"],
    "Software bug-fixing engagements": ["S02", "D02", "D03"],
}

DEFAULT_TEMPLATE = """Hello,\n\nI came across your request about {{requirement}}. If this is still open, would you be available for a short conversation about the outcome, scope and timing before I suggest a next step?\n\n{{approved_claims}}\n\nRegards,\n{{owner_name}}"""


class Command(BaseCommand):
    help = "Seed the canonical 18-service catalogue and editable manual search/draft templates without creating leads."

    def handle(self, *args, **options):
        created = 0
        for code, name, category, capabilities, value, deliverables, terms in SERVICES:
            _, was_created = Service.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "category": category,
                    "capabilities": capabilities,
                    "client_value": value,
                    "deliverables": deliverables,
                    "exclusions": GENERAL_CAVEAT,
                    "search_terms": terms,
                    "source_file": CATALOGUE_FILE,
                    "source_page": {"W01": 3, "W02": 3, "W03": 3, "S01": 4, "S02": 4, "S03": 4, "A01": 5, "A02": 5, "A03": 5, "I01": 6, "I02": 6, "I03": 6, "F01": 7, "F02": 7, "F03": 7, "D01": 8, "D02": 8, "D03": 8}[code],
                },
            )
            created += int(was_created)

        packs_created = 0
        for name, source, query, geography, language, freshness, negatives in SEARCH_PACKS:
            pack, was_created = SearchPack.objects.get_or_create(
                name=name,
                defaults={"source_label": source, "query": query, "geography": geography, "language": language, "freshness_days": freshness, "negative_terms": negatives},
            )
            if was_created and name in SEARCH_PACK_SERVICES:
                pack.services.set(Service.objects.filter(code__in=SEARCH_PACK_SERVICES[name]))
            packs_created += int(was_created)

        _, template_created = OutreachTemplate.objects.get_or_create(
            name="Short evidence-led introduction",
            defaults={"body": DEFAULT_TEMPLATE, "source_note": "Neutral editable local starter; review before use."},
        )
        call_command("seed_discovery_sources", verbosity=0)
        self.stdout.write(self.style.SUCCESS(
            f"Catalogue ready: {Service.objects.count()} service codes ({created} newly added); "
            f"{SearchPack.objects.count()} search packs ({packs_created} newly added); "
            f"{OutreachTemplate.objects.count()} outreach template(s) ({'1 newly added' if template_created else 'no new template'}). No leads or claims were created."
        ))
