# Capsule launcher for Windows (called by capsule.cmd).
# First start installs Python and Capsule's packages into .\runtime (nothing outside this folder).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = Split-Path -Parent $PSScriptRoot
$RT = Join-Path $Root 'runtime'
$PyVersion = (Get-Content (Join-Path $Root 'system\python-version') -Raw).Trim()

# Keep every installer cache and download inside this folder.
$env:UV_CACHE_DIR = Join-Path $RT 'cache\uv'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $RT 'python'
$env:UV_PYTHON_BIN_DIR = Join-Path $RT 'python\bin'
$env:UV_TOOL_DIR = Join-Path $RT 'uv-tools'
$env:UV_TOOL_BIN_DIR = Join-Path $RT 'uv-tools\bin'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_PYTHON_INSTALL_REGISTRY = '0'   # do not register Python in the Windows registry
$env:UV_NO_CONFIG = '1'
$env:PIP_CACHE_DIR = Join-Path $RT 'cache\pip'
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
$env:PYTHONNOUSERSITE = '1'
$env:TEMP = Join-Path $RT 'tmp'
$env:TMP = $env:TEMP
foreach ($d in @('bin', 'tmp', 'cache')) { New-Item -ItemType Directory -Force -Path (Join-Path $RT $d) | Out-Null }

$Uv = Join-Path $RT 'bin\uv.exe'
if (-not (Test-Path $Uv)) {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'aarch64' } else { 'x86_64' }
    $url = "https://github.com/astral-sh/uv/releases/latest/download/uv-$arch-pc-windows-msvc.zip"
    Write-Host '[capsule] First start: downloading the Python installer (uv)...'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $zip = Join-Path $RT 'tmp\uv.zip'
    Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath (Join-Path $RT 'bin') -Force
    Remove-Item $zip -Force
}

$Venv = Join-Path $RT 'venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
$healthy = $false
if (Test-Path $Py) {
    try { & $Py -c "import sys" 2>$null | Out-Null; $healthy = ($LASTEXITCODE -eq 0) } catch { $healthy = $false }
}
if (-not $healthy) {
    Write-Host "[capsule] Installing Python $PyVersion into this folder..."
    & $Uv python install $PyVersion
    if ($LASTEXITCODE -ne 0) { throw 'Python install failed' }
    if (Test-Path $Venv) { Remove-Item -Recurse -Force $Venv }
    & $Uv venv --python $PyVersion --seed $Venv
    if ($LASTEXITCODE -ne 0) { throw 'Creating the environment failed' }
}

$Req = Join-Path $Root 'system\requirements.txt'
$Stamp = Join-Path $Venv '.capsule-requirements'
$same = (Test-Path $Stamp) -and ((Get-FileHash $Req).Hash -eq (Get-FileHash $Stamp).Hash)
if (-not $same) {
    Write-Host '[capsule] Installing Capsule packages...'
    & $Uv pip install --python $Py -r $Req
    if ($LASTEXITCODE -ne 0) { throw 'Package install failed' }
    Copy-Item $Req $Stamp -Force
}

& $Py (Join-Path $Root 'system\server.py') @args
exit $LASTEXITCODE
