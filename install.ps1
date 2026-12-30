# MSMD installer for Windows. Run this in PowerShell:
#
#   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Yuvi42bit/msmd-ai/main/install.ps1 | iex"
#
# What it does (no admin rights needed, everything is per user):
#   1. Installs uv (https://docs.astral.sh/uv/), a small tool that manages Python apps,
#      if it isn't there yet.
#   2. Uses your Python if it's 3.10 or newer; otherwise uv downloads a private copy
#      of Python 3.12 just for MSMD (your system and any other Python are untouched).
#   3. Installs MSMD and puts the `msmd` command on your PATH. The command starts MSMD
#      through Python, because Windows can block the unsigned msmd.exe that uv makes.
#   4. Starts MSMD, which asks for your OpenRouter API key the first time.
# Run it again any time to update MSMD.
#
# Options, set before running (e.g.  $env:MSMD_NO_START = "1"; irm ... | iex):
#   MSMD_SOURCE    what to install (default: msmd-ai from PyPI, or the main branch on
#                  GitHub if PyPI doesn't have it). Can be a URL to a .zip of the
#                  source, e.g. a GitHub branch download.
#   MSMD_NO_START  set to 1 to install without starting MSMD.

# Not "Stop": in Windows PowerShell 5.1 that turns anything uv prints to stderr into a fatal
# error. Each step checks $LASTEXITCODE (or uses -ErrorAction Stop) instead.
$ErrorActionPreference = "Continue"
$Source = if ($env:MSMD_SOURCE) { $env:MSMD_SOURCE } else { "msmd-ai" }
# If msmd-ai can't be installed from PyPI (e.g. not published yet), use the newest code on GitHub.
$FallbackSource = "https://github.com/Yuvi42bit/msmd-ai/archive/refs/heads/main.zip"
$MinPython = "3.10"
$NewPython = "3.12"

function Say($text) { Write-Host "==> $text" -ForegroundColor Cyan }
# throw, not exit: pasted straight into an open PowerShell window, exit would close it.
function Fail($text) { throw $text }

function Add-ToSessionPath($dir) {
    $sep = [IO.Path]::PathSeparator   # ";" on Windows
    if ($dir -and (Test-Path $dir) -and (($env:PATH -split $sep) -notcontains $dir)) {
        $env:PATH = "$dir$sep$env:PATH"
    }
}

function Install-Msmd {
    if ($env:OS -ne "Windows_NT") { Fail "MSMD runs on Windows only." }

    # Older Windows PowerShell may default to old TLS versions that downloads refuse.
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch { }

    # 1. uv
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uv) {
        Say "Installing uv (manages Python for MSMD)..."
        try {
            Invoke-RestMethod https://astral.sh/uv/install.ps1 -ErrorAction Stop | Invoke-Expression
        } catch {
            Fail "couldn't install uv ($($_.Exception.Message)). Check your internet connection."
        }
        # The uv installer puts it here; make it usable in this window right away.
        Add-ToSessionPath (Join-Path $env:USERPROFILE ".local\bin")
        Add-ToSessionPath (Join-Path $env:USERPROFILE ".cargo\bin")
        $uv = Get-Command uv -ErrorAction SilentlyContinue
        if (-not $uv) { Fail "uv was installed but can't be found. Open a new PowerShell window and run this again." }
    } else {
        Say "uv is already installed."
    }

    # 2. Python 3.10 or newer
    $python = (& uv python find ">=$MinPython" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $python) {
        $version = (& "$python" -c "import platform; print(platform.python_version())" 2>$null)
        Say "Found Python $version at $python, which is new enough."
    } else {
        Say "No Python $MinPython or newer found; downloading Python $NewPython for MSMD..."
        & uv python install $NewPython
        if ($LASTEXITCODE -ne 0) { Fail "couldn't download Python $NewPython." }
    }

    # 3. MSMD, with the msmd command on PATH
    # An MSMD that runs in the background would keep its files in use.
    if (Get-Command msmd -ErrorAction SilentlyContinue) { try { & msmd stop *> $null } catch { } }
    Say "Installing MSMD from $Source..."
    & uv tool install --upgrade --force --reinstall --refresh --python ">=$MinPython" $Source
    if ($LASTEXITCODE -ne 0 -and -not $env:MSMD_SOURCE) {
        Say "Couldn't get MSMD from PyPI; installing the newest version from GitHub instead..."
        $Source = $FallbackSource
        & uv tool install --upgrade --force --reinstall --refresh --python ">=$MinPython" $Source
    }
    if ($LASTEXITCODE -ne 0) { Fail "couldn't install MSMD from $Source." }

    # Start msmd through Python instead of msmd.exe (see msmd/launcher.py).
    $msmdPython = Join-Path ((& uv tool dir) | Out-String).Trim() "msmd-ai\Scripts\python.exe"
    & $msmdPython -I -m msmd install-launcher
    if ($LASTEXITCODE -ne 0) { Fail "couldn't set up the msmd command (see above)." }

    & uv tool update-shell 2>$null | Out-Null   # adds uv's command folder to your PATH for new windows
    Add-ToSessionPath ((& uv tool dir --bin) | Out-String).Trim()   # ...and for this one

    if (-not (Get-Command msmd -ErrorAction SilentlyContinue)) {
        Fail "MSMD was installed but the msmd command can't be found. Open a new PowerShell window and type: msmd"
    }

    Write-Host ""
    Write-Host "MSMD is installed. From now on, open any terminal and type:  msmd" -ForegroundColor Green
    Write-Host "  msmd key      show or change your OpenRouter API key"
    Write-Host "  msmd model    choose which AI model MSMD uses"
    Write-Host "  msmd update   update MSMD to the newest version"
    Write-Host ""

    # 4. Start it (asks for the API key the first time)
    if ($env:MSMD_NO_START -ne "1") {
        Say "Starting MSMD..."
        & $msmdPython -I -m msmd
    }
}

try {
    Install-Msmd
} catch {
    Write-Host "MSMD install failed: $($_.Exception.Message)" -ForegroundColor Red
}
