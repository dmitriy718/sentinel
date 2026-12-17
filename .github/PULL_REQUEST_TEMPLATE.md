## Summary
Describe what changed and which capability or issue it resolves.

## Verification Checklist
- [ ] New or updated automated tests follow TDD and pass (`SENTINEL_ENV=test pytest -m "not real_model"`)
- [ ] Lint passes (`ruff check sentinel scripts tests`)
- [ ] Identity isolation preserved (`patterns/`, `risk/`, `provenance/`, `federated/` have zero `sentinel.faces` imports)
- [ ] Release version alignment passes (`python scripts/check_release.py`)
- [ ] Documentation links verified (`0` broken links)
