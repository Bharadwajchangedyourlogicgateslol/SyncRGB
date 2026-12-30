$ErrorActionPreference = "Stop"

$RepoOwner  = "Bharadwajchangedyourlogicgateslol"
$RepoName   = "SyncRGB"
$InstallDir = Join-Path $env:LOCALAPPDATA "SyncRGB"

function Find-RealPython {
    foreach ($cmd in @("py", "python")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -notlike "*\WindowsApps\*") {
            $checkArgs = if ($cmd -eq "py") {
                @("-3", "-c", "import sys; print(sys.executable if sys.version_info >= (3,10) else '')")
            } else {
                @("-c", "import sys; print(sys.executable if sys.version_info >= (3,10) else '')")
            }
            try {
                $exe = & $found.Source @checkArgs 2>$null
                if ($exe -and (Test-Path $exe)) { return $exe.Trim() }
            } catch {}
        }
    }
    $localMatches = Get-ChildItem "$env:LocalAppData\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending
    foreach ($m in $localMatches) {
        try {
            $ok = & $m.FullName -c "import sys; print(1 if sys.version_info >= (3,10) else 0)" 2>$null
            if ($ok -eq "1") { return $m.FullName }
        } catch {}
    }
    return $null
}

function Find-OpenRgb {
    $inPath = Get-Command "OpenRGB.exe" -ErrorAction SilentlyContinue
    if ($inPath) { return $inPath.Source }
    $candidates = @(
        "C:\Program Files\OpenRGB\OpenRGB.exe",
        "C:\Program Files (x86)\OpenRGB\OpenRGB.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\OpenRGB\OpenRGB.exe"),
        (Join-Path $env:LOCALAPPDATA "OpenRGB\OpenRGB.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    return $null
}

Write-Host "=== SyncRGB Setup (100% Local) ===" -ForegroundColor Cyan

$pyExe = Find-RealPython
if (-not $pyExe) {
    Write-Host "[1/5] Installing Python 3.12 via WinGet..."
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
    $pyExe = Find-RealPython
    if (-not $pyExe) {
        throw "Python installed, but wasn't detected yet. Re-open PowerShell and re-run."
    }
}
Write-Host "[1/5] Python ready: $pyExe"

$tmpRoot    = Join-Path $env:TEMP ("syncrgb_" + [guid]::NewGuid().ToString("N"))
$zipFile    = Join-Path $tmpRoot "repo.zip"
$extractDir = Join-Path $tmpRoot "src"
New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null

try {
    Write-Host "[2/5] Downloading $RepoOwner/$RepoName..."
    Invoke-WebRequest -Uri "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/main.zip" -OutFile $zipFile -UseBasicParsing
    Expand-Archive -Path $zipFile -DestinationPath $extractDir -Force
    $inner = Get-ChildItem $extractDir -Directory | Select-Object -First 1
    if (-not $inner) { throw "Downloaded archive was empty." }
    if (-not (Test-Path $InstallDir)) {
        New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    }
    Get-ChildItem $inner.FullName -Force | ForEach-Object {
        Copy-Item -Path $_.FullName -Destination $InstallDir -Recurse -Force
    }
} finally {
    if (Test-Path $tmpRoot) { Remove-Item $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue }
}

$venvDir = Join-Path $InstallDir ".venv"
$venvPy  = Join-Path $venvDir "Scripts\python.exe"
$venvPyw = Join-Path $venvDir "Scripts\pythonw.exe"

Write-Host "[3/5] Installing Python packages..."
if (-not (Test-Path $venvPy)) { & $pyExe -m venv $venvDir }
& $venvPy -m pip install --upgrade pip --quiet
& $venvPy -m pip install "$InstallDir[all]"

Write-Host "[4/5] Checking keyboard hardware..."
& $venvPy -c "import sys; from syncrgb.outputs.asus_tuf import AsusTufOutput; sys.exit(0 if AsusTufOutput.is_available() else 1)"
$isAsusTuf = ($LASTEXITCODE -eq 0)

if ($isAsusTuf) {
    Write-Host "      Native ASUS TUF keyboard detected (zero extra software needed!)." -ForegroundColor Green
} elseif (-not (Find-OpenRgb)) {
    Write-Host "      Non-ASUS-TUF PC detected -> installing local OpenRGB (100% offline)..."
    try {
        winget install -e --id OpenRGB.OpenRGB --source winget --accept-package-agreements --accept-source-agreements
    } catch {
        Write-Warning "Could not auto-install OpenRGB. Install manually from https://openrgb.org/"
    }
} else {
    Write-Host "      Local OpenRGB found (auto-starts silently when needed)." -ForegroundColor Green
}

Write-Host "[5/5] Enabling auto-start at login & launching..."
& $venvPy -m syncrgb --install-startup
Start-Process -FilePath $venvPyw -ArgumentList "-m syncrgb --quiet" -WorkingDirectory $InstallDir

Write-Host ""
Write-Host "Done! SyncRGB is running and will auto-start on every login." -ForegroundColor Green
Write-Host "Tip: Turn OFF Windows Dynamic Lighting & conflicting RGB apps (Synapse / G Hub / iCUE / Aura Sync) if keys don't change."
Write-Host "To disable auto-start: & '$venvPy' -m syncrgb --remove-startup"
