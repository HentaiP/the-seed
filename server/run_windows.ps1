# Start the Seed server in Docker Desktop on Windows, or stop it.
#
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Packs C:\packs -Config C:\seed\config -Data C:\seed\data
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -ProtectData   (first make Data yours alone)
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -Uid 1000 -Gid 1000   (the container's user)
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 -Down              (stop and remove the container)
#   powershell -ExecutionPolicy Bypass -File server\run_windows.ps1 ... -AfterRestore TIME | -AcceptPackChange
#   (or SEED_PACKS, SEED_CONFIG, SEED_DATA; the parameters win)
#
# -AfterRestore TIME (a manual rollback: when the backup put back began, RFC 3339) and -AcceptPackChange (the world pack
# changed since the world was saved) hand the server --after-restore and --accept-pack-change for this one start, through
# compose.options.yaml; once the container is healthy, so that what they ask is done, it is started again without them: a
# container left with one would carry it out once more at every restart. One that does not become healthy is left as it
# is for its log to be read; when that is put right, give the same command again.
#
# Packs is the world-pack root (read only at /packs), Config a directory that may hold server.json (read only at
# /config), Data the one writable directory (/data: the token, later the saves). Each is given as an absolute path on
# a drive (C:\...) without a .. component and without a control character (U+0000 to U+001F, or U+007F: none can be
# shown as it is, and a line break would not survive as one path), and all three must already exist: every missing or
# refused one is listed and nothing is started. Data may neither lie inside Packs or Config nor hold one of them
# (compared by what each directory and every directory above it is, its volume and file id, never
# by how it is spelled: links, junctions, 8.3 names and other mounts of one volume are that directory still): through
# the writable /data the container could change what it may only read. Data keeps the token, and on Docker Desktop a
# file the container writes there takes the directory's own access list, so Data must be yours alone, and so must
# Data\secrets and everything in it when they are there already (the token, play_key, the Discord secrets, the support
# persona): Windows lets an account open a file it may read below a directory it may not, and a file that was moved in
# keeps the access list it had. Before any access list is read or changed, Data
# itself, Data\secrets and what is in it must be what they say (a junction or another reparse point at any of them is
# refused: it could send the look, or the repair, anywhere), and all of them must be
# owned by you, SYSTEM or Administrators (an owner can let anyone in, whatever the list says). An allow entry that
# lets anyone but you, SYSTEM and Administrators read or change Data (Everyone, Users, Authenticated Users, ...; a
# write-only one counts) is refused with the icacls command that fixes it (by SID, so it works in any language:
# inherited entries off, explicit ones of those accounts removed, full control for you, SYSTEM and Administrators),
# and -ProtectData runs that command first (after every check above), for the data directory only and only while it is
# the directory that was looked at: its volume serial number and file id, read of the directory itself (a junction is
# never followed) before anything about it is looked at and found to be those compared with the other mounts, are
# required again right before and right after the icacls call, and its owner is looked at once more right before it. A
# secrets directory, or anything in it, that is exposed or owned by anyone else is never repaired: it is refused with the
# command that deletes it (Data\secrets, or that file alone when that is what is wrong; a new token, yours alone, is made
# on the next start; Data\secrets also holds play_key and, with the play API, the Discord secrets and the support
# persona, which then go too), -ProtectData included. The
# container runs as the image's own user (10001:10001, set explicitly), or as -Uid/-Gid when they are given (each 1
# to 2147483647 in ASCII digits without a leading zero: never 0, root, nor past the largest Docker takes; checked with
# the port, before anything is looked at): SEED_UID and SEED_GID inherited from the environment are not used, and
# every docker compose call names the bundle's compose.env as its env file, so a .env beside compose.yaml is never
# read. Each mount is handed to Docker Desktop as the final path of the directory that was checked, read from an open
# handle of it (links,
# junctions, 8.3 names and the trailing dots and spaces Windows drops all resolved), never as given, in its /c/...
# form; a final path that holds a control character, that is not on a drive, or that holds a name ending with a dot
# or a space (Windows and Docker Desktop read such a name differently), is refused. The image is built from this
# checkout when it is not there yet (SEED_IMAGE names it; the tag is the version: an update
# to another version is built, one that is there is not built again), the container is published on 127.0.0.1:SEED_PORT
# (default 8765; 1 to 65535 in ASCII digits
# without a leading zero, anything else is refused before anything is looked at); once it is healthy the token's
# fingerprint is printed with where to read the token itself, and otherwise where its log is, nothing of the token (it
# may have refused one others could read, which must never be used again). The fingerprint is printed only for a token
# file that holds the token alone, as the server takes it (32 to 256 of A-Z, a-z, 0-9, _ and -, nothing around it, not
# even a line end), so it is always the one the server's log shows; any other file is the script's failure, with
# nothing of it shown. The token is read once, through one handle of the token file itself, and the fingerprint is of
# those bytes: a token that is a junction, a link or a directory, or one reached through a junction or a link at the
# secrets directory, is the script's failure, and nothing it leads to is read. -Down runs docker compose down --remove-orphans: it needs none of the three directories, which
# may be gone.
#
# -Erasure (or SEED_ERASURE), when it is given, is the directory of the erasure log (play.erasure_log: the record of
# every deletion and character reset, which must lie outside Data and its backups, RFC-0004 §2.5), mounted writable at
# /erasure through compose.erasure.yaml, which the start then hands compose after compose.yaml; not given, nothing of
# it is looked at and the start is what it is without it. It is checked as Data is: an existing directory given as an
# absolute path on a drive without a .. component or a control character, listed with the other mounts when it is
# missing or refused, handed on as its final path. It may neither lie inside Data nor hold it (the same directory
# counts), nor overlap Packs or Config, compared by volume and file id as above. It must be a directory of its own (a
# junction or a link there is refused), owned by you, SYSTEM or Administrators, and nobody else may read or change it:
# one that lets anyone else in is refused with the icacls command that fixes it, and -ProtectData runs that command
# (after Data's), only while it is the directory that was looked at, with the same care as for Data. What is in it already
# is held to the same; a file there that others may use by an entry of its own is refused with its command, which
# -ProtectData does not run: whoever could write there could have a restore delete what players did.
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
    [string]$Erasure = $env:SEED_ERASURE,
    [string]$Uid,
    [string]$Gid,
    [switch]$ProtectData,
    [string]$AfterRestore,
    [switch]$AcceptPackChange,
    [switch]$Down
)
$ErrorActionPreference = "Stop"
$Name = "run_windows.ps1"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent $Here
$Image = if ($env:SEED_IMAGE) { $env:SEED_IMAGE } else { "the-seed/seed-server:0.2.0" }
$Compose = Join-Path $Here "compose.yaml"
$EnvFile = Join-Path $Here "compose.env"      # the only env file compose reads: never a .env beside compose.yaml

