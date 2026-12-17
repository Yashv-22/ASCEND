# Security policy

ASCEND is designed for a single owner on a trusted local machine. It is not configured as a public multi-user service.

## Reporting a vulnerability

Please do not publish exploit details, credentials, personal information, client records, database files, or raw browser traces in a public issue. If GitHub private vulnerability reporting is enabled for this repository, use it. Otherwise contact the repository owner through the GitHub account profile and share only the minimum information needed to reproduce the issue.

## Safe handling

- Keep the server bound to `127.0.0.1` unless the application has been separately reviewed and deliberately reconfigured.
- Keep `data/`, `.env` files, generated documents, attachments, and backups out of version control.
- Review publisher terms and permission before enabling an external discovery source.
- Do not use the application to bypass access controls, scrape restricted services, harvest contacts, or send unsolicited automated messages.
