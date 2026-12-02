# Manifest fixes

## android:exported (API 31+)

```xml
<activity android:name=".ui.PromoActivity" android:exported="false">
    <intent-filter> ... </intent-filter>
</activity>
```

`true` only for the launcher activity, deep-link targets, and components other apps
must reach (then protect them with a permission).

## Protect a component for your own apps only

```xml
<permission android:name="com.example.permission.INTERNAL" android:protectionLevel="signature" />
<service android:name=".sync.SyncService" android:exported="true"
    android:permission="com.example.permission.INTERNAL" />
```

## ContentProvider

```xml
<provider android:name=".data.ReportProvider" android:authorities="com.example.reports"
    android:exported="false" />
```

If other apps must read it: `android:readPermission` with a signature permission,
and never build SQL from `selection` strings; use selectionArgs.

## Backup rules

`res/xml/data_extraction_rules.xml` (Android 12+):

```xml
<data-extraction-rules>
    <cloud-backup>
        <exclude domain="sharedpref" path="secure_prefs.xml" />
        <exclude domain="database" path="session.db" />
    </cloud-backup>
    <device-transfer>
        <exclude domain="sharedpref" path="secure_prefs.xml" />
    </device-transfer>
</data-extraction-rules>
```

`res/xml/backup_rules.xml` (Android 11 and lower, `android:fullBackupContent`):

```xml
<full-backup-content>
    <exclude domain="sharedpref" path="secure_prefs.xml" />
</full-backup-content>
```

## Network security config

```xml
<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
        <domain includeSubdomains="false">192.168.1.10</domain>
    </domain-config>
    <debug-overrides>
        <trust-anchors>
            <certificates src="user" />
        </trust-anchors>
    </debug-overrides>
</network-security-config>
```

## Foreground services (Android 14, API 34)

```xml
<uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
<uses-permission android:name="android.permission.FOREGROUND_SERVICE_DATA_SYNC" />
<service android:name=".upload.UploadService" android:exported="false"
    android:foregroundServiceType="dataSync" />
```

Pass the same type to `startForeground(id, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)`.
For short uploads and syncs, WorkManager (`setForeground` / expedited work) is often
simpler than your own service.

## Notifications (Android 13, API 33)

Declare `POST_NOTIFICATIONS` and request it at runtime with
`ActivityResultContracts.RequestPermission()`.

## App Links

```xml
<intent-filter android:autoVerify="true">
    <action android:name="android.intent.action.VIEW" />
    <category android:name="android.intent.category.DEFAULT" />
    <category android:name="android.intent.category.BROWSABLE" />
    <data android:scheme="https" android:host="example.com" />
</intent-filter>
```

Host `https://example.com/.well-known/assetlinks.json` with the app's package name and
signing certificate SHA-256 (Play Console → App integrity shows it).

## Permissions under Play policy: usual replacements

| Permission | Replacement |
|---|---|
| READ_SMS / RECEIVE_SMS (OTP) | SMS Retriever API or SMS User Consent API |
| QUERY_ALL_PACKAGES | `<queries>` with the packages or intents you use |
| READ_MEDIA_IMAGES / VIDEO | Photo picker (`PickVisualMedia`), no permission needed |
| MANAGE_EXTERNAL_STORAGE | Storage Access Framework, MediaStore |
| ACCESS_BACKGROUND_LOCATION | Location only while in use; geofencing if needed |
| USE_EXACT_ALARM | SCHEDULE_EXACT_ALARM with a check, or WorkManager |

## Removing what a library adds

```xml
<manifest xmlns:tools="http://schemas.android.com/tools">
    <uses-permission android:name="android.permission.READ_PHONE_STATE" tools:node="remove" />
</manifest>
```

Check that the library still works without it.
