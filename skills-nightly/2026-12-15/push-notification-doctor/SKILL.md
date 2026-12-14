---
name: push-notification-doctor
description: Finds why push notifications fail or never show up, from what you already have - send logs and error responses from Firebase Cloud Messaging (HTTP v1, Admin SDKs, the retired legacy API) and Apple APNs, the request you send (FCM v1 message, APNs payload and headers, or curl command) and the app's setup (AndroidManifest.xml, google-services.json, iOS entitlements and Info.plist). Groups errors by cause with counts and masked tokens and says what to do: delete the token, retry, fix credentials or fix the request. Catches UNREGISTERED and 410 tokens still resent, APNs tokens stored as FCM tokens, sender ID mismatch between projects, THIRD_PARTY_AUTH_ERROR, BadDeviceToken from sandbox vs production, apns-topic mismatch, bad provider JWTs, non-string data, reserved keys, bad ttl, oversize payloads, silent pushes with the wrong priority or no background mode, missing POST_NOTIFICATIONS on Android 13+ and the legacy FCM API. Use when pushes fail, arrive late or are not shown.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Push Notification Doctor

`scripts/push_doctor.py` reads push send logs, error responses, the request you send and the app's push setup,
and reports every cause with what to change. Python 3.8+, standard library only, no network calls. Device tokens
are masked in the report (first 6 and last 4 characters). It never needs a service account key, a .p8 key or a
server key.

## What to collect

Each item is optional; give what you have. The type of each file is detected from its content.

| Item | How to get it |
|---|---|
| Send log or error responses | The backend log lines around the sends, including the JSON FCM or APNs returned (`grep -i -E "fcm|apns|messaging/" app.log > push.log`). One response pasted into a file also works |
| The request | The FCM v1 body (`{"message": {...}}`), the APNs payload plus headers as `{"headers": {...}, "payload": {...}}`, or the full `curl` command with its output |
| Android setup | `app/src/main/AndroidManifest.xml` (or the merged manifest from `app/build/intermediates/merged_manifests/`), `app/google-services.json` |
| iOS setup | The target's `.entitlements` file, `Info.plist`, `GoogleService-Info.plist` |

Remove secrets before sharing: the script does not need `private_key` from a service account JSON, a .p8 file,
or a legacy server key. A provider JWT in a curl command is fine: only its header and claims are read.

## Steps

1. Run it on everything collected:
   ```bash
   python3 scripts/push_doctor.py push.log message.json AndroidManifest.xml google-services.json \
       App.entitlements Info.plist --bundle-id com.example.app
   ```
   Options: `--bundle-id` (checks apns-topic), `--project-id` (the Firebase project the server sends with, when
   the log does not show the send URL), `--environment sandbox|production` (the APNs environment of the tokens),
   `--target-sdk N` (when the manifest has no targetSdkVersion), `--json`. Exit codes: `0` nothing to fix, `1`
   problems found, `2` input not recognised.
2. Read the **Verdict** and the **Send errors by cause** table. The "What to do" column is the action for those
   tokens: `delete token`, `retry later`, `fix credentials`, `fix environment`, `fix request`, `fix token storage`
   or `migrate`.
3. Read **Request and setup checks**: these explain errors the logs cannot (project mismatches, development
   builds sent to production, messages Android delays or never shows).
4. Apply the fixes, errors first. Typical order: credentials and project, then token storage and environment,
   then request fields, then cleanup of dead tokens and retry policy.
5. Send one test push to a known device (from the Firebase console or `curl`) and run the script on the new
   response until the verdict is clean.

## What to output

The verdict, then for each cause the count, sample masked tokens, the explanation and the fix, errors first.
When the code that stores or sends tokens is in the project, point to the line to change (for example, deleting a
token on UNREGISTERED). `references/push-errors.md` has the full error table for FCM v1, the Admin SDK, legacy
FCM and APNs, the environment rules, payload limits and a delivery checklist for when there is no error at all.

## Limits

- It reads the files given; it does not contact FCM or APNs and cannot tell whether a given token is alive now.
- Web push (VAPID, browser endpoints), Huawei HMS, OneSignal, Expo push receipts and Amazon SNS are not covered
  except where they pass FCM or APNs error codes through.
- When there is no error but the push is not shown, the cause is often on the device (battery savers on some
  Android brands, Focus modes, notifications turned off by the user); the reference lists these, but the script
  cannot see them.
- JWT signatures are not verified (that needs the key); only the header and claims are checked.
