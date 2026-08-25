# Contributing

Thank you for helping improve the research radar. Before opening a change:

1. Keep research-domain logic in profiles, not Python.
2. Preserve the provenance, budget, deduplication, and attribution invariants in `AGENTS.md`.
3. Run `powershell -File scripts/check.ps1`.
4. Add real-PostgreSQL integration coverage for database protocol changes and mocked contract coverage for source adapters.

Please keep changes small and explain their user-visible effect. Do not include API keys, local configuration, downloaded papers, generated reports, or private research profiles.

Contributions are accepted under the repository's GNU AGPLv3-or-later license.

