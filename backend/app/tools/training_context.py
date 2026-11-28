"""Owner-scoped training and plan context for the Agent's bounded recovery query."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.errors import ValidationAppError
from app.repository import training_plans as plans
from app.repository.analysis import activity_window_sources
from app.services.analysis import RUNNING_ACTIVITY_TYPES, _resolve_period, resolve_user_timezone
from app.services.load_service import LoadSourceAmbiguity, get_load
from app.services.training_load_analysis import get_training_load_service
from app.services.training_plan_progress import read_week_progress
from app.services.training_plans import get_training_plan
from app.services.vendor_health import metric_time


def covered_dates(start_local: str, end_local: str, *, custom: bool) -> tuple[date, date]:
    """Convert a half-open activity interval to an inclusive interval of local dates."""
    end = datetime.fromisoformat(end_local)
    last = end.date() - timedelta(days=custom and end.time() == time.min)
    return date.fromisoformat(start_local[:10]), last


def _plan_context(user_id: int, db: Session, day: date) -> dict:
    matches = plans.plans_on_date(user_id, db, day, limit=2)
    if len(matches) != 1:
        return {"status": "no_active_plan" if not matches else "multiple_active_plans",
                "local_date": day.isoformat(), "items": [], "week_progress": None}
    plan = get_training_plan(user_id, db, matches[0].id)
    week = next((item for item in plan.weeks if item.week_start <= day <= item.week_end), None)
    progress = read_week_progress(user_id, db, plan.id, week.week_index) if week else None
    completion = {item.session_id: item for item in progress.sessions} if progress else {}
    sessions = [item for item in week.sessions if item.session_date == day] if week else []
    items = [
        {
            "session_id": item.id, "local_date": day.isoformat(), "session_type": item.session_type,
            "target_distance_m": item.target_distance_m, "target_duration_s": item.target_duration_s,
            "target_pace_s_per_km": item.target_pace_s_per_km, "target_hr_zone": item.target_hr_zone,
            "status": completion[item.id].status, "matched_activity_id": completion[item.id].matched_activity_id,
            "activity_available": completion[item.id].activity_available,
        }
        for item in sessions[:7]
    ]
    return {
        "status": "ok" if items else "no_session_on_date",
        "source_type": "user_training_plan", "plan_id": plan.id, "plan_version": plan.version,
        "local_date": day.isoformat(), "items": items, "items_total": len(sessions),
        "items_truncated": len(items) < len(sessions),
        "week_progress": progress.model_dump(mode="json", exclude={"sessions"}) if progress else None,
    }


def _garmin_load(user_id: int, db: Session, start: date, end: date) -> dict:
    try:
        result = get_load(user_id, db, start_date=start, end_date=end)
    except LoadSourceAmbiguity:
        return {"status": "source_ambiguity", "items": [], "focus_date_present": False}
    return {
        "status": result.status, "days_with_data": len(result.days),
        "latest_date": result.days[-1].date.isoformat() if result.days else None,
        "focus_date_present": bool(result.days and result.days[-1].date == end),
        "missing_reason": result.missing_reason, "items_truncated": len(result.days) > 7,
        "items": [
            {
                "local_date": item.date.isoformat(), "source_type": item.source_type,
                "data_source_id": item.data_source_id, "acute_load": item.acute_load,
                "chronic_load": item.chronic_load, "load_ratio": item.load_ratio,
                "acwr_status": item.acwr_status, "units": item.units, "missing_fields": list(item.missing_fields),
                "fetched_at": metric_time(item.fetched_at),
            }
            for item in result.days[-7:]
        ],
    }


def read_training_context(user_id: int, db: Session, **query) -> dict:
    zone = ZoneInfo(resolve_user_timezone(user_id, db))
    period = _resolve_period(tz=zone, **{key: value for key, value in query.items() if key != "include_simulated"})
    start, end = covered_dates(period.start_local.isoformat(), period.end_local.isoformat(),
                               custom=period.key == "custom")
    if (end - start).days >= 90:
        raise ValidationAppError("训练上下文范围最多覆盖 90 个本地日")
    # Freeze the shared analysis to the same resolved interval used for dated vendor and plan queries.
    load = get_training_load_service().training_load(
        user_id, db, range_key="custom", start=period.start_utc, end=period.end_utc,
        as_of=period.as_of_utc, include_simulated=False,
    )
    sources = activity_window_sources(
        user_id, db, start=period.start_utc, end=period.end_utc,
        activity_types=RUNNING_ACTIVITY_TYPES,
    )
    weeks = []
    for item in load["weeks"][-5:]:
        weeks.append({key: item[key] for key in (
            "week_start_local", "partial", "load_au", "activity_count", "measured_count",
            "approximate_count", "uncomputable_count", "chronic_complete", "reason_codes",
        )})
    return {
        "timezone": zone.key, "range_start_local": period.start_local.isoformat(),
        "range_end_local": period.end_local.isoformat(), "focus_date": end.isoformat(),
        "partial_period": period.partial, "activity_sources": sources,
        "trimp": {"algorithm_version": load["algorithm_version"], "summary": load["summary"],
                  "weeks": weeks, "weeks_truncated": len(load["weeks"]) > len(weeks)},
        "garmin_load": _garmin_load(user_id, db, start, end),
        "plan": _plan_context(user_id, db, end),
        "unsupported_metrics": ["tsb", "recovery_score"],
    }
