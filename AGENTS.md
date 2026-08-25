# Repository instructions for coding agents

## Product

This repository implements a configurable research radar. Read `README.md` for
the quick start, `docs/USER_GUIDE.md` for the complete workflow,
`docs/ARCHITECTURE.md` for the design, and `BACKLOG.md` for unfinished work.
These are the only active product documents.

The radar discovers papers, describes what their authors propose, assesses
impact relative to a versioned research profile, remembers attributed findings,
and develops sourced idea seeds. It is not a peer reviewer or an exhaustive
paper-verification system. Full text is optional enrichment and must not gate
normal processing.

## Product invariants

- Paper digests are profile-independent.
- Relevance and recommended action are profile-dependent and must never be
  stored globally on `papers`.
- Paper claims are represented as attributed author claims and scoped to the
  available input.
- Every stored idea seed cites findings from at least two distinct papers.
- Research domains are configured through versioned profiles, not hardcoded.
- Papers supplied as a profile's known reference corpus provide context but
  must never be presented as newly discovered attention.
- Raw provider payloads are committed before normalization.
- Automatic deduplication merges only on strong identifiers such as DOI and
  arXiv ID. Ambiguous matches remain explicit candidates.
- Every model call records prompt/model/run/token/cost provenance and passes
  through cache and budget enforcement.
- Prompts are packaged versioned files under
  `src/research_intel/resources/prompts/<id>/<version>.md`; never embed
  production prompts in Python.
- Model IDs, prices, source settings, and limits belong in
  `config/config.yaml`, not source code.

## Engineering conventions

- Use explicit typed Python and SQLAlchemy 2.0; do not add agent frameworks.
- Render prompt variables with `string.Template` and `${name}` placeholders.
- Keep status vocabularies centralized in `research_intel/models/enums.py` and
  reuse them in ORM constraints and CLI output.
- Preserve raw inputs and append/version derived intelligence instead of
  overwriting provenance.
- Treat existing Alembic revisions under `src/research_intel/migrations/versions`
  as immutable. Add a new revision for schema changes.
- Do not commit `.env`, `config/config.yaml`, generated briefs, or downloaded
  documents.

## Verification

- `powershell -File scripts/check.ps1` runs Ruff, mypy, and offline unit tests.
- `pytest -m integration` requires a dedicated `TEST_DATABASE_URL` whose
  database name contains `test`. It must never equal or fall back to
  `DATABASE_URL`.
- `pytest -m external` calls live source APIs and is opt-in.
- Changes to source adapters need mocked contract coverage; changes to database
  protocols need real-PostgreSQL integration coverage.
