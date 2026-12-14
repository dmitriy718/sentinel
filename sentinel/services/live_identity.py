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


async def resolve_identity_names(tenant_id: int, ids: Iterable[int]) -> dict[int, str]:
    """Return display names for ``ids`` within ``tenant_id``.

    This is the single integration point for the faces service: it must only
    return identities that belong to ``tenant_id`` and are visible to
    owner/admin sessions. Until the faces identity store is installed there
    are no identities, so the mapping is empty and callers fall back to the
    name-free labels.
    """
    del tenant_id, ids
    return {}


IDENTITY_PLACEHOLDER = "{identity}"


async def present_trace_entries(
    entries: list[dict],
    *,
    tenant_id: int,
    role: str,
    mode: str,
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
    names = await resolve_identity_names(tenant_id, ids) if (allowed and ids) else {}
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
