# Internal Deployment Guide

## Before change

1. Confirm target architecture, OS/JetPack, free storage, and maintenance
   window.
2. Record current version, image digests, configuration checksum, model
   checksums, and service state.
3. Create and verify a backup of database, config, secrets, license material,
   and model sidecars.
4. Review release notes and migration path.
5. Keep the previous images and configuration available for rollback.

## Deploy

Use the versioned Compose files and site config. Never edit files inside a
running container.

```bash
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
```

Jetson:

```bash
docker compose -f docker-compose.yml -f docker-compose.jetson.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.jetson.yml build
docker compose -f docker-compose.yml -f docker-compose.jetson.yml up -d
```

## Verify

- liveness and readiness
- sign-in, refresh, logout, and role boundaries
- camera scan/open/reconnect
- model checksum and single-model load
- live preview and authorized media
- alert persistence and consumer lag
- clip creation/playback
- disk, RAM, CPU/GPU, and temperature under representative load
- restart and host reboot recovery

Rollback uses the preserved versioned images/config and a compatible verified
backup. Never downgrade across an irreversible migration without a rehearsed
data procedure.
