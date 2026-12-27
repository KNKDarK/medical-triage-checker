<#
.SYNOPSIS
    Start MedTriage Pro+ in the foreground, with a live timestamped log.

.DESCRIPTION
    The Windows counterpart of ./start.sh, with the same defaults and the same
    refusals.

    The default is the v1 surface: intake only, on this machine only.

        .\start.ps1                        # intake, 127.0.0.1, protections on
        .\start.ps1 -Mode prototype        # the triage surface (unverified tier)
        .\start.ps1 -Mode shadow           # intake, with a shadow-mode banner
        .\start.ps1 -Preview               # bind 0.0.0.0, CORS/XSRF off
        .\start.ps1 -LogLevel debug        # debug logging, launcher and Streamlit
        .\start.ps1 -LogFile               # also write logs\medtriage-<timestamp>.log
        .\start.ps1 -Port 8600             # somewhere other than 8501
        .\start.ps1 -DryRun                # print what would run, change nothing

    Streamlit is invoked directly in this console (no Start-Process, no separate
    window): its stdout/stderr are the live log, Ctrl+C stops it, and its exit
    code becomes this script's exit code.

    Two policies, because both are safety decisions rather than taste:

      * Nothing is exposed by default. The server binds 127.0.0.1 and Streamlit's
        CORS/XSRF protections stay on. -Preview is the explicit opt-in, and it
        says so loudly.
      * Nothing outside .venv\ is modified. If Python cannot create a virtualenv
        the script stops and says what to install; it never installs into the
        system Python, and never falls back to a user/global install.

.PARAMETER Mode
    intake (default) | prototype | prototype_triage | shadow | shadow_triage.

.PARAMETER Port
    1-65535. If the port is busy the script walks up to 20 ports ahead.

.PARAMETER Preview
    Bind 0.0.0.0 and disable CORS/XSRF protection, for a preview proxy or a
    trusted LAN. -Lan is an alias.

.PARAMETER LogLevel
    debug | info | warning | error (default info). Passed to Streamlit as
    --logger.level and used for the launcher's own log lines.

.PARAMETER LogFile
    Also write everything to this file. Bare -LogFile means
    logs\medtriage-<timestamp>.log. The file records whatever the server prints:
    do not type patient narratives, names or contact details while it is on.

.EXAMPLE
    .\start.ps1 -Mode intake -Preview -LogLevel debug -LogFile
