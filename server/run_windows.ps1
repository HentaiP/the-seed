# Start the Seed server in Docker Desktop on Windows, or stop it.
#
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\packs -Config C:\seed\config -Data C:\seed\data
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -ProtectData   (first make Data yours alone)
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Down              (stop and remove the container)
#   (or SEED_PACKS, SEED_CONFIG, SEED_DATA; the parameters win)
#
# Packs is the world-pack root (read only at /packs), Config a directory that may hold server.json (read only at /config),
# Data the one writable directory (/data: the token, later the saves). All three must already exist: every missing one is
# listed and nothing is started. Data keeps the token, and on Docker Desktop a file the container writes there takes the
# directory's own access list, so Data must be yours alone: an entry that lets anyone but you, SYSTEM and Administrators
# read it (Everyone, Users, Authenticated Users, ...) is refused with the one icacls command that fixes it (by SID, so it
# works in any language: inherited entries off, explicit ones of those readers removed, full control for you, SYSTEM and
# Administrators), and -ProtectData runs that command first. The paths are handed to Docker Desktop as /c/...
# (C:\... converted). The image is built from this checkout when it is not there yet (SEED_IMAGE names it), the container
# is published on 127.0.0.1:SEED_PORT (default 8765), and the token's fingerprint is printed with where to read the token
# itself. -Down runs docker compose down --remove-orphans: it needs none of the three directories, which may be gone.
#
# Windows PowerShell 5.1 turns what a native command writes to stderr into error records once its output is redirected,
# and under $ErrorActionPreference = "Stop" the first of them ends the script: docker writes its progress there, and "No
# such image". So every native command runs through Invoke-Native or Get-NativeOutput, with "Continue" for that call
# alone, and only its exit code says whether it worked; "Stop" stays for the cmdlets. What they pass on is text: an
# error record's line is its exception's message (the record's own ToString() of an empty line is the type name,
# System.Management.Automation.RemoteException), and blank lines are dropped.
param(
    [string]$Packs = $env:SEED_PACKS,
    [string]$Config = $env:SEED_CONFIG,
    [string]$Data = $env:SEED_DATA,
    [switch]$ProtectData,
    [switch]$Down
)
$ErrorActionPreference = "Stop"
$Name = "run_windows.ps1"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$Image = if ($env:SEED_IMAGE) { $env:SEED_IMAGE } else { "the-seed/seed-server:0.1.0" }
$Compose = Join-Path $Here "compose.yaml"

function ConvertTo-NativeText($Item) {
    # One line a native command printed, as text. Windows PowerShell 5.1 hands each stderr line back as an error record
    # whose exception's message is the line; the record's ToString() of an empty line would be the exception's type name.
    if ($Item -is [System.Management.Automation.ErrorRecord]) {
        if ($null -ne $Item.Exception) { return [string]$Item.Exception.Message }
        return [string]$Item.TargetObject
    }
    return [string]$Item
}

function Invoke-Native {
    # Run a native command and return its exit code. What it prints is passed on as plain text (its stderr to stderr),
    # never as an error record, blank lines left out; -Quiet drops it.
    param([Parameter(Mandatory = $true)][string]$FilePath, [string[]]$ArgumentList = @(), [switch]$Quiet)
    $ErrorActionPreference = "Continue"
    if ($Quiet) {
        & $FilePath @ArgumentList *> $null
    } else {
        & $FilePath @ArgumentList 2>&1 | ForEach-Object {
            $text = ConvertTo-NativeText $_
            if ([string]::IsNullOrWhiteSpace($text)) { return }
            if ($_ -is [System.Management.Automation.ErrorRecord]) {
                [Console]::Error.WriteLine($text)
            } else {
                [Console]::Out.WriteLine($text)
            }
        }
    }
    return [int]$LASTEXITCODE
}

