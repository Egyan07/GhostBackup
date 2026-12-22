# GhostBackup

![GhostBackup banner](assets/banner.svg)

[![CI](https://img.shields.io/github/actions/workflow/status/Egyan07/GhostBackup/ci.yml?label=CI)](https://github.com/Egyan07/GhostBackup/actions)
[![License](https://img.shields.io/github/license/Egyan07/GhostBackup)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Egyan07/GhostBackup)](https://github.com/Egyan07/GhostBackup/releases)

GhostBackup protects Windows PCs from data loss, ransomware and disk failure. It copies folders to local SSDs, syncs encrypted copies to S3-compatible cloud storage, keeps a verified copy on a removable drive, and saves full disk images. It can also build a bootable Windows PE recovery drive. A central console shows the status and alerts of several backup PCs in one place.

It runs on Windows 10 and 11. Every file is encrypted with AES-256-GCM, deduplicated and compressed with zstd, then checked against the source hash. It was built for a small UK accounting firm that must keep seven years of daily records.

## Features

| Area | What it does |
|---|---|
| Scheduled and live backups | Runs daily and when files change. Uses VSS snapshots for open files. Deduplicates chunks and compresses with zstd. |
| Storage targets | Primary SSD, optional second SSD, S3-compatible cloud storage, and a removable drive for offline copies. |
| Encryption and checks | AES-256-GCM on every chunk and whole-file copy. Source hash check after every write. Weekly automatic verification. |
| Ransomware guard | Checks for mass changes, known ransom extensions and canary files. Pauses backups and cloud sync when a check hits. |
| Restore | Restore whole runs or selected files. Dry-run preview, hash check, version history, and restore drill reminders. |
| Bare-metal recovery | Full disk images to the encrypted store. Restore to a disk or a VHDX file. Build WinPE ISO or USB recovery media. |
| Central console | Separate web app with agent heartbeats, alerts, roles, audit log and email alerts. |
| Compliance | Daily retention for 365 days, weekly retention for 2,555 days, immutable window, and a PDF health report. |

## Screenshots

| Dashboard | Restore |
|:---:|:---:|
| ![Dashboard](screenshots/Dashboard.png) | ![Restore](screenshots/Restore.png) |
| **Version History** | **Full Disk Images** |
| ![Version history](screenshots/Version%20History.png) | ![Full disk images](screenshots/Full%20Images.png) |
| **Recovery Media** | **Offsite Cloud Backup** |
| ![Recovery media](screenshots/Recovery%20Media.png) | ![Cloud backup](screenshots/Cloud%20Backup.png) |
| **Ransomware Guard and Offline Copy** | **Central Console** |
| ![Ransomware guard](screenshots/Security.png) | ![Central console](screenshots/Console%20Overview.png) |

Alert emails look like this. Nothing is sent unless SMTP is on.

<img src="screenshots/Email%20Alerts.png" alt="Alert email" width="620">

## Quick Start

**Installer.** Download `GhostBackup_Setup.exe` from the [releases page](https://github.com/Egyan07/GhostBackup/releases) and run it. It adds the desktop and Start menu shortcuts.

**From source.** You need Windows 10 or 11, Python 3.10 or newer, Node.js 22 or newer, Rust from [rustup.rs](https://rustup.rs), and an SSD with room for the backups. Rust builds the VSS service, storage engine, imaging helper and recovery tool. Without Rust the app still runs, but open-file snapshots, deduplication, full images and recovery media are off.

```bat
git clone https://github.com/Egyan07/GhostBackup.git
cd GhostBackup
install.bat
start.bat
```

`install.bat` installs the dependencies, builds the Rust helpers, installs the VSS service (Windows asks for administrator rights), asks for the source folder and SSD paths, then writes `backend/config/config.yaml` and generates the encryption key. Copy the key to a safe place before you close the window. If you lose it, the backups cannot be recovered.

More setup steps are in [SETUP.md](SETUP.md).

## How a Backup Run Works

1. **Snapshot.** GhostBackup asks the `GhostBackupVSS` service for a read-only volume snapshot. Files are read from the snapshot, so open files such as QuickBooks `.QBW` are copied in a consistent state. If the service is off, the backup reads the live folders and retries locked files once.
2. **Scan.** The app reads the source folders and finds new and changed files.
3. **Chunk and encrypt.** With deduplication on, the Rust storage engine splits each file into content-defined chunks with a 512 KiB average size, compresses each chunk with zstd, stores each unique chunk once, then encrypts it with AES-256-GCM. Each file gets a small recipe that lists its chunks in order. If deduplication is off, each file is copied and encrypted whole.
4. **Copy.** Chunks and recipes go to the primary SSD, then to the second SSD if you set one. The original files stay where they are.
5. **Verify.** Every new chunk and whole-file copy is hashed and checked against the source hash. A mismatch fails that file and raises an alert.
6. **Record.** Every file result, run and config change goes into SQLite. The Logs page exports run history as CSV and builds a PDF health report.

A run starts from the schedule in `config.yaml` or from the file watcher. The watcher waits 5 seconds after the last change, then holds off for 30 seconds. You can stop or start it in **Settings > Real-time file watcher**. The watcher and startup entry work after Windows login only, because encryption keys are per user.

The circuit breaker stops a source folder when more than 5 percent of its files fail, provided at least three fail. The scheduler checks verification every 12 hours. If the last check is more than 7 days old, it verifies the stored backups and alerts on corrupt or missing files.

## Protection

- **Ransomware guard.** Before a run, the app checks for mass changes or deletions, known ransom file extensions, and canary files in each source folder. When a check hits, the backup stops and all backup runs, cloud sync and prune stay paused until you resume in **Settings > Ransomware protection & offline copy**.
- **Offline drive copy.** The app copies the encrypted backup store to a removable drive, verifies the manifest, then ejects the drive. Turn it on in the same Settings card.
- **Cloud copy.** GhostBackup copies encrypted chunks and files to S3-compatible storage such as Backblaze B2, Cloudflare R2, Wasabi, AWS S3 or MinIO. Set it up in **Backup Config > Offsite cloud backup**. Encryption must be on. `cloud.lock_days` stops sync from deleting recent cloud objects. Configure Object Lock on your bucket for true immutability.
- **Integrity check.** Run **Verify Integrity Now** in Settings, or let the weekly check do it. A corrupt or missing file raises an alert.

## Recovery

The **Restore** page lists available runs. Pick a date, pick a library, then tick files or search by name. If you tick no files, the whole library is restored. Run a dry-run preview first. Restore writes decrypted files to a folder you choose or back to their original locations. Each file is checked against its backup hash. Existing files are skipped unless you turn on Replace existing files.

The **Version History** page lists saved versions of each file and restores a chosen version. The **Full Images** page creates an image of a physical disk every sector using an elevated helper, and restores an image to a disk or a VHDX file. The helper refuses the disk that holds Windows. The **Recovery Media** page builds a Windows PE ISO or USB drive with the standalone restore tool. It needs the Windows ADK and the WinPE add-on on the build PC.

Restore drills are tracked separately. The app reminds you at 30, 37 and 44 days if a drill has not been done.

## Central Console

The central console is a separate FastAPI and PostgreSQL web app. It receives summary heartbeats from backup PCs and shows agent health, last runs, open alerts, an audit log and an SMTP alert log. Roles are Admin, Operator and Viewer. Heartbeats carry summary data only, not file names or content. The console does not copy files or start remote runs.

Deploy it with Docker Compose and Caddy, or install it as a Windows service. See [SETUP.md](SETUP.md#central-console).

## Retention

Daily snapshots are kept for 365 days. Weekly snapshots are kept for 2,555 days, which is seven years. The seven-year compliance floor cannot be lowered in the UI. A seven-day guard window stops prune from touching recent backups. A seven-day immutable window blocks deletion inside it. Prune runs after each successful run and can be turned off in **Settings > Retention Policy**.

The app provides the tools for a retention policy. It is not a compliance certificate, and the rules differ by country.

## Configuration

`backend/config/config.yaml` holds the SSD paths, source folders, encryption switch, deduplication switch (`dedup_enabled`), zstd level (`compression_level`, 0 to 22), schedule, retention values, circuit breaker threshold, watcher timings, and the `cloud`, `security`, `offline`, `console` and `smtp` blocks. `backend/config/config.yaml.example` documents every key with its default value. The console has its own settings in `console.env.example` and `backend/config/console.yaml.example`.

| Variable | When it is needed | What it holds |
|---|---|---|
| `GHOSTBACKUP_ENCRYPTION_KEY` | When encryption is on | AES-256 key, kept in Windows Credential Manager with a `.env.local` fallback. If you lose it, the backups cannot be opened. |
| `GHOSTBACKUP_HKDF_SALT` | Recommended | Salt for key derivation, unique per installation |
| `GHOSTBACKUP_SMTP_PASSWORD` | When email is on | SMTP password. Gmail needs an App Password. |
| `GHOSTBACKUP_CLOUD_ACCESS_KEY_ID` | When cloud sync is on | S3 access key ID |
| `GHOSTBACKUP_CLOUD_SECRET_ACCESS_KEY` | When cloud sync is on | S3 secret access key |
| `GHOSTBACKUP_ADK_ROOT` | Optional | Windows ADK root for recovery media builds if it is not in the default path |
| `GHOSTBACKUP_RECOVERY_TOOL` | Optional | Path to `ghostbackup-recovery.exe` for recovery media builds |
| `GHOSTBACKUP_API_PORT` | Optional | Backend port, 8765 by default |
| `GHOSTBACKUP_API_TOKEN` | Never | Generated for each launch by Electron |

## Security

The backend listens on 127.0.0.1 only and checks an `X-API-Key` header on every route except `/health`. Electron generates that token with `crypto.randomBytes(32)` at each launch, and the backend compares it in constant time. Requests are rate limited.

The VSS service accepts requests only through a local named pipe. Only users in the `GhostBackup Users` group can read its token. Encrypted manifest snapshots use the same key as the backups. Full disk images run through an elevated helper with a one-time token, and the helper refuses the system disk. The recovery media build verifies the tool SHA-256 before it starts. The central console is a separate service behind Caddy, with local accounts, rate-limited login, encrypted SMTP secrets and no direct public port.

The window runs with sandbox and context isolation on, under a CSP that pins `connect-src` and allows no `unsafe-eval`. Restore paths are checked for null bytes, `..` sequences and drive letters before anything is written.

There has been no outside security audit. The API has no TLS because it never leaves the machine. See [SECURITY.md](SECURITY.md) for the threat model.

## Limits

- Windows only. There is no macOS or Linux build.
- Local drives and S3-compatible cloud storage only. No NAS or network share target.
- Open-file snapshots need the GhostBackupVSS service. Without it, a locked file is retried once after the run and skipped if it stays locked.
- Deduplication and compression need the Rust storage engine. Full disk images need the imaging helper. Recovery media need the recovery tool, the Windows ADK and the WinPE add-on.
- One desktop user per PC. The central console shows status and alerts only. It has no remote control, MFA, SSO or multi-tenant support.
- The watcher and startup entry work after user login only, because encryption keys are per user.
- Tested up to about 50 GB. Larger libraries have not been tested.
- If the encryption key is lost from every location, the data is gone. There is no recovery path by design.

## API

The desktop backend has 59 endpoints. Everything except `/health` needs the API key. The schema is served at `/openapi.json` while the app runs. The central console is a separate app with 27 endpoints under `/api`.

<details>
<summary>Endpoint list</summary>

| Group | Method | Path |
|---|---|---|
| Core | GET | `/health` |
| Core | GET | `/health/deep` |
| Core | GET | `/dashboard` |
| Monitor | GET | `/ssd/status` |
| Monitor | GET | `/vss/status` |
| Monitor | GET | `/alerts` |
| Monitor | POST | `/alerts/{alert_id}/dismiss` |
| Monitor | POST | `/alerts/dismiss-all` |
| Runs | POST | `/run/start` |
| Runs | POST | `/run/stop` |
| Runs | GET | `/run/status` |
| Runs | GET | `/runs` |
| Runs | GET | `/runs/export` |
| Runs | GET | `/runs/{run_id}` |
| Runs | GET | `/runs/{run_id}/logs` |
| Runs | GET | `/runs/{run_id}/files` |
| Runs | POST | `/verify` |
| Reports | GET | `/reports/health` |
| Restore | POST | `/restore` |
| Config | GET | `/config` |
| Config | PATCH | `/config` |
| Config | POST | `/config/reset` |
| Config | GET | `/config/audit` |
| Config | POST | `/config/sites` |
| Config | PATCH | `/config/sites/{site_name}` |
| Config | DELETE | `/config/sites/{site_name}` |
| Settings | PATCH | `/settings/smtp` |
| Settings | POST | `/settings/smtp/test` |
| Settings | PATCH | `/settings/retention` |
| Settings | POST | `/settings/prune` |
| Settings | POST | `/settings/encryption/generate-key` |
| Settings | GET | `/settings/drill-status` |
| Watcher | GET | `/watcher/status` |
| Watcher | POST | `/watcher/start` |
| Watcher | POST | `/watcher/stop` |
| Cloud | GET | `/cloud/status` |
| Cloud | PATCH | `/settings/cloud` |
| Cloud | POST | `/cloud/test` |
| Cloud | POST | `/cloud/sync` |
| Cloud | GET | `/cloud/runs` |
| Cloud | GET | `/cloud/runs/{run_id}` |
| Cloud | GET | `/cloud/runs/{run_id}/files` |
| Cloud | POST | `/cloud/restore` |
| Security | GET | `/security/status` |
| Security | PATCH | `/settings/security` |
| Security | POST | `/security/resume` |
| Security | POST | `/security/offline/copy` |
| Versions | GET | `/versions` |
| Versions | GET | `/versions/history` |
| Images | GET | `/images/status` |
| Images | POST | `/images/start` |
| Images | POST | `/images/{image_id}/verify` |
| Images | POST | `/images/{image_id}/restore` |
| Recovery | GET | `/recovery-media/status` |
| Recovery | POST | `/recovery-media/start` |
| Console | GET | `/console/status` |
| Console | PATCH | `/settings/console` |
| Console | POST | `/console/enroll` |
| Console | POST | `/console/sync` |

</details>

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| "Port already in use" | The app is still running in the tray. Quit it from the tray icon. |
| "Service stopped unexpectedly" | Python dependencies are missing or broken. Run `pip install -r backend/requirements.txt` and relaunch. |
| No alert email | Check SMTP settings and send the test message from Settings. Gmail needs an App Password on port 587. |
| Nothing runs on schedule | Check that the dot in the sidebar is green, then check `schedule.time` and the timezone in the config. |
| A file is missing on the SSD | Encrypted files are stored with the `.ghostenc` extension or as chunks. Open them through the app, not Explorer. |
| Full image or recovery media asks for administrator approval | The imaging helper and DISM need admin rights. Approve the Windows prompt. |
| Recovery media build says ADK not found | Install the Windows ADK and the WinPE add-on, then reload the page. |
| Backups are paused | The ransomware guard hit a check. Check the alert and source files, then resume in Settings. |
| Console shows no agents | Create an enrollment code in the console, then call `POST /console/enroll` on the backup PC with the console URL and the code. |
| Updating | `git pull`, then `pip install -r backend/requirements.txt`, then `npm install --legacy-peer-deps` |

## Development

The desktop app is React 18 with TypeScript in strict mode, running in Electron 45 and built by Vite. The backend is FastAPI with SQLite, APScheduler and Watchdog. Rust crates add the VSS service, storage engine, imaging helper and recovery tool. The central console is a separate FastAPI app with PostgreSQL and a Vite-built React UI under `src/console`.

```bash
pip install -r backend/requirements.txt
npm install --legacy-peer-deps
npm run dev          # Vite on port 3000 plus Electron
```

| Check | Command |
|---|---|
| Backend tests (687) | `pytest backend/tests -v` |
| Frontend tests (321) | `npm run test:frontend` |
| Electron tests (119) | `npm run test:electron` |
| Rust tests | `cargo test --manifest-path vss-service/Cargo.toml` (same for `imaging-helper` and `recovery-tool`) |
| Console UI build | `npm run build:console` |
| Coverage | `npm run test:coverage` |
| Types | `npm run typecheck` |
| Lint | `npm run lint` |
| Formatting | `npm run format:check` |

CI runs these checks on Ubuntu, plus a mypy pass, an OpenAPI schema check and a dependency audit for the packages that ship.

Contributions are welcome. Linux and macOS support, network share targets and end-to-end tests are open items. Run the checks above before you open a pull request.

## Docs

- [SETUP.md](SETUP.md) install, first backup, full images, recovery media and central console
- [RECOVERY.md](RECOVERY.md) lost key, corrupted database, failed SSD and bare-metal restore
- [OFFSITE.md](OFFSITE.md) keeping a copy away from the building
- [SECURITY.md](SECURITY.md) threat model and reporting
- [CHANGELOG.md](CHANGELOG.md) release history

## License

MIT. See [LICENSE](LICENSE).
