"""Owner dual control for changes that can reduce what cameras capture.

Deleting or narrowing zones, switching profiles, schedules, removing cameras,
turning off detect-all, and frame-sampling changes all affect whether evidence
is recorded. Gated endpoints call :func:`gate_coverage_change` right before
they would mutate state. That records an owner change request. Once approved,
the request is replayed through the very same endpoint function with
:data:`APPLYING_APPROVED_CHANGE` set, so validation and side effects stay in one
place.
"""

from __future__ import annotations

import importlib
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from fastapi import Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.user import User

APPLYING_APPROVED_CHANGE: ContextVar[bool] = ContextVar("applying_approved_change", default=False)


@dataclass(frozen=True)
class CoverageOp:
    module: str
    func: str
    body_model: str | None = None
    body_is_list: bool = False
    response_model: str | None = None
    response_is_list: bool = False
    success_status: int = 200
    body_param: str = "body"
    user_param: str = "user"
    session_param: str = "session"


COVERAGE_OPS: dict[str, CoverageOp] = {
    "zone.create": CoverageOp("sentinel.api.zones", "create_zone", "ZoneCreate", response_model="ZoneResponse", success_status=201),
    "zone.update": CoverageOp("sentinel.api.zones", "update_zone", "ZoneUpdate", response_model="ZoneResponse"),
    "zone.delete": CoverageOp("sentinel.api.zones", "delete_zone", success_status=204),
    "profile.update": CoverageOp("sentinel.api.profiles", "update_profile", "ProfileUpdate", response_model="ProfileResponse"),
    "profile.activate": CoverageOp("sentinel.api.profiles", "activate_profile", response_model="ProfileResponse"),
    "profile.apply": CoverageOp("sentinel.api.profiles", "apply_profile", "ProfileApply", response_model="ProfileResponse", success_status=201),
    "profile.replace_zones": CoverageOp("sentinel.api.profiles", "replace_profile_zones", "ProfileZoneReplacement", body_is_list=True),
    "profile.delete": CoverageOp("sentinel.api.profiles", "delete_profile", success_status=204),
    "schedule.create": CoverageOp("sentinel.api.schedules", "create_schedule", "ScheduleCreate", response_model="ScheduleResponse", success_status=201),
    "schedule.update": CoverageOp("sentinel.api.schedules", "update_schedule", "ScheduleUpdate", response_model="ScheduleResponse"),
    "schedule.delete": CoverageOp("sentinel.api.schedules", "delete_schedule", success_status=204),
    "camera.delete": CoverageOp("sentinel.api.cameras", "delete_camera", success_status=204),
    "hotkey.trigger": CoverageOp("sentinel.api.hotkeys", "trigger_hotkey", response_model="HotkeyTriggerResponse"),
    "motion.update_config": CoverageOp(
        "sentinel.api.motion_proposal", "update_motion_config", "UpdateMotionProposalRequest",
        body_param="payload", user_param="current_user", session_param="db",
    ),
    "acoustic.update_config": CoverageOp(
        "sentinel.api.acoustic", "update_acoustic_config", "UpdateAcousticConfigRequest",
        body_param="payload", user_param="current_user", session_param="db",
    ),
    "s3.update_config": CoverageOp(
        "sentinel.api.s3_archive", "update_s3_config", "UpdateS3ConfigRequest",
        body_param="payload", user_param="current_user", session_param="db",
    ),
}


def coverage_body(body: BaseModel | list[BaseModel] | None) -> dict[str, Any]:
    if body is None:
        return {}
    if isinstance(body, list):
        return {"items": [item.model_dump(mode="json") for item in body]}
    return body.model_dump(mode="json", exclude_unset=True)


async def gate_coverage_change(
    session: AsyncSession,
    user: User,
    action: str,
    *,
    target: dict[str, Any],
    body: BaseModel | list[BaseModel] | None = None,
    summary: str = "",
) -> Response | None:
    """Return None to proceed (approved replay), or the response to send."""
    if APPLYING_APPROVED_CHANGE.get():
        return None
    from sentinel.footage.changes import create_change_request
    from sentinel.footage.inline import respond_after_approval

    request = await create_change_request(
        session,
        user,
        action,
        {"target": target, "body": coverage_body(body), "summary": summary},
    )
    await session.commit()
    return await respond_after_approval(session, request)


async def apply_coverage_change(
    session: AsyncSession, request: FootageChangeRequest
) -> dict[str, Any]:
    """Replay an approved coverage change through its endpoint."""
    op = COVERAGE_OPS[request.action]
    module = importlib.import_module(op.module)
    endpoint = getattr(module, op.func)
    from sentinel.footage.changes import approval_user_ids
    from sentinel.footage.policy import active_owner_ids

    # Replay as the requester, or, if they are no longer an owner, as one of
    # the current owners who approved (quorum was re-verified already).
    owners = await active_owner_ids(session, request.tenant_id)
    candidates = [request.requested_by, *reversed(await approval_user_ids(session, request.id))]
    actor_id = next((uid for uid in candidates if uid in owners), None)
    requester = await session.get(User, actor_id) if actor_id else None
    if requester is None:
        raise RuntimeError("No current owner approved this change")
    kwargs: dict[str, Any] = dict(request.params["target"])
    raw_body = request.params.get("body") or {}
    if op.body_model:
        model = getattr(module, op.body_model)
        if op.body_is_list:
            kwargs[op.body_param] = TypeAdapter(list[model]).validate_python(raw_body.get("items", []))
        else:
            kwargs[op.body_param] = model.model_validate(raw_body)
    kwargs[op.user_param] = requester
    kwargs[op.session_param] = session
    token = APPLYING_APPROVED_CHANGE.set(True)
    try:
        result = await endpoint(**kwargs)
    finally:
        APPLYING_APPROVED_CHANGE.reset(token)
    if op.success_status == 204 or isinstance(result, Response):
        payload: Any = None
    elif op.response_model:
        model = getattr(module, op.response_model)
        payload = model.model_validate(result, from_attributes=True).model_dump(mode="json")
    else:
        payload = jsonable_encoder(result)
    return {"response": payload, "status_code": op.success_status}
