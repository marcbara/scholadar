# Third-party notices

The project's direct runtime and development dependencies were audited on 2026-08-25. Their declared licenses are compatible with distribution of this project under AGPL-3.0-or-later:

- MIT: SQLAlchemy, Alembic, pgvector, Pydantic, PyYAML, Typer, Anthropic SDK, FastAPI, markdown-it-py;
- BSD-3-Clause/BSD: httpx, Jinja2, Uvicorn, python-dotenv, pypdf;
- Apache-2.0: Tenacity, python-multipart, Playwright;
- MIT OR Apache-2.0: structlog;
- LGPL-3.0-only: psycopg, used as a separately installed database driver.

Transitive dependencies retain their own copyright and license terms. Run `pip-licenses` against the release environment before publishing a new release because dependency graphs and metadata change over time.

