"""开发库/测试库初始化脚本（幂等）。

用途：创建数据库、应用账号与授权。**不含任何默认密码**——应用账号密码必须显式传入
（`--app-password` 或环境变量 `MYSQL_APP_PASSWORD`），管理员密码用 `--admin-password`
或环境变量 `MYSQL_ADMIN_PASSWORD`；仓库内不保存任何真实密码。

用法（需要 MySQL 管理员账号）：
    python scripts/bootstrap_db.py \
        --admin-user root --admin-password '<ADMIN_PWD>' --host 127.0.0.1 --port 3307 \
        --app-user runnerdata --app-password '<APP_PWD>' \
        --databases runnerdata runnerdata_test

密码通过环境变量或参数传入，避免出现在命令行历史里。
"""

from __future__ import annotations

import argparse
import os

import pymysql


def main() -> int:
    parser = argparse.ArgumentParser(description="RunnerData 数据库初始化")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3306)
    parser.add_argument("--admin-user", default="root")
    parser.add_argument("--admin-password", default=os.environ.get("MYSQL_ADMIN_PASSWORD", ""))
    parser.add_argument("--app-user", default="runnerdata")
    parser.add_argument("--app-password", default=os.environ.get("MYSQL_APP_PASSWORD", ""))
    parser.add_argument("--databases", nargs="+", default=["runnerdata", "runnerdata_test"])
    args = parser.parse_args()

    if not args.app_password:
        parser.error("必须通过 --app-password 或环境变量 MYSQL_APP_PASSWORD 指定应用账号密码（仓库内不保存默认密码）")

    conn = pymysql.connect(
        host=args.host,
        port=args.port,
        user=args.admin_user,
        password=args.admin_password,
        charset="utf8mb4",
        autocommit=True,
    )
    created: list[str] = []
    try:
        with conn.cursor() as cur:
            for db in args.databases:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{db}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
                )
                for host in ("localhost", "%"):
                    cur.execute(f"CREATE USER IF NOT EXISTS %s@%s IDENTIFIED BY %s",
                                (args.app_user, host, args.app_password))
                    cur.execute(f"GRANT ALL PRIVILEGES ON `{db}`.* TO %s@%s", (args.app_user, host))
                created.append(db)
            cur.execute("FLUSH PRIVILEGES")
            cur.execute("SHOW DATABASES")
            databases = [row[0] for row in cur.fetchall()]
    finally:
        conn.close()

    print(f"已确保存在数据库: {', '.join(created)}")
    print(f"服务端现有数据库: {', '.join(databases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
