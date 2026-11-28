# Run after npm run build in frontend. Use a build environment containing app dependencies and PyInstaller.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Output,
    [string]$Iscc,
    [string]$Frontend,
    [string]$GarminBundle
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$backend = Join-Path $root 'backend'
$frontendPath = if ($Frontend) { (Resolve-Path -LiteralPath $Frontend).Path } else { Join-Path $root 'frontend/dist' }
$outputPath = [IO.Path]::GetFullPath($Output)
if (Test-Path -LiteralPath $outputPath) {
    throw "Use a new output directory for each build: $outputPath"
}
if (-not (Test-Path -LiteralPath (Join-Path $frontendPath 'index.html'))) {
    throw 'Build the frontend before packaging.'
}
$pythonPath = (Resolve-Path -LiteralPath $Python).Path
$compilerPath = if ($Iscc) { (Resolve-Path -LiteralPath $Iscc).Path }
New-Item -ItemType Directory -Path $outputPath | Out-Null
$dist = Join-Path $outputPath 'dist'
$work = Join-Path $outputPath 'work'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $outputPath 'cache'

$freezeArgs = @(
    '-m', 'PyInstaller', '--name', 'RunnerData', '--onedir', '--noupx',
    '--version-file', (Join-Path $PSScriptRoot 'version_info.txt'),
    '--windowed', '--icon', (Join-Path $PSScriptRoot 'brand/RunnerData.ico'),
    '--add-data', "$(Join-Path $PSScriptRoot 'brand'):brand",
    '--distpath', $dist, '--workpath', $work, '--specpath', $outputPath,
    '--paths', $backend,
    '--add-data', "${frontendPath}:frontend",
    '--add-data', "${backend}/alembic:alembic",
    '--add-data', "${backend}/alembic.ini:.",
    '--add-data', "${root}/LICENSE:legal",
    '--add-data', "${root}/THIRD_PARTY_NOTICES.md:legal",
    '--add-data', "${root}/ACKNOWLEDGMENTS.md:legal",
    '--add-data', "${root}/THIRD_PARTY_LICENSES:legal/THIRD_PARTY_LICENSES",
    '--collect-data', 'tzdata',
    '--hidden-import', 'uvicorn.logging',
    '--hidden-import', 'uvicorn.loops.auto',
    '--hidden-import', 'uvicorn.protocols.http.auto',
    '--hidden-import', 'uvicorn.protocols.websockets.auto',
    '--hidden-import', 'uvicorn.lifespan.on',
    '--hidden-import', 'sqlalchemy.dialects.sqlite.pysqlite',
    '--hidden-import', 'app.adapters.coros_query_devices_audit'
)
if ($GarminBundle) {
    $garminPath = (Resolve-Path -LiteralPath $GarminBundle).Path
    Push-Location -LiteralPath $backend
    try {
        & $pythonPath -B -c 'from pathlib import Path; import sys; from app.services.garmin_sidecar import inspect_bundle; sys.exit(0 if inspect_bundle(Path(sys.argv[1])) else 1)' $garminPath
        if ($LASTEXITCODE -ne 0) { throw 'Garmin bundle failed manifest validation.' }
    } finally {
        Pop-Location
    }
    $freezeArgs += @('--add-data', "${garminPath}:garmin-sidecar")
}
$freezeArgs += (Join-Path $PSScriptRoot 'entry.py')
& $pythonPath @freezeArgs
if ($LASTEXITCODE -ne 0) { throw "Application bundle failed: $LASTEXITCODE" }
if ($compilerPath) {
    $bundle = Join-Path $dist 'RunnerData'
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $compilerPath --no-ide-signtools --no-signing "--define=BundleDir=$bundle" "--output-dir=$outputPath" 'RunnerData.iss'
        if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed: $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
}
