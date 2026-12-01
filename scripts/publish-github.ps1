# Publish to a NEW GitHub repository under the explicitly chosen account.
# Example: .\scripts\publish-github.ps1 -Owner "YourOtherAccount"
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$')]
    [string]$Owner,
    [string]$Name = 'tg-ads-expiry-mini'
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path))
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'Git is not installed.' }
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw 'GitHub CLI (gh) is not installed.' }
$active = (& gh api user --jq .login)
if ($LASTEXITCODE -ne 0 -or -not $active) { throw 'First run gh auth login, then gh auth switch --user YOUR_OTHER_ACCOUNT.' }
$active = ("$active").Trim()
if ($active -ine $Owner) { throw "STOP: Active GitHub account is '$active', but requested owner is '$Owner'. Run gh auth switch --user $Owner" }
if ($active -ieq 'Byusdt') { throw 'STOP: This release must use your other GitHub account, not Byusdt.' }
if (Test-Path .git) { throw 'STOP: A .git directory already exists. Use a freshly extracted source ZIP for first publication.' }
foreach ($sensitive in @('.env', 'data', 'backups')) {
    if (Test-Path $sensitive) { throw "STOP: Remove PRIVATE '$sensitive' from this release folder before publishing." }
}
$repo = "$Owner/$Name"
Write-Host "Publishing v1.0.8 to PUBLIC repository: https://github.com/$repo"
# Do not alter global author configuration or the currently running server.
$id = (& gh api user --jq .id)
if ($LASTEXITCODE -ne 0 -or -not $id) { throw 'Unable to read GitHub account id.' }
& gh auth setup-git
if ($LASTEXITCODE -ne 0) { throw 'gh auth setup-git failed.' }
& git init -b main
if ($LASTEXITCODE -ne 0) { throw 'git init failed.' }
& git config --local user.name $Owner
& git config --local user.email ("$id+$Owner@users.noreply.github.com")
& git add -A
if ($LASTEXITCODE -ne 0) { throw 'git add failed.' }
$tracked = @(& git diff --cached --name-only)
if ($tracked | Where-Object { $_ -match '(^|/)(\.env$|data/|backups/)|\.(sqlite|sqlite3|db)(-|$)|\.pem$|\.key$' }) {
    throw 'STOP: A secret or database file is staged.'
}
& git commit -m 'release: TG Ads Expiry Mini v1.0.8 public source'
if ($LASTEXITCODE -ne 0) { throw 'git commit failed.' }
& gh repo create $repo --public --source . --remote origin --push
if ($LASTEXITCODE -ne 0) { throw 'Repository creation or push failed. No release was created.' }
& git tag v1.0.8
if ($LASTEXITCODE -ne 0) { throw 'Tag creation failed.' }
& git push origin v1.0.8
if ($LASTEXITCODE -ne 0) { throw 'Tag push failed.' }
& gh release create v1.0.8 --repo $repo --title 'v1.0.8 (beta)' --prerelease --generate-notes
if ($LASTEXITCODE -ne 0) { throw 'Source pushed, but GitHub Release creation failed.' }
Write-Host "SUCCESS: https://github.com/$repo"
Write-Host "RELEASE: https://github.com/$repo/releases/tag/v1.0.8"
