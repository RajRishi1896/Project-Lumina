<p align="center">
  <img src="Debian%20Server/static/assets/Horizontal Transparent Lightmode Icon.svg" alt="Project Lumina logo">
</p>

<h1 align="center">Project Lumina · EduMesh Hub</h1>

<p align="center"><em>An offline-first educational mesh for rural schools</em></p>

<p align="center">
  <img src="https://img.shields.io/badge/Flutter-3.x-02569B?logo=flutter" alt="Flutter">
  <img src="https://img.shields.io/badge/FastAPI-0.142-009688?logo=fastapi" alt="FastAPI">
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

Project Lumina is a proof of concept: an offline-first learning platform for schools where broadband, stable power, and student-owned devices cannot be assumed. One low-cost server laptop hosts all content and services. Android phones on a local hotspot consume the content through a Flutter app that remains fully usable when the hub is unreachable. The PoC is complete and shipped. Built for a college project. It won first place in the Innovation Open House at the college.

Two independent codebases form the system: a Flutter Android client (`EduMesh-Android/`) and a FastAPI server (`Debian Server/`, focused routers plus a ZIM handler). They share no code, no dependencies, and no toolchain. The application uses HTTPS on port 8000; HTTP on port 8080 serves connectivity probes and the public hub CA certificate. The laptop acts as gateway (NetworkManager shared mode at `10.42.0.1`).

**Why it exists.** Existing LMS platforms assume always-on broadband and one device per student. The environment this target provides neither. The project instead assumes nothing: no internet, one laptop for an entire school, content delivered by USB stick, and progress synchronized in the brief window a phone is near the hub. The PoC proved the architecture works; it is not a product roadmap.

