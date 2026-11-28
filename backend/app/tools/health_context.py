"""Local health evidence and safe metadata for the existing user-triggered sync flow."""

from collections import defaultdict

from sqlalchemy import select

from app.models.source import DataSource, SyncJob
from app.repository.vendor_metrics import list_vendor_metrics
from app.services.recovery_analysis import OBSERVED_FIELDS, get_recovery_service
from app.services.vendor_health import BATTERY_CODES, LTHR, SOURCES, metric_time, threshold_estimates
from app.tools.training_context import covered_dates

# Preserve the original keys when a vendor/source supplies no value.
_LEGACY_FIELDS = (
    "source_type", "local_date", "sleep_total_s", "hrv_nightly_ms", "hrv_rmssd_ms", "hrv_status",
    "hrv_window_end", "sleep_deep_s", "sleep_shallow_s", "sleep_rem_s", "sleep_awake_s",
    "sleep_stage_ratios_pct", "sleep_started_at", "sleep_ended_at",
)


def _sync_options(user_id, db):
    sources = db.execute(select(DataSource.id, DataSource.source_type, DataSource.status, DataSource.is_enabled)
                         .where(DataSource.user_id == user_id, DataSource.source_type.in_(SOURCES))
                         .order_by(DataSource.id).limit(9)).all()
    items = []
    for source in sources[:8]:
        job = db.execute(select(SyncJob.id, SyncJob.status, SyncJob.finished_at, SyncJob.requested_since,
                                SyncJob.requested_until, SyncJob.checkpoint["health"]["issues"].label("health_issues"),
                                SyncJob.error_code, SyncJob.checkpoint["phase"].as_string().label("phase"))
                         .where(SyncJob.user_id == user_id, SyncJob.data_source_id == source.id,
                                SyncJob.checkpoint["scope"].as_string() == "health")
                         .order_by(SyncJob.created_at.desc(), SyncJob.id.desc()).limit(1)).first()
        # Use only stable outcome classes from persisted sync metadata; availability is never probed here.
        recorded_issues = job.health_issues if job and isinstance(job.health_issues, dict) else {}
        reasons = {code for code in recorded_issues.values() if isinstance(code, str)}
        if job and job.error_code:
            reasons.add(job.error_code)
        if source.status == "reauthorization_required":
            action = "reauthorize"
        elif job and job.status == "running" and job.phase == "approval_required":
            action = "confirm_vendor_access"
        elif source.status in {"connecting", "syncing"} or (job and job.status in {"pending", "running"}):
            action = "wait_for_source"
        elif "OWNER_APPROVAL_REQUIRED" in reasons:
            action = "confirm_vendor_access"
        elif source.is_enabled and source.status == "connected":
            action = "user_confirm_health_sync"
        else:
            action = "connect_or_enable"
        items.append({
            "data_source_id": source.id, "source_type": source.source_type,
            "connection_status": source.status, "enabled": bool(source.is_enabled),
            "required_action": action,
            "last_health_job": {
                "job_id": job.id, "status": job.status, "finished_at": metric_time(job.finished_at),
                "requested_since": metric_time(job.requested_since),
                "requested_until": metric_time(job.requested_until),
                "owner_approval_required": ("OWNER_APPROVAL_REQUIRED" in reasons or
                                            (job.status == "running" and job.phase == "approval_required")),
                "tool_unavailable_reported": bool(reasons & {"HEALTH_TOOL_UNAVAILABLE", "HEALTH_NOT_SUPPORTED"}),
            } if job else None,
        })
    return {"items": items, "items_truncated": len(sources) > len(items),
            "status": "configured" if sources else "no_vendor_source",
            "mcp_live_capability": "not_checked", "trigger": "user_confirmed_sync_only"}


def _battery(user_id, db, start, end):
    groups = {}
    for row in list_vendor_metrics(user_id, db, source_type="garmin_mcp", metric_codes=BATTERY_CODES,
                                   start_date=start, end_date=end):
        if row.value_num is None or row.unit != "score":
            continue
        date_key = row.local_date.isoformat()
        key = (date_key, row.data_source_id)
        item = groups.setdefault(key, {"local_date": date_key, "source_type": row.source_type,
                                      "data_source_id": row.data_source_id})
        item[row.metric_code.rsplit(".", 1)[1]] = float(row.value_num)
    return list(groups.values())


