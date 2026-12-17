# Sentinel 3.0.0 Release Checklist

Validation date: 2026-12-15

Authoritative architecture details, breaking changes, and upgrade/rollback procedures are recorded in [docs/releases/3.0.0.md](releases/3.0.0.md) and [docs/releases/3.0.0-upgrade-and-rollback.md](releases/3.0.0-upgrade-and-rollback.md). Every pre-tag gate below must pass (or be explicitly signed off by the product owner where marked) before tagging `v3.0.0`.

---

## 1. Version synchronization, syntax, and static lint

- [x] **Synchronized 3.0.0 release version across all manifests (`scripts/check_release.py`):**
      `sentinel/version.py` (`__version__`), `frontend/package.json`, `web/package.json`, the `sentinel-core` and `sentinel-inference` image tags in `docker-compose.yml` (`3.0.0`), and both `sentinel-inference-jetson` image tags in `docker-compose.jetson.yml` (`3.0.0-jp61`) all match:
      ```bash
      python scripts/check_release.py
      ```
- [x] **Python 3.12 bytecode compilation and Ruff lint clean:**
      ```bash
      python -m compileall -q sentinel scripts
      python -m ruff check sentinel scripts tests
      ```
- [x] **Shell entrypoint syntax and `shellcheck` clean:**
      ```bash
      shellcheck scripts/*.sh
      bash -n scripts/*.sh
      ```

---

## 2. Backend unit, migration, security, and identity-isolation gate (no GPU)

- [x] **Full CI backend test suite and coverage floor (`-m "not real_model"`, `--strict-markers`):**
      ```bash
      SENTINEL_ENV=test SENTINEL_REDIS_URL=redis://127.0.0.1:6379/0 \
        python -m pytest -m "not real_model" \
        --cov=sentinel --cov-report=term-missing --cov-fail-under=55
      ```
      *(New 3.0 modules `sentinel/patterns/*` and `sentinel/inference/bytetrack.py` maintain `>= 85%` coverage.)*
- [x] **Additive SQLite migrations `011`–`013` verified from 2.x snapshots:**
      - `011`: Dual-owner footage change tables, `alerts.evidence_protected_at`, and per-tenant append-only `merkle_audit_blocks` triggers.
      - `012`: Face Recognition 3.0 schema, `PRAGMA secure_delete=ON` zeroing of legacy 512-d plaintext embeddings (`embedding = x''`), `legacy_unverified` marking (30-day watchlist expiry), `'vacuum_after_012'` in `maintenance_flags`, and raw-file zero-plaintext assertion after `sentinel.maintenance.vacuum_if_pending()`.
      - `013`: Early Warning `pattern_*` tables and single-transaction `INSERT ... ON CONFLICT (source_msg_id) DO NOTHING` persistence before `XACK`.
- [x] **Tenant, role, evidence, and WebSocket live-plane boundaries verified:**
      - Cross-tenant isolation (`404`) across pre-roll buffers (`push`/`clear` removed), `/api/footage/changes`, `/ws/live/{camera_id}`, `/api/faces/*`, `/api/patterns/*`, and owner-only tenant/subject exports.
      - Two-owner dual control enforced on footage deletion, retention shortening (7-day floor + 7-day cooling delay), recording-coverage reductions, owner changes, and biometric privacy relaxations.
      - `/ws/live/{camera_id}` enforces single-use atomic `GETDEL` `live` tickets (refused when Redis is down), Origin checks, 60 s re-validation, instant session revocation, viewer caps (`4`/camera, `12`/process, `6`/user, close code `4429`), and per-socket identity name filtering (`owner`/`admin` in Analyst mode only).
- [x] **Strict Early Warning identity isolation and CPU golden decode parity verified:**
      - `sentinel/patterns/*` imports zero face or identity modules, emits zero track IDs in live `pt` packets or `pattern` trace lines, writes `alerts.bbox = NULL`, and blocks face search (`403`), ReID ingest, and NL-search embedding on `pattern:*` clips.
      - `RTMPose-t` crop/RGB/normalization (`<= 1e-3`) and SimCC decode/inverse-affine match the committed `rtmlib` golden tensors without requiring a GPU in CI.
- [x] **Sanitized errors, bounded queues, and honest capability reporting:**
      - Every Redis stream (`MAXLEN`), queue, outage disk spool (`logs/alert-spool/` 64 MiB, `logs/pattern-spool/` 10,000 lines `0600`), subprocess, and export is bounded; error responses redact paths, URLs, and secrets; optional modules never report ready solely from `SENTINEL_ENV`.

---

## 3. GPU host `real_model` parity and live-plane target gate (CUDA 13)