**Current maturity.** The original proof of concept shipped. The current source changes address profile isolation, offline recovery, authentication, quiz grading, web authoring, and deployment safety. Server, Flutter unit/widget, browser, and Android suites pass locally. Debian restore and physical hotspot changes still await validation on Linux. See the [validation status](#validation-status) before deploying these changes. The 250-concurrent-student target remains a design figure validated only at small scale.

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
- **Download queue.** `DownloadQueue` processes one file at a time with exponential backoff (`3 * (1 << retryCount)`: 3, 6, 12, 24, 48 seconds). Files download to a `.part` name and rename on completion, so a partial download never surfaces as a finished file. Pending downloads persist to the `pending_downloads` table and resume on reconnect.
- **Mutation queue.** `MutationQueue` persists profile updates, activity events, and quiz submissions when the hub is unreachable and replays them on reconnect. Permanent rejections and exhausted retries are removed and logged. Course unenrollment still requires a connection to update the server.
- **Connectivity monitor.** Hybrid detection: `connectivity_plus` platform events for instant notification, plus a 30-second HTTP `/ping` heartbeat with a 4-second timeout. Reconnect flushes pending downloads, mutations, and the catalog cache.
- **Profile isolation.** Each profile gets its own SQLite file (`lumina_{userId}.db`) and download directory. Startup restores the saved database profile before background services begin. Profile switches suspend in-flight work before changing credentials and storage, so late responses cannot write into the next student's profile.
- **Offline quiz grading.** Authenticated quiz downloads include answer keys for offline grading; anyone with a downloaded quiz can inspect its key. Quiz attempts persist locally and sync on reconnect, when the server grades the answers independently. The timer pauses when the app backgrounds and resumes when the student returns.

**Content experience**

- **Course browser and player.** Browse, enroll, and track progress through structured courses. Courses contain resources organized into ordered topics with teacher-authored quizzes.
- **Flashcards.** SM-2 spaced-repetition decks with a dedicated library, deck details, editor, and tap-to-flip study mode; teachers create decks and review submissions on the web dashboard. Optional subtle animations ship behind a Settings toggle (off by default).
- **Video with picture-in-picture.** `MiniPlayerController` is a process-wide singleton. Minimizing playback continues in a mini overlay; closing it disposes the `VideoPlayerController`. Videos stream over HTTPS with Range support for seeking; the server honors Range on media endpoints and never transcodes.
- **PDF viewer.** `pdfx` with pinch-to-zoom and zoom buttons (0.25x steps). Page position persists to `SharedPreferences`; a 6-column page grid provides rapid navigation.
- **ZIM article browser.** Archive browsing requests 50 articles; `/zim/articles` permits up to 500, while `/zim/search` permits up to 100 results. Downloaded articles are saved as `index.html` plus separate asset files for offline rendering.
- **Search recommendations.** An on-device scorer ranks resources locally for the "Recommended for You" row.

**Resilience**

- **Triple data fallback.** Every resource lookup tries the server API, then the `CatalogService` SQLite cache, then the local downloads table.
- **Staleness detection.** Before opening a local file the app compares cached mtime with the server and re-downloads when outdated.
- **Token renewal.** Authenticated 401 responses attempt renewal through a 7-day refresh token and then a 365-day persistent key before local logout. Anonymous failures leave the login generation unchanged; 403 responses do not trigger renewal. The server atomically checks expiry and consumes each refresh token or persistent key once. Logout accepts a session cookie or Bearer token, revokes that user's tokens, and deletes the browser cookie on a 303 redirect.
- **Keystore recovery.** Failed reads do not block the login screen. After repeated profile-list read failures, recovery removes only that list key and keeps unrelated secure-storage entries. Previously saved profiles may need to sign in again.

**UX and accessibility**

- 6 languages (English, Hindi, Kannada, French, Tamil, Telugu): 431 ARB keys with ICU plurals in Flutter, 784 JSON keys on web, identical key sets across all six files.
- Five Noto families are declared as bundled `.ttf` assets; the Flutter theme currently uses its default font. Runtime font downloads are not required.
- The design requires 48x48px touch targets and labels for icon-only buttons. Physical accessibility and text-scaling checks remain part of release validation.
- `PopScope` double-back-to-exit with a 2-second window (first press shows an auto-expiring toast; second press exits).
- 4-tab bottom navigation (Dashboard, Browse, Saved, Profile), always visible.

### Hub server (FastAPI)

Focused router modules plus `zim_handler.py` cover auth, student sync, teacher analytics, course management, content CRUD, media streaming, account management, passwords, audit logs, system health, and ZIM serving. Flashcard deck management and submission/review routes have separate modules. The route-by-route reference is the OpenAPI spec at `/docs` when the server runs; module responsibilities are documented in docstrings under `Debian Server/app/routers/`.

Operational details:

- **Soft-delete lifecycle.** Deleting a resource sets `status = 'deleted'` plus `deleted_at` (30-day recycle bin); an hourly purge hard-deletes file and row. Deleted resources vanish from the catalog, search, and the direct-ID detail endpoint. (ZIM archive deletion is the exception: any teacher or admin can permanently delete an archive and its files, with no recycle bin.)
- **Rate limiting.** Per-IP sliding window at 200 requests/minute (configurable), exempting localhost, static assets, `/ping`, and ZIM GETs; ZIM uploads have a separate 5-per-5-minute cap and logins are capped at 10 failed attempts per minute per IP.
- **Content standards.** Uploads validate against a controlled subject taxonomy and grades 1 to 13 (0 reserved for pre-primary, 13 for bridging and exam prep; "General" also accepted); source and license metadata are collected at upload with defaults (`Unknown` / `Internal Only`) when omitted. Duplicate uploads on `title + subject + grade + language + resource_type` are rejected with a `409` response plus an explicit `force_upload` override. Upload language metadata accepts `en`, `hi`, `kn`, `fr` (Tamil/Telugu UI exists but is not yet an upload language option). Quiz creation requires every question to carry a correct answer (`correct_answer` or `correct_answers`); answerless quizzes are rejected with `400` because the app cannot load or grade them.
- **Audit logging.** Admin actions and resource status transitions append to `data/admin_actions.log` with UTC timestamps and acting user IDs; retention is configurable.
- **No external dependencies.** The server starts and serves every endpoint with no internet connection.
- **Security hardening.** Admin password defaults to `lumina2026` on first boot (reset via `reset_admin.sh`). Teachers can only edit/delete their own resources (admin override via `can_manage_resource()`). CORS tightened to specific methods and headers. GZip compression on JSON responses >500 bytes (skips Range requests for streaming). Password strength validation enforced on all new accounts. Profile icon uploads require authentication.

### Web dashboard

An 11-page vanilla HTML/CSS/JS teacher and admin dashboard served from the hub: dashboard, courses, students, student detail, content manager, flashcards, danger zone, settings, help, welcome (captive portal), error. Role-based access is enforced server-side on each page; students only reach the captive portal. The pages use six locale files and debounced search inputs; matching keys do not establish translation quality.

Navigation loads a complete document for each page, so page scripts have separate scopes and browser back/forward navigation restores the matching content and URL.

---

## API / Interface Overview

Routes are grouped by prefix: student- and teacher-facing routes live under `/api`, `/student`, `/teacher`; captive-portal and health routes are public. The authoritative route list is the OpenAPI spec served at `/docs` (and `/redoc`) when the server is running; a static count here would go stale.

Notable endpoint behaviours:

- **Streaming.** Media endpoints serve HTTP Range requests (206 Partial Content) so students can seek without full download. The server does not transcode; target phones decode in hardware.
- **Auth.** Opaque session tokens (`LUMINA_HUB-`, `LUMINA_REF-`, `LUMINA_PER-` prefixes) are validated against SQLite session rows with the three-tier renewal described above; passwords are hashed with bcrypt server-side. Offline login recognizes a previously stored local profile and uses that profile's own cached session; it does not verify the entered password while the hub is unreachable.
- **Flashcard retries.** `/api/flashcards/submit` accepts a stable `client_submission_id`. Repeating the same owner's normalized payload returns the original submission and its current status; reusing the ID with another owner or payload returns 409. Requests without the ID remain accepted but are not deduplicated.
- **ZIM serving.** HTML from `/zim/page` has asset paths rewritten to `/zim/asset` endpoints that read lazily from the `.zim` binary. `/zim/articles` permits up to 500 articles and `/zim/search` up to 100 results. ZIM storage is bounded by upload-time size limits (uploads refuse when under 2 GB free); a startup task re-indexes any archive missing its article rows.

The full OpenAPI spec is served at `/docs` when the server is running; the route inventory changes too often to duplicate here.

---

## Data Model

Server: a single SQLite file at `data/hub.db` in WAL mode. All access goes through `app/async_db.py` helpers, which run queries in a thread pool (`asyncio.to_thread`) so the event loop stays free; `db_conn()` is reserved for multi-statement transactions.

The authoritative schema, spanning accounts and auth tiers, resources, ZIM metadata, courses, quizzes, flashcards, and analytics tables, lives in [`Debian Server/app/database.py`](Debian%20Server/app/database.py). Do not trust a summary here over that file.

Schema changes follow the project's fresh-database policy. The flashcard retry identity columns require deliberate database recreation for existing installations; this change does not migrate or erase existing data automatically. Back up data before any authorized recreation.

Client: the Flutter app mirrors catalog and progress state in its own local SQLite (schema version 19, per-profile file, fresh-install schema with no migration chain); see `EduMesh-Android/lib/core/storage/db_helper.dart`. Existing client databases also require deliberate recreation for the new submission columns and archive/article identity. Downloads use profile-scoped resource IDs, and saved ZIM articles use both archive and article IDs.

---

## Performance Data

Design targets (cold start ≤ 4 s, cached catalog load ≤ 800 ms, 0 jank frames, single-resource query ≤ 50 ms, release APK ≤ 25 MB). The 250-concurrent-student concurrency target is a design figure validated only at small scale. A repeatable benchmark harness is not in scope for the PoC.

---

## Engineering Trade-offs

**SQLite over PostgreSQL.** WAL-mode SQLite keeps a classroom hub's database local and avoids a separate database service. Writes still serialize. A move to another database needs measured workload evidence; the current tests do not establish a maximum student count.

**Bounded ZIM search.** Archive browsing requests 50 articles; search calls request 30 or 50 results. The server caps article lists at 500 and search at 100. Bounded results avoid loading an entire archive into a phone's memory. Real large-archive behavior still needs validation on supported hardware.

**Test coverage vs. offline reliability.** Browser journeys exercise educator authentication, content management, course/quiz publishing, and submission review against real FastAPI, SQLite, and files. Android journeys use the same disposable hub for offline downloads, profile isolation, and flashcard recovery. Focused HTTP integration tests protect replay races, grading, progress, and session renewal without repeating those UI journeys. Test startup substitutes only host hotspot and WiFi capability commands; the application lifecycle, schema, authentication, and routes remain real. Restore CLI tests require Linux and substitute the systemctl boundary. These checks do not replace Debian hotspot and physical client validation.

**Provisioning paths.** Run Linux scripts with explicit Bash, for example `sudo bash ./setup_hub.sh`. Provisioning generates systemd units and scheduled backups from the resolved installation directory, including paths containing spaces, and installs `ffmpeg`, the SQLite CLI and Python ZIM bindings. The hotspot uses `10.42.0.1/24` with local wildcard DNS; a managed IPv4 redirect accepts HTTP port 80 only on that hotspot interface/address and forwards it to the port-8080 probe listener. These source changes still require validation on a Debian hub and supported client devices.

---

## Tech Stack

| Layer | Technology | Purpose |
|---|---|---|
| Mobile app | Flutter 3.x (Dart) | Android student client |
| HTTP client | Dio 5 | API calls, interceptors, retry |
| Local database | SQLite via `sqflite` | Offline cache, pending queues (schema v19) |
| Secure storage | `flutter_secure_storage` | Session tokens, credentials |
| Server | FastAPI (Python) | REST API, background tasks, static files |
| Server DB | SQLite WAL mode | Analytics, sessions, content metadata |
| Auth (server) | bcrypt + opaque session tokens (SQLite-backed) | Password hashing, role-based access |
| Auth (offline client) | Profile-scoped secure storage | Previously authenticated profile recognition |
| Thumbnails | ffmpeg + PyMuPDF | Video black-intro skip, PDF 0.3x scale |
| Video streaming | HTTP Range requests | 206 Partial Content for seek |
| Captive portal | dnsmasq + NetworkManager | DNS hijack to hub welcome page |
| Frontend | Vanilla HTML/CSS/JS | Teacher/admin dashboard (11 pages) |
| i18n (Flutter) | ARB files + `flutter gen-l10n` | 6 languages, ICU plurals, 431 keys |
| i18n (Web) | JSON lang files + `lumina.js` | 6 languages, 784 keys each |

Direct dependencies of the Flutter app are listed in `pubspec.yaml`; server dependencies in `requirements.txt`. No CDN-served assets and no external APIs appear in the offline-critical path.

---

## Setup and Deployment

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

The first-boot admin login is `admin` / `lumina2026`. This known bootstrap credential remains an exception to the chosen-password policy; change it before allowing classroom access.

On the hub, `sudo bash ./reset_admin.sh` prompts for a chosen password without echo, revokes the built-in admin's token chains, and restarts the service. It can restore a disabled account while its role remains `admin`. If interrupted or the restart fails, follow its recovery instruction before using the hub.

### Production (Debian laptop)

```bash
cd /opt/lumina/"Debian Server"
sudo bash ./setup_hub.sh             # Idempotent. Run once.
sudo systemctl start lumina-hub      # Or: sudo systemctl restart lumina-hub
sudo systemctl start lumina-hotspot  # Activates the WiFi hotspot
```

`setup_hub.sh` provisions system dependencies, a Python venv, UFW firewall rules, dnsmasq captive-portal DNS via NetworkManager, systemd services, lid-close sleep disable, nightly reboot, and a 65,535 file-descriptor limit. It needs internet for the initial `apt`/`pip` pass and is idempotent for offline re-runs when package caches are warm; `ffmpeg` and the Python ZIM bindings must be present for thumbnails and ZIM processing.

### HTTPS

The hub runs HTTPS on port 8000. A second plaintext listener on port 8080 answers the operating system's captive-portal probes and serves `GET /tls/hub-ca.crt`; other paths redirect to HTTPS. `hotspot_http.py` redirects port 80 to 8080 only on the hotspot interface/address. See [ADR-008](docs/adr/ADR-008-hub-tls.md).

`setup_hub.sh` generates the certificate before starting the service:

```bash
cd "Debian Server"
venv/bin/python scripts/make_hub_cert.py      # Idempotent; --force rotates the CA
```

It writes `data/tls/hub-ca.{key,crt}` (a local CA) and `data/tls/hub.{key,crt}` (the leaf, with SANs for `lumina.hub`, `localhost`, `127.0.0.1`, `10.42.0.1`, and the LAN IP). Private keys are mode 600 and everything under `data/` is git-ignored. Setup then installs the CA into the hub's own trust store (`/usr/local/share/ca-certificates` plus `update-ca-certificates`), so a browser on the hub machine reaches the dashboard with no warning.

A teacher opening the dashboard from a *different* device must import `Debian Server/data/tls/hub-ca.crt` from a trusted channel into that device's trust store before using the dashboard. The Android app fetches that certificate from port 8080 on first contact, stores it in secure storage, and validates the chain and hostname against it. Ordinary certificate renewal preserves this CA. Explicit CA rotation requires clients to establish trust again; the app rejects a replacement CA while its old pin remains stored.

Development on a non-Debian machine needs the same generator run once: without a certificate `main.py` serves plaintext, and the app will not talk to a hub it cannot authenticate.

**What this does not buy you.** A self-signed certificate stops passive sniffing on the hotspot, which is the realistic threat in a classroom. It does not stop an active man-in-the-middle: anyone who can join the WiFi and intercept the first handshake is not stopped by a CA the hub generated for itself. Pin the CA out of band if that threat applies to you.

### APK deployment

Copy `android/key.properties.example` to the ignored `android/key.properties` and supply your production keystore path and signing credentials. Release builds fail if these are missing; CI builds a debug APK without production secrets.

```bash
cd "EduMesh-Android"
flutter build apk --release --target-platform android-arm,android-arm64
scp build/app/outputs/flutter-apk/app-release.apk user@server:Project-Lumina/uploads/EduMesh.apk
sudo systemctl restart lumina-hub.service
```

### Quality gates

The normal suites cover unit, widget, API, and restore integration behavior. Browser tests live in `Debian Server/e2e/`, separately from `tests/`, so the normal server command does not require Chromium. `tests/live_hub.py` shares disposable server startup with browser tests and `scripts/run_android_e2e.py`; each browser journey gets a new database and browser context. Server fixtures isolate runtime files before importing the application.

```bash
cd "EduMesh-Android"
dart analyze lib/                    # Must be 0 errors, 0 warnings
flutter test
flutter gen-l10n                     # Regenerate localizations after ARB changes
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

The runner requires server dependencies, Flutter, and adb on PATH; `--flutter` and `--adb` accept executable paths. It verifies Android has a network, connecting the emulator's open `AndroidWifi` access point if needed. It creates synthetic students and a one-page PDF through real APIs, forwards the hub's loopback port with adb, and removes forwarding and temporary data on exit. `--plain-name "<journey name>"` runs a single Android journey independently. Both E2E suites have dedicated CI jobs; Android runs on one API-35 emulator without a device/browser matrix or automatic retries. Logs and test artifacts belong in the operating-system temporary directory.

The four browser journeys cover login/history/logout and default-admin recovery, resource upload/edit/delete, course authoring with quizzes, related links and repeated publication, and flashcard approval. Account creation, resets, and default-admin enablement require a supplied password; blank requests cannot silently lock an account. The two Android journeys cover downloaded lessons across profile switches and hub outages, and flashcard submission persistence/replay. They remount the app's widgets and do not verify the full `main()` cold start. A separate native SQLite integration check covers archive-scoped ZIM identity, removal, and cached service mappings. API permutations, token renewal, and concurrent replay remain integration tests.

The updated non-English recovery and connection instructions are machine drafts awaiting native-speaker review.

### Validation status

Local validation on Windows, 11 October 2026; times are approximate for this machine and exclude dependency installation and Android APK compilation.

| Suite | Result | Runtime |
|---|---|---|
| Server API and integration | 96 passed; 13 Linux-only restore tests skipped | 37 s |
| Flutter unit/widget | 110 passed | 3 s execution; 49 s process |
| Browser E2E | 4 passed in both orders; fresh data and context per journey | 22–24 s |
| Flutter analysis | 0 errors, 0 warnings; 17 existing informational lints | 79 s |
| Android E2E and native SQLite | 2 journeys and 1 SQLite check passed on a disposable API-35 emulator | 64 s |

On 3 October, the installed Windows Dart CLI failed during performance-witness cleanup. The source passed `flutter analyze --no-pub --no-fatal-infos lib/` again on 11 October; this allows existing informational lints while errors and warnings remain fatal. A [Dart SDK report](https://github.com/dart-lang/sdk/issues/63343) describes a matching failure. The normal CI command remains `dart analyze lib/`.

Dedicated CI jobs are configured but have not been run remotely for these changes. Full Android `main()` cold startup, Linux restore tests, physical hotspot/captive-portal behavior, and real ZIM archive handling remain validation gaps. The source changes have not been deployed.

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
