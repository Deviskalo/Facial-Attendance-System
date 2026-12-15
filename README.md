# School Attendance System

A local-first school attendance system with a live face-recognition kiosk and a password-protected administration panel. It uses FastAPI, SQLite, OpenCV, InsightFace, and server-rendered HTML/JavaScript. The admin app manages students, teachers, staff, employees, classes, and attendance.

The application processes camera frames and stores attendance and enrollment data on the machine running the server. It does not require a cloud service for normal operation. Initial setup does need internet access to install Python packages and obtain the face-recognition model.

> **Biometric data notice:** Enrolled face images and embeddings are sensitive personal data. Use this system only with appropriate consent and authorization, restrict access to the host and local network, and establish retention and backup policies suitable for your organization.

## Features

- Public home, About, Privacy, Terms, and desktop-app information pages.
- Live kiosk with camera and attendance-service status, recognition feedback, and check-in/check-out handling.
- Admin setup and password-protected dashboard with live activity, student attendance metrics, and class summaries.
- Dedicated role directories at `/students`, `/teachers`, `/staffs`, and `/employees`, with role-specific enrollment links at `/students/add`, `/teachers/add`, `/staffs/add`, and `/employees/add`.
- Guided enrollment for students, teachers, staff, and employees, with five-pose capture, image-quality checks, and duplicate-face detection.
- Student grade/class membership, with standard 1st Grade through 12th Grade classes, plus class sponsorship by teachers, staff, or employees.
- Class-level CSV import for adding student records to a class or assigning existing records to it; imports do not include face images.
- Viewable and editable individual profiles, attendance history, active status, and face-data consent.
- Attendance log filtering and CSV/Excel export.
- Manual attendance corrections with required reasons and a correction audit history.
- Matching threshold calibration with a live preview.
- Downloadable and scheduled local ZIP backups, plus validated restore with a pre-restore safety backup.
- Windows and Unix-like setup/launcher scripts that create and use a project-local `.venv`.

## Requirements

- Python 3.10 or newer.
- A camera connected to the kiosk device, with camera permission granted to the browser.
- Windows, Linux, or macOS with the required Python packages available for that platform.
- Internet access for first-time dependency/model setup. After dependencies and the InsightFace model are installed, face processing runs locally using the CPU execution provider.

The setup scripts can offer to install Python when it is missing (using Winget on Windows or supported system package managers on Linux/macOS). Review any installer prompts before accepting them.

If a project `.venv` already exists, setup checks whether it can run Python 3.10 or newer. For a usable environment, the default is to keep and update it; choose recreate only when you intentionally want a clean environment. If the environment is broken or too old, setup asks before removing it. Recreating `.venv` does not remove the application's `data/` directory. Symbolic links/junctions are handled cautiously to avoid deleting an external target.

## Quick start

Run commands from the project directory.

### Windows

```powershell
.\setup.bat
.\run.bat
```

For the experimental Windows desktop window, use:

```powershell
.\desktop.bat
```

The desktop launcher installs the optional dependency listed in `requirements-desktop.txt` when needed, starts the same application on a loopback-only ephemeral port, and opens the kiosk in a native window. Its launcher limits BLAS/OpenMP worker threads to reduce resource pressure during face-model startup. Close the window to stop its local server. This is an initial wrapper, not a signed installer; camera permission behavior depends on the installed WebView2 runtime and must be verified on the target machine. Use `run.bat` to retain the existing browser/LAN mode.

### Build the Windows installer

The installer is built locally and does not include InsightFace model weights or application data. The Windows executable, installer, and shortcuts use the project's app icon. On a Windows x64 build machine with Python 3.10 or newer, run:

```powershell
.\setup.bat
.\packaging\build_windows.bat
```

The build script installs the optional desktop and PyInstaller requirements into `.venv` and creates the application directory under `release\windows`. Install Inno Setup 6 and ensure `ISCC.exe` is on `PATH` to also create the installer under `release\installer`. Without Inno Setup, the application directory is still produced and can be compiled later using `packaging\FaceAttendanceKiosk.iss`.