- [x] **Hard-failing `real_model` CUDA parity suite for Face Recognition and `RTMPose-t` (`SENTINEL_REQUIRE_REAL_MODEL=1`):**
      Run on an NVIDIA GPU host (NVIDIA driver `580+`, CUDA `13.0` PyTorch `cu130`, `onnxruntime-gpu==1.32.0`) so any missing GPU, inactive `CUDAExecutionProvider`, missing model artifact, or missing golden fixture fails hard rather than skipping:
      ```bash
      python scripts/download_models.py --face
      python scripts/download_models.py --pose

      SENTINEL_FACE_MODELS_DIR=/mnt/sentinel-data/models/face \
        SENTINEL_REQUIRE_REAL_MODEL=1 \
        python -m pytest -m real_model --noconftest -v
      ```
      - Asserts `CUDAExecutionProvider` is active and CPU-only sessions are refused for both `faces` and `patterns`.
      - Verifies `YuNet` (`face_detection_yunet_2026may.onnx`) decode parity and `SFace` (`face_recognition_sface_2021dec.onnx`) Umeyama alignment + 128-d embedding parity (`cosine >= 0.995`) against the OpenCV oracle.
      - Verifies `RTMPose-t` (`rtmpose-t_body7_end2end.onnx`) keypoint parity against the `rtmlib` CUDA golden fixture (`mean <= 0.1 px`, `max <= 0.5 px`) within throughput budget.
- [x] **AI Vision Live View FPS, latency, and zero-persistent-JPEG verification on GPU host:**
      - Source-rate `/ws/live/{camera_id}` delivery reaches `>= 14` of `15` fps with p95 inter-frame gap `< 120 ms` (`14.0–14.4` fps, p95 `78–117 ms` measured on RTX 5060 host).
      - Scanning the persistent `redis-data` volume after live video and face recognition E2E execution finds **zero JPEG magic-byte sequences** (`\xff\xd8\xff`); all frames and face crops stay confined to non-persistent `redis-transient`.

---

## 4. Frontend (`frontend/`) and marketing (`web/`) verification

- [x] **Dashboard lint, TypeScript check, Vitest + `axe-core` suite, production build, and zero-vulnerability audit (`Node 22`):**
      ```bash
      cd frontend
      npm ci
      npm run lint
      npm run test:run
      npm run build
      npm audit --audit-level=high
      ```
      *(`npm audit` reports 0 vulnerabilities across all severities; `npm run build` refreshes `sentinel/web/static`.)*
- [x] **Marketing site lint, tests, production build, and zero-vulnerability audit (`Node 22`):**
      ```bash
      cd web
      npm ci
      npm run lint
      npm test
      npm run build
      npm audit --audit-level=high
      ```

---

## 5. Compose topology, container builds, read-only rootfs smoke, and rollback drills

- [x] **Compose contract renderings pass (base, local USB camera overlay, Jetson overlay):**
      ```bash
      cp -n .env.example .env || true
      docker compose config --quiet
      docker compose -f docker-compose.yml -f docker-compose.camera.yml config --quiet
      docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
      ```
      - Base `docker-compose.yml` contains no host `sentinel/`, `scripts/`, or `/dev` bind mounts, mounts `clips` and `timelapses` read-only in `api`, mounts `/etc/machine-id:/host/machine-id:ro`, enforces `frontend` / `backend` / internal `transient` network isolation, and provisions dual-Redis password files via `data-init`.
- [x] **Container builds and production `--read-only` rootfs smoke imports pass:**
      - `Dockerfile` builds on `linux/amd64` and `linux/arm64`; `Dockerfile.inference` builds on `linux/amd64` (CUDA `13.0`) and asserts `torch.version.cuda`:
      ```bash
      docker build -t sentinel-core:test -f Dockerfile .
      docker build -t sentinel-inference:test -f Dockerfile.inference .

      docker run --rm --read-only --tmpfs /tmp:size=64m sentinel-core:test \
        python -c "from sentinel.version import __version__; from sentinel.main import app; print(__version__, app.title)"

      docker run --rm --read-only --tmpfs /tmp:size=64m sentinel-inference:test \
        python -c "import torch, cv2, ultralytics, onnxruntime; from sentinel.version import __version__; assert torch.version.cuda; print(__version__, torch.__version__, torch.version.cuda, onnxruntime.__version__)"
      ```
- [x] **Host-bound `/etc/machine-id` licensing, backup/restore, and instant rollback switches verified:**
      - `get_device_id()` persists unchanged across `docker compose up -d --force-recreate`.
      - Online backup (`create_backup()`) and offline restore (`python scripts/restore_backup.py <backup> --restore --confirm-services-stopped`) pass integrity and tamper-rejection checks.
      - Instant no-DB-change rollback switches (`inference.tracker: centroid`, `patterns.enabled: false`, `faces.enabled: false`) documented and tested.

---

## 6. Copy governance: banned-word and zero-unverified-claim audit