function Get-NativeOutput {
    # Run a native command: its exit code (Code) and the lines it printed on stdout as text, blank ones left out (Lines);
    # its stderr is dropped.
    param([Parameter(Mandatory = $true)][string]$FilePath, [string[]]$ArgumentList = @())
    $ErrorActionPreference = "Continue"
    $lines = @(& $FilePath @ArgumentList 2> $null | ForEach-Object { ConvertTo-NativeText $_ } |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    return [pscustomobject]@{ Code = [int]$LASTEXITCODE; Lines = $lines }
}

function Stop-Script([string]$Message, [int]$Code = 2) {
    [Console]::Error.WriteLine("${Name}: $Message")
    exit $Code
}

function Assert-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Stop-Script "docker is not installed" }
}

if ($Down) {
    if ($ProtectData) { Stop-Script "-ProtectData is for starting; -Down only stops" }
    Assert-Docker
    # compose reads the whole file, and its three mounts are required variables; down mounts nothing, so any absolute
    # path satisfies them (the directories may be gone by now)
    $env:SEED_PACKS = "/nonexistent/seed-packs"
    $env:SEED_CONFIG = "/nonexistent/seed-config"
    $env:SEED_DATA = "/nonexistent/seed-data"
    $env:SEED_IMAGE = $Image
    $code = Invoke-Native docker @("compose", "-f", $Compose, "down", "--remove-orphans")
    if ($code -ne 0) { Stop-Script "docker compose down failed (exit code $code)" $code }
    Write-Output "seed-server: stopped and removed (docker compose down)"
    exit 0
}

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

# Data keeps the token: nobody but you, SYSTEM and Administrators may read it or what it will hold.
$DataPath = (Resolve-Path -LiteralPath $Data).ProviderPath
$Me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$Grants = @("*${Me}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F")

function Get-OtherReaders([string]$Path) {
    # Who else an Allow entry of $Path's access list lets read (ReadData, generic read or generic all), the directory
    # itself or what it will hold, besides you, SYSTEM, Administrators and CREATOR OWNER (whoever creates a file there:
    # you): one object per SID, Explicit when one of its entries is the directory's own rather than inherited.
    $mine = @($Me, "S-1-5-18", "S-1-5-32-544", "S-1-3-0")
    $found = [ordered]@{}
    $rules = (Get-Acl -LiteralPath $Path).GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { continue }
        $rights = [int]$rule.FileSystemRights
        $reads = (($rights -band 1) -ne 0) -or (($rights -band 0x10000000) -ne 0) -or (($rights -band [int]::MinValue) -ne 0)
        $sid = $rule.IdentityReference.Value
        if (-not $reads -or ($mine -contains $sid)) { continue }
        $found[$sid] = ($found.Contains($sid) -and $found[$sid]) -or (-not $rule.IsInherited)
    }
    return ,@($found.Keys | ForEach-Object { [pscustomobject]@{ Sid = $_; Explicit = $found[$_] } })
}

function Get-AccountName([string]$Sid) {
    try {
        return (New-Object System.Security.Principal.SecurityIdentifier($Sid)).Translate([System.Security.Principal.NTAccount]).Value
    } catch {
        return $Sid
    }
}

