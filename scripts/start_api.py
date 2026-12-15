"""Start the API; explicit provisioning creates the bootstrap administrator."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn


def main() -> int:
    trusted_proxy_ips = os.environ.get("SENTINEL_TRUSTED_PROXY_IPS", "127.0.0.1")
    uvicorn.run(
        "sentinel.main:app",
        host="0.0.0.0",
        port=8000,
        proxy_headers=True,
        forwarded_allow_ips=trusted_proxy_ips,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
