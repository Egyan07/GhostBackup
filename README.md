# GhostBackup

![GhostBackup banner](assets/banner.svg)

[![CI](https://img.shields.io/github/actions/workflow/status/Egyan07/GhostBackup/ci.yml?label=CI)](https://github.com/Egyan07/GhostBackup/actions)
[![License](https://img.shields.io/github/license/Egyan07/GhostBackup)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Egyan07/GhostBackup)](https://github.com/Egyan07/GhostBackup/releases)
[![Total tests](https://img.shields.io/badge/total%20tests-1378-brightgreen)](https://github.com/Egyan07/GhostBackup/actions)

GhostBackup is an encrypted backup app for Windows, Linux and macOS. It keeps copies of the folders your business cannot lose on local drives and in cloud storage. It guards those copies against ransomware and helps you get back to work after a lost file, a failed disk or a stolen laptop.

It was built for a small accounting firm in the UK that must keep seven years of daily records. It runs on Windows 10 and 11, on Linux (AppImage and deb packages) and on macOS (Intel and Apple Silicon DMG packages).

## Video

https://github.com/user-attachments/assets/8f569fa6-f7d9-4474-9efc-e9b3019c1c9c

30 seconds, with sound. [Full 1080p version](assets/GhostBackup-promo.mp4).

## What it does

- **Runs on a schedule and when files change.** Open files such as QuickBooks databases are read from a Windows snapshot, so work does not stop during a backup.
- **Saves space without losing history.** Files are split into chunks, compressed with zstd and stored once. Old whole-file backups stay restorable.
- **Encrypts every copy.** Chunks and files use AES-256-GCM. Each copy is checked against the source hash after it is written.
- **Keeps copies in several places.** Primary SSD, optional second SSD, S3-compatible cloud storage and a removable drive for offline copies.
- **Watches for ransomware.** Mass file changes, known ransom extensions and canary files can pause backups and cloud sync until you resume them.
- **Restores what you need.** One file, an earlier version, a whole folder as it was at a backup or a full disk. You can also build a Windows PE recovery USB or ISO.
- **Watches several PCs from one page.** The central console collects heartbeats, alerts and run history from each backup PC.
- **Keeps records for seven years.** Daily backups for 365 days, weekly backups for 2,555 days, an immutable window and a PDF health report.

## Screenshots

![Dashboard](screenshots/Dashboard.png)

| Restore | Version History |
|:---:|:---:|
| ![Restore](screenshots/Restore.png) | ![Version History](screenshots/Version%20History.png) |
| **Full Disk Images** | **Recovery Media** |
| ![Full Disk Images](screenshots/Full%20Images.png) | ![Recovery Media](screenshots/Recovery%20Media.png) |
| **Offsite Cloud Backup** | **Ransomware Guard and Offline Copy** |
| ![Cloud Backup](screenshots/Cloud%20Backup.png) | ![Ransomware Guard](screenshots/Security.png) |
| **Central Console** | **Alert Email** |
| ![Central Console](screenshots/Console%20Overview.png) | ![Alert Email](screenshots/Email%20Alerts.png) |

## Install

**Installer.** Download `GhostBackup_Setup.exe` from the [releases page](https://github.com/Egyan07/GhostBackup/releases) and run it. It adds desktop and Start menu shortcuts. The installer includes its own Python runtime, so you do not need to install Python or packages. Your settings, database, reports and `.env.local` live in `%APPDATA%\ghostbackup`.

**Linux packages.** Download `GhostBackup-*.AppImage` or `GhostBackup-*.deb` from the [releases page](https://github.com/Egyan07/GhostBackup/releases). Make the AppImage executable with `chmod +x` and run it, or install the deb with `sudo apt install ./GhostBackup-*.deb`. The packages include their own Python runtime. Linux supports local drives and S3-compatible cloud storage. SMB shares work on Windows and macOS only. VSS snapshots, full disk images and Windows PE recovery media are Windows only.

**macOS packages.** Download `GhostBackup-<version>-arm64.dmg` for Apple Silicon or `GhostBackup-<version>-x64.dmg` for Intel from the [releases page](https://github.com/Egyan07/GhostBackup/releases). Open the DMG and drag GhostBackup to Applications. The packages include their own Python runtime. The builds are unsigned, so the first time you open the app, right-click GhostBackup in Applications and choose **Open**, then **Open** again. You can also use **System Settings → Privacy & Security → Open Anyway**. Data lives in `~/Library/Application Support/GhostBackup`. macOS supports local drives, S3-compatible cloud storage and SMB shares. VSS snapshots, full disk images and Windows PE recovery media are Windows only.

**From source.** You need Windows 10 or 11, Linux or macOS, Python 3.10 or newer, Node.js 22 or newer, Rust from [rustup.rs](https://rustup.rs), and an SSD with room for the backups. Rust builds the VSS service, storage engine, imaging helper and recovery tool. Without Rust the app still runs, but open-file snapshots, deduplication, full images and recovery media are off.

On Windows:

```bat
git clone https://github.com/Egyan07/GhostBackup.git
cd GhostBackup
install.bat
start.bat
```

`install.bat` installs the dependencies, builds the Rust helpers, installs the VSS service (Windows asks for administrator rights), and asks where your files are and where the backups should go. It writes `backend/config/config.yaml` and prints the encryption key once. Copy the key to a safe place before you close the window. If you lose it, the backups cannot be opened.

On Linux, download the AppImage or `.deb` package from the [releases page](https://github.com/Egyan07/GhostBackup/releases). You do not need Python, Node.js or Rust. AppImage:

```bash
chmod +x GhostBackup-*.AppImage
./GhostBackup-*.AppImage
```

Deb package:

```bash
sudo apt install ./GhostBackup-*.deb
```

Source builds are for contributors. See [Development](#development).

More steps are in [SETUP.md](SETUP.md).

## How a backup works

When a run starts, GhostBackup asks the `GhostBackupVSS` service for a read-only snapshot of each drive on Windows. Files are copied from that snapshot, so open files such as `.QBW` databases are consistent. If the service is not running, or on Linux, the app reads the live folders and retries locked files once after the run.

The storage engine splits each file into content-defined chunks, compresses each chunk with zstd and stores each unique chunk once. Chunks and recipes are encrypted with AES-256-GCM and copied to the primary SSD, then to the second SSD if you set one. Each new chunk is checked against the source hash. A mismatch fails that file and raises an alert.

A run starts from the schedule in `config.yaml` or from the file watcher. The watcher waits 5 seconds after the last change, then holds off for 30 seconds. You can stop or start it in **Settings > Real-time file watcher**. The watcher runs while the app is open; the Windows startup entry starts it at login, and Linux has no login autostart yet. If more than 5 percent of a folder's files fail (at least three files), the circuit breaker stops that folder and alerts you. Every run, file result and config change goes into SQLite. The Logs page exports run history as CSV and builds a PDF health report.

### Headless CLI

On Linux or Windows you can run one backup, verify, restore or status check without the desktop app. The CLI looks for `.env.local` beside the config file or in its parent folders; pass `--env-file`, `--config` or `--db` to override.

```bash
python backend/cli.py status
python backend/cli.py backup --full
python backend/cli.py verify --source Documents
python backend/cli.py restore --run-id 1 --library Documents --destination /tmp/restore
```

`backup` returns exit code 0 only when every source succeeds. `verify` and `restore` return 0 when no file fails or is missing. Add `--overwrite` to a restore to replace files in the destination, or `--dry-run` to count files without writing.

### Background service

`python backend/service_runner.py run` runs the scheduler and watcher without the Electron window. It has no local HTTP API. It writes a state file (`ghostbackup-service.json` beside the config folder) and removes it on clean exit. It reads `.env.local` beside the config or in its parent folders; use `--env-file`, `--config`, `--db`, `--state-file` and `--log-file` to override paths.

Check or stop a running per-user service:

```bash
python backend/service_runner.py status
python backend/service_runner.py stop
```

On Linux, run it as a systemd user unit. Replace the paths with your checkout or install location:

```ini
# ~/.config/systemd/user/ghostbackup.service
[Unit]
Description=GhostBackup background backup service
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/you/GhostBackup
ExecStart=/usr/bin/python3 /home/you/GhostBackup/backend/service_runner.py run
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now ghostbackup.service
journalctl --user -u ghostbackup.service -f
```

On macOS, run the same command with a launchd LaunchAgent in `~/Library/LaunchAgents/com.ghostbackup.service.plist`. Use the bundled Python at `/Applications/GhostBackup.app/Contents/Resources/python/bin/python3`, the backend script at `/Applications/GhostBackup.app/Contents/Resources/backend/service_runner.py run`, and set `GHOSTBACKUP_CONFIG` to your config file. Load it with `launchctl load ~/Library/LaunchAgents/com.ghostbackup.service.plist`. The desktop app also has a **Start at Login** toggle in its menu bar menu.

On Windows, start the per-user daemon at login with Task Scheduler or `schtasks`:

```bat
schtasks /Create /SC ONLOGON /TN "GhostBackup Background Service" /RL LIMITED /F ^
  /TR "\"C:\Path\To\python.exe\" \"C:\Path\To\backend\service_runner.py\" run"
```

For a machine-wide Windows service, install `pywin32` as an administrator, put `config.yaml` in `C:\ProgramData\GhostBackup\config\config.yaml` and the secrets in `C:\ProgramData\GhostBackup\.env.local`, then run:

```bat
python -m pip install pywin32
python backend\service_windows.py install
python backend\service_windows.py start
```

Stop or remove it with `service_windows.py stop` and `service_windows.py remove`. Give the service account read and write access to `C:\ProgramData\GhostBackup`. A machine-wide service runs as its service account, not your desktop user: it does not read your per-user Windows Credential Manager or mapped drives. Put encryption, cloud and SMB secrets in the service's `.env.local`, and use local paths or full UNC paths.

The desktop app checks the service state file, including the machine-wide marker in `C:\ProgramData\GhostBackup\ghostbackup-service.json` on Windows. When the service is running, the app keeps its own scheduler and watcher off and rejects manual backups and watcher changes with a conflict message. Stop the service before taking over from the app. Restart the service after changing the schedule or sources in the app.

## Getting files back

The **Restore** page lists the runs you can restore from. Pick a date and a library, then tick the files you want or search by name. If you tick nothing, the whole library as it was at that backup is restored. Run a dry-run preview first. Restore writes decrypted files to a folder you choose or back to their original locations. Every restored file is checked against its backup hash, and existing files are skipped unless you turn on Replace existing files.

The **Version History** page lists saved versions of each file and restores a chosen version. The **Full Images** page makes a sector-by-sector image of a physical disk and restores it to a disk or a VHDX file. It uses an elevated helper and refuses the disk that holds Windows. The **Recovery Media** page builds a Windows PE ISO or USB drive with the standalone restore tool. It needs the Windows ADK and the WinPE add-on on the build PC.

Restore drills are tracked separately. If you have not restored anything for 30, 37 or 44 days, the app reminds you. A backup nobody has restored is only a guess.

## Ransomware and offline copies

Before each backup, the ransomware guard checks for mass changes or deletions, known ransom file extensions, and canary files in each source folder. When a check hits, the current run stops and backups, cloud sync and prune stay paused until you resume in **Settings > Ransomware protection & offline copy**. When you resume, the next backup of each source skips the guard once. Settings shows the saved baseline size and date.

In the same card you can turn on the offline drive copy. After each successful run, GhostBackup copies the encrypted backup store to a removable drive, verifies the manifest, then ejects the drive so it stays offline.

The weekly integrity check runs on its own. You can run it now with **Verify Integrity Now** in Settings. Any corrupt or missing file raises an alert.

## Cloud copies

GhostBackup can copy encrypted chunks and files to S3-compatible storage such as Backblaze B2, Cloudflare R2, Wasabi, AWS S3 or MinIO. Set it up in **Backup Config > Offsite cloud backup**. Encryption must be on. The secret key is stored in the system credential store (Windows Credential Manager or macOS Keychain).

`cloud.lock_days` (30 by default) stops cloud sync from deleting cloud objects newer than that window. For true immutability, set an Object Lock or retention rule on your bucket at the provider. The app does not control provider-side Object Lock.

## Central console

The central console is a separate FastAPI and PostgreSQL web app. Backup PCs send it summary heartbeats, and it shows agent health, last runs, open alerts, an audit log and an email outbox. It has Admin, Operator and Viewer roles. Heartbeats carry status only, not file names or content. The console does not copy files or start remote runs.

Admin accounts must set up authenticator-app MFA (TOTP) before they can use the console. Operators and Viewers can enable it from **Security**. Setup shows a QR code, the setup key and eight single-use recovery codes once. Each TOTP code works once; a replayed code is rejected. An admin can reset MFA for another user; that user must set it up again at next sign-in.

Optional OpenID Connect SSO adds a **Sign in with Google** or **Sign in with Microsoft** button. It works with any OIDC provider: Google, Microsoft Entra ID, Keycloak and Authentik. Configure `oidc_issuer`, `oidc_client_id`, `oidc_client_secret` and `oidc_allowed_domains` in `console.yaml` or the matching environment variables. SSO creates Viewer accounts for approved email domains; an admin promotes them. SSO accounts sign in through the provider, not with a local password or console TOTP. Local email/password login and the local admin stay available as break-glass.

Run it with Docker Compose and Caddy, or install it as a Windows service. The setup steps are in [SETUP.md](SETUP.md#central-console).

## Retention

Daily snapshots are kept for 365 days. Weekly snapshots are kept for 2,555 days, which is seven years. The seven-year compliance floor cannot be lowered in the UI. A seven-day guard window protects recent backups from prune, and a seven-day immutable window blocks deletion inside it. Prune runs after each successful run and can be turned off in **Settings > Retention Policy**.

The app gives you the tools for a retention policy. It is not a compliance certificate, and the rules differ by country.

## Configuration

For a source install, `backend/config/config.yaml` holds the paths, schedules, retention values, watcher timings and the `cloud`, `security`, `offline`, `console` and `smtp` blocks. For the installed app the same file is in `%APPDATA%\ghostbackup\config\config.yaml` on Windows, `~/.config/ghostbackup/config/config.yaml` on Linux or `~/Library/Application Support/GhostBackup/config/config.yaml` on macOS. `backend/config/config.yaml.example` documents every key with its default value. The console has its own settings in `console.env.example` and `backend/config/console.yaml.example`.

The primary and secondary target fields accept a local drive or an SMB UNC path such as `\\server\share\Backup` on Windows and macOS. Leave the SMB login blank to use the current OS user or an existing Finder mount, or save an optional username and password in the system credential store (Windows Credential Manager or macOS Keychain) from the Backup settings page. On macOS, saved credentials mount the share under `/Volumes`. SMB targets need encryption enabled.

| Variable | When it is needed | What it holds |
|---|---|---|
| `GHOSTBACKUP_ENCRYPTION_KEY` | When encryption is on | AES-256 key, kept in the system credential store with a `.env.local` fallback |
| `GHOSTBACKUP_HKDF_SALT` | Recommended | Salt for key derivation, unique per installation |
| `GHOSTBACKUP_SMTP_PASSWORD` | When email is on | SMTP password. Gmail needs an App Password. |
| `GHOSTBACKUP_CLOUD_ACCESS_KEY_ID` | When cloud sync is on | S3 access key ID |
| `GHOSTBACKUP_CLOUD_SECRET_ACCESS_KEY` | When cloud sync is on | S3 secret access key |
| `GHOSTBACKUP_ADK_ROOT` | Optional | Windows ADK root for recovery media builds |
| `GHOSTBACKUP_RECOVERY_TOOL` | Optional | Path to `ghostbackup-recovery.exe` for recovery media builds |
| `GHOSTBACKUP_API_PORT` | Optional | Backend port, 8765 by default |
| `GHOSTBACKUP_API_TOKEN` | Never | Generated for each launch by Electron |

## Security and limits

The backend listens on 127.0.0.1 only and checks an `X-API-Key` header on every route except `/health`. Electron creates that token at each launch and the backend compares it in constant time. Requests are rate limited. The VSS service accepts requests only through a local named pipe and only users in the `GhostBackup Users` group can read its token. The imaging helper runs elevated with a one-time token and refuses the system disk. The central console sits behind Caddy with local accounts, rate-limited login and encrypted SMTP and TOTP secrets.

There has been no outside security audit. The local API has no TLS because it never leaves the machine. Read [SECURITY.md](SECURITY.md) for the threat model.

Known limits:

- Windows, Linux and macOS are supported. macOS builds are unsigned Intel (x64) and Apple Silicon (arm64) packages.
- Local drives and S3-compatible cloud storage work on all three platforms. SMB network shares are supported on Windows and macOS; other network shares such as NFS are not supported.
- Open-file snapshots need the GhostBackupVSS service. Without it, a locked file is retried once and skipped if it stays locked.
- Deduplication and compression need the Rust storage engine. Full images need the imaging helper. Recovery media need the recovery tool, the Windows ADK and the WinPE add-on. VSS snapshots, full disk images and recovery media are Windows only.
- One desktop user per PC. The central console has no remote control or multi-tenant support. Admin accounts require TOTP MFA; Operators and Viewers can enable it. Optional OIDC SSO works with approved email domains and creates Viewer accounts.
- The watcher runs while the app is open. Background service mode has no local HTTP API and does not reload config edits until it restarts. Linux has no automatic login startup entry; use the systemd user unit example. Windows and macOS have a startup toggle in the app menu; use the launchd or systemd example for background-only mode.
- File size tested up to 1 TB with a sparse file (small data extents). Also tested with a 56 GB compressible file and a 1 GiB mixed-data file (50% random, 30% zeros, 20% text). Dense 500 GB or 1 TB files and mixed real-world libraries have not been tested yet.
- If the encryption key is lost from every location, the data is gone. There is no recovery path by design.

## Development

The desktop app is React 18 with TypeScript in strict mode, running in Electron 45 and built by Vite. The backend is FastAPI with SQLite, APScheduler and Watchdog. Rust crates add the VSS service, storage engine, imaging helper and recovery tool. The central console is a separate FastAPI app with PostgreSQL and a Vite-built React UI under `src/console`.

```bash
pip install -r backend/requirements.txt
npm install --legacy-peer-deps
npm run dev          # Vite on port 3000 plus Electron
```

On Linux, build the AppImage and deb packages with `python scripts/bundle_python.py && npm run build && npx electron-builder --linux --publish never`. On macOS, use `python scripts/bundle_python.py && npm run build && npx electron-builder --mac --x64 --publish never` (or `--arm64` for Apple Silicon).

| Check | Command |
|---|---|
| Backend tests (856) | `pytest backend/tests -v` |
| Frontend tests (353) | `npm run test:frontend` |
| Electron tests (134) | `npm run test:electron` |
| Rust tests (35) | `cargo test --manifest-path vss-service/Cargo.toml` (same for `imaging-helper` and `recovery-tool`) |
| Console UI build | `npm run build:console` |
| Coverage | `npm run test:coverage` |
| Types | `npm run typecheck` |
| Lint | `npm run lint` |
| Formatting | `npm run format:check` |

CI runs these checks on Ubuntu, plus Electron tests, a mypy pass, an OpenAPI schema check and a dependency audit for the packages that ship. A Windows job runs the sparse-file, real local SMB-share and 1 GiB mixed-data checks. Linux, macOS (Intel and Apple Silicon) and Windows packaging jobs run the packaged app smoke test and an encrypted backup, verify and restore through the packaged backend; tagged builds attach the Linux AppImage and deb, and the macOS DMG and zip files, to the release.

For a dense large-file run, use `scripts/large_mixed_backup.py`. It defaults to 500 GiB on `D:\GhostBackupTest`. Add `--size-gb 1024` for 1 TiB, `--size-mb 1024` for a quick run, or `--keep` to keep the test files.

## API

The desktop backend has 61 endpoints. Everything except `/health` needs the API key. Set `GHOSTBACKUP_ENABLE_DOCS=1` to serve `/docs` and `/openapi.json` while the app runs. The central console is a separate app with 34 endpoints under `/api`.

<details>
<summary>Endpoint list</summary>

| Group | Method | Path |
|---|---|---|
| Core | GET | `/health` |
| Core | GET | `/health/deep` |
| Core | GET | `/dashboard` |
| Monitor | GET | `/ssd/status` |
| Monitor | POST | `/ssd/test` |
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
| Restore | GET | `/restore/status` |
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

## If something goes wrong

| Symptom | Cause and fix |
|---|---|
| "Port already in use" | The app is still running in the tray. Quit it from the tray icon. |
| "Service stopped unexpectedly" | Python dependencies are missing or broken. Run `pip install -r backend/requirements.txt` and relaunch. |
| No alert email | Check SMTP settings and send the test message from Settings. Gmail needs an App Password on port 587. |
| Nothing runs on schedule | Check that the dot in the sidebar is green, then check `schedule.time` and the timezone in the config. |
| A file is missing on the SSD | Files are encrypted and stored as `.ghostenc` files or chunks. Open them through the app, not Explorer. |
| Full image or recovery media asks for administrator approval | The imaging helper and DISM need admin rights. Approve the Windows prompt. |
| Recovery media build says ADK not found | Install the Windows ADK and the WinPE add-on, then reload the page. |
| Backups are paused | The ransomware guard hit a check. Check the alert and source files, then resume in Settings. |
| Console shows no agents | Create an enrollment code in the console, then call `POST /console/enroll` on the backup PC with the console URL and the code. |
| Updating | `git pull`, then `pip install -r backend/requirements.txt`, then `npm install --legacy-peer-deps` |

## Docs

- [SETUP.md](SETUP.md) install, first backup, full images, recovery media and central console
- [RECOVERY.md](RECOVERY.md) lost key, corrupted database, failed SSD and bare-metal restore
- [OFFSITE.md](OFFSITE.md) keeping a copy away from the building
- [SECURITY.md](SECURITY.md) threat model and reporting
- [CHANGELOG.md](CHANGELOG.md) release history

Contributions are welcome. Multi-tenant support is an open item.

## License

MIT. See [LICENSE](LICENSE).
