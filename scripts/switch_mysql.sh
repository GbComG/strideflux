#!/usr/bin/env bash
# 把项目数据库从「开发实例」切到任意 MySQL 实例，并跑完整验收。
#
# 用法：
#   bash scripts/switch_mysql.sh --host 127.0.0.1 --port 3306 \
#        --user root --password '<ROOT_PASSWORD>'            # 用 root 直连
#   bash scripts/switch_mysql.sh --host 127.0.0.1 --port 3306 \
#        --user runnerdata --password 'RunnerData_Dev_2026'  # 用专用账号（先跑 grant_system_mysql.sql）
#
# 可选：--skip-tests / --no-seed
# 结果：改写 .env 的 DATABASE_URL → 建库授权 → 迁移 → seed → 契约检查 → 测试，全过程写 evidence/phase1/P9_switch_mysql.log
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"
EVIDENCE="$ROOT/evidence/phase1"
PY="$BACKEND/.venv/Scripts/python.exe"
[ -f "$PY" ] || PY="$BACKEND/.venv/bin/python"
mkdir -p "$EVIDENCE"
LOG="$EVIDENCE/P9_switch_mysql.log"
export PYTHONIOENCODING=utf-8 PYTHONUTF8=1

HOST=127.0.0.1
PORT=3306
USER_NAME=root
PASSWORD=""
SKIP_TESTS=0
DO_SEED=1

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --user) USER_NAME="$2"; shift 2 ;;
    --password) PASSWORD="$2"; shift 2 ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    --no-seed) DO_SEED=0; shift ;;
    *) echo "未知参数: $1"; exit 2 ;;
  esac
done

: > "$LOG"
say() { echo -e "\n### $*" | tee -a "$LOG"; }

say "0. 目标实例 $USER_NAME@$HOST:$PORT"
URL="mysql+pymysql://$USER_NAME:$PASSWORD@$HOST:$PORT/runnerdata?charset=utf8mb4"

say "1. 连通性检查"
MYSQL_PWD="$PASSWORD" mysql -h "$HOST" -P "$PORT" -u "$USER_NAME" --connect-timeout=8 \
  -e "select version(), @@port, current_user();" 2>&1 | tee -a "$LOG"

say "2. 建库 + 授权（需要管理员权限；用非 root 账号时会失败并提示先跑 grant_system_mysql.sql）"
set +e
(cd "$BACKEND" && MYSQL_ADMIN_PASSWORD="$PASSWORD" "$PY" scripts/bootstrap_db.py \
  --host "$HOST" --port "$PORT" --admin-user "$USER_NAME" --admin-password "$PASSWORD" \
  --app-user "$USER_NAME" --app-password "$PASSWORD") 2>&1 | tee -a "$LOG"
BOOTSTRAP_EXIT=${PIPESTATUS[0]}
set -e
if [ "$BOOTSTRAP_EXIT" -ne 0 ]; then
  echo "！！建库/授权失败：若使用非 root 账号，请先以管理员身份执行 scripts/grant_system_mysql.sql" | tee -a "$LOG"
  exit "$BOOTSTRAP_EXIT"
fi

say "3. 改写 .env 的 DATABASE_URL"
"$PY" - "$ROOT/.env" "$URL" <<'PY'
import re, sys
path, url = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
if re.search(r"(?m)^DATABASE_URL=", text):
    text = re.sub(r"(?m)^DATABASE_URL=.*$", lambda _: f"DATABASE_URL={url}", text)
else:
    text += f"\nDATABASE_URL={url}\n"
open(path, "w", encoding="utf-8").write(text)
masked = re.sub(r"://([^:]+):[^@]*@", r"://\1:***@", url)
print(f".env 已更新: DATABASE_URL={masked}")
PY
grep -E '^DATABASE_URL=' "$ROOT/.env" | sed -E 's#://([^:]+):[^@]*@#://\1:***@#' | tee -a "$LOG"

say "4. 迁移"
(cd "$BACKEND" && "$PY" -m alembic upgrade head) 2>&1 | tee -a "$LOG"

if [ "$DO_SEED" -eq 1 ]; then
  say "5. seed（用户 + 空档案，不写训练数据）"
  (cd "$BACKEND" && "$PY" scripts/seed_dev.py) 2>&1 | tee -a "$LOG"
fi

say "6. 契约一致性检查"
(cd "$BACKEND" && "$PY" scripts/check_contracts.py --json "$EVIDENCE/P3_contract_check.json") 2>&1 | tail -12 | tee -a "$LOG"

if [ "$SKIP_TESTS" -eq 0 ]; then
  say "7. 测试（使用 runnerdata_test 库）"
  (cd "$BACKEND" && "$PY" -m pytest -q) 2>&1 | tail -3 | tee -a "$LOG"
fi

say "完成：数据库已切到 $USER_NAME@$HOST:$PORT，证据写入 $LOG"
