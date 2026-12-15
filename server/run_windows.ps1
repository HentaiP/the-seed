# Start the Seed server in Docker Desktop on Windows, or stop it.
#
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\packs -Config C:\seed\config -Data C:\seed\data
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -ProtectData   (first make Data yours alone)
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -Uid 1000 -Gid 1000   (the container's user)
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Down              (stop and remove the container)
#   (or SEED_PACKS, SEED_CONFIG, SEED_DATA; the parameters win)
#
# Packs is the world-pack root (read only at /packs), Config a directory that may hold server.json (read only at /config),
# Data the one writable directory (/data: the token, later the saves). Each is given as an absolute path on a drive
# (C:\...) without a .. component, and all three must already exist: every missing or refused one is listed and nothing
# is started. Data may neither lie inside Packs or Config nor hold one of them (compared by their final paths, links and
# junctions followed): through the writable /data the container could change what it may only read. Data keeps the token, and on Docker Desktop a file the container writes there takes the
# directory's own access list, so Data must be yours alone, and so must Data\secrets and Data\secrets\token when they
# are there already: an allow entry that lets anyone but you, SYSTEM and Administrators read or change one of them
# (Everyone, Users, Authenticated Users, ...; a write-only one counts) is refused with the icacls commands that fix it (by
# SID, so they work in any language: for Data inherited entries off, explicit ones of those accounts removed, full
# control for you, SYSTEM and Administrators; for the secrets directory or the token with entries of its own, /reset
# back to what it inherits from Data), and -ProtectData runs them first (after every check above). The container runs
# as the image's own user (10001:10001), or as -Uid/-Gid when they are given (neither may be 0, root): SEED_UID and
# SEED_GID inherited from the environment are not used. The paths are handed to Docker Desktop as /c/... (C:\...
# converted). The image is built from this checkout when it is not there yet (SEED_IMAGE names it), the container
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
    [string]$Uid,
    [string]$Gid,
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
$refused = @()
foreach ($mount in @(@("packs", $Packs, "SEED_PACKS"), @("config", $Config, "SEED_CONFIG"), @("data", $Data, "SEED_DATA"))) {
    $label, $value, $variable = $mount
    if (-not $value) {
        $missing += "  ${label}: not given (-$label or $variable)"
    } elseif ($value -notmatch '^[A-Za-z]:[\\/]') {
        $refused += "  ${label}: $value is not an absolute path on a drive (C:\...)"
    } elseif (@($value -split '[\\/]' | Where-Object { $_ -match '^[. ]*\.[. ]*\.[. ]*$' }).Count -gt 0) {
        # .. itself, and what Windows reads as .. once it drops a name's trailing dots and spaces
        $refused += "  ${label}: $value has a .. component"
    } elseif (-not (Test-Path -LiteralPath $value -PathType Container)) {
        $missing += "  ${label}: $value is not an existing directory"
    }
}
if ($refused.Count -gt 0) {
    [Console]::Error.WriteLine("${Name}: these mount sources are refused (each must be an absolute path without ..); nothing was started:")
    foreach ($line in $refused) { [Console]::Error.WriteLine($line) }
}
if ($missing.Count -gt 0) {
    [Console]::Error.WriteLine("${Name}: these mount sources are missing; nothing was started:")
    foreach ($line in $missing) { [Console]::Error.WriteLine($line) }
}
if ($refused.Count -gt 0 -or $missing.Count -gt 0) { exit 2 }

# Data is the one writable mount: it may neither lie inside a read-only one nor hold one, or the container could change
# the packs or the configuration through /data. Each directory is compared by its final path (what an open handle of it
# is: links, junctions and 8.3 names resolved), without regard to case.
Add-Type -Namespace SeedRun -Name FinalPath -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFileW(string name, uint access, uint share,
    System.IntPtr security, uint disposition, uint flags, System.IntPtr template);
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern uint GetFinalPathNameByHandleW(Microsoft.Win32.SafeHandles.SafeFileHandle handle,
    System.Text.StringBuilder path, uint size, uint flags);
'@

function Get-FinalPath([string]$Path) {
    # FILE_READ_ATTRIBUTES, every sharing mode, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (what opens a directory)
    $handle = [SeedRun.FinalPath]::CreateFileW($Path, 0x80, 7, [IntPtr]::Zero, 3, 0x02000000, [IntPtr]::Zero)
    if ($handle.IsInvalid) { Stop-Script "$Path cannot be opened to compare it with the other mounts; nothing was started" }
    try {
        $buffer = New-Object System.Text.StringBuilder 32768
        $length = [SeedRun.FinalPath]::GetFinalPathNameByHandleW($handle, $buffer, 32768, 0)
        if ($length -eq 0 -or $length -ge 32768) { Stop-Script "the final path of $Path cannot be read; nothing was started" }
        return $buffer.ToString()
    } finally {
        $handle.Dispose()
    }
}

function Test-Within([string]$Inner, [string]$Outer) {
    # $Inner is $Outer or lies below it
    return ($Inner.TrimEnd('\') + '\').StartsWith($Outer.TrimEnd('\') + '\', [System.StringComparison]::OrdinalIgnoreCase)
}

$final = @{}
foreach ($mount in @(@("packs", $Packs), @("config", $Config), @("data", $Data))) {
    $final[$mount[0]] = Get-FinalPath (Resolve-Path -LiteralPath $mount[1]).ProviderPath
}
$overlap = $false
foreach ($mount in @(@("packs", $Packs), @("config", $Config))) {
    $label, $value = $mount
    if ((Test-Within $final["data"] $final[$label]) -or (Test-Within $final[$label] $final["data"])) {
        [Console]::Error.WriteLine("${Name}: the data directory $Data and the $label directory $value overlap: the writable mount may neither lie inside a read-only one nor hold one; nothing was started.")
        $overlap = $true
    }
}
if ($overlap) { exit 2 }

# The container runs as the image's own user unless -Uid/-Gid name another, and never as root: SEED_UID and SEED_GID
# inherited from the environment are dropped.
Remove-Item Env:SEED_UID, Env:SEED_GID -ErrorAction SilentlyContinue
foreach ($pair in @(@("Uid", $Uid, "SEED_UID"), @("Gid", $Gid, "SEED_GID"))) {
    $label, $value, $variable = $pair
    if (-not $PSBoundParameters.ContainsKey($label)) { continue }
    if ($value -notmatch '^[1-9][0-9]{0,9}$') {
        Stop-Script "-$label must be a number other than 0 (root), not '$value'; nothing was started"
    }
    Set-Item -LiteralPath "Env:$variable" -Value $value
}

# Data keeps the token: nobody but you, SYSTEM and Administrators may read or change it, what it holds, or the token.
$DataPath = (Resolve-Path -LiteralPath $Data).ProviderPath
$Me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$Grants = @("*${Me}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F")
$SecretsPath = Join-Path $DataPath "secrets"
$TokenPath = Join-Path $SecretsPath "token"
# What lets an account read or change a file or what a directory holds: read, write and append data (list, add a file,
# add a directory), delete a child, delete, change the access list or the owner, and the generic rights that include
# one of them (all, write, read).
$Reach = 0x1 -bor 0x2 -bor 0x4 -bor 0x40 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000 -bor [int]::MinValue

function Get-Others([string]$Path) {
    # Who else an Allow entry of $Path's access list lets read or change it ($Reach), $Path itself or what it will hold,
    # besides you, SYSTEM, Administrators and CREATOR OWNER (whoever creates a file there: you): one object per SID,
    # Explicit when one of its entries is $Path's own rather than inherited (as every entry is once inheritance is off).
    $mine = @($Me, "S-1-5-18", "S-1-5-32-544", "S-1-3-0")
    $found = [ordered]@{}
    $rules = (Get-Acl -LiteralPath $Path).GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { continue }
        $sid = $rule.IdentityReference.Value
        if ((([int]$rule.FileSystemRights) -band $Reach) -eq 0 -or ($mine -contains $sid)) { continue }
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

function Format-Command([string[]]$Arguments) {
    return "icacls " + (($Arguments | ForEach-Object { if ($_ -like "/*") { $_ } else { "`"$_`"" } }) -join " ")
}

function Get-Exposure {
    # Data, and the secrets directory and the token when they are there already, each with whoever else may read or
    # change it and the icacls arguments that make it yours alone: for Data /inheritance:r drops the inherited entries,
    # /remove:g its own entries for those accounts (when it has any), /grant:r gives you, SYSTEM and Administrators full
    # control; for the secrets directory or the token with entries of its own (every entry is its own once its
    # inheritance is off) /reset puts back what it inherits from Data, and one whose others are all inherited follows
    # the fix above it (no arguments).
    $exposed = @()
    foreach ($path in @($DataPath, $SecretsPath, $TokenPath)) {
        if ($path -ne $DataPath -and -not (Test-Path -LiteralPath $path)) { continue }
        try {
            $others = Get-Others $path
        } catch {
            Stop-Script "the access list of $path cannot be read ($($_.Exception.GetType().Name)); nothing was started"
        }
        if ($others.Count -eq 0) { continue }
        $arguments = @()
        if ($path -eq $DataPath) {
            $removals = @($others | Where-Object { $_.Explicit } | ForEach-Object { "*$($_.Sid)" })
            $arguments = @($path, "/inheritance:r")
            if ($removals.Count -gt 0) { $arguments += @("/remove:g") + $removals }
            $arguments += @("/grant:r") + $Grants
        } elseif (@($others | Where-Object { $_.Explicit }).Count -gt 0) {
            $arguments = @($path, "/reset")
        }
        $exposed += [pscustomobject]@{ Path = $path; Others = $others; Arguments = $arguments }
    }
    return ,$exposed
}

$exposed = Get-Exposure
if ($exposed.Count -gt 0) {
    $fixes = @($exposed | Where-Object { $_.Arguments.Count -gt 0 })
    if (-not $ProtectData) {
        foreach ($item in $exposed) {
            $who = ($item.Others | ForEach-Object { "$(Get-AccountName $_.Sid) ($($_.Sid))" }) -join ", "
            [Console]::Error.WriteLine("${Name}: $($item.Path) lets others read or change it ($who), and the token is kept there; nothing was started.")
        }
        $these = if ($fixes.Count -eq 1) { "this one command" } else { "these commands, in this order" }
        [Console]::Error.WriteLine("Make it yours alone (you, SYSTEM and Administrators) with $these, or run again with -ProtectData:")
        foreach ($item in $fixes) { [Console]::Error.WriteLine("  $(Format-Command $item.Arguments)") }
        exit 2
    }
    foreach ($item in $fixes) {
        $code = Invoke-Native icacls $item.Arguments -Quiet
        if ($code -ne 0) { Stop-Script "icacls could not change the access list of $($item.Path) (exit code $code); nothing was started" }
    }
    $left = Get-Exposure
    if ($left.Count -gt 0) { Stop-Script "$($left[0].Path) still lets others read or change it after icacls; nothing was started" }
    foreach ($item in $fixes) { Write-Output "${Name}: made $($item.Path) yours alone: $(Format-Command $item.Arguments)" }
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
