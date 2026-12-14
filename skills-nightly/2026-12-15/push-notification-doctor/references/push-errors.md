# Push error reference

## FCM HTTP v1

Endpoint: `POST https://fcm.googleapis.com/v1/projects/<project-id>/messages:send`, authenticated with an
OAuth 2.0 access token (scope `https://www.googleapis.com/auth/firebase.messaging`) minted from a service account
of the same project. Errors come back as:

```json
{"error": {"code": 404, "message": "Requested entity was not found.", "status": "NOT_FOUND",
  "details": [{"@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError", "errorCode": "UNREGISTERED"}]}}
```

| errorCode | HTTP | Meaning | Action |
|---|---|---|---|
| UNREGISTERED | 404 | Token no longer valid (uninstall, data cleared, token refreshed) | Delete the token |
| INVALID_ARGUMENT | 400 | Bad field; the message says which. "not a valid FCM registration token" = bad token | Fix the request or the stored token |
| SENDER_ID_MISMATCH | 403 | Token from another Firebase project | Use the right project's credentials; drop those tokens |
| THIRD_PARTY_AUTH_ERROR | 401 | APNs key/certificate in Firebase missing or invalid (iOS), or web push auth | Upload a .p8 APNs key in Firebase |
| QUOTA_EXCEEDED | 429 | Project, device or topic rate limit | Back off; honour Retry-After |
| UNAVAILABLE | 503 | Temporary | Retry with exponential backoff |
| INTERNAL | 500 | Temporary | Retry with exponential backoff |
| (status UNAUTHENTICATED) | 401 | Missing or expired OAuth token (1 hour lifetime) | Refresh the access token |
| (status PERMISSION_DENIED) | 403 | Service account lacks permission, or the FCM API is disabled (SERVICE_DISABLED) | Grant a messaging role; enable "Firebase Cloud Messaging API" |

## Firebase Admin SDK codes

| Code | Same as |
|---|---|
| messaging/registration-token-not-registered | UNREGISTERED |
| messaging/invalid-registration-token, messaging/invalid-recipient | invalid token |
| messaging/mismatched-credential | SENDER_ID_MISMATCH |
| messaging/third-party-auth-error, messaging/invalid-apns-credentials | THIRD_PARTY_AUTH_ERROR |
| messaging/quota-exceeded, messaging/message-rate-exceeded, messaging/device-message-rate-exceeded | QUOTA_EXCEEDED |
| messaging/server-unavailable, messaging/internal-error | UNAVAILABLE / INTERNAL |
| messaging/invalid-argument, messaging/invalid-payload, messaging/invalid-data-payload-key | INVALID_ARGUMENT |
| messaging/payload-size-limit-exceeded | payload over 4096 bytes |

`sendEach` / `sendEachForMulticast` return one response per token, in the same order as the tokens you passed:
match `responses[i]` with `tokens[i]` to know which token to delete.

## Legacy FCM (turned off in 2024)

`https://fcm.googleapis.com/fcm/send` with `Authorization: key=AAAA...` and responses with `multicast_id` and
`results`. Google turned the legacy HTTP and XMPP APIs off during 2024. Error mapping: NotRegistered ->
UNREGISTERED, InvalidRegistration / MissingRegistration -> bad token, MismatchSenderId -> SENDER_ID_MISMATCH,
MessageTooBig -> payload size, DeviceMessageRateExceeded / TopicsMessageRateExceeded -> QUOTA_EXCEEDED,
InvalidApnsCredential -> THIRD_PARTY_AUTH_ERROR. Migrate to HTTP v1 (or the Admin SDK).

## APNs

Hosts: `api.sandbox.push.apple.com` (development builds: Xcode Run, aps-environment=development) and
`api.push.apple.com` (TestFlight, Ad Hoc, App Store). Path `/3/device/<64-hex token>`, HTTP/2 only.

