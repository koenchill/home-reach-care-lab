<#
.SYNOPSIS
  Builds the API image and proves it behaves the way the deploy docs say (OPS-1). Used by CI and runnable locally.

.DESCRIPTION
  Starts a throwaway PostgreSQL 16 and checks, against the real image:
    - it contains no test or lint tooling, and runs as a non-root user with a read-only filesystem
    - `alembic upgrade head` works from the image and the schema check agrees
    - production mode starts, reports healthy on /healthz and ready on /readyz
    - production refuses to start with unsafe settings (including the development token identity and key material in the environment),
      and on a database that was never migrated. Production keys are random key rings mounted read-only from a throwaway folder (ID-2). The job ring holds public keys only; the private claim-signing key stays in a separate folder (ID-3).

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
$issuerDir = $keysDir + "-issuer"   # the claim issuer's private key: never mounted into the API
$badDir = $keysDir + "-bad"         # an API key folder that wrongly holds the private claim key
$keygen = "hr-smoke-keygen"
function New-KeyRings {
    # One ring per purpose in the layout the files provider reads (ID-2): <dir>/<purpose>/keyring.json and <id>.key (base64, random per run).
    param([string] $Dir)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    foreach ($purpose in "audit", "lease") {
        $d = Join-Path $Dir $purpose
        New-Item -ItemType Directory -Force -Path $d | Out-Null
        $bytes = New-Object byte[] 48
        $rng.GetBytes($bytes)
        [IO.File]::WriteAllText((Join-Path $d "k1.key"), [Convert]::ToBase64String($bytes), (New-Object Text.UTF8Encoding($false)))
        [IO.File]::WriteAllText((Join-Path $d "keyring.json"), '{"active": "k1", "keys": ["k1"]}', (New-Object Text.UTF8Encoding($false)))
    }
}

function New-JobRing {
    # The job ring is Ed25519: the issuer keeps the private key, the API folder gets the public key only. Generated inside the image with the
    # operator tool (the same commands as the runbook), then copied out.
    param([string] $Dir, [string] $IssuerDir)
    Dk run --name $keygen --entrypoint sh $Image -c "python -m homereach.security.keyring add /tmp/issuer job k1 --algorithm ed25519 && python -m homereach.security.keyring add-public /tmp/api job k1 /tmp/issuer/job/k1.pub" | Out-Null
    New-Item -ItemType Directory -Force -Path $Dir, $IssuerDir | Out-Null
    Dk cp "${keygen}:/tmp/api/job" $Dir | Out-Null
    Dk cp "${keygen}:/tmp/issuer/job" $IssuerDir | Out-Null
    Quiet { docker rm -f $keygen } | Out-Null
    # On Linux, docker cp gives the files to the calling user with mode 0600, which the container's user (10001) could not read.
    # These are throwaway keys, so open them up for the test only.
    if (Get-Command chmod -ErrorAction SilentlyContinue) { & chmod -R a+rX $Dir $IssuerDir }
}

