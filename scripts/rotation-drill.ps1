<#
.SYNOPSIS
  Key rotation drill against the real API image, a real PostgreSQL and mounted key rings (ID-2, ID-3, GOV-7 mechanisms).

.DESCRIPTION
  Walks docs/runbooks/key-rotation.md end to end while the API keeps running, with no restart for the rotation itself:
    add a new key (verify-only) -> activate it -> retire the old one, for the audit, lease and job rings;
    issue and verify job claims with the separate issuer key; a refused (broken) reload; a restart that keeps working;
    anchoring the audit chain head and detecting a rewritten record.
  Every step prints ok/FAIL. Exit code 1 if anything failed.

  WHAT THIS IS NOT: a drill in the target environment. It runs on one machine with Docker, in development mode (the development token
  identity, because production needs a real identity provider), with throwaway keys and synthetic data. It proves the procedure and the
  tooling work against real processes and a real database. The drill in staging, against the chosen key service, is still owed
  (docs/roadmap.md, ID-2). Record that drill's date and outcome in the runbook when it is done.

  Needs Docker. Uses only throwaway containers named hr-drill-* and temp folders, and removes them at the end. The image is built
  if it is missing (or with -Build).
#>
[CmdletBinding()]
param(
    [string] $Image = "homereach-api:smoke",
    [switch] $Build,
    [int] $TimeoutSeconds = 90,
    [int] $ReloadSeconds = 2
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$net = "hr-drill-net"; $pg = "hr-drill-pg"; $api = "hr-drill-api"
$base = Join-Path ([IO.Path]::GetTempPath()) ("hr-drill-" + [guid]::NewGuid().ToString("N"))
$dirs = @{ keys = "$base-keys"; issuer = "$base-issuer"; anchorpriv = "$base-anchorpriv"; anchorpub = "$base-anchorpub"; work = "$base-work" }
$failures = New-Object System.Collections.Generic.List[string]
$dbUrl = "postgresql+psycopg://homereach:drill@${pg}:5432/homereach"

function Dk {
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { & docker @args } finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed ($LASTEXITCODE)" }
}
function Quiet { param([scriptblock] $Block) $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"; try { & $Block *>&1 | Out-String } finally { $ErrorActionPreference = $old } }
function Check($name, [bool] $ok, $detail = "") {
    if ($ok) { Write-Host "ok    $name" } else { Write-Host "FAIL  $name $detail"; $failures.Add($name) }
}
function Open-Up {
    # On Linux the containers run as different users than the host; these are throwaway keys, so make them readable.
    if (Get-Command chmod -ErrorAction SilentlyContinue) {
        $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
        try { & chmod -R a+rwX @($dirs.Values) *>&1 | Out-Null } finally { $ErrorActionPreference = $old }
    }
}
function As-Host-User {
    # On Linux, create files as the calling user (so the host can open them up for the API's user); Docker Desktop needs nothing.
    if (Get-Command id -ErrorAction SilentlyContinue) { return @("--user", "$(& id -u):$(& id -g)") }
    return @()
}
function Img {
    # Run one command of the image's own tools with every drill folder mounted. Sets $script:Exit. Returns the output.
    param([string[]] $A)
    $mounts = @(); foreach ($e in $dirs.GetEnumerator()) { $mounts += "-v"; $mounts += "$($e.Value):/$($e.Key)" }
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    $user = As-Host-User
    try { $out = & docker run --rm --network $net @user @mounts -e "HOMEREACH_DATABASE_URL=$dbUrl" --entrypoint python $Image @A *>&1 | Out-String; $script:Exit = $LASTEXITCODE }
    finally { $ErrorActionPreference = $old }
    Open-Up
    return $out
}
function Keys { param([string[]] $A) $o = Img (@("-m", "homereach.security.keyring") + $A); if ($script:Exit -ne 0) { throw "keyring $($A -join ' ') failed: $o" } }
function Claims { param([string[]] $A) Img (@("-m", "homereach.security.claims") + $A) }
function Anchor { param([string[]] $A) Img (@("-m", "homereach.audit.anchor") + $A) }
function Client {
    param([string[]] $A)
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { (& docker run --rm --network $net -v "$($PSScriptRoot):/drill:ro" --entrypoint python $Image /drill/drill_client.py @A 2>&1 | Out-String).Trim() } finally { $ErrorActionPreference = $old }
}
function Sql { param([string] $Q) (Quiet { docker exec $pg psql -U homereach -d homereach -tA -c $Q }).Trim() }
function AuditKeys { (Sql "select coalesce(key_id, '-') from audit_event order by seq") -split "\s+" | Where-Object { $_ } }
function ClaimKid($header) {
    $s = $header.Replace("-", "+").Replace("_", "/"); while ($s.Length % 4) { $s += "=" }
    ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s)) | ConvertFrom-Json).kid
}
function Wait-Reload { Start-Sleep -Seconds ($ReloadSeconds + 2) }   # the check runs when /readyz or a request touches a ring, at most every $ReloadSeconds
function Ready { Client @("ready") }
function Cleanup {
    Quiet { docker rm -f $api $pg } | Out-Null
    Quiet { docker network rm $net } | Out-Null
    foreach ($d in $dirs.Values) { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue }
}

