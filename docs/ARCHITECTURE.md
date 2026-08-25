# Architecture

## Product boundary

Scholadar is a configurable research radar. It discovers papers, describes attributed author proposals, assesses impact relative to a versioned profile, remembers explicit feedback, and creates sourced idea seeds. It is not a peer reviewer, scientific fact checker, or autonomous research agent. Full text is optional enrichment.

## Runtime boundary

The package and research workspace are independent. `research_intel.workspace` resolves an explicit CLI option, environment variable, marker in the current path, or the user default.

`scholadar serve` creates the minimal default workspace when it is absent. Readiness is derived from actual files, secret presence, database connectivity, and the Alembic revision; there is no mutable “setup complete” flag. Browser onboarding validates and migrates before persisting submitted values and makes no source or model calls. Once ready, the same navigation becomes Radar, History, New line, and Settings.

- `.env`: secrets and database URLs.
- `config/config.yaml`: models, prices, limits, sources, and storage paths.
- `profiles/*.yaml`: versioned research-line definitions.
- `manifests/*.yaml`: optional explicit paper lists.
- `output/` and `data/fulltext/`: private runtime artifacts.
- Package resources: versioned prompts, setup templates, and the local interface.

Relative storage and manifest paths resolve against the workspace. Report paths are containment-checked before the web interface reads them.

The guided profile form projects onto the existing versioned profile model rather than introducing a second representation. DOI/OpenAlex/arXiv references become an internal workspace manifest. Saving creates the database profile version immediately, so a browser-created YAML file is never left unusable until a later run.

## Data flow

1. OpenAlex or arXiv adapters fetch records.
2. Raw payloads are committed before normalization.
3. Normalization updates papers, authors, topics, citations, and source relationships. Automatic merges require DOI or arXiv ID.
4. A profile-independent digest describes attributed author claims at the available scope.
5. The digest is assessed against one immutable profile version.
6. Digest facts and profile-specific hooks become findings.
7. Idea mixing may create up to three seeds; every seed cites findings from at least two papers.
8. Report rendering writes a delta without another model call.
9. The checkpoint advances only after the report is safely written.

Changed input, prompt content, or profile content creates new derived intelligence instead of overwriting provenance. Identical validated requests may reuse cache entries.

## Operating loop

`radar/runner.py` is the orchestrator used by CLI and web. It synchronizes references, discovers incrementally, excludes resolved papers, ranks with deterministic feedback signals, analyzes new/changed candidates, conditionally mixes ideas, writes the report, and advances the checkpoint.

The web interface runs that service in one background thread per profile and stores progress in `runs.stats`. It has no separate analysis logic. The server binds only to `127.0.0.1` and has no remote/multi-user authentication model.

## Profiles and feedback

Digests are global because a paper does not change between research lines. Relevance, actions, findings, reference membership, checkpoints, and feedback are profile-specific.

Review never edits a profile. Paper feedback becomes bounded author/topic signals on each run, making adaptation explainable and reversible. An explicit profile edit creates a version; changing the reference-manifest location does not change the research-content hash.

## Model calls and safety

Prompts are package files under `resources/prompts/<id>/<version>.md`. Calls record prompt identity/hash, model/provider, stage/run, tokens, estimated EUR cost, status, and cache key. Structured responses are validated. Daily, monthly, and strong-model caps are enforced from persisted history.

Report Markdown disables arbitrary HTML. Secrets are not returned to the browser. Integration tests require a dedicated database whose name contains `test` and refuse the operational URL.

## Distribution

The wheel includes prompts, setup templates, web templates, and static assets. The source repository contains only generic examples. Personal workspaces and operational databases are never distribution inputs.
