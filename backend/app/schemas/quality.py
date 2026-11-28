"""数据质量报告响应模型（`GET /data/quality`）。

契约只声明 200 返回"质量报告"，字段在此定稿并保持最小集：
只输出计数与时间范围，不输出推断性结论。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class QualityTypeCount(BaseModel):
    activity_type: str
    count: int


class QualityReportOut(BaseModel):
    total: int
    missing_avg_hr: int
    missing_max_hr: int
    invalid_hr: int
    zero_distance: int
    first_started_at: datetime | None = None
    last_started_at: datetime | None = None
    by_type: list[QualityTypeCount] = []


__all__ = ["QualityReportOut", "QualityTypeCount"]
