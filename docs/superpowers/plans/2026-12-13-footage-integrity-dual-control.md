# Footage Integrity and Owner Dual Control Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make footage immutable to users; owner-only changes with two-owner sign-off executed by the worker; hardened retention and audit chain.

**Architecture:** New `sentinel/footage/` package (policy, change requests, executor). API endpoints create requests (202); alert worker executes approved requests and retention. Merkle chain records every footage event. systemd makes clip storage read-only for the API.

**Tech Stack:** Python 3.14, FastAPI, SQLAlchemy async, SQLite, pytest; React/Vite dashboard.

**Spec:** `docs/superpowers/specs/2026-12-13-footage-integrity-dual-control-design.md`

## Global Constraints
- Owners only: `role == "owner"`; admin and platform admin cannot request/approve.
- Approvals: 1 if ≤1 active owner else 2 distinct; requester is first approval; 72h expiry.
- Retention floor 7 days; decrease delay 7 days.
- Migrations additive, idempotent, transactional (version "011").

## Review Focus
- Same owner approving twice must not reach quorum → test in Task 1.
- Owner demoted/deactivated between approval and execution → executor refuses (Task 2).
- Cross-tenant approve/list → 404 (Task 1).
- Retention with tampered mtime but recent date folder → file kept (Task 4).
- Clip-saving re-enable / retention increase stay immediate (Task 3).

---

### Task 1: Policy, models, change-request service, API
**Files:** Create `sentinel/models/footage_change.py`, `sentinel/footage/__init__.py`, `sentinel/footage/policy.py`, `sentinel/footage/changes.py`, `sentinel/api/footage_changes.py`; modify `sentinel/models/__init__.py`, `sentinel/main.py`, `sentinel/migrations/runner.py`; test `tests/test_footage_changes.py`.
**Produces:** `is_footage_owner(user) -> bool`; `async create_change_request(session, user, action, params) -> FootageChangeRequest`; `async approve_change_request(session, user, request_id)`; `reject_…`, `cancel_…`; `serialize_change_request(req) -> dict`; `change_request_response(req) -> JSONResponse(202)`.
- Tests: single owner request auto-approved; two owners → pending until second owner approves; same owner approving twice → 409; admin/viewer/platform-admin → 403; cross-tenant → 404; expired → 409; reject terminal.

### Task 2: Executor in worker
**Files:** Create `sentinel/footage/executor.py`, `sentinel/footage/actions.py` (wipe moved from privacy.py); modify `sentinel/alert_worker.py`; test `tests/test_footage_executor.py`.
**Produces:** `async run_due_footage_changes(engine, config, now=None) -> int`.
- Tests: approved retention decrease not applied before 7 days, applied after; demoted approver → failed; wipe executes and keeps AuditLog; incident delete executes; expired marking.

### Task 3: Route endpoints through requests
Modify settings (retention/clip-saving), privacy delete-all, incidents delete, cameras purge, s3 reclaim, admin save-clips (enable only), admin config push min 7. Tests updated in existing files.

### Task 4: Forgery holes + chain + retention hardening
Remove preroll push/clear, trust/sign → sign/alert/{id}, remove chain/record, receipt no-write; chain unique per tenant, triggers, genesis verify, `commit` flag; finalize_clip appends `footage.sealed`; retention rules; recorder chmod 0440; faces_dir.

### Task 5: systemd, dashboard, docs, version 2.4.0
`ReadOnlyPaths` in API unit; Settings UI pending panel; CHANGELOG, `docs/releases/2.4.0.md`; version bump; rebuild static assets.

### Task 6: Full verification + review + PR (stacked on PR #1).
