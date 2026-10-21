<#
Run the backend test suite against a real PostgreSQL 16 in Docker (row-level security, exclusion constraint, migrations).
Synthetic data only; the credentials below are throwaway local values, same as CI.

  .\scripts\test-postgres.ps1            # start (or reuse) the container, run all backend tests, stop it
  .\scripts\test-postgres.ps1 -Keep      # leave the container running afterwards
  .\scripts\test-postgres.ps1 -- -k rls  # anything after -- goes to pytest

Requires Docker Desktop to be running. The tests DROP and recreate the `public` schema of the test database, so this uses its
own container and port (55432) and never touches another database.
#>
param(
    [switch]$Keep,
    [Parameter(ValueFromRemainingArguments = $true)] [string[]]$PytestArgs
)

$ErrorActionPreference = "Stop"
$name = "homereach-pg-test"
$port = 55432
$url = "postgresql+psycopg://homereach:homereach@localhost:$port/homereach_test"
$root = Split-Path -Parent $PSScriptRoot

docker info *> $null
if ($LASTEXITCODE -ne 0) { throw "Docker is not running. Start Docker Desktop and retry." }

$state = docker ps -a --filter "name=^/$name$" --format "{{.State}}"
if (-not $state) {
    docker run -d --name $name -e POSTGRES_USER=homereach -e POSTGRES_PASSWORD=homereach -e POSTGRES_DB=homereach_test `
        -p "${port}:5432" postgres:16 | Out-Null
} elseif ($state -ne "running") {
    docker start $name | Out-Null
}

for ($i = 0; $i -lt 30; $i++) {
    docker exec $name pg_isready -U homereach -d homereach_test *> $null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep -Seconds 1
}
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL did not become ready." }

$env:HOMEREACH_TEST_PG_URL = $url
Push-Location (Join-Path $root "backend")
try {
    $py = Join-Path (Get-Location) ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "python" }
    $extra = @($PytestArgs | Where-Object { $_ -ne "--" })
    & $py -m pytest -q @extra
    $code = $LASTEXITCODE
} finally {
    Pop-Location
    Remove-Item Env:HOMEREACH_TEST_PG_URL -ErrorAction SilentlyContinue
    if (-not $Keep) { docker stop $name | Out-Null }
}
exit $code
