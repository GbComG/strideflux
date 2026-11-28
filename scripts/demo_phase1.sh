#!/usr/bin/env bash
# RunnerData Phase 1 验收演示脚本（5 分钟复现，D-23）
# 用法：bash scripts/demo_phase1.sh
# 前置：MySQL 可用、backend/.venv 已装依赖、根目录 .env 已配置 DATABASE_URL
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"
EVIDENCE="$ROOT/evidence/phase1"
PY="$BACKEND/.venv/Scripts/python.exe"
[ -f "$PY" ] || PY="$BACKEND/.venv/bin/python"
PORT="${PORT:-8000}"
BASE="http://127.0.0.1:$PORT/api/v1"

mkdir -p "$EVIDENCE"
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1
LOG="$EVIDENCE/demo_phase1_run.log"
: > "$LOG"
say() { echo -e "\n### $*" | tee -a "$LOG"; }

say "0. 环境"
"$PY" -V | tee -a "$LOG"
echo "DATABASE_URL=$(grep -E '^DATABASE_URL=' "$ROOT/.env" 2>/dev/null | sed 's/:[^:@]*@/:***@/')" | tee -a "$LOG"

say "1. 迁移（upgrade head）"
(cd "$BACKEND" && "$PY" -m alembic upgrade head) 2>&1 | tee -a "$LOG"

say "2. seed（用户 + 档案，不写训练数据）"
(cd "$BACKEND" && "$PY" scripts/seed_dev.py) 2>&1 | tee -a "$LOG"

say "3. 启动后端"
(cd "$BACKEND" && "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --log-level warning) &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 40); do
  curl -sf "$BASE/system/health" >/dev/null 2>&1 && break
  sleep 0.5
done

smoke() { # method path [body]
  local method="$1" path="$2" body="${3:-}"
  local out
  if [ -n "$body" ]; then
    out=$(curl -s -w '\n<<HTTP %{http_code}>>' -X "$method" "$BASE$path" -H 'Content-Type: application/json' -d "$body")
  else
    out=$(curl -s -w '\n<<HTTP %{http_code}>>' -X "$method" "$BASE$path")
  fi
  echo "\$ $method $path" | tee -a "$LOG"
  echo "$out" | tee -a "$LOG"
}

say "4. 系统端点"
smoke GET /system/health
smoke GET /system/version

say "5. 训练记录 CRUD（最小实现）"
TITLE="demo run $(date +%H%M%S)"
smoke POST /activities "{\"activity_type\":\"running\",\"started_at\":\"2026-11-15T07:00:00+08:00\",\"duration_s\":1860,\"distance_m\":6000,\"avg_hr\":150,\"max_hr\":171,\"title\":\"$TITLE\"}"
smoke GET "/activities?page=1&page_size=5"
smoke GET "/activities?q=demo"

say "6. 契约占位（未实现，须返回 501 + NOT_IMPLEMENTED）"
smoke GET /analysis/summary

say "7. 契约一致性检查"
(cd "$BACKEND" && "$PY" scripts/check_contracts.py --json "$EVIDENCE/P3_contract_check.json") 2>&1 | tee -a "$LOG"

say "8. 仓储层 user_id 签名扫描"
(cd "$BACKEND" && "$PY" scripts/scan_repository_user_id.py --json "$EVIDENCE/P4_repository_scan.json") 2>&1 | tee -a "$LOG"

say "9. 单元/集成测试"
PYTEST_LOG="$EVIDENCE/P6_pytest_quick.log"
set +e
(cd "$BACKEND" && "$PY" -m pytest -q) > "$PYTEST_LOG" 2>&1
PYTEST_EXIT=$?
set -e
{
  echo "pytest exit=$PYTEST_EXIT"
  grep -E "passed|failed|error" "$PYTEST_LOG" || tail -4 "$PYTEST_LOG"
} | tee -a "$LOG"
[ "$PYTEST_EXIT" -eq 0 ] || { echo "pytest 失败，详见 $PYTEST_LOG" | tee -a "$LOG"; exit "$PYTEST_EXIT"; }

say "完成：证据写入 $LOG"
