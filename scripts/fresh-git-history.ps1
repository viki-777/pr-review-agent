[CmdletBinding()]
param(
    [string]$CommitMessage = 'Initial commit: AI pull-request review agent',
    [string]$Branch = 'main',
    [string]$RemoteUrl,
    [string]$AuthorName,
    [string]$AuthorEmail,
    [switch]$Push,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$gitPath = Join-Path $repoRoot '.git'

function Invoke-Git {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)

    & git -C $repoRoot @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "git $($Arguments -join ' ') failed with exit code $LASTEXITCODE."
    }
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw 'Git is required but was not found on PATH.'
}

if ([string]::IsNullOrWhiteSpace($CommitMessage)) {
    throw 'CommitMessage cannot be empty.'
}

if ([string]::IsNullOrWhiteSpace($AuthorName) -xor [string]::IsNullOrWhiteSpace($AuthorEmail)) {
    throw 'AuthorName and AuthorEmail must be supplied together.'
}

if ($Branch -notmatch '^[A-Za-z0-9][A-Za-z0-9._/-]*$') {
    throw "Invalid branch name: $Branch"
}

$existingRemote = $null
if (Test-Path -LiteralPath $gitPath) {
    $existingRemote = (& git -C $repoRoot config --get remote.origin.url 2>$null)
    if ($LASTEXITCODE -ne 0) {
        $existingRemote = $null
    }
}

if ([string]::IsNullOrWhiteSpace($RemoteUrl)) {
    $RemoteUrl = $existingRemote
}

if (-not $Force) {
    $remoteText = if ([string]::IsNullOrWhiteSpace($RemoteUrl)) { '(none)' } else { $RemoteUrl }
    Write-Host "This will permanently replace the local .git history in:"
    Write-Host "  $repoRoot"
    Write-Host "Branch: $Branch"
    Write-Host "Commit: $CommitMessage"
    Write-Host "Origin: $remoteText"
    Write-Host "No remote push will happen unless -Push is supplied."
    $answer = Read-Host 'Type RESET to continue'
    if ($answer -cne 'RESET') {
        throw 'Operation cancelled.'
    }
}

if (Test-Path -LiteralPath $gitPath) {
    Remove-Item -LiteralPath $gitPath -Recurse -Force
}

Invoke-Git @('init', '--initial-branch', $Branch)
if (-not [string]::IsNullOrWhiteSpace($RemoteUrl)) {
    Invoke-Git @('remote', 'add', 'origin', $RemoteUrl)
}

if (-not [string]::IsNullOrWhiteSpace($AuthorName)) {
    Invoke-Git @('config', 'user.name', $AuthorName)
    Invoke-Git @('config', 'user.email', $AuthorEmail)
}

Invoke-Git @('add', '--all')
Invoke-Git @('commit', '-m', $CommitMessage)

if ($Push) {
    if ([string]::IsNullOrWhiteSpace($RemoteUrl)) {
        throw 'Cannot push without an origin remote. Supply -RemoteUrl.'
    }
    Invoke-Git @('push', '--set-upstream', 'origin', $Branch, '--force')
}

Write-Host ''
Write-Host 'Fresh Git history created successfully.'
& git -C $repoRoot --no-pager log -1 --oneline --decorate
if ($Push) {
    Write-Host 'The new history was force-pushed to origin.'
} else {
    Write-Host 'Nothing was pushed. Review the commit, then push manually when ready.'
}
