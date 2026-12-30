# 📋 Changelog

All notable changes to GhostBackup are documented here.

---

## v4.2.1 — Startup Fix

### Fixed
- **App did not open after v4.2.0.** The sidebar showed the `package.json` author object as text (React error #31). It now shows the author name as plain text.

## v4.2.0 — macOS, Linux, MFA, SSO and Large Files

### Added
- **macOS support.** Unsigned Intel and Apple Silicon DMG and zip packages. Local drives, S3-compatible cloud storage, SMB shares, the system credential store, a Start at Login toggle and a launchd service example.
- **Linux packages.** AppImage and deb packages with a bundled standalone Python runtime. Local drives, S3-compatible cloud storage and a systemd user service example.
- **SMB network share targets.** Primary and secondary targets can be Windows or macOS SMB shares. Credentials stay in the system credential store.
- **Large and sparse files.** Sparse files up to 1 TB copy only written data. The mixed-data check covers a 1 GiB file, and the maximum file size setting is raised.
- **Background service.** The scheduler and watcher run without the Electron window, with a per-user daemon, state file, Windows machine service and systemd or launchd examples.
- **Console TOTP MFA.** Authenticator-app MFA is required for admins and optional for operators and viewers. Setup shows a QR code, setup key and eight single-use recovery codes. Each TOTP code works once; a replayed code is rejected.
- **Console OIDC SSO.** Optional OpenID Connect sign-in works with Google, Microsoft Entra ID, Keycloak and Authentik. Approved email domains create Viewer accounts. Local login stays available as break-glass.

### Fixed
- **CI and packaging.** Added Linux and macOS packages, fixed standalone Python bundling, Linux package metadata and macOS storage linker flags. Fixed mypy checks and the SMB restore test setup.

### Tests
- 856 backend tests, 353 frontend tests, 134 Electron tests and 35 Rust tests.

### Upgrade notes
- The console database migration adds a TOTP replay counter automatically.

## v4.1.2 — Restore Progress and Watcher Fix

### Fixed
- **Repeat restore progress.** Starting a second restore no longer shows the previous restore's 100% progress before the new restore begins. The panel shows "Restoring files…" until live progress arrives.
- **Stopped watcher stays stopped.** Adding, changing or removing a source folder no longer starts the file watcher when the saved watcher setting is off. If the watcher was running while off, a source change now stops it.

### Tests
- 766 backend tests, 345 frontend tests and 133 Electron tests.

## v4.1.1 — Live Progress and Startup Polish

### Added
- **Live backup progress.** Backup now shows Scanning first, then live percent, data written and the current file during large copies. It no longer sits at 0% while files copy.
- **Live restore progress.** Restore now shows percent, bytes written, the current file and a moving progress bar while it runs. Cloud restore uses the same panel.
- **Animated startup screen and light title bar.** GhostBackup opens with the animated GhostBackup splash, and the Windows title bar uses the light theme without a menu bar.

### Fixed
- **Dashboard progress banner.** The active backup banner shows Scanning or the current file and refreshes every second while a backup runs.
- **Failed runs in history.** Failed, cancelled and interrupted runs no longer appear in version history, latest files or restore lists.
- **Encryption salt status and drive refresh.** Settings reports when the custom HKDF salt is active, and the backup configuration page refreshes drive status correctly.

### Tests
- 764 backend tests, 344 frontend tests and 133 Electron tests.

### Upgrade notes
- Install v4.1.1 over v4.1.0 to get live backup and restore progress.

## v4.1.0 — Reliability, Recovery and Polish

### Fixed
- **Backup cancellation and interrupted runs.** Cancel now waits for cleanup, and a new backup is blocked until the cancelled run stops. If GhostBackup closes during a backup, the next start marks the run as interrupted and shows a warning.
- **Incremental restore.** Restore now includes the latest version of every file as of the selected backup, not only files changed in that run. Deleted files can be restored too. The Restore page marks incremental runs and explains this.
- **Ransomware guard baseline and resume.** Each completed backup saves a baseline of the files present. Resume backups skips the guard once for the next backup of each source and recreates canary files. Settings shows the saved baseline size and date.
- **Locked files.** Locked or unreadable files are reported instead of skipped silently. GhostBackup retries failed locked files once. Failed files make the run partial or failed, and the report and alerts show the error.
- **Invalid settings.** The API returns HTTP 400 with a clear message for bad schedule, timezone, URL path, compression or SMTP values. A bad config file is backed up and repaired on load.
- **Run CSV export.** The export route now returns CSV. Export includes skipped file counts and guards against spreadsheet formula injection. Run History has an Export CSV button.
- **Console and Settings details.** A new console agent shows Encryption: Unknown until the first heartbeat. Settings explains when the watcher is stopped with sources configured. Startup and deep health checks count files instead of copies. The key path wraps and keeps its label on one line.

### Tests
- 756 backend tests, 339 frontend tests and 133 Electron tests.

### Upgrade notes
- A malformed `config.yaml` is copied to a timestamped backup before GhostBackup repairs it.

## v4.0.2 — Key Backup Prompt and Smoke Test

### Added
- **First-run key backup dialog.** The installed app shows the encryption key and the `.env.local` path once. Users can copy the key before they continue.
- **Key controls in Settings.** Settings shows the key file path and has Copy Key and Show/Hide Key buttons.
- **Packaged app smoke test.** CI builds the unpacked Windows app, launches it, and checks health, encryption, the config file, the database, the key file and reports.

### Changed
- The setup guide covers the installed app data folder and first-run key backup.

## v4.0.1 — Installer Startup Fix

### Fixed
- **Installed app starts without a system Python install.** The Windows installer now includes a bundled Python runtime and all backend packages.
- **Packaged app reads its backend from `resources\backend`.** The backend no longer tries to run from inside `app.asar`.
- **Writable data folder.** Packaged builds store `config.yaml`, `ghostbackup.db`, reports and `.env.local` in `%APPDATA%\ghostbackup`.
- **First-run encryption key.** The first launch generates a Fernet key and HKDF salt in `.env.local`, so the backend starts with encryption on.
- **Cleaner installer payload.** Local virtual environments, databases, configs and tests are excluded from the package.

### Added
- **UI motion and polish.** Page and panel entrances, card hover depth, sidebar active marker, progress shimmer, skeleton shimmer, modal and alert transitions, and splash animation.

## v4.0.0 — Cloud Sync, Ransomware Guard, Imaging and Central Console

### Added
- **S3-compatible cloud sync.** Upload encrypted chunks and files to S3-compatible storage, test the connection, sync on demand or after each run, and restore from cloud runs. Large files stream in multipart uploads.
- **Ransomware guard and offline copy.** Mass-change, ransom-extension and canary checks pause backups and cloud sync until you resume. An offline drive copy verifies the encrypted store, checks the manifest, then ejects the drive.
- **Version history.** Restore earlier versions of a single file.
- **Full disk images.** Make an encrypted disk image through an elevated helper. Restore it to a disk or a VHDX file. The helper refuses the system disk.
- **Recovery media.** Build a Windows PE ISO or USB drive with the standalone recovery tool to restore an image without Windows.
- **Central console.** A separate FastAPI + PostgreSQL web app collects summary heartbeats, alerts and audit events from several backup PCs. Roles are Admin, Operator and Viewer. Includes SMTP alerts, enrollment codes and agent token rotation. Docker Compose and Windows service installers are included.
- **Watcher setting.** The watcher can be stopped or started in Settings and the choice survives a restart. A single-instance startup entry runs after login only.

### Security
- **VSS service hardening.** Request size limits, blocking snapshot work off the async runtime, durable state writes, a 120-second timeout, and a `GhostBackup Users` group with read access to the token and snapshot folder.
- **Encrypted manifest snapshots.** SSD and offline manifest snapshots are encrypted when backup encryption is on.
- **Atomic writes.** Manifest, chunk and storage-engine writes use temp files, fsync and atomic replace.
- **Imaging helper and recovery media guards.** Constant-time token compare, request line cap, zero-size target rejection, system disk guard, recovery tool hash check and ISO SHA-256 output.
- **Console hardening.** Proxy trust only when configured, owner-only setup token file, hashed agent tokens that can be rotated, rate-limited login and enrollment.

### Fixed
- Watcher ignores its own temporary files and triggers only on create, modify, delete and move events.
- Offline copy blocks eject when the copied manifest fails verification.
- Cloud downloads stream to disk with fsync before use.
- The Dashboard shows the last run's folder status again.

### Upgrade notes
- Run the installer or `install.bat` again to update the VSS service ACLs with the `GhostBackup Users` group.
- Cloud sync needs backup encryption to be on. Set an Object Lock rule on the bucket for provider-side immutability.

### Tests
- 688 backend tests, 321 frontend tests, 17 VSS, 7 imaging helper and 11 recovery tool Rust tests.

## v3.4.3 — Auto Verify, Partial Restore and PDF Health Report

### Added
- **Weekly auto verify.** The scheduler checks every 12 hours. If the last verification is more than 7 days old, or no check exists, it verifies the backups and sends an alert if any file is corrupt or missing.
- **Pick files to restore.** The Restore page now lists every file in the chosen library, with search and checkboxes. Leave all boxes empty to restore the whole library.
- **PDF health report.** The Logs page has a PDF Report button. The app builds an A4 report with setup details, protection status and the last 30 runs, and saves it to a PDF file through the save dialog.

### Fixed
- **Health report text wrapping.** Long paths in the report wrap at the edge. Short values such as the retention line no longer break in the middle of a word.

### Tests
- 440 backend tests (was 433), 274 frontend tests (was 272) and 119 Electron tests.

## v3.4.2 — Restore Path, Watcher and Drill Fixes

### Fixed
- **Watcher keeps changes during the cooldown.** A file saved while the cooldown is running now triggers a backup when the cooldown ends. Before, the change was dropped.
- **Dry-run preview shows the real restore path.** The preview now checks the same folder path that restore writes to, so files inside subfolders show the right "already on disk" state.
- **Restore target check is exact.** A folder whose name starts with the restore folder (for example `Restore2` next to `Restore`) is no longer accepted.
- **Restore keeps the folder tree when the source folder is gone.** Files with the same name in different folders no longer land on the same path.
- **No drill reminder on day one.** The monthly drill timer now counts from the first backup run, not from install day.
- **Release notes show the installer SHA256.** The checksum is added by the build workflow. The old release-notes workflow is removed.
- **`OFFSITE.md`** now renders correctly on GitHub.

### Tests
- 433 backend tests (was 425).

## v3.4.1 — Retention, Mirror SSD and Restore Fixes

### Fixed
- **Weekly retention now works.** Prune now keeps the newest run of each ISO week until `weekly_days` (2,555 days by default), so the seven-year weekly snapshots survive past the 365-day daily window. Before this, everything older than 365 days was deleted.
- **The second SSD is no longer write-only.** The mirror path is recorded on each file row (database schema v5), pruned with the primary copy, and checked by verify.
- **Restore checks every file.** Each restored file is hashed and compared with the recorded hash before it is placed. A mismatch is reported as a failure and no file is left in the destination.
- **Restore no longer overwrites silently.** Files already at the destination are skipped by default. The dry-run preview marks them, and a new Replace existing files switch turns overwrites on when you want them.
- **Stable ordering for equal timestamps.** Audit, drill, log and run queries now sort by id as a tiebreaker.

### Tests
- 425 backend tests (was 407) and 272 frontend tests (was 270).

## v3.4.0 — CSP Hardening, Input Validation & Release Automation

### Security
- **Fine-grained CSP directives**: replaced broad `default-src 'self'` with 10 specific directives — `script-src 'self'`, `style-src 'self' 'unsafe-inline'`, `connect-src` pinned to API ports only, `object-src 'none'`, `frame-ancestors 'none'`, `base-uri 'self'`, `form-action 'self'`.
- **30 new input validation tests** (`test_input_validation.py`): path traversal (8 tests), oversized payloads/JSON bombs (5), shell/config injection (10), auth edge cases (7).
- **15 new Electron CSP behavioral tests** (`csp.test.mjs`): validates each directive is present and correctly configured in production headers.

### CI/CD
- **Release automation**: `build.yml` now auto-generates release notes from commits on tag push.
- **Release notes checksum**: the build workflow adds the installer SHA256 checksum and installation instructions to the release notes.

### Testing
- **675+ tests passing** — 407 backend + 260+ frontend + 77 electron.

---

## v3.3.0 — Test Coverage, Code Quality & CI Fixes

### Testing
- **4 new frontend test files**: AlertBell (30+ cases), ErrorBoundary (22 cases), LiveRun (28+ cases), LogsViewer (30+ cases) — all previously untested.
- **Electron tests rewritten**: 33 string-matching tests replaced with 62 behavioral tests covering IPC round-trips, preload bridge verification, CSP header validation, and BrowserWindow security settings.
- **Frontend coverage**: ~60% → 75%+ statement coverage. All 6 pages and all 8 components now have dedicated tests.
- **630+ tests passing** — 377 backend + 260+ frontend + 62 electron.

### Code Quality
- **Prettier added**: `.prettierrc` with consistent formatting rules. `npm run format` and `npm run format:check` scripts.
- **Husky pre-commit hooks**: format check + lint run automatically before every commit.
- **ESLint fix script**: `npm run lint:fix` for auto-fixable issues.

### Cleanup
- **17 dead .jsx/.js files removed**: old JavaScript duplicates left behind after TypeScript migration. 2,141 lines of dead code deleted.

### CI
- **Node 20 → 22 across all workflows**: lint, security, and build jobs updated to match `engines` field (`>=22.0.0`).
- **Coverage condition fixed**: was checking `matrix.node-version == '20'` (never true), now correctly checks `'22'`.
- **Prettier format check in CI**: added to lint job before TypeScript and ESLint checks.
- **npm cache removed from lint/security jobs**: was causing `npm install` exit code 127 failures.

### Package Metadata
- **`engines`**: `{ "node": ">=22.0.0" }` — enforces Node 22+ requirement.
- **`repository`**, **`bugs`**, **`homepage`**, **`license`** fields added to `package.json`.

---

## v3.2.0 — Security Hardening, TypeScript & CI Overhaul

### TypeScript Migration
- **Full frontend TypeScript conversion**: all 17 source files migrated from JS/JSX to TS/TSX with strict mode enabled.
- **Shared type definitions** (`types.ts`): 20+ interfaces covering API responses, config, alerts, run status, and restore results.
- **Window bridge typing** (`global.d.ts`): `window.ghostbackup` Electron IPC bridge fully typed.
- **`tsconfig.json`**: strict, `react-jsx`, bundler module resolution, no emit.
- **ESLint upgraded**: `typescript-eslint` parser added for TS/TSX files.
- **`tsc --noEmit` in CI**: TypeScript type checking added to the lint job.

### Electron Tests
- **73 new Electron main-process tests** (`electron/tests/main.test.mjs`): covers env file parsing, backend health polling, API token generation, credential validation, notification server auth, preload bridge API surface, IPC handler registration, CSP configuration, and credential persistence.
- **Separate vitest config** for Electron tests (`vitest.electron.config.js`).

### Security
- **Assert guards replaced** (`api.py`, `syncer.py`): 9 `assert` statements replaced with `if/raise RuntimeError` — assertions are stripped by Python's `-O` flag, so security checks must not depend on them.
- **Path traversal hardened** (`api.py`): restore endpoint now checks raw path for `..` segments and null bytes *before* `.resolve()`, which silently normalizes `..` away. Windows drive-letter validation added.
- **Encryption fail-hard mode** (`syncer.py`): `require_encryption` config flag now logs `SECURITY WARNING` and raises on missing key, preventing silent fallback to unencrypted backups.
- **CSV formula injection blocked** (`LogsViewer.tsx`): exported CSV cells starting with `=`, `+`, `-`, `@`, `\t`, `\r` are prefixed with a single quote to prevent Excel formula execution.
- **Restore concurrency guard** (`api.py`): `_restore_active` flag with `try/finally` prevents overlapping restore operations that could corrupt the destination.
- **Thread-safe dashboard reads** (`api.py`): `_get_active_run_snapshot()` returns a mutex-guarded copy of `_active_run`, preventing partial reads from concurrent threads.
- **0 npm vulnerabilities**: upgraded vite 5→7, vitest 1→4, plugin-react 4→5 — eliminates all 6 moderate esbuild/vite CVEs.

### Frontend
- **Page-level error boundary** (`ErrorBoundary.tsx`, `GhostBackup.tsx`): `PageErrorBoundary` component with `key={screen}` auto-resets on navigation. Catches per-page render crashes without tearing down the whole app.

### Documentation
- **Disaster recovery guide** (`RECOVERY.md`): 6 recovery scenarios (lost key, corrupted DB, deleted `.env.local`, SSD failure, app won't start, corrupted files) with step-by-step instructions and prevention checklist.

### CI
- **mypy type narrowing** (`api.py`): added `typing.cast()` calls after `if not all([...]): raise` guards — mypy cannot narrow types through `all()`, causing 26 `union-attr` errors.
- **Electron 33 -> 41** (`package.json`): bumped to fix 15 high-severity CVEs (ASAR bypass, IPC vulnerabilities, use-after-free).
- **lodash override** (`package.json`): forced `4.18.1` to fix code injection and prototype pollution CVEs in transitive dependency.
- **OpenAPI schema validation**: new CI job validates FastAPI auto-generated schema (31 endpoints) and uploads `openapi.json` as artifact.
- **TypeScript CI gate**: `tsc --noEmit` runs in the lint job alongside eslint and mypy.

### Testing
- 89 new tests: Electron main process (73), assert-guard verification (4), path traversal (2), encryption fallback (2), error boundary (3), CSV sanitization (4), restore concurrency (1)
- **599 tests passing** — 377 backend + 149 frontend + 73 electron (see v3.3.0 for updated counts)

---

## v3.1.0 — CI Hardening & Windows Installer

### CI/CD
- **Coverage gates enforced**: backend 90% (`--cov-fail-under=90`), frontend 60% statements. CI fails if coverage drops.
- **Dedicated E2E job**: API-level integration tests (health → backup → verify) run as a separate CI job after unit tests pass.
- **Coverage artifacts**: backend and frontend coverage reports uploaded as CI artifacts (7-day retention).
- **mypy type checking**: core backend modules (`api.py`, `syncer.py`, `config.py`, `manifest.py`) checked in CI with gradual typing config.

### Distribution
- **Windows NSIS installer**: `build.yml` workflow builds a one-click Windows installer on version tags (`v*`). Installer uploaded as GitHub Release asset automatically.

### Testing
- **API-level E2E test**: `test_e2e_ci.py` boots the real FastAPI app with TestClient against a temp config — tests the full health → config → backup → verify cycle with no mocks on core path.
- **510 tests passing** — 368 backend + 142 frontend

---

## v3.0.0 — Security, Monitoring & Compliance

### Security
- **Keyring encryption key protection** (`config.py`): Secrets migrate to Windows Credential Manager via `keyring` library. Env var fallback for CI/headless. Key storage method shown in Settings and `/health` endpoint.
- **Backup immutability window** (`syncer.py`, `config.py`): Backups within `immutable_days` (default 7) cannot be deleted by any prune operation. Configurable, minimum 7 days.

### Monitoring
- **Startup self-check** (`api.py`): On launch, 5 random files from the last backup are verified against the manifest. Critical alert if any are corrupt or missing.
- **Deep health endpoint** (`api.py`): `GET /health/deep` returns SSD status, backup age, encryption, spot-check, scheduler, drill status, and overall assessment for external monitoring tools.

### Compliance
- **Restore drill tracking** (`manifest.py`, `scheduler.py`): Every non-dry-run restore is automatically recorded as a drill. Scheduler escalates reminders: info at 30 days, warn + email at 37, critical + email at 44 days. Drill history viewable via API. Schema v4 migration.

### Developer Experience
- **Structured error codes** (`errors.py`): All key API errors return `{code, message, fix}`. 18 codes (GB-E001 to GB-E061) documented in SETUP.md. Frontend displays actionable fix suggestions.
- **E2E integration test** (`test_e2e_pipeline.py`): Full backup → verify → restore → byte-compare pipeline test with real encryption. 3 test variants.

### Testing
- **480 tests passing** — 338 backend + 142 frontend (up from 338 + 134)

---

## v2.9.1 — Security Hardening & Code Review Fixes

### Security
- **Encryption fail-hard mode** (`syncer.py`): if encryption is enabled in config but the key is missing or initialisation fails, the app now **refuses to start** instead of silently running unencrypted. Critical for accounting firms handling sensitive data.
- **Key fingerprint no longer accesses private API** (`syncer.py`): `key_fingerprint` now uses the stored derived key bytes instead of reaching into `AESGCM._key` — immune to `cryptography` library upgrades breaking key rotation detection.
- **SSD path validation** (`config.py`): `ssd_path` and `secondary_ssd_path` now reject null bytes and URLs, preventing path injection via the config API.

### Reliability
- **Manifest DB rotation** (`api.py`): after every backup run, the manifest database is now backed up with a timestamped filename. The 3 most recent copies are kept — protects against corruption overwriting the only backup copy.
- **Notification server port conflict resolution** (`electron/main.js`): port 8766 now runs through the same `killPortConflict()` check as the API port (8765), preventing silent notification failure.
- **Thread-safe run status reads** (`api.py`): `/run/status` and `/dashboard` now return snapshot copies of `_active_run` under the run mutex, preventing partial reads from the thread pool.

### Frontend
- **Verify endpoint returns results** (`api.py`, `Settings.jsx`): the `/verify` endpoint is now synchronous — the UI correctly displays verified/corrupt/missing counts instead of showing all zeros.
- **Expanded timezone dropdown** (`BackupConfig.jsx`): timezone selector expanded from 3 to 13 options covering UK, Europe, Americas, and Asia-Pacific.

### Fixes
- **Version sync**: `api.py` now correctly reports v2.9.1 (was stuck on 2.8.0)
- **`.gitignore` fix**: split concatenated `start.batsrc/coverage/` into two proper entries
- **`_record_file_count`** (`manifest.py`): moved from class variable to instance variable for correctness

---

## v2.9.0 — Desktop Notifications, CSV Audit Log, Dark/Light Theme & CI Coverage

### Notifications
- **Desktop toast on backup completion** (`reporter.py`): success runs now fire a Windows desktop notification via the Electron notify server — all three outcomes (success, partial, failed) now show a toast

### Frontend
- **Dark/light theme toggle** (`GhostBackup.jsx`, `styles.css`): ☀️/🌙 button in the topbar; choice persists via `localStorage`
- **Export audit log as CSV** (`api.py`, `api-client.js`, `LogsViewer.jsx`): `GET /runs/export` endpoint returns all run history as a downloadable CSV; Export CSV button added to the Logs page Run History panel
- **ESLint globals fix** (`eslint.config.js`): added `localStorage` to browser globals

### CI / Tooling
- **Frontend coverage** (`vite.config.js`, `package.json`, `ci.yml`): `npm run test:coverage` generates v8 coverage report; CI runs coverage on Node 20 — baseline **62.54%** statements
- `@vitest/coverage-v8@1.6.1` added as dev dependency

### Testing
- **338 backend + 134 frontend = 472 tests**, all passing

---

## v2.8.0 — Dashboard & Restore Frontend Tests

### Testing
- **`dashboard.test.jsx`** (35 tests): loading state, error state, stat strip, active run banner, run history/heatmap, next scheduled run countdown, SSD storage, folder status table, auto-refresh interval
- **`restore.test.jsx`** (31 tests): loading state, error state, run list (failed run filtering), library selection, destination path, dry-run toggle, restore button, restore result panel, warning banner
- Frontend total: **60 → 134 tests** across 6 test files, all passing
- **Total: 338 backend + 134 frontend = 472 tests passing**

---

## v2.7.0 — WAL Checkpoint, Key Fingerprint Tracking & Backup Job Integration Tests

### Reliability
- **WAL checkpoint after every run** (`manifest.py`): `finalize_run()` now calls `PRAGMA wal_checkpoint(PASSIVE)` after each run commit — prevents unbounded WAL file growth on long-running installations

### Security
- **Encryption key fingerprint tracking** (`syncer.py`, `manifest.py`, `api.py`): Each backed-up file now stores a 16-hex-char SHA-256 fingerprint of the derived AES key in the `key_fingerprint` column (schema v3). On restore, if the stored fingerprint doesn't match the current key, a warning is logged before decryption — detects key rotation without re-encryption of historical backups
- `_CryptoHelper.key_fingerprint` property — first 16 hex chars of SHA-256 of the 32-byte AES key, safe to store in the DB
- `LocalSyncer.key_fingerprint` property — exposes crypto fingerprint as a public property

### Testing
- **11 integration tests for `run_backup_job`** (`test_backup_job.py`): covers success path (no files, with files, skipped count, full backup flag), failure paths (SSD not ready, no sources, copy failure, already running, missing source folder), and source filtering
- `api.py` coverage: 66% → **81%**
- **Total: 325 → 338 backend tests passing, 88% → 90% overall coverage**

---

## v2.6.0 — Security Hardening, Reliability & Architecture Completion

### Security
- **Per-installation HKDF salt** (`config.py`, `syncer.py`): `GHOSTBACKUP_HKDF_SALT` env var replaces the hardcoded static salt used to derive the AES-256-GCM key from the Fernet key material. Falls back to the static default for backward compatibility with existing encrypted backups. Existing installs are unaffected; new installs should set this on first launch.
- `electron/main.js`: `GHOSTBACKUP_HKDF_SALT` added to `ALLOWED_KEYS` and `credentials:status`

### Reliability
- **`.ghosttmp` orphan cleanup** (`syncer.py`): `LocalSyncer.__init__` now scans the SSD for leftover `.ghosttmp` files from interrupted runs and removes them at startup
- **`record_file()` periodic commit** (`manifest.py`): file records are committed to SQLite every 100 inserts — reduces crash data loss window from the entire run to the last 100 files

### Architecture
- **`run_backup_job` fully injected** (`api.py`): all `_config`, `_manifest`, `_reporter`, `_syncer`, `_scheduler` globals replaced with injected parameters throughout the backup job body. Falls back to module globals when called from the scheduler or watcher (which cannot use `Depends()`)
- **`PATCH /config` returns `ignored_keys`** (`config.py`, `api.py`): unknown keys in a config update are now surfaced in the response instead of being silently dropped
- **Real schema migration** (`manifest.py`): `_migrate()` now reads the current `schema_version`, applies numbered delta migrations in order, and commits each step atomically. `_SCHEMA_VERSION = 2` adds `library_summary` column via `ALTER TABLE`

### Frontend
- **Visibility-aware alert polling** (`AlertBell.jsx`): the 15s alert poll is skipped when `document.visibilityState !== 'visible'` — eliminates background API calls when the window is hidden

### Testing
- 6 new tests: `update()` `ignored_keys`, `hkdf_salt` default + env override, schema version on fresh DB, migration idempotency, `db_path` property
- **Total: 319 → 325 backend tests passing**

---

## v2.5.3 — Public API Completion, Test Expansion & Bug Fix

### Backend — Encapsulation
- **`LocalSyncer.encryption_active` property** — replaces direct `_crypto.enabled` access from `api.py`
- **`ManifestDB.db_path` property** — replaces direct `_path` access from `api.py`

### Backend — Bug Fix
- **`generate_health_report` crash fixed** — `_HEALTH_REPORT_TEMPLATE` used `.format()` on a string containing CSS curly braces, raising `KeyError` on every health report generation. Replaced with `.replace()` calls.

### Testing
- 10 new `BackupScheduler` tests — lifecycle, retry logic, `reset_missed_alert`. Coverage: 28% → 70%
- 9 new `Reporter` tests — `_send_email`, `send_test_email`, `generate_health_report`. Coverage: 56% → 71%
- **Total: 300 → 319 backend tests, 85% → 88% overall coverage**

---

## v2.5.2 — Exception Specificity & Test Coverage Expansion

### Backend
- **Exception specificity in `syncer.py`** — `restore_files` and `verify_backups` broad `except Exception` blocks narrowed to `(PermissionError, OSError, RuntimeError)`

### Testing
- 8 new `FileWatcher` unit tests — lifecycle: start, stop, reload, idempotency, dispatch safety. `watcher.py` coverage: 56% → 92%
- 7 new API endpoint tests — watcher start/stop, prune, dashboard, SSD status
- **Total: 285 → 300 tests, 83% → 85% coverage**

---

## v2.5.1 — Config Schema Validation

### Backend
- **Input validation on `ConfigManager.update()`** — validates `schedule_time` (HH:MM), `timezone` (IANA), `concurrency` (1–32), `max_file_size_gb` (1–100), `circuit_breaker_threshold` (0.0–1.0), `exclude_patterns` (list of strings). Invalid values raise `ValueError` → HTTP 400.
- 7 new validation tests in `test_config.py`. **Total: 278 → 285 tests**

---

## v2.5.0 — Complete Dependency Injection

### Backend
- **Full DI coverage** — all 25 remaining endpoints now declare dependencies via `Depends()` instead of module globals
- **`/health` version fix** — version string now reads from `app.version` dynamically instead of hardcoded `"2.3.2"`
- **`_do_prune` fully injected** — config, syncer, and reporter passed through from endpoint into background task

---

## v2.4.3 — Internal API Hardening & Zero Lint Warnings

### Backend
- **`FileWatcher.is_running` property** — replaces direct `_running` attribute access
- **`BackupScheduler.reset_missed_alert()`** — public method replaces direct `_missed_alerted` mutation
- **`manifest.log()` commits immediately** — log entries no longer at risk of loss on crash

### Frontend / Tooling
- **Zero ESLint warnings** — `no-unused-vars` rule ignores PascalCase (JSX components)

---

## v2.4.2 — Remove Dead Lock, Wire DI into Endpoint Bodies, Log Notify Failures

### Backend
- **`_active_run_lock` dead code removed** — unified to single `_run_mutex` threading.Lock
- **DI completed in endpoint bodies** — `restore`, `verify`, `smtp/test` endpoints use injected deps
- **Silent failure fixed** — `_desktop_notify` errors now logged at DEBUG level

---

## v2.4.1 — Fix get_config Name Collision, Unify Run Lock, Manifest Close Race

### Backend
- **`get_config` name collision fixed** — dep provider renamed to `provide_config`
- **Dual-lock unified** — `run_backup_job` uses `_run_mutex` throughout
- **`manifest.close()` race fixed** — `_conn.close()` moved inside lock

---

## v2.4.0 — Phase 1 Polish

### Frontend
- **React Error Boundary** (`src/components/ErrorBoundary.jsx`, `src/main.jsx`): class component catches uncaught render errors and shows a recoverable "Something went wrong" screen instead of a blank white page.
- **CSS class extraction** (`src/styles.css`): modal overlay/box/title, key-display, stat-card, and ssd-status-card styles extracted into named classes.

### Backend
- **Rate limiting** (`backend/api.py`, `backend/requirements.txt`): slowapi rate limits on 5 sensitive endpoints — `/run/start` (10/min), `/restore` (5/min), `/verify` (5/min), `/settings/smtp/test` (3/min), `/settings/encryption/generate-key` (5/min).
- **FastAPI dependency providers** (`backend/api.py`): `get_config()`, `get_manifest()`, `get_scheduler()`, `get_reporter()`, `get_syncer()`, `get_watcher()` wired into rate-limited endpoints via `Depends()`.

---

## v2.3.2 — Code Review & Reliability Hardening

### Backend
- **Configurable watcher timings** (`config.yaml`, `watcher.py`): `debounce_seconds` and `cooldown_seconds` are now read from `config.yaml` under a `watcher:` block (defaults: 15s / 120s) instead of being hardcoded constants.
- **asyncio.Lock lifespan fix** (`api.py`): `asyncio.Lock()` is now created inside the FastAPI lifespan context rather than at module import time, preventing "attached to a different event loop" errors on Python 3.10+.
- **`GHOSTBACKUP_DB_PATH` env override** (`manifest.py`): the SQLite database path can now be overridden via the `GHOSTBACKUP_DB_PATH` environment variable, making standalone backend runs outside the project directory simpler.
- **Reporter template fix** (`reporter.py`): resolved a Jinja2 template rendering edge case that produced malformed HTML in email reports when folder summary data was absent.
- **`os` import added** (`manifest.py`): missing `import os` added to support the `GHOSTBACKUP_DB_PATH` env var lookup without a `NameError` at startup.

### Frontend & Electron
- **Dynamic app version in sidebar** (`electron/main.js`, `electron/preload.js`, `src/GhostBackup.jsx`): the sidebar now reads version and author from `package.json` via contextBridge IPC instead of hardcoding them, so version bumps automatically appear in the UI.

### CI / Tooling
- **`npm ci` in CI** (`.github/workflows/ci.yml`): replaced `npm install` with `npm ci` for reproducible, lockfile-exact dependency installs in all CI runs.
- **Test debounce speed-up** (`backend/tests/test_watcher.py`): watcher debounce test now uses `debounce_seconds=0.1` so the suite runs in milliseconds rather than waiting the full 15s default.

### Repository
- **`.gitignore` cleanup**: removed stale artifact patterns that were no longer generated by the build.

---

## v2.3.1 — Post-Release Patch

### Bug Fixes
- **Sidebar layout fix** (`splash.css`, `GhostBackup.jsx`): splash screen `body` styles were bleeding into the main app layout, causing the sidebar to expand and collapse unpredictably across pages. Splash styles are now scoped to a `body.splash-active` class that is removed once the app is ready.
- **Port cleanup on quit** (`main.js`): closing the app via File → Exit or tray → Quit now kills any process still holding port 8765, preventing "port already in use" errors on next launch.
- **`wmic` replaced with `tasklist`** (`main.js`): `wmic` is deprecated and unavailable on some Windows 11 configurations. Port conflict detection now uses `tasklist /FI "PID eq <pid>"` which works on all supported Windows versions.

### Dependency & Tooling
- **`cryptography` pinned to 44.0.2**: `msal` (Microsoft SharePoint auth) requires `cryptography<45`. CVE-2026-26007 and CVE-2026-34073 are acknowledged and suppressed in CI via `pip-audit --ignore-vuln` until `msal` relaxes its constraint.
- **ESLint v9 flat config migration** (`eslint.config.js`): migrated from legacy `.eslintrc` to `eslint.config.js` flat config format required by ESLint v9. Added browser and Node globals to fix false-positive `no-undef` errors in CI.

### Repository Hygiene
- **`start.bat` removed from repo**: this file is generated by `install.bat` with machine-specific paths and should never be committed. Added to `.gitignore`.

---

## v2.3.0 — Security Hardening, Performance & Test Coverage

### Critical Security Fixes
- **Timing-safe API token comparison** (`api.py`): replaced plain `!=` string comparison with `hmac.compare_digest()` to prevent timing-based side-channel attacks.
- **Path traversal validation** (`api.py`, `syncer.py`): restore endpoint now validates destination path and blocks `..` path segments. Both API layer and syncer enforce this as defence-in-depth.
- **Encryption key versioning** (`syncer.py`): encrypted files now include a version byte (`_ENCRYPTION_VERSION = 0x01`) in the header, enabling future key rotation without breaking old backups. Critical for 7-year compliance retention.
- **Electron `shell:open-path` validation** (`main.js`): IPC handler now validates the path exists and is a directory before opening, preventing arbitrary file/executable execution from a compromised renderer.
- **Credential injection prevention** (`main.js`): values written to `.env.local` are sanitized — newline, carriage return, double quote, and backslash characters are rejected.
- **Notification server body limit** (`main.js`): HTTP notification server on port 8766 now caps request body at 10KB to prevent memory exhaustion from local processes.
- **Dependencies updated**: `cryptography` 42.0.5 → 46.0.5, `fastapi` 0.111.0 → 0.135.2, `pydantic` 2.7.0 → 2.12.5, `uvicorn` 0.29.0 → 0.34.0, `python-multipart` 0.0.9 → 0.0.22, `PyYAML` 6.0.1 → 6.0.2, `xxhash` 3.4.1 → 3.5.0, `electron` 31.0.0 → 33.3.1.
- **`package-lock.json` synced**: regenerated to match `package.json` — fixes `npm ci` failures in CI.
- **CI security auditing** (`ci.yml`): added `pip-audit` and `npm audit` job to catch vulnerable dependencies automatically.

### Important Fixes
- **Race condition eliminated** (`api.py`): `/run/start` and `/run/stop` now acquire `_run_mutex` before checking or mutating `_active_run`, preventing duplicate concurrent runs.
- **SQLite batch commits** (`manifest.py`): removed per-record `commit()` calls from `record_file()` and `log()`. Added `flush()` method called after each library scan — major performance improvement for large backups.
- **Chromium sandbox enabled** (`main.js`): `sandbox: true` in BrowserWindow reduces attack surface.
- **Production CSP headers** (`main.js`): Content-Security-Policy now set for both dev and production builds.
- **Config encapsulation** (`config.py`, `syncer.py`): added `encryption_config_enabled` property.
- **SMTP key whitelisting** (`config.py`): `update_smtp()` uses an explicit key allowlist.
- **Query parameter bounds** (`api.py`): `limit` capped at 1000, `offset` minimum 0.
- **Mount point matching** (`syncer.py`): replaced `startswith()` with `Path.is_relative_to()`.
- **Async desktop notify** (`api.py`): wrapped blocking `http.client` call in `asyncio.to_thread()`.
- **LiveRun polling fix** (`LiveRun.jsx`): replaced `setInterval` with `useRef`-based `setTimeout`.
- **ESLint restored in CI** (`ci.yml`): lint job now runs `npm run lint`.
- **CI syntax check** (`ci.yml`): replaced hardcoded file list with `python -m compileall backend/ -q`.

### Minor Fixes
- **Timezone consistency** (`watcher.py`): `datetime.now()` → `datetime.now(timezone.utc)`.
- **UTC string handling** (`LiveRun.jsx`): normalizes Python's `+00:00` suffix to `Z` before parsing.
- **Memory leak fix** (`LogsViewer.jsx`): `URL.revokeObjectURL()` called after CSV export.
- **Dynamic version chip** (`GhostBackup.jsx`): fetches version from IPC instead of hardcoded `v2.0.0`.
- **Duplicate exclusion check** (`BackupConfig.jsx`): prevents adding duplicate patterns.
- **Platform-aware restore path** (`RestoreUI.jsx`): defaults to Linux path on non-Windows.
- **Keyboard accessibility** (`GhostBackup.jsx`): nav items have `role="button"`, `tabIndex`, `onKeyDown`.
- **Coverage threshold** (`ci.yml`): raised from 60% to 70%.
- **Node 22 LTS** (`ci.yml`): added to frontend test matrix.

### New Tests (21 tests across 4 new files)

| File | Tests |
|------|-------|
| `test_syncer_copy.py` | 6 — `copy_file()`: basic, atomic write, checksum, dirs, encryption, secondary SSD |
| `test_syncer_restore.py` | 5 — `restore_files()`: basic, decryption, path traversal blocked, dirs, missing file |
| `test_syncer_verify.py` | 3 — `verify_backups()`: intact, corrupted, missing |
| `test_watcher.py` | 5 — `_SourceHandler`: debounce, cooldown, UTC timezone, ghosttmp ignored, exclusions |
| `test_manifest.py` | +1 — `flush()` batch commit verification |

---

## v2.1.0 — Security Fixes, Streaming Encryption & Production Hardening

### Critical Fixes
- **Streaming AES-256-GCM encryption** (`syncer.py`): replaced Fernet's whole-file-in-memory encryption with chunked AES-256-GCM streaming — memory usage is now constant regardless of file size. Legacy Fernet-encrypted backups are auto-detected and decrypted transparently.
- **Thread-safe `_active_run` mutations** (`api.py`): added `threading.Lock` around all compound operations on the shared run state dict.

### Important Fixes
- **`datetime.utcnow()` replaced** (`manifest.py`, `api.py`, `syncer.py`): all deprecated calls replaced with `datetime.now(timezone.utc)` for Python 3.12+ compatibility.
- **CI lint job fixed** (`ci.yml`): removed duplicate flake8 step, restored ESLint.
- **Secondary SSD infinite-recursion guard** (`syncer.py`): added `_skip_secondary` parameter to `copy_file()`.
- **Notification server authenticated** (`main.js`, `api.py`): port 8766 now validates `X-API-Key` header.
- **`ThreadPoolExecutor` shutdown** (`api.py`): changed to `shutdown(wait=True, cancel_futures=True)`.
- **CORS `"null"` origin removed** (`api.py`).

### Minor Fixes
- **`schema_version` table populated** (`manifest.py`).
- **Retention UI max corrected** (`Settings.jsx`): `weekly_days` input max raised to 3650.
- **Electron-builder config paths fixed** (`package.json`).
- **Duplicate LIKE escaping consolidated** (`manifest.py`).
- **"Start with Windows" hidden on non-Windows** (`main.js`).
- **Adaptive LiveRun polling** (`LiveRun.jsx`): 1s during active runs, 5s when idle.

---

## v2.0.0 — Architecture Overhaul, Security Hardening & Full Test Suite

### Security
- **CSP hardened**: removed `unsafe-inline` from `script-src`.
- **`asyncio.Lock` on backup guard**: `_active_run` check-and-set is now atomic.
- **Encryption key rotation UI**: new `POST /settings/encryption/generate-key` endpoint.

### Frontend — Component Architecture
- **`src/GhostBackup.jsx`** rewritten from 2134 lines to ~110 lines.
- All UI extracted into `src/pages/` and `src/components/`.
- **`src/styles.css`** and **`src/splash.css`**: all 600+ lines of CSS extracted from JSX.

### Backend — Bug Fixes
- **`version_count` removed from API surface**: was accepted but had no effect on the pruner.
- **`setup_helper.py`**: YAML config patching replaced with proper `yaml.safe_load` → mutate → `yaml.dump`.
- **`utils.py`** (new): shared `fmt_bytes` / `fmt_duration` helpers extracted.

### Tests — Full Coverage Added

**Backend (214 pytest tests across 10 files):**

| File | Tests |
|------|-------|
| `test_utils.py` | 20 |
| `test_reporter.py` | 25 |
| `test_crypto.py` | 12 |
| `test_syncer_scan.py` | 18 |
| `test_setup_helper.py` | 8 |

**Frontend (60 vitest tests across 3 files):**

| File | Tests |
|------|-------|
| `components.test.jsx` | 29 |
| `api-client.test.js` | +16 |

---

## v1.3.0 — Frontend API Client Fixes

- Added `export default api` to `api-client.js`.
- Added 20 named convenience methods covering all endpoints.
- Replaced 6 raw `fetch()` calls in `GhostBackup.jsx` with authenticated `api.*()` wrapper.
- Added 16 new frontend tests.

---

## v1.2.0 — Automated Installer & Test Coverage

- **`install.bat`** (new): one-step Windows installer.
- **`setup_helper.py`** (new): interactive setup wizard.
- **`test_api.py`** (new): 30 FastAPI endpoint tests.
- **`api-client.test.js`** (new): 22 Vitest unit tests.

---

## v1.1.0 — Code Quality & Bug Fixes

- Refactored `api.py`, `manifest.py`, `syncer.py`, `watcher.py`, `config.py`, `reporter.py`, `scheduler.py`.
- Fixed thread-safety bugs in `manifest.py` and `reporter.py`.
- Removed blocking `Atomics.wait()` from `main.js`.
- Added pytest suite: `test_manifest.py`, `test_config.py`, `test_syncer_utils.py`, `test_scheduler_utils.py`.
