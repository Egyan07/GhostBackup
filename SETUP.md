# GhostBackup — Setup Guide

Complete setup from scratch on the dedicated backup laptop.

## Installed Windows app

The Windows installer includes Python and all backend packages. You do not need to install Python, Node.js or Rust.

After install, GhostBackup stores its data in `%APPDATA%\ghostbackup`:

- `config\config.yaml` holds the settings.
- `ghostbackup.db` holds the database and run history.
- `reports\` holds PDF reports.
- `.env.local` holds the encryption key and secrets.

On first launch, GhostBackup creates the encryption key and shows a dialog. Copy the key to a separate device and click **I have saved the key**. You can copy it again in **Settings → Encryption → Copy Key**. The key is also saved at `%APPDATA%\ghostbackup\.env.local`. If you lose the key, your backups cannot be opened.

## Installed Linux app

The `.AppImage` and `.deb` packages include Python and all backend packages. You do not need to install Python, Node.js or Rust.

Download the package from the [releases page](https://github.com/Egyan07/GhostBackup/releases).

```bash
# AppImage: make it executable and run it
chmod +x GhostBackup-*.AppImage
./GhostBackup-*.AppImage

# Or install the deb package
sudo apt install ./GhostBackup-*.deb
```

On Linux, GhostBackup stores its data in `~/.config/ghostbackup`. The first launch creates the encryption key and shows a dialog. Save the key separately before you continue. SMB shares are not supported on Linux. VSS snapshots, full disk images and Windows PE recovery media are Windows only.

## Installed macOS app

The Apple Silicon (`arm64`) and Intel (`x64`) DMG packages include Python and all backend packages. You do not need to install Python, Node.js or Rust.

1. Download `GhostBackup-<version>-arm64.dmg` for Apple Silicon or `GhostBackup-<version>-x64.dmg` for Intel from the [releases page](https://github.com/Egyan07/GhostBackup/releases). Check **Apple menu → About This Mac** if you are not sure which one you need: Apple M chips use `arm64`; Intel Macs use `x64`.
2. Open the DMG and drag GhostBackup to Applications.
3. The build is unsigned. The first time, right-click (or Control-click) GhostBackup in Applications and choose **Open**, then **Open** again. You can also use **System Settings → Privacy & Security → Open Anyway**.

On macOS, GhostBackup stores its data in `~/Library/Application Support/GhostBackup`. The first launch creates the encryption key and shows a dialog. Save the key separately before you continue. Local drives, S3-compatible cloud storage and SMB shares work on macOS. VSS snapshots, full disk images and Windows PE recovery media are Windows only. Use **Start at Login** in the menu bar menu to start the desktop app at login. For background-only mode, see the launchd example in [README.md](README.md).

The source build steps below are for developers. The optional features, maintenance, tests and key rotation sections apply to both.

## Prerequisites

- Windows 10 or 11
- Python 3.10 or later — [python.org](https://www.python.org/downloads/) *(tick "Add Python to PATH" during install)*
- Node.js 22 or later — [nodejs.org](https://nodejs.org/)
- Rust (for the VSS open-file snapshot service, the deduplication/compression storage engine, the imaging helper and the recovery tool) — [rustup.rs](https://rustup.rs). Without Rust the app runs, but open-file snapshots, deduplication, full disk images and recovery media are off.

Verify the tools are installed before proceeding:

```
python --version
node --version
cargo --version
```

---

## Option A — Automated Setup (Recommended)

### Step 1 — Clone the repository

```
git clone https://github.com/Egyan07/GhostBackup.git
cd GhostBackup
```

### Step 2 — Run the installer

Double-click **`install.bat`** or run it from the terminal:

```
install.bat
```

The installer will:
1. Verify Python 3.10+ and Node.js 22+ are present
2. Create a Python virtual environment (`.venv`)
3. Install all Python packages from `backend/requirements.txt`
4. Install all Node packages via `npm install --legacy-peer-deps`
5. Build the Rust helpers: the VSS snapshot service, the imaging helper, the recovery tool and the deduplication/compression storage engine. It also installs the VSS service (Windows asks for administrator rights). If Rust is missing, those features are skipped and backups use whole-file copies.
6. Ask you for:
   - The **source folder** to back up (your SharePoint-synced folder)
   - The **primary SSD drive path** (e.g. `D:\GhostBackup`)
   - An optional **secondary SSD path** for 3-2-1 redundancy
7. Generate an AES-256-GCM encryption key and save it to `.env.local`
8. Patch `backend/config/config.yaml` with your paths
9. Create `start.bat` as a one-click launcher

### Step 3 — Save the encryption key

After setup completes, the installer prints your encryption key on screen. **Copy it immediately and store it on a separate device** (phone, personal password manager, USB).

> If this key is lost, your backups cannot be decrypted. There is no recovery option.

> **Important:** GhostBackup will **refuse to start** if encryption is enabled (the default) but the key is missing or invalid. This is intentional — it prevents accidental unencrypted backups of sensitive data. If you see a startup error about encryption, verify that `GHOSTBACKUP_ENCRYPTION_KEY` is set correctly in `.env.local`. For the installed app, this file is `%APPDATA%\ghostbackup\.env.local`.

### Step 4 — Configure email alerts (optional)

Open `backend\config\config.yaml` and fill in the `smtp` block:

```yaml
smtp:
  host: smtp.office365.com
  port: 587
  user: backup@example.com
  recipients:
    - it@example.com
