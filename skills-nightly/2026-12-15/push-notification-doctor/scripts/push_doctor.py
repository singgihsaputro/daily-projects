#!/usr/bin/env python3
"""Push Notification Doctor: why FCM or APNs pushes fail or never show up.

Reads what you already have - send logs and error responses from Firebase Cloud Messaging (HTTP v1, the Admin
SDKs and the retired legacy API) and from Apple's APNs, the request you send (an FCM v1 message, an APNs payload
with headers, or the curl command), and the app's push setup (AndroidManifest.xml, google-services.json, the iOS
.entitlements and Info.plist) - and reports each cause with what to change.

Python 3.8+, standard library only, no network calls. Device tokens are masked in the report.

Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
from __future__ import print_function

import argparse
import base64
import json
import os
import plistlib
import re
import sys
from collections import OrderedDict
from xml.etree import ElementTree

VERSION = "1.0"
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
PAYLOAD_LIMIT = 4096
VOIP_LIMIT = 5120


class InputError(Exception):
    pass


# ---------------------------------------------------------------- the cause catalogue
#
# Every error code we recognise maps to a cause. Several codes share a cause (FCM v1's UNREGISTERED, the Admin
# SDK's messaging/registration-token-not-registered and legacy NotRegistered all mean the token is dead).

CAUSES = OrderedDict()


def cause(cid, severity, title, explain, fixes, action):
    CAUSES[cid] = {"severity": severity, "title": title, "explain": explain, "fixes": fixes, "action": action}


cause("token-unregistered", "warning", "Token no longer valid (app uninstalled, data cleared or token rotated)",
      "The device token was valid once but FCM or APNs now rejects it. This is normal churn: users uninstall, "
      "reinstall, clear data or restore to a new phone, and the app gets a new token.",
      ["Delete the token from your database the first time you get this error; never retry it.",
       "Have the app send its current token on every start (FCM: onNewToken / messaging:didReceiveRegistrationToken)"
       " so the server always has the latest one.",
       "If most of your tokens fail this way at once, the tokens probably come from a different Firebase project "
       "or APNs environment than the one you send with: check the sender ID / environment causes below."],
      "delete token")
cause("token-invalid", "error", "Token is not a valid token for this service",
      "The string sent as the token is malformed: cut off, wrapped in quotes or spaces, or a different kind of "
      "token (an APNs device token sent to FCM, or an FCM token sent to APNs).",
      ["Store and send the token exactly as the SDK returns it; trim whitespace and quotes.",
       "On iOS with Firebase, send Messaging.messaging().fcmToken (or the token from "
       "messaging(_:didReceiveRegistrationToken:)), not the APNs deviceToken from "
       "didRegisterForRemoteNotificationsWithDeviceToken.",
       "When you send through APNs directly, send the 64-hex-character APNs device token, not the FCM token."],
      "fix token storage")
cause("sender-mismatch", "error", "Token belongs to a different Firebase project (sender ID mismatch)",
      "FCM tokens are tied to the Firebase project in the app's google-services.json / GoogleService-Info.plist. "
      "The server sends with credentials for another project (often staging vs production, or an old project).",
      ["Compare the project ID in the send URL (projects/<id>/messages:send) or the service account JSON's "
       "project_id with project_id in the app's google-services.json / GoogleService-Info.plist.",
       "Use the service account of the same project the app is built with, or rebuild the app with the right "
       "config file; tokens from the wrong project must be thrown away."],
      "fix credentials")
cause("apns-auth-in-firebase", "error", "Firebase cannot authenticate with APNs for your iOS app",
      "FCM forwards iOS messages to APNs with the APNs authentication key (.p8) or certificate uploaded in the "
      "Firebase console. It is missing, revoked, for another team, or the bundle ID / environment does not match.",
      ["Firebase console > Project settings > Cloud Messaging > Apple app configuration: upload an APNs "
       "authentication key (.p8) with its Key ID and your Team ID (a key works for both sandbox and production).",
       "If you use certificates instead, the development certificate only works for development builds and the "
       "production one for TestFlight/App Store builds; they expire yearly.",
       "Check that the iOS app registered in Firebase has the same bundle ID as the build on the device."],
      "fix credentials")
cause("fcm-quota", "warning", "Sending too fast (quota or rate limit)",
      "FCM returned QUOTA_EXCEEDED / 429: the project, one device or one topic gets more messages than allowed. "
      "A single device has its own limit for bursts.",
      ["Retry after the time in the Retry-After header, with exponential backoff (and jitter) if there is none.",
       "Spread large sends over time, use topics for broadcasts, and collapse repeated updates to one device "
       "(android.collapse_key / apns-collapse-id)."],
      "retry later")
cause("fcm-unavailable", "warning", "FCM temporarily unavailable or internal error",
      "UNAVAILABLE (503) and INTERNAL (500) are temporary errors on Google's side or overload.",
      ["Retry with exponential backoff starting at 1 second (honour Retry-After); do not retry instantly in a loop.",
       "Do not delete tokens because of these errors."],
      "retry later")
cause("fcm-invalid-argument", "error", "The message is malformed (INVALID_ARGUMENT)",
      "FCM rejected the request body: a field has the wrong type or value. The message text in the response "
      "names the field. Common: data values that are not strings, reserved data keys, a bad ttl string, a "
      "payload over 4096 bytes, an invalid token, or both token and topic set.",
      ["Read the field named in the error message and the request checks in this report.",
       "data values must all be strings: send \"price\": \"25000\" not 25000, and JSON-encode nested objects."],
      "fix request")
cause("fcm-auth", "error", "The server's request to FCM is not authenticated",
      "HTTP 401/403 from the FCM v1 endpoint: the OAuth 2.0 access token is missing, expired (they last one "
      "hour), made without the https://www.googleapis.com/auth/firebase.messaging scope, or the service account "
      "lacks permission (cloudmessaging.messages.create, e.g. role Firebase Cloud Messaging API Admin).",
      ["Use the Firebase Admin SDK or google-auth to mint and refresh access tokens; do not cache one for more than "
       "an hour.",
       "Make sure the service account belongs to the project in the URL and has a role that can send messages."],
      "fix credentials")
cause("fcm-api-disabled", "error", "The Firebase Cloud Messaging API is not enabled for the project",
      "The project in the send URL has the FCM API (HTTP v1) turned off, so every send fails with "
      "PERMISSION_DENIED / SERVICE_DISABLED.",
      ["Google Cloud console > APIs & Services > enable \"Firebase Cloud Messaging API\" for that project, wait a "
       "few minutes and retry."],
      "fix project")
cause("fcm-legacy-api", "error", "Legacy FCM API in use (turned off in 2024)",
      "The response format or endpoint is the legacy HTTP/XMPP API (fcm.googleapis.com/fcm/send with a server "
      "key). Google turned the legacy APIs off during 2024; requests now fail, typically with 404 or 401.",
      ["Move to the HTTP v1 API: POST https://fcm.googleapis.com/v1/projects/<project-id>/messages:send with an "
       "OAuth 2.0 token from a service account (or use the Firebase Admin SDK).",
       "Map legacy errors: NotRegistered -> UNREGISTERED, InvalidRegistration -> INVALID_ARGUMENT, "
       "MismatchSenderId -> SENDER_ID_MISMATCH; registration_ids multicast becomes one request per token or "
       "the Admin SDK's sendEach / sendEachForMulticast."],
      "migrate")
cause("payload-too-big", "error", "Payload over the size limit",
      "FCM and APNs accept at most 4096 bytes of payload (APNs VoIP: 5120). Larger messages are rejected "
      "(MessageTooBig, PayloadTooLarge, messaging/payload-size-limit-exceeded).",
      ["Send an ID and let the app fetch the details, instead of embedding the content.",
       "Drop fields the app does not use; shorten keys."],
      "fix request")
cause("apns-bad-device-token", "error", "APNs: BadDeviceToken (token for the other environment, or not a device "
      "token)",
      "Almost always a token from a development build (Xcode Run, aps-environment=development) sent to the "
      "production host api.push.apple.com, or a TestFlight/App Store token sent to api.sandbox.push.apple.com. "
      "It also happens when an FCM token is sent to APNs.",
      ["Debug builds from Xcode use the sandbox: send their tokens to api.sandbox.push.apple.com. TestFlight, Ad "
       "Hoc and App Store builds use production: api.push.apple.com.",
       "Store the environment with each token (e.g. an apns_env column set by the app) and pick the host by it.",
       "Check that the token is the 64-character hex APNs device token."],
      "fix environment")
cause("apns-topic", "error", "APNs: apns-topic does not match the app (DeviceTokenNotForTopic / TopicDisallowed / "
      "BadTopic / MissingTopic)",
      "apns-topic must be the app's bundle ID (plus .voip for VoIP pushes, .complication for watch complications, "
      ".push-type.liveactivity for Live Activities). The token belongs to an app with another bundle ID, or the "
      "auth key / certificate is not allowed to send to that topic.",
      ["Set apns-topic to the exact bundle ID of the build that produced the token (watch for .dev / .staging "
       "variants with their own bundle IDs).",
       "With certificate auth, the certificate is issued for one bundle ID; use a .p8 auth key to send to several "
       "apps of the same team."],
      "fix request")
cause("apns-provider-token", "error", "APNs: the provider JWT is invalid or expired",
      "With token-based auth (.p8 key) the authorization header carries a JWT signed with ES256, with kid = Key "
      "ID and iss = Team ID, and iat no older than one hour. InvalidProviderToken means the key ID, team ID or "
      "signature is wrong (or the key was revoked); ExpiredProviderToken means iat is over an hour old; "
      "TooManyProviderTokenUpdates means you mint a new JWT for every request.",
      ["Sign with the .p8 key, header {\"alg\":\"ES256\",\"kid\":\"<Key ID>\"}, claims {\"iss\":\"<Team ID>\","
       "\"iat\":<unix seconds>}.",
       "Reuse one JWT for 20-50 minutes, then create a new one; do not create one per request.",
       "Check the server clock (NTP): a clock running ahead or behind makes iat look invalid."],
      "fix credentials")
cause("apns-certificate", "error", "APNs: certificate problem (BadCertificate / BadCertificateEnvironment / "
      "Forbidden)",
      "The TLS client certificate is expired, revoked, for the other environment, or not a push certificate.",
      ["Create a new Apple Push Notification service SSL certificate for the right environment, or switch to "
       "token-based auth with a .p8 key, which does not expire and works for both environments."],
      "fix credentials")
cause("apns-request", "error", "APNs: malformed request",
      "APNs rejected a header or the payload: BadCollapseId (over 64 bytes), BadExpirationDate, BadMessageId, "
      "BadPriority, InvalidPushType, PayloadEmpty, MissingDeviceToken, DuplicateHeaders, BadPath or "
      "MethodNotAllowed.",
      ["Check the headers against the request checks in this report; the reason names the bad field."],
      "fix request")
cause("apns-rate", "warning", "APNs: too many requests to one device",
      "TooManyRequests (429): you sent too many pushes to the same device token in a short time.",
      ["Collapse repeated updates with apns-collapse-id, and back off before retrying that token."],
      "retry later")
cause("apns-unavailable", "warning", "APNs temporarily unavailable",
      "InternalServerError (500), ServiceUnavailable or Shutdown (503), or IdleTimeout: temporary conditions.",
      ["Retry with exponential backoff; on Shutdown or IdleTimeout open a new HTTP/2 connection.",
       "Keep one long-lived HTTP/2 connection and reuse it; do not open a connection per push."],
      "retry later")
cause("unknown", "info", "Unrecognised push error", "An error code this tool does not know.",
      ["Look the code up in the FCM or APNs documentation."], "check")

# code -> cause id. Matching is exact on the code text.
FCM_V1 = {
    "UNREGISTERED": "token-unregistered", "SENDER_ID_MISMATCH": "sender-mismatch",
    "THIRD_PARTY_AUTH_ERROR": "apns-auth-in-firebase", "QUOTA_EXCEEDED": "fcm-quota",
    "UNAVAILABLE": "fcm-unavailable", "INTERNAL": "fcm-unavailable", "INVALID_ARGUMENT": "fcm-invalid-argument",
    "UNSPECIFIED_ERROR": "fcm-unavailable",
}
ADMIN_SDK = {
    "messaging/registration-token-not-registered": "token-unregistered",
    "messaging/invalid-registration-token": "token-invalid",
    "messaging/invalid-recipient": "token-invalid",
    "messaging/mismatched-credential": "sender-mismatch",
    "messaging/sender-id-mismatch": "sender-mismatch",
    "messaging/third-party-auth-error": "apns-auth-in-firebase",
    "messaging/invalid-apns-credentials": "apns-auth-in-firebase",
    "messaging/quota-exceeded": "fcm-quota",
    "messaging/message-rate-exceeded": "fcm-quota",
    "messaging/device-message-rate-exceeded": "fcm-quota",
    "messaging/topics-message-rate-exceeded": "fcm-quota",
    "messaging/server-unavailable": "fcm-unavailable",
    "messaging/internal-error": "fcm-unavailable",
    "messaging/unknown-error": "fcm-unavailable",
    "messaging/invalid-argument": "fcm-invalid-argument",
    "messaging/invalid-payload": "fcm-invalid-argument",
    "messaging/invalid-data-payload-key": "fcm-invalid-argument",
    "messaging/invalid-options": "fcm-invalid-argument",
    "messaging/invalid-package-name": "fcm-invalid-argument",
    "messaging/payload-size-limit-exceeded": "payload-too-big",
    "messaging/authentication-error": "fcm-auth",
    "messaging/invalid-credential": "fcm-auth",
}
LEGACY = {
    "NotRegistered": "token-unregistered", "InvalidRegistration": "token-invalid",
    "MissingRegistration": "token-invalid", "MismatchSenderId": "sender-mismatch",
    "MessageTooBig": "payload-too-big", "InvalidDataKey": "fcm-invalid-argument",
    "InvalidTtl": "fcm-invalid-argument", "InvalidPackageName": "fcm-invalid-argument",
    "DeviceMessageRateExceeded": "fcm-quota", "TopicsMessageRateExceeded": "fcm-quota",
    "InvalidApnsCredential": "apns-auth-in-firebase", "InternalServerError": "fcm-unavailable",
    "Unavailable": "fcm-unavailable",
}
APNS = {
    "BadDeviceToken": "apns-bad-device-token", "Unregistered": "token-unregistered",
    "ExpiredToken": "token-unregistered",
    "DeviceTokenNotForTopic": "apns-topic", "TopicDisallowed": "apns-topic", "BadTopic": "apns-topic",
    "MissingTopic": "apns-topic",
    "InvalidProviderToken": "apns-provider-token", "ExpiredProviderToken": "apns-provider-token",
    "MissingProviderToken": "apns-provider-token", "TooManyProviderTokenUpdates": "apns-provider-token",
    "UnrelatedKeyIdInToken": "apns-provider-token",
    "BadCertificate": "apns-certificate", "BadCertificateEnvironment": "apns-certificate",
    "Forbidden": "apns-certificate",
    "BadCollapseId": "apns-request", "BadExpirationDate": "apns-request", "BadMessageId": "apns-request",
    "BadPriority": "apns-request", "InvalidPushType": "apns-request", "PayloadEmpty": "apns-request",
    "MissingDeviceToken": "apns-request", "DuplicateHeaders": "apns-request", "BadPath": "apns-request",
    "MethodNotAllowed": "apns-request",
    "PayloadTooLarge": "payload-too-big", "TooManyRequests": "apns-rate",
    "InternalServerError": "apns-unavailable", "ServiceUnavailable": "apns-unavailable",
    "Shutdown": "apns-unavailable", "IdleTimeout": "apns-unavailable",
}
# APNs reasons that are also ordinary English words are only trusted next to APNs context in a log line.
APNS_AMBIGUOUS = {"Unregistered", "Forbidden", "Shutdown", "InternalServerError", "ServiceUnavailable",
                  "TooManyRequests", "PayloadEmpty", "BadPath", "MethodNotAllowed"}

FCM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_\-])([A-Za-z0-9_\-]{11,}:APA91[A-Za-z0-9_\-]{40,})")
LONG_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_\-:])([A-Za-z0-9_\-]{100,}(?::[A-Za-z0-9_\-]+)?)")
APNS_TOKEN_RE = re.compile(r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{64})(?![0-9A-Fa-f])")
TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")
PROJECT_URL_RE = re.compile(r"/v1/projects/([a-z0-9\-]+)/messages:send")
APNS_HOST_RE = re.compile(r"api(\.development|\.sandbox)?\.push\.apple\.com")


def mask(tok):
    tok = tok or ""
    if len(tok) <= 14:
        return tok
    return "%s...%s" % (tok[:6], tok[-4:])


def token_kind(tok):
    if not tok:
        return None
    if re.match(r"^[0-9A-Fa-f]{64}$", tok):
        return "apns"
    if ":" in tok and len(tok) >= 100 or re.match(r"^[A-Za-z0-9_\-:]{100,}$", tok):
        return "fcm"
    return "other"


# ---------------------------------------------------------------- state

class Report(object):
    def __init__(self, opts):
        self.opts = opts
        self.files = []
        self.errors = OrderedDict()   # cause id -> dict(count, codes, tokens, first, last, samples, platforms)
        self.findings = []            # request / setup findings
        self.successes = 0
        self.attempt_codes = {}       # token -> list of cause ids (to catch repeats)
        self.project_ids = set()      # from send URLs
        self.app_project = None       # from google-services.json
        self.app_packages = []
        self.apns_hosts = set()
        self.aps_environment = None
        self.background_modes = None
        self.payload_background = False
        self.legacy_seen = []
        self.fcm_tokens_seen = set()
        self.apns_tokens_seen = set()

    def add_error(self, cid, code, platform, token=None, ts=None, sample=None, message=None):
        e = self.errors.get(cid)
        if e is None:
            e = self.errors[cid] = {"count": 0, "codes": OrderedDict(), "tokens": OrderedDict(), "first": None,
                                    "last": None, "samples": [], "platforms": set(), "messages": []}
        e["count"] += 1
        e["codes"][code] = e["codes"].get(code, 0) + 1
        e["platforms"].add(platform)
        if token:
            e["tokens"][token] = e["tokens"].get(token, 0) + 1
            self.attempt_codes.setdefault(token, []).append(cid)
            kind = token_kind(token)
            if kind == "fcm":
                self.fcm_tokens_seen.add(token)
            elif kind == "apns":
                self.apns_tokens_seen.add(token)
        if ts:
            e["first"] = min(e["first"] or ts, ts)
            e["last"] = max(e["last"] or ts, ts)
        if sample and len(e["samples"]) < 3:
            e["samples"].append(mask_line(sample)[:240])
        if message and message not in e["messages"] and len(e["messages"]) < 3:
            e["messages"].append(message[:200])

    def find(self, severity, fid, title, explain, fixes, evidence=None):
        for f in self.findings:
            if f["id"] == fid and f["title"] == title:
                if evidence and evidence not in f["evidence"]:
                    f["evidence"].append(evidence)
                return
        self.findings.append({"severity": severity, "id": fid, "title": title, "explanation": explain,
                              "fixes": fixes, "evidence": [evidence] if evidence else []})


# ---------------------------------------------------------------- reading files

def read_text(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except (IOError, OSError) as e:
        raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
    return data


def load_json(text):
    text = text.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except ValueError:
            return None
    return items or None


def handle_file(rep, path):
    data = read_text(path)
    name = os.path.basename(path)
    if data[:8] == b"bplist00":
        try:
            obj = plistlib.loads(data)
        except Exception:
            raise InputError("%s: binary plist that cannot be read" % path)
        return handle_plist(rep, obj, name)
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    stripped = text.lstrip()
    if stripped.startswith("<"):
        if "<manifest" in text:
            return handle_manifest(rep, text, name)
        if "<plist" in text or "<!DOCTYPE plist" in text:
            try:
                obj = plistlib.loads(text.encode("utf-8"))
            except Exception:
                raise InputError("%s: XML plist that cannot be parsed" % path)
            return handle_plist(rep, obj, name)
    if re.search(r"\bcurl\b", text) and ("push.apple.com" in text or "fcm.googleapis.com" in text):
        handled = handle_curl(rep, text, name)
        # A file can hold the curl command and the response under it; the response belongs to the URL's token.
        tok_m = re.search(r"/3/device/([0-9A-Za-z_:\-]+)", text)
        rest = handle_log(rep, text, name, default_token=tok_m.group(1) if tok_m else None)
        return handled or rest
    obj = load_json(text)
    if obj is not None:
        if handle_json(rep, obj, name):
            return "json"
    kind = handle_log(rep, text, name)
    if kind:
        return kind
    raise InputError("%s: not recognised. Expected an FCM or APNs send log or error response, an FCM v1 message "
                     "(JSON with \"message\"), an APNs payload or request (JSON with \"aps\", or a curl command), "
                     "AndroidManifest.xml, google-services.json, or an iOS .entitlements / Info.plist." % path)


def handle_json(rep, obj, name):
    if isinstance(obj, list):
        hit = False
        for o in obj:
            if isinstance(o, (dict, list)):
                hit = handle_json(rep, o, name) or hit
        return hit
    if not isinstance(obj, dict):
        return False
    if "project_info" in obj and "client" in obj:
        handle_google_services(rep, obj, name)
        return True
    if "message" in obj and isinstance(obj["message"], dict):
        check_fcm_message(rep, obj["message"], name)
        return True
    if "headers" in obj and "payload" in obj and isinstance(obj["payload"], dict):
        check_apns_request(rep, obj.get("headers") or {}, obj["payload"], name, obj.get("host") or obj.get("url"),
                           obj.get("token") or obj.get("device_token"))
        if "response" in obj:
            handle_json(rep, obj["response"], name)
        return True
    if "aps" in obj and isinstance(obj["aps"], dict):
        check_apns_request(rep, {}, obj, name, None, None)
        return True
    if "error" in obj and isinstance(obj["error"], dict) and ("status" in obj["error"] or "code" in obj["error"]):
        handle_fcm_error_obj(rep, obj["error"], name, obj.get("token"))
        return True
    if "results" in obj and ("multicast_id" in obj or "failure" in obj):
        handle_legacy_response(rep, obj, name)
        return True
    if "responses" in obj and isinstance(obj["responses"], list):
        handled = False
        tokens = obj.get("tokens") or []
        for i, r in enumerate(obj["responses"]):
            if not isinstance(r, dict):
                continue
            tok = tokens[i] if i < len(tokens) else r.get("token")
            if r.get("success"):
                rep.successes += 1
                handled = True
            elif isinstance(r.get("error"), dict):
                code = r["error"].get("code") or ""
                if code in ADMIN_SDK:
                    rep.add_error(ADMIN_SDK[code], code, "fcm", tok, sample=json.dumps(r)[:200],
                                  message=r["error"].get("message"))
                    handled = True
        return handled
    if "reason" in obj and obj["reason"] in APNS:
        tok = obj.get("token") or obj.get("device_token")
        rep.add_error(APNS[obj["reason"]], obj["reason"], "apns", tok, sample=json.dumps(obj)[:200])
        return True
    if "name" in obj and isinstance(obj["name"], str) and re.match(r"^projects/[^/]+/messages/", obj["name"]):
        rep.successes += 1
        return True
    return False


def handle_fcm_error_obj(rep, err, name, token=None, ts=None, sample=None):
    code = None
    for d in err.get("details") or []:
        if isinstance(d, dict) and d.get("errorCode"):
            code = d["errorCode"]
        if isinstance(d, dict) and d.get("reason") == "SERVICE_DISABLED":
            code = "SERVICE_DISABLED"
    status = err.get("status") or ""
    msg = err.get("message") or ""
    http = err.get("code")
    cid = classify_fcm(code, status, http, msg)
    rep.add_error(cid, code or status or str(http), "fcm", token, ts, sample or json.dumps(err)[:200], msg)


def classify_fcm(code, status, http, msg):
    if code == "SERVICE_DISABLED" or "has not been used in project" in msg or "is disabled" in msg and "API" in msg:
        return "fcm-api-disabled"
    if code in FCM_V1:
        cid = FCM_V1[code]
        if cid == "fcm-invalid-argument" and re.search(r"registration token|not a valid FCM", msg, re.I):
            return "token-invalid"
        if cid == "fcm-invalid-argument" and re.search(r"too big|exceeds.*(limit|size)|payload size", msg, re.I):
            return "payload-too-big"
        return cid
    if status == "UNAUTHENTICATED" or http == 401:
        return "fcm-auth"
    if status == "PERMISSION_DENIED" or http == 403:
        if re.search(r"SenderId mismatch|sender id", msg, re.I):
            return "sender-mismatch"
        return "fcm-auth"
    if status == "NOT_FOUND" or http == 404:
        if re.search(r"Requested entity was not found", msg):
            return "token-unregistered"
        return "fcm-legacy-api" if "fcm/send" in msg else "token-unregistered"
    if status == "RESOURCE_EXHAUSTED" or http == 429:
        return "fcm-quota"
    if status in ("UNAVAILABLE", "INTERNAL") or http in (500, 503):
        return "fcm-unavailable"
    if status == "INVALID_ARGUMENT" or http == 400:
        if re.search(r"registration token|not a valid FCM", msg, re.I):
            return "token-invalid"
        return "fcm-invalid-argument"
    return "unknown"


def handle_legacy_response(rep, obj, name):
    rep.legacy_seen.append(name)
    for r in obj.get("results") or []:
        if not isinstance(r, dict):
            continue
        if "error" in r:
            code = r["error"]
            rep.add_error(LEGACY.get(code, "unknown"), code, "fcm", r.get("registration_id") or r.get("token"),
                          sample=json.dumps(r)[:200])
        elif "message_id" in r:
            rep.successes += 1


LOG_PATTERNS = [
    ("admin", re.compile(r"\b(messaging/[a-z\-]+)\b")),
    ("fcmv1", re.compile(r"\"?errorCode\"?\s*[:=]\s*\"?([A-Z_]+)\"?")),
    ("fcmv1", re.compile(r"\b(UNREGISTERED|SENDER_ID_MISMATCH|THIRD_PARTY_AUTH_ERROR|QUOTA_EXCEEDED|"
                         r"UNSPECIFIED_ERROR|SERVICE_DISABLED)\b")),
    ("status", re.compile(r"\"?status\"?\s*[:=]\s*\"?(INVALID_ARGUMENT|UNAUTHENTICATED|PERMISSION_DENIED|"
                          r"NOT_FOUND|RESOURCE_EXHAUSTED|UNAVAILABLE|INTERNAL)\"?")),
    ("apns", re.compile(r"\"?reason\"?\s*[:=]\s*\"?([A-Z][A-Za-z]+)\"?")),
    ("legacy", re.compile(r"\"?error\"?\s*[:=]\s*\"?(NotRegistered|InvalidRegistration|MissingRegistration|"
                          r"MismatchSenderId|MessageTooBig|InvalidDataKey|InvalidTtl|InvalidPackageName|"
                          r"DeviceMessageRateExceeded|TopicsMessageRateExceeded|InvalidApnsCredential)\"?")),
    ("apns-bare", re.compile(r"\b(" + "|".join(sorted(k for k in APNS if k not in APNS_AMBIGUOUS)) + r")\b")),
]
FCM_SUCCESS_RE = re.compile(r"projects/[a-z0-9\-]+/messages/[0-9A-Za-z:%_\-]+")
APNS_SUCCESS_RE = re.compile(r"(?:\b:?status\b\W{0,3}200\b|\bHTTP/2 200\b).{0,80}apns-id|apns-id.{0,80}\b200\b", re.I)
HTTP_STATUS_RE = re.compile(r"(?:\bstatus(?:Code)?\b|\bHTTP/[12](?:\.\d)?)\W{0,3}(\d{3})\b", re.I)


def line_token(line):
    m = FCM_TOKEN_RE.search(line) or LONG_TOKEN_RE.search(line)
    if m:
        return m.group(1)
    m = APNS_TOKEN_RE.search(line)
    return m.group(1) if m else None


def handle_log(rep, text, name, default_token=None):
    found = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        for m in PROJECT_URL_RE.finditer(line):
            rep.project_ids.add(m.group(1))
        for m in APNS_HOST_RE.finditer(line):
            rep.apns_hosts.add("sandbox" if m.group(1) else "production")
        if "fcm.googleapis.com/fcm/send" in line or "key=AAAA" in line or re.search(r"\bgcm-http\b", line):
            if name not in rep.legacy_seen:
                rep.legacy_seen.append(name)
            found = True
        ts_m = TS_RE.search(line)
        ts = ts_m.group(1).replace(" ", "T") if ts_m else None
        token = line_token(line) or default_token
        # JSON on the line: parse it properly first.
        jstart = line.find("{")
        if jstart >= 0:
            try:
                obj = json.loads(line[jstart:])
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                if isinstance(obj.get("error"), dict) and ("status" in obj["error"] or "details" in obj["error"]):
                    handle_fcm_error_obj(rep, obj["error"], name, token, ts, line)
                    found = True
                    continue
                if "reason" in obj and obj["reason"] in APNS:
                    rep.add_error(APNS[obj["reason"]], obj["reason"], "apns", token, ts, line)
                    found = True
                    continue
                if "results" in obj and ("multicast_id" in obj or "failure" in obj):
                    handle_legacy_response(rep, obj, name)
                    found = True
                    continue
        if FCM_SUCCESS_RE.search(line) and not re.search(r"error|fail", line, re.I):
            rep.successes += 1
            found = True
            continue
        if APNS_SUCCESS_RE.search(line) and not re.search(r"reason|error|fail", line, re.I):
            rep.successes += 1
            found = True
            continue
        hit = classify_line(rep, line, token, ts)
        found = found or hit
    return "log" if found else None


def classify_line(rep, line, token, ts):
    for kind, rx in LOG_PATTERNS:
        m = rx.search(line)
        if not m:
            continue
        code = m.group(1)
        if kind == "admin":
            if code in ADMIN_SDK:
                rep.add_error(ADMIN_SDK[code], code, "fcm", token, ts, line)
                return True
            continue
        if kind == "fcmv1":
            status_m = LOG_PATTERNS[3][1].search(line)
            http_m = HTTP_STATUS_RE.search(line)
            cid = classify_fcm(code, status_m.group(1) if status_m else "",
                               int(http_m.group(1)) if http_m else None, line)
            rep.add_error(cid, code, "fcm", token, ts, line)
            return True
        if kind == "status":
            if not re.search(r"fcm|firebase|messaging|googleapis|push", line, re.I):
                continue
            http_m = HTTP_STATUS_RE.search(line)
            cid = classify_fcm(None, code, int(http_m.group(1)) if http_m else None, line)
            rep.add_error(cid, code, "fcm", token, ts, line)
            return True
        if kind == "apns":
            if code in APNS:
                rep.add_error(APNS[code], code, "apns", token, ts, line)
                return True
            continue
        if kind == "legacy":
            rep.add_error(LEGACY[code], code, "fcm", token, ts, line)
            if "(legacy)" not in rep.legacy_seen:
                rep.legacy_seen.append("(legacy)")
            return True
        if kind == "apns-bare":
            rep.add_error(APNS[code], code, "apns", token, ts, line)
            return True
    # Ambiguous APNs words only with APNs context (status code or apns host / apns-id on the line).
    if re.search(r"apns|push\.apple\.com|apns-id", line, re.I):
        for word in APNS_AMBIGUOUS:
            if re.search(r"\b%s\b" % word, line):
                rep.add_error(APNS[word], word, "apns", token, ts, line)
                return True
    if re.search(r"fcm|firebase", line, re.I):
        http_m = HTTP_STATUS_RE.search(line)
        if http_m and http_m.group(1) in ("401", "403") and re.search(r"auth|credential|token|permission", line, re.I):
            rep.add_error("fcm-auth", "HTTP " + http_m.group(1), "fcm", token, ts, line)
            return True
    return False


# ---------------------------------------------------------------- request checks

def jsize(obj):
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def check_fcm_message(rep, msg, name):
    where = "%s (FCM v1 message)" % name
    targets = [k for k in ("token", "topic", "condition") if msg.get(k)]
    if len(targets) != 1:
        rep.find("error", "fcm-target", "FCM message needs exactly one of token, topic or condition",
                 "The message has %s." % (", ".join(targets) if targets else "none of them"),
                 ["Set one target per message; to reach many devices send one request per token (or use the Admin "
                  "SDK's sendEach) or a topic."], where)
    tok = msg.get("token")
    if tok:
        if token_kind(tok) == "apns":
            rep.find("error", "token-kind", "An APNs device token is used as the FCM token",
                     "The token is 64 hex characters, which is an APNs device token. FCM needs the FCM "
                     "registration token; FCM answers INVALID_ARGUMENT (not a valid FCM registration token).",
                     CAUSES["token-invalid"]["fixes"][1:2], "%s: token %s" % (where, mask(tok)))
        elif re.search(r"^\s|\s$|^\"|\"$", tok):
            rep.find("error", "token-format", "Token has spaces or quotes around it",
                     "Whitespace or quote characters are sent as part of the token.",
                     ["Trim the token before storing and before sending."], where)
    size = jsize(msg)
    if size > PAYLOAD_LIMIT:
        rep.find("error", "payload-size", "Message is %d bytes, over the 4096-byte limit" % size,
                 CAUSES["payload-too-big"]["explain"], CAUSES["payload-too-big"]["fixes"], where)
    data = msg.get("data")
    if isinstance(data, dict):
        bad = [k for k, v in data.items() if not isinstance(v, str)]
        if bad:
            rep.find("error", "data-types", "data values must be strings",
                     "FCM v1 only accepts string values in data; %s %s not a string, so FCM answers "
                     "INVALID_ARGUMENT." % (", ".join(sorted(bad)), "is" if len(bad) == 1 else "are"),
                     ["Convert numbers and booleans to strings (\"qty\": \"2\") and JSON-encode nested objects "
                      "(\"order\": \"{\\\"id\\\":7}\"); parse them in the app."], where)
        reserved = [k for k in data if k in ("from", "message_type") or k.startswith("google")
                    or k.startswith("gcm")]
        if reserved:
            rep.find("error", "data-reserved", "Reserved key in data",
                     "%s cannot be used as data keys (\"from\", \"message_type\" and keys starting with google or "
                     "gcm are reserved)." % ", ".join(sorted(reserved)),
                     ["Rename the key, for example \"from\" -> \"sender\"."], where)
    android = msg.get("android") or {}
    apns = msg.get("apns") or {}
    has_notification = bool(msg.get("notification") or android.get("notification"))
    ttl = android.get("ttl")
    if ttl is not None and not re.match(r"^\d+(?:\.\d{1,9})?s$", str(ttl)):
        rep.find("error", "ttl", "android.ttl must be a duration string like \"3600s\"",
                 "ttl is %r. FCM v1 expects seconds with an s suffix." % (ttl,),
                 ["Use \"ttl\": \"86400s\" (one day) or \"0s\" for now-or-never."], where)
    prio = str(android.get("priority") or "").lower()
    if not has_notification and data and prio != "high" and (android or tok or msg.get("topic")):
        rep.find("warning", "android-priority", "Data-only message without android.priority high",
                 "Data-only messages default to normal priority, which Android delays while the phone is idle "
                 "(Doze) - they can arrive minutes or hours late. Data-only messages are also never shown by "
                 "the system: your onMessageReceived must build the notification.",
                 ["Set \"android\": {\"priority\": \"high\"} for messages the user must see now, and show a "
                  "notification from onMessageReceived (Android throttles high priority that never shows one).",
                  "Or add a notification block so the system shows it when the app is in the background."], where)
    if has_notification and data:
        rep.find("info", "notification-and-data", "notification + data: onMessageReceived is not called in the "
                 "background",
                 "When the app is in the background, Android shows the notification itself and delivers data only "
                 "as extras of the launch intent when the user taps it; iOS shows it without running your code.",
                 ["Read the data from the launch intent extras (Android) or the notification response (iOS); "
                  "send data-only messages if the app must run code on arrival."], where)
    an = android.get("notification") or {}
    if (has_notification or an) and not an.get("channel_id"):
        rep.find("info", "channel", "No android.notification.channel_id",
                 "On Android 8+ the notification goes to the channel named in the manifest meta-data "
                 "com.google.firebase.messaging.default_notification_channel_id, or to a fallback channel "
                 "(\"Miscellaneous\") that the user may have muted and that has default importance.",
                 ["Create your channels at app start and set android.notification.channel_id, or set the default "
                  "channel meta-data in AndroidManifest.xml."], where)
    image = (msg.get("notification") or {}).get("image") or (apns.get("fcm_options") or {}).get("image")
    payload = apns.get("payload") or {}
    aps = payload.get("aps") or {}
    if image and aps.get("mutable-content") != 1:
        rep.find("warning", "ios-image", "Image will not show on iOS without mutable-content",
                 "iOS only shows images through a Notification Service Extension, which runs only when "
                 "aps.mutable-content is 1.",
                 ["Add \"apns\": {\"payload\": {\"aps\": {\"mutable-content\": 1}}} and a Notification Service "
                  "Extension that calls FIRMessagingExtensionHelper (Firebase) to download the image."], where)
    if apns:
        check_apns_request(rep, apns.get("headers") or {}, payload or {}, name, None, None, via_fcm=True,
                           has_alert=bool(msg.get("notification")))


def check_apns_request(rep, headers, payload, name, host, token, via_fcm=False, has_alert=False):
    where = "%s (%s)" % (name, "apns block of the FCM message" if via_fcm else "APNs request")
    h = dict((str(k).lower(), str(v)) for k, v in (headers or {}).items())
    aps = payload.get("aps") if isinstance(payload, dict) else None
    aps = aps if isinstance(aps, dict) else {}
    alert = bool(aps.get("alert")) or has_alert
    ca = aps.get("content-available")
    push_type = h.get("apns-push-type")
    priority = h.get("apns-priority")
    if ca is not None:
        rep.payload_background = True
        if ca != 1:
            rep.find("warning", "content-available", "aps.content-available must be the number 1",
                     "content-available is %r. APNs and iOS only treat the integer 1 as a background push."
                     % (ca,), ["Send \"content-available\": 1."], where)
    if ca == 1 and not alert:
        if priority and priority != "5":
            rep.find("error", "background-priority", "Background push sent with apns-priority %s" % priority,
                     "A content-available push without an alert must use priority 5. Priority 10 for a "
                     "background push is rejected or not delivered.",
                     ["Set apns-priority: 5 and apns-push-type: background for silent pushes; expect iOS to "
                      "throttle them (a few per hour) and to drop them when the user force-quit the app."], where)
        if push_type and push_type != "background":
            rep.find("error", "push-type", "apns-push-type is %s for a silent push" % push_type,
                     "A push with only content-available must use apns-push-type background.",
                     ["Set apns-push-type: background and apns-priority: 5."], where)
        if not via_fcm and not push_type:
            rep.find("warning", "push-type-missing", "apns-push-type header missing",
                     "Required for watchOS and recommended for iOS 13+; without it a silent push may not be "
                     "delivered.", ["Send apns-push-type: background for silent pushes, alert otherwise."], where)
    if alert and push_type == "background":
        rep.find("error", "push-type", "Alert push sent with apns-push-type background",
                 "Pushes that show an alert, sound or badge must use apns-push-type alert.",
                 ["Set apns-push-type: alert (priority 10 or 5)."], where)
    if alert and not via_fcm and not push_type:
        rep.find("warning", "push-type-missing", "apns-push-type header missing",
                 "Required for watchOS and recommended for iOS 13+.", ["Send apns-push-type: alert."], where)
    if "badge" in aps and not isinstance(aps.get("badge"), int):
        rep.find("warning", "badge", "aps.badge must be a number",
                 "badge is %r; iOS ignores a badge that is not an integer." % (aps.get("badge"),),
                 ["Send \"badge\": 3 (0 clears it)."], where)
    cid = h.get("apns-collapse-id")
    if cid and len(cid.encode("utf-8")) > 64:
        rep.find("error", "collapse-id", "apns-collapse-id over 64 bytes",
                 "APNs answers BadCollapseId.", ["Use a short ID such as order-1234."], where)
    topic = h.get("apns-topic")
    bundle = rep.opts.bundle_id
    if topic is not None:
        base = topic
        for suffix in (".voip", ".complication", ".push-type.liveactivity", ".pushkit.fileprovider"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
        if bundle and base != bundle:
            rep.find("error", "topic", "apns-topic %s does not match the bundle ID %s" % (topic, bundle),
                     CAUSES["apns-topic"]["explain"], CAUSES["apns-topic"]["fixes"], where)
        if push_type == "voip" and not topic.endswith(".voip"):
            rep.find("error", "topic-voip", "VoIP push without the .voip topic",
                     "VoIP pushes need apns-topic <bundle ID>.voip.", ["Set apns-topic: %s.voip." % base], where)
        if push_type == "liveactivity" and not topic.endswith(".push-type.liveactivity"):
            rep.find("error", "topic-liveactivity", "Live Activity push without the .push-type.liveactivity topic",
                     "Live Activity updates need apns-topic <bundle ID>.push-type.liveactivity.",
                     ["Set apns-topic: %s.push-type.liveactivity." % base], where)
    elif not via_fcm and h:
        rep.find("error", "topic-missing", "apns-topic header missing",
                 "With token-based (.p8) authentication APNs needs apns-topic and answers MissingTopic without it.",
                 ["Send apns-topic: <bundle ID>."], where)
    limit = VOIP_LIMIT if push_type == "voip" else PAYLOAD_LIMIT
    if isinstance(payload, dict) and payload and not via_fcm and jsize(payload) > limit:
        rep.find("error", "payload-size", "APNs payload is %d bytes, over the %d-byte limit" % (jsize(payload), limit),
                 CAUSES["payload-too-big"]["explain"], CAUSES["payload-too-big"]["fixes"], where)
    if host:
        m = APNS_HOST_RE.search(host)
        if m:
            rep.apns_hosts.add("sandbox" if m.group(1) else "production")
    if token:
        kind = token_kind(token)
        if kind == "fcm":
            rep.find("error", "token-kind", "An FCM token is sent to APNs",
                     "APNs only accepts the 64-hex-character device token; it answers BadDeviceToken.",
                     ["Send the APNs device token from didRegisterForRemoteNotificationsWithDeviceToken, or send "
                      "through FCM with the FCM token."], "%s: token %s" % (where, mask(token)))
    auth = h.get("authorization", "")
    if auth.lower().startswith("bearer "):
        check_jwt(rep, auth.split(None, 1)[1].strip(), where)


def b64json(part):
    part += "=" * (-len(part) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(part.encode("ascii")).decode("utf-8"))
    except Exception:
        return None


def check_jwt(rep, jwt, where):
    parts = jwt.split(".")
    if len(parts) != 3:
        rep.find("error", "jwt", "authorization bearer is not a JWT",
                 "APNs token auth needs a signed JWT (header.claims.signature).",
                 CAUSES["apns-provider-token"]["fixes"], where)
        return
    head, claims = b64json(parts[0]), b64json(parts[1])
    if not isinstance(head, dict) or not isinstance(claims, dict):
        rep.find("error", "jwt", "The provider JWT cannot be decoded", "Its header or claims are not base64url JSON.",
                 CAUSES["apns-provider-token"]["fixes"], where)
        return
    problems = []
    if head.get("alg") != "ES256":
        problems.append("alg is %r, must be ES256" % head.get("alg"))
    if not re.match(r"^[A-Z0-9]{10}$", str(head.get("kid", ""))):
        problems.append("kid %r is not a 10-character Key ID" % head.get("kid"))
    if not re.match(r"^[A-Z0-9]{10}$", str(claims.get("iss", ""))):
        problems.append("iss %r is not a 10-character Team ID" % claims.get("iss"))
    if not isinstance(claims.get("iat"), int):
        problems.append("iat (issued-at, unix seconds) missing")
    if problems:
        rep.find("error", "jwt", "The provider JWT is wrong: " + "; ".join(problems),
                 "APNs answers InvalidProviderToken or MissingProviderToken.", CAUSES["apns-provider-token"]["fixes"],
                 where)
    else:
        rep.find("info", "jwt-ok", "Provider JWT: Key ID %s, Team ID %s" % (head["kid"], claims["iss"]),
                 "Header and claims have the right shape. The signature cannot be checked without the key; if "
                 "APNs still says InvalidProviderToken, the key was revoked or belongs to another team.", [], where)


def handle_curl(rep, text, name):
    cmd = re.sub(r"\\\r?\n", " ", text)
    url_m = re.search(r"https://[^\s'\"]+", cmd)
    if not url_m:
        return None
    url = url_m.group(0)
    headers = {}
    for m in re.finditer(r"(?:-H|--header)\s+(['\"])(.*?)\1", cmd):
        if ":" in m.group(2):
            k, v = m.group(2).split(":", 1)
            headers[k.strip()] = v.strip()
    body = None
    m = re.search(r"(?:-d|--data(?:-raw|-binary)?|--json)\s+'(.*?)'(?=\s+-|\s+https?:|\s*$)", cmd, re.S) or \
        re.search(r"(?:-d|--data(?:-raw|-binary)?|--json)\s+\"((?:[^\"\\]|\\.)*)\"", cmd, re.S)
    if m:
        raw = m.group(1)
        try:
            body = json.loads(raw)
        except ValueError:
            try:
                body = json.loads(raw.encode("utf-8").decode("unicode_escape"))
            except Exception:
                body = None
    if "push.apple.com" in url:
        tok_m = re.search(r"/3/device/([^\s/'\"?]+)", url)
        if "--cert" in cmd or "-E " in cmd:
            rep.find("info", "cert-auth", "Certificate-based APNs authentication",
                     "The request authenticates with a TLS certificate; it works for one bundle ID and one "
                     "environment and expires yearly.", ["Consider a .p8 auth key instead."], name)
        check_apns_request(rep, headers, body if isinstance(body, dict) else {}, name, url,
                           tok_m.group(1) if tok_m else None)
        return "curl"
    if "fcm.googleapis.com" in url:
        pm = PROJECT_URL_RE.search(url)
        if pm:
            rep.project_ids.add(pm.group(1))
        if "/fcm/send" in url:
            rep.legacy_seen.append(name)
        if isinstance(body, dict) and isinstance(body.get("message"), dict):
            check_fcm_message(rep, body["message"], name)
        return "curl"
    return None


# ---------------------------------------------------------------- app setup files

def handle_google_services(rep, obj, name):
    info = obj.get("project_info") or {}
    rep.app_project = info.get("project_id")
    for c in obj.get("client") or []:
        pkg = ((c.get("client_info") or {}).get("android_client_info") or {}).get("package_name")
        if pkg:
            rep.app_packages.append(pkg)
    rep.find("info", "app-project", "App is built for Firebase project %s (sender ID %s)"
             % (rep.app_project, info.get("project_number")),
             "From %s. The server must send with credentials of this same project." % name, [], name)


ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def handle_manifest(rep, text, name):
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as e:
        raise InputError("%s: AndroidManifest.xml that cannot be parsed (%s)" % (name, e))
    perms = set(el.get(ANDROID_NS + "name") for el in root.iter("uses-permission"))
    target = None
    for el in root.iter("uses-sdk"):
        target = el.get(ANDROID_NS + "targetSdkVersion") or target
    target = int(target) if target and str(target).isdigit() else rep.opts.target_sdk
    if "android.permission.POST_NOTIFICATIONS" not in perms:
        if target and target >= 33:
            rep.find("error", "post-notifications", "POST_NOTIFICATIONS permission missing (targetSdk %d)" % target,
                     "On Android 13+ an app targeting API 33 or higher shows no notifications until it declares "
                     "and is granted POST_NOTIFICATIONS. Messages arrive (onMessageReceived runs) but nothing is "
                     "shown.",
                     ["Add <uses-permission android:name=\"android.permission.POST_NOTIFICATIONS\"/> and ask for it "
                      "at runtime (ActivityResultContracts.RequestPermission) at a sensible moment."], name)
        else:
            rep.find("warning", "post-notifications", "POST_NOTIFICATIONS permission not declared",
                     "Needed for apps that target API 33+ to show notifications on Android 13+. The targetSdk is "
                     "not in this manifest (it is usually in build.gradle); pass --target-sdk to check.",
                     ["Declare POST_NOTIFICATIONS and request it at runtime once targetSdk is 33 or higher."], name)
    metas = dict((el.get(ANDROID_NS + "name"), el.get(ANDROID_NS + "value") or el.get(ANDROID_NS + "resource"))
                 for el in root.iter("meta-data"))
    if "com.google.firebase.messaging.default_notification_channel_id" not in metas:
        rep.find("info", "default-channel", "No default notification channel in the manifest",
                 "Messages without android.notification.channel_id go to FCM's fallback channel.",
                 ["Add <meta-data android:name=\"com.google.firebase.messaging.default_notification_channel_id\" "
                  "android:value=\"@string/default_channel_id\"/> and create that channel at app start."], name)
    services = []
    for svc in root.iter("service"):
        actions = [a.get(ANDROID_NS + "name") for a in svc.iter("action")]
        if "com.google.firebase.MESSAGING_EVENT" in actions:
            services.append(svc)
            if svc.get(ANDROID_NS + "exported") == "true":
                rep.find("warning", "service-exported", "Messaging service is exported",
                         "%s has android:exported=\"true\"; any app could send it fake messages."
                         % svc.get(ANDROID_NS + "name"),
                         ["Set android:exported=\"false\" on the FirebaseMessagingService."], name)
    if not services:
        rep.find("info", "no-service", "No FirebaseMessagingService with MESSAGING_EVENT in this manifest",
                 "Without one, data messages and foreground notifications are not handled by your code, and "
                 "onNewToken is never called. (The library manifest adds a default service, so notifications "
                 "still show in the background.)",
                 ["Declare your FirebaseMessagingService subclass with the com.google.firebase.MESSAGING_EVENT "
                  "intent-filter and exported=\"false\"."], name)
    return "manifest"


def handle_plist(rep, obj, name):
    if not isinstance(obj, dict):
        raise InputError("%s: plist without a dictionary at the top" % name)
    hit = False
    if "aps-environment" in obj or name.endswith(".entitlements"):
        hit = True
        env = obj.get("aps-environment")
        rep.aps_environment = env
        if not env:
            rep.find("error", "aps-environment", "No aps-environment entitlement",
                     "The Push Notifications capability is off, so registerForRemoteNotifications fails "
                     "(\"no valid aps-environment entitlement string found\") and the app never gets a token.",
                     ["Xcode > target > Signing & Capabilities > + Capability > Push Notifications, and use a "
                      "provisioning profile that includes it."], name)
        else:
            rep.find("info", "aps-env", "aps-environment is %s" % env,
                     "Builds signed with this entitlement get %s tokens. Xcode debug builds use development; "
                     "TestFlight and App Store builds are re-signed with production."
                     % ("sandbox" if env == "development" else "production"), [], name)
    if "UIBackgroundModes" in obj or "CFBundleIdentifier" in obj or "FirebaseAppDelegateProxyEnabled" in obj:
        hit = True
        rep.background_modes = list(obj.get("UIBackgroundModes") or [])
        if obj.get("FirebaseAppDelegateProxyEnabled") is False:
            rep.find("warning", "swizzling-off", "FirebaseAppDelegateProxyEnabled is NO",
                     "Method swizzling is off, so Firebase does not see the APNs token on its own; without "
                     "Messaging.messaging().apnsToken = deviceToken in your AppDelegate, iOS FCM tokens never "
                     "receive pushes (FCM answers UNREGISTERED or THIRD_PARTY_AUTH_ERROR).",
                     ["In application(_:didRegisterForRemoteNotificationsWithDeviceToken:) set "
                      "Messaging.messaging().apnsToken = deviceToken."], name)
    if "PROJECT_ID" in obj and "GCM_SENDER_ID" in obj:
        hit = True
        rep.app_project = obj.get("PROJECT_ID")
        rep.find("info", "app-project", "iOS app is built for Firebase project %s (sender ID %s)"
                 % (obj.get("PROJECT_ID"), obj.get("GCM_SENDER_ID")),
                 "From %s. The server must send with credentials of this same project." % name, [], name)
    if not hit:
        raise InputError("%s: plist without push settings (aps-environment, UIBackgroundModes or Firebase keys)"
                         % name)
    return "plist"


# ---------------------------------------------------------------- cross checks and output

def cross_checks(rep):
    if rep.legacy_seen:
        names = [n for n in rep.legacy_seen if n != "(legacy)"]
        rep.find("error", "fcm-legacy-api", CAUSES["fcm-legacy-api"]["title"], CAUSES["fcm-legacy-api"]["explain"],
                 CAUSES["fcm-legacy-api"]["fixes"], ", ".join(names) if names else "legacy error codes in the log")
    if rep.app_project and rep.project_ids and rep.app_project not in rep.project_ids:
        rep.find("error", "project-mismatch", "Server sends with project %s but the app is built for %s"
                 % (", ".join(sorted(rep.project_ids)), rep.app_project),
                 CAUSES["sender-mismatch"]["explain"], CAUSES["sender-mismatch"]["fixes"])
    if rep.opts.project_id and rep.app_project and rep.opts.project_id != rep.app_project:
        rep.find("error", "project-mismatch", "--project-id %s differs from the app's project %s"
                 % (rep.opts.project_id, rep.app_project),
                 CAUSES["sender-mismatch"]["explain"], CAUSES["sender-mismatch"]["fixes"])
    env = rep.opts.environment
    if rep.aps_environment and rep.apns_hosts:
        want = "sandbox" if rep.aps_environment == "development" else "production"
        other = [h for h in rep.apns_hosts if h != want]
        if other:
            rep.find("error", "env-mismatch", "Build is %s but pushes go to the %s APNs host"
                     % (rep.aps_environment, other[0]),
                     "Tokens from a %s build only work on %s. APNs answers BadDeviceToken."
                     % (rep.aps_environment, "api.sandbox.push.apple.com" if want == "sandbox"
                        else "api.push.apple.com"),
                     CAUSES["apns-bad-device-token"]["fixes"])
    if env and rep.apns_hosts and env not in rep.apns_hosts:
        rep.find("error", "env-mismatch", "--environment %s but requests go to the %s host"
                 % (env, ", ".join(sorted(rep.apns_hosts))),
                 "APNs answers BadDeviceToken when the token's environment and the host differ.",
                 CAUSES["apns-bad-device-token"]["fixes"])
    if rep.payload_background and rep.background_modes is not None and "remote-notification" not in \
            rep.background_modes:
        rep.find("error", "background-mode", "Silent pushes are sent but UIBackgroundModes lacks remote-notification",
                 "Without the remote-notification background mode iOS does not wake the app for content-available "
                 "pushes.",
                 ["Xcode > Signing & Capabilities > Background Modes > Remote notifications (adds "
                  "remote-notification to UIBackgroundModes)."])
    # FCM errors on APNs-shaped tokens: the iOS app registers the APNs token instead of the FCM token.
    bad = [t for t in rep.apns_tokens_seen
           if any(c in ("token-invalid", "fcm-invalid-argument") for c in rep.attempt_codes.get(t, []))
           and any(p == "fcm" for p in _platforms_for(rep, t))]
    if bad:
        rep.find("error", "token-kind", "APNs device tokens stored as FCM tokens",
                 "%d token(s) rejected by FCM are 64-hex APNs device tokens. The iOS app saves the APNs token "
                 "instead of the FCM registration token." % len(bad),
                 CAUSES["token-invalid"]["fixes"][1:2], ", ".join(mask(t) for t in bad[:5]))
    repeats = [(t, n) for t, n in ((t, sum(1 for c in cs if c == "token-unregistered"))
                                    for t, cs in rep.attempt_codes.items()) if n > 1]
    if repeats:
        rep.find("warning", "dead-token-resend", "The same dead tokens are sent to again",
                 "%d token(s) got the unregistered error more than once, so the server keeps them after the first "
                 "failure. That wastes quota and, with APNs, can look like abuse." % len(repeats),
                 ["Delete a token as soon as FCM says UNREGISTERED or APNs says 410 Unregistered / BadDeviceToken "
                  "from the matching environment."],
                 ", ".join("%s x%d" % (mask(t), n) for t, n in sorted(repeats, key=lambda x: -x[1])[:5]))


def _platforms_for(rep, token):
    out = set()
    for cid, e in rep.errors.items():
        if token in e["tokens"]:
            out |= e["platforms"]
    return out


def build_result(rep):
    errs = []
    for cid, e in rep.errors.items():
        c = CAUSES[cid]
        errs.append(OrderedDict([
            ("id", cid), ("severity", c["severity"]), ("title", c["title"]), ("count", e["count"]),
            ("codes", e["codes"]), ("platforms", sorted(e["platforms"])),
            ("tokens", len(e["tokens"])), ("token_samples", [mask(t) for t in list(e["tokens"])[:5]]),
            ("first", e["first"]), ("last", e["last"]), ("action", c["action"]),
            ("explanation", c["explain"]), ("fixes", c["fixes"]), ("messages", e["messages"]),
            ("samples", e["samples"]),
        ]))
    errs.sort(key=lambda x: (SEVERITY_ORDER[x["severity"]], -x["count"]))
    finds = sorted(rep.findings, key=lambda f: SEVERITY_ORDER[f["severity"]])
    total_fail = sum(e["count"] for e in errs)
    n_err = sum(1 for e in errs if e["severity"] == "error") + sum(1 for f in finds if f["severity"] == "error")
    n_warn = sum(1 for e in errs if e["severity"] == "warning") + sum(1 for f in finds if f["severity"] == "warning")
    if n_err:
        verdict = "%d problem(s) stop pushes from being delivered; fix the errors first." % n_err
    elif n_warn:
        verdict = "No blocking problem; %d warning(s) explain lost or late pushes." % n_warn
    else:
        verdict = "No problem found in the files given."
    return OrderedDict([
        ("tool", "push-notification-doctor"), ("version", VERSION), ("files", rep.files), ("verdict", verdict),
        ("sends", OrderedDict([("succeeded", rep.successes), ("failed", total_fail)])),
        ("errors", errs), ("findings", finds),
    ])


def mask_line(line):
    line = FCM_TOKEN_RE.sub(lambda m: mask(m.group(1)), line)
    line = APNS_TOKEN_RE.sub(lambda m: mask(m.group(1)), line)
    line = LONG_TOKEN_RE.sub(lambda m: mask(m.group(1)), line)
    line = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9_\-.]{20,}", r"\1<jwt>", line)
    return line


def to_markdown(res):
    out = ["# Push Notification Doctor", "", "**Verdict:** " + res["verdict"], ""]
    s = res["sends"]
    if s["succeeded"] or s["failed"]:
        total = s["succeeded"] + s["failed"]
        out.append("Sends in the logs: %d succeeded, %d failed (%.0f%% failed)." % (
            s["succeeded"], s["failed"], 100.0 * s["failed"] / total if total else 0))
        out.append("")
    if res["errors"]:
        out += ["## Send errors by cause", "", "| Severity | Cause | Count | Tokens | Codes | What to do |",
                "|---|---|---|---|---|---|"]
        for e in res["errors"]:
            codes = ", ".join("%s x%d" % (k, v) for k, v in e["codes"].items())
            out.append("| %s | %s | %d | %d | %s | %s |" % (e["severity"], e["title"], e["count"], e["tokens"],
                                                         codes, e["action"]))
        out.append("")
        for e in res["errors"]:
            out += ["### %s" % e["title"], "", e["explanation"], ""]
            if e["first"]:
                out.append("Seen from %s to %s." % (e["first"], e["last"]))
            if e["token_samples"]:
                out.append("Tokens: " + ", ".join(e["token_samples"]))
            for m in e["messages"]:
                out.append("Message: `%s`" % m)
            for smp in e["samples"][:2]:
                out.append("    " + smp)
            out += [""] + ["- " + f for f in e["fixes"]] + [""]
    if res["findings"]:
        out += ["## Request and setup checks", ""]
        for f in res["findings"]:
            out += ["### [%s] %s" % (f["severity"], f["title"]), "", f["explanation"], ""]
            for ev in f["evidence"]:
                out.append("Where: " + ev)
            if f["evidence"]:
                out.append("")
            for fx in f["fixes"]:
                out.append("- " + fx)
            if f["fixes"]:
                out.append("")
    if not res["errors"] and not res["findings"]:
        out += ["Nothing to report. If pushes still do not arrive, add the server's send log (with the error "
                "responses) and the app's manifest or entitlements.", ""]
    return "\n".join(out).rstrip() + "\n"


def analyse(paths, opts):
    rep = Report(opts)
    for p in paths:
        kind = handle_file(rep, p)
        rep.files.append(OrderedDict([("file", os.path.basename(p)), ("read_as", kind or "log")]))
    cross_checks(rep)
    return build_result(rep)


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Find why FCM or APNs push notifications fail or never show up.")
    ap.add_argument("files", nargs="+", help="send logs, error responses, FCM/APNs request JSON or curl, "
                    "AndroidManifest.xml, google-services.json, .entitlements, Info.plist")
    ap.add_argument("--bundle-id", help="iOS bundle ID, to check apns-topic")
    ap.add_argument("--project-id", help="Firebase project ID the server sends with")
    ap.add_argument("--environment", choices=["sandbox", "production"], help="APNs environment of the tokens")
    ap.add_argument("--target-sdk", type=int, help="Android targetSdk when the manifest does not say")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    return ap.parse_args(argv)


def main(argv=None):
    opts = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        res = analyse(opts.files, opts)
    except InputError as e:
        print("push_doctor: %s" % e, file=sys.stderr)
        return 2
    if opts.json:
        print(json.dumps(res, indent=2, default=list))
    else:
        sys.stdout.write(to_markdown(res))
    problems = any(e["severity"] in ("error", "warning") for e in res["errors"]) or \
        any(f["severity"] in ("error", "warning") for f in res["findings"])
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