| Status | Reason | Meaning |
|---|---|---|
| 400 | BadDeviceToken | Token from the other environment, or not an APNs token |
| 400 | DeviceTokenNotForTopic | apns-topic is not the token's app bundle ID |
| 400 | BadTopic / MissingTopic / TopicDisallowed | apns-topic wrong or missing (required with .p8 auth) |
| 400 | BadCollapseId | apns-collapse-id over 64 bytes |
| 400 | BadPriority, BadExpirationDate, BadMessageId, InvalidPushType, PayloadEmpty, DuplicateHeaders, MissingDeviceToken | Malformed header or payload |
| 403 | InvalidProviderToken | JWT kid/iss wrong, bad signature, key revoked |
| 403 | ExpiredProviderToken | JWT iat older than one hour |
| 403 | MissingProviderToken | No authorization header and no certificate |
| 403 | BadCertificate / BadCertificateEnvironment / Forbidden | Certificate problems |
| 410 | Unregistered (or ExpiredToken) | Token no longer active; delete it (the response has a timestamp) |
| 413 | PayloadTooLarge | Over 4096 bytes (VoIP 5120) |
| 429 | TooManyProviderTokenUpdates | New JWT made too often; reuse one for 20-50 minutes |
| 429 | TooManyRequests | Too many pushes to one device |
| 500 / 503 | InternalServerError / ServiceUnavailable / Shutdown | Temporary; retry with backoff, reconnect on Shutdown |

Headers: `apns-topic` (bundle ID; `.voip`, `.complication`, `.push-type.liveactivity` suffixes for those types),
`apns-push-type` (`alert`, `background`, `voip`, `liveactivity`, `complication`, `location`, `fileprovider`,
`mdm`, `pushtotalk`), `apns-priority` (`10` immediate, `5` power-friendly; silent pushes must use `5`),
`apns-expiration`, `apns-collapse-id`.

Provider JWT: header `{"alg":"ES256","kid":"<10-char Key ID>"}`, claims `{"iss":"<10-char Team ID>",
"iat":<unix seconds>}`, signed with the .p8 key. One key works for every app of the team and both environments.

## Payload rules

- FCM: one target (token, topic or condition); `data` values are strings only; data keys `from`,
  `message_type` and keys starting with `google` or `gcm` are reserved; total 4096 bytes; `android.ttl` like
  `"3600s"`; `android.priority` `high` for messages that must arrive while the phone sleeps.
- notification + data: in the background the system shows the notification and the data only reaches the app
  through the tap intent; onMessageReceived runs only for data-only messages (and in the foreground).
- iOS images need `mutable-content: 1` and a Notification Service Extension.
- Silent iOS pushes: `content-available: 1`, no alert, `apns-push-type: background`, `apns-priority: 5`, and the
  `remote-notification` background mode. iOS throttles them and drops them after the user force-quits the app.

## Android setup

- Android 13+ with targetSdk 33+: declare `POST_NOTIFICATIONS` and request it at runtime, or nothing is shown.
- Android 8+: notifications need a channel; set `default_notification_channel_id` meta-data or `channel_id`.
- The FirebaseMessagingService should be `exported="false"` with the `com.google.firebase.MESSAGING_EVENT`
  intent-filter.

## iOS setup

- Push Notifications capability (`aps-environment` entitlement) in the provisioning profile.
- With `FirebaseAppDelegateProxyEnabled = NO`, set `Messaging.messaging().apnsToken = deviceToken` yourself.
- Send the FCM token (not the APNs device token) to your server when you push through FCM.
- Upload a .p8 APNs auth key under Firebase > Project settings > Cloud Messaging.

## No error, but nothing shows

1. The send succeeded (`projects/.../messages/0:...` or APNs 200)? If not, start with the error tables.
2. Same project / environment as the build on the device?
3. Android: notifications allowed for the app and the channel? App force-stopped (no messages until it is opened
   again)? Battery optimisation on brands that kill background apps (Xiaomi, Oppo, Vivo, Huawei, Samsung "sleeping
   apps")? Data-only message with normal priority while in Doze?
4. iOS: notifications allowed, Focus mode, Notification Summary? Silent pushes throttled? App force-quit?
5. Foreground: neither platform shows a notification while the app is open unless your code does (Android:
   build one in onMessageReceived; iOS: `willPresent` with `.banner`).
