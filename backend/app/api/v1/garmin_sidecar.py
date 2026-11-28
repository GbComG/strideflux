"""Desktop-only Garmin lifecycle controls."""

from typing import Literal
from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.v1.deps import CurrentUser
from app.core.errors import NotImplementedFeatureError

router = APIRouter(prefix="/desktop/garmin-sidecar", tags=["sources"])


class SidecarStatus(BaseModel):
    state: str
    bundled: bool
    upstream_commit: str | None
    last_event: str | None


def _owned(request: Request, user: CurrentUser):
    manager = getattr(request.app.state, "garmin_sidecar", None)
    return manager if manager is not None and manager.owner == user.user_id else None


@router.get("", response_model=SidecarStatus)
def status(request: Request, user: CurrentUser):
    manager = _owned(request, user)
    return manager.status() if manager else SidecarStatus(
        state="not_bundled", bundled=False, upstream_commit=None, last_event=None,
    )


@router.post("/{action}", response_model=SidecarStatus)
def control(action: Literal["authorize", "start", "stop"], request: Request, user: CurrentUser):
    manager = _owned(request, user)
    if manager is None:
        raise NotImplementedFeatureError("Garmin Sidecar 需要桌面运行时")
    if action == "start":
        manager.start()
    elif action == "stop":
        manager.stop()
    else:
        manager.authorize()
    return manager.status()
