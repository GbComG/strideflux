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
# DSH 运行时（官方 wheel 自带 Node 依赖树，无需系统 Node）。
# 未安装 backend/requirements-dsh.txt 时跳过，并在构建日志里说明——不静默假装已包含。
$dshSource = $null
try {
    $dshSource = & $pythonPath -B -c "from deepseek_harness_runtime import bundled_runtime_path; print(bundled_runtime_path())" 2>$null
} catch {
    $dshSource = $null
}
if ($dshSource -and (Test-Path -LiteralPath $dshSource)) {
    Write-Host "Bundling DSH runtime: $dshSource"
    $freezeArgs += @('--add-binary', "${dshSource}:dsh")
    # Node 依赖的两种形态：
    #   0.2.1rc2 —— 依赖树在轮子里的 <exe 同级>/win-x64/node_modules（体积大，必须复制）；
    #   0.2.2rc2 —— 资源内嵌进可执行文件（Brotli），轮子里只有 downloads.json，没有 node_modules。
    # 两种都接受，但不能"既没有 node_modules 也没有 downloads.json"——那说明轮子不完整。
    $dshDir = Split-Path -Parent $dshSource
    $dshNodeModules = $null
    $candidateModules = Join-Path $dshDir "win-x64/node_modules"
    if (Test-Path -LiteralPath $candidateModules) {
        $dshNodeModules = $candidateModules
    } elseif (Test-Path -LiteralPath (Join-Path $dshDir "win-x64/downloads.json")) {
        Write-Host 'DSH resources are embedded in the executable (no external node_modules).'
    } else {
        throw "DSH payload incomplete: neither win-x64/node_modules nor win-x64/downloads.json beside $dshSource"
    }
} else {
    Write-Warning 'DSH runtime not bundled: install backend/requirements-dsh.txt before packaging (Agent will be unavailable in the bundle).'
}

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

# ---- DSH 运行时必须在包里（硬检查，不分版本）----
if ($dshSource) {
    $frozenRoot = Join-Path $dist 'RunnerData'
    $frozenDsh = Join-Path $frozenRoot '_internal\dsh'
    $frozenExe = Join-Path $frozenDsh (Split-Path -Leaf $dshSource)
    if (-not (Test-Path -LiteralPath $frozenExe)) { throw "Frozen DSH runtime missing: $frozenExe" }
    $exeSize = (Get-Item -LiteralPath $frozenExe).Length
    if ($exeSize -lt 50MB) { throw "Frozen DSH runtime looks truncated: $exeSize bytes" }
    Write-Host "DSH runtime in bundle: $frozenExe ($exeSize bytes)"
}

# ---- DSH Runtime 依赖复制（构建后，ISCC 之前）----
if ($dshSource -and $dshNodeModules) {
    $frozen = Join-Path $dist 'RunnerData'
    $dshTarget = Join-Path $frozen '_internal\dsh'
    if (-not (Test-Path -LiteralPath $dshTarget)) { throw "Frozen DSH dir missing: $dshTarget" }
    $copyTarget = Join-Path $dshTarget 'node_modules'
    if (Test-Path -LiteralPath $copyTarget) { Remove-Item -LiteralPath $copyTarget -Recurse -Force }
    Copy-Item -LiteralPath $dshNodeModules -Destination $copyTarget -Recurse -Force
    if ($LASTEXITCODE -ne 0) { throw "DSH node_modules copy failed: $LASTEXITCODE" }

    $checks = @{
        runtime_exe = (Join-Path $dshTarget (Split-Path -Leaf $dshSource))
        node_modules = $copyTarget
        koffi_node = Join-Path $copyTarget '@koromix\koffi-win32-x64\win32_x64\koffi.node'
        koffi_lib = Join-Path $copyTarget '@koromix\koffi-win32-x64\win32_x64\koffi.lib'
    }
    foreach ($name in $checks.Keys) {
        if (-not (Test-Path -LiteralPath $checks[$name])) { throw "DSH bundle check failed: $name" }
    }
    $srcCount = (Get-ChildItem -LiteralPath $dshNodeModules -Recurse -File | Measure-Object).Count
    $dstCount = (Get-ChildItem -LiteralPath $copyTarget -Recurse -File | Measure-Object).Count
    if ($srcCount -ne $dstCount) { throw "DSH node_modules file count mismatch: $srcCount vs $dstCount" }
    $srcSize = (Get-ChildItem -LiteralPath $dshNodeModules -Recurse -File | Measure-Object Length -Sum).Sum
    $dstSize = (Get-ChildItem -LiteralPath $copyTarget -Recurse -File | Measure-Object Length -Sum).Sum
    if ($srcSize -ne $dstSize) { throw "DSH node_modules size mismatch: $srcSize vs $dstSize" }
    if (Test-Path -LiteralPath (Join-Path $copyTarget 'node_modules')) {
        throw 'DSH node_modules nested duplication detected'
    }
    Write-Host "DSH node_modules bundled: $dstCount files / $dstSize bytes"
}
if ($compilerPath) {    $bundle = Join-Path $dist 'RunnerData'
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $compilerPath --no-ide-signtools --no-signing "--define=BundleDir=$bundle" "--output-dir=$outputPath" 'RunnerData.iss'
        if ($LASTEXITCODE -ne 0) { throw "Installer compilation failed: $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
}