The packaged desktop app needs internet access on first launch to download the InsightFace `buffalo_l` model. The download is stored per-user at `%LOCALAPPDATA%\FaceAttendanceKiosk\insightface` and reused on later launches; it is not installed into the application directory. The WebView2 Runtime must also be available on the target computer. The model is third-party software with its own terms; review InsightFace's model license and permitted-use conditions before use or redistribution. The installer produced by the build script is unsigned by default; follow the signing steps below before distribution.

### Signing and publishing a Windows release

Use a trusted organization code-signing certificate and keep its private key and any password out of source control and release assets. On a Windows build machine:

1. Set the release version in `#define AppVersion` in `packaging/FaceAttendanceKiosk.iss`, commit the version change, and build using the commands above.
2. Sign `release/windows/FaceAttendanceKiosk/FaceAttendanceKiosk.exe` with Microsoft SignTool and the organization's certificate. Use SHA-256 (`/fd SHA256`) and a trusted RFC 3161 timestamp (`/tr <timestamp-url> /td SHA256`).
3. Recompile the installer with `ISCC.exe packaging/FaceAttendanceKiosk.iss` so it contains the signed app executable.
4. Sign the generated `release/installer/FaceAttendanceKiosk-Setup-<version>-x64.exe` using the same digest and timestamp settings. Verify both signatures with `signtool verify /pa /v <file>` and confirm the publisher shown by Windows is correct.
5. Test the signed installer on a clean supported Windows machine, including install, first launch/model download, camera operation, upgrade, and uninstall. Do not publish an artifact that has not passed these checks.
6. Push the release commit and create a matching version tag, for example `git tag -a v1.2.0 -m "Release v1.2.0"` followed by `git push origin v1.2.0`. On GitHub, choose **Releases → Draft a new release**, select that tag, add release notes, upload the signed installer, and publish. Attach the exact `FaceAttendanceKiosk-Setup-<version>-x64.exe` artifact; do not upload certificates or private keys.

The public `/download` page checks GitHub's public latest-release API and provides a direct link to a `.exe` release asset whose filename contains `Setup`. It shows the releases list if there is no published latest release, if that release has no matching installer, or if GitHub cannot be reached. Publish only the signed installer after verifying it; the page selects by asset filename and does not independently validate the Authenticode signature.

### Linux or macOS

```bash
chmod +x setup.sh run.sh
./setup.sh
./run.sh
```

The launcher starts Uvicorn on port `8000`, bound to `0.0.0.0`, and prints kiosk/admin URLs for the local network. Open the printed URL from a device on the same network:

- Kiosk: `http://<host-ip>:8000/kiosk`
- Admin: `http://<host-ip>:8000/admin`

Browsers only allow camera access from secure contexts. The plain-HTTP LAN kiosk URL will not have camera access in a browser on another device. For a browser on the same computer as the server, open `http://localhost:8000/kiosk`; for another device, put the app behind HTTPS with a certificate trusted by that device. The desktop app uses loopback and does not require the LAN HTTP URL.

On first visit, the admin page redirects to setup. Create the administrator password there, then use it to sign in. The current password minimum is six characters; choose a long, unique password instead.

To stop the server, press `Ctrl+C` in the terminal where it is running.

## Using the system

Open `/` for the public home page. It links to the admin dashboard, kiosk, and the About, Privacy, Terms, and desktop-app information pages. After signing in at `/admin`, the sidebar provides access to each role directory, classes, attendance logs, and settings.

The mobile API provides public `GET /api/v1/mobile/health` and `GET /api/v1/mobile/app` endpoints, plus authenticated endpoints: `POST /api/v1/mobile/auth/login`, `GET /api/v1/mobile/me`, `PATCH /api/v1/mobile/me` (display name), `POST /api/v1/mobile/me/password` (password change; revokes old tokens and returns a new one), `POST /api/v1/mobile/auth/logout`, `GET /api/v1/mobile/classes`, `GET /api/v1/mobile/dashboard`, `GET /api/v1/mobile/people`, `GET /api/v1/mobile/attendance`, `POST /api/v1/mobile/attendance`, `POST /api/v1/mobile/kiosk/check-in`, and the admin-only `POST /api/v1/mobile/people` and `PATCH /api/v1/mobile/people/{emp_id}`. Dashboard metrics and class summaries are for the selected school day. People and attendance results are paginated (`limit` 1–100, `offset` 0–100000); filters include role, search, class, date range, person, event type, and status as applicable. API records omit face images, embeddings, consent details, and recognition confidence. The health response includes the API version and whether the face-recognition engine is already loaded; checking it does not initialize the model. The app release endpoint returns the newest Android APK link from `MOBILE_APK_URL` or `mobile/latest-build.json`, and the public `/download` page shows it.