```

Then add your Office 365 app password to `.env.local` (for the installed app, `%APPDATA%\ghostbackup\.env.local`):

```
GHOSTBACKUP_SMTP_PASSWORD=your-app-password-here
```

### Step 5 — Launch

Double-click **`start.bat`**, or run:

```
start.bat
```

> **Note:** `start.bat` runs `npm run dev` which starts the Vite development server alongside Electron. This is the normal way to run GhostBackup from a source install.

---

## Option B — Manual Setup

Use this if you prefer full control or are setting up on a non-standard environment.

### Step 1 — Clone

```
git clone https://github.com/Egyan07/GhostBackup.git
cd GhostBackup
```

### Step 2 — Python environment

```
python -m venv .venv
.venv\Scripts\activate
pip install -r backend\requirements.txt
```

### Step 3 — Generate encryption key

```
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

> **Note:** This generates a key in the Fernet-compatible format (URL-safe base64) used by GhostBackup's encryption system. The actual backup encryption uses AES-256-GCM, but the key format remains Fernet-compatible for consistency.

**Store this key on a separate device. Loss of key = loss of access to all backups.**

### Step 4 — Create `.env.local`

Create a file named `.env.local` in the project root. For the installed app, edit `%APPDATA%\ghostbackup\.env.local` instead:

```
GHOSTBACKUP_ENCRYPTION_KEY=<paste your key here>
GHOSTBACKUP_HKDF_SALT=<generate with: python -c "import os; print(os.urandom(16).hex())">
GHOSTBACKUP_SMTP_PASSWORD=<your Office 365 app password>
```

`GHOSTBACKUP_HKDF_SALT` is a per-installation random value that strengthens encryption key derivation. Generate it once and store alongside your encryption key. If omitted, a static default is used (backward compatible but less secure).

This file is excluded from version control. Never commit it.

### Step 5 — Configure backup sources

```
copy backend\config\config.yaml.example backend\config\config.yaml
```

Open `backend\config\config.yaml` and set at minimum:

```yaml
ssd_path: "E:\\"

sources:
  - label: Accounts
    path: "C:\\Users\\YourName\\SharePoint\\Accounts"
    enabled: true
```

### Step 6 — Node dependencies

```
npm install --legacy-peer-deps
```

### Step 7 — Launch

```
npm run dev
```

---

## Step 8 — Verify the setup

Applies to Option A, Option B and the installed app:

1. Open the app — **Settings → Encryption** should show **● Encryption Active**
2. Go to **Settings → SMTP → Send Test Email** and confirm receipt
3. On **Backup Config**, click **Run Full Backup Now** and verify files appear on the SSD
4. Verification now runs each week on its own. To check now, go to **Settings → Verify Integrity Now** after the first run
5. Go to **Logs**, click **PDF Report**, and check that the report saves as a PDF

