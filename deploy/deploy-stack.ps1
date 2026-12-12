#Requires -Version 5.1
<#
.SYNOPSIS
    Deploys one Citadel stack from the PC #4 jump-host, by image digest (US-406).

.DESCRIPTION
    Called by .github/workflows/deploy.yml on the PC #4 runner, once per target:

      Plant         PC #2  ssh://citadel-plant  (ProxyJump through PC #3, see docs/network.md section 6)
      ControlRoom   PC #3  ssh://citadel-hmi
      EnterpriseIT  PC #4  local Docker

    Steps:
      1. Ask Compose which images the stack needs; refuse any that is not pinned by sha256 digest.
      2. Pull them on PC #4, which has Internet.
      3. Air-gapped targets only: docker save to a file, docker load on the remote host, then confirm
         that the remote host resolves the same digest. Images already there are skipped.
      4. docker compose up --pull never --no-build --wait (fails unless every container is healthy).

    The archive goes through a file on purpose: Windows PowerShell 5.1 corrupts binary data in pipes,
    so "docker save | ssh host docker load" is not safe here.
    The target host must use Docker's containerd image store (the default on new installs of Docker 29+),
    otherwise digests are lost on load and step 3 stops the deploy.

    Image refs and settings come from environment variables (PLANT_IMAGE, GATEWAY_IMAGE, ... PLANT_HOST),
    or from deploy/.env for manual runs.

.EXAMPLE
    .\deploy\deploy-stack.ps1 -Target Plant -DryRun
.EXAMPLE
    .\deploy\deploy-stack.ps1 -Target ControlRoom
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Plant', 'ControlRoom', 'EnterpriseIT')]
    [string]$Target,

    # Override the target Docker endpoint (rehearsals only).
    [string]$DockerHost,

    [int]$WaitTimeoutSeconds = 180,

    # Print the images and the endpoint, change nothing.
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$stacks = @{
    Plant        = @{ File = 'docker-compose.plant.yml';         Endpoint = 'ssh://citadel-plant' }
    ControlRoom  = @{ File = 'docker-compose.control-room.yml';  Endpoint = 'ssh://citadel-hmi' }
    EnterpriseIT = @{ File = 'docker-compose.enterprise-it.yml'; Endpoint = '' }
}
$composeFile = Join-Path $PSScriptRoot $stacks[$Target].File
$endpoint = $stacks[$Target].Endpoint
if ($DockerHost) { $endpoint = $DockerHost }

# Global docker options that select the target daemon (empty = local Docker on PC #4).
$remote = @()
if ($endpoint) { $remote = @('-H', $endpoint) }

function Invoke-Docker {
    param([string[]]$DockerArgs)
    & docker @DockerArgs
    if ($LASTEXITCODE -ne 0) { throw "docker $($DockerArgs -join ' ') failed (exit $LASTEXITCODE)" }
}

function Test-RemoteImage {
    param([string]$Ref)
    # PowerShell 5.1 turns redirected native stderr into a terminating error under 'Stop'.
    $ErrorActionPreference = 'Continue'
    & docker @remote image inspect $Ref 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

$images = @(Invoke-Docker @('compose', '-f', $composeFile, 'config', '--images') | Sort-Object -Unique)
if ($images.Count -eq 0) { throw "No images found in $composeFile" }
$unpinned = @($images | Where-Object { $_ -notmatch '^[^@]+:[^@/]+@sha256:[0-9a-f]{64}$' })
if ($unpinned.Count -gt 0) {
    throw "Refusing to deploy images without a name:tag@sha256 pin: $($unpinned -join ', ')"
}

$where = 'local Docker'
if ($endpoint) { $where = $endpoint }
Write-Host "Target $Target on $where"
$images | ForEach-Object { Write-Host "  $_" }
if ($DryRun) { Write-Host 'Dry run: nothing changed.'; exit 0 }

if ($endpoint) {
    # Fail early, with a clear message, when the OT host cannot be reached.
    Invoke-Docker ($remote + @('version', '--format', 'Remote Docker {{.Server.Version}}'))
}

foreach ($ref in $images) {
    if ($endpoint -and (Test-RemoteImage $ref)) { Write-Host "Already on target: $ref"; continue }
    Invoke-Docker @('pull', '--quiet', $ref)
    if (-not $endpoint) { continue }

    # Save by tag, not by digest: an archive saved by digest has no name, so the target could not find it.
    $tagRef = $ref.Split('@')[0]
    Invoke-Docker @('tag', $ref, $tagRef)
    $archive = Join-Path ([IO.Path]::GetTempPath()) ("citadel-{0}.tar" -f [guid]::NewGuid())
    try {
        Invoke-Docker @('save', '-o', $archive, $tagRef)
        Invoke-Docker ($remote + @('load', '-i', $archive))
    }
    finally {
        if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive -Force }
    }
    if (-not (Test-RemoteImage $ref)) {
        throw "Digest not found on $endpoint after load: $ref. Enable the containerd image store on that host."
    }
    Write-Host "Transferred and digest verified: $ref"
}

Invoke-Docker ($remote + @('compose', '-f', $composeFile, 'up', '-d', '--pull', 'never', '--no-build',
        '--remove-orphans', '--wait', '--wait-timeout', "$WaitTimeoutSeconds"))
Invoke-Docker ($remote + @('compose', '-f', $composeFile, 'ps'))
Write-Host "Deployed $Target."
