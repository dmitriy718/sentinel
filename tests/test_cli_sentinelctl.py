"""Unit tests for Unified CLI (sentinelctl)."""

from sentinel.cli.sentinelctl import main
from sentinel.version import __version__


def test_sentinelctl_version(capsys):
    ret = main(["version"])
    assert ret == 0
    captured = capsys.readouterr()
    assert f"Sentinel AI Platform: v{__version__}" in captured.out
    assert "NVIDIA DeepStream" in captured.out
    assert "Front-Line Face Recognition" in captured.out
    assert "Early Warning Physical Events" in captured.out
    assert "Two-Owner Dual-Control Footage" in captured.out
    assert "Acoustic Anomaly Detection" in captured.out


def test_sentinelctl_doctor(capsys):
    ret = main(["doctor"])
    assert ret == 0
    captured = capsys.readouterr()
    assert "Platform Architecture" in captured.out
    assert "Storage Headroom" in captured.out
    assert "DIAGNOSTICS PASSED" in captured.out


def test_sentinelctl_benchmark(capsys):
    ret = main(["benchmark", "--frames", "10"])
    assert ret == 0
    captured = capsys.readouterr()
    assert "Benchmark Results" in captured.out
    assert "FPS" in captured.out
    assert "Mean Latency" in captured.out


def test_sentinelctl_camera_probe(capsys):
    ret = main(["camera", "probe", "--uri", "rtsp://192.168.1.100:554/h264"])
    assert ret == 0
    captured = capsys.readouterr()
    assert "Probing camera stream" in captured.out
    assert "REACHABLE" in captured.out


def test_sentinelctl_help(capsys):
    ret = main([])
    assert ret == 0
    captured = capsys.readouterr()
    assert "usage:" in captured.out or "sentinelctl" in captured.out
