# Start the Seed server in Docker Desktop on Windows.
#
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\packs -Config C:\seed\config -Data C:\seed\data
#   (or SEED_PACKS, SEED_CONFIG, SEED_DATA; the parameters win)
#
# Packs is the world-pack root (read only at /packs), Config a directory that may hold server.json (read only at /config),
# Data the one writable directory (/data: the token, later the saves). All three must already exist: every missing one is
# listed and nothing is started. The paths are handed to Docker Desktop as /c/... (C:\... converted). The image is built
# from this checkout when it is not there yet (SEED_IMAGE names it), the container is published on 127.0.0.1:SEED_PORT
# (default 8765), and the token's fingerprint is printed with where to read the token itself.
param(
    [string]$Packs = $env:SEED_PACKS,
    [string]$Config = $env:SEED_CONFIG,
    [string]$Data = $env:SEED_DATA
)
$ErrorActionPreference = "Stop"
$Name = "run_windows.ps1"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$Image = if ($env:SEED_IMAGE) { $env:SEED_IMAGE } else { "the-seed/seed-server:0.1.0" }

$missing = @()
foreach ($mount in @(@("packs", $Packs, "SEED_PACKS"), @("config", $Config, "SEED_CONFIG"), @("data", $Data, "SEED_DATA"))) {
    $label, $value, $variable = $mount
    if (-not $value) {
        $missing += "  ${label}: not given (-$label or $variable)"
    } elseif (-not (Test-Path -LiteralPath $value -PathType Container)) {
        $missing += "  ${label}: $value is not an existing directory"
    }
}
if ($missing.Count -gt 0) {
    [Console]::Error.WriteLine("${Name}: these mount sources are missing; nothing was started:")
    foreach ($line in $missing) { [Console]::Error.WriteLine($line) }
    exit 2
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    [Console]::Error.WriteLine("${Name}: docker is not installed")
    exit 2
}

function ConvertTo-DockerPath([string]$Path) {
    # C:\Users\me\packs -> /c/Users/me/packs: the form Docker Desktop shares a Windows drive under
    $full = (Resolve-Path -LiteralPath $Path).ProviderPath
    if ($full -notmatch '^([A-Za-z]):\\?(.*)$') {
        [Console]::Error.WriteLine("${Name}: $Path is not on a drive letter; Docker Desktop shares C:\... paths")
        exit 2
    }
    return "/" + $Matches[1].ToLower() + "/" + ($Matches[2] -replace '\\', '/')
}

$env:SEED_PACKS = ConvertTo-DockerPath $Packs
$env:SEED_CONFIG = ConvertTo-DockerPath $Config
$env:SEED_DATA = ConvertTo-DockerPath $Data
if (-not $env:SEED_PORT) { $env:SEED_PORT = "8765" }
$env:SEED_IMAGE = $Image
$compose = Join-Path $Here "compose.yaml"

docker image inspect $Image *> $null
if ($LASTEXITCODE -ne 0) {
    docker build -f (Join-Path $Here "Dockerfile") -t $Image $Repo
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
docker compose -f $compose up -d
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$container = (docker compose -f $compose ps -q seed-server | Select-Object -First 1)
$status = "starting"
for ($try = 0; $try -lt 90; $try++) {
    $status = (docker inspect --format '{{.State.Health.Status}}' $container 2> $null)
    if (-not $status) { $status = "gone" }
    if ($status -in @("healthy", "unhealthy", "gone")) { break }
    Start-Sleep -Seconds 1
}
$token = Join-Path (Resolve-Path -LiteralPath $Data).ProviderPath "secrets\token"
Write-Output "seed-server: $status, MCP at http://127.0.0.1:$($env:SEED_PORT)/mcp"
if (Test-Path -LiteralPath $token -PathType Leaf) {
    $fingerprint = (Get-FileHash -Algorithm SHA256 -LiteralPath $token).Hash.Substring(0, 8).ToLower()
    Write-Output "token fingerprint: $fingerprint (the server's log shows the same)"
    Write-Output "the token itself is in ${token}: read it there and send it as the header 'Authorization: Bearer <token>'"
} else {
    [Console]::Error.WriteLine("the token is not there yet; see: docker compose -f $compose logs")
}
if ($status -ne "healthy") { exit 1 }
exit 0