function ConvertTo-Literal([string]$Text) {
    # $Text as PowerShell reads it back: every path of a command that is printed for somebody to paste goes through here.
    # In single quotes nothing is expanded; in double quotes a file named $old would be read as no name at all, and the
    # command that deletes it would delete the directory it is in. PowerShell takes the typographic single quotes for ' too,
    # and each inside is written twice. A character the window cannot show as it is (Windows writes a near one instead, a
    # prime as a quote) or shows as nothing is given by its number.
    $encoding = [Console]::Error.Encoding
    $quoted = "'"
    $numbered = $false
    foreach ($character in $Text.ToCharArray()) {
        $one = [string]$character
        if ($one -cmatch '[\p{C}\p{Zl}\p{Zp}]' -or
                -not [string]::Equals($encoding.GetString($encoding.GetBytes($one)), $one, [System.StringComparison]::Ordinal)) {
            $quoted += "' + [char]0x{0:X4} + '" -f [int]$character
            $numbered = $true
        } elseif ($one -cmatch "['\u2018-\u201B]") {
            $quoted += $one + $one
        } else {
            $quoted += $one
        }
    }
    if ($numbered) { return "($quoted')" }
    return "$quoted'"
}

$Shown = ""                                   # the id of the container whose log is to be read, once there is one
function Get-LogsCommand {
    # The command that shows the server's log. By the container's id it needs nothing of this script's environment; compose
    # reads its whole file first, and refuses it in a window where the three mounts are not set.
    if ($Shown -cmatch '\A[0-9A-Za-z]+\z') { return "docker logs $Shown" }
    return "docker compose -f $(ConvertTo-Literal $Compose) --env-file $(ConvertTo-Literal $EnvFile) logs (no container of it was found; in another window set SEED_PACKS, SEED_CONFIG and SEED_DATA first, to any absolute path: compose only wants them set)"
}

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
    if ($PSBoundParameters.ContainsKey("AfterRestore") -or $AcceptPackChange) { Stop-Script "-AfterRestore and -AcceptPackChange are for starting; -Down only stops" }
    Assert-Docker
    # compose reads the whole file, and its three mounts are required variables; down mounts nothing, so any absolute
    # path satisfies them (the directories may be gone by now)
    $env:SEED_PACKS = "/nonexistent/seed-packs"
    $env:SEED_CONFIG = "/nonexistent/seed-config"
    $env:SEED_DATA = "/nonexistent/seed-data"
    $env:SEED_PORT = "8765"                   # it publishes nothing either: one the environment holds may be no port
    $env:SEED_IMAGE = $Image
    $code = Invoke-Native docker @("compose", "-f", $Compose, "--env-file", $EnvFile, "down", "--remove-orphans")
    if ($code -ne 0) { Stop-Script "docker compose down failed (exit code $code)" $code }
    Write-Output "seed-server: stopped and removed (docker compose down)"
    exit 0
}

# The server's options for this one start. The time is held to the characters of an RFC 3339 one (it becomes a word of a
# command); whether it is one, the server says.
$Once = @()
if ($PSBoundParameters.ContainsKey("AfterRestore")) {
    if ($AfterRestore -cnotmatch '\A[0-9TtZz:.+-]+\z') {
        Stop-Script "-AfterRestore needs the time the backup began (RFC 3339, as 2026-12-20T03:00:00Z); nothing was started"
    }
    $Once += "--after-restore $AfterRestore"
}
if ($AcceptPackChange) { $Once += "--accept-pack-change" }

# The port the server is published on, 127.0.0.1:PORT: 1 to 65535 in ASCII digits without a leading zero, 8765 when
# SEED_PORT is unset or empty. Anything else is refused before anything is looked at or changed: compose would refuse
# some only after the data directory was changed, and take others for another port (0 for any free one, 080 for 80).
$Port = if ($env:SEED_PORT) { $env:SEED_PORT } else { "8765" }
if ($Port -cnotmatch '\A[1-9][0-9]{0,4}\z' -or [int]$Port -gt 65535) {
    if ($Port -match '[\x00-\x1f\x7f]') {
        Stop-Script "SEED_PORT must be a port number from 1 to 65535 (ASCII digits, no leading zero); the value holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F) and is not shown; nothing was started"
    }
    Stop-Script "SEED_PORT must be a port number from 1 to 65535 (ASCII digits, no leading zero), not '$Port'; nothing was started"
}

# The container never runs as root: as -Uid/-Gid when they are given, otherwise as the image's own user, 10001:10001,
# said explicitly: SEED_UID and SEED_GID inherited from the environment are never used (and compose reads no .env).
# Each is 1 to 2147483647 in ASCII digits without a leading zero (0 is root, and Docker takes no larger one), checked
# here with the port, before anything is looked at or changed: Docker would refuse a larger one only once the data
# directory had been changed.
$ids = @{ "SEED_UID" = "10001"; "SEED_GID" = "10001" }
foreach ($pair in @(@("Uid", $Uid, "SEED_UID"), @("Gid", $Gid, "SEED_GID"))) {
    $label, $value, $variable = $pair
    if (-not $PSBoundParameters.ContainsKey($label)) { continue }
    if ($value -cnotmatch '\A[1-9][0-9]{0,9}\z' -or [long]$value -gt 2147483647) {   # \z: $ would let a final line feed through
        if ($value -match '[\x00-\x1f\x7f]') {
            Stop-Script "-$label must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root); the value holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F) and is not shown; nothing was started"
        }
        Stop-Script "-$label must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root), not '$value'; nothing was started"
    }
    $ids[$variable] = $value
}
$env:SEED_UID = $ids["SEED_UID"]
$env:SEED_GID = $ids["SEED_GID"]