#>
[CmdletBinding()]
param(
    [string]$Mode = $(if ($env:APP_MODE) { $env:APP_MODE } else { 'intake' }),
    [string]$Port = $(if ($env:PORT) { $env:PORT } else { '8501' }),
    [switch]$Preview,
    [switch]$Lan,
    [switch]$DryRun,
    [switch]$NoInstall,
    [string]$LogLevel = 'info',
    [string]$LogFile
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $RepoRoot

$AppFile = 'streamlit_app.py'
$PortAttempts = 20
$VenvDir = Join-Path $RepoRoot '.venv'
$LogDir = Join-Path $RepoRoot 'logs'

if ($Lan) { $Preview = $true }

$script:LogFilePath = $null
$script:LogLevelNumber = 20

function Get-Severity {
    param([string]$Level)
    switch ($Level.ToLower()) {
        'debug' { return 10 }
        'info' { return 20 }
        'warning' { return 30 }
        'error' { return 40 }
        default { return 20 }
    }
}

function Write-LauncherLog {
    param([string]$Level, [string]$Message)
    if ((Get-Severity $Level) -lt $script:LogLevelNumber) { return }
    $stamp = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    $line = "[$stamp] [$($Level.ToUpper())] $Message"
    if ($script:LogFilePath) {
        Add-Content -LiteralPath $script:LogFilePath -Value $line -Encoding utf8
    }
    Write-Host $line
}

function Stop-WithError {
    param([string]$Message)
    [Console]::Error.WriteLine("start.ps1: $Message")
    exit 1
}

# ---------------------------------------------------------------------------
# Validate the mode and the log level before anything is started.
# ---------------------------------------------------------------------------
switch ($Mode) {
    'intake' { $Mode = 'intake' }
    'prototype' { $Mode = 'prototype_triage' }
    'prototype_triage' { $Mode = 'prototype_triage' }
    'shadow' { $Mode = 'shadow_triage' }
    'shadow_triage' { $Mode = 'shadow_triage' }
    default {
        Stop-WithError "unknown mode '$Mode' — use intake (default), prototype or shadow (a typo must not silently show tiers, so this is a hard error, not a default)"
    }
}

switch ($LogLevel.ToLower()) {
    'debug' { $LogLevel = 'debug' }
    'info' { $LogLevel = 'info' }
    'warning' { $LogLevel = 'warning' }
    'error' { $LogLevel = 'error' }
    default { Stop-WithError "unknown log level '$LogLevel' — use debug, info, warning or error" }
}
$script:LogLevelNumber = Get-Severity $LogLevel

$portNumber = 0
if (-not [int]::TryParse($Port, [ref]$portNumber)) {
    Stop-WithError "port must be a number, got '$Port'"
}
if ($portNumber -lt 1 -or $portNumber -gt 65535) {
    Stop-WithError "port must be between 1 and 65535, got $portNumber"
}

# ---------------------------------------------------------------------------
# Optional log file
# ---------------------------------------------------------------------------
if ($PSBoundParameters.ContainsKey('LogFile')) {
    if ([string]::IsNullOrWhiteSpace($LogFile)) {
        $LogFile = Join-Path $LogDir ("medtriage-" + (Get-Date).ToString('yyyyMMdd-HHmmss') + '.log')
    } elseif (-not [System.IO.Path]::IsPathRooted($LogFile)) {
        $LogFile = Join-Path $RepoRoot $LogFile
    }

    if ($DryRun) {
        Write-LauncherLog 'INFO' "log file: $LogFile (dry run: not created)"
    } else {
        $parent = Split-Path -Parent $LogFile
        if ($parent -and -not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        Set-Content -LiteralPath $LogFile -Value '' -Encoding utf8
        $script:LogFilePath = $LogFile
        $ignore = Join-Path $RepoRoot '.gitignore'
        if ((Test-Path -LiteralPath $ignore) -and -not (Select-String -LiteralPath $ignore -Pattern '^logs/$' -Quiet)) {
            Write-LauncherLog 'WARNING' "logs/ is not in .gitignore; that directory must never be committed"
        }
        Write-LauncherLog 'INFO' "log file: $LogFile (appended as the server prints)"
    }
    Write-LauncherLog 'WARNING' 'that file records everything the server prints: do not type patient narratives, names, emails or phone numbers while it is on'
}

Write-LauncherLog 'INFO' "repo root: $RepoRoot"

# ---------------------------------------------------------------------------
# 1. Pick an interpreter
# ---------------------------------------------------------------------------
function Get-PythonPath {
    if ($env:PYTHON) { return $env:PYTHON }
    $venvPython = Join-Path $VenvDir 'Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPython) { return $venvPython }
    foreach ($candidate in @('python', 'python3', 'py')) {
        $found = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($found) { return $found.Source }
    }
    Stop-WithError 'no python on PATH — install Python 3.11+ from python.org (tick "Add python.exe to PATH") or set PYTHON=C:\path\to\python.exe'
}

$script:Python = Get-PythonPath
if (-not (Test-Path -LiteralPath $script:Python) -and -not (Get-Command $script:Python -ErrorAction SilentlyContinue)) {
    Stop-WithError "interpreter '$script:Python' not found"
}

$pyVersion = & $script:Python -c "import platform; print(platform.python_version())" 2>$null
if ($LASTEXITCODE -ne 0) { $pyVersion = 'unknown' }
Write-LauncherLog 'INFO' "python: $script:Python (version $pyVersion)"
Write-LauncherLog 'DEBUG' "python selection: $(if ($env:PYTHON) { "PYTHON=$($env:PYTHON)" } else { '.venv then PATH lookup' })"

# 3.11 is a hard floor, not a preference: streamlit>=1.66 dropped 3.10, and the
# launcher installs streamlit from requirements.txt.
& $script:Python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    Stop-WithError "$script:Python is older than 3.11 (streamlit>=1.69 requires Python 3.11 or newer)"
}

function Test-Streamlit {
    & $script:Python -c "import streamlit" 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function Test-InVenv {
    & $script:Python -c "import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 1)" 2>$null
    return ($LASTEXITCODE -eq 0)
}

# ---------------------------------------------------------------------------
# 2. Streamlit must be importable — from a virtualenv, or not at all
# ---------------------------------------------------------------------------
function Install-Requirements {
    if (-not $env:PYTHON -and -not (Test-InVenv)) {
        $venvPython = Join-Path $VenvDir 'Scripts\python.exe'
        if (-not (Test-Path -LiteralPath $venvPython)) {
            Write-LauncherLog 'INFO' 'creating .venv (one time)'
            & $script:Python -m venv $VenvDir
            if ($LASTEXITCODE -ne 0) {
                if (Test-Path -LiteralPath $VenvDir) {
                    Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
                }
                Stop-WithError @"
this Python cannot create a virtualenv (.venv), so start.ps1 stopped.
       Nothing was installed and the half-made .venv was removed. Install the
       'venv' support that ships with python.org builds (re-run the Python
       installer and choose "Modify" -> pip and venv), or point the script at an
       existing environment:
           py -3 -m venv $VenvDir
           `$env:PYTHON = "$VenvDir\Scripts\python.exe"; .\start.ps1
       start.ps1 never installs into the system Python.
"@
            }
        }
        $script:Python = $venvPython
        Write-LauncherLog 'INFO' "using virtualenv: $venvPython"
    }

    Write-LauncherLog 'INFO' "installing requirements.txt into $script:Python (one time, output below)"
    & $script:Python -m pip install --disable-pip-version-check -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError @"
installing requirements.txt into $script:Python failed.
       start.ps1 will not modify the system Python. Create a virtualenv and use it:
           py -3 -m venv $VenvDir
           `$env:PYTHON = "$VenvDir\Scripts\python.exe"; .\start.ps1
"@
    }
    if (-not (Test-Streamlit)) {
        Stop-WithError 'Streamlit is still not importable after installing requirements.txt'
    }
    Write-LauncherLog 'INFO' 'requirements installed'
}

if (Test-Streamlit) {
    Write-LauncherLog 'INFO' 'streamlit: already importable, no install needed'
} elseif ($NoInstall) {
    Stop-WithError 'Streamlit is not installed and -NoInstall was given'
} elseif ($DryRun) {
    Write-LauncherLog 'WARNING' 'streamlit is not installed; a real run would create .venv and install requirements.txt'
} else {
    Install-Requirements
}

# ---------------------------------------------------------------------------
# 3. Choose a port (skip ones already in use)
# ---------------------------------------------------------------------------
function Test-PortFree {
    param([int]$Candidate)
    $listener = $null
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Any, $Candidate)
        $listener.Start()
        return $true
    } catch {
        return $false
    } finally {
        if ($listener) { $listener.Stop() }
    }
}

$chosenPort = $portNumber
$tries = 0
while (-not (Test-PortFree -Candidate $chosenPort)) {
    $tries++
    Write-LauncherLog 'WARNING' "port $chosenPort is busy, trying $($chosenPort + 1)"
    if ($tries -ge $PortAttempts) {
        Stop-WithError "ports $portNumber-$($portNumber + $PortAttempts - 1) are all in use"
    }
    $chosenPort++
}
if ($chosenPort -eq $portNumber) {
    Write-LauncherLog 'INFO' "port: $chosenPort"
} else {
    Write-LauncherLog 'INFO' "port: $chosenPort (requested $portNumber was busy)"
}

# ---------------------------------------------------------------------------
# 4. How far the app is allowed to be reachable
# ---------------------------------------------------------------------------
if ($Preview) {
    $address = '0.0.0.0'
    $hardening = @('--server.enableCORS=false', '--server.enableXsrfProtection=false')
    Write-LauncherLog 'WARNING' 'preview: binding 0.0.0.0 with CORS and XSRF protection OFF — use a proxy or a network you trust'
} else {
    $address = '127.0.0.1'
    $hardening = @()
}
$protection = if ($Preview) { 'off' } else { 'on' }
Write-LauncherLog 'INFO' "bind: $address (CORS/XSRF $protection)"

$env:APP_MODE = $Mode
# Unbuffered, so Streamlit's output interleaves with the launcher's in real time.
$env:PYTHONUNBUFFERED = '1'

Write-LauncherLog 'INFO' "mode: $Mode"
Write-LauncherLog 'INFO' "log level: $LogLevel"

$arguments = @(
    '-m', 'streamlit', 'run', $AppFile,
    "--server.address=$address",
    "--server.port=$chosenPort",
    '--server.headless=true',
    '--browser.gatherUsageStats=false',
    "--logger.level=$LogLevel",
    # Logs live in logs\, which the file watcher would otherwise treat as source
    # and reload the app on every line written (a reload loop while logging).
    '--server.folderWatchBlacklist=logs'
) + $hardening

$commandLine = "APP_MODE=$Mode PYTHONUNBUFFERED=1 $script:Python $($arguments -join ' ')"

if ($DryRun) {
    Write-LauncherLog 'INFO' "would run: $commandLine"
    Write-Output $commandLine
    exit 0
}

# ---------------------------------------------------------------------------
# 5. Run — foreground, live output, exit code preserved
# ---------------------------------------------------------------------------
Write-Host ''
Write-Host "  MedTriage Pro+ — mode: $Mode"
Write-Host "  Local:   http://127.0.0.1:$chosenPort"
if ($Preview) {
    Write-Host "  Network: http://<this machine's IP>:$chosenPort  (CORS/XSRF OFF)"
} else {
    Write-Host '  Network: not exposed (add -Preview to serve a proxy or a LAN)'
}
$logDisplay = if ($script:LogFilePath) { $script:LogFilePath } else { 'terminal only' }
Write-Host "  Logs:    $logDisplay (level $LogLevel)"
Write-Host ''

if ($Mode -eq 'intake' -or $Mode -eq 'shadow_triage') {
    Write-LauncherLog 'INFO' 'intake mode: symptoms are recorded, not rated (no tier, no score)'
} else {
    Write-LauncherLog 'WARNING' 'prototype mode shows an unverified tier; all 72 rules are drafts — use -Mode intake for patients'
}

Write-LauncherLog 'INFO' "starting: $commandLine"

$status = 1
try {
    if ($script:LogFilePath) {
        & $script:Python @arguments 2>&1 | Tee-Object -FilePath $script:LogFilePath -Append
    } else {
        & $script:Python @arguments
    }
    $status = $LASTEXITCODE
    if ($null -eq $status) { $status = 0 }
} finally {
    Write-LauncherLog 'INFO' "streamlit exited with status $status"
    if ($script:LogFilePath) {
        Write-LauncherLog 'INFO' "log written to $script:LogFilePath"
    }
}

exit $status
