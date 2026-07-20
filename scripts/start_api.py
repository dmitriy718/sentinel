"""Start the API; explicit provisioning creates the bootstrap administrator."""

from __future__ import annotations

import uvicorn


def main() -> int:
    uvicorn.run(
        "sentinel.main:app",
        host="0.0.0.0",
        port=8000,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
