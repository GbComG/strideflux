# 运行后端测试的统一入口（Windows / PowerShell）
#
# 为什么需要它：
#   某些受限执行环境的默认临时目录不可写时，应显式指定测试临时目录。
#   Python 的 `tempfile.gettempdir()` 会回落到当前工作目录，导致 pytest 启动与
#   上传分片在 `backend/` 根目录留下随机命名的 `tmp*` 文件。
#   本脚本先把 TEMP/TMP 指向仓库内已被 .gitignore 覆盖的 `backend/tmp_pytest/`，
#   再调用 pytest，保证工作区不被污染。
#
# 用法：
#   .\scripts\run_tests.ps1 -q
#   .\scripts\run_tests.ps1 tests/test_import_preview_api.py -q
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $PytestArgs
)

$ErrorActionPreference = 'Stop'
$BackendDir = Split-Path -Parent $PSScriptRoot
$TmpDir = Join-Path $BackendDir 'tmp_pytest'
New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null

$env:TEMP = $TmpDir
$env:TMP = $TmpDir

$Python = Join-Path $BackendDir '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    throw "未找到虚拟环境 Python：$Python"
}

Push-Location $BackendDir
try {
    & $Python -m pytest @PytestArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
