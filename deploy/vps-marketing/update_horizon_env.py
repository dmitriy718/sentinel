#!/usr/bin/env python3
import sys
from pathlib import Path

p = Path(sys.argv[1] if len(sys.argv) > 1 else "/root/horizon/.env")
lines = p.read_text().splitlines()
out = []
seen_pub = seen_api = False
for line in lines:
    if line.startswith("PUBLIC_SITE_URL="):
        out.append("PUBLIC_SITE_URL=https://novabyhorizon.com")
        seen_pub = True
    elif line.startswith("NEXT_PUBLIC_API_BASE="):
        out.append("NEXT_PUBLIC_API_BASE=https://novabyhorizon.com")
        seen_api = True
    else:
        out.append(line)
if not seen_pub:
    out.append("PUBLIC_SITE_URL=https://novabyhorizon.com")
if not seen_api:
    out.append("NEXT_PUBLIC_API_BASE=https://novabyhorizon.com")
(p.parent / (p.name + ".bak.sentinel20260318")).write_text(
    "\n".join(lines) + "\n", encoding="utf-8"
)
p.write_text("\n".join(out) + "\n", encoding="utf-8")
print("ok")
