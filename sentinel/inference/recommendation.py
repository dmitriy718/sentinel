"""Hardware-aware, supply-chain-pinned detector recommendations.

Recommendations are deliberately separate from capability claims. A larger
general-purpose detector can improve accuracy, but specialist features still
require their own model or pipeline module.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

import psutil


@dataclass(frozen=True)
class DetectorSpec:
    name: str
    label: str
    rank: int
    parameters_millions: float
    artifact_size_bytes: int
    sha256: str
    download_url: str

    def as_public_dict(self) -> dict[str, object]:
        data = asdict(self)
        data.pop("sha256")
        data.pop("download_url")
        return data


_ASSET_ROOT = "https://github.com/ultralytics/assets/releases/download/v8.3.0"

DETECTOR_CATALOG: tuple[DetectorSpec, ...] = (
    DetectorSpec(
        "yolo11n",
        "YOLO11 Nano",
        1,
        2.6,
        5_613_764,
        "0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1",
        f"{_ASSET_ROOT}/yolo11n.pt",
    ),
    DetectorSpec(
        "yolo11s",
        "YOLO11 Small",
        2,
        9.4,
        19_313_732,
        "85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5",
        f"{_ASSET_ROOT}/yolo11s.pt",
    ),
    DetectorSpec(
        "yolo11m",
        "YOLO11 Medium",
        3,
        20.1,
        40_684_120,
        "d5ffc1a674953a08e11a8d21e022781b1b23a19b730afc309290bd9fb5305b95",
        f"{_ASSET_ROOT}/yolo11m.pt",
    ),
    DetectorSpec(
        "yolo11l",
        "YOLO11 Large",
        4,
        25.3,
        51_387_343,
        "9ebd0e09d59811db4b1d61e2bc6730649608b1ac47f8dd01e2da6bca7c20023f",
        f"{_ASSET_ROOT}/yolo11l.pt",
    ),
    DetectorSpec(
        "yolo11x",
        "YOLO11 Extra Large",
        5,
        56.9,
        114_636_239,
        "7bc158aa95c0ebfdd87f70f01653c1131b93e92522dbe15c228bcd742e773a24",
        f"{_ASSET_ROOT}/yolo11x.pt",
    ),
)
DETECTORS_BY_NAME = {spec.name: spec for spec in DETECTOR_CATALOG}
LEGACY_DETECTORS = frozenset({"yolov8n", "yolov8s", "yolov8m"})
SUPPORTED_DETECTORS = frozenset(DETECTORS_BY_NAME) | LEGACY_DETECTORS


@dataclass(frozen=True)
class HardwareSnapshot:
    architecture: str
    system_memory_gb: int
    gpu_name: str | None
    gpu_memory_mb: int | None
    device_model: str | None

    @property
    def is_jetson(self) -> bool:
        text = f"{self.device_model or ''} {self.gpu_name or ''}".lower()
        return "jetson" in text or "orin" in text

    @property
    def accelerator_memory_mb(self) -> int:
        if self.gpu_memory_mb:
            return self.gpu_memory_mb
        if self.is_jetson:
            return self.system_memory_gb * 1024
        return 0


@dataclass(frozen=True)
class ModelRecommendation:
    detector: DetectorSpec
    precision: str
    input_size: int
    resource_mode: str
    camera_count: int
    rationale: tuple[str, ...]

    def as_public_dict(self) -> dict[str, object]:
        return {
            **self.detector.as_public_dict(),
            "precision": self.precision,
            "input_size": self.input_size,
            "resource_mode": self.resource_mode,
            "camera_count": self.camera_count,
            "rationale": list(self.rationale),
        }


def _installed_memory_gb(total_bytes: int) -> int:
    usable_gb = total_bytes / (1024**3)
    standard_sizes = (2, 4, 8, 16, 32, 64, 128, 256, 512, 1024)
    nearest = min(standard_sizes, key=lambda size: abs(size - usable_gb))
    if abs(nearest - usable_gb) <= max(1, nearest * 0.1):
        return nearest
    return max(1, round(usable_gb))


def _device_model() -> str | None:
    for path in (
        Path("/proc/device-tree/model"),
        Path("/sys/firmware/devicetree/base/model"),
        Path("/etc/nv_tegra_release"),
    ):
        try:
            if path.is_file():
                value = path.read_text(errors="ignore").replace("\x00", "").strip()
                if value:
                    if path.name == "nv_tegra_release":
                        return "NVIDIA Jetson Tegra"
                    return value
        except OSError:
            pass
    return None


def _nvidia_gpu() -> tuple[str | None, int | None]:
    executable = shutil.which("nvidia-smi")
    if executable is None:
        return None, None
    try:
        result = subprocess.run(
            [
                executable,
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    first = next((line for line in result.stdout.splitlines() if line.strip()), "")
    if not first:
        return None, None
    try:
        name, memory = first.rsplit(",", 1)
        return name.strip(), max(0, int(memory.strip()))
    except (ValueError, TypeError):
        return first.strip(), None


@lru_cache(maxsize=1)
def probe_hardware() -> HardwareSnapshot:
    """Return a bounded local snapshot without importing CUDA frameworks."""
    gpu_name, gpu_memory_mb = _nvidia_gpu()
    return HardwareSnapshot(
        architecture=platform.machine().lower(),
        system_memory_gb=_installed_memory_gb(psutil.virtual_memory().total),
        gpu_name=gpu_name,
        gpu_memory_mb=gpu_memory_mb,
        device_model=_device_model(),
    )


def recommend_detector(
    hardware: HardwareSnapshot,
    camera_count: int,
) -> ModelRecommendation:
    """Choose the strongest conservative real-time detector for this workload."""
    cameras = max(1, camera_count)
    memory = hardware.accelerator_memory_mb
    reasons: list[str] = []

    if hardware.is_jetson:
        if hardware.system_memory_gb <= 8:
            name = "yolo11s" if cameras <= 2 else "yolo11n"
            mode = "balanced" if cameras == 1 else "efficiency"
        elif hardware.system_memory_gb <= 16:
            name = "yolo11m" if cameras <= 2 else "yolo11s"
            mode = "balanced"
        else:
            name = "yolo11l" if cameras <= 2 else "yolo11m"
            mode = "balanced"
        precision = "fp16"
        input_size = 640
        reasons.append(
            f"Jetson shared-memory tier: {hardware.system_memory_gb} GB"
        )
    elif memory >= 20_000:
        name = "yolo11x" if cameras <= 4 else "yolo11l" if cameras <= 8 else "yolo11m"
        precision = "fp16"
        input_size = 640
        mode = "detail" if cameras <= 2 else "balanced"
        reasons.append(f"High-end NVIDIA GPU with {memory // 1024} GB VRAM")
    elif memory >= 12_000:
        name = "yolo11l" if cameras <= 2 else "yolo11m" if cameras <= 6 else "yolo11s"
        precision = "fp16"
        input_size = 640
        mode = "balanced"
        reasons.append(f"NVIDIA GPU with {memory // 1024} GB VRAM")
    elif memory >= 8_000:
        name = "yolo11m" if cameras <= 2 else "yolo11s" if cameras <= 6 else "yolo11n"
        precision = "fp16"
        input_size = 640
        mode = "balanced"
        reasons.append(f"NVIDIA GPU with {memory // 1024} GB VRAM")
    elif memory >= 4_000:
        name = "yolo11s" if cameras <= 2 else "yolo11n"
        precision = "fp16"
        input_size = 640 if cameras == 1 else 480
        mode = "balanced" if cameras == 1 else "efficiency"
        reasons.append(f"Entry NVIDIA GPU with {memory // 1024} GB VRAM")
    else:
        is_arm = hardware.architecture in {"arm64", "aarch64", "armv7l"}
        name = "yolo11n" if is_arm or cameras > 1 else "yolo11s"
        precision = "fp32"
        input_size = 480 if is_arm or cameras > 1 else 640
        mode = "efficiency"
        reasons.append(
            "CPU/shared-memory inference tier"
            if not hardware.gpu_name
            else "No supported NVIDIA VRAM measurement was available"
        )

    reasons.append(f"Recommendation budgeted for {cameras} active camera(s)")
    reasons.append(
        "Specialist features remain gated by their own verified model or module"
    )
    return ModelRecommendation(
        detector=DETECTORS_BY_NAME[name],
        precision=precision,
        input_size=input_size,
        resource_mode=mode,
        camera_count=cameras,
        rationale=tuple(reasons),
    )