def _fitness_snapshots(user_id, db):
    snapshot = SyncJob.checkpoint["coros_fitness_snapshot"]
    rows = db.execute(
        select(SyncJob.data_source_id, SyncJob.finished_at, snapshot.label("assessment"))
        .join(DataSource, DataSource.id == SyncJob.data_source_id)
        .where(SyncJob.user_id == user_id, DataSource.user_id == user_id,
               DataSource.source_type == "coros_mcp", SyncJob.status.in_(("partial", "succeeded")),
               snapshot["date_verified"].as_boolean().is_(False))
        .order_by(SyncJob.finished_at.desc(), SyncJob.id.desc()).limit(8)
    )
    latest = {}
    for row in rows:
        latest.setdefault(row.data_source_id, {
            "source_type": "coros_mcp", "data_source_id": row.data_source_id,
            "synced_at": metric_time(row.finished_at), **row.assessment,
        })
    return list(latest.values())


def read_health_context(user_id, db, *, max_items, observation_offset=0, **query):
    recovery = get_recovery_service().recovery(user_id, db, **query)
    start, end = covered_dates(recovery["range_start_local"], recovery["range_end_local"],
                               custom=recovery["range"] == "custom")
    focus = end.isoformat()
    observations = [row for row in recovery["observations"] if row["local_date"] <= focus]
    estimates = threshold_estimates(user_id, db, start, end)
    groups = defaultdict(list)
    for row in observations:
        groups[row["source_type"]].append(row)
    page_end = max(0, len(observations) - observation_offset)
    page_start = max(0, page_end - min(14, max_items))
    page = observations[page_start:page_end]
    comparisons = {}
    for source, rows in sorted(groups.items()):
        latest = rows[-1]
        today = latest if latest["local_date"] == focus else {}
        comparisons[source] = {
            "days_with_data": len(rows), "latest_date": latest["local_date"],
            "missing_days": (end - start).days + 1 - len(rows),
            "focus_missing_fields": [key for key in OBSERVED_FIELDS if today.get(key) is None],
        }
    # Same date is a comparison point, never a basis to average vendor measurements.
    today_rows = [row for row in observations if row["local_date"] == focus]
    different_values = []
    for field in ("sleep_total_s", "sleep_score", "resting_hr", "hrv_nightly_ms", "hrv_rmssd_ms", "hrv_status"):
        values = {row[field] for row in today_rows if row[field] is not None}
        if len(values) > 1:
            different_values.append(field)
    battery = _battery(user_id, db, start, end)
    fitness = _fitness_snapshots(user_id, db)
    return {
        "data_source": "database", "timezone": recovery["timezone"], "focus_date": focus,
        "range_start_local": recovery["range_start_local"], "range_end_local": recovery["range_end_local"],
        "status": "ok" if observations or estimates or battery or fitness else "no_data",
        "sources": sorted(groups), "coverage_by_source": comparisons,
        "range_missing_fields": [
            key for key in OBSERVED_FIELDS if not any(row[key] is not None for row in observations)
        ],
        "focus_vendor_differences": different_values,
        "observations": [
            {key: value for key, value in row.items() if value is not None or key in _LEGACY_FIELDS}
            for row in page
        ],
        "observations_total": len(observations), "observation_offset": observation_offset,
        "next_observation_offset": observation_offset + len(page) if page_start else None,
        "threshold_hr": [{**row, "bpm": row["value"]} for row in estimates if row["metric_code"] == LTHR],
        "threshold_pace": [{**row, "s_per_km": row["value"]} for row in estimates if row["metric_code"] != LTHR],
        "body_battery": battery[-7:], "body_battery_truncated": len(battery) > 7,
        "undated_fitness_snapshots": fitness,
        "unsupported_or_unverified": ["sleep_period_stress", "dated_vo2max", "recovery_score"],
        "sync_options": _sync_options(user_id, db),
    }
