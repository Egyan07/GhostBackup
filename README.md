# GhostBackup

![GhostBackup banner](assets/banner.svg)

[![CI](https://img.shields.io/github/actions/workflow/status/Egyan07/GhostBackup/ci.yml?label=CI)](https://github.com/Egyan07/GhostBackup/actions)
[![License](https://img.shields.io/github/license/Egyan07/GhostBackup)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Egyan07/GhostBackup)](https://github.com/Egyan07/GhostBackup/releases)

GhostBackup copies folders from a Windows PC to one or two local SSDs. It runs on a daily schedule or when files change, encrypts each file with AES-256-GCM, checks every copy against a hash of the source, and writes the result to a SQLite log. When a run fails, it sends an email.

It also syncs encrypted copies to S3-compatible cloud storage, keeps a verified copy on a removable drive, guards against mass file changes and ransomware, and saves full disk images. You can build a Windows PE recovery USB or ISO for bare-metal restore. A central console collects status and alerts from several backup PCs.

It runs in a small accounting firm in the UK that has to keep seven years of daily records and did not want a cloud provider. Windows 10 and 11 only.

## Screenshots

| Dashboard | Live run | Restore |
|---|---|---|
| ![Dashboard](screenshots/Dashboard.png) | ![Live run](screenshots/Live%20Run.png) | ![Restore](screenshots/Restore.png) |

The alert email looks like this. Nothing is sent unless SMTP is on.

<img src="screenshots/Email%20Alerts.png" alt="Alert email" width="620">

## Install

**Installer.** Download `GhostBackup_Setup.exe` from the [releases page](https://github.com/Egyan07/GhostBackup/releases) and run it. It installs the app and adds the desktop and Start menu shortcuts.

**From source.** You need Windows 10 or 11, Python 3.10 or newer, Node.js 22 or newer, Rust (for the VSS snapshot service, the storage engine, the imaging helper and the recovery tool), and an SSD with room for the backups. Without Rust the app still runs, but open-file snapshots, deduplication, full disk images and recovery media are off.

```bat
git clone https://github.com/Egyan07/GhostBackup.git
cd GhostBackup
install.bat
start.bat
```

`install.bat` checks Python and Node, installs the dependencies, then asks for the source folder and the SSD paths. It writes `backend/config/config.yaml`, generates the encryption key and prints it once, so copy it somewhere else before you close the window.

## What a run does

1. On Windows, the app asks the GhostBackupVSS service for a read-only volume snapshot. Files are read from the snapshot, so open files such as QuickBooks `.QBW` are copied in a consistent state. If the service is off or missing, the backup reads the live folders and retries locked files once after the run.
2. The backup reads the source folders and finds new and changed files.
3. With deduplication on (the default), the Rust storage engine splits each file into content-defined chunks with a 512 KiB average size and compresses each chunk with zstd. Each unique chunk is stored once, compressed, then encrypted with AES-256-GCM. The file gets a small recipe that lists its chunks in order. Old whole-file backups stay restorable next to chunked backups. If you turn deduplication off, each file is copied and encrypted whole, as before.
4. Chunks and recipe files go to the primary SSD, then to the second SSD if you configured one. The original stays where it is.
5. Every new chunk and every whole-file copy is hashed and checked against the source hash. A mismatch fails that file and raises an alert. Pruning removes recipes and then deletes chunks that no remaining backup uses.
6. Every file result, run and config change goes into SQLite. The Logs page exports the run history as CSV.

A run starts from the schedule in `config.yaml`, or from the file watcher when something changes. The watcher waits 5 seconds after the last change before it starts, then holds off for 30 seconds. You can stop or start the watcher in **Settings → Real-time file watcher**, and the choice survives a restart. The watcher and the startup entry run after Windows login only, because encryption keys are per user.

The circuit breaker stops copying a source folder once more than 5 percent of its files have failed, provided at least three have failed. It sends an alert at that point instead of grinding through a broken drive.

The scheduler checks for stale verification every 12 hours. If the last check is more than 7 days old, or no check exists, it verifies the stored backups against their hashes and sends an alert if any file is corrupt or missing. You can also run a check from **Settings → Verify Integrity Now**.

The **Logs** page has a **PDF Report** button. It builds an A4 health report with the backup setup, protection status and the last 30 runs, and saves it to a PDF file through the save dialog.

## Protection and recovery

- **Ransomware guard.** Before a run, the app checks for mass changes or deletions, known ransomware file extensions, and canary files in each source folder. When a check hits, the backup stops and all backup runs and cloud sync stay paused until you resume in **Settings → Ransomware protection & offline copy**.
- **Offline drive copy.** The app copies the encrypted backup store to a removable drive, checks the manifest, then ejects the drive. Turn it on in the same Settings card.
- **Version history.** The **Version History** page lists saved versions of each file and restores a chosen version to its original location or another folder.
- **Full disk images.** The **Full Images** page creates an image of a physical disk every sector, skips empty space, and stores it as compressed and encrypted chunks in the normal store. Windows asks for administrator approval. Restore an image to a disk (bare metal) or to a VHDX file. The helper refuses the disk that holds Windows.
- **Recovery media.** The **Recovery Media** page builds a Windows PE ISO or USB drive with the standalone restore tool. It needs the Windows ADK and the WinPE add-on on the build PC. The build runs elevated and verifies the tool hash before it starts.
- **Central console.** A separate web app collects summary heartbeats (status, runs, alerts) from several backup PCs. It has Admin, Operator and Viewer roles, email alerts, an audit log and agent token rotation. It does not copy files or start remote runs. See [SETUP.md](SETUP.md#central-console).

## Retention

Daily snapshots are kept for 365 days. Weekly snapshots are kept for 2,555 days, which is seven years. The compliance floor of seven years cannot be lowered in the UI. A guard window of seven days stops pruning from touching recent backups. Old backups are pruned after each successful run, and the automatic prune can be turned off in **Settings → Retention Policy**.

The app provides the tools for a retention policy. It is not a compliance certificate, and the rules differ by country.

## Configuration

`backend/config/config.yaml` holds the SSD paths, source folders, encryption switch, deduplication switch (`dedup_enabled`), zstd compression level (`compression_level`, 0 to 22), schedule time and timezone, retention numbers, circuit breaker threshold and watcher timings. `backend/config/config.yaml.example` documents every key with the default value.

| Variable | When it is needed | What it holds |
|---|---|---|
| `GHOSTBACKUP_ENCRYPTION_KEY` | When encryption is on | AES-256 key, kept in Windows Credential Manager. If you lose it, the backups cannot be opened. |
| `GHOSTBACKUP_HKDF_SALT` | Recommended | Salt for key derivation, unique per installation |
| `GHOSTBACKUP_SMTP_PASSWORD` | When email is on | SMTP password. Gmail needs an App Password. |
| `GHOSTBACKUP_CLOUD_ACCESS_KEY_ID` | When cloud sync is on | S3 access key ID. The secret can go in Windows Credential Manager. |
| `GHOSTBACKUP_CLOUD_SECRET_ACCESS_KEY` | When cloud sync is on | S3 secret access key |
| `GHOSTBACKUP_ADK_ROOT` | Optional | Windows ADK root for recovery media builds if it is not in the default path |
| `GHOSTBACKUP_RECOVERY_TOOL` | Optional | Path to `ghostbackup-recovery.exe` for recovery media builds |
| `GHOSTBACKUP_API_PORT` | Optional | Backend port, 8765 by default |
| `GHOSTBACKUP_API_TOKEN` | Never | Generated for each launch by Electron |

`config.yaml` also holds `cloud`, `security` (ransomware guard), `offline` (removable drive copy), `console` (central console heartbeat) and `watcher.enabled` blocks. The console service has its own settings in `console.env.example`.

## Security

The backend listens on 127.0.0.1 only and checks an `X-API-Key` header on every route except `/health`. Electron generates that token with `crypto.randomBytes(32)` at each launch, and the backend compares it in constant time. Requests are rate limited.

The VSS service accepts requests only through a local named pipe. Only users in the `GhostBackup Users` group can read its token. Encrypted manifest snapshots use the same key as the backups. Full disk images run through an elevated helper with a one-time token, and the helper refuses the system disk. The central console is a separate service behind Caddy, with local accounts, rate-limited login, encrypted SMTP secrets and no direct public port.

The window runs with sandbox and context isolation on, under a CSP that pins `connect-src` and allows no `unsafe-eval`. Restore paths are checked for null bytes, `..` sequences and drive letters before anything is written.

Not covered: there has been no outside security audit, the API has no TLS because it never leaves the machine, and the key sits in Credential Manager with a `.env.local` fallback that CI uses. Those points are also in [SECURITY.md](SECURITY.md).

## Limits

- Windows only. There is no macOS or Linux build.
- Local drives and S3-compatible cloud storage only. No NAS or network share target.
- Open-file snapshots need the GhostBackupVSS service that the installer adds. Without it, a file with an exclusive lock is retried once after the run; if it is still locked, it is not backed up that day.
- Deduplication and compression need the Rust storage engine that `install.bat` and the installer build. Full disk images need the imaging helper, and recovery media need the recovery tool plus the Windows ADK and WinPE add-on.
- One desktop user per PC. The central console shows status and alerts only; there is no remote control, MFA, SSO or multi-tenant support.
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

## Restore

The Restore page lists the runs it can restore from. Pick a date, pick a library, then tick the files you want in the file list, or search by file name. If you tick no files, the whole library is restored. Run a dry-run preview and check the file list before anything is written. The preview marks files that already exist at the destination. Restore writes decrypted files to a folder you choose and never changes the encrypted backups.

Each restored file is checked against the hash recorded at backup time before it is put in place. A file that does not match is left out and listed as a failure. Files already at the destination are skipped unless you turn on Replace existing files. Files can go to a destination folder or back to their original locations.

The **Version History** page restores an earlier version of one file. The **Full Images** page restores a disk image to a disk or a VHDX file. The **Recovery Media** page builds a bootable Windows PE ISO or USB drive so you can restore an image without Windows.

Restore drills are tracked separately. The app reminds you at 30, 37 and 44 days if a drill has not been done, because a backup nobody has restored is a guess.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| "Port already in use" | The app is still running in the tray. Closing the window only hides it. Quit from the tray icon. |
| "Service stopped unexpectedly" | The Python dependencies are missing or broken. Run `pip install -r backend/requirements.txt` and relaunch. |
| No alert email | Check the SMTP settings and send the test message from Settings. Gmail needs an App Password on port 587. |
| Nothing runs on schedule | Check that the dot in the sidebar is green, then check `schedule.time` and the timezone in the config. |
| A file is missing on the SSD | Encrypted files are stored with the `.ghostenc` extension. Open them through the app, not Explorer. |
| Full image or recovery media asks for administrator approval | The imaging helper and DISM need admin rights. Approve the Windows prompt. |
| Recovery media build says ADK not found | Install the Windows ADK and the WinPE add-on, then reload the page. |
| Backups are paused | The ransomware guard hit a check. Check the alert and source files, then resume in Settings. |
| Console shows no agents | Create an enrollment code in the console, then call `POST /console/enroll` on the backup PC with the console URL and the code. |
| Updating | `git pull`, then `pip install -r backend/requirements.txt`, then `npm install --legacy-peer-deps` |

## Development

The window is React 18 with TypeScript in strict mode, running in Electron 45 and built by Vite. The backend is FastAPI with SQLite, APScheduler and Watchdog. Rust crates add the VSS service, storage engine, imaging helper and recovery tool. The central console is a separate FastAPI app with PostgreSQL, served by a Vite-built React UI under `src/console`.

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

CI runs the same commands on Ubuntu, plus a mypy pass, an OpenAPI schema check and a dependency audit for the packages that ship.

Contributions are welcome. Linux and macOS support, network share targets and end-to-end tests are the open items. Run the checks above before you open a pull request.

## Docs

- [SETUP.md](SETUP.md) install and first backup
- [RECOVERY.md](RECOVERY.md) lost key, corrupted database, failed SSD
- [OFFSITE.md](OFFSITE.md) keeping a copy away from the building
- [SECURITY.md](SECURITY.md) threat model and reporting
- [CHANGELOG.md](CHANGELOG.md) release history

## License

MIT. See [LICENSE](LICENSE).
