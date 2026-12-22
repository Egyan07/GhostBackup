# Offsite Backup Guide

GhostBackup has a built-in cloud sync and a built-in offline drive copy. The other options here work with your existing setup and need no extra software.

---

## Why offsite matters

Your GhostBackup SSDs protect you from file corruption, accidental deletion, and hardware failure. They do not protect you from:

- Fire or flood — both drives are in the same building
- Theft — someone takes the machine and the SSDs
- Power surge — fries everything connected to the same circuit

The industry standard is the 3-2-1 rule:

- 3 copies of your data
- 2 different types of storage
- 1 copy offsite

GhostBackup gives you the first two. This guide helps you complete the third.

---

## Why this is already safe

GhostBackup encrypts every file before writing it to your SSD. The files on your backup drive are not your original documents. They are `.ghostenc` files, encrypted with AES-256-GCM.

This means:

- No cloud provider can read them
- No sync service can index or scan their contents
- No one who finds a USB drive with your backups can open them
- Without your encryption key, they are random bytes

You are not uploading sensitive data to the cloud. You are uploading encrypted data that is meaningless to anyone without your key.

---

## Option A: Built-in S3-compatible cloud sync

GhostBackup can copy encrypted files and chunks to S3-compatible storage such as Backblaze B2, Cloudflare R2, Wasabi, AWS S3 or MinIO.

### Steps

1. Turn on backup encryption. Cloud sync requires it.
2. Create a bucket and an access key at your provider.
3. Open **Backup Config → Offsite cloud backup**. Enter the endpoint, region, bucket, prefix and access key. Enter the secret key and save. The secret is stored in Windows Credential Manager.
4. Click **Test connection**, then run a sync.

### Things to know

- `cloud.lock_days` (30 by default) stops cloud sync from deleting objects newer than that window. Set a bucket Object Lock or retention rule at your provider for true immutability. The app cannot enforce provider-side Object Lock.
- Pruning removes cloud objects too when they fall outside the lock window and no local backup uses them.
- Use `https://` endpoints. `allow_http` is only for local tests.

---

## Option B: Cloud sync (OneDrive, Dropbox, Google Drive)

This is the simplest approach. Point your existing cloud sync client at your GhostBackup folder.

### Steps

1. Open your cloud sync app (OneDrive, Dropbox, or Google Drive for Desktop).
2. Make sure your GhostBackup folder (for example `D:\GhostBackup`) is inside your cloud sync folder, or add it to your sync app.
3. Let the first sync finish. This can take hours depending on the size of your backups.
4. After each backup run, new and changed `.ghostenc` files sync automatically.

### Things to know

| Consideration | Detail |
|---|---|
| Storage quota | Your cloud storage must be at least as large as your backup SSD usage. Check the Dashboard for the current size. |
| First sync | With 20 GB or more of existing backups, the first sync takes a while. Run it overnight. |
| Two-way sync | When GhostBackup prunes old backups, a two-way sync also deletes them from the cloud. If your provider has one-way upload, use that. |
| Bandwidth | Sync runs in the background. On slow connections it can take hours after each backup run. This does not affect GhostBackup. |

---

## Option C: USB drive rotation

Use this if you want a physical offsite copy without any cloud service.

### Steps

GhostBackup can do this copy for you: open **Settings → Ransomware protection & offline copy**, turn on **Offline drive copy**, and set the folder on the removable drive. After each successful run, the app copies the encrypted store, verifies the manifest, and ejects the drive.

To copy by hand, use Robocopy, a built-in Windows tool that copies and keeps folders in sync. It needs no install.

1. Get one or two USB external drives. An SSD is best.
2. Plug in the drive.
3. Open Command Prompt and run:

   ```
   robocopy "D:\GhostBackup" "F:\GhostBackup-Offsite" /MIR /R:3 /W:5
   ```

4. Change the paths to match your setup.
5. Wait for the copy to finish.
6. Eject the drive and store it offsite — at home, in a safe, or at another office.

### Schedule

| Frequency | Good for |
|---|---|
| Weekly | Most small businesses |
| Daily | High data change |
| Monthly | Low-volume data |

If you have two drives, rotate them so one drive is always offsite.

---

## Option D: Copy to a second machine on the network

Use this if your office has a second PC, server, or NAS.

### Steps

1. Make sure the destination has a shared folder.
2. Open Command Prompt and run:

   ```
   robocopy "D:\GhostBackup" "\\OFFICE-PC2\Backups\GhostBackup" /MIR /R:3 /W:5
   ```

3. Change the network path to match your setup.
4. Optionally, automate it with Task Scheduler — for example, 1 hour after the backup.

GhostBackup does not support network drives as a backup target. This works because you copy files that are already encrypted.

---

## What not to do

| Rule | Why |
|---|---|
| Do not copy `.env.local` | It may contain your encryption key. |
| Do not store the key with the backups | Anyone who has both can decrypt everything. |
| Do not rely on offsite alone | The local SSD is your main restore source. |
| Do not upload raw files | Sync only `.ghostenc` files. |

---

## Recommended setup

Follow the 3-2-1 rule:

| Copy | Location | Purpose | Managed by |
|---|---|---|---|
| Original | Source machine | Working files | You |
| Local backup | Primary SSD | Fast restore | GhostBackup |
| Offsite copy | Cloud, USB, or network | Disaster recovery | You |

If you use a second SSD, you have four copies. That is even better.

---

## FAQ

**Can the cloud provider read my files?**
No. They are encrypted with AES-256-GCM. Without your key, they are random data.

**What if I lose my encryption key?**
All backups become permanently unrecoverable. Keep the key somewhere safe.

**Do I need to change any GhostBackup settings?**
For the built-in cloud sync or offline copy, yes: turn them on and set the target. The other options work with your existing setup.

**How much cloud storage do I need?**
About the same as your backup SSD usage.

**Will this slow down backups?**
No. Sync happens after GhostBackup finishes.

**What happens when backups are pruned?**
Two-way sync deletes them from the cloud too. Use one-way sync, or a USB drive, if you want longer retention.