function Cleanup {
    Quiet { docker rm -f $api $pg $keygen } | Out-Null
    Quiet { docker network rm $net } | Out-Null
    Remove-Item Env:HOMEREACH_OIDC_ROLE_MAP -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $keysDir, $issuerDir, $badDir -ErrorAction SilentlyContinue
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
    New-JobRing $keysDir $issuerDir
    $dbUrl = "postgresql+psycopg://homereach:smoke@${pg}:5432/homereach"
    $emptyUrl = "postgresql+psycopg://homereach:smoke@${pg}:5432/homereach_empty"
    $env:HOMEREACH_OIDC_ROLE_MAP = '{"coordinators":"coordinator"}'
    $metricsToken = (Key) + (Key)
    # Production refuses to start without the epoch high-water file. The directory must exist, so every
    # production launch below mounts a tmpfs on /tmp (the long-running one through $hardening).
    $prod = @(
        "-e", "HOMEREACH_ENV=production", "-e", "HOMEREACH_METRICS_TOKEN=$metricsToken",
        "-e", "HOMEREACH_EPOCH_SEEN_FILE=/tmp/homereach-epoch-seen",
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
    $mprobe = "import urllib.request as u, urllib.error as e, sys`nreq = u.Request('http://127.0.0.1:8000/metrics', headers={'Authorization': 'Bearer ' + sys.argv[1]})`ntry:`n    r = u.urlopen(req, timeout=15); print(r.status); print(r.read().decode())`nexcept e.HTTPError as x:`n    print(x.code)"
    $scrape = Quiet { docker exec $api python -c $mprobe $metricsToken }
    Check "/metrics answers with the token and reports the SLIs" ($scrape -match "(?m)^200" -and $scrape -match 'homereach_sli_measured\{sli="queue_lag"\} 1' -and $scrape -match 'homereach_sli_measured\{sli="audit_chain_integrity"\} 1') $scrape
    Check "/metrics refuses a wrong token" ((Quiet { docker exec $api python -c $mprobe wrong }).Trim() -eq "401")
    $logs = Quiet { docker logs $api }
    Check "production logs are JSON, one line per request, with the route template and no URL" ($logs -match '"msg":"request"' -and $logs -match '"route":"unmatched"' -and $logs -notmatch "api/docs") $logs
    $health = ""
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do { Start-Sleep -Seconds 2; $health = (Quiet { docker inspect --format "{{.State.Health.Status}}" $api }).Trim() } until ($health -eq "healthy" -or (Get-Date) -gt $deadline)
    Check "container health check turns healthy" ($health -eq "healthy") "status '$health'"

    Write-Host "== refusals"
    $unsafe = Quiet { docker run --rm --network $net -e HOMEREACH_ENV=production -e "HOMEREACH_DATABASE_URL=sqlite+pysqlite:///x.db" $Image }
    Check "production refuses SQLite and keys that are not from mounted rings" ($unsafe -match "PostgreSQL" -and $unsafe -match "HOMEREACH_KEY_SOURCE=files") $unsafe
    $unmigrated = Quiet { docker run --rm --network $net --tmpfs /tmp @prod -e "HOMEREACH_DATABASE_URL=$emptyUrl" $Image }
    Check "production refuses a database that was never migrated" ($unmigrated -match "not at the expected version") $unmigrated
    $devtoken = Quiet { docker run --rm --network $net -e HOMEREACH_ENV=production -e "HOMEREACH_DATABASE_URL=$dbUrl" -e "HOMEREACH_AUTH_KEY=$(Key)$(Key)" -e "HOMEREACH_AUDIT_HMAC_KEY=$(Key)$(Key)" -e "HOMEREACH_LEASE_KEY=$(Key)$(Key)" -e "HOMEREACH_JOB_KEY=$(Key)$(Key)" $Image }
    Check "production refuses the development token identity" ($devtoken -match "requires HOMEREACH_IDENTITY=oidc") $devtoken
    $envkey = Quiet { docker run --rm --network $net --tmpfs /tmp @prod -e "HOMEREACH_DATABASE_URL=$dbUrl" -e "HOMEREACH_JOB_KEY=$(Key)$(Key)" $Image }
    Check "production refuses key material in the environment" ($envkey -match "must not be in the environment; remove HOMEREACH_JOB_KEY") $envkey
    $nokeys = Quiet { docker run --rm --network $net -e HOMEREACH_ENV=production -e HOMEREACH_KEY_SOURCE=files -e HOMEREACH_KEYS_DIR=/nowhere -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image }
    Check "production refuses a missing key directory" ($nokeys -match "key\s+rings:\s+audit: cannot read") $nokeys
    $ring = Quiet { docker run --rm -v "${keysDir}:/keys:ro" --entrypoint python $Image -m homereach.security.keyring check /keys }
    Check "the key tool runs from the image and prints ids only" ($ring -match "audit: active=k1 keys=k1" -and $ring -notmatch "[A-Za-z0-9+/]{40,}") $ring
    $signing = Quiet { docker run --rm -v "${issuerDir}:/issuer:ro" --entrypoint python $Image -m homereach.security.keyring check /issuer --purpose job }
    Check "the issuer's ring can sign and the API's cannot" ($signing -match "algorithm=ed25519 signing=yes" -and $ring -match "job: active=- keys=k1 algorithm=ed25519 signing=no") "$signing $ring"
    Copy-Item -Recurse $keysDir $badDir
    Remove-Item -Recurse -Force (Join-Path $badDir "job")
    Copy-Item -Recurse (Join-Path $issuerDir "job") (Join-Path $badDir "job")
    $prodBad = $prod | ForEach-Object { $_.Replace($keysDir, $badDir) }
    $badjob = Quiet { docker run --rm --network $net --tmpfs /tmp @prodBad -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image }
    Check "production refuses a job ring that can sign" ($badjob -match "cannot sign") $badjob

    Write-Host "== job claims"
    $issueAndCheck = 'python -m homereach.security.claims issue --keys /issuer --log /tmp/issued.jsonl --operator smoke --job-id smoke-1 --tenant t1 --command job.reconcile --ttl-minutes 5 --epoch 0 > /tmp/claim && python -m homereach.security.claims verify --keys /keys --claim $(cat /tmp/claim) && python -m homereach.security.claims verify-log /tmp/issued.jsonl'
    $claim = Quiet { docker run --rm --tmpfs /tmp -v "${issuerDir}:/issuer:ro" -v "${keysDir}:/keys:ro" --entrypoint sh $Image -c $issueAndCheck }
    Check "a claim issued with the private key is accepted by the API's public ring, and the issuance log chains" ($claim -match "valid: job:smoke-1" -and $claim -match "ok: 1 records chain") $claim
    $apiIssue = Quiet { docker run --rm --tmpfs /tmp -v "${keysDir}:/keys:ro" --entrypoint python $Image -m homereach.security.claims issue --keys /keys --log /tmp/x.jsonl --operator smoke --job-id smoke-2 --tenant t1 --command job.reconcile --ttl-minutes 5 --epoch 0 }
    Check "the API's key folder cannot issue a claim" ($apiIssue -match "error" -and $apiIssue -notmatch "^[A-Za-z0-9_-]{60,}") $apiIssue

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
