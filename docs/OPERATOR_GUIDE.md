# Lumina Hub: Operator Guide

A practical guide for installing, configuring, and maintaining a Lumina Hub in a school. This is not a developer README. It covers what you need to run the system day-to-day.

| | |
|---|---|
| **Guide version** | 1.2 |
| **Compatible with** | Lumina Hub server (FastAPI + Flutter) |
| **Last updated** | December 2026 |

---

## Table of Contents

1. [What You Need](#what-you-need)
2. [Installation](#installation)
3. [First Login](#first-login)
4. [Creating Teachers](#creating-teachers)
5. [Importing Content](#importing-content)
6. [Backups](#backups)
7. [Restoring Backups](#restoring-backups)
8. [Emergency Recovery](#emergency-recovery)
9. [Updating](#updating)
10. [When Something Goes Wrong (Troubleshooting)](#when-something-goes-wrong-troubleshooting)
11. [Reading Audit Logs](#reading-audit-logs)
12. [Diagnostics](#diagnostics)
13. [Maintenance Tasks](#maintenance-tasks)
14. [Quick Reference](#quick-reference)

---

## What You Need

**Hardware:**
- A computer with a WiFi adapter that supports access-point mode
- The computer does not need internet after initial setup

**Software:**
- Debian 12 (Bookworm) or Ubuntu 22.04+ installed on the computer
- The Lumina Hub server files (copied via USB drive or downloaded)

---

## Installation

> First time here? [HUB-SETUP.md](HUB-SETUP.md) is the complete walkthrough with
> hardware checks, expected output, and troubleshooting. The steps below are the
> short version.

### Step 1: Prepare the machine

Install Debian 12 on the laptop. During installation, create a user account you can log in with and select "standard system utilities". Setup uses `sudo`; you do not need a separate root password.

### Step 2: Copy Lumina files

Copy the contents of `Debian Server/` to the laptop. You can use a USB drive:

```bash
# On your own computer, copy the contents to USB:
mkdir -p /media/usb/LuminaHub
cp -r "Debian Server/." /media/usb/LuminaHub/

# On the school laptop, copy from USB to home:
mkdir -p ~/LuminaHub
cp -r /media/usb/LuminaHub/. ~/LuminaHub/
```

### Step 3: Run setup

Open a terminal on the school laptop and run:

```bash
cd ~/LuminaHub
sudo bash ./setup_hub.sh
```

This script does everything automatically:
- Installs Python, system dependencies, and the `libzim` library
- Creates a Python virtual environment
- Installs all Python packages from `requirements.txt` (needs internet for this pass)
- Configures the firewall for SSH, the HTTPS and probe listeners, and hotspot services
- Enables the WiFi hotspot service (starts on next boot; run `sudo systemctl start lumina-hotspot` to activate it now — the network is `Lumina Hub`, password `lumina2026`)
- Creates a systemd service so the hub starts on boot
- Configures automatic daily backups at 2:00 AM
- Configures a host reboot each night at 3:00 AM
- Disables sleep on lid close (so the hub keeps running when the laptop is closed)

The script is **idempotent**: safe to re-run if something goes wrong. It will not overwrite existing data.

### Step 4: Verify it's running

```bash
sudo systemctl status lumina-hub.service
```

You should see `Active: active (running)`. The hub serves HTTPS at `https://10.42.0.1:8000`.

Start the hotspot now if it is not running yet:

```bash
sudo systemctl start lumina-hotspot.service
```

To see the URL and a QR code for students:

```bash
sudo bash ./show_hub_info.sh
```

### Step 5: Connect your phone

1. On your phone, connect to the **Lumina Hub** WiFi network (password `lumina2026`)
2. Open a browser: you should be redirected to the Lumina welcome page
3. If not redirected, open `https://lumina.hub:8000` manually

Setup trusts the hub CA on the hub computer. On other computers or phones,
import the public certificate at `data/tls/hub-ca.crt` from a trusted channel
before opening the HTTPS address. Do not bypass a browser certificate warning.
The Android app pins the hub CA on first contact, including native video
playback. Ordinary setup renews the server certificate when its addresses or
expiry change while preserving this CA. Do not use certificate generation's
`--force` option unless you intend to rotate the CA and reconnect existing clients.

### Use the school WiFi/router as the base network

If teachers and students are on the school's WiFi/router, the hub can serve the portal on that network too.

- **Ethernet to the router:** plug the hub into a router LAN port. Wired DHCP is automatic and the hotspot stays available.
- **Join the router's WiFi:** run `sudo bash ./setup_uplink.sh` and pick the network (or `sudo bash ./setup_uplink.sh --wifi "School WiFi"`). Because the laptop has one WiFi radio, this disables the hotspot; the hub reconnects to that WiFi on every boot. Restore the hotspot with `sudo bash ./setup_uplink.sh --hotspot`, or force wired DHCP plus hotspot with `sudo bash ./setup_uplink.sh --ethernet`.

The boot console (`/etc/issue`) shows the hub's server WiFi IP with a QR code for the connected WiFi network (and only that server address: the certificate URL is hidden), and updates automatically when NetworkManager gets a new address. A clean full-screen redraw runs 18 seconds after boot; if the connected WiFi network cannot be found, the banner shows a `QR error:` line. `sudo bash ./show_hub_info.sh` prints the same information. Devices on the router network open `https://<hub-ip>:8000` (not `10.42.0.1`) and must trust the hub CA first.

---

## First Login

The hub comes with a built-in admin account:

| Field | Value |
|-------|-------|
| Username | `admin` |
| First-run password | The password you supplied to `setup_hub.sh`, or the generated one it printed. It is stored in `data/admin_bootstrap_password.txt` (mode 0600) until you change the password in Settings. |

The database seeds this credential on first initialization; later service starts
do not reset an existing password. Setup prints the generated password once.
Change it immediately after first login.

1. Open `https://lumina.hub:8000` on a device that trusts the hub certificate
2. Log in as `admin` with the password from setup
3. You will see the teacher/admin dashboard
4. Open **Settings** in the sidebar and use the **Change Admin Password** card. The hub deletes `data/admin_bootstrap_password.txt` when the change succeeds.

### If you forget the admin password

Connect to the laptop directly (or SSH in) and run:

```bash
sudo bash ./reset_admin.sh
```

The script prompts for a new password and confirmation without echoing either
value. The password must be at least eight characters and include uppercase,
lowercase, and a digit. The reset revokes the admin's sessions and tokens, then
restarts the hub service. If the restart fails, run
`sudo systemctl restart lumina-hub.service` before using the hub.

---

## Creating Teachers

Teachers can upload content, create courses, and manage student progress. Only admins can create teacher accounts.

1. Log in as admin
2. Go to **Danger Zone** in the sidebar
3. In the **Manage Teacher Accounts** section, click **+ Create Teacher**
4. Enter a username and password for the new teacher
5. Click **Create**

The teacher can now log in at `https://lumina.hub:8000` with their credentials.

### Managing teachers

From the same **Danger Zone** page, you can:
- **Reset a teacher's password**: if they forgot it
- **Delete a teacher account**: removes their login but does not delete content they uploaded

---

## Importing Content

Teachers upload educational resources (PDFs, videos, notes, PYQs) through the dashboard.

### Uploading resources

1. Log in as a teacher
2. Go to **Content Manager** (sidebar)
3. Click **Upload Resource**
4. Fill in: title, subject, grade, language, resource type
5. Select the file from your device
6. Click **Upload**

Uploads are approved when created and become visible to students immediately.
The admin audit log records who uploaded, edited, or deleted resources.

Administrators can enable automatic video compression under **Settings → Video Compression**. Newly uploaded videos are queued for background compression to 720p H.264/AAC MP4 and replaced only when the compressed file is smaller; compression failures keep the original file. Turning the setting on asks whether existing videos should be compressed too, and the **Compress Existing Videos** button queues stored library and course videos that have not been compressed yet.

Deleting a resource moves it to a 30-day recycle bin (hidden from students
immediately, then purged by the hourly recycle-bin task after 30 days). Teachers
can edit or delete their own resources; admins can manage any resource.

### Uploading ZIM archives (offline Wikipedia)

ZIM archives give students access to Wikipedia-style articles without internet.

1. Log in as a teacher or admin
2. Go to **Content Manager** → **Upload ZIM Archive**
3. Select a `.zim` file (e.g., `wikipedia_en_all_mini_2024-06.zim`)
4. Wait for indexing to finish
5. Articles become available in student search and the Kiwix viewer

**Where to get ZIM files:** Download from [https://download.kiwix.org/zim/](https://download.kiwix.org/zim/) on a machine with internet, then copy to the hub via USB.

### Creating courses

1. Log in as a teacher
2. Go to **Courses** (sidebar)
3. Click **Create Course**
4. Add a title, description, and subject
5. Add chapters (topics): each chapter can unlock `all` at once or `sequential` (one resource at a time)
6. Add resources to chapters (or leave ungrouped)
7. Click **Publish** when ready (courses with no content cannot be published)

Students can enroll in published courses from their dashboard.

Exported course ZIPs preserve resources, quizzes, topic order and unlock settings,
and the cover image when imported into another hub. Imports use new identifiers.
ZIPs are limited to 500 MiB compressed and expanded, with a 4 MiB manifest limit.
Keep the original content when moving files; an import failure removes its new
files and rolls back its database changes.

---

## Backups

Backups run automatically every day at 2:00 AM.

The backup includes:

- **Database**: all accounts, progress, enrollments, resource metadata
- **Profile icons**: student profile pictures
- **Logs**: server and audit logs, when those files exist

> **Important: Uploaded files are NOT backed up.**
>
> The database remembers the names, subjects, and metadata of every uploaded resource, but the actual PDFs, videos, and ZIM archive files are **not included** in backups.
>
> If the laptop's hard drive fails, you will need to re-upload all educational content. **Keep a separate copy of all uploaded files** (on a USB drive, another computer, or the original source materials) so they can be restored if the hub hardware fails.

### Creating a manual backup

```bash
sudo bash ./backup_hub.sh
```

This creates a unique timestamped folder in `backups/`; a random suffix avoids
name collisions between backups made in the same second. The backup root and
each new folder are private to their owner, and files use private creation permissions.
The database contains student information and live session credentials; protect
USB copies with equivalent permissions or encryption.

### What's in a backup

```
backups/20260716_020000_a1B2cD/
├── hub.db                  # Database (WAL-safe snapshot)
├── hub.log                 # Included when present
├── admin_actions.log       # Included when present
└── profile_icons.tar.gz    # Included when the directory is non-empty
```

The database contains ZIM archive metadata. The `.zim` files themselves are in
the uploaded files and are not included in the backup.

### Automatic verification

Every backup is automatically verified:
1. Restored to a temporary database
2. Integrity check (`PRAGMA integrity_check`) runs
3. Row counts for critical tables are printed
4. Temporary database is deleted

If verification fails, the backup script exits with an error. Check `data/backup.log` for details.

### Backup retention

Backups accumulate over time. To save disk space, delete old backups:

```bash
# List backups
ls -1d backups/*/

# Delete backups older than 30 days
find backups/ -maxdepth 1 -type d -mtime +30 -exec rm -rf {} \;
```

---

## Restoring Backups

**Warning:** Restoring a backup replaces current database and profile-icon
data. Keep a backup of the current hub state before restoring.

Use the exact directory printed by `backup_hub.sh`; its random suffix changes
for each backup. For example:

```bash
sudo bash ./restore_hub.sh backups/20260716_020000_a1B2cD
```

The script lists the backup contents and asks you to type `RESTORE`. It then
checks the supplied data, stops the service for the restore, and starts it after
the database and any profile icons have been restored.

### Step 3: Verify

Log in and check that accounts, courses, and student progress are intact.

### What is NOT restored

Uploaded files (PDFs, videos, ZIM archives) are not in the backup. The database knows what files existed (titles, metadata) but the actual files must be re-uploaded by teachers.

---

## Emergency Recovery

If the laptop dies, the disk fails, or you need to move to a new machine, follow this checklist.

### Prerequisites

- A replacement laptop with Debian 12 installed
- A USB drive with the Lumina Hub files
- A USB drive with the most recent backup
- USB drives with any uploaded content (PDFs, videos, ZIM archives)

### Recovery checklist

| Step | Action | Command |
|------|--------|---------|
| 1 | Install Debian 12 on the new machine | Standard Debian installation |
| 2 | Copy Lumina Hub files to the machine | `cp -r /media/usb/LuminaHub/ ~/LuminaHub` |
| 3 | Run setup | `sudo bash ./setup_hub.sh` |
| 4 | Restore the backup; the script manages the service stop and start | `sudo bash ./restore_hub.sh /path/to/backup` |
| 5 | Restore uploaded files from their separate copy | Copy them into the configured upload locations or upload them through the dashboard |
| 6 | Verify the service and restored accounts, courses, and student progress | `sudo systemctl status lumina-hub.service` |

### After recovery

- Ask teachers to verify their courses
- If the old machine is still accessible, back it up before discarding

---

## Updating

### Before updating: checklist

1. **Run a backup:** `sudo bash ./backup_hub.sh`
2. **Verify it succeeded:** `tail -5 data/backup.log`: look for "Backup complete"
3. **Check disk space:** `df -h /`: ensure at least 1 GB free
4. **Note the current time**: students may see a brief disconnect

### Updating the server code

1. Copy the new `Debian Server/` files to the laptop (overwrite existing)
2. If `requirements.txt` changed, install new dependencies:

```bash
cd ~/LuminaHub
source venv/bin/activate
pip install -r requirements.txt
deactivate
```

3. Restart the service:

```bash
sudo systemctl restart lumina-hub.service
```

4. Verify it's running:

```bash
sudo systemctl status lumina-hub.service
```

### Updating the setup (firewall, hotspot, systemd)

If the setup script changed, re-run it:

```bash
sudo bash ./setup_hub.sh
```

This is safe: it overwrites configs with the latest defaults but does not touch your data.

### What students see during an update

Restarting the hub interrupts connections. The app retries when the hub returns; students can continue using already-downloaded content while it is offline.

---

## When Something Goes Wrong (Troubleshooting)

### Start here: diagnostics first

Before diving into logs, check the basics:

```bash
# 1. Is the service running?
sudo systemctl status lumina-hub.service

# 2. Can the server respond?
curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/ping

# 3. Is there enough disk space?
df -h /

# 4. Is the database healthy?
sqlite3 data/hub.db "PRAGMA integrity_check;"
```

If all four check out, the problem is likely network-related (see below). If any fail, read the specific section that follows.

### Normal behavior: don't panic

Some things look alarming but are completely normal:

- **Seeing `login_failed` entries in the audit log**: a failed login can come from a mistyped password. Repeated failures from the same IP warrant review.
- **Brief disconnect during the 3:00 AM reboot**: the hub computer reboots nightly. The app retries its connection when the hub returns.
- **"Connection error" on the admin page**: the server may be restarting. Check the service status, then refresh after it is running.
- **Backup verification messages in `data/backup.log`**: the script prints row counts and integrity checks. These are informational, not errors.

### The hub won't start

**Check the service:**
```bash
sudo systemctl status lumina-hub.service
```

**Check the logs:**
```bash
tail -50 data/hub.log
```

**Common causes:**
- Port 8000 already in use: `sudo ss -tlnp | grep :8000` to find what's using it
- Database locked: another process has the DB open: stop it first
- Python not found: the virtual environment may be broken: re-run `sudo bash ./setup_hub.sh`

### Students can't connect to WiFi

**Check whether a base WiFi uplink is selected:**
```bash
cat data/uplink_mode
```
If it says `wifi`, the hotspot is off on purpose (one radio cannot do both). Check `nmcli connection show --active` and `sudo bash ./show_hub_info.sh`. Switch back with `sudo bash ./setup_uplink.sh --hotspot`.

**Check the hotspot is running:**
```bash
sudo systemctl status lumina-hotspot.service
```

**Restart the hotspot:**
```bash
sudo systemctl restart lumina-hotspot.service
```

**Check WiFi adapter supports AP mode:**
```bash
iw list | grep -A 10 "supported interface modes" | grep AP
```

If `AP` is not listed, your WiFi adapter does not support hotspot mode. Try a USB WiFi adapter.

### Students connect but can't reach the hub

1. Make sure they're connected to **Lumina Hub** WiFi, or—when the hub is on the school router/network—to that same router network
2. Open the matching address directly: `https://10.42.0.1:8000` on the hotspot, or `https://<hub-ip>:8000` with the router-assigned IP shown at boot / by `sudo bash ./show_hub_info.sh`. On a device other than the hub, first import `data/tls/hub-ca.crt` from a trusted channel; do not bypass a certificate warning.
3. Check the hub is running: `sudo systemctl status lumina-hub.service`
4. Check the firewall: `sudo ufw status`: ports 8000 (HTTPS) and 8080 (probes and public CA) must be open
5. If the router-assigned IP changed and the browser rejects the certificate, run `sudo venv/bin/python hub_network.py` to renew the leaf with current addresses and restart the hub only when the certificate changed

### The hub is slow or unresponsive

**Check system resources:**
```bash
free -h          # RAM usage
df -h            # Disk space
top              # CPU usage (press q to quit)
```

**Restart the hub to clear memory:**
```bash
sudo systemctl restart lumina-hub.service
```

**Check for large files eating disk:**
```bash
du -sh uploads/ zim_pages/ thumbnails/ data/
```

### The captive portal doesn't redirect

Some phones/browsers don't trigger captive portal detection. Students should:
1. Open a browser manually
2. Open `https://lumina.hub:8000` or `https://10.42.0.1:8000`. Import the hub's public CA on the device if it does not already trust it.

---

## Reading Audit Logs

Every action in the system is logged: logins, account changes, content uploads, password resets, settings changes.

### Viewing logs on the dashboard

1. Log in as admin
2. Go to **Settings** → **Live Admin Audit Log**
3. Use the filters to find what you need:
   - **Severity**: info, notice, warning, error, critical
   - **Result**: success or failed
   - **User**: filter by username
   - **Search**: full-text search across all fields

### What the columns mean

| Column | What it shows |
|--------|---------------|
| Timestamp | When the action happened (UTC) |
| Severity | How serious: info (normal), notice (notable), warning (concerning), error (failed), critical (dangerous) |
| Action | What was done: login, create_account, delete_course, etc. |
| User | Who did it (username) |
| Result | OK or Failed |

### Expanding a log entry

Click any row to see the full details:
- **User**: username and role
- **Target**: who was acted upon (for password resets, account deletions)
- **Resource**: what course/resource/quiz was affected
- **IP**: the IP address the action came from
- **Method**: HTTP method (GET, POST, DELETE)
- **Endpoint**: the API path
- **Error**: what went wrong (if the action failed)
- **Request ID**: unique ID for tracing a request through the system (click to copy)

### Exporting logs

Select a duration and click **Download Logs (.txt)**. The export follows that duration, not the filters above.

### Common log patterns to watch for

| Pattern | What it means | Action needed? |
|---------|---------------|----------------|
| `login_failed` (occasional) | Students forgetting passwords | No. Normal |
| `login_failed` (repeated, same IP) | Possible password guessing | Yes. Investigate |
| `delete_account` | An account was removed | Check if intentional |
| `force_password_change` | Admin forced a reset | Normal for new accounts |
| `change_settings` | System settings were modified | Check if expected |
| `toggle_default_admin` | Built-in admin enabled/disabled | Check if intentional |

---

## Diagnostics

### Running diagnostics from the dashboard

The dashboard stat cards read `GET /stats`: scholar, resource, and subject counts, storage use, battery, and uptime. The Settings page itself does not show a health page.

### Running diagnostics from the command line

**Check server health:**
```bash
curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/ping
```

Expected response: `{"status": "pong"}`

**Check database integrity:**
```bash
sqlite3 data/hub.db "PRAGMA integrity_check;"
```

Expected response: `ok`

**Check disk usage:**
```bash
df -h
du -sh data/ uploads/ zim_pages/ thumbnails/ profile_icons/
```

**Check listeners:**
```bash
ss -tlnp | grep -E ':8000|:8080'
```

**Check hub statistics:**
```bash
curl --cacert data/tls/hub-ca.crt -s https://localhost:8000/stats
```

Returns JSON with scholar, resource, and subject counts, storage use, battery percentage, and uptime.

---

## Maintenance Tasks

These run automatically. You only need to intervene if something goes wrong.

### Automatic tasks (no action needed)

| Task | Schedule | What it does |
|------|----------|--------------|
| Backup | Daily at 2:00 AM | Copies the database, available logs, and profile icons to `backups/` |
| Host reboot | Daily at 3:00 AM | Reboots the computer running the hub |
| Audit-log pruning | Daily | Removes audit log entries outside the configured retention period |
| Recycle-bin purge | Hourly | Permanently removes resources that have been deleted for more than 30 days |

### Manual maintenance

**Clean up old backups (if disk is full):**
```bash
find backups/ -maxdepth 1 -type d -mtime +30 -exec rm -rf {} \;
```

**Vacuum the database (reclaim disk space):**
```bash
sqlite3 data/hub.db "VACUUM;"
```
**Check database size:**
```bash
ls -lh data/hub.db
```

**Force a backup immediately:**
```bash
sudo bash ./backup_hub.sh
```

**View backup log:**
```bash
cat data/backup.log
```

### When to contact support

Contact the development team if:
- The hub won't start after running `sudo bash ./setup_hub.sh`
- The database is corrupted (`PRAGMA integrity_check` returns anything other than `ok`)
- Students report data loss
- You need to migrate to a new machine (use the [Emergency Recovery](#emergency-recovery) process)

---

## Quick Reference

| Action | Command |
|--------|---------|
| Start hub | `sudo systemctl start lumina-hub.service` |
| Stop hub | `sudo systemctl stop lumina-hub.service` |
| Restart hub | `sudo systemctl restart lumina-hub.service` |
| Check status | `sudo systemctl status lumina-hub.service` |
| View logs | `tail -f data/hub.log` |
| View audit log | Dashboard → Settings → Live Admin Audit Log |
| Create backup | `sudo bash ./backup_hub.sh` |
| Restore backup | `sudo bash ./restore_hub.sh /path/to/selected/backup` |
| Reset admin password | `sudo bash ./reset_admin.sh` |
| Show hub URL + QR | `sudo bash ./show_hub_info.sh` |
| Choose base WiFi/router uplink | `sudo bash ./setup_uplink.sh` |
| Restore hotspot mode | `sudo bash ./setup_uplink.sh --hotspot` |
| Refresh banner, DNS, cert | `sudo venv/bin/python hub_network.py` |
| Re-provision | `sudo bash ./setup_hub.sh` |
| Hub URL (local) | `https://10.42.0.1:8000` |
| Hub URL (DNS) | `https://lumina.hub:8000` |
| WiFi network name | `Lumina Hub` |
| Default admin | `admin` / the password set at setup |
| Admin password reset | Prompts for a new password; revokes admin tokens and restarts the service |

Replace `/path/to/selected/backup` with the exact directory printed by
`backup_hub.sh`; generated backup names include a timestamp and random suffix.
