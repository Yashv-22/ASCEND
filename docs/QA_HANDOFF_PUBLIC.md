# Local QA guidance

ASCEND includes optional Playwright tests and Windows scripts for exercising a synthetic local runtime. Use only a dedicated synthetic database created by the scripts. Never point QA setup at an owner database.

The persistent QA instance and its randomly generated login credentials are local to the machine running it. Credentials, cookies, raw traces, screenshots with business data, server logs, and database rows must not be published. Review the existing `scripts/start_qa_instance.ps1`, `scripts/stop_qa_instance.ps1`, `scripts/reset_qa_instance.ps1`, and `scripts/inspect_qa_database.ps1` before use.

The scripts bind to loopback and do not configure a tunnel or LAN access. QA is not run automatically in hosted CI.
