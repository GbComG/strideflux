<#
.SYNOPSIS
    启动 RunnerData 后端（Windows 本地，默认 SQLite 文件库）。

.DESCRIPTION
    本机 `backend\.venv\Scripts\python.exe` 启动的进程无法持久化 SQLite 的 DDL
    （CREATE TABLE 提交后文件仍为 0 字节，随后报 "no such table"），但同一个
    解释器可执行文件放在基础安装目录 `python.exe` 下就完全正常。
    因此统一用 pyvenv.cfg 记录的 home 解释器启动，并把 .venv 的 site-packages
    放进 PYTHONPATH —— 两者同为 CPython 3.14，扩展模块 ABI 一致，无需重装依赖。

    DATABASE_URL 未显式传入时，默认使用 %LOCALAPPDATA%\RunnerData\data\runnerdata.db，
    首次启动由启动门禁自动跑 Alembic 迁移。

.PARAMETER Port
    监听端口，默认 8000。
.PARAMETER DatabaseUrl
    覆盖 .env 里的 DATABASE_URL；仅调试用。
.PARAMETER Reload
    开启 uvicorn 热重载（开发时使用）。
#>
param(
    [int]$Port = 8000,
    [string]$DatabaseUrl,
    [switch]$Reload
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$venv = Join-Path $backend '.venv'
$cfg = Join-Path $venv 'pyvenv.cfg'
$sitePackages = Join-Path $venv 'Lib\site-packages'

if (-not (Test-Path $cfg)) { throw "找不到 $cfg，请先创建 backend\.venv 虚拟环境" }

$homeLine = Get-Content $cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
if (-not $homeLine) { throw "pyvenv.cfg 缺少 home 行" }
$pythonHome = ($homeLine -split '=', 2)[1].Trim()
$python = Join-Path $pythonHome 'python.exe'
if (-not (Test-Path $python)) { throw "基础解释器不存在：$python" }

$env:PYTHONPATH = $sitePackages

if (-not $DatabaseUrl) {
    $dataDir = Join-Path $env:LOCALAPPDATA 'RunnerData\data'
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
    $dbFile = Join-Path $dataDir 'runnerdata.db'
    $DatabaseUrl = 'sqlite:///' + ($dbFile -replace '\\', '/')
    Write-Host "[RunnerData] 使用本地 SQLite：$dbFile" -ForegroundColor Cyan
}
$env:DATABASE_URL = $DatabaseUrl

Set-Location $backend
$args = @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$Port")
if ($Reload) { $args += '--reload' }

Write-Host "[RunnerData] 后端启动 http://127.0.0.1:$Port  (docs: /docs)" -ForegroundColor Green
& $python @args

