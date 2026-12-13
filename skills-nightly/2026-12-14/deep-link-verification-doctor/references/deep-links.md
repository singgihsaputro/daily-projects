# Deep links reference

## Android App Links

### assetlinks.json

Served at `https://HOST/.well-known/assetlinks.json`, HTTP 200, `Content-Type: application/json`, no
redirects, reachable without login:

```json
[{
  "relation": ["delegate_permission/common.handle_all_urls"],
  "target": {
    "namespace": "android_app",
    "package_name": "com.example.app",
    "sha256_cert_fingerprints": [
      "PLAY:APP:SIGNING:KEY:SHA256...",
      "UPLOAD:OR:DEBUG:KEY:SHA256..."
    ]
  }
}]
```

- `package_name` is the applicationId, including any flavor or `.debug` suffix. Add one statement per package.
- Fingerprints are SHA-256 (32 bytes, colon-separated hex). A 20-byte value is SHA-1 and never matches.
- Apps installed from Google Play are signed with the **Play App Signing key**, not your upload key. Its
  SHA-256 is in Play Console > Test and release > App integrity > App signing. List it, plus the upload or
  debug key for builds you install yourself.
- One file can list several apps (statements) and several fingerprints.
- For a wildcard host `*.example.com` in the manifest, Android reads the file on the root host `example.com`.

### Intent filter

```xml
<intent-filter android:autoVerify="true">
    <action android:name="android.intent.action.VIEW" />
    <category android:name="android.intent.category.DEFAULT" />
    <category android:name="android.intent.category.BROWSABLE" />
    <data android:scheme="https" android:host="shop.example.com" android:pathPrefix="/produk" />
</intent-filter>
```

- All `<data>` elements in one filter combine: every scheme with every host and every path. Put a custom
  scheme (`myapp://`) in its own filter without autoVerify.
- Paths: `path` exact, `pathPrefix`, `pathPattern` (`.` any character, `*` repeats the previous character, so
  `.*` is anything), `pathSuffix` and `pathAdvancedPattern` (Android 12+).
- Schemes and hosts must be lower case; matching is case-sensitive.
- The activity must be exported (`android:exported="true"`, required for any activity with an intent filter
  when targeting Android 12+).
- Up to Android 11, the app is verified only if every host in every autoVerify filter verifies. Android 12 and
  later verify each host separately.

### Device states (`adb shell pm get-app-links PACKAGE`)

| State | Meaning |
|---|---|
| verified | the host passed; links open the app |
| approved | forced on (for example by `pm set-app-links`); not proof the files are right |
| none | no verdict yet: verification never ran, or is still running |
| legacy_failure | the verifier could not fetch the file or it did not match |
| 1024 and higher | failure codes set by the device's verifier; same causes |
| denied, migrated, restored, system_configured | set by the system, a migration, a backup restore or the device maker |

Useful commands:

```bash
adb shell pm verify-app-links --re-verify PACKAGE      # run verification again
adb shell pm get-app-links PACKAGE                     # read the result
adb shell pm get-app-links --user cur PACKAGE          # also the user's "Open supported links" choice
adb shell pm set-app-links --package PACKAGE 0 all     # reset to "none" before re-testing
adb shell am start -a android.intent.action.VIEW -c android.intent.category.BROWSABLE -d "https://HOST/path"
```

Google's own reading of the file:
`https://digitalassetlinks.googleapis.com/v1/statements:list?source.web.site=https://HOST&relation=delegate_permission/common.handle_all_urls`
(save the JSON answer and pass it to the script as `dal:HOST=file`).

## iOS Universal Links

### apple-app-site-association

Served at `https://HOST/.well-known/apple-app-site-association` (no `.json` extension), HTTP 200, no
redirects, valid TLS, at most 128 KB. `application/json` is the expected Content-Type.

```json
{
  "applinks": {
    "details": [{
      "appIDs": ["ABCDE12345.com.example.app"],
      "components": [
        { "/": "/akun/*", "exclude": true, "comment": "stays on the web" },
        { "/": "/produk/*" },
        { "/": "/promo/*", "?": { "kode": "?*" } }
      ]
    }]
  }
}
```

- `appIDs` are `TEAMID.bundleid`. The team ID is the 10-character ID of the team that signs the app.
- Components are tried in order; the first that matches decides, and `"exclude": true` keeps the URL in Safari.
- Patterns: `*` any run of characters, `?` exactly one, `?*` at least one. `"/"` is the path, `"?"` the query
  (a string, or an object of query items), `"#"` the fragment. Matching is case-sensitive unless
  `"caseSensitive": false`.
- The older format uses `"appID"` and `"paths"` (with `NOT ` to exclude) and needs `"apps": []`; iOS 13 and
  later read components.

### Apple's CDN

Since iOS 14, devices get the file from Apple's CDN, not your server:
`https://app-site-association.cdn-apple.com/a/v1/HOST`. The CDN refreshes on its own schedule, so a fix on
your server can take a while to reach devices, and reinstalling the app does not force it. For development,
use `applinks:HOST?mode=developer` in the entitlements, turn on Settings > Developer > Associated Domains
Development on the device, and use a development-signed build: the device then fetches from your server.

### Entitlements

`com.apple.developer.associated-domains` holds entries like `applinks:shop.example.com`: no `https://`, no
path, no trailing slash. `applinks:*.example.com` covers subdomains but not `example.com` itself. The App ID
in the developer account must have Associated Domains enabled, or the provisioning profile drops the entitlement.

### Behaviour that looks like a bug

- Typing or pasting the URL in Safari's address bar opens the website.
- A link to the same domain, tapped on a page already open in Safari, stays in Safari.
- If the user taps the domain shown at the top right of the screen after a link opened the app, iOS opens
  Safari and keeps doing so for that domain until the user long-presses a link and chooses "Open in" the app.
- Many in-app browsers (social apps, WebViews) do not hand links to other apps.
- Redirects through a link shortener or tracking domain only work if that domain is also associated.

## Server snippets

nginx:

```nginx
location = /.well-known/assetlinks.json { default_type application/json; try_files $uri =404; }
location = /.well-known/apple-app-site-association { default_type application/json; try_files $uri =404; }
```

Apache (`.htaccess` in the `.well-known` folder):

```apache
<Files "apple-app-site-association">
  ForceType application/json
</Files>
```

and make sure the site's redirect and rewrite rules skip `/.well-known/`.

Single-page apps (Firebase Hosting, Netlify, Vercel, Express): make sure the catch-all rewrite to
`index.html` does not apply to `/.well-known/`, and that "redirect to www" or "redirect to https" rules exempt
it. Serve the exact host that appears in the links: `example.com` and `www.example.com` are separate hosts.