An administrator can create individual admin, operator, and reviewer accounts at `/admin/mobile-users`. Passwords must be at least 12 characters. Login returns an opaque bearer token that expires after eight hours; only its hash is stored, and disabling an account or changing its password revokes its active tokens. Reviewer accounts can read data only; operator accounts can also mark attendance and use the phone kiosk; admin accounts can also add and edit people.

The initial read-only Expo companion app is in [`mobile/`](./mobile/). It provides sign-in, a dashboard, people directory, and attendance history. Follow its [setup instructions](./mobile/README.md). Class-period attendance, enrollment, recognition, and mobile write operations are not implemented.

Protect mobile sign-in and all future sensitive API traffic with HTTPS. When no school TLS certificate is configured, the `run.bat` and `run.sh` launchers try to start an automatic Cloudflare quick tunnel to `http://127.0.0.1:8000` if `cloudflared` is installed on the host. The host then advertises `_faceattendance._tcp.local` with that public HTTPS address, and the app finds it on the same Wi-Fi. The quick tunnel exposes only `/api/v1/mobile/*`; the admin, kiosk, and download pages stay on the local network. The tunnel address changes when the host or tunnel restarts; the app finds the new address again. Quick tunnels need internet on the host and are intended for testing, not a permanent production address. Set `MOBILE_TUNNEL=off` to disable the tunnel. For a stable school-managed HTTPS address, configure TLS and CA as described in [`mobile/README.md`](./mobile/README.md), then set `MOBILE_TLS_CERT_FILE`, `MOBILE_TLS_KEY_FILE`, and `MOBILE_DISCOVERY_HOSTNAME` before starting the launcher. The server then listens on HTTPS port `8443` by default and advertises `_faceattendance._tcp.local`; set `MOBILE_HTTPS_PORT` to change the port. The certificate must identify the advertised `<MOBILE_DISCOVERY_HOSTNAME>.local` name, be trusted by the phone, and that name must resolve on the target device. Never commit the private key. Without TLS or a tunnel, the browser kiosk/admin server keeps its existing HTTP port `8000`, and mobile discovery is disabled. The mobile API rejects plain HTTP from network clients by default; `http://localhost` is allowed for local development. Set `MOBILE_API_ALLOW_HTTP=1` only when every client is restricted to an encrypted, managed VPN and the host firewall blocks other access. This setting does not itself verify that a VPN is in use. Do not expose port `8000` directly to the internet.

1. **Set up administration:** Open `/admin`, create the initial administrator password, and sign in.
2. **Add and pair a kiosk:** Open **Kiosks**, enter a name and location, and select **Add kiosk**. Select **New pairing link** and open that link once on the kiosk device, then allow camera access when the browser asks. The device keeps the token in its browser storage and reconnects without an admin sign-in. The token is shown only once, so keep the link private. Select **Unpair** to stop a device. Pairing is the only way to add a kiosk; the kiosk page has no self-registration.
3. **Add classes and sponsors:** Open **Classes** to review the seeded 1st–12th Grade classes, create other classes if needed, and assign teachers, staff, or employees as class sponsors.
4. **Enroll students:** Open `/students/add`, enter the student details, select one or more classes, and follow the guided five-pose camera capture. Student records appear in `/students`.
5. **Enroll teachers and staff:** Use `/teachers/add` or `/staffs/add`. Their directories are available at `/teachers` and `/staffs`; employees can be managed at `/employees`. Teachers and staff can be assigned as sponsors from the class management pages.
6. **Import a class roster (optional):** Open a class, use **Bulk import students (CSV)**, and upload a UTF-8 CSV with `name` and optional `department`, `employee_id`, `role`, and `consent_given` columns. This imports student records into that class or assigns matching existing IDs; it does not enroll face images.
7. **Record attendance:** Keep the paired kiosk open for enrolled users to check in/out. Configure attendance timing, cooldown, checkout gap, and recognition threshold in **Settings**.
8. **Review records:** Use **Logs** to filter attendance, export CSV/XLSX, make justified manual corrections, and review/export the correction history. Open a person’s profile from their role directory to review recent attendance and edit their details.
9. **Protect local data:** Download a backup or configure automatic backup interval, retention, and directory in **Settings**. In the desktop app, the download button opens a Save As dialog for the backup ZIP. To restore, select a backup ZIP there and confirm. Restore replaces the current records and face assets; the application creates a safety backup first.

