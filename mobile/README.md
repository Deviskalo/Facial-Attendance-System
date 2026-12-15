# Face Attendance mobile app

The Expo app is a read-only Android/iOS companion for the existing attendance host. The server remains the source of truth; the app does not enroll faces, recognize faces, edit people, or change attendance.

## Requirements

- Node.js and npm.
- The project dependencies installed with `npm install` from this directory.
- An Expo-compatible Android device/emulator or iOS device/simulator.
- An HTTPS address for the attendance host. The host can make one automatically with a Cloudflare quick tunnel (needs `cloudflared` and internet on the host), or use a school-managed certificate. The mobile app rejects plain-HTTP server URLs.

## Run locally

From `mobile/`:

```powershell
npm start
```

Press `a` in the Expo terminal to open an Android emulator, or scan the QR code with a compatible Expo development app. Install a development or production build: native Bonjour discovery is unavailable in Expo Go. On the login screen, the app searches the current Wi-Fi network and fills in a discovered HTTPS attendance host after checking its health endpoint. Local-network permission must be allowed. You can still enter a trusted HTTPS address manually. The server must have a mobile account created by an administrator.

## Kiosk mode

The first tab, **Kiosk**, turns the phone into a second attendance kiosk. It uses the front camera and marks check-in and check-out, the same way the desktop kiosk does. This helps when many people wait at the main kiosk.

How to use it:

1. Sign in with a mobile account that has the operator or admin role. Reviewer accounts cannot mark attendance.
2. Tap **Scan my face** and hold the phone so one face fills the frame.
3. Read the result: the name, then Check-in with On time or Late, Check-out, or a message such as Already marked, Unknown, or More than one face.
4. Tap **Next person** for the next student.

The phone sends one JPEG photo to `POST /api/v1/mobile/kiosk/check-in` on the host. The host runs the face engine, so the phone does no recognition. The logic is the same as the desktop kiosk: the detection cooldown stops a second mark, and a check-in becomes a check-out after the checkout gap. Events also appear in the live activity feed of the admin panel.

## Build a preview APK with EAS

The cloud build makes an installable APK from the `preview` profile in `eas.json`. You need an Expo account, a login with `npx eas-cli login`, and the project ID in `app.json`.

From `mobile/`:

```powershell
npx eas-cli build -p android --profile preview
```

Add `--non-interactive` for a scripted run, or `--no-wait` to start the build and return at once. The first build asks EAS to create an Android keystore. Let EAS keep the keystore and never commit it.

To find the download link:

1. Open the build page that the command prints, or open https://expo.dev and select the project and the build.
2. Copy the APK link from the **Artifacts** section, or run `npx eas-cli build:list` and use the link in the output.

The link points to a signed APK. It is a test build, not a Play Store release, and the link expires after a time.

To install on an Android phone:

1. Open the APK link in the phone's browser and download the file.
2. If Android blocks the install, open **Settings > Apps > Special access > Install unknown apps**, then allow the app you downloaded with, such as Chrome or Files.
3. Open the downloaded APK and confirm the install. If a Play Protect warning appears, choose to install anyway.

No school CA is inside this APK unless you build with `MOBILE_TRUSTED_CA_FILE` set. The automatic Cloudflare tunnel needs no school CA, because its certificate is trusted by the phone. For the `.local` HTTPS setup, discovery fails the certificate check unless the phone trusts the school CA; in that case, type the full HTTPS host address by hand, for example `https://attendance-host.local:8443`.

## Automatic HTTPS with a Cloudflare quick tunnel

When the host has no school TLS certificate, `run.bat`, `run.sh`, and the desktop app start a Cloudflare quick tunnel at startup. The host needs `cloudflared` installed once and an internet connection. Install it on Windows with `winget install --id Cloudflare.cloudflared` and keep it on `PATH`.

1. Start the host as usual (`run.bat`, `run.sh`, or `desktop.bat`). The host prints `Mobile tunnel https://<random-name>.trycloudflare.com`.
2. The host advertises this HTTPS address as `_faceattendance._tcp.local` on the local Wi-Fi.
3. Open the app on a phone on the same Wi-Fi and allow local-network access. The login screen finds the host and fills the address. Sign in with a mobile account.
4. If the tunnel address changes after a host restart, launch the app while signed in and it finds the host again. On the login screen, it also finds the new address.

