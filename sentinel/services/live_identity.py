"""Per-socket identity presentation for the AI Vision live view.

The faces service publishes face packets that carry only an ``identity_id``;
names never transit Redis. The live relay resolves names here, per socket,
and only for sessions allowed to see them (owner/admin in Analyst mode).
Everyone else sees "Known" / "New".
"""

from __future__ import annotations

from collections.abc import Iterable

NAMES_ALLOWED_ROLES = frozenset({"owner", "admin"})
NAMES_MODE = "analyst"

# Face status values published by the faces service (t: "f").
FACE_STATUSES = frozenset({"matching", "known", "new", "enrolled", "uncertain", "lowq", "none"})
FACE_BANDS = frozenset({"strong", "possible", "weak"})


def names_allowed(role: str, mode: str) -> bool:
    """Return True when a socket may receive identity names."""
    return role in NAMES_ALLOWED_ROLES and mode == NAMES_MODE


def generic_identity_label(status: str) -> str | None:
    """Name-free label shown to viewers, Guard and Cinematic displays."""
    if status == "known":
        return "Known"
    if status in {"new", "enrolled"}:
        return "New"
    return None


async def resolve_identity_names(tenant_id: int, ids: Iterable[int], session=None) -> dict[int, str]:
    """Return display names for ``ids`` within ``tenant_id`` (owner/admin displays only).

    Only identities of ``tenant_id`` are returned. Provisional (auto-enrolled,
    unverified) identities are labelled as such. Uses ``session`` when given,
    otherwise a short-lived session on the configured database.
    """
    wanted = {int(i) for i in ids}
    if not wanted:
        return {}
    from sqlalchemy import select  # noqa: PLC0415

    from sentinel.models.face import KnownFace  # noqa: PLC0415

    async def query(db) -> dict[int, str]:
        rows = (
            await db.execute(
                select(KnownFace.id, KnownFace.name, KnownFace.provisional).where(
                    KnownFace.tenant_id == tenant_id, KnownFace.id.in_(wanted)
                )
            )
        ).all()
        return {
            face_id: (f"{name} (auto-enrolled, unverified)" if provisional else name)
            for face_id, name, provisional in rows
        }

    if session is not None:
        return await query(session)
    from sentinel.models.base import get_session  # noqa: PLC0415

    async for db in get_session(_engine()):
        return await query(db)
    return {}


_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from sentinel.config import load_config  # noqa: PLC0415
        from sentinel.models.base import get_engine  # noqa: PLC0415

        _ENGINE = get_engine(load_config().database.url)
    return _ENGINE


IDENTITY_PLACEHOLDER = "{identity}"


async def present_trace_entries(
    entries: list[dict],
    *,
    tenant_id: int,
    role: str,
    mode: str,
    session=None,
) -> list[dict]:
    """Apply the per-session identity policy to model-trace entries.

    Face lines are written with an ``{identity}`` placeholder and an
    ``identity_id`` in their data. Owner/admin sessions in Analyst mode see
    the resolved name; everyone else sees "Known"/"New". ``identity_id`` and
    any upstream ``name`` field are removed for sessions that may not see
    names.
    """
    allowed = names_allowed(role, mode)
    ids = {
        entry["data"]["identity_id"]
        for entry in entries
        if isinstance(entry.get("data"), dict)
        and isinstance(entry["data"].get("identity_id"), int)
    }
    names = await resolve_identity_names(tenant_id, ids, session=session) if (allowed and ids) else {}
    for entry in entries:
        data = entry.get("data")
        if not isinstance(data, dict):
            if IDENTITY_PLACEHOLDER in entry.get("message", ""):
                entry["message"] = entry["message"].replace(IDENTITY_PLACEHOLDER, "person")
            continue
        data.pop("name", None)
        identity_id = data.get("identity_id")
        label = generic_identity_label(str(data.get("st", ""))) or "person"
        if allowed and isinstance(identity_id, int):
            label = names.get(identity_id) or label
        else:
            data.pop("identity_id", None)
        entry["message"] = entry.get("message", "").replace(IDENTITY_PLACEHOLDER, label)
    return entries
