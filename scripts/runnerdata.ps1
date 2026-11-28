# RunnerData 一键启动控制器（Windows / PowerShell 7）
#
# 用法：
#   pwsh -File scripts\runnerdata.ps1 start     # 启动后端(8001) + 前端预览(4173)，打开浏览器
#   pwsh -File scripts\runnerdata.ps1 status    # 检查端口与后端健康
#   pwsh -File scripts\runnerdata.ps1 stop     # 关闭由本控制器启动的服务
#
# 说明：服务以后台进程运行，双击启动脚本的窗口关闭不影响服务；
# 日志写到 %LOCALAPPDATA%\RunnerData\logs。

param(
    [ValidateSet('start', 'stop', 'status')]
    [string]$Action = 'start',
    [int]$BackendPort = 8001,
    [int]$FrontendPort = 4173
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$frontend = Join-Path $root 'frontend'
$logDir = Join-Path $env:LOCALAPPDATA 'RunnerData\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

function Get-ListenerPid([int]$port) {
    (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1).OwningProcess
}

function Stop-Port([int]$port, [string]$name) {
    $processId = Get-ListenerPid $port
    if (-not $processId) {
        Write-Host "[跳过] $name ($port) 未在运行"
        return
    }
    # 先请求正常退出，1 秒后仍在则强制结束（仅针对监听该端口的进程）。
    Stop-Process -Id $processId -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
    if (Get-ListenerPid $port) {
        Stop-Process -Id $processId -Force -ErrorAction SilentlyContinue
    }
    Write-Host "[已停止] $name ($port, pid=$processId)"
}

function Wait-Port([int]$port, [int]$timeoutSeconds) {
    $deadline = (Get-Date).AddSeconds($timeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Get-ListenerPid $port) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Show-Status {
    $backendPid = Get-ListenerPid $BackendPort
    $frontendPid = Get-ListenerPid $FrontendPort
    Write-Host "后端 ($BackendPort): " -NoNewline
    if ($backendPid) { Write-Host "运行中 (pid=$backendPid)" } else { Write-Host '未运行' }
    Write-Host "前端 ($FrontendPort): " -NoNewline
    if ($frontendPid) { Write-Host "运行中 (pid=$frontendPid)" } else { Write-Host '未运行' }

    if ($backendPid) {
        try {
            $health = Invoke-WebRequest -Uri "http://127.0.0.1:$BackendPort/api/v1/system/health" -UseBasicParsing -TimeoutSec 5
            Write-Host "健康检查: $($health.Content)"
        } catch {
            Write-Host "健康检查失败: $($_.Exception.Message)"
        }
    }
    if ($backendPid -and $frontendPid) {
        Write-Host "打开: http://127.0.0.1:$FrontendPort"
    }
}

switch ($Action) {
    'status' { Show-Status }

    'stop' {
        Stop-Port $FrontendPort '前端'
        Stop-Port $BackendPort '后端'
        Show-Status
    }

    'start' {
        $backendPid = Get-ListenerPid $BackendPort
        if ($backendPid) {
            Write-Host "[复用] 后端已在 $BackendPort 运行 (pid=$backendPid)"
        } else {
            $backendLog = Join-Path $logDir 'backend.log'
            $backendErr = Join-Path $logDir 'backend.err.log'
            Start-Process pwsh -ArgumentList @(
                '-NoProfile', '-File', (Join-Path $root 'scripts\run_backend.ps1'),
                '-Port', $BackendPort
            ) -WindowStyle Hidden -RedirectStandardOutput $backendLog -RedirectStandardError $backendErr
            if (-not (Wait-Port $BackendPort 30)) {
                throw "后端未能在 30 秒内启动，请查看日志：$backendLog"
            }
            # 端口起来了再确认数据库迁移/健康，避免“端口通但不可用”。
            $healthOk = $false
            for ($i = 0; $i -lt 20; $i++) {
                try {
                    $h = Invoke-WebRequest -Uri "http://127.0.0.1:$BackendPort/api/v1/system/health" -UseBasicParsing -TimeoutSec 3
                    if ($h.StatusCode -eq 200) { $healthOk = $true; break }
                } catch { Start-Sleep -Milliseconds 500 }
            }
            if (-not $healthOk) { throw "后端健康检查失败，请查看日志：$backendLog" }
            Write-Host "[已启动] 后端 ($BackendPort)"
        }

        if (-not (Test-Path (Join-Path $frontend 'dist\index.html'))) {
            Write-Host '[构建] 未找到 dist，先执行前端构建…'
            Push-Location $frontend
            try {
                & npm run build 2>&1 | Tee-Object -FilePath (Join-Path $logDir 'build.log')
            } finally {
                Pop-Location
            }
        }

        $frontendPid = Get-ListenerPid $FrontendPort
        if ($frontendPid) {
            Write-Host "[复用] 前端已在 $FrontendPort 运行 (pid=$frontendPid)"
        } else {
            $previewOut = Join-Path $logDir 'frontend.log'
            $previewErr = Join-Path $logDir 'frontend.err.log'
            Start-Process cmd.exe -ArgumentList @(
                '/c', "npm run preview -- --host 127.0.0.1 --port $FrontendPort"
            ) -WorkingDirectory $frontend -WindowStyle Hidden `
                -RedirectStandardOutput $previewOut -RedirectStandardError $previewErr
            if (-not (Wait-Port $FrontendPort 30)) {
                throw "前端未能在 30 秒内启动，请查看日志：$previewOut"
            }
            Write-Host "[已启动] 前端 ($FrontendPort)"
        }

        Show-Status
        Start-Process "http://127.0.0.1:$FrontendPort"
        Write-Host '服务在后台运行，关闭本窗口不会停止；停止请运行 “停止 RunnerData.cmd”。'
    }
}
