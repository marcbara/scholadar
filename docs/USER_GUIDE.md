# User guide

## The mental model

The application has three separate layers:

- A **workspace** holds local files: secrets, operational configuration, profiles, manifests, generated reports, and optional full text.
- PostgreSQL holds canonical papers, raw source revisions, model provenance, profile versions, checkpoints, findings, ideas, and feedback.
- The installed application contains code, versioned prompts, migrations, and the local interface.

Deleting or replacing the application checkout must not delete the workspace or database.

## Set up a workspace

```powershell
scholadar serve
```

Scholadar creates `~/.scholadar` when needed and opens the first-run assistant. Choose either the included Docker database or an existing PostgreSQL + pgvector URL, then enter an Anthropic key, OpenAlex contact email, and daily budget. The assistant validates the database and applies migrations; it does not call OpenAlex, arXiv, or a paid model.

After successful setup, the navigation shows **Settings**. It reports database, schema, key, and configuration status. Database URL and API key remain write-only: blank means “keep the saved value.” Model IDs and prices live under the advanced section.

To use a specific workspace, pass it on launch:

```powershell
scholadar --workspace "C:\Research\My Scholadar" serve
```

Terminal-oriented setup remains available for automation or troubleshooting. Run `scholadar init`, then edit `.env` directly if desired:

```dotenv
DATABASE_URL=postgresql+psycopg://...
ANTHROPIC_API_KEY=...
```

Advanced discovery limits remain available in `config/config.yaml`.

```powershell
scholadar --workspace "C:\Research\My Scholadar" init-db
scholadar --workspace "C:\Research\My Scholadar" doctor
```

`doctor` checks files, validation, database connectivity, migration revision, and key presence. It never calls a model.

## Create a research line

Start the interface and choose **New line**. A useful profile normally includes concrete research questions, problem classes, methods, core/adjacent domains, compact discovery keywords, and explicit exclusions. Hypotheses, desired capabilities, and practical constraints help when they affect relevance.

The form begins with name, description, and research questions; builds discovery vocabulary in a second step; and keeps boundaries and known papers optional. It generates the technical slug automatically. A generic example shows the expected specificity without imposing a research domain.

A profile may start with no known papers. **Save only** creates the line without spending money. **Save and run first radar** creates it and starts the normal background run. Saving later edits creates a new immutable profile version while preserving history and advanced fields.

## Optional reference papers

In the browser, paste one DOI, OpenAlex W… ID, or arXiv ID per line under **Known papers**. Scholadar creates and maintains the workspace manifest internally; users do not need to know its path or syntax.

For advanced or generated workflows, a manifest remains a YAML list of identifiers and can still be assigned through the profile YAML.

Reference papers provide context and findings but never appear as new discoveries. They are not a training set and need no detailed role labels.

## Run and review

Press **Run radar**. The stages are:

1. synchronize optional reference papers;
2. discover from profile terms and bounded feedback-derived signals;
3. ingest and deduplicate raw records;
4. analyze only new or materially changed unresolved candidates;
5. create idea seeds only when genuinely new relevant findings justify them;
6. write a dated delta report;
7. advance the checkpoint only after success.

The browser may be reloaded while a run is active, but the terminal running `serve` must remain open.

Review labels mean:

- **useful:** strong positive signal; authors/topics may expand later discovery;
- **worth reading:** positive but weaker signal;
- **seen:** resolve the item without teaching a preference;
- **irrelevant:** exclude this paper from ideas and lower similar candidate priority, without automatically banning a topic.

Idea feedback—pursued, parked, or dismissed—organizes the idea queue. It does not tune paper discovery.

## What happens on the next weekly run?

The last successful checkpoint defines the discovery window. Already resolved papers do not return. Unchanged source records reuse existing digests and assessments without a paid call. Positive feedback may add a small number of author/topic probes; all searches still share configured caps.

If a run fails or exhausts its budget, the checkpoint does not advance. Fix the problem and run the same profile again.

## Costs

OpenAlex and arXiv access do not require a model call. Model use happens during new digest/impact analysis and, when warranted, cross-paper idea mixing. Cache hits reuse valid structured results. The database records estimated cost and configured limits stop further paid calls.

Prices drift. Keep `config/config.yaml` synchronized with official provider pricing; the application does not hide prices in source code.

## Full text

The normal radar works from metadata and abstracts. Full text is optional enrichment:

```powershell
scholadar fetch-fulltext --manifest manifests\papers.example.yaml --dry-run
scholadar fetch-fulltext --manifest manifests\papers.example.yaml
scholadar import-fulltext PAPER_ID C:\path\paper.pdf --version-kind published
```

The system checks document identity before using extracted text. Failure to obtain full text never rejects a paper or blocks the radar.

## Advanced commands

`ingest`, `ingest-manifest`, `radar`, `ideas`, and `brief` expose internal stages for diagnostics and experiments. Day-to-day use should normally be `serve` or `run` plus review.

The legacy `research-intel` command is retained as a compatibility alias. New documentation uses `scholadar`.

## Backup and privacy

Back up both the workspace and PostgreSQL database. The workspace alone does not contain feedback or model provenance; the database alone does not contain secrets, reports, or downloaded documents.

Never commit `.env`, operational config, reports, private profiles/manifests, or downloaded papers. The local web interface has no authentication and must remain on `127.0.0.1`.