---

## Optional Features

### Ransomware guard and offline copy

The ransomware guard is on by default. To change it, open **Settings → Ransomware protection & offline copy**. The offline drive copy is off by default: turn it on, set the folder on the removable drive, and save. After each successful run, the app copies the encrypted store, verifies the manifest, and ejects the drive.

### Full disk images

This needs the imaging helper that `install.bat` or `npm run build:imaging` builds. Open **Full Images**, pick a physical disk, and start. Approve the Windows administrator prompt. You can restore an image to a disk or to a VHDX file later. The helper refuses the disk that holds Windows.

### Recovery media

This needs the Windows ADK and the WinPE add-on on the build PC. Download them from [Microsoft](https://learn.microsoft.com/windows-hardware/manufacture/desktop/winpe-install-on-a-running-pc?view=windows-11). Build the recovery tool with `npm run build:recovery`. Open **Recovery Media**, choose ISO, USB or both, confirm the target drive letter, and start. Approve the administrator prompt. The build checks the recovery tool hash, rejects the system drive as a USB target, and reports the ISO SHA-256.

---

## Central Console

The central console is a separate web app. It collects summary status, run history and alerts from several backup PCs. It does not copy files or start remote runs. Roles are Admin, Operator and Viewer.

### Option A: Docker Compose (Linux server)

1. Copy `console.env.example` to `console.env`.
2. Set `GHOSTBACKUP_CONSOLE_DOMAIN`, a strong `GHOSTBACKUP_POSTGRES_PASSWORD`, a `GHOSTBACKUP_CONSOLE_SECRET_KEY`, and `GHOSTBACKUP_CONSOLE_SETUP_TOKEN` in `console.env`. The example file shows how to generate the key and token.
3. Point the console DNS name at the server, with ports 80 and 443 open.
4. Run:
   ```
   docker compose --env-file console.env up -d --build
   ```
5. Open `https://<your-domain>` and use the setup token to create the first admin. The admin must then set up authenticator-app MFA by scanning the QR code or adding the setup key, and save the recovery codes before the console opens.

Caddy is the only public listener and adds HTTPS. Keep `GHOSTBACKUP_CONSOLE_TRUST_PROXY=1` only when the console runs behind the bundled Caddy proxy.

### Option B: Windows service

1. Copy `backend/config/console.yaml.example` to `backend/config/console.yaml` and set `database_url`, `secret_key`, and `setup_token`.
2. In an elevated PowerShell, run `scripts/install-console-service.ps1`. Use `scripts/uninstall-console-service.ps1` to remove it.
3. Build the console UI with `npm run build:console` if `console-dist` is missing.

### Optional: sign in with Google or Microsoft (OIDC SSO)

1. Create an OIDC web application at your identity provider. Use these values:
   - Callback URL: `https://<your-domain>/api/auth/oidc/callback`
   - Scopes: `openid email profile`
2. Set `oidc_issuer`, `oidc_client_id`, `oidc_client_secret`, `oidc_allowed_domains` and `oidc_display_name` in `console.yaml`, or set the matching `GHOSTBACKUP_CONSOLE_OIDC_*` variables in `console.env`. For Docker Compose, add the variables to `console.env` and restart the console.
3. Restart the console. The sign-in page shows **Sign in with <display name>**.
4. Approved email domains auto-create Viewer accounts. Promote them in **Users** if needed. SSO accounts sign in through the provider, not with a local password or console TOTP. Local admin login stays available as break-glass.

### Connect a backup PC

1. Sign in to the console as an admin, open **Enrollment codes**, and create a code.
2. On the backup PC, call `POST /console/enroll` on the local backend with the console URL, a name for the PC, and the code. Use the API key from the running app. Leave `allow_http` off for an HTTPS console.
3. The PC sends a summary heartbeat every `console.interval_seconds` (60 by default). You can test the link with `POST /console/sync`.

---

## Running Tests

**Python backend:**

```
.venv\Scripts\activate
pytest backend/tests/ -v
```

**JavaScript frontend:**

```
npm test
```

**Rust helpers:**

```
cargo test --manifest-path vss-service/Cargo.toml
cargo test --manifest-path imaging-helper/Cargo.toml
cargo test --manifest-path recovery-tool/Cargo.toml
```

---

## Monthly Maintenance Checklist

- [ ] Verification runs each week on its own. Run **Verify Integrity** from Settings if you want a check now — confirm 0 corrupt, 0 missing
- [ ] Save a **PDF Report** from Logs for your records
- [ ] Check that email alerts are still arriving
- [ ] Confirm the daily SSD rotation routine is being followed
- [ ] Review SSD free space — prune old backups from Settings if needed

---

## Error Code Reference

When the API returns an error, the response body contains a structured object with `code`, `message`, and `fix` fields. Use the table below to look up solutions.

| Code | Meaning | Fix |
|---------|-------------------------------------------|--------------------------------------------------------------------|
| GB-E001 | Encryption key not set | Set GHOSTBACKUP_ENCRYPTION_KEY in the key file (`%APPDATA%\ghostbackup\.env.local` for the installed app, `.env.local` for a source install) |
| GB-E002 | Encryption initialization failed | Verify the key is a valid Fernet key (base64-encoded, 44 chars) |
| GB-E003 | Key fingerprint mismatch on restore | The file was encrypted with a different key. Provide the original key. |
| GB-E010 | Primary SSD not connected | Connect the backup drive and verify the path in Settings |
| GB-E011 | SSD free space critically low | Prune old backups or connect a larger drive |
| GB-E020 | Backup already in progress | Wait for the current run to finish or stop it from the dashboard |
| GB-E021 | Source folder not found | Verify the source path exists and is accessible |
| GB-E022 | Circuit breaker triggered | Too many file failures in one library. Check file permissions. |
| GB-E023 | Backup job timed out | Increase max_job_minutes in config or reduce source size |
| GB-E030 | Invalid configuration value | Check field constraints in Settings or SETUP.md |
| GB-E031 | Retention below compliance minimum | weekly_days cannot be less than compliance_years x 365 |
| GB-E032 | Cannot delete immutable backup | Backups within the immutable window cannot be pruned |
| GB-E040 | Restore from failed run rejected | Select a successful or partial run instead |
| GB-E041 | No files found for restore | The selected run has no transferable files matching your criteria |
| GB-E042 | Path traversal blocked | The destination path attempted to escape the target directory |
| GB-E050 | SMTP test failed | Verify host, port, credentials, and TLS settings in Settings |
| GB-E060 | Cannot verify during backup | Wait for the backup to finish before running verification |
| GB-E061 | Cannot prune during backup | Wait for the backup to finish before pruning |

---

## Generating a New Encryption Key (Key Rotation)

### Option A — Via the Settings UI (recommended)

1. Run a **full backup** with the current key first (Settings → Run Full Backup Now)
2. Go to **Settings → Encryption → Generate New Key**
3. A confirmation modal appears showing the new key — click **Copy Key** and save it to a separate device before continuing
4. Click **I have saved the key — Activate** to confirm
5. Open the key file (`%APPDATA%\ghostbackup\.env.local` for the installed app, `.env.local` in the project root for a source install) and replace the value of `GHOSTBACKUP_ENCRYPTION_KEY` with the new key
6. Restart the app — all future backups will use the new key

### Option B — Manual (CLI)

1. Run a **full backup** with the current key first
2. Generate a new key:
   ```
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
   > **Note:** This generates a key in the Fernet-compatible format (URL-safe base64) used by GhostBackup's encryption system. The actual backup encryption uses AES-256-GCM, but the key format remains Fernet-compatible for consistency.
3. Update `GHOSTBACKUP_ENCRYPTION_KEY` in the key file (`%APPDATA%\ghostbackup\.env.local` for the installed app, `.env.local` in the project root for a source install)
4. Restart the app and run another full backup
5. Update your stored copy in the password manager

> Existing backups on the SSD remain encrypted with the old key — they are still valid and restorable as long as you keep the old key archived. Only new backups after the restart use the new key. Archive the old key separately if you need access to historical backups.
