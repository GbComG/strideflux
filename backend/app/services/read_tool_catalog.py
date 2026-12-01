"""日常只读工具的本地目录（唯一真相源）。

只放"哪些工具属于哪一类只读能力"，不含任何依赖，避免
``capability_bundle`` ↔ ``adapters`` ↔ ``mcp_owner_approval`` 的循环导入。

标签与用途由本地控制：厂商返回的描述不能改变授权语义。
"""

from __future__ import annotations

#: provider → tool → 能力类目（类目同时是授权包与审批卡片的展示依据）。
DATA_READS: dict[str, dict[str, str]] = {
    "garmin": {
        "get_activities_by_date": "activities",
        "get_activity": "activity_detail",
        "get_activity_splits": "activity_laps",
        "get_activity_fit_data": "activity_samples",
        "get_training_status": "training_status",
        "get_training_load_trend": "training_load",
        "get_sleep_data": "sleep",
        "get_hrv_data": "sleep_hrv",
        "get_lactate_threshold": "lactate_threshold",
        "get_body_battery": "body_battery",
        "get_recovery_time_remaining": "recovery",
    },
    "coros": {
        "querySportRecords": "activities",
        "getActivityDetail": "activity_detail",
        "queryActivityLapData": "activity_laps",
        # 运动流唯一通道：下载 FIT 二进制（与 Garmin 的 get_activity_fit_data 同类目）。
        "downloadActivityFitFiles": "activity_samples",
        "querySleepOverview": "sleep",
        "querySleepHrv": "sleep_hrv",
        "queryFitnessAssessmentOverview": "fitness",
    },
}

__all__ = ["DATA_READS"]
