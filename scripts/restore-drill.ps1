<#
.SYNOPSIS
  Backup and restore drill against the real API image and a real PostgreSQL (OPS-9, docs/runbooks/backup-restore.md).

.DESCRIPTION
  Walks the runbook end to end on one machine:
    run the API on a migrated database -> advance the recovery epoch -> take a backup (pg_dump, custom format)
    -> carry on writing (this is the data a real disaster would lose) and advance the epoch again
    -> "disaster": stop the API and the database, keep the damaged one for investigation
    -> restore into a brand new PostgreSQL (pg_restore) -> verify (schema at head, audit chain verifies, nothing newer than the backup
       appeared, row-level security still forced on every tenant table)
    -> start the API with the floor from the deployment records and see it report the epoch as behind -> advance once -> no longer behind.
  Every step prints ok/FAIL. Exit code 1 if anything failed. It also prints what it measured (backup time, restore time, size, records
  lost). Those numbers are for a database of a few hundred rows on one laptop or CI runner: they say nothing about RPO or RTO.

  WHAT THIS IS NOT: a restore drill in the target environment, against the chosen backup service, at production size, with the clock
  RPO/RTO targets set by a person (H0.8). It proves the procedure and the tooling work against real processes. It does not test
  point-in-time recovery, restoring across regions, or restoring while real traffic is arriving. The staging drill is still owed
  (docs/roadmap.md, OPS-9; gate H2.2). Record its date and outcome in the runbook when it is done.

  Needs Docker. Uses only throwaway containers named hr-restore-* and temp folders, and removes them at the end. The image is built
  if it is missing (or with -Build).
#>
[CmdletBinding()]
param(
    [string] $Image = "homereach-api:smoke",
    [switch] $Build,
    [int] $TimeoutSeconds = 90
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$net = "hr-restore-net"; $pg1 = "hr-restore-pg1"; $pg2 = "hr-restore-pg2"; $api = "hr-restore-api"
$work = Join-Path ([IO.Path]::GetTempPath()) ("hr-restore-" + [guid]::NewGuid().ToString("N"))
$failures = New-Object System.Collections.Generic.List[string]
$urlFor = @{ $pg1 = "postgresql+psycopg://homereach:drill@${pg1}:5432/homereach"; $pg2 = "postgresql+psycopg://homereach:drill@${pg2}:5432/homereach" }

function Dk {
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { & docker @args } finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -ne 0) { throw "docker $($args -join ' ') failed ($LASTEXITCODE)" }
}
function Quiet { param([scriptblock] $Block) $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"; try { & $Block *>&1 | Out-String } finally { $ErrorActionPreference = $old } }
function Check($name, [bool] $ok, $detail = "") {
    if ($ok) { Write-Host "ok    $name" } else { Write-Host "FAIL  $name $detail"; $failures.Add($name) }
}
function Wait-Postgres($name) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do { Start-Sleep -Seconds 2; $r = Quiet { docker exec $name pg_isready -U homereach -h 127.0.0.1 } } until ($r -match "accepting connections" -or (Get-Date) -gt $deadline)
    if ($r -notmatch "accepting connections") { throw "$name did not become ready" }
    Start-Sleep -Seconds 2   # the image restarts the server once while initialising; give it a moment
}
function Sql { param([string] $Pg, [string] $Q) (Quiet { docker exec $Pg psql -U homereach -d homereach -tA -c $Q }).Trim() }
function Tool {
    # One command of the image's own tools against the named database. Sets $script:Exit. Returns the output.
    param([string] $Pg, [string[]] $A)
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { $out = & docker run --rm --network $net -e "HOMEREACH_DATABASE_URL=$($urlFor[$Pg])" -v "$($PSScriptRoot):/drill:ro" --entrypoint python $Image @A *>&1 | Out-String; $script:Exit = $LASTEXITCODE }
    finally { $ErrorActionPreference = $old }
    return $out.Trim()
}
function Inspect-Db($Pg) { $o = Tool $Pg @("/drill/restore_check.py"); if ($script:Exit -ne 0) { throw "restore_check failed: $o" }; return ($o | ConvertFrom-Json) }
function Client {
    param([string[]] $A)
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { (& docker run --rm --network $net -e "DRILL_URL=http://${api}:8000" -v "$($PSScriptRoot):/drill:ro" --entrypoint python $Image /drill/drill_client.py @A 2>&1 | Out-String).Trim() } finally { $ErrorActionPreference = $old }
}
function Start-Api {
    param([string] $Pg, [int] $Floor = 0)
    Quiet { docker rm -f $api } | Out-Null
    $hardening = @("--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt", "no-new-privileges")
    Dk run -d --name $api --network $net @hardening -e HOMEREACH_ENV=dev -e "HOMEREACH_DATABASE_URL=$($urlFor[$Pg])" -e "HOMEREACH_RECOVERY_EPOCH=$Floor" $Image | Out-Null
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do { Start-Sleep -Seconds 2; $r = Client @("check", "recovery_epoch") } until ($r -match "^\d{3} " -and $r -notmatch "^000" -and $r -notmatch "URLError|Traceback" -or (Get-Date) -gt $deadline)
    return $r
}
function Cleanup {
    Quiet { docker rm -f $api $pg1 $pg2 } | Out-Null
    Quiet { docker network rm $net } | Out-Null
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}

