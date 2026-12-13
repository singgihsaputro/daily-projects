---
name: deep-link-verification-doctor
description: Finds why Android App Links or iOS Universal Links open the browser instead of the app, from the files you can collect - assetlinks.json and apple-app-site-association saved with curl, Apple's CDN copy, AndroidManifest.xml, signingReport or keytool fingerprints, adb shell pm get-app-links output and the iOS entitlements - and says per URL whether Android and iOS will open the app. Catches the Play App Signing key missing from assetlinks.json, SHA-1 instead of SHA-256, wrong package or team ID, redirects, HTML returned by a single-page-app rewrite, wrong Content-Type, missing autoVerify, BROWSABLE or DEFAULT, custom schemes mixed into web filters, wildcard hosts, malformed Associated Domains entries, components or paths that exclude the URL, Apple's CDN serving a stale file, and device verification states like legacy_failure or 1024. Use when deep links, App Links or Universal Links stop opening the app, after moving the website or enabling Play App Signing, or before release.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Deep Link Verification Doctor

`scripts/deeplink_doctor.py` reads the files that decide whether a link opens the app, checks them against
each other, and prints what each URL will do on Android and iOS. Python 3.8+, standard library only, no
network calls: you fetch the hosted files with curl and pass them in.

## What to collect

Collect what applies to the platform that fails. Each item is optional, and the more you give, the more it can cross-check.

| File | How to get it |
|---|---|
| assetlinks.json as served | `curl -sS -i https://HOST/.well-known/assetlinks.json > HOST.assetlinks.txt` |
| apple-app-site-association as served | `curl -sS -i https://HOST/.well-known/apple-app-site-association > HOST.aasa.txt` |
| Apple's CDN copy (what installed apps read) | `curl -sS -i https://app-site-association.cdn-apple.com/a/v1/HOST > HOST.cdn.txt` |
| AndroidManifest.xml | the merged one: `app/build/intermediates/merged_manifest*/**/AndroidManifest.xml` after a build, so placeholders are resolved |
| Signing fingerprints | `./gradlew signingReport`, `keytool -list -v -keystore upload.jks`, or `apksigner verify --print-certs app.apk`; the Play App Signing key's SHA-256 is in Play Console > Test and release > App integrity |
| Device verdict | `adb shell pm get-app-links PACKAGE` (Android 12+) |
| iOS entitlements | the `.entitlements` file, or `codesign -d --entitlements - YourApp.app` for a built app |

Name hosted files `HOST.assetlinks.txt`, `HOST.aasa.txt` and `HOST.cdn.txt`, or pass them as `HOST=file`
and `apple-cdn:HOST=file`. Never ask for keystore passwords or signing keys: fingerprints are enough.

## Steps

1. Run it with everything you collected, plus the links that fail:
   ```bash
   python3 scripts/deeplink_doctor.py AndroidManifest.xml shop.example.com.assetlinks.txt signing.txt \
       app_links.txt --url https://shop.example.com/produk/123
   python3 scripts/deeplink_doctor.py App.entitlements shop.example.com.aasa.txt shop.example.com.cdn.txt \
       --url "https://shop.example.com/promo/natal?kode=A1"
   ```
   Add `--fingerprint "Play app signing=AB:CD:..."` for keys not in a file, `--package`, `--team-id` and
   `--bundle-id` when the files do not show them, `--json` for machine output. Exit codes: `0` nothing to fix,
   `1` problems found, `2` input not recognised.
2. Read the **Verdict** and the **What each URL opens** table: it says app, browser or Safari per URL and why.
3. Fix the findings, errors first. Each one names the file and the exact change: the fingerprint to add, the
   server rule to change, the manifest line or the entitlement to correct.
4. Verify on a device:
   - Android: `adb shell pm verify-app-links --re-verify PACKAGE`, wait a minute, then
     `adb shell pm get-app-links PACKAGE` should show `verified`; open a link with
     `adb shell am start -a android.intent.action.VIEW -c android.intent.category.BROWSABLE -d "URL"`.
   - iOS: delete and reinstall the app, then tap the link in Notes or Messages (not the Safari address bar).
     If the CDN copy is stale, test with `applinks:HOST?mode=developer` meanwhile.
5. Fetch the files again and re-run until the verdict is clean.

## What to output

The verdict, the URL table, and the fixes as concrete edits (assetlinks.json content, manifest XML, server
config, entitlement entries) for the findings that apply, errors first. Say which checks were not possible
because a file was not given (the report lists them as "not checked").

## Limits

- It checks the files you give it; it does not fetch anything. Fetch from outside your office network or VPN
  if your site restricts access, because Google's and Apple's verifiers fetch from the public internet.
- It cannot see TLS certificate problems or firewall rules that block Google or Apple; the curl output shows
  what your machine got.
- Android behaviour is described for Android 12+, with notes where Android 11 and lower differ.
- Universal Links do not open from the Safari address bar, from a page on the same domain, or from many
  in-app browsers, by design; the reference explains these cases.
- It does not check deferred deep links or third-party link services (Branch, Adjust, AppsFlyer, the old
  Firebase Dynamic Links).

`references/deep-links.md` has the file templates, the device states, server configuration snippets and the
iOS behaviours that look like bugs.
