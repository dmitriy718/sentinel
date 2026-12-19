"""Auto-Generated Client SDKs (Python, TypeScript, Go) for Sentinel AI."""

from __future__ import annotations

import io
import logging
import zipfile
from pathlib import Path

from sentinel.version import API_VERSION, __version__

logger = logging.getLogger("sentinel.sdk")


class SDKGenerator:
    """Generates official typed SDKs (Python, TypeScript, Go) from Sentinel OpenAPI schemas."""

    def __init__(self, output_dir: Path | None = None) -> None:
        self.output_dir = output_dir or (Path(__file__).parent.parent.parent / "sdks")

    def generate_python_sdk(self) -> dict[str, str]:
        """Generate complete Python async client SDK."""
        files = {}

        files["pyproject.toml"] = f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "sentinel-client-python"
version = "{__version__}"
description = "Official Python Async Client for Sentinel {API_VERSION} AI Edge Vision Appliance"
readme = "README.md"
requires-python = ">=3.9"
dependencies = [
    "httpx>=0.27.0",
    "pydantic>=2.0.0",
]
"""

        files["README.md"] = """# Sentinel AI Python Client SDK

Official asynchronous Python client for Sentinel AI Vision Appliance.

```python
import asyncio
from sentinel_client import SentinelClient

async def main():
    client = SentinelClient(base_url="http://localhost:8000")
    await client.login("admin@sentinel.local", "Admin1234!")
    cameras = await client.list_cameras()
    print("Active cameras:", cameras)

asyncio.run(main())
```
"""

        files["sentinel_client/__init__.py"] = """\"\"\"Sentinel AI Client SDK.\"\"\"
from sentinel_client.client import SentinelClient
from sentinel_client.models import Camera, Alert, Incident

__all__ = ["SentinelClient", "Camera", "Alert", "Incident"]
"""

        files["sentinel_client/models.py"] = """\"\"\"Pydantic data models for Sentinel SDK.\"\"\"
from __future__ import annotations
from typing import Any, Optional, List, Dict
from pydantic import BaseModel

class Camera(BaseModel):
    id: int
    name: str
    source_type: str
    source_uri: str
    resolution: Optional[str] = "1920x1080"
    fps: Optional[int] = 30
    is_active: Optional[bool] = True

class Alert(BaseModel):
    id: int
    camera_id: int
    severity: str
    alert_type: str
    status: str
    created_at: str

class Incident(BaseModel):
    id: int
    title: str
    severity: str
    status: str
"""

        files["sentinel_client/client.py"] = """\"\"\"Asynchronous Sentinel API Client.\"\"\"
from __future__ import annotations
from typing import Any, Optional, List, Dict
import httpx
from sentinel_client.models import Camera, Alert, Incident

class SentinelClient:
    def __init__(self, base_url: str = "http://localhost:8000", timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.access_token: Optional[str] = None
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout)

    async def login(self, email: str, password: str) -> Dict[str, Any]:
        res = await self._http.post("/api/auth/login", json={"email": email, "password": password})
        res.raise_for_status()
        data = res.json()
        self.access_token = data.get("access_token")
        self._http.headers["Authorization"] = f"Bearer {self.access_token}"
        return data

    async def list_cameras(self) -> List[Camera]:
        res = await self._http.get("/api/cameras")
        res.raise_for_status()
        return [Camera(**c) for c in res.json()]

    async def get_system_status(self) -> Dict[str, Any]:
        res = await self._http.get("/api/system/status")
        res.raise_for_status()
        return res.json()

    async def list_alerts(self, limit: int = 50) -> List[Alert]:
        res = await self._http.get(f"/api/alerts?limit={limit}")
        res.raise_for_status()
        return [Alert(**a) for a in res.json()]

    async def verify_c2pa(self, mp4_base64: str) -> Dict[str, Any]:
        res = await self._http.post("/api/trust/provenance/verify-c2pa", json={"mp4_base64": mp4_base64})
        res.raise_for_status()
        return res.json()

    async def predict_handover(
        self, camera_id: int, centroid_xy: List[float], velocity_xy: List[float]
    ) -> Dict[str, Any]:
        res = await self._http.post(
            "/api/reid/predict-handover",
            json={"camera_id": camera_id, "centroid_xy": centroid_xy, "velocity_xy": velocity_xy},
        )
        res.raise_for_status()
        return res.json()

    async def list_ota_bundles(self) -> Dict[str, Any]:
        res = await self._http.get("/api/fleet/ota/bundles")
        res.raise_for_status()
        return res.json()

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> SentinelClient:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()
"""
        return files

    def generate_typescript_sdk(self) -> dict[str, str]:
        """Generate complete TypeScript client SDK."""
        files = {}

        files["package.json"] = f"""{{
  "name": "@sentinel-ai/client",
  "version": "{__version__}",
  "description": "Official TypeScript/JavaScript Client SDK for Sentinel {API_VERSION} AI",
  "main": "dist/index.js",
  "types": "dist/index.d.ts",
  "scripts": {{
    "build": "tsc"
  }},
  "dependencies": {{}},
  "devDependencies": {{
    "typescript": "^5.0.0"
  }}
}}
"""

        files["tsconfig.json"] = """{
  "compilerOptions": {
    "target": "ES2022",
    "module": "CommonJS",
    "declaration": true,
    "outDir": "./dist",
    "strict": true,
    "esModuleInterop": true
  },
  "include": ["src/**/*"]
}
"""

        files["src/types.ts"] = """export interface Camera {
  id: number;
  name: string;
  source_type: string;
  source_uri: string;
  resolution?: string;
  fps?: number;
  is_active?: boolean;
}

