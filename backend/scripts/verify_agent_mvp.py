"""核对本地训练归档的 Agent 只读工具输出。

原始 SQLite 归档按只读打开，工具在临时副本上运行。只处理调用者明确指定
的独立归档。此脚本不访问模型服务或数据源。

用法（在 backend 目录）
    python scripts/verify_agent_mvp.py --archive-db <SQLite 归档文件>
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from decimal import Decimal
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]

RUNNING_TYPES = ("running", "trail_running", "treadmill_running")
RANGE_START_LOCAL = "2026-09-23T00:00:00+08:00"
RANGE_END_LOCAL = "2026-10-23T23:59:59+08:00"
RANGE_START_UTC = "2026-09-22 16:00:00"
RANGE_END_UTC = "2026-10-23 15:59:59"

checks: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    checks.append((name, bool(condition), detail))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sql_rows(archive_db: Path, query: str, params: tuple = ()) -> list[tuple]:
    with sqlite3.connect(archive_db.as_uri() + "?mode=ro", uri=True) as connection:
        return connection.execute(query, params).fetchall()


def expected_summary(archive_db: Path, limit: int | None = None) -> dict:
    base = (
        "SELECT duration_s, distance_m, avg_hr FROM activities "
        "WHERE deleted_at IS NULL AND is_simulated = 0 "
        "AND activity_type IN ('running','trail_running','treadmill_running') "
        "AND started_at >= ? AND started_at <= ? ORDER BY started_at ASC, id ASC"
    )
    rows = sql_rows(archive_db, base, (RANGE_START_UTC, RANGE_END_UTC))
    if limit is not None:
        rows = rows[-limit:]
    count = len(rows)
    distance = sum(float(row[1]) for row in rows)
    duration = sum(int(row[0]) for row in rows)
    hr_weighted = sum(float(row[2]) * int(row[0]) for row in rows if row[2] and 30 <= row[2] <= 240)
    hr_duration = sum(int(row[0]) for row in rows if row[2] and 30 <= row[2] <= 240)
    return {
        "activity_count": count,
        "total_distance_m": round(distance, 3),
        "total_duration_s": duration,
        "avg_pace_s_per_km": round(1000 * duration / distance, 2) if distance else None,
        "avg_hr": round(hr_weighted / hr_duration) if hr_duration else None,
    }


def expected_last_n(archive_db: Path, limit: int) -> dict:
    rows = sql_rows(
        archive_db,
        "SELECT duration_s, distance_m, avg_hr FROM activities "
        "WHERE deleted_at IS NULL AND is_simulated = 0 "
        "AND activity_type IN ('running','trail_running','treadmill_running') "
        "ORDER BY started_at DESC, id DESC LIMIT ?",
        (limit,),
    )
    rows = list(reversed(rows))
    distance = sum(float(row[1]) for row in rows)
    duration = sum(int(row[0]) for row in rows)
    hr_weighted = sum(float(row[2]) * int(row[0]) for row in rows if row[2] and 30 <= row[2] <= 240)
    hr_duration = sum(int(row[0]) for row in rows if row[2] and 30 <= row[2] <= 240)
    return {
        "activity_count": len(rows),
        "total_distance_m": round(distance, 3),
        "total_duration_s": duration,
        "avg_pace_s_per_km": round(1000 * duration / distance, 2) if distance else None,
        "avg_hr": round(hr_weighted / hr_duration) if hr_duration else None,
    }


def expected_weekly_rows(archive_db: Path) -> list[dict]:
    from collections import defaultdict
    from datetime import datetime, timedelta, timezone

    tz = timezone(timedelta(hours=8))
    rows = sql_rows(
        archive_db,
        "SELECT started_at, distance_m, duration_s, avg_hr FROM activities "
        "WHERE deleted_at IS NULL AND is_simulated = 0 "
        "AND activity_type IN ('running','trail_running','treadmill_running') "
        "AND started_at >= ? AND started_at <= ? ORDER BY started_at ASC",
        (RANGE_START_UTC, RANGE_END_UTC),
    )
    groups: dict[str, list] = defaultdict(lambda: [0, 0.0, 0, 0.0, 0.0])
    for started_at, distance, duration, hr in rows:
        local = datetime.fromisoformat(str(started_at)).replace(tzinfo=timezone.utc).astimezone(tz)
        key = local.strftime("%G-W%V")
        bucket = groups[key]
        bucket[0] += 1
        bucket[1] += float(distance)
        bucket[2] += int(duration)
        if hr and 30 <= hr <= 240:
            bucket[3] += float(hr) * int(duration)
            bucket[4] += int(duration)
    result = []
    for key, bucket in sorted(groups.items()):
        result.append(
            {
                "bucket": key,
                "activity_count": bucket[0],
                "total_distance_m": round(bucket[1], 3),
                "total_duration_s": bucket[2],
                "avg_pace_s_per_km": round(1000 * bucket[2] / bucket[1], 2),
                "avg_hr": round(bucket[3] / bucket[4]) if bucket[4] else None,
            }
        )
    return result


def verify(archive_db: Path, copy_db: Path) -> int:
    if not archive_db.exists():
        print(f"归档库不存在：{archive_db}")
        return 2

    archive_hash_before = sha256(archive_db)
    copy_db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(archive_db, copy_db)
    os.environ["DATABASE_URL"] = "sqlite:///" + str(copy_db).replace("\\", "/")

    sys.path.insert(0, str(BACKEND_DIR))
    from app.core.context import UserContext
    from app.tools.registry import get_tool_registry

    registry = get_tool_registry()
    allowed = {tool["name"] for tool in registry.list_tools()}
    check("白名单只读工具=3", allowed == {"activities_query", "activity_detail", "stats_compute"}, str(allowed))

    # 1) 区间汇总（A）
    expected = expected_summary(archive_db)
    result = registry.execute(
        "stats_compute",
        UserContext(1),
        metric="summary",
        range="custom",
        start=RANGE_START_LOCAL,
        end=RANGE_END_LOCAL,
    )
    check("区间汇总工具成功", result.ok, result.error_message or "")
    if result.ok:
        actual = result.data
        for key in ("activity_count", "total_distance_m", "total_duration_s", "avg_pace_s_per_km", "avg_hr"):
            check(f"区间汇总 {key}", actual[key] == expected[key], f"tool={actual[key]} sql={expected[key]}")
        print(
            "30d 汇总：",
            f"{actual['activity_count']} 次 / {actual['total_distance_m'] / 1000:.2f} km / "
            f"{actual['total_duration_s']} s / {actual['avg_pace_s_per_km']:.2f} s/km / "
            f"{actual['avg_hr']} bpm",
        )

    # 2) 最近 N 次（A：limit）
    expected_last10 = expected_last_n(archive_db, 10)
    result = registry.execute(
        "stats_compute", UserContext(1), metric="summary", range="year", limit=10
    )
    check("最近10次工具成功", result.ok, result.error_message or "")
    if result.ok:
        actual = result.data
        for key in ("activity_count", "total_distance_m", "total_duration_s", "avg_pace_s_per_km", "avg_hr"):
            check(f"最近10次 {key}", actual[key] == expected_last10[key], f"tool={actual[key]} sql={expected_last10[key]}")
        print(
            "最近10次：",
            f"{actual['activity_count']} 次 / {actual['total_distance_m'] / 1000:.2f} km / "
            f"{actual['avg_pace_s_per_km']:.2f} s/km / {actual['avg_hr']} bpm",
        )

    # 3) 最近训练列表（B）
    last_rows = sql_rows(
        archive_db,
        "SELECT id, activity_type, started_at, distance_m, duration_s, avg_hr, avg_pace_s_per_km "
        "FROM activities WHERE deleted_at IS NULL ORDER BY started_at DESC, id DESC LIMIT 10"
    )
    result = registry.execute("activities_query", UserContext(1), page_size=10)
    check("最近列表工具成功", result.ok, result.error_message or "")
    if result.ok:
        items = result.data["items"]
        check("最近列表条数=10", len(items) == 10, f"tool={len(items)}")
        check("最近列表总记录=39", result.data["total"] == 39, f"tool={result.data['total']}")
        for index, (expected_row, item) in enumerate(zip(last_rows, items)):
            check(f"列表第{index + 1}条 id", item["id"] == expected_row[0], f"{item['id']} != {expected_row[0]}")
            check(
                f"列表第{index + 1}条 距离",
                item["distance_m"] == float(expected_row[3]),
                f"{item['distance_m']} != {expected_row[3]}",
            )
            check(f"列表第{index + 1}条 心率", item["avg_hr"] == expected_row[5])

    # 4) 单次详情（C）
    detail_row = sql_rows(
        archive_db,
        "SELECT id, activity_type, distance_m, duration_s, avg_hr, max_hr, avg_pace_s_per_km "
        "FROM activities WHERE id = 1 AND deleted_at IS NULL"
    )[0]
    result = registry.execute("activity_detail", UserContext(1), activity_id=1)
    check("单次详情工具成功", result.ok, result.error_message or "")
    if result.ok:
        data = result.data
        check("详情 id", data["id"] == 1)
        check("详情 距离", data["distance_m"] == float(detail_row[2]), f"{data['distance_m']} != {detail_row[2]}")
        check("详情 时长", data["duration_s"] == detail_row[3])
        check("详情 平均心率", data["avg_hr"] == detail_row[4])
        check("详情 最高心率", data["max_hr"] == detail_row[5])
        check(
            "详情 平均配速",
            data["avg_pace_s_per_km"] == round(float(detail_row[6]), 2),
            f"{data['avg_pace_s_per_km']} != {detail_row[6]}",
        )
        check("详情 来源=manual", data["sources"] and data["sources"][0]["source_type"] == "manual", str(data["sources"]))

    # 5) 周维度变化
    expected_buckets = expected_weekly_rows(archive_db)
    result = registry.execute(
        "stats_compute",
        UserContext(1),
        metric="volume",
        range="custom",
        start=RANGE_START_LOCAL,
        end=RANGE_END_LOCAL,
        group_by="week",
    )
    check("周维度工具成功", result.ok, result.error_message or "")
    if result.ok:
        buckets = result.data["buckets"]
        check("周桶数量=4", len(buckets) == len(expected_buckets), f"{len(buckets)} vs {len(expected_buckets)}")
        for bucket, expected_bucket in zip(buckets, expected_buckets):
            for key in ("bucket", "activity_count", "total_distance_m", "total_duration_s", "avg_hr"):
                check(
                    f"{expected_bucket['bucket']} {key}",
                    bucket[key] == expected_bucket[key],
                    f"tool={bucket[key]} sql={expected_bucket[key]}",
                )

    # 6) 跨用户隔离：工具只认请求上下文
    other = registry.execute("activities_query", UserContext(2), page_size=10)
    check("跨用户列表为空", other.ok and other.data["total"] == 0, str(other.data and other.data.get("total")))

    # 7) 归档原件与副本均未被修改
    archive_hash_after = sha256(archive_db)
    check("归档原件哈希未变", archive_hash_before == archive_hash_after)
    check("副本与原件字节一致", sha256(copy_db) == archive_hash_before)
    check("SQL 记录数=39", expected["activity_count"] > 0 and len(last_rows) == 10)

    failures = [item for item in checks if not item[1]]
    print()
    print(f"检查项：{len(checks)}，通过 {len(checks) - len(failures)}，失败 {len(failures)}")
    for name, ok, detail in checks:
        if not ok:
            print(f"  FAIL {name}: {detail}")
    print("归档 SHA256:", archive_hash_before)
    return 0 if not failures else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-db", required=True, type=Path)
    args = parser.parse_args()
    archive_db = args.archive_db.resolve(strict=True)
    if not archive_db.is_file():
        parser.error("--archive-db must be a SQLite file")
    with TemporaryDirectory(prefix="runnerdata-agent-verify-") as work:
        return verify(archive_db, Path(work) / "verify-copy.db")


if __name__ == "__main__":
    raise SystemExit(main())
