"""Hardware-aware detector recommendations and truthful profile visibility."""

from pathlib import Path

from sentinel.capabilities import profile_availability
from sentinel.config import SentinelConfig
from sentinel.inference.recommendation import (
    DETECTOR_CATALOG,
    HardwareSnapshot,
    recommend_detector,
)


def _hardware(
    *,
    architecture: str = "amd64",
    memory_gb: int = 32,
    gpu: str | None = None,
    vram_mb: int | None = None,
    device: str | None = None,
) -> HardwareSnapshot:
    return HardwareSnapshot(
        architecture=architecture,
        system_memory_gb=memory_gb,
        gpu_name=gpu,
        gpu_memory_mb=vram_mb,
        device_model=device,
    )


def test_rtx_5090_recommends_strongest_detector():
    result = recommend_detector(
        _hardware(
            gpu="NVIDIA GeForce RTX 5090 Laptop GPU",
            vram_mb=24_463,
        ),
        camera_count=1,
    )

    assert result.detector.name == "yolo11x"
    assert result.precision == "fp16"
    assert result.input_size == 640
    assert result.resource_mode == "detail"


def test_recommendation_downshifts_for_camera_density():
    hardware = _hardware(gpu="NVIDIA RTX", vram_mb=24_576)

    assert recommend_detector(hardware, 4).detector.name == "yolo11x"
    assert recommend_detector(hardware, 8).detector.name == "yolo11l"
    assert recommend_detector(hardware, 20).detector.name == "yolo11m"


def test_jetson_8gb_and_arm_cpu_remain_edge_sized():
    jetson = _hardware(
        architecture="aarch64",
        memory_gb=8,
        device="NVIDIA Jetson Orin Nano Developer Kit",
    )
    arm_cpu = _hardware(architecture="aarch64", memory_gb=8)

    assert recommend_detector(jetson, 1).detector.name == "yolo11s"
    assert recommend_detector(jetson, 4).detector.name == "yolo11n"
    assert recommend_detector(arm_cpu, 1).detector.name == "yolo11n"
    assert recommend_detector(arm_cpu, 1).precision == "fp32"


def test_catalog_assets_are_pinned_and_bounded():
    assert [spec.name for spec in DETECTOR_CATALOG] == [
        "yolo11n",
        "yolo11s",
        "yolo11m",
        "yolo11l",
        "yolo11x",
    ]
    assert len({spec.sha256 for spec in DETECTOR_CATALOG}) == 5
    assert all(len(spec.sha256) == 64 for spec in DETECTOR_CATALOG)
    assert all(
        spec.download_url.startswith(
            "https://github.com/ultralytics/assets/releases/download/v8.3.0/"
        )
        for spec in DETECTOR_CATALOG
    )


def test_unavailable_profile_explains_module_vs_hardware(tmp_path: Path):
    config = SentinelConfig(
        storage={"models_dir": str(tmp_path)},
        inference={"model_name": "yolo11x"},
    )
    capable = _hardware(gpu="RTX 5090", vram_mb=24_463)
    constrained = _hardware(architecture="aarch64", memory_gb=2)

    capable_status = profile_availability(
        config,
        "weapons_scan",
        capable,
    )
    constrained_status = profile_availability(
        config,
        "weapons_scan",
        constrained,
    )

    assert capable_status["status"] == "module_required"
    assert capable_status["enabled"] is False
    assert "weapon" in str(capable_status["requirement"]).lower()
    assert constrained_status["status"] == "hardware_limited"
    assert "6 GB" in str(constrained_status["detail"])
