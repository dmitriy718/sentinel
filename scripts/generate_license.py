"""Generate a license key for a customer device.

Usage:
    python scripts/generate_license.py \
        --customer "Acme Corp" \
        --device-id ABC123DEF456 \
        --expiry 2027-03-15 \
        --cameras 2

    # Or get device ID from a Jetson:
    ssh jetson 'python3 -c "
    import hashlib, platform
    mid = open(\"/etc/machine-id\").read().strip()
    print(hashlib.sha256(f\"{mid}:{platform.node()}\".encode()).hexdigest()[:16].upper())
    "'
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.license import generate_license, get_device_id


def main():
    parser = argparse.ArgumentParser(description="Generate Sentinel license key")
    parser.add_argument("--customer", required=True, help="Customer name")
    parser.add_argument("--device-id", help="Target device ID (default: this device)")
    parser.add_argument("--expiry", required=True, help="Expiry date YYYY-MM-DD")
    parser.add_argument("--cameras", type=int, default=4, help="Max cameras (default: 4)")
    parser.add_argument("--output", help="Output file (default: stdout)")
    args = parser.parse_args()

    device_id = args.device_id or get_device_id()

    license_key = generate_license(
        customer_name=args.customer,
        device_id=device_id,
        expiry_date=args.expiry,
        max_cameras=args.cameras,
    )

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(license_key)
        os.chmod(out_path, 0o600)
        print(f"License saved to {args.output}")
    else:
        print(license_key)

    print(f"\nDevice ID: {device_id}")
    print(f"Customer: {args.customer}")
    print(f"Expiry: {args.expiry}")
    print(f"Cameras: {args.cameras}")


if __name__ == "__main__":
    main()