try {
    Cleanup
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    if ($Build -or -not (Quiet { docker image inspect $Image }) -or $LASTEXITCODE -ne 0) {
        Write-Host "== build"
        Dk build --build-context "features=$(Join-Path $root 'libs/features')" -t $Image (Join-Path $root "backend")
    }

    Write-Host "== environment: the production database"
    Dk network create $net | Out-Null
    Dk run -d --name $pg1 --network $net -e POSTGRES_USER=homereach -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=homereach postgres:16 | Out-Null
    Wait-Postgres $pg1
    $m = Quiet { docker run --rm --network $net -e "HOMEREACH_DATABASE_URL=$($urlFor[$pg1])" $Image alembic upgrade head }
    Check "database migrated to head" ($LASTEXITCODE -eq 0) $m

    Write-Host "== normal running, then a backup"
    $r = Start-Api $pg1
    Check "the API is up on the first database" ($r -eq "200 recovery_epoch=ok") $r
    Check "workspace initialised" ((Client @("init")) -eq "200")
    $o = Client @("advance", "0"); Check "the epoch is advanced once before the backup (0 to 1)" ($o -eq "200 stored=1 behind=false") $o
    $before = Inspect-Db $pg1
    Check "the database being backed up is healthy: audit chain verifies, schema at head, RLS forced everywhere" ($before.audit_ok -and $before.schema_ok -and $before.tables_without_forced_rls.Count -eq 0) ($before | ConvertTo-Json -Compress)
    Check "there are audit records to lose and to keep" ($before.audit_rows -gt 1) "$($before.audit_rows)"

    $sw = [Diagnostics.Stopwatch]::StartNew()
    Dk exec $pg1 pg_dump -U homereach -d homereach --format=custom --file=/tmp/backup.dump | Out-Null
    $backupSeconds = $sw.Elapsed.TotalSeconds
    Dk cp "${pg1}:/tmp/backup.dump" (Join-Path $work "backup.dump") | Out-Null
    $size = (Get-Item (Join-Path $work "backup.dump")).Length
    Check "a backup file exists and is not empty" ($size -gt 1000) "$size bytes"

    Write-Host "== writes after the backup (what a disaster would lose)"
    $o = Client @("advance", "1"); Check "the epoch is advanced again after the backup (1 to 2)" ($o -eq "200 stored=2 behind=false") $o
    $lease = Client @("lease")
    for ($i = 0; $i -lt 3; $i++) { Client @("sync", $lease) | Out-Null }
    $lost = Inspect-Db $pg1
    Check "the live database moved on past the backup" ($lost.audit_rows -gt $before.audit_rows -and $lost.stored_epoch -eq 2) ($lost | ConvertTo-Json -Compress)

    Write-Host "== disaster: stop everything, keep the damaged database for investigation"
    Dk stop $api $pg1 | Out-Null
    Check "the damaged database is preserved, not deleted" ((Quiet { docker ps -a --filter "name=$pg1" --format "{{.Names}}" }).Trim() -eq $pg1)

    Write-Host "== restore into a brand new database"
    Dk run -d --name $pg2 --network $net -e POSTGRES_USER=homereach -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=homereach postgres:16 | Out-Null
    Wait-Postgres $pg2
    $sw.Restart()
    Dk cp (Join-Path $work "backup.dump") "${pg2}:/tmp/backup.dump" | Out-Null
    Dk exec $pg2 pg_restore -U homereach -d homereach --exit-on-error --no-owner /tmp/backup.dump | Out-Null
    $restoreSeconds = $sw.Elapsed.TotalSeconds
    $mig = Tool $pg2 @("-m", "homereach.persistence.schema_version")
    Check "the restored database is at the migration head (nothing skipped)" ($script:Exit -eq 0) $mig
    $after = Inspect-Db $pg2
    Check "the audit chain verifies end to end on the restored database" ($after.audit_ok)
    Check "the restored database holds exactly what the backup held: no more, no fewer records, same chain head" ($after.audit_rows -eq $before.audit_rows -and $after.audit_head -eq $before.audit_head) ($after | ConvertTo-Json -Compress)
    Check "row-level security is enabled and forced on every tenant table after the restore" ($after.tables_without_forced_rls.Count -eq 0) ($after.tables_without_forced_rls -join ",")
    Check "the stored epoch went back with the backup (1, not 2): this is the case the runbook warns about" ($after.stored_epoch -eq 1)

    Write-Host "== the limit: an API started with no floor cannot tell"
    $r = Start-Api $pg2
    Check "with no floor and no memory of the lost epoch, a cold start reports ok (documented limit: the floor is the durable guard)" ($r -eq "200 recovery_epoch=ok") $r

    Write-Host "== fence: start with the floor from the deployment records (2), see behind, advance once"
    $r = Start-Api $pg2 2
    Check "readiness says the epoch is behind and the API stays up to be fixed" ($r -eq "200 recovery_epoch=behind") $r
    $o = Client @("epoch"); Check "the epoch endpoint says behind" ($o -eq "200 stored=1 floor=2 behind=true") $o
    $o = Client @("advance", "1"); Check "advancing once lands above every epoch used before (3, so claims at epoch 2 are fenced)" ($o -eq "200 stored=3 behind=false") $o
    Check "readiness no longer says behind" ((Client @("check", "recovery_epoch")) -eq "200 recovery_epoch=ok")
    $final = Inspect-Db $pg2
    Check "the advance is in the audit chain, which still verifies" ($final.audit_ok -and $final.audit_rows -gt $after.audit_rows -and $final.stored_epoch -eq 3)

    Write-Host "== the check can fail: damage the restored chain"
    Sql $pg2 "update audit_event set hash = repeat('f', 64) where seq = (select max(seq) from audit_event)" | Out-Null
    $damaged = Inspect-Db $pg2
    Check "a rewritten record is caught by the same verification" (-not $damaged.audit_ok) ($damaged | ConvertTo-Json -Compress)

    Write-Host ("`nmeasured on this machine, with a few hundred rows (not an RPO or an RTO): backup {0:N1} s, restore {1:N1} s, file {2:N0} bytes, {3} audit records written after the backup were lost" -f $backupSeconds, $restoreSeconds, $size, ($lost.audit_rows - $before.audit_rows))
}
finally {
    Cleanup
}

if ($failures.Count -gt 0) {
    Write-Host "`n$($failures.Count) step(s) failed: $($failures -join '; ')"
    exit 1
}
Write-Host "`nrestore drill passed (local Docker, development mode, synthetic data; the staging drill is still owed)"
