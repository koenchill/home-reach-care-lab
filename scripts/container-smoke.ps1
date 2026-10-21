<#
.SYNOPSIS
  Builds the API image and proves it behaves the way the deploy docs say (OPS-1). Used by CI and runnable locally.

.DESCRIPTION
  Starts a throwaway PostgreSQL 16 and checks, against the real image:
    - it contains no test or lint tooling, and runs as a non-root user with a read-only filesystem
    - `alembic upgrade head` works from the image and the schema check agrees
    - production mode starts, reports healthy on /healthz and ready on /readyz
    - production refuses to start with unsafe settings (including the development token identity and key material in the environment),
      and on a database that was never migrated. Production keys are random key rings mounted read-only from a throwaway folder (ID-2).

  Needs Docker. Uses only throwaway containers named hr-smoke-*, removes them at the end, and leaves the built image
  (default tag homereach-api:smoke) in place so CI can scan it. Synthetic values only; keys are random per run.
#>
[CmdletBinding()]
param(
    [string] $Image = "homereach-api:smoke",
    [int] $TimeoutSeconds = 90
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$net = "hr-smoke-net"
$pg = "hr-smoke-pg"
$api = "hr-smoke-api"
$failures = New-Object System.Collections.Generic.List[string]

function Dk {
    # docker writes progress to stderr; that is not an error. Only the exit code is.
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { & docker @args } finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed ($LASTEXITCODE)" }
}
function Quiet { param([scriptblock] $Block) $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"; try { & $Block *>&1 | Out-String } finally { $ErrorActionPreference = $old } }
function Check($name, [bool] $ok, $detail = "") {
    if ($ok) { Write-Host "ok    $name" } else { Write-Host "FAIL  $name $detail"; $failures.Add($name) }
}
function Key { [guid]::NewGuid().ToString("N") }
$keysDir = Join-Path ([IO.Path]::GetTempPath()) ("hr-smoke-keys-" + [guid]::NewGuid().ToString("N"))
function New-KeyRings {
    # One ring per purpose in the layout the files provider reads (ID-2): <dir>/<purpose>/keyring.json and <id>.key (base64, random per run).
    param([string] $Dir)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    foreach ($purpose in "audit", "lease", "job") {
        $d = Join-Path $Dir $purpose
        New-Item -ItemType Directory -Force -Path $d | Out-Null
        $bytes = New-Object byte[] 48
        $rng.GetBytes($bytes)
        [IO.File]::WriteAllText((Join-Path $d "k1.key"), [Convert]::ToBase64String($bytes), (New-Object Text.UTF8Encoding($false)))
        [IO.File]::WriteAllText((Join-Path $d "keyring.json"), '{"active": "k1", "keys": ["k1"]}', (New-Object Text.UTF8Encoding($false)))
    }
}

function Cleanup {
    Quiet { docker rm -f $api $pg } | Out-Null
    Quiet { docker network rm $net } | Out-Null
    Remove-Item Env:HOMEREACH_OIDC_ROLE_MAP -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $keysDir -ErrorAction SilentlyContinue
}

try {
    Cleanup
    Write-Host "== build"
    Dk build --build-context "features=$(Join-Path $root 'libs/features')" -t $Image (Join-Path $root "backend")

    Write-Host "== image contents"
    $uid = (Quiet { docker run --rm --entrypoint id $Image -u }).Trim()
    Check "runs as non-root (uid 10001)" ($uid -eq "10001") "got '$uid'"
    $dev = Quiet { docker run --rm --entrypoint python $Image -c "import pytest" }
    Check "no pytest in the image" ($dev -match "ModuleNotFoundError")
    $lint = Quiet { docker run --rm --entrypoint python $Image -c "import ruff" }
    Check "no ruff in the image" ($lint -match "ModuleNotFoundError")
    $feat = (Quiet { docker run --rm --entrypoint python $Image -c "import homereach_features as f; print(f.FEATURE_VERSION)" }).Trim()
    Check "the shared feature library is in the image" ($feat -eq "booking-features-v1") $feat

    Write-Host "== database"
    Dk network create $net | Out-Null
    Dk run -d --name $pg --network $net -e POSTGRES_USER=homereach -e POSTGRES_PASSWORD=smoke -e POSTGRES_DB=homereach postgres:16 | Out-Null
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        Start-Sleep -Seconds 2
        $ready = Quiet { docker exec $pg pg_isready -U homereach -h 127.0.0.1 }
    } until ($ready -match "accepting connections" -or (Get-Date) -gt $deadline)
    if ($ready -notmatch "accepting connections") { throw "postgres did not become ready" }
    Start-Sleep -Seconds 2  # the init phase restarts the server once; wait it out
    Dk exec $pg psql -U homereach -d postgres -c "CREATE DATABASE homereach_empty" | Out-Null

    New-KeyRings $keysDir
    $dbUrl = "postgresql+psycopg://homereach:smoke@${pg}:5432/homereach"
    $emptyUrl = "postgresql+psycopg://homereach:smoke@${pg}:5432/homereach_empty"
    $env:HOMEREACH_OIDC_ROLE_MAP = '{"coordinators":"coordinator"}'
    $prod = @(
        "-e", "HOMEREACH_ENV=production",
        "-e", "HOMEREACH_IDENTITY=oidc", "-e", "HOMEREACH_OIDC_ISSUER=https://idp.example.org", "-e", "HOMEREACH_OIDC_AUDIENCE=homereach-api",
        "-e", "HOMEREACH_OIDC_JWKS_URL=https://idp.example.org/jwks.json", "-e", "HOMEREACH_OIDC_ROLE_MAP",  # value comes from this process (JSON quotes do not survive native argument passing in Windows PowerShell)
        "-e", "HOMEREACH_KEY_SOURCE=files", "-e", "HOMEREACH_KEYS_DIR=/run/homereach/keys", "-v", "${keysDir}:/run/homereach/keys:ro",
        "-e", "HOMEREACH_ALLOWED_ORIGINS=https://app.example.org"
    )
    $hardening = @("--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt", "no-new-privileges")

    Write-Host "== schema check before and after migrating"
    $before = Quiet { docker run --rm --network $net -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image python -m homereach.persistence.schema_version }
    Check "schema check fails before migrating" ($before -match "not_migrated") $before
    Dk run --rm --network $net -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image alembic upgrade head | Out-Null
    $after = Quiet { docker run --rm --network $net -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image python -m homereach.persistence.schema_version }
    Check "schema check passes after migrating" ($after -match "^schema: ok") $after

    Write-Host "== production start"
    Dk run -d --name $api --network $net @hardening @prod -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image | Out-Null
    $probe = "import urllib.request as u, urllib.error as e, sys`ntry:`n    r = u.urlopen('http://127.0.0.1:8000/' + sys.argv[1], timeout=3); print(r.status)`nexcept e.HTTPError as x:`n    print(x.code)"
    $status = ""
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        Start-Sleep -Seconds 2
        $status = (Quiet { docker exec $api python -c $probe readyz }).Trim()
    } until ($status -eq "200" -or (Get-Date) -gt $deadline)
    Check "/readyz is 200 on a migrated database" ($status -eq "200") "last status '$status'"
    if ($status -ne "200") { Write-Host (Quiet { docker logs $api }) }
    Check "/healthz is 200" ((Quiet { docker exec $api python -c $probe healthz }).Trim() -eq "200")
    Check "docs are not served in production" ((Quiet { docker exec $api python -c $probe api/docs }).Trim() -eq "404")
    $health = ""
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do { Start-Sleep -Seconds 2; $health = (Quiet { docker inspect --format "{{.State.Health.Status}}" $api }).Trim() } until ($health -eq "healthy" -or (Get-Date) -gt $deadline)
    Check "container health check turns healthy" ($health -eq "healthy") "status '$health'"

    Write-Host "== refusals"
    $unsafe = Quiet { docker run --rm --network $net -e HOMEREACH_ENV=production -e "HOMEREACH_DATABASE_URL=sqlite+pysqlite:///x.db" $Image }
    Check "production refuses SQLite and keys that are not from mounted rings" ($unsafe -match "PostgreSQL" -and $unsafe -match "HOMEREACH_KEY_SOURCE=files") $unsafe
    $unmigrated = Quiet { docker run --rm --network $net @prod -e "HOMEREACH_DATABASE_URL=$emptyUrl" $Image }
    Check "production refuses a database that was never migrated" ($unmigrated -match "not at the expected version") $unmigrated
    $devtoken = Quiet { docker run --rm --network $net -e HOMEREACH_ENV=production -e "HOMEREACH_DATABASE_URL=$dbUrl" -e "HOMEREACH_AUTH_KEY=$(Key)$(Key)" -e "HOMEREACH_AUDIT_HMAC_KEY=$(Key)$(Key)" -e "HOMEREACH_LEASE_KEY=$(Key)$(Key)" -e "HOMEREACH_JOB_KEY=$(Key)$(Key)" $Image }
    Check "production refuses the development token identity" ($devtoken -match "requires HOMEREACH_IDENTITY=oidc") $devtoken
    $envkey = Quiet { docker run --rm --network $net @prod -e "HOMEREACH_DATABASE_URL=$dbUrl" -e "HOMEREACH_JOB_KEY=$(Key)$(Key)" $Image }
    Check "production refuses key material in the environment" ($envkey -match "must not be in the environment; remove HOMEREACH_JOB_KEY") $envkey
    $nokeys = Quiet { docker run --rm --network $net -e HOMEREACH_ENV=production -e HOMEREACH_KEY_SOURCE=files -e HOMEREACH_KEYS_DIR=/nowhere -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image }
    Check "production refuses a missing key directory" ($nokeys -match "key\s+rings:\s+audit: cannot read") $nokeys
    $ring = Quiet { docker run --rm -v "${keysDir}:/keys:ro" --entrypoint python $Image -m homereach.security.keyring check /keys }
    Check "the key tool runs from the image and prints ids only" ($ring -match "audit: active=k1 keys=k1" -and $ring -notmatch "[A-Za-z0-9+/]{40,}") $ring
    $names = Quiet { docker run --rm -e HOMEREACH_ENV=prod $Image }
    Check "an unknown environment name is rejected" ($names -match "HOMEREACH_ENV must be one of") $names
}
finally {
    Cleanup
}

if ($failures.Count -gt 0) {
    Write-Host "`n$($failures.Count) check(s) failed: $($failures -join '; ')"
    exit 1
}
Write-Host "`ncontainer smoke test passed"