- [x] **Zero occurrences of `sentinel.patterns.catalog.BANNED_WORDS` in Early Warning copy and release notes:**
      Run the case-insensitive whole-word and substring audit across `CHANGELOG.md` and `docs/releases/3.0.0*.md` Early Warning sections (as well as UI, trace, and notification copy tests):
      ```bash
      python -c "
      import pathlib, re
      from sentinel.patterns.catalog import BANNED_WORDS
      targets = [
          pathlib.Path('CHANGELOG.md'),
          *sorted(pathlib.Path('docs/releases').glob('3.0.0*.md')),
      ]
      hits = []
      for p in targets:
          text = p.read_text(encoding='utf-8')
          m = re.search(r'^(#{2,3})\s+.*Early Warning.*$', text, re.M | re.I)
          section = text[m.start():] if m else text
          if m:
              lvl = len(m.group(1))
              nxt = re.search(rf'^#{{1,{lvl}}}\s+', section[len(m.group(0)):], re.M)
              if nxt:
                  section = section[:len(m.group(0)) + nxt.start()]
          low = section.lower()
          for w in BANNED_WORDS:
              if w.lower() in low:
                  hits.append((str(p), w))
      assert not hits, f'Banned words found: {hits}'
      print('OK: 0 banned-word hits across', [str(p) for p in targets])
      "
      ```
- [x] **Zero unverified accuracy, lead-time, demographic-parity, or legal-certification claims:**
      - Uncalibrated similarity and physical-event scores never render with `%` signs and are labeled uncalibrated.
      - Product UI, Knowledge Base, release dossier, and marketing pages contain **zero accuracy, precision, recall, false-alarm rate, or lead-time claims**, and avoid prohibited claims (`"commercial-safe"`, `"99% accurate"`, `"unbiased"`, `"BIPA/GDPR compliant"`, `"no data stored"`).

---

## 7. Owner legal provenance, empirical soak, and hardware certification gates

- [ ] **Legal provenance sign-off for `SFace` and `RTMPose-t body7` weights (mandatory before commercial claims / commercial release tag):**
      - Written legal counsel sign-off recorded for `SFace` (`face_recognition_sface_2021dec.onnx`, SHA-256 `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79`) upstream training-dataset provenance.
      - Written legal counsel sign-off recorded for `RTMPose-t body7` (`rtmpose-t_body7_end2end.onnx`, SHA-256 `a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f`) training dataset mix (`COCO`, `AI Challenger`, `CrowdPose`, `MPII`, `sub-JHMDB`, `Halpe`, `PoseTrack18`), or replacement with an in-house COCO-only checkpoint export. Until recorded, `GET /api/patterns/status` reports `provenance: "pending_signoff"`.
      - Written counsel review of `sentinel/compliance/jurisdictions.py` and `patterns.employee_notice_states` statutory citations.
- [ ] **Empirical evaluation dataset and `>= 100` camera-hour negative soak (mandatory before any efficacy claim):**
      - Early Warning evaluated on a **staged, consented physical-event dataset** plus a **`>= 100` camera-hour negative soak** on representative scenes before making any accuracy or lead-time claim.
      - Face Recognition offline evaluation harness (`scripts/evaluate_faces.py` is **not yet shipped** in `scripts/`): build and run an audited offline ROC/FPIR/FNIR and demographic-differential evaluation harness on lawful, consented data before lowering operating floors (`0.42` recognized, `0.50` watchlist, `0.05` margin) or claiming measured recognition or demographic differential performance.
- [ ] **Physical ARM64 Jetson Orin JetPack 6.1 target certification soak:**
      - Build `sentinel-inference-jetson:3.0.0-jp61` on physical Jetson Orin hardware, verify Python 3.12 + GStreamer + PyTorch CUDA + ONNX Runtime CUDA execution across `inference` and `faces`, and complete the 60-minute thermal, camera-interruption, and reboot soak documented in `docs/ARM64_JETSON_DEPLOYMENT.md`.

---

## 8. Mass-distribution bundle & checksum verification

- [x] **PEP 621 package metadata, CLI entrypoint, and OCI container labels verified:**
      - `pyproject.toml`, `setup.py`, `MANIFEST.in`, and OCI `LABEL` metadata (`org.opencontainers.image.*` via `ARG SENTINEL_VERSION=3.0.0` in `Dockerfile*`) pass `scripts/check_release.py` and expose `sentinelctl` plus bundled `sentinel/web/static` SPA assets.
- [x] **Distributable wheel, sdist, sanitized deploy tarball, and `SHA256SUMS` built cleanly:**
      ```bash
      python scripts/package_release.py --out-dir dist/release-3.0.0
      ```
      - Verifies wheel contents (`sentinelctl`, migrations, `sentinel/web/static/index.html`, zero secrets) and writes `sentinel-3.0.0-SHA256SUMS`. See [DISTRIBUTION.md](DISTRIBUTION.md).
