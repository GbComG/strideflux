"""T10-C：训练指标 28 天窗口与用户 Profile 时区专项测试。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from app.core.errors import ValidationAppError
from app.models.user import UserProfile
from app.services import sync as sync_module
from app.services.sync import _training_window


def _set_timezone(db, tz: str) -> None:
    profile = db.query(UserProfile).filter(UserProfile.user_id == 1).one_or_none()
    if profile is None:
        profile = UserProfile(user_id=1)
        db.add(profile)
    profile.timezone = tz
    db.commit()


@pytest.mark.parametrize("tz,utc_ts,expected_end", [
    # UTC 仍是 11/23，但上海已经是 11/24 00:30。
    ("Asia/Shanghai", datetime(2026, 11, 23, 16, 30), date(2026, 11, 24)),
    # UTC 已到 11/24，但洛杉矶仍是 11/23 20:00。
    ("America/Los_Angeles", datetime(2026, 11, 24, 4, 0), date(2026, 11, 23)),
    # 上海白天，两个口径同日。
    ("Asia/Shanghai", datetime(2026, 11, 23, 4, 0), date(2026, 11, 23)),
])
def test_default_window_uses_profile_local_date(db, seeded_user, monkeypatch, tz, utc_ts, expected_end):
    _set_timezone(db, tz)
    monkeypatch.setattr(sync_module, "_utcnow", lambda: utc_ts)
    start, end = _training_window(1, db)
    assert end == expected_end
    assert (end - start).days == 27  # 含首尾共 28 天


@pytest.mark.parametrize("tz,end_day", [
    ("Asia/Shanghai", date(2026, 5, 31)),
    ("Asia/Shanghai", date(2026, 12, 31)),
    ("Asia/Shanghai", date(2028, 2, 29)),
])
def test_month_year_and_leap_day_boundaries(db, seeded_user, monkeypatch, tz, end_day):
    _set_timezone(db, tz)
    monkeypatch.setattr(
        sync_module, "_utcnow",
        lambda: datetime(end_day.year, end_day.month, end_day.day, 4, 0),
    )
    start, end = _training_window(1, db)
    assert end == end_day
    assert (end - start).days == 27


def test_month_end_crosses_into_previous_month(db, seeded_user, monkeypatch):
    _set_timezone(db, "Asia/Shanghai")
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2026, 5, 31, 4, 0))
    start, end = _training_window(1, db)
    assert (start, end) == (date(2026, 5, 4), date(2026, 5, 31))


def test_year_end_crosses_into_previous_year(db, seeded_user, monkeypatch):
    _set_timezone(db, "Asia/Shanghai")
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2026, 12, 31, 4, 0))
    start, end = _training_window(1, db)
    assert (start, end) == (date(2026, 12, 4), date(2026, 12, 31))


def test_leap_day_window(db, seeded_user, monkeypatch):
    _set_timezone(db, "Asia/Shanghai")
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2028, 2, 29, 4, 0))
    start, end = _training_window(1, db)
    assert (start, end) == (date(2028, 2, 2), date(2028, 2, 29))


def test_dst_boundary_uses_local_calendar_date(db, seeded_user, monkeypatch):
    _set_timezone(db, "America/New_York")
    # 2026-03-08 02:00 EST -> 03:00 EDT；午夜前仍是 3/7。
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2026, 3, 8, 4, 30))
    assert _training_window(1, db)[1] == date(2026, 3, 7)
    monkeypatch.setattr(sync_module, "_utcnow", lambda: datetime(2026, 3, 8, 5, 30))
    assert _training_window(1, db)[1] == date(2026, 3, 8)


def test_explicit_aware_until_is_converted_to_profile_timezone(db, seeded_user):
    _set_timezone(db, "America/Los_Angeles")
    until = datetime(2026, 11, 24, 0, 30, tzinfo=timezone(timedelta(hours=8)))
    start, end = _training_window(1, db, until)
    assert (start, end) == (date(2026, 10, 27), date(2026, 11, 23))


def test_naive_until_keeps_legacy_date_semantics(db, seeded_user):
    _set_timezone(db, "Asia/Shanghai")
    until = datetime(2026, 11, 23, 23, 30)
    assert _training_window(1, db, until)[1] == date(2026, 11, 23)


def test_invalid_profile_timezone_is_rejected(db, seeded_user):
    _set_timezone(db, "Mars/Olympus")
    with pytest.raises(ValidationAppError):
        _training_window(1, db)
