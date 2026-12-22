# BATAGOTA Family Photo Service

This directory is intentionally isolated from the existing BATAGOTA projects.

## Goals
- keep existing BATAGOTA services untouched
- run Immich as a separate Docker service
- expose it only through picture.batagota.com
- maintain a separate 4-person family account structure
- keep personal folders and shared family folders isolated
- **store all photo data on the dedicated 6TB USB HDD (`/Volumes/BATA_PHOTO`)**

## Storage backend (6TB USB HDD)

- Disk: 6TB USB HDD, single APFS **case-sensitive** volume, label `BATA_PHOTO`,
  mounted at `/Volumes/BATA_PHOTO`, kept connected 24/7 as server-only storage.
- exFAT/NTFS are **not** usable for Immich (needs POSIX semantics). Do not reformat
  away from APFS.

```
/Volumes/BATA_PHOTO/immich/
├── library/                 # Immich MANAGED store (bind -> /usr/src/app/upload)
│   ├── thumbs/  encoded-video/  profile/  backups/  upload/  library/
│                             # generated data; safe to delete = full re-scan
└── external/                # Immich EXTERNAL libraries (bind -> /mnt/external, read-only)
    ├── dad/                  # 조홍용 account library
    │   ├── picture/          # <- was ~/NAShdd_backup/picture
    │   └── hrcho/            # <- was ~/NAShdd_backup/hrcho
    ├── mom/                  # (empty for now)
    ├── chan/                 # (empty for now)
    ├── ji/                   # (empty for now)
    └── family_shared/        # shared originals
```

- Originals live under `external/<id>/` and are **never moved or written** by Immich.
  To hand a folder to a family member later, just move it under their `external/<id>/`
  folder on the HDD and re-scan.
- The internal-SSD copy at `~/NAShdd_backup/` is kept as the second copy until a
  proper backup target exists. Do not delete it yet.

## Immich account model

| account | email                  | initial pw | library                                        |
|---------|------------------------|------------|------------------------------------------------|
| dad     | dad@batagota.com (admin) | happytree | external: `/mnt/external/dad`, `/mnt/external/family_shared` |
| mom     | mom@batagota.com       | happytree  | external: `/mnt/external/mom`                   |
| chan    | chan@batagota.com      | happytree  | external: `/mnt/external/chan`                  |
| ji      | ji@batagota.com        | happytree  | external: `/mnt/external/ji`                    |

All existing backup content is assigned to **dad** initially and will be re-sorted
inside the Immich app later.

## Files
- `docker-compose.yml` : isolated Immich stack (server + postgres + redis)
- `.env` : environment / secrets
- Postgres data : Docker **named volume** `05_bata_photo_immich-pgdata` (lives on the
  Docker Desktop VM disk = internal SSD). A macOS bind mount (`./pgdata`) cannot be
  used — `initdb` fails with "data directory has wrong ownership" on virtiofs, so the
  `immich` database is never created. `pgdata.failed-20260831/` is that dead attempt.
- `data/`, `library/`, `pgdata*` (`.old` / `.failed`) : legacy local dirs, not mounted
  (kept as `.bak` / `.old`, safe to delete once the stack is confirmed good)

## Networking
- No reverse proxy needed. `cloudflared` (`~/.cloudflared/config.yml`) already routes
  `picture.batagota.com -> http://localhost:2283` directly.
- `IMMICH_TRUSTED_PROXIES=172.16.0.0/12` covers the Docker bridge that cloudflared
  connects through from the host.

## Important safety rules
1. Do not modify [10_AI_BATA/00_BATAGOTA/project.contract.yaml](../00_BATAGOTA/project.contract.yaml)
2. Do not modify [10_AI_BATA/00_BATAGOTA/scripts/run_mqtt_app_dashboard.py](../00_BATAGOTA/scripts/run_mqtt_app_dashboard.py)
3. Do not modify [10_AI_BATA/01_BATA_STOCK/backend/src/index.js](../01_BATA_STOCK/backend/src/index.js)
4. Use a separate folder and separate port from existing services
5. Route only `picture.batagota.com` to this service

## Deployment
1. Ensure the 6TB HDD is mounted at `/Volumes/BATA_PHOTO`.
2. Start Docker Desktop, and add `/Volumes/BATA_PHOTO` under
   Settings -> Resources -> File Sharing.
3. From this folder: `docker compose up -d` (do **not** `docker compose pull` —
   the cached server image is known-good with `pgvector/pgvector:pg16`).
4. Open `http://localhost:2283`, create the admin (dad), then the other 3 users.
5. Administration -> External Libraries: add `/mnt/external/dad` and
   `/mnt/external/family_shared` owned by dad; add each other `/mnt/external/<id>`
   owned by the matching user. Trigger a scan.
6. Verify `https://picture.batagota.com` from outside.

## Current state (2026-08-31)
- Stack up and healthy. Immich **v3.1.0**. API + web UI serve on `localhost:2283`
  and externally via `https://picture.batagota.com` (verified through the Cloudflare
  edge; the server's own `/etc/hosts` pins `picture.batagota.com` to 127.0.0.1 so a
  browser *on the server* won't reach it — external clients are unaffected).
- Accounts created: `dad@batagota.com` (admin, 조홍용), `mom@ / chan@ / ji@batagota.com`,
  all initial pw `happytree`, all flagged "must change password on first login".
- External libraries created + scanning: 조홍용→`/mnt/external/dad`,
  가족 공유→`/mnt/external/family_shared`, 엄마/찬/지→their folders. dad's ~33.7k
  assets registered on first pass; thumbnail / metadata / sidecar jobs run in the
  background for a while.
- `pmset disksleep` is already `0`. APFS externals auto-mount on boot.
- Docker Desktop `AutoStart` is **off** — after a reboot, launch Docker Desktop
  manually (or enable "Start Docker Desktop when you sign in" in its settings) or
  Immich won't come back up.

## Optional follow-ups
- Enable the `immich-machine-learning` service (commented in `docker-compose.yml`)
  for face recognition / smart search, pinned to the same version tag as the
  cached server image.
- Delete `*.old-20260831`, `pgdata.failed-20260831`, `test-immich-state-20260831.tar.gz`
  once the stack is confirmed good. Do **not** delete `~/NAShdd_backup/`.
