<#
.SYNOPSIS
    Creates the Windows virtual environment for the Media Duplicate Review tool.

.DESCRIPTION
    A virtual environment is not portable across operating systems -- it holds
    platform-specific executables and compiled extension modules -- so the
    Linux/WSL `.venv` cannot be reused here. This builds a separate `.venv-win`
    alongside it, which keeps both usable from the same working copy.

.EXAMPLE
    .\setup.ps1
    .\setup.ps1 -Python "C:\Python312\python.exe"
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [string]$VenvPath = ".venv-win"
)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Find-Python {
    param([string]$Preferred)

    if ($Preferred) {
        if (Get-Command $Preferred -ErrorAction SilentlyContinue) { return $Preferred }
        if (Test-Path $Preferred) { return $Preferred }
        throw "Python not found at '$Preferred'."
    }
    # The py launcher picks the newest interpreter and is the usual Windows setup.
    foreach ($candidate in @("py", "python", "python3")) {
        if (Get-Command $candidate -ErrorAction SilentlyContinue) { return $candidate }
    }
    throw "No Python interpreter found. Install Python 3.10+ from https://python.org and re-run."
}

$exe = Find-Python -Preferred $Python
$launcherArgs = @()
if ($exe -eq "py") { $launcherArgs = @("-3") }

$version = & $exe @launcherArgs -c "import sys; print('%d.%d' % sys.version_info[:2])"
Write-Host "Using Python $version ($exe)" -ForegroundColor Cyan

$parts = $version.Split(".")
if ([int]$parts[0] -lt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 10)) {
    throw "Python 3.10 or newer is required (found $version)."
}

if (Test-Path $VenvPath) {
    Write-Host "Removing the existing $VenvPath ..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $VenvPath
}

Write-Host "Creating virtual environment in $VenvPath ..." -ForegroundColor Cyan
& $exe @launcherArgs -m venv $VenvPath

$venvPython = Join-Path $VenvPath "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    throw "Virtual environment creation failed: $venvPython is missing."
}

Write-Host "Upgrading pip ..." -ForegroundColor Cyan
& $venvPython -m pip install --upgrade pip --quiet

Write-Host "Installing dependencies (PySide6 and OpenCV are large; this can take a while) ..." -ForegroundColor Cyan
& $venvPython -m pip install --progress-bar off --timeout 120 --retries 20 -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }

Write-Host "Verifying the install ..." -ForegroundColor Cyan
& $venvPython -c "import PySide6, PIL, imagehash, cv2, send2trash; print('all dependencies import cleanly')"
if ($LASTEXITCODE -ne 0) { throw "Verification failed." }

Write-Host ""
Write-Host "Done." -ForegroundColor Green
Write-Host "  Run the app :  .\run.bat        (or $venvPython main.py)"
Write-Host "  Run tests   :  $venvPython -m pytest -q"
Write-Host "  Activate    :  $VenvPath\Scripts\Activate.ps1"
