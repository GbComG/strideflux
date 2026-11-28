<#
.SYNOPSIS
    运行 RunnerData 后端测试（隔离 SQLite，不连 MySQL、不碰正式库）。

.DESCRIPTION
    与 run_backend.ps1 相同的解释器解析方式：用 pyvenv.cfg 的 home 解释器 +
    .venv\Lib\site-packages 进 PYTHONPATH，避开本机 venv 入口无法持久化 SQLite
    写入的问题。测试库建立在 backend\tmp_pytest\<时间戳> 下的一次性目录。

.PARAMETER Target
    full（默认，全量）| import（导入链路回归）| analysis（分析/统计）。
.PARAMETER ExtraArgs
    透传给 pytest 的额外参数，例如 -k pattern。
#>
param(
    [ValidateSet('full', 'import', 'analysis')]
    [string]$Target = 'full',
    [string[]]$ExtraArgs = @()
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$cfg = Join-Path $backend '.venv\pyvenv.cfg'
$sitePackages = Join-Path $backend '.venv\Lib\site-packages'

$homeLine = Get-Content $cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
$pythonHome = ($homeLine -split '=', 2)[1].Trim()
$python = Join-Path $pythonHome 'python.exe'
if (-not (Test-Path $python)) { throw "基础解释器不存在：$python" }

$env:PYTHONPATH = $sitePackages
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$dbDir = Join-Path $backend "tmp_pytest\night_$stamp"
New-Item -ItemType Directory -Force -Path $dbDir | Out-Null
$env:DATABASE_URL = 'sqlite:///' + (($dbDir + '\test.db') -replace '\\', '/')
$env:RUNNERDATA_SQLITE_TEST_ISOLATED = '1'
$env:RUNNERDATA_AGENT_A_TEST = '1'

$paths = switch ($Target) {
    'import' { @('tests\test_import_parser.py', 'tests\test_import_mapping.py', 'tests\test_import_preview_api.py', 'tests\test_normalization.py', 'tests\test_import_execute_api.py', 'tests\test_sync_service.py') }
    'analysis' { @('tests\test_analysis_b1.py', 'tests\test_hr_quality_b1.py', 'tests\test_validation_rules.py') }
    default { @() }
}

Set-Location $backend
Write-Host "[RunnerData] 测试库：$dbDir\test.db" -ForegroundColor Cyan
& $python -m pytest @paths @ExtraArgs
exit $LASTEXITCODE