try {
    $others = Get-OtherReaders $DataPath
} catch {
    Stop-Script "the access list of $DataPath cannot be read ($($_.Exception.GetType().Name)); nothing was started"
}
if ($others.Count -gt 0) {
    # /inheritance:r drops the inherited entries, /remove:g the directory's own entries for those readers (when it has
    # any), /grant:r gives you, SYSTEM and Administrators full control; what Data already holds inherits the result.
    $removals = @($others | Where-Object { $_.Explicit } | ForEach-Object { "*$($_.Sid)" })
    $arguments = @($DataPath, "/inheritance:r")
    if ($removals.Count -gt 0) { $arguments += @("/remove:g") + $removals }
    $arguments += @("/grant:r") + $Grants
    $Fix = "icacls " + (($arguments | ForEach-Object { if ($_ -like "/*") { $_ } else { "`"$_`"" } }) -join " ")
    if (-not $ProtectData) {
        $who = ($others | ForEach-Object { "$(Get-AccountName $_.Sid) ($($_.Sid))" }) -join ", "
        [Console]::Error.WriteLine("${Name}: $DataPath lets others read what it holds ($who), and the token is kept there; nothing was started.")
        [Console]::Error.WriteLine("Make it yours alone (you, SYSTEM and Administrators) with this one command, or run again with -ProtectData:")
        [Console]::Error.WriteLine("  $Fix")
        exit 2
    }
    $code = Invoke-Native icacls $arguments -Quiet
    if ($code -ne 0) { Stop-Script "icacls could not change the access list of $DataPath (exit code $code); nothing was started" }
    if ((Get-OtherReaders $DataPath).Count -gt 0) { Stop-Script "$DataPath still lets others read it after icacls; nothing was started" }
    Write-Output "${Name}: made $DataPath yours alone: $Fix"
}
Assert-Docker

function ConvertTo-DockerPath([string]$Path) {
    # C:\Users\me\packs -> /c/Users/me/packs: the form Docker Desktop shares a Windows drive under
    $full = (Resolve-Path -LiteralPath $Path).ProviderPath
    if ($full -notmatch '^([A-Za-z]):\\?(.*)$') { Stop-Script "$Path is not on a drive letter; Docker Desktop shares C:\... paths" }
    return "/" + $Matches[1].ToLower() + "/" + ($Matches[2] -replace '\\', '/')
}

$env:SEED_PACKS = ConvertTo-DockerPath $Packs
$env:SEED_CONFIG = ConvertTo-DockerPath $Config
$env:SEED_DATA = ConvertTo-DockerPath $Data
if (-not $env:SEED_PORT) { $env:SEED_PORT = "8765" }
$env:SEED_IMAGE = $Image

if ((Invoke-Native docker @("image", "inspect", $Image) -Quiet) -ne 0) {
    $code = Invoke-Native docker @("build", "-f", (Join-Path $Here "Dockerfile"), "-t", $Image, $Repo)
    if ($code -ne 0) { Stop-Script "docker build failed (exit code $code)" $code }
}
$code = Invoke-Native docker @("compose", "-f", $Compose, "up", "-d")
if ($code -ne 0) { Stop-Script "docker compose up failed (exit code $code)" $code }
$found = Get-NativeOutput docker @("compose", "-f", $Compose, "ps", "-q", "seed-server")
$container = $found.Lines | Select-Object -First 1
if ($found.Code -ne 0 -or -not $container) { Stop-Script "no seed-server container after docker compose up (exit code $($found.Code))" 1 }
$status = "starting"
for ($try = 0; $try -lt 90; $try++) {
    $health = Get-NativeOutput docker @("inspect", "--format", "{{.State.Health.Status}}", "$container")
    $status = if ($health.Code -eq 0 -and $health.Lines.Count -gt 0) { ([string]$health.Lines[0]).Trim() } else { "gone" }
    if ($status -in @("healthy", "unhealthy", "gone")) { break }
    Start-Sleep -Seconds 1
}
$token = Join-Path $DataPath "secrets\token"
Write-Output "seed-server: $status, MCP at http://127.0.0.1:$($env:SEED_PORT)/mcp"
if (Test-Path -LiteralPath $token -PathType Leaf) {
    $fingerprint = (Get-FileHash -Algorithm SHA256 -LiteralPath $token).Hash.Substring(0, 8).ToLower()
    Write-Output "token fingerprint: $fingerprint (the server's log shows the same)"
    Write-Output "the token itself is in ${token}: read it there and send it as the header 'Authorization: Bearer <token>'"
} else {
    [Console]::Error.WriteLine("the token is not there yet; see: docker compose -f $Compose logs")
}
if ($status -ne "healthy") { exit 1 }
exit 0
