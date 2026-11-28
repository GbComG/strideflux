"""Phase 1 seed：建立 MVP 单用户与身体指标档案。

原则：
- 只创建"用户主体 + 空档案"，不写入任何训练数据；
- 演示用模拟训练必须显式 `--demo-simulated` 且 is_simulated=1，绝不冒充真实数据。

用法：
    python scripts/seed_dev.py                 # 用户 + 档案（幂等）
    python scripts/seed_dev.py --demo-simulated  # 额外写入 3 条已标识的模拟记录
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.activity import Activity  # noqa: E402
from app.repository import users as users_repo  # noqa: E402


def seed_user_without_data(db, user_id: int) -> tuple[str, str]:
    user = users_repo.ensure_default_user(user_id, db, username="runner")
    profile = users_repo.get_profile(user_id, db)
    if profile is None:
        users_repo.upsert_profile(
            user_id,
            db,
            {
                "display_name": "Runner",
                "timezone": "Asia/Shanghai",
                "hr_zone_model": "percent_max",
                "preferred_units": "metric",
                "week_start": 1,
                "exclude_simulated": 1,
            },
        )
        profile_state = "created"
    else:
        profile_state = "exists"
    return ("created" if user is not None else "exists"), profile_state


def seed_simulated_demo(db, user_id: int) -> int:
    existing = db.query(Activity).filter(Activity.user_id == user_id, Activity.is_simulated == 1).count()
    if existing:
        return 0
    base = datetime(2026, 1, 1, 7, 0, tzinfo=UTC)
    created = 0
    for i in range(3):
        started = base + timedelta(days=i)
        distance = 5000.0 + i * 1000
        duration = 1800 + i * 300
        db.add(
            Activity(
                user_id=user_id,
                activity_type="running",
                started_at=started.replace(tzinfo=None),
                tz_offset_min=480,
                duration_s=duration,
                distance_m=distance,
                avg_pace_s_per_km=round(duration / (distance / 1000), 2),
                avg_hr=145 + i,
                max_hr=168 + i,
                title=f"[SIMULATED] Phase1 demo {i + 1}",
                is_simulated=1,
                is_manual_edited=0,
            )
        )
        created += 1
    db.flush()
    return created


def main() -> int:
    parser = argparse.ArgumentParser(description="RunnerData Phase 1 seed")
    parser.add_argument("--demo-simulated", action="store_true", help="额外写入已标识的模拟记录")
    args = parser.parse_args()

    settings = get_settings()
    db = SessionLocal()
    try:
        user_state, profile_state = seed_user_without_data(db, settings.DEFAULT_USER_ID)
        simulated = seed_simulated_demo(db, settings.DEFAULT_USER_ID) if args.demo_simulated else 0
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    print(f"user_id={settings.DEFAULT_USER_ID} 用户={user_state} 档案={profile_state} 模拟记录={simulated}")
    if simulated:
        print("注意：以上记录 is_simulated=1，默认统计与列表会排除，界面必须标注为模拟数据")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
