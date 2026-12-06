---
name: ios-code-signing-doctor
description: Diagnoses iOS code signing and provisioning failures offline from the files you already have - the xcodebuild, Xcode, fastlane or Flutter log, provisioning profiles (.mobileprovision as downloaded or decoded), the output of security find-identity, the .entitlements file, ExportOptions.plist and project.pbxproj. Reads the certificates inside each profile and compares them by SHA-1 with the keychain, so it tells you which certificate a profile is missing after a renewal. Checks profile and certificate expiry, App ID and bundle ID, devices, entitlements and capabilities against the profile, export method against profile type, extensions missing from ExportOptions, automatic versus manual signing conflicts and missing teams, and explains errSecInternalComponent and other keychain errors on CI. Use when an iOS archive, export, TestFlight upload or device install fails with a signing, provisioning profile, certificate or entitlement error, or when CI signing breaks after a certificate renewal.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# iOS Code Signing Doctor

Signing errors name a profile or a certificate but rarely say which of the five
moving parts (certificate, private key, profile, App ID capabilities, build
settings) is wrong. This skill reads them all and puts the mismatch in one line.

## What you need

Any of these; more files give a sharper answer. Each file's kind is detected
from its content, so names don't matter.

| File | How to get it |
|---|---|
| Build log | The xcodebuild, `fastlane gym` or `flutter build ipa` output, or Xcode's Report navigator (right-click, Copy Transcript) |
| Profiles | `ls ~/Library/Developer/Xcode/UserData/Provisioning\ Profiles/` (Xcode 16+) or `~/Library/MobileDevice/Provisioning\ Profiles/` (older); pass the `.mobileprovision` files as they are |
| Identities | `security find-identity -p codesigning > identities.txt` (without `-v`, so expired and revoked ones show) |
| Entitlements | The target's `.entitlements` file |
| Export | The `ExportOptions.plist` passed to `-exportOptionsPlist` |
| Project | `YourApp.xcodeproj/project.pbxproj` |

Nothing here contains a private key. Profiles list device UDIDs, so share them
only with people you'd share those with.

## Steps

1. Run the doctor (Python 3.8+, standard library only; it only reads the files):

   ```bash
   python3 scripts/signing_doctor.py build.log *.mobileprovision identities.txt \
       App.entitlements ExportOptions.plist App.xcodeproj/project.pbxproj
   python3 scripts/signing_doctor.py ... --device 00008110-001A2B3C4D5E801E   # install failures
   python3 scripts/signing_doctor.py ... --bundle-id com.acme.app --json
   ```

   Exit code 1 means problems, 0 none found, 2 nothing recognised. `--today
   YYYY-MM-DD` checks expiry against another date (for example the release
   date).

2. Start with the **Verdict** and the first error. Findings are ordered errors,
   warnings, then information; one root cause often explains several log lines,
   and the report merges them.

3. Apply the fix. Most fixes are in the developer portal (edit the profile, tick
   the certificate or capability, download again) or in Signing & Capabilities.
   `references/signing.md` explains how certificates, profiles and App IDs fit
   together, the CI keychain commands, and the export methods.

4. Verify: delete the old profile copies, install the new ones, run the doctor
   again with the new files, then archive and export.

## Output

Lead with the verdict and the one change that fixes it. Quote the certificate
fingerprint or profile name from the report so the user picks the right one in
the portal. Mention information-level findings only if the user asks. Don't
paste back the profiles or the identity list.

## Limits

- It does not talk to Apple: it can't see what the portal has (a profile
  regenerated there but not downloaded looks the same as an old one) and does
  not check revocation online; a revoked certificate shows only if the
  keychain or log says so.
- It doesn't verify the profile's CMS signature or decode signed binaries. For
  a built app, decode its pieces first: `codesign -d --entitlements :- App.app`
  and `security cms -D -i App.app/embedded.mobileprovision`.
- Xcode project settings from `.xcconfig` files are not read; it sees only
  what project.pbxproj sets.
- Log recognition covers the English messages of Xcode 14 and later. A message
  it doesn't know is skipped, so pass the profiles and identities as well.
