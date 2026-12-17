# Contributing to Sentinel

Thank you for your interest in Sentinel by Horizon! Contributions across inference engineering, computer vision math, cryptography, sensor adapters, frontend UX, and documentation are welcome.

## Development Environment

Prerequisites:
- Python **3.12** (`requirements-core.txt` / `requirements-dev.txt`, and `requirements-inference.txt` on NVIDIA CUDA hosts)
- Node.js **22+** (for `frontend/` dashboard and `web/` landing site)
- NVIDIA GPU + CUDA 13.0 drivers (`580+`) or Jetson JetPack `6.1` for live GPU / `real_model` suites

```bash
# Backend checks (CPU-safe unit & API integration tests)
python -m ruff check sentinel scripts tests
python scripts/check_release.py
SENTINEL_ENV=test python -m pytest -m "not real_model"

# Frontend dashboard
cd frontend && npm run lint && npm run test:run && npm run build
```

## Non-Negotiable Architecture Rules

1. **No CPU fallback for neural inference:** Detector, pose, face, depth, and ST-GCN runtime paths must require `CUDAExecutionProvider` / CUDA tensors (`require_gpu()`, `ensure_gpu_session()`).
2. **Strict Identity Isolation:** Modules in `sentinel/patterns/`, `sentinel/risk/`, `sentinel/provenance/`, `sentinel/federated/`, `sentinel/services/edge_vlm.py`, and `sentinel/services/crosscam_predictor.py` must never import `sentinel.faces.*` or persist raw track IDs/crops.
3. **Calm-by-Default Design:** Never emit transient alerts or periodic log chatter—route multi-modal state transitions through `QuietCoalescer`.
4. **Dual-Owner Evidence Integrity:** Any destructive operation on finalized footage requires dual-owner governance and append-only audit trail preservation.
5. **TDD First:** Every new feature or bug fix requires a failing test first (`RED -> GREEN -> verified E2E`).

## Submitting a Pull Request

1. Fork the repo and create a descriptive branch off `main`.
2. Ensure `ruff check`, `pytest`, `npm run lint`, and `npm run test:run` pass locally.
3. Fill out the [Pull Request Template](.github/PULL_REQUEST_TEMPLATE.md).