A quick tunnel gets a new random address each time it starts. It is for testing and small deployments; use a named Cloudflare tunnel or a school certificate for a permanent address. The tunnel exposes only `/api/v1/mobile/*`, not the admin panel, kiosk page, or download page. Set `MOBILE_TUNNEL=off` before starting the host to disable the automatic tunnel.

If discovery does not work on a Wi-Fi network that blocks mDNS, type the printed `https://<random-name>.trycloudflare.com` address in the app by hand. It is valid only while that host and tunnel are running.

## Secure local Wi-Fi discovery with a school certificate

With TLS configured, the host advertises `_faceattendance._tcp.local` with its local HTTPS address. Use a school-managed CA to issue a server certificate whose DNS Subject Alternative Name is the host's discovery name, such as `attendance-host.local`. The devices must trust that CA. The host name must also resolve through mDNS on the target network; test this on the oldest supported Android and iOS devices before deployment.

Configure the server environment before running the root `run.bat` or `run.sh` launcher:

```powershell
$env:MOBILE_TLS_CERT_FILE = "C:\school-certs\attendance-host.crt"
$env:MOBILE_TLS_KEY_FILE = "C:\school-certs\attendance-host.key"
$env:MOBILE_DISCOVERY_HOSTNAME = "attendance-host"
$env:MOBILE_HTTPS_PORT = "8443"
.\run.bat
```

`MOBILE_DISCOVERY_HOSTNAME` is the certificate hostname without `.local`; the service advertises `attendance-host.local`. Keep the private key outside source control and restrict its file permissions. The host listens for HTTPS on the configured port (8443 by default), and advertises its service only after the HTTPS server starts. Without both certificate and key settings, the existing HTTP kiosk/admin server remains on port 8000. With a school certificate configured, the automatic Cloudflare tunnel is not started.

For Android, package the CA certificate into a native build by setting `MOBILE_TRUSTED_CA_FILE` to the CA's public PEM certificate file while generating the app's native project/build. The Expo config plugin adds it as an additional trust anchor for `.local` hosts; system CA trust remains enabled and cleartext traffic remains disabled. For iOS, install and trust the school's CA on each device, or distribute it with the school's managed device profile. Rebuild and reinstall the native app after changing its trust configuration. Never package the server private key in the mobile app.

The mDNS record only helps locate a server; it does not authenticate it. The app accepts only HTTPS, validates platform certificate trust and the health API response, and never sends the username or password during discovery. The login screen shows the found address before sign-in, so check that it is your host. If local-network discovery fails, use the manual HTTPS field; do not switch to HTTP.

For Android builds, use the standard Expo/EAS workflow after configuring the app's Android application ID and signing credentials for your organization. Never commit signing keys or credentials.

## Security behavior

- Login uses an individual mobile account with the admin, operator, or reviewer role. Only operator and admin accounts can use kiosk check-in.
- The API base address must be HTTPS; the app will not allow an HTTP override.
- Local discovery is automatic on native builds and uses mDNS. It accepts a `.local` HTTPS host or a `*.trycloudflare.com` tunnel address, and selects it only after HTTPS certificate validation and the health check succeed.
- The bearer token is stored with `expo-secure-store` and removed when the server reports an expired or revoked session.
- The kiosk tab sends photos to the host for recognition and keeps no face image on the phone.
- People and attendance lists are read-only and paginated. Face images, face embeddings, consent values, and recognition confidence are not displayed.
- Logging out clears the local token immediately and then asks the host to revoke it. If the host is unreachable, the token expires automatically after eight hours.

## Current screens

- **Kiosk:** camera check-in and check-out for one face at a time, with a clock and a result timer. Camera side and photo quality come from Settings.
- **Overview:** student attendance metrics and class summaries for today or yesterday, with pull-to-refresh.
- **People:** searchable directory with role and class filters.
- **Attendance:** newest-first attendance activity with event, status and role filters.
- **More:** account summary, sign out, and links to Profile and Settings.
- **Profile:** edit your display name and change your password. A password change signs out other devices and keeps this phone signed in.
- **Settings:** camera side (front or back), photo quality (small, balanced, high), result auto-clear timer, connection test, and a reset button. These device settings stay on the phone in secure storage.

The host serves the latest APK link at `GET /api/v1/mobile/app`, from `MOBILE_APK_URL` or `mobile/latest-build.json`. The public `/download` page shows the link as an Android download button.

The mobile API's filtering, access-control, and response contract are documented in the root [README](../README.md).