try {
    Cleanup
    foreach ($d in $dirs.Values) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    Open-Up
    if ($Build -or -not (Quiet { docker image inspect $Image }) -or $LASTEXITCODE -ne 0) {
        Write-Host "== build"
        Dk build --build-context "features=$(Join-Path $root 'libs/features')" -t $Image (Join-Path $root "backend")
    }

    Write-Host "== environment"
    Dk network create $net | Out-Null
    Dk run -d --name $pg --network $net -e POSTGRES_USER=homereach -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=homereach postgres:16 | Out-Null
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do { Start-Sleep -Seconds 2; $r = Quiet { docker exec $pg pg_isready -U homereach -h 127.0.0.1 } } until ($r -match "accepting connections" -or (Get-Date) -gt $deadline)
    if ($r -notmatch "accepting connections") { throw "postgres did not become ready" }
    Start-Sleep -Seconds 2
    $m = Quiet { docker run --rm --network $net -e "HOMEREACH_DATABASE_URL=$dbUrl" $Image alembic upgrade head }
    Check "database migrated" ($LASTEXITCODE -eq 0) $m

    Write-Host "== key rings, first generation"
    Keys @("add", "/keys", "audit", "a")
    Keys @("add", "/keys", "lease", "a")
    Keys @("add", "/issuer", "job", "k1", "--algorithm", "ed25519")                       # the issuer's private key stays in /issuer
    Keys @("add-public", "/keys", "job", "k1", "/issuer/job/k1.pub")                      # the API gets the public key only
    Keys @("add", "/anchorpriv", "anchor", "an1", "--algorithm", "ed25519")
    Keys @("add-public", "/anchorpub", "anchor", "an1", "/anchorpriv/anchor/an1.pub")
    Check "the API's job ring holds no private key" (-not (Get-ChildItem -Recurse "$($dirs.keys)/job" -Filter *.key -ErrorAction SilentlyContinue))

    Write-Host "== start the API (development mode, key files, reload every $ReloadSeconds s)"
    $hardening = @("--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt", "no-new-privileges")
    function Start-Api {
        Quiet { docker rm -f $api } | Out-Null
        Dk run -d --name $api --network $net @hardening -e HOMEREACH_ENV=dev -e "HOMEREACH_DATABASE_URL=$dbUrl" -e HOMEREACH_KEY_SOURCE=files `
            -e HOMEREACH_KEYS_DIR=/run/homereach/keys -e "HOMEREACH_KEY_RELOAD_SECONDS=$ReloadSeconds" -v "$($dirs.keys):/run/homereach/keys:ro" $Image | Out-Null
        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        do { Start-Sleep -Seconds 2; $r = Ready } until ($r -like "200*" -or (Get-Date) -gt $deadline)
        return $r
    }
    $r = Start-Api
    Check "ready on the first generation of keys" ($r -eq "200 keys=ok") $r
    Check "workspace initialised" ((Client @("init")) -eq "200")
    $leaseA = Client @("lease")
    Check "lease issued under key a, and accepted" ($leaseA -notlike "ERROR*" -and (Client @("sync", $leaseA)) -eq "200") $leaseA
    $claimA = (Claims @("issue", "--keys", "/issuer", "--log", "/work/issued.jsonl", "--operator", "drill", "--job-id", "j1", "--tenant", "t1", "--command", "job.reconcile", "--ttl-minutes", "30", "--epoch", "0")).Trim()
    Check "claim issued with k1 is accepted by the API's ring" ((ClaimKid $claimA) -eq "k1" -and ((Claims @("verify", "--keys", "/keys", "--claim", $claimA)) -match "valid:"))
    Check "audit records so far are sealed by a" ((AuditKeys | Select-Object -Unique) -join "," -eq "a") (AuditKeys -join ",")

    Write-Host "== step 1: add the new keys everywhere, verify-only (no restart)"
    Keys @("add", "/keys", "audit", "b"); Keys @("add", "/keys", "lease", "b")
    Keys @("add", "/issuer", "job", "k2", "--algorithm", "ed25519"); Keys @("add-public", "/keys", "job", "k2", "/issuer/job/k2.pub")
    Wait-Reload
    Check "still ready, keys ok, after the files changed" ((Ready) -eq "200 keys=ok")
    Check "old lease still works" ((Client @("sync", $leaseA)) -eq "200")
    Check "a claim issued before the change still verifies after the files changed" ((Claims @("verify", "--keys", "/keys", "--claim", $claimA)) -match "valid:")

    Write-Host "== step 2: activate the new keys (no restart)"
    Keys @("activate", "/keys", "audit", "b"); Keys @("activate", "/keys", "lease", "b"); Keys @("activate", "/issuer", "job", "k2")
    Wait-Reload; Ready | Out-Null
    $leaseB = Client @("lease")
    Check "new lease works, and the old one still does" ($leaseB -notlike "ERROR*" -and (Client @("sync", $leaseB)) -eq "200" -and (Client @("sync", $leaseA)) -eq "200")
    $claimB = (Claims @("issue", "--keys", "/issuer", "--log", "/work/issued.jsonl", "--operator", "drill", "--job-id", "j2", "--tenant", "t1", "--command", "job.reconcile", "--ttl-minutes", "30", "--epoch", "0")).Trim()
    Check "claims are now signed by k2; both generations verify" ((ClaimKid $claimB) -eq "k2" -and ((Claims @("verify", "--keys", "/keys", "--claim", $claimB)) -match "valid:") -and ((Claims @("verify", "--keys", "/keys", "--claim", $claimA)) -match "valid:"))
    $ids = AuditKeys
    Check "audit chain moved forward from a to b and never back" ($ids[0] -eq "a" -and $ids[-1] -eq "b" -and (($ids -join "") -match "^a+b+$")) ($ids -join ",")

    Write-Host "== step 3: retire the old lease and job keys"
    Keys @("remove", "/keys", "lease", "a"); Keys @("remove", "/keys", "job", "k1")
    Wait-Reload; Ready | Out-Null
    Check "the old lease stops working, the new one does not" ((Client @("sync", $leaseA)) -eq "401" -and (Client @("sync", $leaseB)) -eq "200")
    $old = Claims @("verify", "--keys", "/keys", "--claim", $claimA)
    Check "the old claim is refused, the new one is not" ($old -match "INVALID" -and ((Claims @("verify", "--keys", "/keys", "--claim", $claimB)) -match "valid:"))

    Write-Host "== a rotation that must be refused"
    $good = Get-Content -Raw "$($dirs.keys)/lease/keyring.json"
    Set-Content -NoNewline -Path "$($dirs.keys)/lease/keyring.json" -Value "{ not json"
    Open-Up
    Wait-Reload
    $stale = Ready
    Check "a broken key file is refused: the API keeps serving on its old keys and says so" ($stale -eq "200 keys=stale" -and (Client @("sync", $leaseB)) -eq "200") $stale
    Set-Content -NoNewline -Path "$($dirs.keys)/lease/keyring.json" -Value $good
    Open-Up
    Wait-Reload
    Check "fixing the file recovers" ((Ready) -eq "200 keys=ok")

    Write-Host "== a restart reads the same rings"
    $r = Start-Api
    Check "ready after a restart" ($r -eq "200 keys=ok") $r
    Check "a lease signed before the restart still works" ((Client @("sync", $leaseB)) -eq "200")

    Write-Host "== audit anchoring"
    $pub = Anchor @("publish", "--keys", "/anchorpriv", "--path", "/work/anchors.jsonl", "--audit-keys", "/keys")
    Check "the chain verifies and its head is anchored" ($script:Exit -eq 0 -and $pub -match "anchored record") $pub
    $chk = Anchor @("check", "--keys", "/anchorpub", "--path", "/work/anchors.jsonl")
    Check "anchors check out with the public key alone (no audit key)" ($script:Exit -eq 0 -and $chk -match "0 newer records") $chk
    Sql "update audit_event set hash = repeat('f', 64) where seq = (select max(seq) from audit_event)" | Out-Null
    $bad = Anchor @("check", "--keys", "/anchorpub", "--path", "/work/anchors.jsonl")
    Check "a rewritten anchored record is detected" ($script:Exit -eq 1 -and $bad -match "does not match its anchor") $bad
    $refuse = Anchor @("publish", "--keys", "/anchorpriv", "--path", "/work/anchors.jsonl")
    Check "publishing refuses to anchor over the rewrite" ($script:Exit -eq 1 -and $refuse -match "not anchoring over it") $refuse

    Write-Host "== issuance log"
    $log = Claims @("verify-log", "/work/issued.jsonl")
    Check "the claim issuance log chains" ($log -match "ok: 2 records") $log
}
finally {
    Cleanup
}

if ($failures.Count -gt 0) {
    Write-Host "`n$($failures.Count) step(s) failed: $($failures -join '; ')"
    exit 1
}
Write-Host "`nrotation drill passed (local Docker, development mode; the staging drill is still owed)"
