<#
.SYNOPSIS
  Applies the repository settings that the docs rely on (OPS-11). Safe to re-run; it sets, it does not toggle.

.DESCRIPTION
  1. Branch protection on main and dev: changes only through a pull request, the CI checks must pass, no force-pushes,
     no deletion. Administrators are included (enforce_admins) so the rule holds for the repository owner too.
  2. Private vulnerability reporting, so SECURITY.md works as written.

  Needs the GitHub CLI signed in as a repository administrator. Run with -WhatIf to print the settings without applying them.

  Required approvals are set to 0 on purpose: with one maintainer, GitHub would not let the author approve their own pull
  request and every merge would be blocked. Raise `required_approving_review_count` as soon as a second reviewer exists, and
  set `require_code_owner_reviews` to true once .github/CODEOWNERS names more than one person.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string[]] $Branches = @("main", "dev"),
    # Must match the job names in .github/workflows/ci.yml.
    [string[]] $RequiredChecks = @("detect", "repo-hygiene", "backend", "frontend", "science", "container")
)

$ErrorActionPreference = "Stop"
$repo = gh repo view --json nameWithOwner --jq ".nameWithOwner"
if (-not $repo) { throw "gh is not signed in or this is not a GitHub repository" }

$protection = [ordered]@{
    required_status_checks           = [ordered]@{ strict = $false; contexts = $RequiredChecks }
    enforce_admins                   = $true
    required_pull_request_reviews    = [ordered]@{
        required_approving_review_count = 0
        dismiss_stale_reviews           = $true
        require_code_owner_reviews      = $false
    }
    restrictions                     = $null
    allow_force_pushes               = $false
    allow_deletions                  = $false
} | ConvertTo-Json -Depth 5

foreach ($b in $Branches) {
    if ($PSCmdlet.ShouldProcess("$repo@$b", "apply branch protection")) {
        $protection | gh api -X PUT "repos/$repo/branches/$b/protection" --input - --jq .url
        if ($LASTEXITCODE -ne 0) { throw "could not protect $b" }
    } else {
        Write-Host "[$b] would apply:`n$protection"
    }
}

# Private vulnerability reporting is offered for public repositories; GitHub returns 404 for this private personal repository.
# So: try it only when the repository is public, and otherwise say what to do instead (SECURITY.md covers the private case).
$isPrivate = (gh repo view --json isPrivate --jq ".isPrivate") -eq "true"
if ($isPrivate) {
    Write-Warning "repository is private: private vulnerability reporting is not available. SECURITY.md tells reporters to contact the owner directly. Re-run this script after the repository is made public."
} elseif ($PSCmdlet.ShouldProcess($repo, "enable private vulnerability reporting")) {
    gh api -X PUT "repos/$repo/private-vulnerability-reporting"
    if ($LASTEXITCODE -ne 0) { throw "could not enable private vulnerability reporting" }
}
$global:LASTEXITCODE = 0
