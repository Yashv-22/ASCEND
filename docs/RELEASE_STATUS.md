# Release status

## ASCEND v1.0 — Operational Beta

ASCEND is a functional local-first Django/SQLite application for owner-supervised freelance acquisition and revenue operations. This designation is not a claim that every requirement in the original internal specification is complete.

### Recorded functionality

- Discovery inbox, manual search packs, quick capture, owner-supplied CSV/JSON/`.eml` imports, duplicate review, explainable service matching, and opt-in permission-gated RSS/Atom configuration.
- Agency prospects, reviewed outreach drafts, manual-send records, follow-ups, replies, and discovery calls.
- Intake, versioned commercial quotes, agreements, projects, milestones, scope-change application, recurring invoice drafts, and training-session management.
- Nine local PDF document types with immutable snapshots and SHA-256 hashes.
- Recorded-activity acquisition and finance insights with currencies kept separate.
- Local backups and staged restore tooling.

### Historical validation evidence

Project release records dated 2026-12-08 report 115 Django regression tests and 7 Playwright browser tests passing with no skips; Django checks, migration drift checks, dependency checks, JavaScript syntax, and isolated SQLite integrity checks also passed. The same release records document a Windows `DEBUG=False` runtime validation on loopback with static assets and primary routes verified. These are historical project records, not a test run performed while preparing this public repository. Re-run the commands in the README against the exact checkout before relying on them.

### Known limitations

- Automated opportunity acquisition has not been proven to collect relevant, owner-qualified freelance opportunities. Manual and assisted discovery remain the dependable workflow.
- Some end-to-end browser workflows, intake recovery edge cases, commercial edge cases, and analytics remain partial or unverified.
- A complete manual WCAG 2.2 AA accessibility review has not been performed.
- The default setup is local and single-owner. An optional Render Blueprint is prepared, but it has not been deployed or validated on Render; Internet-facing operation remains an owner-supervised beta and has not received a full production security audit.
- Browser-local intake drafts are not included in SQLite backups.

See [source policy](SOURCE_POLICY.md), [source research register](SOURCE_RESEARCH_REGISTER.md), and [owner operations](OWNER_OPERATIONS.md) for current workflow constraints. Revalidate external publisher terms before using a source; the research register is informational and not a legal determination.
