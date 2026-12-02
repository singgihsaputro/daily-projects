#!/usr/bin/env python3
"""Audit an AndroidManifest.xml for security holes, Android 12-15 crashes and Google Play policy blockers.

Checks exported components (missing android:exported, unprotected activities,
services, receivers and content providers), debuggable and testOnly builds, backups
that copy tokens, cleartext traffic and user-trusted CAs in the network security
config, foreground-service types and their permissions (Android 14), notification
permission (Android 13), deep links without App Link verification, the Play target
API level, and permissions that need a Play Console declaration.

Usage:
    python3 manifest_audit.py AndroidManifest.xml [--res app/src/main/res] [--gradle app/build.gradle.kts]
                              [--target-sdk 34] [--play-target 35] [--json]

Use the merged manifest (app/build/intermediates/merged_manifests/<variant>/...) for the
full picture. Standard library only; reads the files and writes a report to stdout.
Exit code 1 when it finds errors or warnings, 2 when the file isn't a manifest.
"""
import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

NS = "{http://schemas.android.com/apk/res/android}"
COMPONENTS = ("activity", "activity-alias", "service", "receiver", "provider")

# Foreground service type -> permission required when targeting Android 14 (API 34)+.
FGS_PERMISSION = {
    "camera": "FOREGROUND_SERVICE_CAMERA", "connectedDevice": "FOREGROUND_SERVICE_CONNECTED_DEVICE",
    "dataSync": "FOREGROUND_SERVICE_DATA_SYNC", "health": "FOREGROUND_SERVICE_HEALTH",
    "location": "FOREGROUND_SERVICE_LOCATION", "mediaPlayback": "FOREGROUND_SERVICE_MEDIA_PLAYBACK",
    "mediaProjection": "FOREGROUND_SERVICE_MEDIA_PROJECTION", "microphone": "FOREGROUND_SERVICE_MICROPHONE",
    "phoneCall": "FOREGROUND_SERVICE_PHONE_CALL", "remoteMessaging": "FOREGROUND_SERVICE_REMOTE_MESSAGING",
    "specialUse": "FOREGROUND_SERVICE_SPECIAL_USE", "systemExempted": "FOREGROUND_SERVICE_SYSTEM_EXEMPTED",
}

# Permissions Google Play restricts: (permissions, severity, what Play requires).
PLAY_POLICY = [
    (("READ_SMS", "RECEIVE_SMS", "SEND_SMS", "RECEIVE_MMS", "RECEIVE_WAP_PUSH", "READ_CALL_LOG", "WRITE_CALL_LOG",
      "PROCESS_OUTGOING_CALLS"), "warning",
     "SMS and Call Log permissions: allowed only for the default SMS/phone/assistant app or a listed exception, with "
     "a Permissions Declaration Form in Play Console. For OTP codes, use the SMS Retriever or SMS User Consent API "
     "and remove the permission."),
    (("ACCESS_BACKGROUND_LOCATION",), "warning",
     "Background location needs a Play Console declaration, an in-app prominent disclosure before the prompt, and "
     "a video of the feature. Most apps only need location while in use."),
    (("QUERY_ALL_PACKAGES",), "warning",
     "Seeing all installed apps needs a Play declaration of a core need. Declare the specific packages or intents "
     "you query in <queries> instead."),
    (("MANAGE_EXTERNAL_STORAGE",), "warning",
     "All-files access needs a Play declaration (file managers, backup, antivirus and similar). Use the Storage "
     "Access Framework or MediaStore instead."),
    (("REQUEST_INSTALL_PACKAGES",), "warning",
     "Installing other packages needs a Play declaration of a core purpose."),
    (("READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO"), "warning",
     "Play's photo and video permissions policy: only apps whose core function needs broad access to photos or "
     "videos may request these. Others must use the Android photo picker and remove the permissions."),
    (("USE_FULL_SCREEN_INTENT",), "warning",
     "From Android 14, full-screen intents are only granted by default to calling and alarm apps; Play asks other "
     "apps to declare their use. Check NotificationManager.canUseFullScreenIntent()."),
    (("USE_EXACT_ALARM",), "warning",
     "USE_EXACT_ALARM is only for alarm clock and calendar apps under Play policy. Other apps should use "
     "SCHEDULE_EXACT_ALARM (user-granted) or inexact alarms / WorkManager."),
    (("SCHEDULE_EXACT_ALARM",), "info",
     "On Android 14+ SCHEDULE_EXACT_ALARM is denied by default for new installs: check "
     "AlarmManager.canScheduleExactAlarms() before setting exact alarms."),
    (("FOREGROUND_SERVICE_SPECIAL_USE",), "info",
     "specialUse foreground services need a Play Console declaration describing the use."),
    (("SYSTEM_ALERT_WINDOW",), "info", "Drawing over other apps is a sensitive permission; make sure it's needed."),
    (("READ_PHONE_STATE",), "info",
     "READ_PHONE_STATE is a dangerous permission and no longer gives device identifiers; remove it if it was only "
     "for an ID."),
]


