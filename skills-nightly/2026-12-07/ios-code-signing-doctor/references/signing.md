# How iOS signing fits together

## The parts

| Part | Lives in | Matched by |
|---|---|---|
| Certificate + private key (the identity) | Keychain, or a `.p12` on CI | SHA-1 fingerprint |
| App ID | Developer portal, with its capabilities | Bundle ID (exact, or a wildcard like `com.acme.*`) |
| Provisioning profile | `.mobileprovision` file; inside: App ID, team, allowed certificates, devices, entitlements, expiry | Name or UUID |
| Entitlements | `.entitlements` file in the project | Each key must be allowed by the profile |
| Build settings | `project.pbxproj`, `.xcconfig` | `CODE_SIGN_STYLE`, `DEVELOPMENT_TEAM`, `CODE_SIGN_IDENTITY`, `PROVISIONING_PROFILE_SPECIFIER` |

A build signs only when all of these agree: the identity's certificate is one of
the profile's certificates **by fingerprint**, the profile's App ID covers the
bundle ID, every entitlement is allowed by the profile, and for development and
Ad Hoc builds the device is in the profile.

## Profile types

| Type | Certificate | Devices | Export method (Xcode 15.3+, old name) |
|---|---|---|---|
| Development | Apple Development | Listed | `debugging` (`development`) |
| Ad Hoc | Apple Distribution | Listed, up to 100 per device class a year | `release-testing` (`ad-hoc`) |
| App Store | Apple Distribution | None | `app-store-connect` (`app-store`) |
| Enterprise (In-House) | Apple Distribution, enterprise team | All | `enterprise` |

A profile file shows its type: `ProvisionedDevices` with `get-task-allow` true
is Development, `ProvisionedDevices` alone is Ad Hoc, `ProvisionsAllDevices` is
Enterprise, neither is App Store.

## After a certificate renewal

Renewing creates a new certificate with the same name and a new fingerprint.
Every profile that listed the old one still lists only the old one. In the
portal, edit each profile, tick the new certificate, save and download it. Then
delete the old copies, because Xcode may keep picking them by name:

```bash
cd ~/Library/Developer/Xcode/UserData/Provisioning\ Profiles   # Xcode 16+
cd ~/Library/MobileDevice/Provisioning\ Profiles               # older Xcode
for f in *.mobileprovision; do
  printf '%s  ' "$f"; security cms -D -i "$f" | plutil -extract Name raw -o - -
done
```

With fastlane match, run `match` for each type (or `match nuke` and start over
if the storage holds a revoked certificate).

## Automatic and manual signing

- **Automatic** (`CODE_SIGN_STYLE = Automatic`): leave Provisioning Profile empty
  and Code Signing Identity on Apple Development. Xcode creates and picks
  profiles itself and switches to a distribution identity when it exports. On
  CI it needs `-allowProvisioningUpdates` plus an App Store Connect API key
  (`-authenticationKeyPath`, `-authenticationKeyID`, `-authenticationKeyIssuerID`).
- **Manual**: set the profile and identity for every target and configuration,
  extensions (notification service, widgets, watch app) included. Each
  extension has its own bundle ID and needs its own profile.

Mixing the two (automatic with a profile name typed in) gives "has conflicting
provisioning settings".

## ExportOptions.plist for manual signing

```xml
<key>method</key><string>app-store-connect</string>
<key>signingStyle</key><string>manual</string>
<key>teamID</key><string>A1B2C3D4E5</string>
<key>signingCertificate</key><string>Apple Distribution</string>
<key>provisioningProfiles</key>
<dict>
  <key>com.acme.app</key><string>Acme App Store</string>
  <key>com.acme.app.NotificationService</key><string>Acme NotificationService App Store</string>
</dict>
```

Every bundle in the archive needs an entry, and each profile must be of the
type the method needs.

## Keychain on CI

`errSecInternalComponent` means codesign found the identity but could not use
its key without a prompt. A working sequence:

```bash
security create-keychain -p "$KEYCHAIN_PASSWORD" build.keychain
security set-keychain-settings -lut 21600 build.keychain
security unlock-keychain -p "$KEYCHAIN_PASSWORD" build.keychain
security import cert.p12 -k build.keychain -P "$P12_PASSWORD" -T /usr/bin/codesign -T /usr/bin/security
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KEYCHAIN_PASSWORD" build.keychain
security list-keychains -d user -s build.keychain login.keychain
security find-identity -v -p codesigning build.keychain
```

`CSSMERR_TP_NOT_TRUSTED` or "unable to build chain to self-signed root" means
the Apple WWDR intermediate certificate (G3 for certificates issued since 2021)
is missing; install it from Apple's certificate authority page.

## Capabilities and entitlements

Turning on a capability in Xcode adds a key to the `.entitlements` file. The
App ID must have the same capability, and the profile must be regenerated after
the App ID changes, or the build fails with "doesn't include the ...
entitlement" or "doesn't support the ... capability". `aps-environment` is
`development` in the file and becomes `production` from a distribution profile;
that difference is expected. Wildcard App IDs cannot carry Push Notifications,
Associated Domains, Sign in with Apple, App Groups and several others.
