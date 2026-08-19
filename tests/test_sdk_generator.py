"""Unit tests for Client SDK Generators (Python, TypeScript, Go)."""

import zipfile
import io
from sentinel.sdk.generator import SDKGenerator


def test_python_sdk_generation():
    gen = SDKGenerator()
    py_files = gen.generate_python_sdk()
    assert "pyproject.toml" in py_files
    assert "sentinel_client/client.py" in py_files
    assert "sentinel_client/models.py" in py_files
    assert "class SentinelClient:" in py_files["sentinel_client/client.py"]


def test_typescript_sdk_generation():
    gen = SDKGenerator()
    ts_files = gen.generate_typescript_sdk()
    assert "package.json" in ts_files
    assert "src/client.ts" in ts_files
    assert "src/types.ts" in ts_files
    assert "export class SentinelClient" in ts_files["src/client.ts"]


def test_go_sdk_generation():
    gen = SDKGenerator()
    go_files = gen.generate_go_sdk()
    assert "go.mod" in go_files
    assert "client.go" in go_files
    assert "types.go" in go_files
    assert "type Client struct" in go_files["client.go"]


def test_zip_bundle_generation():
    gen = SDKGenerator()
    for lang in ["python", "typescript", "go"]:
        bundle = gen.build_zip_bundle(lang)
        assert len(bundle) > 500
        # Verify valid zip archive
        with zipfile.ZipFile(io.BytesIO(bundle)) as zf:
            namelist = zf.namelist()
            assert len(namelist) >= 3
