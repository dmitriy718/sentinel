"""Dual-Ascent Lagrangian Value-of-Information (VoI) Scheduler and Bandit Head.

At each inference cycle ``k``, given effective GPU millisecond budget
``C_budget = min(C_mode, C_NVML(T_GPU, P_W))``, each camera ``c`` has marginal
Value-of-Information over actions ``a_c in {0 (skip), 1 (detect), 2 (detect+pose)}``:

    V_c(a_c) = (w_k * H_kin,c + w_e * sigma_epi,c + w_z * R_zone,c
                + w_age * age_c + M_pin * 1{active_alert_c}) * phi(a_c)

with ``phi(0) = 0 < phi(1) = 1 < phi(2) = 1 + beta_pose`` and ``M_pin = 1e4``
pinning active emergencies (``STAGE_CRITICAL``, ``STAGE_WELFARE``, or active
alert recording). Dual-Ascent updates the shadow price ``lambda_k >= 0``:

    a_c* = argmax_a [V_c(a) - lambda_k * cost(a)]
    lambda_{k+1} = max(0, lambda_k + eta_lambda * (sum_c cost(a_c*) - C_budget))

Executes vectorized on ``cuda:0`` in ``< 0.15 ms`` when CUDA is active, with an
identical deterministic fallback for headless unit tests. Optionally incorporates
bounded utility residuals from a ``< 1 MB`` ORT ``CUDAExecutionProvider``
contextual-bandit head (``voi_router_fp16.onnx``, ``disable_cpu_ep_fallback=1``)
while preserving the hard ``M_pin`` safety pin.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from sentinel.gpu_runtime.vram_ledger import (
    SLOT_RISK_FORENSIC_ORT,
    VRAMLedger,
    get_default_vram_ledger,
)
from sentinel.inference.ort_cuda import create_cuda_session, ensure_gpu_session

logger = logging.getLogger("sentinel.gpu_runtime.voi_scheduler")

ACTION_SKIP = 0
ACTION_DETECT = 1
ACTION_DETECT_POSE_BURST = 2
ACTIONS = (ACTION_SKIP, ACTION_DETECT, ACTION_DETECT_POSE_BURST)
ACTION_LABELS: dict[int, str] = {
    ACTION_SKIP: "skip",
    ACTION_DETECT: "detect",
    ACTION_DETECT_POSE_BURST: "detect_pose_burst",
}

M_PIN = 1e4
PINNED_STAGES = frozenset({"critical", "welfare"})
BANDIT_BUCKET_SIZE = 16
MAX_BANDIT_MODEL_BYTES = 1024 * 1024  # < 1 MB invariant

VOI_SCHEDULE_REDIS_KEY = "sentinel:gpu_runtime:voi_schedule"
VOI_SCHEDULE_REDIS_TTL_S = 15
VOI_TRAJECTORIES_REDIS_KEY = "sentinel:gpu_runtime:voi_trajectories"
VOI_TRAJECTORIES_REDIS_TTL_S = 300

TRAJECTORY_FIELDS: tuple[str, ...] = (
    "kinematic_entropy",
    "epistemic_sd",
    "zone_risk",
    "nvml_headroom",
    "action_a",
    "gpu_ms",
    "alert_info_gain",
)


@dataclass(frozen=True)
class CameraVoIInput:
    """Non-biometric per-camera scheduling state for one VoI cycle."""

    camera_id: int
    kinematic_entropy: float = 0.0
    epistemic_sd: float = 0.0
    zone_risk: float = 0.0
    active_alert: bool = False
    stage: str | None = None
    idle_seconds: float | None = None

    @property
    def is_pinned(self) -> bool:
        return bool(self.active_alert) or (
            self.stage is not None and str(self.stage).lower() in PINNED_STAGES
        )


@dataclass(frozen=True)
class VoIScheduleResult:
    """Decision emitted by one Dual-Ascent Lagrangian VoI step."""

    actions: dict[int, int]
    pinned_cameras: list[int]
    lambda_shadow_price: float
    budget_ms: float
    total_cost_ms: float
    nvml_headroom: float
    solve_ms: float
    bandit_active: bool
    device: str
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "actions": {str(cid): int(act) for cid, act in self.actions.items()},
            "action_names": {
                str(cid): ACTION_LABELS.get(int(act), "skip")
                for cid, act in self.actions.items()
            },
            "pinned_cameras": list(self.pinned_cameras),
            "lambda_shadow_price": round(self.lambda_shadow_price, 6),
            "budget_ms": round(self.budget_ms, 3),
            "total_cost_ms": round(self.total_cost_ms, 3),
            "nvml_headroom": round(self.nvml_headroom, 4),
            "solve_ms": round(self.solve_ms, 4),
            "bandit_active": self.bandit_active,
            "device": self.device,
            "updated_at": self.updated_at,
        }


def read_camera_epistemic_sd(
    camera_id: int,
    *,
    transient_redis: Any = None,
    pattern_stage: Any = None,
) -> float:
    """Read per-camera ``epistemic_sd`` without hard coupling to sibling modules."""
    cam = int(camera_id)
    if pattern_stage is not None:
        attr = getattr(pattern_stage, "camera_epistemic_sd", None)
        try:
            if callable(attr):
                val = attr(cam)
                if val is not None and math.isfinite(float(val)):
                    return max(0.0, float(val))
            elif isinstance(attr, Mapping):
                raw_val = attr.get(cam, attr.get(str(cam)))
                if raw_val is not None and math.isfinite(float(raw_val)):
                    return max(0.0, float(raw_val))
        except Exception:
            pass

    if transient_redis is not None:
        key = f"sentinel:risk:camera:{cam}"
        try:
            raw = transient_redis.get(key)
            if raw is not None:
                text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
                text = text.strip()
                if text.startswith("{"):
                    parsed = json.loads(text)
                    cand = parsed.get("epistemic_sd", parsed.get("sigma_epi", 0.0))
                else:
                    cand = float(text)
                val = float(cand)
                if math.isfinite(val):
                    return max(0.0, val)
        except Exception:
            pass
    return 0.0


class VoiBanditIntegrityError(RuntimeError, ValueError):
    """Raised when a VoI bandit ONNX artifact is missing or fails SHA-256 verification."""


def verify_voi_bandit_artifact(model_path: Path | str) -> str:
    """Verify pinned ``.sha256`` and/or ``.manifest.json`` digest before loading ONNX."""
    target = Path(model_path)
    if not target.is_file():
        raise FileNotFoundError(f"VoI bandit ONNX model not found: {target}")
    actual = hashlib.sha256(target.read_bytes()).hexdigest()

    sha_candidates = (
        target.with_suffix(f"{target.suffix}.sha256"),
        target.with_suffix(".sha256"),
    )
    manifest_candidates = (
        target.with_suffix(".manifest.json"),
        target.with_suffix(f"{target.suffix}.manifest.json"),
    )

    verified_any = False
    for sha_file in sha_candidates:
        if sha_file.is_file():
            parts = sha_file.read_text(encoding="utf-8").strip().split()
            if not parts:
                raise VoiBanditIntegrityError(f"Empty SHA-256 sidecar: {sha_file}")
            expected = parts[0].lower()
            if not hmac.compare_digest(expected, actual):
                raise VoiBanditIntegrityError(
                    f"VoI bandit ONNX SHA-256 mismatch in {sha_file.name}: "
                    f"expected {expected}, got {actual}"
                )
            verified_any = True
            break

    for manifest_file in manifest_candidates:
        if manifest_file.is_file():
            try:
                data = json.loads(manifest_file.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise VoiBanditIntegrityError(
                    f"Malformed VoI bandit manifest JSON: {manifest_file}"
                ) from exc
            manifest_sha = str((data or {}).get("sha256", "")).strip().lower()
            if not manifest_sha:
                raise VoiBanditIntegrityError(
                    f"VoI bandit manifest missing 'sha256': {manifest_file}"
                )
            if not hmac.compare_digest(manifest_sha, actual):
                raise VoiBanditIntegrityError(
                    f"VoI bandit ONNX manifest SHA-256 mismatch in {manifest_file.name}: "
                    f"expected {manifest_sha}, got {actual}"
                )
            verified_any = True
            break

    if not verified_any:
        raise VoiBanditIntegrityError(
            f"Missing .sha256 or .manifest.json integrity sidecar for VoI bandit ONNX: {target}"
        )
    return actual


class VoiBanditSession:
    """CUDA-only ORT session for the ``< 1 MB`` contextual-bandit VoI router."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        device_id: int = 0,
        vram_ledger: VRAMLedger | None = None,
        session_factory: Callable[[Path], Any] | None = None,
        verify: bool = True,
    ) -> None:
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"VoI bandit ONNX model not found: {path}")
        size_bytes = path.stat().st_size
        if size_bytes <= 0 or size_bytes >= MAX_BANDIT_MODEL_BYTES:
            raise ValueError(
                f"VoI bandit ONNX model must be < 1 MB ({MAX_BANDIT_MODEL_BYTES} bytes), got {size_bytes}"
            )
        if verify:
            self.model_sha256 = verify_voi_bandit_artifact(path)
        else:
            self.model_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        self.model_path = path
        self.device_id = int(device_id)
        ledger = vram_ledger or get_default_vram_ledger(device_index=self.device_id)
        self._vram_ledger = ledger
        ledger.reserve(SLOT_RISK_FORENSIC_ORT, "voi_bandit", 16)
        try:
            provider_opts = ledger.ort_provider_options(SLOT_RISK_FORENSIC_ORT, limit_mb=16)
            if session_factory is None:
                self.session = create_cuda_session(
                    path,
                    device_id=self.device_id,
                    provider_options=provider_opts,
                    allow_shape_ops_on_host=False,  # Enforces session.disable_cpu_ep_fallback = "1"
                )
            else:
                self.session = session_factory(path)
            ensure_gpu_session(self.session, path)
            self.provider = list(self.session.get_providers())[0]
            inp = self.session.get_inputs()[0]
            out = self.session.get_outputs()[0]
            self.input_name = inp.name
            self.output_name = out.name
            self.input_type = getattr(inp, "type", "tensor(float16)")
            in_shape = list(getattr(inp, "shape", [BANDIT_BUCKET_SIZE, 4]))
            self.bucket_size = (
                int(in_shape[0])
                if in_shape and isinstance(in_shape[0], int) and in_shape[0] > 0
                else BANDIT_BUCKET_SIZE
            )
        except Exception:
            ledger.release(SLOT_RISK_FORENSIC_ORT, "voi_bandit")
            raise

    def predict_residuals(self, features_n4: np.ndarray) -> np.ndarray:
        """Predict bounded ``(N, 3)`` action utility adjustments on CUDA ORT."""
        feats = np.asarray(features_n4, dtype=np.float32)
        if feats.ndim != 2 or feats.shape[1] != 4:
            raise ValueError(f"Expected (N, 4) bandit feature matrix, got {feats.shape}")
        n = feats.shape[0]
        if n == 0:
            return np.zeros((0, 3), dtype=np.float32)

        want_fp16 = "float16" in str(self.input_type)
        np_dtype = np.float16 if want_fp16 else np.float32
        chunks: list[np.ndarray] = []
        for start in range(0, n, self.bucket_size):
            sub = feats[start : start + self.bucket_size]
            padded = np.zeros((self.bucket_size, 4), dtype=np_dtype)
            padded[: len(sub)] = sub.astype(np_dtype)
            (raw_out,) = self.session.run([self.output_name], {self.input_name: padded})
            arr = np.asarray(raw_out, dtype=np.float32)[: len(sub)]
            # Anchor skip action at 0 and bound adjustment to [-0.35, +0.35] so
            # safety invariants (M_pin = 1e4) remain strictly dominant.
            anchored = arr - arr[:, :1]
            chunks.append(np.tanh(anchored) * 0.35)
        return np.concatenate(chunks, axis=0)


