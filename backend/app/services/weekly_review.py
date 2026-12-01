"""周复盘生成：WF-C（周期复盘）的服务层实现。

原则：
- **不复制统计公式**：全部数值来自既有 `AnalysisService`（与 API / Agent 工具同一入口），
  复盘只负责组织与渲染；
- **不编造**：缺数据的日期明确写"无记录"；没有有效计划就说明无法做计划对比；
- 产物落盘到 ``reviews/weekly/<ISO 周>.md``（+ 同名 JSON），由 ``TrainingAssets`` 负责安全写入。

工具化后 Agent 可以：取数 → 生成复盘草稿 → 用户确认 → 归档。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.schemas.activity import ActivityQuery
from app.services.activities import get_activity_service
from app.services.analysis import (
    RUNNING_ACTIVITY_TYPES,
    get_analysis_service,
    resolve_user_timezone,
)
from app.services.training_assets import AssetError, TrainingAssets

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _week_bounds(day: date, tz: ZoneInfo) -> tuple[date, datetime, datetime]:
    monday = day - timedelta(days=day.weekday())
    start_local = datetime.combine(monday, time.min, tzinfo=tz)
    end_local = datetime.combine(monday + timedelta(days=7), time.min, tzinfo=tz) - timedelta(seconds=1)
    return monday, start_local.astimezone(UTC), end_local.astimezone(UTC)


def _pace(seconds: float | None) -> str:
    if not seconds:
        return "—"
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}/km"


def render_weekly_review(*, week_id: str, week_start: date, summary: dict,
                         days: dict[int, list[dict]], previous: dict | None,
                         other_count: int = 0) -> str:
    """把已算好的数据渲染成 Markdown（纯函数，便于测试）。"""
    lines = [f"# {week_id} 周复盘（{week_start.isoformat()} 起）", ""]
    if other_count:
        lines.append(f"> 本周另有 {other_count} 次非跑步活动（徒步/力量等），不计入下方跑量统计。")
        lines.append("")

    count = summary.get("activity_count") or 0
    distance_km = (summary.get("total_distance_m") or 0) / 1000
    lines.append("## 一、本周汇总")
    lines.append("")
    if not count:
        lines.append("本周没有训练记录。")
    else:
        lines += [
            "| 指标 | 数值 |",
            "|---|---|",
            f"| 跑步次数 | {count} |",
            f"| 总距离 | {distance_km:.2f} km |",
            f"| 有效时长 | {summary.get('total_duration_s') or 0} s |",
            f"| 加权平均配速 | {_pace(summary.get('avg_pace_s_per_km'))} |",
            f"| 加权平均心率 | {summary.get('avg_hr') if summary.get('avg_hr') is not None else '—'} bpm |",
            f"| 心率覆盖率 | {round((summary.get('hr_coverage') or 0) * 100)}% |",
        ]
        if summary.get("status") and summary["status"] != "complete":
            lines.append(f"| 数据完整性 | {summary['status']}（{', '.join(summary.get('reason_codes') or []) or '—'}） |")

    lines += ["", "## 二、逐日明细", ""]
    if not count:
        lines.append("—")
    for index in range(7):
        items = days.get(index) or []
        if not items:
            lines.append(f"- {WEEKDAYS[index]}：无记录")
            continue
        for item in items:
            pace = _pace(item.get("avg_pace_s_per_km"))
            hr = item.get("avg_hr")
            hr_text = f"{hr} bpm" if hr is not None else "无心率"
            lines.append(f"- {WEEKDAYS[index]}：{item['distance_km']:.2f} km · {pace} · {hr_text}")

    lines += ["", "## 三、与前一周对比", ""]
    if previous and previous.get("activity_count"):
        prev_km = (previous.get("total_distance_m") or 0) / 1000
        delta = distance_km - prev_km
        pct = (delta / prev_km * 100) if prev_km else None
        text = f"前一周 {previous['activity_count']} 次 / {prev_km:.2f} km"
        if pct is not None:
            text += f"；本周变化 {delta:+.2f} km（{pct:+.0f}%）"
        lines.append(text)
        if pct is not None and pct > 15:
            lines.append("")
            lines.append("> 跑量增幅超过 15%，按规则应压回或说明原因。")
    else:
        lines.append("前一周没有可比记录。")

    lines += ["", "## 四、说明", "",
              "- 数值来自本地训练库的共享统计服务，未做任何估算或补全。",
              "- 计划对比尚未接入：当前计划以 JSON 资产为准，需在计划生效后再做「计划 vs 实际」。",
              ""]
    return "\n".join(lines)


def generate_weekly_review(user_id: int, db: Session, assets: TrainingAssets,
                           *, day: date | None = None) -> dict:
    """生成并落盘一次周复盘，返回复盘标识、路径与正文。"""
    tz = ZoneInfo(resolve_user_timezone(user_id, db))
    target = day or datetime.now(tz).date()
    monday, start_utc, end_utc = _week_bounds(target, tz)
    iso = monday.isocalendar()
    week_id = f"{iso.year}-W{iso.week:02d}"

    service = get_analysis_service()
    summary = service.summary(user_id, db, range_key="custom",
                              start=start_utc.isoformat(), end=end_utc.isoformat())
    prev_start = monday - timedelta(days=7)
    _, prev_start_utc, prev_end_utc = _week_bounds(prev_start, tz)
    previous = service.summary(user_id, db, range_key="custom",
                               start=prev_start_utc.isoformat(), end=prev_end_utc.isoformat())

    rows, _total = get_activity_service().list(
        user_id, db,
        ActivityQuery(start=start_utc.isoformat(), end=end_utc.isoformat(), page_size=50),
    )
    days: dict[int, list[dict]] = {}
    other_count = 0
    for row in rows:
        # 口径必须和 summary() 一致：只统计跑步类型。
        # 否则"明细逐条相加"会包含徒步/力量训练，和头部的跑量对不上（历史 20.61 vs 36.62 km）。
        if row.activity_type not in RUNNING_ACTIVITY_TYPES:
            other_count += 1
            continue
        started = row.started_at.replace(tzinfo=UTC).astimezone(tz)
        distance_m = float(row.distance_m or 0)
        pace = None
        duration = float(row.moving_duration_s or row.duration_s or 0)
        if distance_m > 0 and duration > 0:
            pace = 1000 * duration / distance_m
        days.setdefault(started.weekday(), []).append({
            "distance_km": distance_m / 1000,
            "avg_pace_s_per_km": pace,
            "avg_hr": row.avg_hr,
        })

    markdown = render_weekly_review(week_id=week_id, week_start=monday, summary=summary,
                                    days=days, previous=previous, other_count=other_count)
    try:
        path = assets.save_review("weekly", week_id, markdown, {
            "week_id": week_id, "week_start": monday.isoformat(),
            "summary": {key: summary.get(key) for key in (
                "activity_count", "total_distance_m", "total_duration_s",
                "avg_pace_s_per_km", "avg_hr", "hr_coverage", "status")},
            "previous": {key: previous.get(key) for key in (
                "activity_count", "total_distance_m", "avg_pace_s_per_km")},
        })
    except AssetError as exc:  # pragma: no cover - 仅防御
        raise AssetError(f"周复盘落盘失败：{exc}") from exc
    return {"week_id": week_id, "path": str(path), "markdown": markdown,
            "activity_count": summary.get("activity_count") or 0}


__all__ = ["WEEKDAYS", "generate_weekly_review", "render_weekly_review"]


def render_monthly_review(*, month_id: str, summary: dict, weeks: list[dict]) -> str:
    """月度复盘：月汇总 + 按周分解（数据全部来自共享统计服务）。"""
    distance_km = (summary.get("total_distance_m") or 0) / 1000
    lines = [f"# {month_id} 月度复盘", "", "## 一、本月汇总", ""]
    if not summary.get("activity_count"):
        lines.append("本月没有训练记录。")
    else:
        lines += [
            "| 指标 | 数值 |",
            "|---|---|",
            f"| 跑步次数 | {summary.get('activity_count')} |",
            f"| 总距离 | {distance_km:.2f} km |",
            f"| 有效时长 | {summary.get('total_duration_s') or 0} s |",
            f"| 加权平均配速 | {_pace(summary.get('avg_pace_s_per_km'))} |",
            f"| 加权平均心率 | {summary.get('avg_hr') if summary.get('avg_hr') is not None else '—'} bpm |",
        ]
    lines += ["", "## 二、按周分解", ""]
    if not weeks:
        lines.append("—")
    else:
        lines += ["| 周 | 次数 | 距离 | 加权配速 |", "|---|---|---|---|"]
        for item in weeks:
            km = (item.get("total_distance_m") or 0) / 1000
            lines.append(f"| {item.get('label')} | {item.get('activity_count') or 0} | {km:.2f} km "
                         f"| {_pace(item.get('avg_pace_s_per_km'))} |")
    lines += ["", "## 三、说明", "",
              "- 数值来自本地训练库的共享统计服务，未做估算或补全。",
              "- 周期（cycle）复盘需要明确的周期边界，暂未提供自动生成。",
              ""]
    return "\n".join(lines)


def generate_monthly_review(user_id: int, db: Session, assets: TrainingAssets, *, month: str) -> dict:
    """生成并落盘某月复盘（``month`` 形如 ``2026-11``）。"""
    import re as _re

    if not _re.match(r"^\d{4}-\d{2}$", month or ""):
        raise AssetError("月份格式必须是 YYYY-MM")
    year, month_no = int(month[:4]), int(month[5:])
    tz = ZoneInfo(resolve_user_timezone(user_id, db))
    start_local = datetime(year, month_no, 1, tzinfo=tz)
    end_local = datetime(year + (month_no == 12), (month_no % 12) + 1, 1, tzinfo=tz) - timedelta(seconds=1)
    start_utc = start_local.astimezone(UTC)
    end_utc = end_local.astimezone(UTC)
    service = get_analysis_service()
    summary = service.summary(user_id, db, range_key="custom",
                              start=start_utc.isoformat(), end=end_utc.isoformat())
    volume = service.volume(user_id, db, range_key="custom", start=start_utc.isoformat(),
                            end=end_utc.isoformat(), group_by="week")
    weeks = [{"label": bucket.get("bucket"), "activity_count": bucket.get("activity_count"),
              "total_distance_m": bucket.get("total_distance_m"),
              "avg_pace_s_per_km": bucket.get("avg_pace_s_per_km")}
             for bucket in (volume.get("buckets") or [])]
    markdown = render_monthly_review(month_id=month, summary=summary, weeks=weeks)
    path = assets.save_review("monthly", month, markdown, {"month": month,
                                                           "summary": summary.get("activity_count")})
    return {"month": month, "path": str(path), "markdown": markdown}


__all__ = ["WEEKDAYS", "generate_monthly_review", "generate_weekly_review",
           "render_monthly_review", "render_weekly_review"]
