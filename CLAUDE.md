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
- **All 313+ backend tests must pass before any commit.**
- **Zero TypeScript errors before any commit.**

### Zero Deferral Policy
- **Every issue found MUST be fixed immediately.** No exceptions. No "noted for later." No "deferred to planned work." No "low priority, skip for now."
- This applies to ALL severity levels: CRITICAL, HIGH, MEDIUM, LOW, and INFO. Every single one gets fixed in the same session it was found.
- Review agents, automated cron reviews, and manual reviews all follow this rule identically.
- If an issue is found, the agent MUST write the fix, verify it passes tests, and deploy it — in that same run.
- "Noting" an issue without fixing it is a failure. The review is not complete until the fix count equals the issue count.
- If a fix requires an architectural decision, make the best decision and implement it. Do not punt to a human unless the fix would break production.

### Leave It Better Than You Found It
- **If the state of anything you touch is the same or worse than when you found it, you failed.** Every interaction with the codebase, every review, every fix, every deployment must leave the project measurably better than before.
- This means: fewer bugs, better performance, tighter security, cleaner code, more tests, better documentation. Pick at least one.
- Never leave code in the same condition. If you read a file and spot something wrong — even if it wasn't part of your task — fix it.
- This is the success metric: before vs. after. If after is not better, the work was a failure.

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
