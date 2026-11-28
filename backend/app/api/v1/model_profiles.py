"""Model library and global default API."""

from fastapi import APIRouter, Response

from app.api.v1.deps import CurrentUser, DbSession
from app.repository import model_profiles as repo
from app.schemas.model_profile import DefaultProfileUpdate, ProfileCreate, ProfileLibrary, ProfileOut, ProfilePatch
from app.schemas.user import LlmConnectionTestResult
from app.services import model_profiles as service

router = APIRouter(prefix="/settings/model-profiles", tags=["settings"])


@router.get("", response_model=ProfileLibrary)
def list_model_profiles(user: CurrentUser, db: DbSession) -> ProfileLibrary:
    items = repo.list_profiles(user.user_id, db)
    default = repo.route(user.user_id, db, "system")
    return ProfileLibrary(
        profiles=[service.profile_out(item) for item in items],
        default_profile_id=default.profile_id if default else None,
    )


@router.post("", response_model=ProfileOut, status_code=201)
def create_model_profile(user: CurrentUser, db: DbSession, payload: ProfileCreate) -> ProfileOut:
    return service.profile_out(service.create(user.user_id, db, payload))


@router.put("/default", status_code=204)
def select_default_model(user: CurrentUser, db: DbSession, payload: DefaultProfileUpdate) -> Response:
    service.set_default(user.user_id, db, payload.profile_id)
    return Response(status_code=204)


@router.get("/{profile_id}", response_model=ProfileOut)
def get_model_profile(user: CurrentUser, db: DbSession, profile_id: int) -> ProfileOut:
    return service.profile_out(service.profile_or_404(user.user_id, db, profile_id))


@router.patch("/{profile_id}", response_model=ProfileOut)
def patch_model_profile(user: CurrentUser, db: DbSession, profile_id: int, payload: ProfilePatch) -> ProfileOut:
    return service.profile_out(service.edit(user.user_id, db, profile_id, payload))


@router.delete("/{profile_id}", status_code=204)
def delete_model_profile(user: CurrentUser, db: DbSession, profile_id: int) -> Response:
    service.delete(user.user_id, db, profile_id)
    return Response(status_code=204)


@router.post("/{profile_id}/test", response_model=LlmConnectionTestResult)
def test_model_profile(user: CurrentUser, db: DbSession, profile_id: int) -> LlmConnectionTestResult:
    return LlmConnectionTestResult(**service.test_connection(user.user_id, db, profile_id).as_dict())