$missing = @()
$refused = @()
$mounts = @(@("packs", $Packs, "SEED_PACKS"), @("config", $Config, "SEED_CONFIG"), @("data", $Data, "SEED_DATA"))
if ($Erasure) { $mounts += ,@("erasure", $Erasure, "SEED_ERASURE") }      # optional: only when it is given
foreach ($mount in $mounts) {
    $label, $value, $variable = $mount
    if (-not $value) {
        $missing += "  ${label}: not given (-$label or $variable)"
    } elseif ($value -match '[\x00-\x1f\x7f]') {        # before anything of the path is shown
        $refused += "  ${label}: the path holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F)"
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
    [Console]::Error.WriteLine("${Name}: these mount sources are refused (each must be an absolute path without .. or a control character); nothing was started:")
    foreach ($line in $refused) { [Console]::Error.WriteLine($line) }
}
if ($missing.Count -gt 0) {
    [Console]::Error.WriteLine("${Name}: these mount sources are missing; nothing was started:")
    foreach ($line in $missing) { [Console]::Error.WriteLine($line) }
}
if ($refused.Count -gt 0 -or $missing.Count -gt 0) { exit 2 }

# Data is the one writable mount: it may neither lie inside a read-only one nor hold one, or the container could change
# the packs or the configuration through /data. Each directory is compared by what it is, never by how it is spelled:
# the volume serial number and file id of the directory and of every directory above it on its final path (what an open
# handle of it is: links, junctions and 8.3 names resolved).
Add-Type -Namespace SeedRun -Name FinalPath -MemberDefinition @'
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFileW(string name, uint access, uint share,
    System.IntPtr security, uint disposition, uint flags, System.IntPtr template);
[DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern uint GetFinalPathNameByHandleW(Microsoft.Win32.SafeHandles.SafeFileHandle handle,
    System.Text.StringBuilder path, uint size, uint flags);
[StructLayout(LayoutKind.Sequential)]
public struct FileInformation {
    public uint Attributes, CreationLow, CreationHigh, AccessLow, AccessHigh, WriteLow, WriteHigh;
    public uint VolumeSerialNumber, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
}
[DllImport("kernel32.dll", SetLastError = true)]
public static extern bool GetFileInformationByHandle(Microsoft.Win32.SafeHandles.SafeFileHandle handle,
    out FileInformation information);
'@

function Open-Directory([string]$Path, [switch]$Itself) {
    # FILE_READ_ATTRIBUTES, every sharing mode, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS (what opens a directory); with
    # -Itself also FILE_FLAG_OPEN_REPARSE_POINT: what $Path names itself, never what a junction or a link there leads to
    $flags = 0x02000000
    if ($Itself) { $flags = $flags -bor 0x00200000 }
    return [SeedRun.FinalPath]::CreateFileW($Path, 0x80, 7, [IntPtr]::Zero, 3, $flags, [IntPtr]::Zero)
}

function Get-FinalPath([string]$Path) {
    $handle = Open-Directory $Path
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

function Get-Identity([string]$Path, [switch]$Follow) {
    # The volume serial number and file id of what $Path names itself (a junction or a link there is not followed: its
    # own identity is not the directory's), or with -Follow of the directory it leads to; $null when it cannot be read.
    $handle = Open-Directory $Path -Itself:(-not $Follow)
    if ($handle.IsInvalid) { return $null }
    try {
        $information = New-Object SeedRun.FinalPath+FileInformation
        if (-not [SeedRun.FinalPath]::GetFileInformationByHandle($handle, [ref]$information)) { return $null }
        return ("{0:x8}:{1:x8}{2:x8}" -f $information.VolumeSerialNumber, $information.IndexHigh, $information.IndexLow)
    } finally {
        $handle.Dispose()
    }
}

function Get-Chain([string]$Path) {
    # The identity of the directory $Path names and of every directory above it on its final path, itself first.
    $current = (Get-FinalPath $Path).TrimEnd('\')
    $chain = @()
    while ($true) {
        $root = $current -match '^\\\\\?\\[A-Za-z]:$' -or $current -match '^\\\\\?\\UNC\\[^\\]+\\[^\\]+$'
        $id = Get-Identity $(if ($root) { $current + '\' } else { $current }) -Follow      # a mounted volume: its root
        if (-not $id) { Stop-Script "what $Path is (its file id, or that of a directory above it) cannot be read, so it cannot be compared with the other mounts; nothing was started" }
        $chain += $id
        $cut = $current.LastIndexOf('\')
        if ($root -or $cut -lt 0) { return ,$chain }
        $current = $current.Substring(0, $cut)
    }
}

function Resolve-Mount([string]$Path) {
    # The final path of the directory $Path names, as a drive path (C:\...), read from an open handle of it: links,
    # junctions and 8.3 names resolved, and the trailing dots and spaces Windows drops dropped. That path is what is
    # checked below and what is mounted, never $Path as given: Docker Desktop reads a name as it is written, so a
    # trailing dot or space Windows drops would name another directory there. A final path that holds a control
    # character (U+0000 to U+001F, or U+007F), that is not on a drive, or that holds a name ending with a dot or a space
    # (which Windows and Docker Desktop read differently), is refused.
    $final = Get-FinalPath $Path
    if ($final -match '[\x00-\x1f\x7f]') {
        Stop-Script "the final path of $Path holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F), which no mount path may hold; nothing was started"
    }
    if ($final -notmatch '\A\\\\\?\\([A-Za-z]:\\.*)\z') {
        Stop-Script "$Path is not on a drive (its final path is $final): Docker Desktop shares C:\... paths; nothing was started"
    }
    $drive = $Matches[1]
    if (@($drive.Substring(3).Split('\') | Where-Object { $_ -match '[. ]\z' }).Count -gt 0) {
        Stop-Script "the final path of $Path, $drive, holds a name that ends with a dot or a space, which Windows and Docker Desktop read differently; nothing was started"
    }
    return $drive
}

# Each mount as the final path of what it names (`Resolve-Mount`), and the identity chain of that path.
$finals = @{}
$chains = @{}
foreach ($mount in $mounts) {
    $finals[$mount[0]] = Resolve-Mount (Resolve-Path -LiteralPath $mount[1]).ProviderPath
    $chains[$mount[0]] = Get-Chain $finals[$mount[0]]
}
$overlap = $false
foreach ($mount in @(@("packs", $Packs), @("config", $Config))) {
    $label, $value = $mount
    if (($chains["data"] -contains $chains[$label][0]) -or ($chains[$label] -contains $chains["data"][0])) {
        [Console]::Error.WriteLine("${Name}: the data directory $Data and the $label directory $value overlap: the writable mount may neither lie inside a read-only one nor hold one; nothing was started.")
        $overlap = $true
    }
}
# The erasure log's directory is writable too, and it must lie outside Data and its backups (RFC-0004 §2.5): it may
# neither lie inside Data nor hold it, nor lie inside a read-only mount or hold one, compared the same way.
if ($Erasure) {
    if (($chains["erasure"] -contains $chains["data"][0]) -or ($chains["data"] -contains $chains["erasure"][0])) {
        [Console]::Error.WriteLine("${Name}: the erasure-log directory $Erasure and the data directory $Data overlap: the erasure log must lie outside the data directory and its backups, so neither may hold the other; nothing was started.")
        $overlap = $true
    }
    foreach ($mount in @(@("packs", $Packs), @("config", $Config))) {
        $label, $value = $mount
        if (($chains["erasure"] -contains $chains[$label][0]) -or ($chains[$label] -contains $chains["erasure"][0])) {
            [Console]::Error.WriteLine("${Name}: the erasure-log directory $Erasure and the $label directory $value overlap: a writable mount may neither lie inside a read-only one nor hold one; nothing was started.")
            $overlap = $true
        }
    }
}
if ($overlap) { exit 2 }

# Data keeps the token: nobody but you, SYSTEM and Administrators may read or change it, what it holds, or the token.
# Everything below is about the data directory's final path, the one that is mounted; the path as given is looked at
# once more only to refuse a data directory that is itself a junction or a link.
$DataGiven = (Resolve-Path -LiteralPath $Data).ProviderPath
$DataPath = $finals["data"]
$Me = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$Grants = @("*${Me}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F")
$SecretsPath = Join-Path $DataPath "secrets"
$TokenPath = Join-Path $SecretsPath "token"
$Trusted = @($Me, "S-1-5-18", "S-1-5-32-544")       # you, SYSTEM, Administrators

function Get-Attributes([string]$Path) {
    # The attributes of what $Path names itself (a junction or a link at the end is not followed), $null when nothing
    # is there.
    try {
        return [System.IO.File]::GetAttributes($Path)
    } catch [System.IO.FileNotFoundException], [System.IO.DirectoryNotFoundException] {
        return $null
    } catch {
        Stop-Script "$Path cannot be looked at ($($_.Exception.GetType().Name)); nothing was started"
    }
}

function Get-Held([string]$Directory) {
    # The path of everything $Directory holds, hidden or not, and of what that holds; nothing when it is not there. A
    # junction or a link is one of them, and never gone into. Windows lets an account open a file it may read below a
    # directory it may not (it holds the right to pass by: SeChangeNotifyPrivilege), and a file that was moved in from
    # elsewhere on the drive keeps the access list it had there: a directory that is yours alone says nothing of them.
    $found = @()
    $ahead = New-Object System.Collections.Queue
    if ($null -ne (Get-Attributes $Directory)) { $ahead.Enqueue($Directory) }
    while ($ahead.Count -gt 0) {
        $at = [string]$ahead.Dequeue()
        try {
            $entries = [System.IO.Directory]::GetFileSystemEntries($at)
        } catch {
            Stop-Script "what $at holds cannot be listed ($($_.Exception.GetType().Name)), so who may read it is not known; nothing was started"
        }
        foreach ($entry in $entries) {
            $attributes = Get-Attributes $entry
            if ($null -eq $attributes) {           # gone since, or a name Windows does not find again (one that ends with a dot)
                Stop-Script "$entry cannot be looked at: it changed meanwhile, or its name is one Windows cannot open; nothing was started"
            }
            $found += $entry
            if (($attributes -band [System.IO.FileAttributes]::Directory) -and -not ($attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                $ahead.Enqueue($entry)
            }
        }
    }
    return ,$found
}

function Test-ReparsePoint([string]$Path) {
    $attributes = Get-Attributes $Path
    return $null -ne $attributes -and [bool]($attributes -band [System.IO.FileAttributes]::ReparsePoint)
}

function Get-SecretPaths {
    # The secrets directory and everything in it (the token, play_key, the Discord secrets, the support persona, whatever
    # else was put there), when it is there.
    if ($null -eq (Get-Attributes $SecretsPath)) { return ,@() }
    return ,(@($SecretsPath) + (Get-Held $SecretsPath))
}

function Get-LinkRemovalOf([string]$Path, $Attributes) {
    # The command that takes away a junction or a link and nothing of what it leads to: a directory that is none and holds
    # anything is refused by it. (Never through cmd, which reads a path once more by rules of its own: & and % in it.)
    $kind = if ($null -eq $Attributes -or ($Attributes -band [System.IO.FileAttributes]::Directory)) { "Directory" } else { "File" }
    return "[System.IO.$kind]::Delete($(ConvertTo-Literal $Path))"
}

function Assert-NoReparsePoint {
    # On the way from Data to the token, the data directory itself, the secrets directory and everything in it must be what
    # they say: a junction or a link (any reparse point) at any of them could send the look at an access list, or its
    # repair, anywhere. Nothing it leads to is looked at or changed.
    $paths = @($DataGiven, $DataPath, $SecretsPath)
    if (-not (Test-ReparsePoint $DataPath) -and -not (Test-ReparsePoint $SecretsPath)) { $paths += Get-Held $SecretsPath }
    foreach ($path in $paths) {
        $attributes = Get-Attributes $path
        if ($null -ne $attributes -and ($attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            if ($path -eq $DataGiven -or $path -eq $DataPath) {
                Stop-Script "$path is a junction or a link (a reparse point): what it leads to is neither looked at nor changed. Give the data directory as a directory of its own; nothing was started"
            }
            Stop-Script "$path is a junction or a link (a reparse point): what it leads to is neither looked at nor changed. Take away the link itself (in PowerShell: $(Get-LinkRemovalOf $path $attributes)), which leaves what it leads to as it is (the server makes what it needs there); nothing was started"
        }
    }
}
# What lets an account read or change a file or what a directory holds: read, write and append data (list, add a file,
# add a directory), delete a child, delete, change the access list or the owner, and the generic rights that include
# one of them (all, write, read).
$Reach = 0x1 -bor 0x2 -bor 0x4 -bor 0x40 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000 -bor 0x40000000 -bor [int]::MinValue

$AllowNotice = 'The launcher checks Allow entries even if a Deny entry blocks access. Remove the Allow entry for other accounts, not the Deny entry.'

function Get-Others([string]$Path) {
    # Who else an Allow entry of $Path's access list lets read or change it ($Reach), $Path itself or what it will hold,
    # besides you, SYSTEM, Administrators, CREATOR OWNER and OWNER RIGHTS (owners checked first): one object per SID,
    # Explicit when one of its entries is $Path's own rather than inherited (as every entry is once inheritance is off).
    $mine = $Trusted + @("S-1-3-0", "S-1-3-4")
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
    # (for PowerShell: `ConvertTo-Literal`)
    return "icacls " + (($Arguments | ForEach-Object { if ($_ -like "/*") { $_ } else { ConvertTo-Literal $_ } }) -join " ")
}

function Get-Exposure {
    # Data, and the secrets directory and everything in it when it is there already, each with whoever else may read or
    # change it. Data with any has the icacls arguments that make it yours alone: /inheritance:r drops the inherited
    # entries, /remove:g its own entries for those accounts (when it has any), /grant:r gives you, SYSTEM and
    # Administrators full control. A secrets directory, or anything in it, that is exposed is only reported (no arguments):
    # it is never repaired, only the command that deletes it is given.
    $exposed = @()
    foreach ($path in @($DataPath) + (Get-SecretPaths)) {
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
        }
        $exposed += [pscustomobject]@{ Path = $path; Others = $others; Arguments = $arguments }
    }
    return ,$exposed
}

function Get-FileAdvice([string]$Path) {
    # What to do about something in the secrets directory other than the token.
    return "Delete $Path with this command, and put what it held back as a new file (copied, never moved: what is moved keeps its access list). play_key is made anew by the next start, without revoking existing sessions; a Discord client secret or bot token that others could read is to be rotated at Discord first:"
}

function Get-RemovalOf([string]$Path) {
    $below = if ((Get-Attributes $Path) -band [System.IO.FileAttributes]::Directory) { " -Recurse" } else { "" }
    return "Remove-Item -LiteralPath $(ConvertTo-Literal $Path)$below -Force"
}

function Assert-Owners {
    # Data, the secrets directory and everything in it are owned by you, SYSTEM or Administrators: an owner can let anyone
    # in, whatever the access list says.
    foreach ($path in @($DataPath) + (Get-SecretPaths)) {
        try {
            $owner = (Get-Acl -LiteralPath $path).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
        } catch {
            Stop-Script "the owner of $path cannot be read ($($_.Exception.GetType().Name)); nothing was started"
        }
        if ($Trusted -notcontains $owner) {
            $account = Get-AccountName $owner
            if ($path -eq $DataPath) {
                Stop-Script "$path is owned by $account ($owner), who can let anyone in whatever its access list says: make it yours (in PowerShell: takeown /F $(ConvertTo-Literal $path)) and run again; nothing was started"
            }
            if ($path -eq $TokenPath) {
                Stop-Script "$path is owned by $account ($owner), who may have read or replaced the token: delete the token file (Remove-Item -LiteralPath $(ConvertTo-Literal $TokenPath) -Force); a new token, yours alone, is made on the next start, and the rest of the secrets directory (play_key, the Discord secrets, the support persona) is not exposed and stays; nothing was started"
            }
            if ($path -ne $SecretsPath) {
                Stop-Script "$path is owned by $account ($owner), who may have read or replaced what it holds. $(Get-FileAdvice $path)`n  $(Get-RemovalOf $path)`nnothing was started"
            }
            Stop-Script "$path is owned by $account ($owner), who may have read or replaced the token: delete the secrets directory (Remove-Item -LiteralPath $(ConvertTo-Literal $SecretsPath) -Recurse -Force); the next start makes a new token and a new play_key. It also holds the Discord secrets (discord_client_secret, discord_bot_token) and the support persona: put those back (or give the Discord secrets in the environment) before starting with the play API, and rotate the Discord client secret and bot token at Discord if others could read them; nothing was started"
        }
    }
}

# What Data is, read before anything about it is looked at (its volume serial number and file id, of the directory
# itself): everything below is about this directory, the one compared with the other mounts, and -ProtectData repairs
# it only while its name still leads to it.
$Inspected = Get-Identity $DataPath
Assert-NoReparsePoint
if (-not $Inspected -or $Inspected -ne $chains["data"][0]) {
    Stop-Script "$DataPath changed after it was compared with the other mounts (it was $($chains["data"][0]), it is now $Inspected); nothing was started"
}
Assert-Owners
$exposed = Get-Exposure
# A secrets directory that lets others in, or anything in it that does, is never repaired: fixing its list now would not
# make what it holds secret again, -ProtectData included. Every one is named, with the command that deletes it; a new
# token, yours alone, is made on the next start.
$known = @($exposed | Where-Object { $_.Path -ne $DataPath })
if ($known.Count -gt 0) {
    $tokenThere = $null -ne (Get-Attributes $TokenPath)
    foreach ($item in $known) {
        $who = ($item.Others | ForEach-Object { "$(Get-AccountName $_.Sid) ($($_.Sid))" }) -join ", "
        if ($item.Path -ne $SecretsPath -and $item.Path -ne $TokenPath) {
            [Console]::Error.WriteLine("${Name}: An Allow entry on $($item.Path) lets others read or change it ($who), so what it holds may be known to them already; nothing was started. $AllowNotice")
        } elseif ($tokenThere) {
            [Console]::Error.WriteLine("${Name}: An Allow entry on $($item.Path) lets others read or change it ($who), so the token in $TokenPath may be known to them already; nothing was started. $AllowNotice")
        } else {
            [Console]::Error.WriteLine("${Name}: An Allow entry on $($item.Path) lets others read or change it ($who), and the token would be made there; nothing was started. $AllowNotice")
        }
    }
    [Console]::Error.WriteLine("A secrets directory, or anything in it, that lets others in is never repaired or used again, -ProtectData included.")
    if (@($known | Where-Object { $_.Path -eq $SecretsPath }).Count -gt 0) {
        [Console]::Error.WriteLine("Delete the secrets directory with this command; the next start makes a new token and a new play_key. It also holds the Discord secrets (discord_client_secret, discord_bot_token) and the support persona: put those back (or give the Discord secrets in the environment) before starting with the play API, and rotate the Discord client secret and bot token at Discord if others could read them:")
        [Console]::Error.WriteLine("  Remove-Item -LiteralPath $(ConvertTo-Literal $SecretsPath) -Recurse -Force")
    } elseif (@($known | Where-Object { $_.Path -ne $TokenPath }).Count -gt 0) {
        foreach ($item in $known) {
            if ($item.Path -eq $TokenPath) {
                [Console]::Error.WriteLine("Delete the token file with this command; a new token, yours alone, is made on the next start:")
            } else {
                [Console]::Error.WriteLine((Get-FileAdvice $item.Path))
            }
            [Console]::Error.WriteLine("  $(Get-RemovalOf $item.Path)")
        }
    } else {
        [Console]::Error.WriteLine("Delete the token file with this command; a new token, yours alone, is made on the next start, and the rest of the secrets directory (play_key, the Discord secrets, the support persona) is not exposed and stays:")
        [Console]::Error.WriteLine("  Remove-Item -LiteralPath $(ConvertTo-Literal $TokenPath) -Force")
    }
    exit 2
}

# The erasure log's directory, when it is given, is held to what Data is, and looked at before anything is changed: a
# directory of its own (a junction or a link there, or at the path as given, is refused: it could send the look, or the
# repair, anywhere), still the one compared with the other mounts, owned by you, SYSTEM or Administrators, and nobody
# else may read or change it (refused with the icacls command that fixes it, which -ProtectData runs after Data's). What
# it holds already, the log and the number beside it, is held to the same (`Get-Held` says why).
function Assert-ErasureItself {
    $paths = @($ErasureGiven, $ErasurePath)
    if (-not (Test-ReparsePoint $ErasurePath)) { $paths += Get-Held $ErasurePath }
    foreach ($path in $paths) {
        if (-not (Test-ReparsePoint $path)) { continue }
        if ($path -ne $ErasureGiven -and $path -ne $ErasurePath) {
            Stop-Script "$path is a junction or a link (a reparse point): what it leads to is neither looked at nor changed. The erasure log and what is beside it are files of their own: take the link away; nothing was started"
        }
        Stop-Script "$path is a junction or a link (a reparse point): what it leads to is neither looked at nor changed. Give the erasure log's directory as a directory of its own; nothing was started"
    }
}

function Assert-ErasureAncestors {
    # Deleting the child or replacing a parent changes what gets mounted. Creating a sibling does not.
    $replace = 0x40 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x10000000
    $owners = $Trusted + @("S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")  # TrustedInstaller
    $parent = [System.IO.Directory]::GetParent($ErasurePath)
    while ($null -ne $parent) {
        $path = $parent.FullName
        $acl = Get-Acl -LiteralPath $path -ErrorAction Stop
        if ($owners -notcontains $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value) {
            Stop-Script "$path has an untrusted owner above the erasure log; nothing was started"
        }
        foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
            if ($rule.AccessControlType -ne "Allow" -or ($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
            if (([int]$rule.FileSystemRights -band $replace) -and ($owners -notcontains $rule.IdentityReference.Value) -and $rule.IdentityReference.Value -ne "S-1-3-4") {
                Stop-Script "An Allow entry on $path lets others replace a directory above the erasure log; nothing was started. $AllowNotice"
            }
        }
        $parent = $parent.Parent
    }
}

function Assert-ErasureOwner {
    foreach ($path in @($ErasurePath) + (Get-Held $ErasurePath)) {
        try {
            $owner = (Get-Acl -LiteralPath $path).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
        } catch {
            Stop-Script "the owner of $path cannot be read ($($_.Exception.GetType().Name)); nothing was started"
        }
        if ($Trusted -notcontains $owner) {
            Stop-Script "$path is owned by $(Get-AccountName $owner) ($owner), who can let anyone in whatever its access list says: make it yours (in PowerShell: takeown /F $(ConvertTo-Literal $path)) and run again; nothing was started"
        }
    }
}

function Get-ErasureExposure([string]$Path) {
    # $null when nobody else may read or change $Path, the erasure log's directory or something in it; otherwise who may,
    # and the icacls arguments that make it yours alone (as Data's; a file has nothing to hand an entry on to).
    try {
        $others = Get-Others $Path
    } catch {
        Stop-Script "the access list of $Path cannot be read ($($_.Exception.GetType().Name)); nothing was started"
    }
    if ($others.Count -eq 0) { return $null }
    $removals = @($others | Where-Object { $_.Explicit } | ForEach-Object { "*$($_.Sid)" })
    $arguments = @($Path, "/inheritance:r")
    if ($removals.Count -gt 0) { $arguments += @("/remove:g") + $removals }
    $directory = [bool]((Get-Attributes $Path) -band [System.IO.FileAttributes]::Directory)
    $arguments += @("/grant:r") + @($Grants | ForEach-Object { if ($directory) { $_ } else { $_.Replace(":(OI)(CI)F", ":F") } })
    return [pscustomobject]@{ Path = $Path; Others = $others; Arguments = $arguments }
}

function Assert-ErasureHeld([switch]$OwnEntries) {
    # Nothing in the erasure log's directory lets others read or change it; with -OwnEntries only what does by an entry of its
    # own is refused: what it inherited goes with the repair of the directory, which is still to come. It is not repaired,
    # -ProtectData included: whoever wrote there could have a restore delete what players did, so it is to be looked at first.
    $open = @()
    foreach ($path in (Get-Held $ErasurePath)) {
        $item = Get-ErasureExposure $path
        if ($null -eq $item) { continue }
        if ($OwnEntries -and @($item.Others | Where-Object { $_.Explicit }).Count -eq 0) { continue }
        $open += $item
    }
    if ($open.Count -eq 0) { return }
    foreach ($item in $open) {
        $who = ($item.Others | ForEach-Object { "$(Get-AccountName $_.Sid) ($($_.Sid))" }) -join ", "
        [Console]::Error.WriteLine("${Name}: An Allow entry on $($item.Path) lets others read or change it ($who), whatever the directory's own access list says; nothing was started. $AllowNotice")
    }
    [Console]::Error.WriteLine("Whoever can write there can have a restore delete what players did: see that nobody else did, then make each yours alone (you, SYSTEM and Administrators) with its command in PowerShell (-ProtectData does not):")
    foreach ($item in $open) { [Console]::Error.WriteLine("  $(Format-Command $item.Arguments)") }
    exit 2
}

$erasureExposed = $null
if ($Erasure) {
    $ErasureGiven = (Resolve-Path -LiteralPath $Erasure).ProviderPath
    $ErasurePath = $finals["erasure"]
    $ErasureInspected = Get-Identity $ErasurePath
    Assert-ErasureItself
    if (-not $ErasureInspected -or $ErasureInspected -ne $chains["erasure"][0]) {
        Stop-Script "$ErasurePath changed after it was compared with the other mounts (it was $($chains["erasure"][0]), it is now $ErasureInspected); nothing was started"
    }
    Assert-ErasureAncestors
    Assert-ErasureOwner
    $erasureExposed = Get-ErasureExposure $ErasurePath
    if ($null -ne $erasureExposed -and -not $ProtectData) {
        $who = ($erasureExposed.Others | ForEach-Object { "$(Get-AccountName $_.Sid) ($($_.Sid))" }) -join ", "
        [Console]::Error.WriteLine("${Name}: An Allow entry on $ErasurePath lets others read or change it ($who), and the erasure log is kept there; nothing was started. $AllowNotice")
        [Console]::Error.WriteLine("Make it yours alone (you, SYSTEM and Administrators) with this one command in PowerShell, or run again with -ProtectData:")
        [Console]::Error.WriteLine("  $(Format-Command $erasureExposed.Arguments)")
        exit 2
    }
    Assert-ErasureHeld -OwnEntries:($null -ne $erasureExposed)
}
if ($exposed.Count -gt 0) {               # only the data directory can be here now
    $exposedData = @($exposed | Where-Object { $_.Path -eq $DataPath })[0]
    $who = ($exposedData.Others | ForEach-Object { "$(Get-AccountName $_.Sid) ($($_.Sid))" }) -join ", "
    if (-not $ProtectData) {
        [Console]::Error.WriteLine("${Name}: An Allow entry on $($exposedData.Path) lets others read or change it ($who), and the token is kept there; nothing was started. $AllowNotice")
        [Console]::Error.WriteLine("Make it yours alone (you, SYSTEM and Administrators) with this one command in PowerShell, or run again with -ProtectData:")
        [Console]::Error.WriteLine("  $(Format-Command $exposedData.Arguments)")
        exit 2
    }
    # -ProtectData changes the data directory only, and only while it is the directory that was looked at (volume
    # serial number and file id, read before anything else, a junction never followed) right before and right after the
    # icacls call, its owner looked at once more right before it: a directory or a junction put in its place meanwhile,
    # or an owner given away, is refused and reported.
    Assert-NoReparsePoint
    $before = Get-Identity $DataPath
    if ($before -ne $Inspected) {
        Stop-Script "$DataPath changed after it was looked at (it was $Inspected, it is now $before): the repair would be given to another directory; nothing was started"
    }
    Assert-Owners
    $code = Invoke-Native icacls $exposedData.Arguments -Quiet
    if ($code -ne 0) { Stop-Script "icacls could not change the access list of $DataPath (exit code $code); nothing was started" }
    $after = Get-Identity $DataPath
    if ($after -ne $Inspected) {
        Stop-Script "$DataPath changed while its access list was being repaired (it was $Inspected, it is now $after): the repair may have been given to another directory; nothing was started"
    }
    $left = Get-Exposure
    if ($left.Count -gt 0) { Stop-Script "$($left[0].Path) still lets others read or change it after icacls; nothing was started" }
    Write-Output "${Name}: made $DataPath yours alone: $(Format-Command $exposedData.Arguments)"
}
if ($null -ne $erasureExposed) {          # -ProtectData: the erasure log's directory, with the same care as Data
    Assert-ErasureItself
    $before = Get-Identity $ErasurePath
    if ($before -ne $ErasureInspected) {
        Stop-Script "$ErasurePath changed after it was looked at (it was $ErasureInspected, it is now $before): the repair would be given to another directory; nothing was started"
    }
    Assert-ErasureOwner
    $code = Invoke-Native icacls $erasureExposed.Arguments -Quiet
    if ($code -ne 0) { Stop-Script "icacls could not change the access list of $ErasurePath (exit code $code); nothing was started" }
    $after = Get-Identity $ErasurePath
    if ($after -ne $ErasureInspected) {
        Stop-Script "$ErasurePath changed while its access list was being repaired (it was $ErasureInspected, it is now $after): the repair may have been given to another directory; nothing was started"
    }
    if ($null -ne (Get-ErasureExposure $ErasurePath)) { Stop-Script "$ErasurePath still lets others read or change it after icacls; nothing was started" }
    Assert-ErasureHeld
    Write-Output "${Name}: made $ErasurePath yours alone: $(Format-Command $erasureExposed.Arguments)"
}
Assert-Docker

function ConvertTo-DockerPath([string]$Path) {
    # C:\Users\me\packs -> /c/Users/me/packs: the form Docker Desktop shares a Windows drive under, of a final path
    if ($Path -notmatch '^([A-Za-z]):\\?(.*)$') { Stop-Script "$Path is not on a drive letter; Docker Desktop shares C:\... paths" }
    return "/" + $Matches[1].ToLower() + "/" + ($Matches[2] -replace '\\', '/')
}

$env:SEED_PACKS = ConvertTo-DockerPath $finals["packs"]
$env:SEED_CONFIG = ConvertTo-DockerPath $finals["config"]
$env:SEED_DATA = ConvertTo-DockerPath $finals["data"]
$env:SEED_PORT = $Port
$env:SEED_IMAGE = $Image
# The compose files: compose.yaml, and compose.erasure.yaml after it only when the erasure log's directory is given (it
# adds the /erasure mount); without it the start is what it is without the erasure log's mount.
$ComposeFiles = @("-f", $Compose)
if ($Erasure) {
    $env:SEED_ERASURE = ConvertTo-DockerPath $finals["erasure"]
    $ComposeFiles += @("-f", (Join-Path $Here "compose.erasure.yaml"))
}

if ((Invoke-Native docker @("image", "inspect", $Image) -Quiet) -ne 0) {
    $code = Invoke-Native docker @("build", "-f", (Join-Path $Here "Dockerfile"), "-t", $Image, $Repo)
    if ($code -ne 0) { Stop-Script "docker build failed (exit code $code)" $code }
}
$starts = @(, $ComposeFiles)
if ($Once.Count -gt 0) {
    $env:SEED_SERVER_OPTIONS = $Once -join " "
    $starts = @(($ComposeFiles + @("-f", (Join-Path $Here "compose.options.yaml"))), $ComposeFiles)
}
for ($start = 0; $start -lt $starts.Count; $start++) {
    $files = $starts[$start]
    try {
        # its owner and access list were looked at above: the server need not. The path is where compose.erasure.yaml mounts
        # it: of no other directory was anything looked at. Said to this one start alone, for the
        # environment is that of the window the script was called in, and a start by hand after it was not looked at
        if ($Erasure) {
            Assert-ErasureAncestors
            Assert-ErasureItself
            if ((Get-Identity $ErasurePath) -ne $ErasureInspected) { Stop-Script "the erasure directory changed; nothing was started" }
            Assert-ErasureOwner
            if ($null -ne (Get-ErasureExposure $ErasurePath)) { Stop-Script "$ErasurePath is no longer private; nothing was started" }
            Assert-ErasureHeld
            $env:SEED_ERASURE_CHECKED = "/erasure"
        }
        $code = Invoke-Native docker (@("compose") + $files + @("--env-file", $EnvFile, "up", "-d"))
    } finally { $env:SEED_ERASURE_CHECKED = $null }
    if ($code -ne 0) { Stop-Script "docker compose up failed (exit code $code)" $code }
    $found = Get-NativeOutput docker (@("compose") + $files + @("--env-file", $EnvFile, "ps", "-q", "seed-server"))
    $container = $found.Lines | Select-Object -First 1
    $Shown = [string]$container
    if (-not $Shown) {                       # a server that refused to start has ended, and why is in its log all the same
        $Shown = [string]((Get-NativeOutput docker (@("compose") + $files + @("--env-file", $EnvFile, "ps", "-a", "-q", "seed-server"))).Lines | Select-Object -First 1)
    }
    if ($found.Code -ne 0 -or -not $container) { Stop-Script "no seed-server container is running after docker compose up (exit code $($found.Code)); see its log: $(Get-LogsCommand)" 1 }
    $status = "starting"
    for ($try = 0; $try -lt 90; $try++) {
        $health = Get-NativeOutput docker @("inspect", "--format", "{{.State.Health.Status}}", "$container")
        $status = if ($health.Code -eq 0 -and $health.Lines.Count -gt 0) { ([string]$health.Lines[0]).Trim() } else { "gone" }
        if ($status -in @("healthy", "unhealthy", "gone")) { break }
        Start-Sleep -Seconds 1
    }
    if ($start + 1 -lt $starts.Count) {
        if ($status -ne "healthy") {
            [Console]::Error.WriteLine("seed-server: $status, started with $env:SEED_SERVER_OPTIONS")
            [Console]::Error.WriteLine("the server did not become healthy, so it was not started without the option; see its log: $(Get-LogsCommand); then give the same command again")
            exit 1
        }
        Write-Output "seed-server: healthy, what $env:SEED_SERVER_OPTIONS asks is done; starting it again without"
        Write-Output "seed-server: should this be interrupted now, the container left still has $($env:SEED_SERVER_OPTIONS): never restart that one by hand (it would do it once more), run this command again without the option"
    }
}
function Stop-Token([string]$Why, [switch]$Elsewhere) {
    # A command that names the token through a junction or a link at the secrets directory would delete somebody else's
    # file: then only the link itself is to go, by a command that takes away nothing else (`Get-LinkRemovalOf`).
    $attributes = Get-Attributes $SecretsPath
    if ($Elsewhere -or $null -eq $attributes -or ($attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
        Stop-Script "$TokenPath $Why, so nothing of it is read or shown: $SecretsPath is not the directory that was looked at before the start. Delete nothing in it. Stop the server (-Down), and when it is a junction or a link take away that alone (in PowerShell: $(Get-LinkRemovalOf $SecretsPath $attributes): what it leads to stays), then start again: the server makes a new token. Put the Discord secrets and the support persona back before starting with the play API, and rotate the Discord client secret and bot token at Discord if others could read them" 1
    }
    Stop-Script "$TokenPath $Why, so nothing of it is read or shown: stop the server (-Down), remove the token file (Remove-Item -LiteralPath $(ConvertTo-Literal $TokenPath) -Force) and start it again; a new token, yours alone, is made on the next start, and the rest of the secrets directory (play_key, the Discord secrets, the support persona) is not exposed and stays" 1
}

function Read-Token {
    # The first 257 bytes of the token, read once through one handle of the token file itself; $null when it is not
    # there. Once the server is up the container may have put anything in place of the secrets directory or of the
    # token (it writes there), and a junction or a link may lead anywhere on this host. So the handle is opened without
    # following a reparse point at the token (FILE_FLAG_OPEN_REPARSE_POINT; FILE_FLAG_BACKUP_SEMANTICS, so that a
    # directory opens as what it is), it is read only when it is a file that is no reparse point, and only when its
    # final path is the token's own: one that went through a junction or a link at the secrets directory is not.
    # FILE_GENERIC_READ, every sharing mode, OPEN_EXISTING.
    $handle = [SeedRun.FinalPath]::CreateFileW($TokenPath, 0x120089, 7, [IntPtr]::Zero, 3, 0x02200000, [IntPtr]::Zero)
    if ($handle.IsInvalid) {
        $code = [System.Runtime.InteropServices.Marshal]::GetLastWin32Error()
        if ($code -eq 2 -or $code -eq 3) { return $null }              # not there: the token, or the secrets directory
        Stop-Token "cannot be opened (error $code)"
    }
    $stream = $null
    try {
        $information = New-Object SeedRun.FinalPath+FileInformation
        if (-not [SeedRun.FinalPath]::GetFileInformationByHandle($handle, [ref]$information) -or
                ($information.Attributes -band 0x410) -ne 0) {          # a directory (0x10), a reparse point (0x400)
            Stop-Token "is not a file of its own (it is a junction, a link or another reparse point, or a directory)"
        }
        $buffer = New-Object System.Text.StringBuilder 32768
        $length = [SeedRun.FinalPath]::GetFinalPathNameByHandleW($handle, $buffer, 32768, 0)
        if ($length -eq 0 -or $length -ge 32768 -or
                -not [string]::Equals($buffer.ToString(), "\\?\$TokenPath", [System.StringComparison]::OrdinalIgnoreCase)) {
            Stop-Token "is not a file of its own in the secrets directory (a junction or a link led elsewhere)" -Elsewhere
        }
        $stream = New-Object System.IO.FileStream($handle, [System.IO.FileAccess]::Read)
        $read = New-Object byte[] 257
        $count = 0
        while ($count -lt 257) {
            $got = $stream.Read($read, $count, 257 - $count)
            if ($got -le 0) { break }
            $count += $got
        }
        $bytes = New-Object byte[] $count
        [System.Array]::Copy($read, $bytes, $count)
        return ,$bytes                      # the comma keeps the array whole, an empty one included
    } finally {
        if ($null -ne $stream) { $stream.Dispose() } else { $handle.Dispose() }
    }
}

Write-Output "seed-server: $status, MCP at http://127.0.0.1:$($env:SEED_PORT)/mcp"
if ($status -ne "healthy") {
    # it may have refused its token (one others could read must never be used again): nothing of the token is shown
    [Console]::Error.WriteLine("the server did not become healthy; see its log: $(Get-LogsCommand)")
    exit 1
}
$bytes = Read-Token
if ($null -eq $bytes) {
    [Console]::Error.WriteLine("the token is not there yet; see: $(Get-LogsCommand)")
    exit 0
}
# The token file holds the token alone, as the server takes it: 32 to 256 of A-Z, a-z, 0-9, _ and -, nothing around it,
# not even a line end (the server refuses anything else). Only such a file's fingerprint is shown, hashed from the very
# bytes that were read and judged, and it is then the one the server's log shows.
if ([System.Text.Encoding]::ASCII.GetString($bytes) -cnotmatch '\A[A-Za-z0-9_-]{32,256}\z') {
    [Console]::Error.WriteLine("${Name}: $TokenPath holds no usable token (the token alone: 32 to 256 of A-Z, a-z, 0-9, _ and -, with nothing around it, not even a line end), so nothing of it is shown: remove the token file (the rest of the secrets directory stays), then stop the server (-Down) and start it again, and it makes a new one")
    exit 1
}
$hasher = [System.Security.Cryptography.SHA256]::Create()
try { $digest = $hasher.ComputeHash($bytes) } finally { $hasher.Dispose() }
$fingerprint = (($digest | ForEach-Object { $_.ToString("x2") }) -join "").Substring(0, 8)
Write-Output "token fingerprint: $fingerprint (the server's log shows the same)"
Write-Output "the token itself is in ${TokenPath}: read it there and send it as the header 'Authorization: Bearer <token>'"
exit 0
