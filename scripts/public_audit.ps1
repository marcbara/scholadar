$ErrorActionPreference = "Stop"

Write-Host "== private identifiers ==" -ForegroundColor Cyan
$forbidden = @(
    "sk-ant-[A-Za-z0-9_-]{20,}",
    "postgresql(?:\+psycopg)?://[^:/\s]+:[^@/\s]{12,}@"
)
$privatePatterns = $env:SCHOLADAR_PRIVATE_AUDIT_PATTERNS
if (-not $privatePatterns) { $privatePatterns = $env:RESEARCH_INTEL_PRIVATE_AUDIT_PATTERNS }
if ($privatePatterns) {
    $forbidden += $privatePatterns.Split(";", [System.StringSplitOptions]::RemoveEmptyEntries)
}
foreach ($pattern in $forbidden) {
    $matches = git grep -n -i -e $pattern -- . ":!scripts/public_audit.ps1"
    if ($LASTEXITCODE -eq 0) {
        Write-Error "Forbidden private identifier found: $pattern`n$matches"
    }
    if ($LASTEXITCODE -gt 1) { exit $LASTEXITCODE }
}

Write-Host "== secret-shaped files ==" -ForegroundColor Cyan
$forbiddenFiles = @(".env", "config/config.yaml")
foreach ($path in $forbiddenFiles) {
    $tracked = git ls-files -- $path
    if ($tracked) {
        Write-Error "Private runtime file is tracked: $path"
    }
}

Write-Host "Public-tree audit passed." -ForegroundColor Green
