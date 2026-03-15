# Sentinel by Horizon — Development Standards

## Project Overview
Sentinel by Horizon is an edge AI surveillance and business analytics platform running on NVIDIA Jetson Orin Nano. It serves small-to-medium businesses with real-time camera monitoring, intelligent alerting, people counting, parking management, and smart search — all processed locally with zero cloud dependency.

- **Product**: Sentinel by Horizon
- **Parent Company**: Horizon Services
- **Version**: 1.0.0
- **Stack**: FastAPI (Python 3.13) backend, React 19 + TypeScript + Tailwind frontend, SQLite, Redis, Celery, NGINX

## Non-Negotiable Rules

### Code Quality
- **Always commit after changing the codebase.** No uncommitted work left hanging.
- **Always verify code after writing it.** Run `tsc -b --noEmit` and `npm run build` for frontend. Run `pytest` for backend. Every time. No exceptions.
- **If any bugs are found, fix immediately.** We do not "save for later" or defer. We do not create TODOs for known bugs. Fix it now.
- **We never skip tests or lower standards to pass.** No `# type: ignore`, no `@pytest.mark.skip` without a documented, temporary reason. No `--no-verify` on git hooks.
- **No cheating.** No mock data pretending to be real, no hardcoded returns, no `pass` in exception handlers, no silent swallows of errors.
- **All 127+ backend tests must pass before any commit.**
- **Zero TypeScript errors before any commit.**

### Version Management
- Follow semantic versioning: MAJOR.MINOR.PATCH
- Update version in: `sentinel/main.py` (FastAPI app + health endpoint), `frontend/package.json`, `CHANGELOG.md`
- Every feature or significant change increments the version appropriately
- Tag releases in git when deploying

### Documentation
- **All features must have documentation.** No feature ships without corresponding entries in both the customer knowledge base and the internal support manual.
- Update CHANGELOG.md with every version bump
- Keep the knowledge base in `docs/knowledge-base/` (customer) and `docs/internal/` (Horizon staff)

### Error Handling
- **100% uptime is the goal.** The system must never crash on recoverable errors.
- All errors must be caught, logged with full context, and gracefully handled
- Critical errors trigger notifications to both the customer contact AND support@horizonsvc.com
- Never let an unhandled exception take down the API — the global exception handler catches everything
- Fallback behavior: if a non-critical subsystem fails (e.g., notifications, analytics), the core surveillance pipeline continues uninterrupted

### Deployment
- Always deploy to Jetson after committing
- Verify the API health check responds after every deployment
- Static files go to `/opt/sentinel/static/` on the Jetson
- Python files go to `/opt/sentinel/sentinel/`
- Restart `sentinel-api` service after deploying backend changes

### Git Practices
- Commit messages: clear, descriptive, present tense
- Always include Co-Authored-By for AI-assisted commits
- Push to `origin/main` after every commit
- Never force push to main

## Architecture Quick Reference
- **Backend**: `/sentinel/` — FastAPI app in `main.py`, routes in `api/`, models in `models/`
- **Frontend**: `/frontend/src/` — React SPA, `@/` path alias, Tailwind CSS
- **Config**: `/config/sentinel.yaml` with `SENTINEL_*` env var overrides
- **Notifications**: Celery tasks via Redis, channels: email/telegram/sms/whatsapp
- **Inference**: YOLOv8 on TensorRT, results published to Redis `sentinel:alerts`
- **Auth**: JWT tokens derived from device machine-id, bcrypt passwords