def attr(el, name):
    return el.get(NS + name)


def full_name(name, package):
    if not name:
        return "?"
    if name.startswith("."):
        return (package or "") + name
    if "." not in name and package:
        return package + "." + name
    return name


class Audit:
    def __init__(self):
        self.findings = []

    def add(self, severity, check, title, items, fix, snippet=None):
        self.findings.append({"severity": severity, "check": check, "title": title, "items": items,
                              "fix": fix, "snippet": snippet})


def read_gradle(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    out = {}
    for key, rx in (("targetSdk", r"targetSdk(?:Version)?\s*[=(]?\s*(\d+)"),
                    ("minSdk", r"minSdk(?:Version)?\s*[=(]?\s*(\d+)"),
                    ("package", r"(?:applicationId|namespace)\s*[=(]?\s*[\"']([\w.]+)[\"']")):
        m = re.search(rx, text)
        if m:
            out[key] = int(m.group(1)) if key != "package" else m.group(1)
    return out


def intent_filters(el):
    out = []
    for f in el.findall("intent-filter"):
        actions = {attr(a, "name") for a in f.findall("action")}
        cats = {attr(c, "name") for c in f.findall("category")}
        data = [{k: attr(d, k) for k in ("scheme", "host", "pathPrefix", "path", "pathPattern") if attr(d, k)}
                for d in f.findall("data")]
        out.append({"actions": actions, "categories": cats, "data": data, "autoVerify": attr(f, "autoVerify") == "true"})
    return out


def audit(manifest_path, res_dir=None, gradle=None, target_sdk=None, play_target=35):
    tree = ET.parse(manifest_path)
    root = tree.getroot()
    if root.tag != "manifest":
        raise ValueError("the root element is <%s>, not <manifest>" % root.tag)
    app = root.find("application")
    info = {"package": root.get("package"), "targetSdk": None, "minSdk": None, "merged": False, "source": {}}
    uses_sdk = root.find("uses-sdk")
    if uses_sdk is not None:
        info["targetSdk"] = int(attr(uses_sdk, "targetSdkVersion")) if attr(uses_sdk, "targetSdkVersion") else None
        info["minSdk"] = int(attr(uses_sdk, "minSdkVersion")) if attr(uses_sdk, "minSdkVersion") else None
        info["merged"] = True
    if gradle:
        g = read_gradle(gradle)
        for k in ("targetSdk", "minSdk"):
            if info[k] is None and g.get(k):
                info[k], info["source"][k] = g[k], "build.gradle"
        if not info["package"] and g.get("package"):
            info["package"] = g["package"]
    if target_sdk:
        info["targetSdk"], info["source"]["targetSdk"] = target_sdk, "--target-sdk"
    target = info["targetSdk"]
    a = Audit()
    warnings = []
    if not info["merged"] and "merged_manifest" not in manifest_path.replace("\\", "/"):
        warnings.append("This looks like a source manifest. Libraries add components and permissions when the app is "
                        "built; for the full picture audit the merged manifest (app/build/intermediates/"
                        "merged_manifests/<variant>/ after a build, or Android Studio's Merged Manifest tab).")
    if target is None:
        warnings.append("targetSdkVersion unknown: pass --gradle app/build.gradle(.kts) or --target-sdk. Checks that "
                        "depend on it assume a current target.")
        target = play_target
    pkg = info["package"]
    perms = set()
    for p in root.findall("uses-permission") + root.findall("uses-permission-sdk-23"):
        name = attr(p, "name") or ""
        perms.add(name.replace("android.permission.", ""))
    info["permissions"] = sorted(perms)

    if app is None:
        a.add("info", "no-application", "No <application> element", [], "Nothing else to check.")
        return report(info, a, warnings)

    # Build flags.
    if attr(app, "debuggable") == "true":
        a.add("error", "debuggable", "android:debuggable=\"true\" in the manifest", ["<application>"],
              "Anyone with the APK can attach a debugger and read app data. Remove the attribute; Gradle sets it for "
              "debug builds only.")
    if attr(app, "testOnly") == "true":
        a.add("error", "test-only", "android:testOnly=\"true\"", ["<application>"],
              "Play rejects test-only builds and users can't install them normally. Build a release variant.")
    if target < play_target:
        a.add("error", "target-sdk", "targetSdkVersion %d is below Google Play's required %d" % (target, play_target),
              ["targetSdkVersion %d%s" % (target, " (from %s)" % info["source"]["targetSdk"] if "targetSdk" in info["source"] else "")],
              "Play blocks new apps and updates that target an older API level. Raise targetSdk and go through the "
              "behaviour changes for each version in between (exported components, foreground services, "
              "notifications, exact alarms). The required level rises every year: check Play Console for the "
              "current one and pass it as --play-target.")

    # Backups.
    if attr(app, "allowBackup") != "false" and not (attr(app, "dataExtractionRules") or attr(app, "fullBackupContent")):
        a.add("warning", "backup", "Auto Backup copies all app data, with no exclusion rules", ["<application>"],
              "Backups include SharedPreferences, databases and files: session tokens, cached personal data. Set "
              "android:allowBackup=\"false\", or keep backups and exclude secrets with android:dataExtractionRules "
              "(Android 12+) and android:fullBackupContent (older).",
              '<application\n    android:allowBackup="true"\n    android:dataExtractionRules="@xml/data_extraction_rules"\n'
              '    android:fullBackupContent="@xml/backup_rules">')

    # Network security.
    nsc_name = attr(app, "networkSecurityConfig")
    if attr(app, "usesCleartextTraffic") == "true":
        a.add("warning", "cleartext", "Cleartext (http://) traffic allowed for every host", ["<application android:usesCleartextTraffic=\"true\">"],
              "Requests over http:// can be read and changed on public Wi-Fi. Remove the attribute and allow "
              "cleartext only for the hosts that need it in a network security config (or fix them to use https).")
    elif target < 28 and attr(app, "usesCleartextTraffic") is None and not nsc_name:
        a.add("info", "cleartext-default", "Cleartext traffic is allowed by default below targetSdk 28", [],
              "Set android:usesCleartextTraffic=\"false\" or raise targetSdk.")
    if nsc_name and res_dir:
        nsc_path = os.path.join(res_dir, "xml", nsc_name.split("/")[-1] + ".xml")
        if os.path.isfile(nsc_path):
            nsc = ET.parse(nsc_path).getroot()
            base = nsc.find("base-config")
            if base is not None and base.get("cleartextTrafficPermitted") == "true":
                a.add("warning", "cleartext", "The network security config allows cleartext for every host",
                      [os.path.basename(nsc_path) + ": <base-config cleartextTrafficPermitted=\"true\">"],
                      "Set it to false in base-config and add a <domain-config cleartextTrafficPermitted=\"true\"> only "
                      "for hosts that can't do https.")
            if base is not None and any(c.get("src") == "user" for c in base.iter("certificates")):
                a.add("warning", "user-ca", "Release builds trust user-installed CA certificates",
                      [os.path.basename(nsc_path) + ": <base-config> trusts src=\"user\""],
                      "Anyone who can install a certificate on the device can read the app's HTTPS traffic. Move the "
                      "user trust anchor into <debug-overrides> so only debug builds trust it.",
                      '<debug-overrides>\n    <trust-anchors>\n        <certificates src="user" />\n    </trust-anchors>\n</debug-overrides>')
            for dc in nsc.findall("domain-config"):
                if dc.get("cleartextTrafficPermitted") == "true":
                    hosts = [d.text.strip() for d in dc.findall("domain") if d.text]
                    a.add("info", "cleartext-domains", "Cleartext allowed for %s" % ", ".join(hosts), hosts,
                          "Fine for local or legacy hosts you control; move them to https when you can.")
        else:
            warnings.append("Network security config %s not found under %s/xml." % (nsc_name, res_dir))

    # Components.
    missing_exported, unprotected, deeplinks, custom_schemes, providers = [], [], [], [], []
    services = []
    fcm = False
    for kind in COMPONENTS:
        for el in app.findall(kind):
            name = full_name(attr(el, "name") or attr(el, "targetActivity"), pkg)
            filters = intent_filters(el)
            exported = attr(el, "exported")
            perm = attr(el, "permission")
            if kind == "service":
                services.append(el)
                if any("com.google.firebase.MESSAGING_EVENT" in f["actions"] for f in filters):
                    fcm = True
            if kind == "provider":
                providers.append((el, name))
                continue
            implicit = False
            if filters and exported is None:
                if target >= 31:
                    missing_exported.append("<%s> %s" % (kind, name))
                    continue
                exported, implicit = "true", True  # implicitly exported before Android 12
            if exported != "true" or perm:
                continue
            launcher = any("android.intent.action.MAIN" in f["actions"] and
                           ("android.intent.category.LAUNCHER" in f["categories"] or
                            "android.intent.category.LEANBACK_LAUNCHER" in f["categories"]) for f in filters)
            browsable = [f for f in filters if "android.intent.action.VIEW" in f["actions"] and
                         "android.intent.category.BROWSABLE" in f["categories"]]
            system_only = filters and all(all(x.startswith("android.") for x in f["actions"]) for f in filters) and kind == "receiver"
            if launcher and not browsable:
                continue
            if browsable:
                for f in browsable:
                    schemes = {d.get("scheme") for d in f["data"] if d.get("scheme")}
                    hosts = sorted({d.get("host") for d in f["data"] if d.get("host")})
                    if schemes & {"http", "https"} and not f["autoVerify"]:
                        deeplinks.append("%s (%s)" % (name, ", ".join(hosts) or "any host"))
                    for sc in sorted(schemes - {"http", "https"}):
                        custom_schemes.append("%s (%s://)" % (name, sc))
                continue
            if system_only:
                continue
            unprotected.append("<%s> %s%s" % (kind, name, " (exported implicitly: intent filter, targetSdk < 31)" if implicit else ""))

    if missing_exported:
        a.add("error", "exported-missing", "Components with intent filters but no android:exported", missing_exported,
              "Apps targeting Android 12 (API 31) or higher must say whether each such component is exported: the "
              "build fails or the APK won't install (INSTALL_PARSE_FAILED_MANIFEST_MALFORMED). Use "
              "android:exported=\"false\" unless other apps must start it; launcher activities and deep-link "
              "targets need \"true\".")
    if unprotected:
        a.add("warning", "exported-unprotected", "Exported components any app can start", unprotected,
              "Other apps can start these with any extras. Set android:exported=\"false\" if only your app uses them, "
              "or protect them with android:permission (a signature-level permission for your own apps), and validate "
              "every extra you read.")
    for el, name in providers:
        exported = attr(el, "exported")
        is_file_provider = (attr(el, "name") or "").endswith("FileProvider")
        protected = attr(el, "permission") or attr(el, "readPermission") or attr(el, "writePermission")
        if exported == "true" and is_file_provider:
            a.add("error", "fileprovider-exported", "FileProvider is exported", [name],
                  "FileProvider throws a SecurityException when exported. Set android:exported=\"false\" and "
                  "android:grantUriPermissions=\"true\"; share files with Intent.FLAG_GRANT_READ_URI_PERMISSION.")
        elif exported == "true" and not protected:
            a.add("error", "provider-exported", "ContentProvider readable and writable by any app", [name],
                  "Every app on the device can query and change this provider's data (and SQL injection through its "
                  "selection arguments is a classic hole). Set android:exported=\"false\", or protect it with "
                  "android:readPermission / android:writePermission at signature level.")
    if deeplinks:
        a.add("info", "app-links", "http(s) deep links without App Link verification", deeplinks,
              "Without android:autoVerify=\"true\" and a matching /.well-known/assetlinks.json on the domain, Android "
              "shows a chooser and other apps can register the same links. Verify them if the links carry anything "
              "sensitive (login, payment).",
              '<intent-filter android:autoVerify="true">')
    if custom_schemes:
        a.add("info", "custom-scheme", "Custom URL schemes", custom_schemes,
              "Any app can register the same scheme and receive these links. Don't pass tokens or one-time codes in "
              "custom-scheme links (OAuth: use App Links or PKCE).")

    # Foreground services (Android 14).
    if target >= 34:
        missing_type, missing_perm, special_no_prop = [], [], []
        for s in services:
            types = [t for t in (attr(s, "foregroundServiceType") or "").split("|") if t]
            name = full_name(attr(s, "name"), pkg)
            # Bound and system-started services (intent filters, a bind permission) aren't foreground services.
            if not types and "FOREGROUND_SERVICE" in perms and attr(s, "exported") != "true" and \
                    not s.findall("intent-filter") and not attr(s, "permission") and \
                    not (attr(s, "name") or "").startswith(("com.google.", "androidx.")):
                missing_type.append(name)
            for t in types:
                need = FGS_PERMISSION.get(t)
                if need and need not in perms:
                    missing_perm.append("%s: type %s needs %s" % (name, t, need))
            if "specialUse" in types and not any(attr(p, "name") == "android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE"
                                                 for p in s.findall("property")):
                special_no_prop.append(name)
            if types and "FOREGROUND_SERVICE" not in perms:
                missing_perm.append("%s: FOREGROUND_SERVICE itself is not declared" % name)
        if missing_perm:
            a.add("error", "fgs-permission", "Foreground service types without their permission", missing_perm,
                  "On Android 14+ startForeground() throws a SecurityException when the type's permission is missing. "
                  "Add the uses-permission for each type.",
                  "\n".join('<uses-permission android:name="android.permission.%s" />' % FGS_PERMISSION[t]
                            for t in sorted({m.split("type ")[1].split(" ")[0] for m in missing_perm if "type " in m})))
        if missing_type:
            a.add("info", "fgs-type", "Services without android:foregroundServiceType (the app declares FOREGROUND_SERVICE)",
                  missing_type,
                  "On Android 14+ a service started with startForeground() must declare its type, or it throws "
                  "MissingForegroundServiceTypeException. Check which of these call startForeground(); give those the "
                  "type (dataSync, location, mediaPlayback, ...) and its permission. Ignore the rest.")
        if special_no_prop:
            a.add("warning", "fgs-special-use", "specialUse services without a subtype property", special_no_prop,
                  "Add <property android:name=\"android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE\" android:value=\"...\"/> "
                  "describing the use; Play reviews it.")

    # Notifications (Android 13).
    if target >= 33 and fcm and "POST_NOTIFICATIONS" not in perms:
        a.add("warning", "notifications", "Push messages, but no POST_NOTIFICATIONS permission",
              ["Firebase Messaging service found"],
              "On Android 13+ notifications stay hidden until the user grants POST_NOTIFICATIONS at runtime. Declare it "
              "and ask at a moment the user understands (after login, or when they turn on order updates).",
              '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />')

    # Play-restricted permissions.
    for names, severity, text in PLAY_POLICY:
        hit = [n for n in names if n in perms]
        if hit:
            a.add(severity, "play-policy", "Restricted permission: %s" % ", ".join(hit), hit, text)
    return report(info, a, warnings)


def report(info, a, warnings):
    order = {"error": 0, "warning": 1, "info": 2}
    findings = sorted(a.findings, key=lambda f: order[f["severity"]])
    counts = {k: sum(1 for f in findings if f["severity"] == k) for k in order}
    return {"app": info, "counts": counts, "findings": findings, "warnings": warnings}


def to_markdown(r):
    i, c = r["app"], r["counts"]
    out = ["# AndroidManifest audit", "",
           "**%s** · targetSdk %s · minSdk %s · %d permissions · %d errors, %d warnings, %d notes" % (
               i["package"] or "?", i["targetSdk"] or "?", i["minSdk"] or "?", len(i.get("permissions", [])),
               c["error"], c["warning"], c["info"]), ""]
    for f in r["findings"]:
        out += ["## %s: %s" % (f["severity"].upper(), f["title"]), ""]
        out += ["- `%s`" % x for x in f["items"]]
        if f["items"]:
            out.append("")
        out += [f["fix"], ""]
        if f.get("snippet"):
            out += ["```xml", f["snippet"], "```", ""]
    if not r["findings"]:
        out += ["No problems found by these checks.", ""]
    for w in r["warnings"]:
        out.append("> Note: %s" % w)
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit an AndroidManifest.xml for security, crashes and Play policy.")
    ap.add_argument("manifest", help="AndroidManifest.xml (the merged one gives the full picture)")
    ap.add_argument("--res", help="the module's res/ folder, to read the network security config")
    ap.add_argument("--gradle", help="build.gradle(.kts), to read targetSdk/minSdk/applicationId")
    ap.add_argument("--target-sdk", type=int, help="targetSdkVersion, if neither the manifest nor --gradle has it")
    ap.add_argument("--play-target", type=int, default=35,
                    help="Google Play's required target API level (default 35; check Play Console for the current one)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        r = audit(args.manifest, args.res, args.gradle, args.target_sdk, args.play_target)
    except (ET.ParseError, ValueError) as e:
        sys.stderr.write("Can't read %s as an AndroidManifest.xml: %s\n" % (args.manifest, e))
        return 2
    sys.stdout.write(json.dumps(r, indent=2) + "\n" if args.json else to_markdown(r))
    return 1 if r["counts"]["error"] or r["counts"]["warning"] else 0


if __name__ == "__main__":
    sys.exit(main())
