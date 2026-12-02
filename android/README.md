# StmtForge for Android (Trusted Web Activity)

The Android app is the StmtForge PWA in a Trusted Web Activity: full-screen
Chrome rendering of `https://YOUR-DOMAIN/app`, with no browser UI. The APK is
about 1 MB, every web deploy updates the app instantly, and there is no
second codebase.

## One-time setup

1. Deploy the backend (`deploy/deploy.sh`) so `https://YOUR-DOMAIN/manifest.webmanifest` is live.
2. Replace `stmtforge.example.com` in `twa-manifest.json` with your domain.
3. Create the signing key (keep it forever; Play requires the same key for updates):
   ```bash
   keytool -genkeypair -v -keystore android.keystore -alias stmtforge \
     -keyalg RSA -keysize 2048 -validity 10000
   keytool -list -v -keystore android.keystore -alias stmtforge | grep SHA256
   ```
4. Put that SHA-256 fingerprint in `deploy/.env` as `ANDROID_CERT_SHA256` (comma-separate
   several, e.g. your upload key and the Play App Signing key from Play Console →
   Setup → App integrity), then `docker compose up -d`. Check
   `https://YOUR-DOMAIN/.well-known/assetlinks.json`. Without this, the app shows a
   browser address bar.
5. GitHub repo secrets for CI: `ANDROID_KEYSTORE_BASE64` (`base64 -w0 android.keystore`),
   `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_PASSWORD`, and variable `STMTFORGE_DOMAIN`.

## Build

* CI: run the **Android (TWA)** workflow, which builds a signed `.apk` (sideload/testing)
  and `.aab` (Play Store upload) as artifacts.
* Locally: `npm i -g @bubblewrap/cli && bubblewrap build` in this folder.

## Publish

Upload the `.aab` in Play Console (category Finance). The Data safety form follows
`/privacy`: data encrypted in transit and at rest, users can request deletion
(in-app: Account → Delete account), no data shared with third parties.
