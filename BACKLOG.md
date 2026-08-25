# Product backlog

The local MVP is implemented: automatic workspaces, browser onboarding, guided versioned profiles, reference context by DOI/OpenAlex/arXiv ID, incremental radar, feedback-guided discovery, sourced idea seeds, delta reports, `doctor`, and a contextual browser interface.

Future work should follow evidence from recurring use.

## P1 — Recurring operation

- Supported Windows Task Scheduler and cron recipes.
- Cross-process PostgreSQL advisory lock so CLI and web runs cannot overlap per profile.
- One configurable delivery target for run summaries.
- Report and downloaded-document retention.

Acceptance: a weekly radar can run unattended, cannot overlap, and leaves an obvious result.

## P2 — Measure and tune discovery

- Query-level yield, duplicate rate, analyzed count, and review outcome.
- Explain which profile or feedback signal caused each query.
- Retire weak queries and adjust budgets from review data.
- Add citation expansion or another source only for a demonstrated coverage gap.

Acceptance: recurring runs produce manageable noise and measurable useful-paper yield.

## P3 — Operator refinements

- Backup/restore helper and clearer migration diagnostics.
- Optional feedback notes.
- Broader browser regression coverage across Chromium and Firefox.
- Signed wheels after the public repository and release workflow exist.

## Explicitly out of scope

- peer review, paper-quality scoring, or exhaustive claim verification;
- mandatory full text;
- developing idea seeds or conducting the research;
- fuzzy automatic paper merging;
- autonomous publication or execution;
- hardcoded domains;
- hosted SaaS, accounts, billing, or remote access.
