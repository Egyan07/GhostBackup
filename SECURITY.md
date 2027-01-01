# Security Policy

## Supported Versions

| Version | Support Level       |
| ------- | ------------------- |
| 4.2.x   | Full support        |
| 4.1.x   | Security fixes only |
| < 4.1   | Unsupported         |

## Reporting a Vulnerability

If you discover a security vulnerability in GhostBackup, please report it
responsibly:

1. **GitHub Issues** -- Open an issue at
   https://github.com/Egyan07/GhostBackup/issues with the label `security`.
   Describe the affected component and the general nature of the issue.
   **Do not include exploit code, proof-of-concept payloads, or step-by-step
   reproduction details in the public issue.**

2. **Email** -- For sensitive reports that should not be public, contact the
   maintainer directly at the email address listed on the
   [Egyan07 GitHub profile](https://github.com/Egyan07).

## What to Expect

- Acknowledgement of your report within **48 hours**.
- An initial assessment and severity rating within **5 business days**.
- A fix or mitigation released within **30 days** for confirmed vulnerabilities,
  depending on complexity. Critical issues will be prioritised.
- Credit in the release notes, unless you prefer to remain anonymous.

## Scope

The following are considered valid security issues:

- Weaknesses in AES-256-GCM encryption or key handling
- Authentication or authorisation bypass on the localhost API
- Path traversal allowing access to files outside the backup scope
- Content Security Policy (CSP) bypass in the Electron renderer
- Credential or key material leakage (logs, temp files, memory dumps)
- Remote code execution via crafted backup archives or API input

## VSS Snapshot Service

The `GhostBackupVSS` service runs as LocalSystem because Windows needs that right
to create Volume Shadow Copies. It only accepts local named-pipe requests that
carry a random token from `%ProgramData%\GhostBackup\vss.token`. The installer
creates the local group `GhostBackup Users`, adds the current user, and grants
that group read access to the token and the snapshot folder. The service state
and data folders are restricted to SYSTEM and Administrators. Local users who
are not in the group cannot call the service. Files inside a snapshot keep
their original Windows permissions.

## Chunk Store (Deduplication and Compression)

Deduplicated backups store content-defined chunks under `.ghostbackup/chunks` on each backup SSD. Chunks are compressed with zstd, then encrypted with AES-256-GCM using the same derived key as whole-file backups. Chunk file names are SHA-256 hashes of the plaintext chunks. Each chunk folder is separated by key fingerprint, so a key change does not reuse chunks encrypted with the old key. The small recipe files next to the backup paths contain only chunk hashes, sizes and key fingerprints, not file content. Chunk files and recipes keep the same SSD access permissions as whole-file backups.

## Ransomware Guard and Offline Copy

Pause state and canary records live in the local manifest database. The guard
runs in the Rust storage engine and checks mass changes, ransom file extensions
and canary files before a run commits new backup data. When a check hits, backup
runs and cloud sync stay paused until an operator resumes them in Settings.

The offline drive copy verifies each copied file with SHA-256. Encrypted
manifest snapshots use the same AES-256-GCM key stream as the backups and carry
the `GBENC1` header. The app verifies the manifest before it ejects the drive.

## Full Disk Images and Recovery Media

The `ghostbackup-imaging` helper runs elevated for one job. It accepts loopback
TCP requests with a random one-time token, compares the token in constant time,
caps the request line at 64 KB, rejects zero-size targets, and refuses to write
to the disk that holds Windows. Image data is split into content-defined chunks,
compressed, and encrypted in the normal chunk store.

The Windows PE build runs elevated, rejects empty recovery tool files, verifies
the tool SHA-256 before use, rejects the system drive as a USB target, and
checks that the ISO and USB output exist before it reports success. The
standalone recovery tool verifies every chunk hash before it writes a disk.

## Central Console

The console is a separate FastAPI service. It stores local accounts with Admin,
Operator and Viewer roles, rate-limits login and enrollment, encrypts SMTP
secrets with a Fernet key, validates its session cookies, and writes an audit
log. The first-run setup token file is owner-only (mode 0600). Agent tokens are
stored as hashes and can be rotated by an admin; the new token is shown once.
Heartbeats carry summary status only, not file names or file content.

`trust_proxy` is off by default. `X-Forwarded-For` is used for rate limits and
audit logs only when the console runs behind a trusted reverse proxy such as
the bundled Caddy container. The console supports TOTP MFA
(required for admins) and optional OpenID Connect SSO. It has no multi-tenant
or high-availability support.

The following are **out of scope**:

- Denial of service against the localhost-only FastAPI server
- Attacks that require prior physical access to the machine
- Social engineering of end users
- Vulnerabilities in third-party dependencies with no demonstrated impact on
  GhostBackup

## Security Audit Status

This project has **not** undergone an external or third-party security audit.
The encryption and API surface have been reviewed by the maintainer only.
If you are a security researcher interested in auditing GhostBackup,
please get in touch.

## Architecture Notes

GhostBackup is a desktop application for Windows, Linux and macOS built with
Electron, React, and a FastAPI backend. The API binds exclusively to `127.0.0.1` and is not intended
to be network-accessible. All backup encryption uses AES-256-GCM.
