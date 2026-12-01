"""同步窗口解析：把"每次回溯 30 天"改成"从上次完整成功的水位续跑"。

设计要点（任务书 §7.2 / §7.3）：

- **三种模式**
  - ``auto``（默认，日常增量）：起点 = 上次**完整成功**任务的水位 − 重叠窗口；
    没有成功水位时退化为首次同步的固定回看天数。
  - ``full``（首次/重建）：起点 = 显式 ``since``，否则 Provider 可用起始日，否则固定回看天数。
  - ``backfill``（手动历史补齐）：必须显式 ``since``，``until`` 可省；**不与日常同步混用**。
- **重叠窗口**：默认 24 小时，用于吸收 Provider 延迟与跨零点活动；按 Provider 可调。
- **覆盖范围**：Provider 实际可用的最早日期（``coverage_start``）会作为下界钳制，
  避免把"历史范围外的正常空结果"误判成故障。
- 该模块是纯函数，不碰数据库、不发请求，便于单元测试与跨 Provider 复用。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

SYNC_MODES = ("auto", "full", "backfill")

#: 日常增量与上一水位之间保留的重叠窗口（吸收厂商侧入库延迟）。
DEFAULT_OVERLAP = timedelta(hours=24)

#: 首次同步/无水位时的默认回看天数（与历史默认窗口保持一致）。
FIRST_SYNC_LOOKBACK_DAYS = 30


class WindowError(ValueError):
    """窗口参数不合法（由调用方转成 422/校验错误）。"""


@dataclass(frozen=True, slots=True)
class SyncWindow:
    """一次同步实际使用的查询窗口。"""

    mode: str
    since: datetime
    until: datetime
    reason: str
    overlap_seconds: int
    limited_by_coverage: bool
    first_sync: bool

    @property
    def days(self) -> float:
        return (self.until - self.since).total_seconds() / 86400

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "since": self.since.replace(tzinfo=None).isoformat(timespec="seconds"),
            "until": self.until.replace(tzinfo=None).isoformat(timespec="seconds"),
            "reason": self.reason,
            "overlap_seconds": self.overlap_seconds,
            "limited_by_coverage": self.limited_by_coverage,
            "first_sync": self.first_sync,
        }


def normalize_mode(mode: str | None, *, requested_since: datetime | None, full: bool) -> str:
    """把请求映射成三种模式之一；未知模式直接拒绝，不做猜测。"""
    if mode:
        mode = mode.strip().lower()
        if mode not in SYNC_MODES:
            raise WindowError(f"未知同步模式：{mode}（可选 {', '.join(SYNC_MODES)}）")
        if mode == "backfill" and requested_since is None:
            raise WindowError("历史补齐必须给出 since")
        return mode
    if full:
        return "full"
    if requested_since is not None:
        return "backfill"
    return "auto"


def resolve_window(
    *,
    mode: str,
    now: datetime,
    requested_since: datetime | None = None,
    requested_until: datetime | None = None,
    last_success_until: datetime | None = None,
    coverage_start: datetime | None = None,
    overlap: timedelta = DEFAULT_OVERLAP,
    lookback_days: int = FIRST_SYNC_LOOKBACK_DAYS,
) -> SyncWindow:
    """计算本次查询窗口。

    ``now`` / ``last_success_until`` / ``coverage_start`` 均按 naive UTC 传入（与 ``sync_jobs`` 落库口径一致）。
    """
    if mode not in SYNC_MODES:
        raise WindowError(f"未知同步模式：{mode}")

    until = requested_until or now
    first_sync = False
    reason = ""
    limited = False

    if mode == "backfill":
        if requested_since is None:
            raise WindowError("历史补齐必须给出 since")
        since = requested_since
        reason = "explicit_backfill"
    elif mode == "full":
        if requested_since is not None:
            since = requested_since
            reason = "explicit_full"
        elif coverage_start is not None:
            since = coverage_start
            reason = "coverage_start"
        else:
            since = until - timedelta(days=lookback_days)
            reason = "lookback"
    else:  # auto
        if last_success_until is not None:
            since = last_success_until - overlap
            reason = "last_success_minus_overlap"
        elif coverage_start is not None:
            since = coverage_start
            reason = "coverage_start"
            first_sync = True
        else:
            since = until - timedelta(days=lookback_days)
            reason = "lookback"
            first_sync = True

    if (coverage_start is not None and since < coverage_start
            and reason not in {"explicit_full", "explicit_backfill"}):
        # 记录下来的 coverage_start 只是**默认下界**（由历史窗口推得，可能不准）。
        # 用户显式给出的区间是权威的：否则一旦这个默认值写错了，更早的历史就再也补不回来。
        since = coverage_start
        limited = True

    if since > until:
        raise WindowError("同步起点晚于终点：请检查 since/until")

    return SyncWindow(
        mode=mode,
        since=since,
        until=until,
        reason=reason,
        overlap_seconds=int(overlap.total_seconds()),
        limited_by_coverage=limited,
        first_sync=first_sync,
    )


def next_watermark(*, until: datetime | None, status: str) -> datetime | None:
    """任务结束后可安全推进的水位。

    只有 ``succeeded`` 才推进：``partial``/``failed`` 说明窗口内存在未完成的数据，
    推进水位会让这批数据永久漏掉；此时保留旧水位，交给下次重试。
    """
    if until is None or status != "succeeded":
        return None
    return until


def is_empty_success(*, fetched: int, created: int, updated: int, status: str) -> bool:
    """「正常没有新增数据」判定：必须是成功状态且没有任何写入。"""
    return status == "succeeded" and fetched >= 0 and created == 0 and updated == 0


__all__ = [
    "DEFAULT_OVERLAP",
    "FIRST_SYNC_LOOKBACK_DAYS",
    "SYNC_MODES",
    "SyncWindow",
    "WindowError",
    "is_empty_success",
    "next_watermark",
    "normalize_mode",
    "resolve_window",
]
