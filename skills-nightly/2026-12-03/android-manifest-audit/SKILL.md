---
name: android-manifest-audit
description: Audits an Android app's AndroidManifest.xml (merged or source) for security holes, Android 12-15 crashes and Google Play policy rejections, then fixes them. Finds components missing android:exported (build/install failure on API 31+), exported activities, services and ContentProviders any app can call, debuggable/testOnly builds, Auto Backup copying tokens, cleartext traffic and user-trusted CAs in the network security config, foreground-service types without their Android 14 permissions, missing POST_NOTIFICATIONS for push, unverified App Links and custom schemes, an old targetSdk, and permissions that need a Play declaration (SMS, background location, QUERY_ALL_PACKAGES, photos, full-screen intents, exact alarms). Use before a release, after a Play rejection or policy email, or when the user asks for an Android security review.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Android Manifest Audit

Most Android release blockers live in one file. A missing `android:exported` stops
the build for API 31+, a foreground-service type without its permission crashes on
Android 14, `READ_SMS` gets the app rejected from Play, an exported provider leaks
data to every app on the phone. This skill checks the manifest for all of them and
fixes what it finds.

## What you need

- **The merged manifest** (best: it includes what libraries add): build the app, then
  `app/build/intermediates/merged_manifests/<variant>/` (the exact sub-folder varies
  by AGP version: `find app/build -name AndroidManifest.xml -path "*merged_manifests*"`),
  or Android Studio → open `AndroidManifest.xml` → **Merged Manifest** tab.
- Or the source manifest `app/src/main/AndroidManifest.xml` with `--gradle
  app/build.gradle.kts`, so the script knows targetSdk and the package.
- The `res/` folder, if the app has a network security config.

## Steps

1. Run the audit (Python 3.8+, standard library only; it only reads files):

   ```bash
   python3 scripts/manifest_audit.py path/to/AndroidManifest.xml \
       --res app/src/main/res --gradle app/build.gradle.kts
   ```

   `--play-target 35` sets Google Play's required target API level (check Play
   Console; it rises every year). `--json` for machine-readable output. Exit code
   1 means errors or warnings.

2. Fix the **errors** first; each one fails a build, crashes on a supported Android
   version, blocks a Play release, or exposes data. Then the **warnings**. **Notes**
   are worth a look but can be fine (e.g. a legacy http host on the LAN).

3. Make the fix in the source manifest (`app/src/main/AndroidManifest.xml`), not the
   merged one. For things a library adds, use `tools:node="remove"` or
   `tools:replace` in the app manifest, and say which library brought it.
   `references/fixes.md` has the snippets.

4. For permissions under Play policy, check whether the feature really needs them;
   the reference lists the usual replacement (SMS Retriever for OTP, photo picker,
   `<queries>`). If it does need them, say that a Play Console declaration is
   required, and what goes in it.

5. Rebuild and run the audit on the new merged manifest.

## Output

Errors and warnings in order, each with the component or permission, what goes
wrong, and the manifest change as a diff. End with what still needs a Play Console
declaration.

## Limits

- It reads the manifest, not the code: it can't tell which services call
  `startForeground()`, or whether an exported activity validates its extras.
- Play policy changes; the messages describe it as of 2025-2026. Confirm in Play
  Console before arguing with a reviewer.