export interface Alert {
  id: number;
  camera_id: number;
  severity: 'low' | 'medium' | 'high' | 'critical';
  alert_type: string;
  status: string;
  created_at: string;
}

export interface SystemStatus {
  appliance_name: string;
  hardware_arch: string;
  gpu_utilization_pct: number;
  vram_used_mb: number;
  vram_total_mb: number;
  active_streams: number;
}
"""

        files["src/index.ts"] = """export * from './types';
export * from './client';
"""

        files["src/client.ts"] = """import { Camera, Alert, SystemStatus } from './types';

export class SentinelClient {
  private baseUrl: string;
  private token: string | null = null;

  constructor(baseUrl: string = 'http://localhost:8000') {
    this.baseUrl = baseUrl.replace(/\\/$/, '');
  }

  setAuthToken(token: string) {
    this.token = token;
  }

  async login(email: string, password: string): Promise<{ access_token: string }> {
    const res = await fetch(`${this.baseUrl}/api/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
    if (!res.ok) throw new Error(`Login failed: ${res.statusText}`);
    const data = await res.json();
    this.token = data.access_token;
    return data;
  }

  async listCameras(): Promise<Camera[]> {
    const res = await fetch(`${this.baseUrl}/api/cameras`, {
      headers: this.getHeaders(),
    });
    if (!res.ok) throw new Error(`Failed to list cameras: ${res.statusText}`);
    return res.json();
  }

  async getSystemStatus(): Promise<SystemStatus> {
    const res = await fetch(`${this.baseUrl}/api/system/status`, {
      headers: this.getHeaders(),
    });
    if (!res.ok) throw new Error(`Failed to get system status: ${res.statusText}`);
    return res.json();
  }

  async verifyC2pa(mp4Base64: string): Promise<Record<string, unknown>> {
    const res = await fetch(`${this.baseUrl}/api/trust/provenance/verify-c2pa`, {
      method: 'POST',
      headers: this.getHeaders(),
      body: JSON.stringify({ mp4_base64: mp4Base64 }),
    });
    if (!res.ok) throw new Error(`Failed to verify C2PA: ${res.statusText}`);
    return res.json();
  }

  private getHeaders(): Record<string, string> {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (this.token) {
      headers['Authorization'] = `Bearer ${this.token}`;
    }
    return headers;
  }
}
"""
        return files

    def generate_go_sdk(self) -> dict[str, str]:
        """Generate complete Go client SDK."""
        files = {}

        files["go.mod"] = """module github.com/sentinel-ai/sentinel-go

go 1.21
"""

        files["types.go"] = """package sentinel

type Camera struct {
	ID         int    `json:"id"`
	Name       string `json:"name"`
	SourceType string `json:"source_type"`
	SourceURI  string `json:"source_uri"`
	Resolution string `json:"resolution,omitempty"`
	FPS        int    `json:"fps,omitempty"`
	IsActive   bool   `json:"is_active,omitempty"`
}

type Alert struct {
	ID        int    `json:"id"`
	CameraID  int    `json:"camera_id"`
	Severity  string `json:"severity"`
	AlertType string `json:"alert_type"`
	Status    string `json:"status"`
	CreatedAt string `json:"created_at"`
}

type SystemStatus struct {
	ApplianceName     string  `json:"appliance_name"`
	HardwareArch      string  `json:"hardware_arch"`
	GPUUtilizationPct float64 `json:"gpu_utilization_pct"`
	VRAMUsedMB        int     `json:"vram_used_mb"`
	VRAMTotalMB       int     `json:"vram_total_mb"`
	ActiveStreams     int     `json:"active_streams"`
}
"""

        files["client.go"] = """package sentinel

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"time"
)

type Client struct {
	BaseURL    string
	HTTPClient *http.Client
	Token      string
}

func NewClient(baseURL string) *Client {
	return &Client{
		BaseURL: strings.TrimRight(baseURL, "/"),
		HTTPClient: &http.Client{
			Timeout: 15 * time.Second,
		},
	}
}

func (c *Client) Login(ctx context.Context, email, password string) (string, error) {
	payload, _ := json.Marshal(map[string]string{"email": email, "password": password})
	req, err := http.NewRequestWithContext(ctx, "POST", c.BaseURL+"/api/auth/login", bytes.NewReader(payload))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/json")

	resp, err := c.HTTPClient.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("login failed with status: %d", resp.StatusCode)
	}

	var data struct {
		AccessToken string `json:"access_token"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&data); err != nil {
		return "", err
	}
	c.Token = data.AccessToken
	return c.Token, nil
}

func (c *Client) ListCameras(ctx context.Context) ([]Camera, error) {
	req, err := http.NewRequestWithContext(ctx, "GET", c.BaseURL+"/api/cameras", nil)
	if err != nil {
		return nil, err
	}
	if c.Token != "" {
		req.Header.Set("Authorization", "Bearer "+c.Token)
	}

	resp, err := c.HTTPClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	var cameras []Camera
	if err := json.NewDecoder(resp.Body).Decode(&cameras); err != nil {
		return nil, err
	}
	return cameras, nil
}
"""
        return files

    def build_zip_bundle(self, language: str) -> bytes:
        """Create an in-memory zip bundle for a given language SDK."""
        lang = language.lower()
        if lang == "python":
            file_map = self.generate_python_sdk()
        elif lang in ("typescript", "ts", "javascript", "js"):
            file_map = self.generate_typescript_sdk()
        elif lang == "go":
            file_map = self.generate_go_sdk()
        else:
            raise ValueError(f"Unsupported SDK language: {language}")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for file_path, content in file_map.items():
                zf.writestr(f"sentinel-{lang}-sdk/{file_path}", content)

        buf.seek(0)
        return buf.read()


# Global SDK Generator Singleton
global_sdk_generator = SDKGenerator()
