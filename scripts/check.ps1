# One-command quality gate: ruff, mypy, unit tests.
# Integration tests are NOT included here by default — they need
# TEST_DATABASE_URL configured and a live Postgres; run them explicitly with
# `pytest tests/integration -m integration` once .env is set up (see README).
#
# Usage: powershell -File scripts/check.ps1

$ErrorActionPreference = "Stop"

Write-Host "== ruff ==" -ForegroundColor Cyan
python -m ruff check src tests scripts
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "== mypy ==" -ForegroundColor Cyan
python -m mypy src
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "== pytest (unit) ==" -ForegroundColor Cyan
python -m pytest tests/unit -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "All checks passed." -ForegroundColor Green