class VoIScheduler:
    """Dual-Ascent Lagrangian Value-of-Information multi-camera GPU scheduler."""

    def __init__(
        self,
        *,
        device_index: int = 0,
        w_kin: float = 2.4,
        w_epi: float = 2.0,
        w_zone: float = 1.2,
        w_age: float = 1.6,
        base_utility: float = 0.25,
        beta_pose: float = 0.65,
        m_pin: float = M_PIN,
        cost_detect_ms: float = 2.2,
        cost_detect_pose_ms: float = 4.0,
        eta_lambda: float = 0.06,
        lambda_max: float = 250.0,
        inner_dual_steps: int = 1,
        default_tick_dt_s: float = 1.0 / 30.0,
        thermal_idle_min_interval_s: float = 0.22,
        bandit_session: VoiBanditSession | None = None,
        prefer_cuda: bool = True,
        trajectory_maxlen: int = 4096,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.device_index = int(device_index)
        self.w_kin = float(w_kin)
        self.w_epi = float(w_epi)
        self.w_zone = float(w_zone)
        self.w_age = float(w_age)
        self.base_utility = float(base_utility)
        self.beta_pose = float(beta_pose)
        self.m_pin = float(m_pin)
        self.cost_detect_ms = float(cost_detect_ms)
        self.cost_detect_pose_ms = float(cost_detect_pose_ms)
        self.eta_lambda = float(eta_lambda)
        self.lambda_max = float(lambda_max)
        self.inner_dual_steps = max(1, int(inner_dual_steps))
        self.default_tick_dt_s = max(1e-3, float(default_tick_dt_s))
        self.thermal_idle_min_interval_s = max(0.0, float(thermal_idle_min_interval_s))
        self.bandit_session = bandit_session
        self.prefer_cuda = bool(prefer_cuda)
        self._clock = clock

        self._lock = threading.RLock()
        self._lambda = 0.0
        self._camera_idle_s: dict[int, float] = {}
        self._trajectories: deque[dict[str, float | int]] = deque(maxlen=max(64, int(trajectory_maxlen)))
        self._last_result: VoIScheduleResult | None = None

        self._phi_np = np.array([0.0, 1.0, 1.0 + self.beta_pose], dtype=np.float32)
        self._cost_np = np.array(
            [0.0, self.cost_detect_ms, self.cost_detect_pose_ms], dtype=np.float32
        )
        self._cuda_ready = False
        self._phi_cuda: Any = None
        self._cost_cuda: Any = None
        if self.prefer_cuda:
            self._try_init_cuda_constants()

    def _try_init_cuda_constants(self) -> None:
        try:
            import torch  # noqa: PLC0415

            if torch.cuda.is_available() and self.device_index < torch.cuda.device_count():
                dev = torch.device(f"cuda:{self.device_index}")
                self._phi_cuda = torch.tensor(
                    [0.0, 1.0, 1.0 + self.beta_pose], dtype=torch.float32, device=dev
                )
                self._cost_cuda = torch.tensor(
                    [0.0, self.cost_detect_ms, self.cost_detect_pose_ms],
                    dtype=torch.float32,
                    device=dev,
                )
                self._cuda_ready = True
        except Exception:
            self._cuda_ready = False

    @property
    def lambda_shadow_price(self) -> float:
        with self._lock:
            return float(self._lambda)

    def reset(self) -> None:
        with self._lock:
            self._lambda = 0.0
            self._camera_idle_s.clear()
            self._last_result = None

    def schedule(
        self,
        cameras: Sequence[CameraVoIInput],
        *,
        budget_ms: float,
        max_budget_ms: float = 28.0,
        emergency_cutoff: bool = False,
        tick_dt_s: float | None = None,
        dual_steps: int | None = None,
    ) -> VoIScheduleResult:
        """Select optimal action ``a_c* in {0, 1, 2}`` per camera via Dual-Ascent."""
        started = time.perf_counter()
        dt = self.default_tick_dt_s if tick_dt_s is None else max(1e-4, float(tick_dt_s))
        steps = self.inner_dual_steps if dual_steps is None else max(1, int(dual_steps))
        eff_budget = max(0.0, float(budget_ms))
        nvml_headroom = (
            max(0.0, min(1.0, eff_budget / float(max_budget_ms)))
            if max_budget_ms > 0
            else 1.0
        )

        with self._lock:
            now_ts = float(self._clock())
            if not cameras:
                res = VoIScheduleResult(
                    actions={},
                    pinned_cameras=[],
                    lambda_shadow_price=self._lambda,
                    budget_ms=eff_budget,
                    total_cost_ms=0.0,
                    nvml_headroom=nvml_headroom,
                    solve_ms=(time.perf_counter() - started) * 1000.0,
                    bandit_active=self.bandit_session is not None,
                    device=f"cuda:{self.device_index}" if self._cuda_ready else "host_vector",
                    updated_at=now_ts,
                )
                self._last_result = res
                return res

            # Hardware emergency cutoff (> 93 C): pause all cameras immediately.
            if emergency_cutoff or eff_budget <= 0.0:
                actions = {int(c.camera_id): ACTION_SKIP for c in cameras}
                for c in cameras:
                    cid = int(c.camera_id)
                    self._camera_idle_s[cid] = self._camera_idle_s.get(cid, 0.0) + dt
                res = VoIScheduleResult(
                    actions=actions,
                    pinned_cameras=[],
                    lambda_shadow_price=self._lambda,
                    budget_ms=0.0,
                    total_cost_ms=0.0,
                    nvml_headroom=0.0,
                    solve_ms=(time.perf_counter() - started) * 1000.0,
                    bandit_active=self.bandit_session is not None,
                    device=f"cuda:{self.device_index}" if self._cuda_ready else "host_vector",
                    updated_at=now_ts,
                )
                self._last_result = res
                return res

            n = len(cameras)
            cam_ids = [int(c.camera_id) for c in cameras]
            kin = np.array([max(0.0, float(c.kinematic_entropy)) for c in cameras], dtype=np.float32)
            epi = np.array([max(0.0, float(c.epistemic_sd)) for c in cameras], dtype=np.float32)
            zone = np.array([max(0.0, float(c.zone_risk)) for c in cameras], dtype=np.float32)
            pinned_mask = np.array([1.0 if c.is_pinned else 0.0 for c in cameras], dtype=np.float32)
            ages = np.array(
                [
                    float(c.idle_seconds)
                    if c.idle_seconds is not None
                    else (self._camera_idle_s.get(int(c.camera_id), self.thermal_idle_min_interval_s) + dt)
                    for c in cameras
                ],
                dtype=np.float32,
            )

            base_coeff = (
                self.w_kin * kin
                + self.w_epi * epi
                + self.w_zone * zone
                + self.w_age * np.minimum(ages, 2.0)
                + self.base_utility
                + self.m_pin * pinned_mask
            )

            # Under thermal shedding (nvml_headroom < 0.60), quiet unpinned idle cameras
            # pace smoothly at 2-5 FPS so pinned active-alert cameras keep 30 FPS headroom.
            if nvml_headroom < 0.60 and self.thermal_idle_min_interval_s > 0.0:
                quiet_idle = (
                    (pinned_mask == 0.0)
                    & (kin < 0.25)
                    & (epi < 0.20)
                    & (ages < self.thermal_idle_min_interval_s)
                )
                base_coeff = np.where(quiet_idle, np.float32(0.0), base_coeff)

            bandit_bonus = np.zeros((n, 3), dtype=np.float32)
            if self.bandit_session is not None:
                feat_mat = np.stack(
                    [kin, epi, zone, np.full(n, nvml_headroom, dtype=np.float32)],
                    axis=1,
                )
                bandit_bonus = self.bandit_session.predict_residuals(feat_mat)

            if self._cuda_ready:
                best_actions, total_cost, new_lambda = self._solve_dual_cuda(
                    base_coeff, bandit_bonus, eff_budget, steps
                )
                device_str = f"cuda:{self.device_index}"
            else:
                best_actions, total_cost, new_lambda = self._solve_dual_numpy(
                    base_coeff, bandit_bonus, eff_budget, steps
                )
                device_str = "host_vector"

            self._lambda = new_lambda
            actions_map: dict[int, int] = {}
            pinned_list: list[int] = []
            for idx, cid in enumerate(cam_ids):
                act = int(best_actions[idx])
                actions_map[cid] = act
                if pinned_mask[idx] > 0.5:
                    pinned_list.append(cid)
                if act == ACTION_SKIP:
                    self._camera_idle_s[cid] = float(ages[idx])
                else:
                    self._camera_idle_s[cid] = 0.0

            solve_ms = (time.perf_counter() - started) * 1000.0
            res = VoIScheduleResult(
                actions=actions_map,
                pinned_cameras=pinned_list,
                lambda_shadow_price=self._lambda,
                budget_ms=eff_budget,
                total_cost_ms=total_cost,
                nvml_headroom=nvml_headroom,
                solve_ms=solve_ms,
                bandit_active=self.bandit_session is not None,
                device=device_str,
                updated_at=now_ts,
            )
            self._last_result = res
            return res

    def _solve_dual_cuda(
        self,
        base_coeff: np.ndarray,
        bandit_bonus: np.ndarray,
        budget_ms: float,
        steps: int,
    ) -> tuple[np.ndarray, float, float]:
        import torch  # noqa: PLC0415

        dev = torch.device(f"cuda:{self.device_index}")
        b_t = torch.as_tensor(base_coeff, dtype=torch.float32, device=dev).unsqueeze(1)
        bonus_t = torch.as_tensor(bandit_bonus, dtype=torch.float32, device=dev)
        v_mat = b_t * self._phi_cuda.unsqueeze(0) + bonus_t  # (C, 3)

        lam = float(self._lambda)
        a_star = torch.zeros((base_coeff.shape[0],), dtype=torch.int64, device=dev)
        total_cost = 0.0
        for _ in range(steps):
            lagrangian = v_mat - lam * self._cost_cuda.unsqueeze(0)
            a_star = torch.argmax(lagrangian, dim=1)
            chosen_costs = self._cost_cuda[a_star]
            total_cost = float(chosen_costs.sum().item())
            lam = max(0.0, min(self.lambda_max, lam + self.eta_lambda * (total_cost - budget_ms)))
        return a_star.cpu().numpy(), total_cost, lam

    def _solve_dual_numpy(
        self,
        base_coeff: np.ndarray,
        bandit_bonus: np.ndarray,
        budget_ms: float,
        steps: int,
    ) -> tuple[np.ndarray, float, float]:
        v_mat = base_coeff[:, None] * self._phi_np[None, :] + bandit_bonus  # (C, 3)
        lam = float(self._lambda)
        a_star = np.zeros((base_coeff.shape[0],), dtype=np.int64)
        total_cost = 0.0
        for _ in range(steps):
            lagrangian = v_mat - lam * self._cost_np[None, :]
            a_star = np.argmax(lagrangian, axis=1)
            total_cost = float(self._cost_np[a_star].sum())
            lam = max(0.0, min(self.lambda_max, lam + self.eta_lambda * (total_cost - budget_ms)))
        return a_star, total_cost, lam

    # ── non-biometric trajectory logging & Redis export ──────────────────

    def record_trajectory(
        self,
        *,
        kinematic_entropy: float,
        epistemic_sd: float,
        zone_risk: float,
        nvml_headroom: float,
        action_a: int,
        gpu_ms: float,
        alert_info_gain: float,
        tenant_id: int | None = None,
    ) -> dict[str, float | int]:
        """Record a strictly non-biometric VoI bandit training tuple."""
        if int(action_a) not in ACTIONS:
            raise ValueError(f"Invalid VoI action_a={action_a!r}; expected 0, 1, or 2")
        row: dict[str, float | int] = {
            "kinematic_entropy": round(max(0.0, float(kinematic_entropy)), 6),
            "epistemic_sd": round(max(0.0, float(epistemic_sd)), 6),
            "zone_risk": round(max(0.0, float(zone_risk)), 6),
            "nvml_headroom": round(max(0.0, min(1.0, float(nvml_headroom))), 6),
            "action_a": int(action_a),
            "gpu_ms": round(max(0.0, float(gpu_ms)), 4),
            "alert_info_gain": round(float(alert_info_gain), 6),
        }
        if tenant_id is not None:
            row["tenant_id"] = int(tenant_id)
        with self._lock:
            self._trajectories.append(row)
        return row

    def export_trajectories(
        self,
        limit: int = 2048,
        *,
        tenant_id: int | None = None,
    ) -> list[dict[str, float | int]]:
        with self._lock:
            if tenant_id is None:
                items = list(self._trajectories)[-max(1, int(limit)) :]
            else:
                tid = int(tenant_id)
                filtered = [
                    item
                    for item in self._trajectories
                    if item.get("tenant_id") == tid
                ]
                items = filtered[-max(1, int(limit)) :]
            return [dict(item) for item in items]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            if self._last_result is not None:
                return self._last_result.to_dict()
            return {
                "actions": {},
                "action_names": {},
                "pinned_cameras": [],
                "lambda_shadow_price": round(self._lambda, 6),
                "budget_ms": 0.0,
                "total_cost_ms": 0.0,
                "nvml_headroom": 1.0,
                "solve_ms": 0.0,
                "bandit_active": self.bandit_session is not None,
                "device": f"cuda:{self.device_index}" if self._cuda_ready else "host_vector",
                "updated_at": float(self._clock()),
            }

    def publish(self, redis_client: Any) -> dict[str, Any]:
        snap = self.snapshot()
        if redis_client is not None:
            try:
                redis_client.set(
                    VOI_SCHEDULE_REDIS_KEY,
                    json.dumps(snap),
                    ex=VOI_SCHEDULE_REDIS_TTL_S,
                )
                trajs = self.export_trajectories(limit=512)
                by_tenant: dict[int, list[dict[str, float | int]]] = {}
                for row in trajs:
                    raw_tid = row.get("tenant_id")
                    if raw_tid is None:
                        continue
                    tid = int(raw_tid)
                    by_tenant.setdefault(tid, []).append(row)
                for tid, rows in by_tenant.items():
                    redis_client.set(
                        f"{VOI_TRAJECTORIES_REDIS_KEY}:{tid}",
                        json.dumps(rows),
                        ex=VOI_TRAJECTORIES_REDIS_TTL_S,
                    )
            except Exception:
                logger.debug("Could not publish VoI schedule snapshot", exc_info=True)
        return snap


_default_scheduler_lock = threading.Lock()
_default_scheduler: VoIScheduler | None = None


def get_default_voi_scheduler(device_index: int = 0) -> VoIScheduler:
    global _default_scheduler
    with _default_scheduler_lock:
        if _default_scheduler is None:
            _default_scheduler = VoIScheduler(device_index=device_index)
        return _default_scheduler


def reset_default_voi_scheduler(scheduler: VoIScheduler | None = None) -> None:
    global _default_scheduler
    with _default_scheduler_lock:
        _default_scheduler = scheduler
