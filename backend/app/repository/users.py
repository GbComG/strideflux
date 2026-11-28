"""用户、身体指标档案与设置仓储（所有方法首参 user_id）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User, UserProfile, UserSettings


def get_user(user_id: int, db: Session) -> User | None:
    return db.get(User, user_id)


def ensure_default_user(user_id: int, db: Session, username: str = "runner") -> User:
    """MVP 单用户引导：缺失时创建用户主体，不创建任何业务数据。"""
    user = db.get(User, user_id)
    if user is not None:
        return user
    user = User(id=user_id, username=username, is_active=1)
    db.add(user)
    db.flush()
    return user


def get_profile(user_id: int, db: Session) -> UserProfile | None:
    stmt = select(UserProfile).where(UserProfile.user_id == user_id)
    return db.scalars(stmt).one_or_none()


def upsert_profile(user_id: int, db: Session, data: dict) -> UserProfile:
    profile = get_profile(user_id, db)
    if profile is None:
        profile = UserProfile(user_id=user_id)
        db.add(profile)
        db.flush()
    for key, value in data.items():
        if hasattr(profile, key):
            setattr(profile, key, value)
    db.flush()
    return profile


def get_settings(user_id: int, db: Session) -> UserSettings | None:
    stmt = select(UserSettings).where(UserSettings.user_id == user_id)
    return db.scalars(stmt).one_or_none()


def upsert_settings(user_id: int, db: Session, data: dict) -> UserSettings:
    settings = get_settings(user_id, db)
    if settings is None:
        settings = UserSettings(user_id=user_id)
        db.add(settings)
        db.flush()
    for key, value in data.items():
        if hasattr(settings, key):
            setattr(settings, key, value)
    db.flush()
    return settings
