# Editable install of every package of The Seed SDK into the active Python interpreter, in dependency order.
#
#   powershell -File sdk\python\dev-install.ps1                 # uses `python`, or $env:PYTHON when it is set
#   powershell -File sdk\python\dev-install.ps1 --no-index --find-links C:\wheels
#
# Extra arguments are passed to pip.
$ErrorActionPreference = "Stop"

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = if ($env:PYTHON) { $env:PYTHON } else { "python" }

# Dependency order: every package comes after the ones it depends on.
$Packages = @("theseed-core", "theseed-fs", "theseed-pack", "theseed-world", "theseed-llm", "theseed-memory",
              "theseed-session", "theseed-probe", "theseed-nexus", "theseed-mcp", "the-seed")

$Arguments = @("-m", "pip", "install") + $args
foreach ($Package in $Packages) {
    $Arguments += @("-e", (Join-Path $Here $Package))
}
& $Python @Arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
