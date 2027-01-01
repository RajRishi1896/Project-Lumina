<p align="center">
  <img src="Debian%20Server/static/assets/Horizontal Transparent Lightmode Icon.svg" alt="Project Lumina logo">
</p>

<h1 align="center">Project Lumina · EduMesh Hub</h1>

<p align="center"><em>An offline-first educational mesh for rural schools</em></p>

<p align="center">
  <img src="https://img.shields.io/badge/Flutter-3.x-02569B?logo=flutter" alt="Flutter">
  <img src="https://img.shields.io/badge/FastAPI-0.162-009688?logo=fastapi" alt="FastAPI">
  <img src="https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite" alt="SQLite WAL">
  <img src="https://img.shields.io/badge/Offline--First-✓-brightgreen" alt="Offline-First">
  <img src="https://img.shields.io/badge/i18n-6_Languages-important" alt="i18n">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT">
</p>

---

A repurposed laptop runs a WiFi hotspot, a FastAPI content server, and a captive portal. Students reach textbooks, videos, and interactive content from Android phones over the local network. No internet connection exists in the loop.

## Table of Contents

- [Overview](#overview)
- [Who It Is For](#who-it-is-for)
- [Features](#features)
- [API / Interface Overview](#api--interface-overview)
- [Data Model](#data-model)
- [Performance Data](#performance-data)
- [Engineering Trade-offs](#engineering-trade-offs)
- [Tech Stack](#tech-stack)
- [Setup and Deployment](#setup-and-deployment)
- [Roadmap](#roadmap)
- [Contributing and Credits](#contributing-and-credits)
- [License](#license)

---

## Overview

Project Lumina is a proof of concept: an offline-first learning platform for schools where broadband, stable power, and student-owned devices cannot be assumed. One low-cost server laptop hosts all content and services. Android phones on a local hotspot consume the content through a Flutter app that retains downloaded lessons and queues supported updates while the hub is unreachable. The original PoC shipped; current repair validation is recorded below. Built for a college project. It won first place in the Innovation Open House at the college.

Two independent codebases form the system: a Flutter Android client (`EduMesh-Android/`) and a FastAPI server (`Debian Server/`, focused routers plus a ZIM handler). They share no code, no dependencies, and no toolchain. The application uses HTTPS on port 8000; HTTP on port 8080 serves connectivity probes and the public hub CA certificate. The laptop acts as gateway (NetworkManager shared mode at `10.42.0.1`).

**Why it exists.** Existing LMS platforms assume always-on broadband and one device per student. The environment this target provides neither. The project instead assumes nothing: no internet, one laptop for an entire school, content delivered by USB stick, and progress synchronized in the brief window a phone is near the hub. The PoC proved the architecture works; it is not a product roadmap.

**Current maturity.** The latest validation pass (31 December 2026) passed the checks listed in [validation status](#validation-status): 40 focused server tests and 37 Flutter tests run in parallel, six browser journeys, Flutter analysis/build, and the static/security gates. The whole-repository audit remains incomplete. Open source-review candidates include profile switching during bookmark/catalog sync and interrupted replacement of cached quizzes or downloads; these still need reproduction and resolution. Linux restore CLI and physical hotspot changes still await validation on Linux. The 250-concurrent-student target remains a design figure; no representative load test validates it.

---

## Who It Is For

**Primary users**

- **Rural schools** where one repurposed laptop serves a whole class. The laptop runs the hub server, the WiFi hotspot, and the captive portal.
- **Students sharing devices** who need profile switching, offline browsing, and progress that survives WiFi drops.
- **Teachers in low-infrastructure regions** who upload PDFs and videos once and assign them without worrying about connectivity.
- **NGOs and community centers** deploying offline learning kits in areas without reliable power or internet.

**Primary use cases**

| Use case | How it works |
|---|---|
| Browse and search content | Catalog cached in local SQLite; works with the hub offline |
| Download for offline study | One-at-a-time queue with exponential backoff and atomic `.part` rename |
| Structured learning | Courses with ordered topics, teacher-authored quizzes, per-student progress |
| Spaced repetition | SM-2 flashcard decks reviewed in the app, authored on the web dashboard |
| Analytics for teachers | Study time, subject minutes, and download history synced from phones |
| Content delivery at scale | Kiwix ZIM archives served lazily from the binary; downloads inline assets for offline rendering |

---

## Features

### Student app (Flutter)

**Offline infrastructure**

- **Catalog cache.** `CatalogService` mirrors the full resource catalog into local SQLite inside a single transaction, so a mid-sync dropout cannot leave partial data. Offline browsing, searching, and filtering work without the hub. Undownloaded resources render as ghost items (0.45 to 0.5 opacity) with a distinct background, so students can see what is not available.
- **Download queue.** `DownloadQueue` processes one file at a time with five retry delays of 6, 12, 24, 48, and 96 seconds. Hub outages pause queued work without consuming retries. Files download to a `.part` name and rename on completion, so a partial download never surfaces as a finished file. Pending downloads persist to the `pending_downloads` table and resume on reconnect.
- **Mutation queue.** `MutationQueue` persists profile updates, activity events, quiz submissions, and course unenrollment for replay on reconnect. Leaving a course removes local enrollment and queues its DELETE in the same profile-owned transaction; cached lessons and quiz history remain. Pending leaves are excluded from enrollment restoration. Permanent rejections and exhausted retries are removed and logged.
- **Connectivity monitor.** Hybrid detection: `connectivity_plus` platform events for instant notification and immediate transport re-evaluation, plus an HTTP `/ping` heartbeat with a 4-second timeout. Online checks run every 30 seconds; while offline the heartbeat backs off 30→60→120→240→300 seconds and a platform network event wakes it immediately. Reconnect flushes pending downloads, mutations, and the catalog cache.
- **Profile isolation.** Each profile gets its own SQLite file (`lumina_{userId}.db`) and download directory. Startup restores the saved bearer token and database profile before background services begin. Profile switches suspend queued work before changing credentials and storage. Quiz submissions retain their originating database and reject stale responses; the audit of other asynchronous consumers remains in progress.
- **Offline quiz grading.** Authenticated quiz downloads include answer keys for offline grading; anyone with a downloaded quiz can inspect its key. Attempts persist locally and sync on reconnect. The server grades the submitted version against its saved definition and enforces the current attempt limit; replaying an existing attempt does not use another attempt. Retained older versions remain selectable, so this is not a tamper-proof exam system. Unknown versions return 409; definitions lost before version history was introduced cannot be reconstructed. The timer pauses when the app backgrounds and resumes when the student returns.

**Content experience**

- **Course browser and player.** Browse, enroll, and track progress through structured courses. Courses contain resources organized into ordered topics with teacher-authored quizzes. A course disappearing from the published catalog hides it from Browse while retaining cached lessons and study history for offline use.
- **Flashcards.** SM-2 spaced-repetition decks with a dedicated library, deck details, editor, and tap-to-flip study mode; teachers create decks and review submissions on the web dashboard. Optional subtle animations ship behind a Settings toggle (off by default).
- **Video with picture-in-picture.** Minimizing playback continues in native PiP or a mini overlay. Reopening the overlay transfers its controller to the fullscreen page; closing the owner disposes it. Course completion stays attached across those handoffs. Native streaming validates the pinned hub CA and hostname; other hosts retain platform trust. Videos support Range seeking without server transcoding.
- **PDF viewer.** `pdfx` with pinch-to-zoom and zoom buttons (0.25x steps). Page position persists to `SharedPreferences`; a 6-column page grid provides rapid navigation.
- **ZIM article browser.** Archive browsing requests 50 articles; `/zim/articles` permits up to 500, while `/zim/search` permits up to 100 results. Downloaded articles are saved as `index.html` plus separate asset files for offline rendering.
- **Search recommendations.** An on-device scorer ranks resources locally for the "Recommended for You" row.

**Resilience**

- **Triple data fallback.** Every resource lookup tries the server API, then the `CatalogService` SQLite cache, then the local downloads table.
- **Staleness detection.** Before opening a local file the app compares cached mtime with the server and re-downloads when outdated.
- **Token renewal.** Authenticated 401 responses attempt renewal through a 7-day refresh token and then a 365-day persistent key before local logout. Anonymous failures leave the login generation unchanged; 403 responses do not trigger renewal. The server atomically checks expiry and consumes each refresh token or persistent key once. Logout requires a live session or renewal credential, revokes that account's tokens, and clears the browser cookie on a 303 redirect. Expired access tokens alone cannot revoke a live account.
- **Keystore recovery.** Failed reads do not block the login screen. After repeated profile-list read failures, recovery removes only that list key and keeps unrelated secure-storage entries. Previously saved profiles may need to sign in again.

**UX and accessibility**

- 6 languages (English, Hindi, Kannada, French, Tamil, Telugu): 446 ARB keys with ICU plurals in Flutter, 928 JSON keys on web, identical key sets across all six files.
- Five Noto families are declared as bundled `.ttf` assets; the Flutter theme currently uses its default font. Runtime font downloads are not required.
- The design requires 48x48px touch targets and labels for icon-only buttons. Physical accessibility and text-scaling checks remain part of release validation.
- `PopScope` double-back-to-exit with a 2-second window (first press shows an auto-expiring toast; second press exits).
- 4-tab bottom navigation (Dashboard, Browse, Saved, Profile), always visible.

### Hub server (FastAPI)

Focused router modules plus `zim_handler.py` cover auth, student sync, teacher analytics, course management, content CRUD, media streaming, account management, passwords, audit logs, system health, and ZIM serving. Flashcard deck management and submission/review routes have separate modules. The route-by-route reference is the OpenAPI spec at `/docs` when the server runs; module responsibilities are documented in docstrings under `Debian Server/app/routers/`.

Operational details:

- **Soft-delete lifecycle.** Deleting a library resource sets `status = 'deleted'` plus `deleted_at` (30-day recycle bin); an hourly purge hard-deletes file and row. Failed file removal retains the revocation record for retry. Deleted resources disappear from catalog, search, direct-ID and quiz downloads, and associated ZIM serving routes. Dedicated ZIM archive deletion is permanent and requires the uploader or an admin. Deleting a course topic with its resources is also permanent; a file-removal failure retains its metadata and returns an error for retry.
- **Rate limiting.** Per-IP sliding window at 200 requests/minute (configurable), exempting localhost, static assets, `/ping`, and ZIM GETs; ZIM uploads have a separate 5-per-5-minute cap and logins are capped at 10 failed attempts per minute per IP.
- **Content standards.** Uploads validate against a controlled subject taxonomy and grades 1 to 13 (0 reserved for pre-primary, 13 for bridging and exam prep; "General" also accepted); source and license metadata are collected at upload with defaults (`Unknown` / `Internal Only`) when omitted. Duplicate uploads on `title + subject + grade + language + resource_type` are rejected with a `409` response plus an explicit `force_upload` override. Upload language metadata accepts `en`, `hi`, `kn`, `fr` (Tamil/Telugu UI exists but is not yet an upload language option). Quiz creation requires every question to carry a correct answer (`correct_answer` or `correct_answers`); answerless quizzes are rejected with `400` because the app cannot load or grade them.
- **Audit logging.** Admin actions and resource status transitions append to `data/admin_actions.log` with UTC timestamps and acting user IDs; retention is configurable. Admin Settings also exposes logging preferences (minimum severity and event-category checkboxes, stored in `settings` and applied by `app/audit_filters.py`), plus durable `hub_event` entries for remote/network/self-repair/setup notifications mirrored to the admin log, `data/hub.log`, admin toasts, and the hub laptop console.
- **No external dependencies.** The server starts and serves every endpoint with no internet connection.
- **Security hardening.** The built-in `admin` account gets a random first-login password unless `LUMINA_ADMIN_PASSWORD` is set (`sudo LUMINA_ADMIN_PASSWORD='<password>' bash setup_hub.sh`); it is stored in `data/admin_bootstrap_password.txt` (mode 0600), printed by `setup_hub.sh`, and never rewritten by a setup rerun. `reset_admin.sh` changes it later or restores a disabled admin. Teachers can only edit/delete their own resources, quizzes, flashcard decks, and ZIM archives (admin override via `can_manage_resource()`); courses are shared hub content that any teacher may manage, including archive and export. Forced password resets block normal API use until completed. CORS tightened to specific methods and headers. GZip compression on JSON responses >500 bytes (skips Range requests for streaming). Password strength validation enforced on all new accounts. Profile icon uploads require authentication. Teacher/admin web pages are LAN-only; remote requests receive `403 remote_admin_unavailable`.

### Web dashboard

The hub serves 12 vanilla HTML/CSS/JS pages: dashboard, courses, students, student detail, student guide, content manager, flashcards, danger zone, settings, help, welcome (captive portal), and error. Server-side role checks protect the teacher/admin pages; the student guide, welcome page, and static assets are public. The pages use six locale files and debounced search inputs; matching keys do not establish translation quality.

Navigation loads a complete document for each page, so page scripts have separate scopes and browser back/forward navigation restores the matching content and URL.

---

## API / Interface Overview

Routes are grouped by prefix: student- and teacher-facing routes live under `/api`, `/student`, `/teacher`; captive-portal and health routes are public. The authoritative route list is the OpenAPI spec served at `/docs` (and `/redoc`) when the server is running; a static count here would go stale.

Notable endpoint behaviours:

- **Streaming.** Media endpoints serve HTTP Range requests (206 Partial Content) so students can seek without full download. The server does not transcode; target phones decode in hardware.
- **Auth.** Opaque session tokens (`LUMINA_HUB-`, `LUMINA_REF-`, `LUMINA_PER-` prefixes) are validated against SQLite session rows with the three-tier renewal described above; passwords are hashed with bcrypt server-side. Offline login recognizes a previously stored local profile and uses that profile's own cached session; it does not verify the entered password while the hub is unreachable.
- **Flashcard retries.** `/api/flashcards/submit` accepts a stable `client_submission_id`. Repeating the same owner's normalized payload returns the original submission and its current status; reusing the ID with another owner or payload returns 409. Requests without the ID remain accepted but are not deduplicated.
- **Course transfer.** Export/import preserves titles, resource types and order, quiz definitions, topic assignments and unlock policy, and covers. Imports allocate new course/resource/topic IDs. ZIP uploads are limited to 500 MiB compressed and expanded; `course.json` is limited to 4 MiB. Files stream in bounded chunks and failed imports roll back their rows and new files.
- **ZIM serving.** HTML from `/zim/page` has asset paths rewritten to `/zim/asset` endpoints that read lazily from the `.zim` binary. `/zim/articles` permits up to 500 articles and `/zim/search` up to 100 results. ZIM storage is bounded by upload-time size limits (uploads refuse when under 2 GB free); a startup task re-indexes any archive missing its article rows.

The full OpenAPI spec is served at `/docs` when the server is running; the route inventory changes too often to duplicate here.

---

## Data Model

Server: a single SQLite file at `data/hub.db` in WAL mode. All access goes through `app/async_db.py` helpers (`db_fetch`, `db_fetch_one`, `db_exec`, `db_exec_many`), which run queries in a dedicated worker thread pool (`_DB_EXECUTOR`) so the event loop stays free; `db_run(callback)` is used for multi-statement transactions.

The authoritative schema, spanning accounts and auth tiers, resources, ZIM metadata, courses, quizzes, flashcards, and analytics tables, lives in [`Debian Server/app/schema.py`](Debian%20Server/app/schema.py) and is initialized by [`Debian Server/app/database.py`](Debian%20Server/app/database.py). Do not trust a summary here over those files.

Hub startup adds the missing flashcard retry columns without replacing existing rows and creates the quiz-version history table. Quiz snapshots survive soft deletion and are removed on permanent content deletion. Back up existing data before upgrading; database recreation is not required for these server changes.

Client: profile-owned SQLite databases use schema version 20; see `EduMesh-Android/lib/core/storage/db_helper.dart`. The v18/v19 upgrade preserves stored rows, adds submission fields, and converts known archive/article identities without moving downloaded files. Legacy records with unknown or ambiguous archive identity remain preserved rather than guessed. Historical submission payloads cannot be reconstructed. Downloads use profile-scoped resource IDs, and saved ZIM articles use both archive and article IDs. Do not clear app data to upgrade.

---

## Performance Data

Design targets (cold start ≤ 4 s, cached catalog load ≤ 800 ms, 0 jank frames, single-resource query ≤ 50 ms, release APK ≤ 25 MB). The 250-concurrent-student concurrency target is a design figure; no representative load test validates it. No current run establishes the cold-to-interactive, scrolling, or older-phone performance targets. A repeatable benchmark harness is not in scope for the PoC.

---

## Engineering Trade-offs

**SQLite over PostgreSQL.** WAL-mode SQLite keeps a classroom hub's database local and avoids a separate database service. Writes still serialize. A move to another database needs measured workload evidence; the current tests do not establish a maximum student count.

**Bounded ZIM search.** Archive browsing requests 50 articles; search calls request 30 or 50 results. The server caps article lists at 500 and search at 100. Bounded results avoid loading an entire archive into a phone's memory. Real large-archive behavior still needs validation on supported hardware.

**Test coverage vs. offline reliability.** The default suites are intentionally capped and focused: 40 server regression tests and 37 Flutter unit/widget tests (0 skipped), run in parallel, plus six browser journeys. Browser journeys exercise educator authentication, content management, course/quiz publishing, and submission review against real FastAPI, SQLite, and files. Android journeys use the same disposable hub for offline downloads, profile isolation, quiz and flashcard recovery, and native video playback; the migration fixture uses native SQLite. Focused server tests protect remote access, quiz/content integrity, resource ownership, discovery, provisioning, and self-repair without repeating those UI journeys. Test startup substitutes host hotspot and WiFi capability commands. The video journey substitutes the PiP channel to exercise in-app mini-player handoffs; a real-response interceptor controls timing in the quiz profile-switch check. ZIM indexing, upload and import tests use tiny real archives with libzim. Platform-only restore CLI tests were removed from the default suite under the ≤40-per-suite rule, so these checks do not replace Debian restore, hotspot, or physical client validation.

**Provisioning paths.** Run Linux scripts with explicit Bash, for example `sudo bash ./setup_hub.sh`. Provisioning generates systemd units, the NetworkManager dispatcher hook, and scheduled backups from the resolved installation directory, including paths containing spaces, and installs `ffmpeg`, the SQLite CLI and Python ZIM bindings. The hotspot uses `10.42.0.1/24` with local wildcard DNS; a managed IPv4 redirect accepts HTTP port 80 only on that hotspot interface/address and forwards it to the port-8080 probe listener. These source changes still require validation on a Debian hub and supported client devices.

---

## Tech Stack

| Layer | Technology | Purpose |
|---|---|---|
| Mobile app | Flutter 3.x (Dart) | Android student client |
| HTTP client | Dio 5 | API calls, interceptors, retry |
| Local database | SQLite via `sqflite` | Offline cache, pending queues (schema v20) |
| Secure storage | `flutter_secure_storage` | Session tokens, credentials |
| Server | FastAPI (Python) | REST API, background tasks, static files |
| Server DB | SQLite WAL mode | Analytics, sessions, content metadata |
| Auth (server) | bcrypt + opaque session tokens (SQLite-backed) | Password hashing, role-based access |
| Auth (offline client) | Profile-scoped secure storage | Previously authenticated profile recognition |
| Thumbnails | ffmpeg + PyMuPDF | Video black-intro skip, PDF 0.3x scale |
| Video streaming | HTTP Range requests | 206 Partial Content for seek |
| Captive portal | dnsmasq + NetworkManager | DNS hijack to hub welcome page |
| Frontend | Vanilla HTML/CSS/JS | Teacher/admin dashboard (12 pages) |
| i18n (Flutter) | ARB files + `flutter gen-l10n` | 6 languages, ICU plurals, 446 keys |
| i18n (Web) | JSON lang files + `lumina.js` | 6 languages, 928 keys each |

Direct dependencies of the Flutter app are listed in `pubspec.yaml`; server dependencies in `requirements.txt`. No CDN-served assets and no external APIs appear in the offline-critical path.

---

## Setup and Deployment

> **First time installing on a hub laptop?** Follow [docs/HUB-SETUP.md](docs/HUB-SETUP.md) end to end. It covers hardware checks, Debian installation, expected output, and troubleshooting. The commands below are the short version.

### Development

```bash
# Server (Terminal 1)
cd "Debian Server"
python scripts/make_hub_cert.py      # Generate the local CA and hub certificate once
python main.py                       # HTTPS on 8000; HTTP probes on 8080

# Student app (Terminal 2)
cd "EduMesh-Android"
flutter run                          # Connects via lumina.hub -> 10.42.0.1:8000
```

The first-boot admin login is `admin` with a randomly generated password: `setup_hub.sh` prints it and stores it in `data/admin_bootstrap_password.txt`, and setup reruns leave an existing admin credential untouched. Override it with `sudo LUMINA_ADMIN_PASSWORD='<password>' bash setup_hub.sh`; the value is validated against the same strength rules as every other account. Use `reset_admin.sh` for an explicit recovery reset.

On the hub, `sudo bash ./reset_admin.sh` prompts for a chosen password without echo, revokes the built-in admin's token chains, and restarts the service. It can restore a disabled account while its role remains `admin`. If interrupted or the restart fails, follow its recovery instruction before using the hub.

The operator menu wraps maintenance behind one command: `sudo lumina-hub` opens an interactive menu and also accepts direct subcommands that ask for needed choices and locations: `sudo lumina-hub hotspot` (confirms local-hotspot-only switch), `sudo lumina-hub wifi` (scans and asks which network), `sudo lumina-hub backup` (asks where to save, including a mounted external drive), and `sudo lumina-hub restore` (lists backups and asks where to restore from). `setup_hub.sh` installs the `/usr/local/bin/lumina-hub` launcher.

### Production (Debian laptop)

```bash
cd /opt/lumina/"Debian Server"
sudo bash ./setup_hub.sh             # Idempotent. Starts the hub.
sudo systemctl start lumina-hotspot  # Activates the WiFi hotspot
```

`setup_hub.sh` provisions system dependencies, a Python venv, UFW firewall rules, dnsmasq captive-portal DNS via NetworkManager, systemd services, starts the Lumina Hub WiFi hotspot immediately (and on every boot), disables lid-close sleep and idle suspend, and sets a 65,535 file-descriptor limit. Progress is saved in `data/setup_progress`. All internet downloads (apt packages, Python requirements, cloudflared and the optional Android build) run together in one up-front download phase; if the internet drops, setup waits and retries automatically every 30s (override with `LUMINA_SETUP_RETRY_SECONDS`) until connectivity returns, then continues, so it can be left running overnight. Every later step is local/offline. After the steps finish, a verification pass re-checks every apt package, Python requirements (`pip check`), cloudflared, core/TLS files, enabled units, hub HTTPS `/ping` and CA port, database integrity, hotspot, and UFW; missing pieces are repaired/retried and anything still broken is reported with a `verify_fail` error.

A boot-time WiFi watchdog (`lumina-wifi-fallback.timer`, every 60s after a 45s boot delay) checks WiFi-uplink mode: if no WiFi connection returns within 20s it runs `setup_uplink.sh --hotspot`, restoring the local "Lumina Hub" hotspot, recording the fallback, and remembering the saved SSID in `data/wifi_uplink_retry`. While on the fallback hotspot it scans for that SSID and automatically reconnects when reachable (or retries blind every `LUMINA_WIFI_RETRY_BLIND_SECONDS`, default 600s), then clears the retry state; remote access resumes automatically once connectivity returns. Choosing hotspot explicitly via the menu/admin clears the retry state. Hub events (new/restarted tunnels, network offline/online, WiFi fallback, self-repair, setup verification) are written to the admin audit log as `hub_event` entries, shown as on-screen toasts plus log rows in admin Settings, and printed live on the hub laptop console (`/dev/tty1`/active TTY; disable with `LUMINA_CONSOLE_NOTIFY=0`). Unchecking "Hub notifications" in admin logging preferences suppresses both admin-log and console event notifications. If the script is stopped or loses power, the next `sudo bash ./setup_hub.sh` resumes from the first unfinished step; `--restart` clears the checkpoints for a full run.

On every boot the `lumina-self-repair.service` oneshot runs `self_repair_hub.sh` before `lumina-hub`: it recreates missing data folders, checks `data/hub.db` integrity, quarantines a corrupt database and rebuilds it with `sqlite3 .recover` or the newest valid `backups/*/hub.db`, and regenerates missing/invalid TLS material while preserving a healthy CA. Repairs are logged to `data/self_repair.log`; a healthy boot writes nothing. Run it manually from the menu option 12 or `sudo lumina-hub self-repair`. It needs internet for the initial `apt`/`pip` pass and is idempotent for offline re-runs when package caches are warm; `ffmpeg` and the Python ZIM bindings must be present for thumbnails and ZIM processing.

`hub_network.py` (with pure formatting helpers in `hub_banner.py` and CLI entry in `hub_cli.py`) keeps the boot banner (`/etc/issue`), LAN DNS config, and leaf certificate SANs in step with the hub's current addresses. It runs as a non-fatal `ExecStartPre` for `lumina-hub`, from the NetworkManager dispatcher hook on address changes, and via `lumina-banner.timer` 18 seconds after boot for a clean full-screen banner redraw. The banner shows only the server WiFi IP (no certificate URL) plus a QR code for the connected WiFi network (or hotspot), and prints a `QR error:` line when no connected WiFi network can be found. `sudo bash ./setup_uplink.sh` selects a base WiFi/router for internet and router-LAN portal access (`--wifi "SSID"`, `--ethernet`, or `--hotspot` to return to hotspot mode). With a single WiFi radio, base WiFi mode disables the hotspot; Ethernet DHCP works alongside the hotspot and is preferred automatically in base WiFi mode when plugged into a router. The same switch is available from the menu (`sudo lumina-hub`, option 2), or directly with `sudo lumina-hub hotspot`. Setup ends by offering `setup_remote.sh` (which prints the Cloudflare login link when Wrangler needs one). Set `LUMINA_SETUP_REMOTE=1` to opt in during unattended installs without prompting.

### HTTPS

The hub runs HTTPS on port 8000. A second plaintext listener on port 8080 answers the operating system's captive-portal probes and serves `GET /tls/hub-ca.crt`; other paths redirect to HTTPS. `hotspot_http.py` redirects port 80 to 8080 only on the hotspot interface/address. See [ADR-008](docs/adr/ADR-008-hub-tls.md).

`setup_hub.sh` generates the certificate before starting the service:

```bash
cd "Debian Server"
venv/bin/python scripts/make_hub_cert.py      # Idempotent; --force rotates the CA
```

It writes `data/tls/hub-ca.{key,crt}` (a local CA) and `data/tls/hub.{key,crt}` (the leaf, with SANs for `lumina.hub`, `localhost`, `127.0.0.1`, `10.42.0.1`, and every current LAN/router IPv4 address; `hub_network.py` renews the leaf when a new address appears). Private keys are mode 600 and everything under `data/` is git-ignored. Setup then installs the CA into the hub's own trust store (`/usr/local/share/ca-certificates` plus `update-ca-certificates`), so a browser on the hub machine reaches the dashboard with no warning.

A teacher opening the dashboard from a *different* device must import `Debian Server/data/tls/hub-ca.crt` from a trusted channel into that device's trust store before using the dashboard. The Android app fetches that certificate from port 8080 on first contact, stores it in secure storage, and validates the chain and hostname against it. Ordinary certificate renewal preserves this CA. Explicit CA rotation requires clients to establish trust again; the app rejects a replacement CA while its old pin remains stored.

Development on a non-Debian machine needs the same generator run once: without a certificate `main.py` serves plaintext, and the app will not talk to a hub it cannot authenticate.

**What this does not buy you.** A self-signed certificate stops passive sniffing on the hotspot, which is the realistic threat in a classroom. It does not stop an active man-in-the-middle: anyone who can join the WiFi and intercept the first handshake is not stopped by a CA the hub generated for itself. Pin the CA out of band if that threat applies to you.

### Remote access (opt-in)

The hub stays local-only until remote access is enabled. On the hub, after `setup_hub.sh` has installed `cloudflared`, the one-command path is:

```bash
cd "Debian Server"
sudo bash ./setup_remote.sh
```

`setup_remote.sh` deploys the Cloudflare Worker in `cloudflare-worker/` (creating the KV namespace and setting `PUBLISH_SECRET` from `data/remote_identity.json`; if Wrangler is not logged in it prints the Cloudflare login link and, on a headless SSH session, the port-forward needed to complete the callback), writes the systemd drop-in `/etc/systemd/system/lumina-hub.service.d/remote.conf` with `LUMINA_RENDEZVOUS_URL` and `LUMINA_REMOTE_AUTO_ENABLE=1`, restarts `lumina-hub`, and waits for `/remote/status` to report an active tunnel. With `LUMINA_REMOTE_AUTO_ENABLE=1` the hub starts the Quick Tunnel on boot. The first heartbeat check runs after 15 seconds, then every four minutes while healthy; a dead tunnel or failed publish retries at 15, 30, 60, 120, then 240 seconds instead of waiting a full four-minute cycle. A disabled hub makes no timer polls: it sleeps on a wake event, and enable/disable wakes the heartbeat immediately so a failed first publish is retried without a polling delay and the healthy interval restarts. Admin enable/disable, startup restore, and the heartbeat share one lifecycle lock, so disable cannot race a late publish or tunnel start. A new cloudflared process clears any stale URL until it prints its own, so the heartbeat cannot republish an old tunnel, and a process that exits without a URL fails the start immediately. Set `LUMINA_RENDEZVOUS_URL` in the environment to skip the Worker deploy and reuse an existing deployment. While the hub has no internet connectivity, the heartbeat pauses tunnel/publish retries and polls every 30 seconds, resuming immediately when connectivity returns. A tunnel that has been up for at least the 15-minute warm-up grace is health-probed; an unhealthy probe restarts `cloudflared` before publishing again.

**Stable Worker proxy.** The Cloudflare Worker in `cloudflare-worker/` is also a stable public origin for the hub, not just a rendezvous lookup: its root and any non-API path reverse-proxy to the current published Quick Tunnel URL, so a paired app keeps one `https://...workers.dev` origin across hub restarts and tunnel hostname changes. `GET /resolve/<school_id>` returns the live record plus `proxy_url` (the Worker origin), and the app prefers `proxy_url` over the ephemeral `trycloudflare.com` hostname because the proxy works before Cloudflare finishes publishing a newly started tunnel. `PUT /publish/<school_id>` stores a 10-minute record, `DELETE /publish/<school_id>` removes it, `GET /health` returns `{"ok": true}`, and the proxy returns `503` JSON when no live hub record exists. Only `https://*.trycloudflare.com` targets are accepted; `/resolve` answers are edge-cached for 30 seconds (publish/delete purge that cache) and metered at 60 requests/minute per client IP by the `RESOLVE_LIMITER` binding. See `cloudflare-worker/README.md` for deployment and rate-limit details.

The same two parts can be done by hand:

1. Deploy the Cloudflare Worker in `cloudflare-worker/` once: create its KV namespace, set `PUBLISH_SECRET`, and note the `workers.dev` URL. Then set `LUMINA_RENDEZVOUS_URL` in the hub service environment and restart. See `cloudflare-worker/README.md`.
2. Call `POST /remote/enable` with an admin session from the hub LAN (the OpenAPI page at `/docs` works locally). This starts a Cloudflare Quick Tunnel and publishes the endpoint to the Worker. A UPnP mapping is added only where the hub certificate can name a public address; today it cannot, so Tier 3 stays off and the tunnel is the remote path. `POST /remote/disable` reverses the enabled parts, and `POST /remote/publish` refreshes the record; the hub also refreshes it every four minutes while enabled.

A paired phone checks the hotspot gateway first, then races any advertised direct WAN mapping and Cloudflare tunnel endpoints; the first HTTP endpoint to answer carries requests, and the WebRTC data channel upgrades the route in the background so signaling never delays a request. A working route stays usable while it refreshes: once the 30-second retry window expires, the next request returns that route immediately and re-evaluation runs in the background. On a cold or failed connect the remote route starts after a 100 ms local-probe head start and races the still-pending local probe, so a remote-only phone no longer waits out the local timeout; the whole attempt is bounded to 5 seconds. Concurrent callers share one connection attempt, an offline result is cached for 5 seconds so request bursts do not become probe storms, and resolved endpoints are cached for 2 minutes with a fresh resolve when a cached hub has moved. Probe connections reuse a per-origin keep-alive client, a timed-out probe discards that client so a stalled response cannot hold a socket, the rendezvous resolve timeout fits inside the attempt budget, and locally answered probes skip remote resolution. Failed WebRTC upgrades back off 60→120→300 seconds instead of re-signaling on every refresh; the backoff survives reconnects to the same origin and resets on network changes or a new endpoint. The local probe is bounded to 3 seconds. While a student is logged in on the school WiFi, the app pairs itself through the authenticated LAN route `POST /remote/pair-device`; the hub refuses that route for requests that arrived through a remote entry point, and when remote access or its rendezvous URL is not enabled. Manual pairing codes remain available from an admin:

- `POST /remote/pairing-code` returns a short code, kept in memory and valid briefly.
- While the phone is still on the hub WiFi, the student enters the code under **Remote access** on the login page. `POST /remote/pair` exchanges it for a per-device signing key; the hub stores the device ID and key hash in `remote_devices`.
- `GET /remote/devices` lists paired devices; `DELETE /remote/devices/{device_id}` revokes one; `DELETE /remote/devices/revoked` removes all revoked rows (active devices stay paired).

Remote requests carry `X-Lumina-School-Token`: an HMAC over method, path, query, timestamp, and nonce. Tokens last five minutes for API calls and six hours for read-only media paths, because a player keeps one header for a whole video.

Known limits:

- Downloads, PDFs, and video streams use HTTP (tunnel or WAN origin); the WebRTC data channel refuses media paths.
- Teacher and admin web pages are LAN-only: `/dashboard`, `/index.html`, and every `/static/*` portal page are refused (403 `remote_admin_unavailable`) for remote requests, including paired-device tokens and WebRTC-bridged calls. Only `/welcome`, `/static` assets (css/js/assets/lang/fonts), and the error page stay remote-reachable. Kiwix article assets still need the LAN; treat ZIM browsing as local-only until those flows sign every subresource request.
- `cloudflared`, `aiortc`, and `miniupnpc` are optional at boot: the hub starts without them and reports the affected tiers as unavailable. Direct WAN (Tier 3) is not advertised: the hub certificate names LAN addresses only, and serving plain HTTP over the WAN would expose passwords and session cookies. Add it only once a certificate covers a public name (for example a DDNS host); until then the tunnel is the only remote path.

### APK deployment

Copy `android/key.properties.example` to the ignored `android/key.properties` and supply your production keystore path and signing credentials. Release builds fail if these are missing; CI builds a debug APK without production secrets.

```bash
cd "EduMesh-Android"
flutter build apk --release --split-per-abi --target-platform android-arm,android-arm64
scp build/app/outputs/flutter-apk/app-arm64-v8a-release.apk user@server:Project-Lumina/uploads/EduMesh.apk
scp build/app/outputs/flutter-apk/app-armeabi-v7a-release.apk user@server:Project-Lumina/uploads/EduMesh-32bit.apk
sudo systemctl restart lumina-hub.service
```

The split APKs stay under the 25 MB release budget (arm64 ~19.5 MB, armv7 ~17.5 MB). The welcome page's main button serves `EduMesh.apk` (arm64); older 32-bit phones use `EduMesh-32bit.apk`. Debug APKs are much larger (~100 MB) because they carry the JIT kernel and emulator x86_64 libraries and are not deployment artifacts.

### Quality gates

The normal suites keep a focused regression set (40 server tests, 37 Flutter unit/widget tests) covering auth, remote access, content/quiz integrity, offline discovery, provisioning, and self-repair. Browser tests live in `Debian Server/e2e/`, separately from `tests/`, so the normal server command does not require Chromium. `tests/live_hub.py` shares disposable server startup with browser tests and `scripts/run_android_e2e.py`; each browser journey gets a new database and browser context. Server fixtures isolate runtime files before importing the application. Both pytest suites run in parallel across CPU cores through `pytest-xdist` (`addopts = -n auto` in `Debian Server/pytest.ini`; set `PYTEST_XDIST_AUTO_NUM_WORKERS=4` to cap workers on a small machine; pass `-n 0` for a single focused test file; each worker gets its own isolated workspace). Flutter test files also run concurrently; use `flutter test --concurrency N` to tune and CI runs with `--concurrency "$(nproc)"`. Android integration journeys stay sequential because one emulator cannot host concurrent test apps.

```bash
cd "EduMesh-Android"
dart analyze lib/ integration_test test   # Must be 0 errors, 0 warnings
flutter test --concurrency 8
flutter gen-l10n                          # Regenerate localizations after ARB changes
cd "../Debian Server" && python -m pytest
```

Run browser journeys from `Debian Server`:

```bash
python -m pip install -r requirements-e2e.txt
python -m playwright install --with-deps chromium
python -m pytest e2e
```

Run Android journeys from the repository root after booting a **disposable emulator**:

```bash
python scripts/run_android_e2e.py --device emulator-5554
```

The runner requires server dependencies, Flutter, adb, and ffmpeg on PATH; `--flutter`, `--adb`, and `--ffmpeg` accept executable paths. Use a supported JDK for the Android build (CI uses Java 21; the Windows validation host used Java 25). It verifies Android has a network, connecting the emulator's open `AndroidWifi` access point if needed. It creates synthetic students, a one-page PDF, a quiz, and a two-video sequential course through real APIs, forwards the hub's loopback port with adb, and removes forwarding and temporary data on exit. `--plain-name "<journey name>"` runs a single Android journey independently. Both E2E suites have dedicated CI jobs; Android runs on one API-35 emulator without a device/browser matrix or automatic retries. Logs and test artifacts belong in the operating-system temporary directory.

Six browser journeys protect login/history/logout and admin recovery; resource upload/edit/delete; course authoring and student quiz grading; flashcard approval; standalone quiz editing and versioned grading; and class/subject/account administration. Five Android journeys protect profile-owned downloaded lessons during hub outages; flashcard submission replay; downloaded quiz grading, replay and profile switching; offline course unenrollment through reopen and reconnect; and native HTTPS video playback with mini-player handoffs, course completion, and sequential lesson unlocking. A separate native SQLite integration check covers v18/v19 data preservation, archive-scoped identity, quiz cache retention, queue cancellation, and interrupted ZIM downloads. API permutations, token renewal, rollback, and concurrent replay remain integration tests.

The updated non-English recovery and connection instructions are machine drafts awaiting native-speaker review.

### Validation status

Local checks on Windows, 31 December 2026, after the logging-preferences and remote-access updates, test-suite trim and parallelization, and the server module split. Times are approximate for this machine and exclude dependency installation; these results do not establish a completed whole-repository audit or physical-device performance.

Toolchain: Flutter 3.47.9 / Dart 3.13.7, AGP 9.5.0, Gradle 9.8.2, Kotlin 2.4.21, JDK 21 in CI. Python pins resolve on 3.11 (Debian 12) through 3.14; Python 3.15 is blocked upstream because PyMuPDF 2.1 depends on `onnxruntime`, which has no cp315 wheel.

| Suite | Result | Runtime |
|---|---|---|
| Server regression (`python -m pytest`, xdist auto) | 40 passed; 0 skipped; each `pytest-xdist` worker gets its own isolated workspace | ~19–25 s |
| Browser E2E (`python -m pytest e2e`, 4 workers) | 6 passed; fresh data and context per journey | ~39 s |
| Flutter unit/widget (`flutter test --concurrency 8`) | 37 passed | ~7–8 s |
| Flutter analysis (`dart analyze lib/ integration_test test`) | No issues found | — |
| Flutter deps/build | `flutter pub get --enforce-lockfile`, `flutter gen-l10n`, debug APK built (`app-debug.apk`, arm/arm64; existing KGP plugin warnings) | ~76 s |
| Static/security gates | Python syntax, JS `node --check`, Bash `bash -n`; locale parity 928 web / 446 Flutter keys; Ruff 0.17.3 (`F401,PLR0913,T201,TD001`) clean; `pip-audit` runtime/dev no known vulnerabilities | <1 min |
| Android E2E and native SQLite | Not run on this Windows host in this pass; dedicated `e2e-android` GitHub Actions job remains configured | — |
| Android release build | BLOCKED: signing gate requires `android/key.properties`; no production credentials introduced | — |

The default suites hold 40 server and 37 Flutter focused tests (0 skipped) under a hard ≤40-per-suite cap; parallel runs use `pytest-xdist` (`addopts = -n auto`) and `flutter test --concurrency`. Platform-only restore CLI tests were removed from the default suite; Linux restore CLI and physical hotspot validation remain necessary.

### Historical validation notes

The dated entries below are archival records from earlier points; current suite counts and results are in the table above.

**Remote-access pipeline (3 December 2026):** `python -m pytest -q --ignore=e2e` → 194 passed, 13 skipped, 3 warnings (one third-party `anyio` deprecation and two duplicate-operation-ID warnings raised by the docs test); `python -m pytest tests/test_dos_guards.py -q` → 12 passed; `flutter test` → 88 passed; `dart analyze lib/` → no issues; `flutter build apk --debug` → built `app-debug.apk` (the build warns that `app_settings`, `flutter_webrtc`, and `pdfx` still apply the Kotlin Gradle plugin, which a future Flutter release will reject). The remote tests cover token binding, the media-vs-API token age split, Quick Tunnel URL parsing, pairing through the middleware guard, the direct-WAN host check, the no-public-TLS WAN gate, tunnel-failure UPnP cleanup, and the in-process ASGI bridge. They do not cover a real `cloudflared` process, `aiortc`, `miniupnpc`, a router's UPnP mapping, or WebRTC across two networks; none of those three packages is installed on this machine. On this machine `%TEMP%\pytest-of-<user>` is access-denied to the running user, so the server suite ran with `--basetemp`; an undamaged environment does not need that flag.

**Remote transport performance (26 December 2026):** `python -m pytest -q --ignore=e2e` → 213 passed, 13 skipped, 3 warnings (the same third-party `anyio` deprecation and two duplicate-operation-ID warnings); `flutter test` → 108 passed; `dart analyze lib/` → no issues. `test/connection_manager_test.dart` covers coalesced concurrent probes and the 5-second offline retry cache (25 sequential requests while offline cause one probe), endpoint racing while one probe is held open, background P2P upgrade without blocking the HTTP request, endpoint-cache reuse plus refresh after a hub tunnel move, dead-P2P teardown and re-evaluation, clearing the remote origin on invalidation, credential-reload ordering, and P2P adapter transport-failure mapping. The second pass adds checks that a live route returns while a 500 ms local probe refreshes in the background (asserted under 50 ms, more than 10× faster than waiting for that probe), a cold connect returns from the remote route while the local probe is still pending, a fast local answer skips remote resolution, a hung resolve is cut off by the connect deadline, four probes reuse one keep-alive connection, and failed P2P upgrades skip refreshes until their 60/120/300-second backoff expires, survive an invalidate/reconnect to the same origin, and discard a stalled probe client so the following probe recovers. `test/connectivity_backoff_test.dart` pins the 30→60→120→240→300-second offline heartbeat delays and 30-second online reset. The server tests cover the early boot check, 15→30→60→120→240-second failure backoff, holding at 240 seconds, zero timer polling while disabled with immediate wake on enable, lifecycle-lock serialization, refusing to publish while cloudflared has not printed a URL, and failing start immediately when cloudflared exits without a URL. These are bounded-path and fake-transport checks; no physical-device latency benchmark, real cloudflared process, or multi-network WebRTC run was performed on this host.

**Remote-access abuse guards (3 December 2026):** the rate limiter now derives the client address from `CF-Connecting-IP` only when the TCP peer is loopback, so a LAN client cannot mint a fresh bucket per request by sending `CF-Ray`; the remote guard makes the same check, so spoofed headers cannot turn a hotspot client into a remote one. The limiter and a 2 MB JSON body cap run before the remote token check, so an unauthenticated flood costs neither an HMAC nor a device lookup. Login failures share that same per-client address instead of one loopback bucket. bcrypt runs behind two concurrency slots. Peer sessions are capped at 16 globally and 2 per device, with the slot released in the signaling `finally`; a message burst is rate-limited before a task is spawned and at most eight bridge calls run per session. `/zim/search` is rate-limited while article and asset reads stay exempt. Media reads under `/files` get their own 600-per-minute bucket instead of an exemption, so a request flood cannot bypass the limiter. A failed thumbnail generation is remembered for ten minutes so a corrupt video cannot re-run ffmpeg per request. `/docs`, `/redoc`, and `/openapi.json` are no longer reachable through the tunnel: they map every route and schema, and they remain available on the LAN. The Worker edge-caches `/resolve` for 30 seconds, purges that key on publish and delete, and meters `/resolve` per client IP with Cloudflare's native rate-limit binding. `tests/test_dos_guards.py` pins these behaviours. Not addressed: no token replay cache (a captured token is bound to method, path, and a five-minute window), and the media bucket bounds request count but not bytes or concurrent streams, so a few very large reads can still saturate disk I/O.

**Quiz-download visibility repair (17 October):** download queries now require a standalone quiz-cache key only for `quiz_cache` markers. File-backed course quizzes remain visible without that key, while markers whose payload is missing stay hidden. The native SQLite regression covers all three download lookups and removal of a file-backed quiz row; no schema or saved-data changes are needed. Profile-switch and interrupted-cache-replacement candidates described above remain open.

Focused repair checks: the exact-source SQLite reproduction failed before the fix and passed afterward. `dart analyze lib/` reported 0 errors, 0 warnings and 26 existing informational lints; all 121 Flutter unit/widget tests passed. The targeted native SQLite journey also passed on the API-37 emulator with temporary 3 GB RAM and outer runner exit 0 (`python scripts/run_android_e2e.py --device emulator-5554 --plain-name "Android SQLite keeps ZIM identity and cached local service mappings"`). That run used temporary PyMuPDF 1.24.11 because the pinned 1.24.9 has no wheel for this host's Python 3.14; the full Android UI suite was not rerun.

On 3 October, the installed Windows Dart CLI failed during performance-witness cleanup. Analysis passes with isolated CLI app-data paths; errors and warnings remain fatal, and informational lints remain reported. A [Dart SDK report](https://github.com/dart-lang/sdk/issues/63343) describes a matching failure. The normal CI command remains `dart analyze lib/ integration_test test`.

The profile journey clears the in-memory bearer and calls production `main()` to verify stored-session restoration. This remount does not reproduce an Android process cold start. The earlier cold-launch smoke does not measure time to interactive or establish the four-second target. The default 2 GB API-37 Pixel 4 AVD was killed by Android's low-memory killer during integration testing at about 452 MB RSS with swap nearly empty. The same disposable AVD passed the suite after a temporary increase to 3 GB; this is emulator test capacity, not evidence about older physical phones. Tiny real ZIM archives validate decoder indexing and import, but large archives and native WebView asset rendering still need validation. GitHub Actions CI runs these suites remotely; local validation is recorded above. Linux restore, physical hotspot/captive-portal behavior, ARM release signing, older/low-end hardware performance, accessibility and 250-student load remain gaps. The hub deployment has not been synced with these source changes.

Local `dart doc --dry-run` failed on 3 October in the installed documentation parser with a `RangeError`; generated API documentation remains unverified.

---

## Roadmap

The original proof of concept's feature scope is complete. The statuses below describe that release; current fixes still need the remaining validation listed above before deployment.

| Area | Status |
|---|---|
| Student app core (browse, download, view, offline) | Shipped |
| Courses, quizzes, flashcards (SM-2) | Shipped |
| Teacher/admin web dashboard, 6-language i18n | Shipped |
| ZIM/Kiwix offline article browsing | Shipped |
| Phone-to-phone sharing (ShareServer) | Shipped |
| Profile isolation and security hardening | Shipped |

---

## Contributing and Credits

College project submission. RajRishi1896 set the architecture and technical direction, and wrote the FastAPI server, the full web dashboard, and the deployment tooling. Felice George wrote the Flutter mobile dashboard and led UI/UX and accessibility work. The offline-first data layer (catalog cache, mutation/download queues, connectivity) is joint work with RajRishi1896 as primary author.

Maintenance focuses on correctness, offline reliability, and deployment safety within the existing proof-of-concept scope.

---

## License

MIT — see [LICENSE](LICENSE) for the full text, including third-party dependency
notices (Dart/Python packages, bundled Noto fonts under SIL OFL, NCERT content
under its own license).