## Data and privacy

In browser/LAN mode, the application's local data is stored under the project `data/` directory. Desktop mode stores it in the current user's application-data directory (on Windows, `%LOCALAPPDATA%\FaceAttendanceKiosk`).

| Path relative to the data directory | Contents |
| --- | --- |
| `attendance.db` | Enrolled students, teachers, staff, employees, classes, attendance logs, audit history, and settings (SQLite) |
| `faces/` | Enrolled face images |
| `embeddings.npy`, `embedding_ids.json` | Cached face-match vectors and their employee IDs |
| `session_secret.txt` | Local session-signing secret |
| `backups/` | Automatic and manually created backup archives by default |

When desktop mode starts and a legacy project database exists but the per-user database does not, it copies missing legacy files into the per-user directory and copies the database last using SQLite's online backup API. Existing per-user databases are left untouched and are not mixed with project-local face files. The source project data is left in place. If both browser/LAN mode and desktop mode are used, they use separate data directories after desktop migration; do not expect changes made in one mode to appear in the other. Close the browser/LAN server before using desktop mode during migration.

In browser/LAN mode, project data files are excluded from version control by `.gitignore`. Desktop-mode data is stored outside the repository. Do not add real student or employee data, face images, embeddings, database files, session secrets, or backup archives to commits or public issue reports.

Backups contain the attendance database and biometric face assets. Store copies securely, limit access, and periodically verify that backups can be restored. Restore accepts ZIP archives produced for this application and validates their contents before replacement.

## Network and security considerations

- The server listens on every network interface (`0.0.0.0`) so trusted LAN devices can connect. The app uses HTTP by default and is intended for a trusted, access-controlled local network.
- Do not expose port `8000` directly to the public internet. For remote access, use a properly secured VPN or a separately configured HTTPS reverse proxy and firewall.
- Protect the host account, administrator password, database, enrollment images, embeddings, exports, and backups.
- A pairing link contains a secret token. Anyone who opens it on a kiosk device can send camera frames as that kiosk. Keep the link private, pair only trusted devices, and select **Unpair** if a device is lost or replaced.
- Anyone with physical access to the kiosk browser may be able to interact with its camera. Configure the kiosk device and browser accordingly.
- Follow applicable privacy, biometric-data, employment, and record-retention requirements before deploying.
- For school deployments, follow applicable student-privacy and guardian-consent requirements in addition to biometric-data and record-retention rules.

## Project layout

```text
backend/                 FastAPI routes, SQLite operations, face engine, backups
frontend/templates/      Jinja2 kiosk and admin pages
frontend/static/         CSS and browser JavaScript
data/                    Local database, face assets, cache, and backups (not committed)
models/                  Locally downloaded face-recognition model (not committed)
requirements.txt         Python dependencies
requirements-desktop.txt Optional PyWebView desktop dependency set
setup.bat / setup.sh     Environment and dependency setup
run.bat / run.sh         Application launchers
desktop.bat              Experimental Windows desktop launcher
```

## Development and verification

Create the environment with the setup script, then run focused checks from the project root.

```powershell
.\.venv\Scripts\python.exe -m compileall -q backend
node --check frontend\static\js\SettingsForm.js
```

`node --check` is optional and requires Node.js; there is no Node-based frontend build. The project currently has no configured automated test suite, so changes should also be exercised through the affected admin or kiosk workflow. Avoid testing destructive operations against real attendance data.

See [CHANGELOG.md](./CHANGELOG.md) for documented project milestones, [CONTRIBUTING.md](./CONTRIBUTING.md) for contribution expectations, and [ROADMAP.md](./ROADMAP.md) for suggested future work.

## License

No license file is currently included. Contact the project maintainers before redistributing this project or incorporating it into another product.
