#!/usr/bin/env python3
"""Diagnose iOS code signing failures offline.

Pass any mix of: the xcodebuild / Xcode / fastlane log, provisioning profiles
(.mobileprovision as downloaded, or decoded with `security cms -D -i`), the
output of `security find-identity -v -p codesigning` (or without -v), the app's
.entitlements file, ExportOptions.plist, project.pbxproj and Info.plist.
Each file's kind is detected from its content.

Usage:
  signing_doctor.py build.log MyApp_AppStore.mobileprovision identities.txt ...
  signing_doctor.py ... --bundle-id com.acme.app --device 00008110-... --json
Exit codes: 0 nothing wrong found, 1 problems found, 2 no input recognised.
"""
import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import plistlib
import re
import sys
from collections import OrderedDict

TODAY = None
SOON_DAYS = 30

TYPE_LABEL = {"development": "Development", "ad-hoc": "Ad Hoc", "app-store": "App Store",
              "enterprise": "Enterprise (In-House)"}
METHOD_RENAMED = {"app-store": "app-store-connect", "ad-hoc": "release-testing", "development": "debugging"}
METHOD_PROFILE = {"app-store-connect": "app-store", "release-testing": "ad-hoc", "debugging": "development",
                  "enterprise": "enterprise", "validation": "app-store"}
CAPABILITY_ENTITLEMENT = {
    "push notifications": "aps-environment",
    "associated domains": "com.apple.developer.associated-domains",
    "app groups": "com.apple.security.application-groups",
    "icloud": "com.apple.developer.icloud-services",
    "sign in with apple": "com.apple.developer.applesignin",
    "apple pay": "com.apple.developer.in-app-payments",
    "keychain sharing": "keychain-access-groups",
    "healthkit": "com.apple.developer.healthkit",
    "wallet": "com.apple.developer.pass-type-identifiers",
    "siri": "com.apple.developer.siri",
    "access wifi information": "com.apple.developer.networking.wifi-info",
    "time sensitive notifications": "com.apple.developer.usernotifications.time-sensitive",
    "communication notifications": "com.apple.developer.usernotifications.communication",
    "network extensions": "com.apple.developer.networking.networkextension",
    "nfc tag reading": "com.apple.developer.nfc.readersession.formats",
    "data protection": "com.apple.developer.default-data-protection",
    "game center": "com.apple.developer.game-center",
}
DISPLAY = {"push notifications": "Push Notifications", "associated domains": "Associated Domains",
           "app groups": "App Groups", "icloud": "iCloud", "sign in with apple": "Sign in with Apple",
           "apple pay": "Apple Pay", "keychain sharing": "Keychain Sharing", "healthkit": "HealthKit",
           "wallet": "Wallet", "siri": "Siri", "access wifi information": "Access WiFi Information",
           "time sensitive notifications": "Time Sensitive Notifications",
           "communication notifications": "Communication Notifications",
           "network extensions": "Network Extensions", "nfc tag reading": "NFC Tag Reading",
           "data protection": "Data Protection", "game center": "Game Center"}
ENTITLEMENT_NAME = dict((v, DISPLAY[k]) for k, v in CAPABILITY_ENTITLEMENT.items())
NO_WILDCARD = set(CAPABILITY_ENTITLEMENT.values()) - {"keychain-access-groups", "com.apple.developer.default-data-protection"}
IGNORED_ENTITLEMENTS = {"application-identifier", "com.apple.developer.team-identifier", "get-task-allow",
                        "beta-reports-active"}


# ------------------------------------------------------------------ DER certificates

OIDS = {b"\x55\x04\x03": "CN", b"\x55\x04\x0b": "OU", b"\x55\x04\x0a": "O", b"\x55\x04\x06": "C",
        b"\x09\x92\x26\x89\x93\xf2\x2c\x64\x01\x01": "UID"}


def _tlv(buf, pos):
    tag = buf[pos]
    length = buf[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7f
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    return tag, pos, pos + length


def _children(buf, start, end):
    out = []
    while start < end:
        tag, cs, ce = _tlv(buf, start)
        out.append((tag, cs, ce))
        start = ce
    return out


def _name(buf, s, e):
    name = {}
    for _, cs, ce in _children(buf, s, e):
        for _, cs2, ce2 in _children(buf, cs, ce):
            parts = _children(buf, cs2, ce2)
            if len(parts) >= 2 and parts[0][0] == 0x06:
                key = OIDS.get(bytes(buf[parts[0][1]:parts[0][2]]))
                if key:
                    vt, vs, ve = parts[1]
                    raw = bytes(buf[vs:ve])
                    name[key] = raw.decode("utf-16-be") if vt == 0x1e else raw.decode("utf-8", "replace")
    return name


def _time(buf, tag, s, e):
    txt = bytes(buf[s:e]).decode("ascii")
    if tag == 0x17:
        yy = int(txt[:2])
        year, rest = (2000 + yy if yy < 50 else 1900 + yy), txt[2:]
    else:
        year, rest = int(txt[:4]), txt[4:]
    return dt.datetime(year, int(rest[0:2]), int(rest[2:4]), int(rest[4:6]), int(rest[6:8]), int(rest[8:10]))


def parse_cert(der):
    der = bytes(der)
    info = {"sha1": hashlib.sha1(der).hexdigest().upper(), "cn": None, "team": None, "org": None,
            "not_after": None}
    try:
        _, cs, ce = _tlv(der, 0)
        _, ts, te = _tlv(der, cs)
        kids = _children(der, ts, te)
        if kids and kids[0][0] == 0xa0:
            kids = kids[1:]
        validity, subject = kids[3], kids[4]
        times = _children(der, validity[1], validity[2])
        info["not_after"] = _time(der, times[1][0], times[1][1], times[1][2])
        name = _name(der, subject[1], subject[2])
        info["cn"], info["team"], info["org"] = name.get("CN"), name.get("OU"), name.get("O")
    except (IndexError, ValueError, UnicodeDecodeError):
        pass
    return info


def cert_kind(cn):
    if not cn:
        return None
    if re.match(r"^(Apple|iPhone|iOS|Mac) (Development|Developer)", cn):
        return "development"
    if re.match(r"^(Apple|iPhone|iOS) Distribution", cn):
        return "distribution"
    return None


def team_of_name(cn):
    m = re.search(r"\(([A-Z0-9]{10})\)\s*$", cn or "")
    return m.group(1) if m else None


# ------------------------------------------------------------------ inputs

def extract_plist(data):
    if data.startswith(b"bplist00"):
        return plistlib.loads(data)
    s = data.find(b"<?xml")
    if s < 0:
        s = data.find(b"<plist")
    e = data.find(b"</plist>")
    if s < 0 or e < 0:
        return None
    return plistlib.loads(data[s:e + len(b"</plist>")])


def as_date(v):
    if isinstance(v, dt.datetime):
        return v.replace(tzinfo=None)
    return None


def load_profile(p, path):
    ent = p.get("Entitlements") or {}
    teams = list(p.get("TeamIdentifier") or [])
    prefix = (list(p.get("ApplicationIdentifierPrefix") or []) or teams or [""])[0]
    appid = ent.get("application-identifier", "")
    bundle = appid[len(prefix) + 1:] if prefix and appid.startswith(prefix + ".") else appid.partition(".")[2]
    devices = list(p.get("ProvisionedDevices") or [])
    all_devices = bool(p.get("ProvisionsAllDevices"))
    gta = bool(ent.get("get-task-allow"))
    if all_devices:
        ptype = "enterprise"
    elif devices:
        ptype = "development" if gta else "ad-hoc"
    else:
        ptype = "development" if gta else "app-store"
    certs = [parse_cert(c) for c in (p.get("DeveloperCertificates") or [])]
    return {
        "file": os.path.basename(path), "name": p.get("Name", "(no name)"), "uuid": p.get("UUID", ""),
        "teams": teams, "team_name": p.get("TeamName", ""), "bundle": bundle, "app_id": appid,
        "wildcard": bundle.endswith("*"), "type": ptype, "platform": list(p.get("Platform") or []),
        "created": as_date(p.get("CreationDate")), "expires": as_date(p.get("ExpirationDate")),
        "devices": devices, "entitlements": ent, "certs": certs, "xcode_managed": bool(p.get("IsXcodeManaged")),
    }


ID_RE = re.compile(r'^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"(.+)"(?:\s+\(([^()]*)\))?\s*$')


def parse_identities(text):
    ids = OrderedDict()
    for line in text.splitlines():
        m = ID_RE.match(line)
        if not m:
            continue
        sha1, name, status = m.group(1).upper(), m.group(2), m.group(3)
        cur = ids.get(sha1)
        if cur is None or (status and not cur["status"]):
            ids[sha1] = {"sha1": sha1, "name": name, "status": status, "kind": cert_kind(name),
                         "team": team_of_name(name)}
    return list(ids.values())


CFG_RE = re.compile(r"(\w{24}) /\* (.+?) \*/ = \{\s*isa = XCBuildConfiguration;\s*buildSettings = \{(.*?)\};"
                    r"\s*name = \"?([^\";]+)\"?;", re.S)
LIST_RE = re.compile(r"/\* Build configuration list for (PBXNativeTarget|PBXProject|PBXAggregateTarget) "
                     r"\"([^\"]+)\" \*/ = \{\s*isa = XCConfigurationList;\s*buildConfigurations = \((.*?)\);", re.S)
SETTING_RE = re.compile(r"^\s*(\"[^\"]+\"|[\w.\[\]=*\-]+) = (\"(?:[^\"\\]|\\.)*\"|[^;(]*);\s*$", re.M)


def parse_pbxproj(text):
    configs = {}
    for m in CFG_RE.finditer(text):
        settings = {}
        for s in SETTING_RE.finditer(m.group(3)):
            key = s.group(1).strip('"')
            val = s.group(2).strip()
            if val.startswith('"') and val.endswith('"'):
                val = val[1:-1]
            settings[key] = val
        configs[m.group(1)] = (m.group(4), settings)
    project = {}
    targets = OrderedDict()
    for m in LIST_RE.finditer(text):
        ids = re.findall(r"(\w{24})", m.group(3))
        entry = OrderedDict()
        for i in ids:
            if i in configs:
                entry[configs[i][0]] = configs[i][1]
        if m.group(1) == "PBXProject":
            project = entry
        else:
            targets[m.group(2)] = entry
    out = OrderedDict()
    for tname, cfgs in targets.items():
        out[tname] = OrderedDict()
        for cname, s in cfgs.items():
            merged = dict(project.get(cname, {}))
            merged.update(s)
            out[tname][cname] = merged
    return out


def setting(s, key, sdk="iphoneos"):
    for k in ("%s[sdk=%s*]" % (key, sdk), key):
        if k in s:
            return s[k]
    return None


def classify_file(path, data):
    """Return (kind, parsed) for one input file."""
    text = None
    if b"DeveloperCertificates" in data and (b"<plist" in data or data.startswith(b"bplist00")):
        try:
            return "profile", load_profile(extract_plist(data), path)
        except Exception:
            return "unreadable", "a provisioning profile whose plist could not be read"
    head = data.lstrip()[:200]
    if head.startswith(b"<?xml") or head.startswith(b"<plist") or data.startswith(b"bplist00"):
        try:
            p = extract_plist(data)
        except Exception:
            p = None
        if isinstance(p, dict):
            if "method" in p or "provisioningProfiles" in p or "signingStyle" in p:
                return "export_options", p
            if "CFBundleIdentifier" in p or "CFBundleExecutable" in p:
                return "info_plist", p
            if any(k.startswith("com.apple.") or k in ("aps-environment", "keychain-access-groups")
                   for k in p) or not p:
                return "entitlements", p
        return "unknown_plist", None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    if "// !$*UTF8*$!" in text or "isa = XCBuildConfiguration" in text:
        return "pbxproj", parse_pbxproj(text)
    ids = parse_identities(text)
    if ids or re.search(r"\b0 valid identities found", text):
        return "identities", ids
    return "log", text


# ------------------------------------------------------------------ log messages

LOG_PATTERNS = [
    ("cert_not_in_profile", r'Provisioning profile "([^"]+)" doesn\'t include signing certificate "([^"]+)"'),
    ("device_missing", r'Provisioning profile "([^"]+)" doesn\'t include the currently selected device "([^"]+)"'
                       r'(?: \(identifier ([0-9A-Fa-f-]+)\))?'),
    ("capability_missing", r'Provisioning profile "([^"]+)" doesn\'t support the (.+?) capabilit(?:y|ies)'),
    ("entitlement_missing", r'Provisioning profile "([^"]+)" doesn\'t include the ([\w.\-]+) entitlement'),
    ("entitlement_value", r'Provisioning profile "([^"]+)" doesn\'t match the entitlements file\'s value for the '
                          r'([\w.\-]+) entitlement'),
    ("app_id_mismatch", r'Provisioning profile "([^"]+)" has app ID "([^"]+)", which does not match the bundle '
                        r'ID "([^"]+)"'),
    ("no_profile", r"No profiles for '([^']+)' were found(?:: Xcode couldn't find any (.+?) provisioning "
                   r"profiles matching)?"),
    ("no_certificate", r'No signing certificate "([^"]+)" found(?:: No "[^"]+" signing certificate matching '
                       r'team ID "(\w+)")?'),
    ("needs_team", r'Signing for "([^"]+)" requires a development team'),
    ("needs_profile", r'"([^"]+)" requires a provisioning profile(?! with)'),
    ("export_feature", r'"([^"]+)" requires a provisioning profile with the (.+?) feature'),
    ("conflict", r'"([^"]+)" has conflicting provisioning settings\. (.+?)(?: Set the | \(in target|$)'),
    ("xcode_managed_manual", r'Provisioning profile "([^"]+)" is Xcode managed, but signing settings require a '
                             r'manually managed profile'),
    ("profile_expired_log", r'Provisioning profile "([^"]+)" (?:has )?expired'),
    ("errsec", r"errSecInternalComponent"),
    ("no_devices", r"Your team has no devices from which to generate a provisioning profile"),
    ("personal_team", r"(?:Personal development teams, including \"[^\"]+\",|Your development team, "
                      r"\"[^\"]+\",) do(?:es)? not support the (.+?) capabilit"),
    ("revoked", r"(?:has been revoked|CSSMERR_TP_CERT_REVOKED|certificate is revoked)"),
    ("install_entitlements", r"(?:signed with invalid entitlements|0xe8008016)"),
    ("install_no_profile", r"(?:A valid provisioning profile for this executable was not found|0xe8008015)"),
    ("aps_upload", r"(?:ITMS-90078|Missing Push Notification Entitlement|Missing aps-environment entitlement)"),
    ("not_trusted", r"(?:CSSMERR_TP_NOT_TRUSTED|unable to build chain to self-signed root)"),
    ("flutter_no_cert", r"No (?:valid code signing certificates were found|development certificates available)"),
]


def scan_log(text):
    hits = []
    seen = set()
    for kind, pat in LOG_PATTERNS:
        for m in re.finditer(pat, text):
            key = (kind,) + tuple(g for g in m.groups())
            if key in seen:
                continue
            seen.add(key)
            end = text.find("\n", m.end())
            line = text[text.rfind("\n", 0, m.start()) + 1:end if end >= 0 else len(text)].strip()
            if len(line) > 300:
                line = line[:297].rsplit(" ", 1)[0] + " ..."
            hits.append({"kind": kind, "groups": m.groups(), "line": line})
    m = re.search(r"\(identifier ([0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9a-f]{40})\)", text)
    device = m.group(1) if m else None
    return hits, device


# ------------------------------------------------------------------ analysis

class Report(object):
    def __init__(self):
        self.findings = OrderedDict()

    def add(self, key, severity, title, detail, fix, evidence=None):
        if key in self.findings:
            f = self.findings[key]
            for e in evidence or []:
                if e not in f["evidence"]:
                    f["evidence"].append(e)
            if severity == "error":
                f["severity"] = "error"
            return f
        f = {"kind": key[0], "key": "/".join(str(k) for k in key), "severity": severity, "title": title, "detail": detail,
             "fix": fix, "evidence": list(evidence or [])}
        self.findings[key] = f
        return f

    def items(self):
        order = {"error": 0, "warning": 1, "info": 2}
        return sorted(self.findings.values(), key=lambda f: order[f["severity"]])


def d(x):
    return x.strftime("%Y-%m-%d") if x else "?"


def short_sha(s):
    return s[:8] if s else "?"


def cert_line(c):
    return "%s, SHA-1 %s, expires %s" % (c["cn"] or "unreadable certificate", short_sha(c["sha1"]), d(c["not_after"]))


def appid_matches(profile_bundle, bundle):
    if not bundle or not profile_bundle:
        return True
    return fnmatch.fnmatchcase(bundle, profile_bundle) if "*" in profile_bundle else profile_bundle == bundle


def value_covered(want, have):
    """Is the entitlement value requested by the app allowed by the profile's value?"""
    if isinstance(have, str) and isinstance(want, str):
        return fnmatch.fnmatchcase(want, have)
    if isinstance(have, str) and isinstance(want, list):
        return all(isinstance(w, str) and fnmatch.fnmatchcase(w, have) for w in want)
    if isinstance(have, list):
        wants = want if isinstance(want, list) else [want]
        return all(any(isinstance(w, str) and isinstance(h, str) and fnmatch.fnmatchcase(w, h) for h in have)
                   for w in wants)
    if isinstance(have, bool):
        return bool(want) == have or not want
    return want == have


def expand(value, team, bundle):
    if isinstance(value, list):
        return [expand(v, team, bundle) for v in value]
    if not isinstance(value, str):
        return value
    v = value
    if team:
        v = v.replace("$(AppIdentifierPrefix)", team + ".").replace("$(TeamIdentifierPrefix)", team + ".")
    if bundle:
        v = v.replace("$(PRODUCT_BUNDLE_IDENTIFIER)", bundle).replace("$(CFBundleIdentifier)", bundle)
    return v


def profile_for(profiles, name):
    for p in profiles:
        if name in (p["name"], p["uuid"]):
            return p
    return None


def analyze(inputs, bundle_arg=None, device_arg=None):
    rep = Report()
    profiles = [x for k, x in inputs if k == "profile"]
    identities = []
    have_identities = False
    for k, x in inputs:
        if k == "identities":
            have_identities = True
            identities.extend(x)
    entitlements = [x for k, x in inputs if k == "entitlements"]
    exports = [x for k, x in inputs if k == "export_options"]
    projects = [x for k, x in inputs if k == "pbxproj"]
    infos = [x for k, x in inputs if k == "info_plist"]
    hits = []
    device = device_arg
    for k, x in inputs:
        if k == "log":
            h, dev = scan_log(x)
            hits.extend(h)
            device = device or dev
    today = TODAY or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)

    # bundle IDs the project signs
    bundles = OrderedDict()
    for proj in projects:
        for tname, cfgs in proj.items():
            if tname.endswith("Tests"):
                continue
            for cname, s in cfgs.items():
                b = s.get("PRODUCT_BUNDLE_IDENTIFIER")
                if b and "$(" not in b:
                    bundles.setdefault(b, tname)
    for info in infos:
        b = info.get("CFBundleIdentifier")
        if b and "$(" not in b:
            bundles.setdefault(b, info.get("CFBundleName") or "app")
    if bundle_arg:
        bundles.setdefault(bundle_arg, "app")
    main_bundle = bundle_arg or (list(bundles)[0] if bundles else None)

    valid_ids = [i for i in identities if not i["status"]]

    # ---- log messages
    for h in hits:
        k, g = h["kind"], h["groups"]
        ev = ["log: " + h["line"]]
        if k == "cert_not_in_profile":
            p = profile_for(profiles, g[0])
            detail = ("The profile \"%s\" lists the certificates allowed to sign with it, and \"%s\" is not one of "
                      "them. This happens after a certificate is renewed or revoked, or when a teammate's "
                      "certificate was used to make the profile." % (g[0], g[1]))
            if p:
                ev += ["profile allows: " + cert_line(c) for c in p["certs"]]
            rep.add(("cert_not_in_profile", g[0]), "error", "Profile \"%s\" doesn't include the signing certificate"
                    % g[0], detail,
                    "In the developer portal open the profile, Edit, tick the certificate you have the private key "
                    "for (the one in your keychain or CI .p12), Save and download it again. With fastlane match, "
                    "run match again so profile and certificate come from the same storage. Then remove the old "
                    "copy from the Provisioning Profiles folder.", ev)
        elif k == "device_missing":
            rep.add(("device_missing", g[0]), "error", "Device \"%s\" is not in profile \"%s\"" % (g[1], g[0]),
                    "Development and Ad Hoc profiles only run on the devices registered in them%s." % (
                        " (UDID %s)" % g[2] if g[2] else ""),
                    "Register the UDID under Devices in the developer portal, then regenerate the profile (with "
                    "automatic signing, Xcode does both when it may update profiles: build once from Xcode, or "
                    "pass -allowProvisioningUpdates). Each device class allows 100 devices per membership year.",
                    ev)
        elif k in ("capability_missing", "entitlement_missing"):
            ent = g[1] if k == "entitlement_missing" else CAPABILITY_ENTITLEMENT.get(g[1].lower(), g[1])
            cap = ENTITLEMENT_NAME.get(ent, g[1] if k == "capability_missing" else ent)
            rep.add(("entitlement_missing", g[0], ent), "error",
                    "Profile \"%s\" lacks %s" % (g[0], cap),
                    "The app's entitlements ask for %s (%s), but the profile was made before the capability was "
                    "enabled on the App ID, or for an App ID without it." % (cap, ent),
                    "Enable %s on the App ID (Certificates, Identifiers & Profiles > Identifiers), then "
                    "regenerate and reinstall the profile: editing the App ID invalidates existing profiles. If "
                    "the app does not use it, remove the key from the .entitlements file instead." % cap, ev)
        elif k == "entitlement_value":
            rep.add(("entitlement_value", g[0], g[1]), "error",
                    "Profile \"%s\" doesn't allow the value of %s" % (g[0], g[1]),
                    "The .entitlements file asks for a value the profile does not list, often an App Group, "
                    "iCloud container or keychain group created after the profile.",
                    "Add the value to the App ID's configuration (App Groups, iCloud containers) and regenerate the "
                    "profile, or correct the value in the .entitlements file.", ev)
        elif k == "app_id_mismatch":
            rep.add(("app_id_mismatch", g[0]), "error",
                    "Profile \"%s\" is for %s, not %s" % (g[0], g[1], g[2]),
                    "A profile is tied to one App ID. The target's bundle ID differs, often a .dev or extension "
                    "suffix, or the wrong profile is selected for this configuration.",
                    "Select the profile made for %s (one per target, extensions included), or create one." % g[2],
                    ev)
        elif k == "no_profile":
            rep.add(("no_profile", g[0]), "error", "No profile installed for %s" % g[0],
                    "xcodebuild found no %s profile for %s on this machine, and automatic signing was not allowed "
                    "to create one." % (g[1] or "matching", g[0]),
                    "Automatic signing in CI: pass -allowProvisioningUpdates with an App Store Connect API key "
                    "(-authenticationKeyPath, -authenticationKeyID, -authenticationKeyIssuerID). Manual signing: "
                    "install the profile for this bundle ID, opening it on the Mac or copying it to "
                    "~/Library/Developer/Xcode/UserData/Provisioning Profiles (Xcode 16 and later) or "
                    "~/Library/MobileDevice/Provisioning Profiles (older Xcode).", ev)
        elif k == "no_certificate":
            rep.add(("no_certificate", g[0]), "error", "No \"%s\" certificate with its private key" % g[0],
                    "The keychain has no %s certificate%s together with its private key. A certificate "
                    "downloaded from the portal has no private key; the key exists only on the Mac that made the "
                    "request, or in an exported .p12." % (g[0], " for team %s" % g[1] if g[1] else ""),
                    "Import the .p12 (certificate plus key) into the keychain that codesign uses, or create a new "
                    "certificate from this Mac (Xcode > Settings > Accounts > Manage Certificates) and regenerate "
                    "the profiles that need it.", ev)
        elif k == "export_feature":
            ent = CAPABILITY_ENTITLEMENT.get(g[1].lower(), g[1])
            cap = ENTITLEMENT_NAME.get(ent, g[1])
            dist = [p for p in profiles if p["type"] != "development" and appid_matches(p["bundle"], main_bundle)]
            who = dist[0]["name"] if len(dist) == 1 else g[0]
            rep.add(("entitlement_missing", who, ent), "error",
                    "Profile \"%s\" lacks %s" % (who, cap) if len(dist) == 1 else
                    "The export profile for %s lacks %s" % (g[0], cap),
                    "The archive was built with %s (%s), and the profile chosen for the export does not include "
                    "it." % (cap, ent),
                    "Enable %s on the App ID, regenerate the distribution profile and reinstall it, then export "
                    "again. If the app does not use it, remove the key from the .entitlements file and archive "
                    "again." % cap, ev)
        elif k == "needs_team":
            rep.add(("needs_team", g[0]), "error", "Target %s has no development team" % g[0],
                    "DEVELOPMENT_TEAM is empty for this target, so Xcode cannot pick a certificate or profile.",
                    "Select the team under Signing & Capabilities for every target, extensions included, or pass "
                    "DEVELOPMENT_TEAM=<team ID> to xcodebuild.", ev)
        elif k == "needs_profile":
            rep.add(("needs_profile", g[0]), "error", "%s has no provisioning profile selected" % g[0],
                    "The target uses manual signing but no profile is chosen for this configuration.",
                    "Set PROVISIONING_PROFILE_SPECIFIER to the profile's name for this target and configuration, "
                    "or switch the target to automatic signing.", ev)
        elif k == "conflict":
            rep.add(("conflict", g[0]), "error", "Conflicting signing settings in %s" % g[0],
                    "%s Automatic signing chooses the profile and identity itself, so a profile or a "
                    "distribution identity typed into the build settings conflicts with it." % g[1].strip(),
                    "Either keep automatic signing and set Provisioning Profile to Automatic and Code Signing "
                    "Identity to Apple Development (Xcode picks the distribution identity when it exports), or "
                    "switch the target to manual signing and choose profile and identity for each configuration.",
                    ev)
        elif k == "xcode_managed_manual":
            rep.add(("xcode_managed_manual", g[0]), "error", "Xcode-managed profile used with manual signing",
                    "\"%s\" was generated by Xcode's automatic signing; manual signing needs a profile created "
                    "in the developer portal." % g[0],
                    "Create a profile in the portal (or with fastlane match) and select it, or switch the target "
                    "back to automatic signing.", ev)
        elif k == "profile_expired_log":
            rep.add(("profile_expired", g[0]), "error", "Profile \"%s\" has expired" % g[0],
                    "Expired profiles cannot sign, and apps signed with them stop launching (Ad Hoc and "
                    "development builds).", "Regenerate the profile in the portal, download and install it.", ev)
        elif k == "errsec":
            rep.add(("errsec",), "error", "codesign can't use the private key (errSecInternalComponent)",
                    "Seen on CI and over SSH: the keychain holding the key is locked, or codesign is not allowed "
                    "to use the key without a password prompt that nobody can answer.",
                    "In the CI job: security unlock-keychain -p \"$KEYCHAIN_PASSWORD\" build.keychain; import "
                    "the .p12 with -T /usr/bin/codesign; then security set-key-partition-list -S "
                    "apple-tool:,apple:,codesign: -s -k \"$KEYCHAIN_PASSWORD\" build.keychain; add the keychain "
                    "to the search list (security list-keychains -d user -s build.keychain login.keychain) and "
                    "raise its lock timeout (security set-keychain-settings -lut 21600 build.keychain).", ev)
        elif k == "no_devices":
            rep.add(("no_devices",), "error", "No devices registered for the team",
                    "A development profile needs at least one registered device.",
                    "Connect a device and build to it from Xcode once, or register its UDID in the developer "
                    "portal.", ev)
        elif k == "personal_team":
            rep.add(("personal_team", g[0]), "error", "A free (personal) team can't use %s" % g[0],
                    "Personal teams cannot use capabilities such as Push Notifications, Associated Domains, "
                    "App Groups or iCloud.",
                    "Sign with a paid Apple Developer Program team, or remove the capability and its "
                    "entitlement for local testing.", ev)
        elif k == "revoked":
            rep.add(("revoked",), "error", "A signing certificate was revoked",
                    "Revoking a certificate invalidates every profile that lists it; Enterprise apps signed with "
                    "it stop launching.",
                    "Create a new certificate, regenerate the profiles with it, and remove the revoked identity "
                    "from the keychain so Xcode does not pick it.", ev)
        elif k == "install_entitlements":
            rep.add(("install_entitlements",), "error", "Install failed: the app's entitlements are not in its "
                    "profile", "The device rejected the app because an entitlement in the signed binary is not "
                    "allowed by the embedded profile (often aps-environment, an App Group, or get-task-allow on a "
                    "distribution build).",
                    "Compare the entitlements: codesign -d --entitlements :- YourApp.app and security cms -D -i "
                    "YourApp.app/embedded.mobileprovision. Regenerate the profile with the capability, or remove "
                    "the entitlement.", ev)
        elif k == "install_no_profile":
            rep.add(("install_no_profile",), "error", "Install failed: no valid profile for this device",
                    "The embedded profile does not list this device, is an App Store profile (those never "
                    "install directly), or has expired.",
                    "Use a Development or Ad Hoc profile that lists the device's UDID, or distribute through "
                    "TestFlight.", ev)
        elif k == "aps_upload":
            rep.add(("aps_upload",), "warning", "Upload warning: push entitlement missing (ITMS-90078)",
                    "The app registers for push notifications, but the distribution signature has no "
                    "aps-environment entitlement.",
                    "Enable Push Notifications on the App ID and in Signing & Capabilities, regenerate the App "
                    "Store profile, archive and upload again.", ev)
        elif k == "not_trusted":
            rep.add(("not_trusted",), "error", "Certificate chain not trusted",
                    "The Apple Worldwide Developer Relations intermediate certificate that issued your signing "
                    "certificate is missing from this Mac, so the identity is not valid.",
                    "Install the matching Apple WWDR intermediate certificate (G3 for certificates issued since "
                    "2021) from Apple's certificate authority page into the System or login keychain.", ev)
        elif k == "flutter_no_cert":
            rep.add(("flutter_no_cert",), "error", "No signing certificate found for the Flutter build",
                    "flutter build ios found no valid development certificate with a private key.",
                    "Open ios/Runner.xcworkspace in Xcode once, choose the team under Signing & Capabilities for "
                    "Runner, and let it create the certificate; or import your .p12 into the keychain.", ev)

    # ---- profiles
    for p in profiles:
        label = "Profile \"%s\"" % p["name"]
        if p["expires"] and p["expires"] < today:
            rep.add(("profile_expired", p["name"]), "error", "%s has expired" % label,
                    "It expired on %s." % d(p["expires"]),
                    "Regenerate the profile in the portal, download and install it, and delete the expired copy.",
                    ["%s: expires %s" % (p["file"], d(p["expires"]))])
        elif p["expires"] and (p["expires"] - today).days <= SOON_DAYS:
            rep.add(("profile_expiring", p["name"]), "warning", "%s expires in %d days" % (
                label, (p["expires"] - today).days), "It expires on %s." % d(p["expires"]),
                    "Regenerate it before then; Ad Hoc and development installs stop launching when it expires.",
                    ["%s: expires %s" % (p["file"], d(p["expires"]))])
        live = [c for c in p["certs"] if not c["not_after"] or c["not_after"] >= today]
        if p["certs"] and not live:
            rep.add(("profile_certs_expired", p["name"]), "error",
                    "Every certificate in profile \"%s\" has expired" % p["name"],
                    "The profile is still dated until %s, but the certificates it allows have expired, so "
                    "nothing can sign with it." % d(p["expires"]),
                    "Regenerate the profile with the current certificate selected.",
                    ["profile allows: " + cert_line(c) for c in p["certs"]])
        if have_identities:
            prof_sha = set(c["sha1"] for c in p["certs"])
            usable = [i for i in valid_ids if i["sha1"] in prof_sha]
            listed = [i for i in identities if i["sha1"] in prof_sha]
            if not usable:
                ev = ["profile allows: " + cert_line(c) for c in p["certs"]]
                ev += ["keychain has: %s, SHA-1 %s%s" % (i["name"], short_sha(i["sha1"]),
                                                          " (%s)" % i["status"] if i["status"] else "")
                       for i in identities]
                why = ("the matching identity in the keychain is invalid (%s)" % ", ".join(
                    i["status"] for i in listed if i["status"])) if listed else \
                    "none of its certificates is in the keychain with a private key"
                rep.add(("cert_not_in_profile", p["name"]), "error",
                        "Profile \"%s\" doesn't include the signing certificate" % p["name"],
                        "%s can't be used on this machine: %s. Certificates are matched by fingerprint, so a "
                        "renewed certificate with the same name does not count." % (label, why),
                        "Regenerate the profile with the certificate that is in the keychain (compare the SHA-1 "
                        "above), or import the .p12 of a certificate the profile lists.", ev)
        need = None
        for b, tname in bundles.items():
            if appid_matches(p["bundle"], b):
                need = b
                break
        if bundles and need is None:
            rep.add(("profile_unused", p["name"]), "warning", "%s matches no target" % label,
                    "It is for %s, and the project signs %s." % (p["bundle"], ", ".join(bundles)),
                    "Check the bundle IDs; select or create a profile for each target.")
        if device and p["type"] in ("development", "ad-hoc") and p["devices"] and device not in p["devices"]:
            rep.add(("device_missing", p["name"]), "error", "Device %s is not in profile \"%s\"" % (device, p["name"]),
                    "The profile lists %d devices and not this one." % len(p["devices"]),
                    "Register the UDID in the developer portal and regenerate the profile, or let automatic "
                    "signing do it (-allowProvisioningUpdates).", ["%s: %d devices" % (p["file"], len(p["devices"]))])

    # ---- entitlements against the profiles
    for ent in entitlements:
        for p in profiles:
            if main_bundle and not appid_matches(p["bundle"], main_bundle):
                continue
            team = (p["teams"] or [None])[0]
            for key, want in ent.items():
                if key in IGNORED_ENTITLEMENTS:
                    continue
                want = expand(want, team, main_bundle or p["bundle"].rstrip("*").rstrip("."))
                have = p["entitlements"].get(key)
                name = ENTITLEMENT_NAME.get(key, key)
                if have is None:
                    if p["wildcard"] and key in NO_WILDCARD:
                        rep.add(("wildcard", p["name"], key), "error",
                                "Wildcard profile \"%s\" can't carry %s" % (p["name"], name),
                                "The profile uses the wildcard App ID %s, and %s needs an explicit App ID." % (
                                    p["bundle"], name),
                                "Create an explicit App ID for %s with %s enabled, and a profile for it." % (
                                    main_bundle or "the app", name))
                        continue
                    rep.add(("entitlement_missing", p["name"], key), "error",
                            "Profile \"%s\" lacks %s" % (p["name"], name),
                            "The .entitlements file has %s, but the profile does not, so the App ID did not have "
                            "the capability when the profile was made." % key,
                            "Enable %s on the App ID, then regenerate and reinstall the profile (editing the App "
                            "ID invalidates existing profiles). If the app does not use it, remove the key from "
                            "the .entitlements file." % name,
                            ["entitlements: %s = %s" % (key, json.dumps(want)),
                             "%s: no %s" % (p["file"], key)])
                elif key == "aps-environment":
                    if want != have:
                        rep.add(("aps_value", p["name"]), "info", "aps-environment differs (fine)",
                                "The .entitlements file says %s and %s says %s; Xcode signs with the profile's "
                                "value, so a distribution build gets production." % (want, p["name"], have),
                                "Nothing to do.")
                elif not value_covered(want, have):
                    rep.add(("entitlement_value", p["name"], key), "error",
                            "Profile \"%s\" doesn't allow the value of %s" % (p["name"], key),
                            "The app asks for %s, the profile allows %s." % (json.dumps(want), json.dumps(have)),
                            "Add the value to the App ID's configuration (App Groups, iCloud containers, "
                            "Merchant IDs) and regenerate the profile, or correct the .entitlements file.")

    # ---- export options
    for ex in exports:
        method = ex.get("method", "")
        if method in METHOD_RENAMED:
            rep.add(("method_renamed", method), "info", "ExportOptions method \"%s\" is a deprecated name" % method,
                    "Xcode 15.3 renamed it to \"%s\"; the old name still works but prints a warning." %
                    METHOD_RENAMED[method], "Change method to %s." % METHOD_RENAMED[method])
        m2 = METHOD_RENAMED.get(method, method)
        want_type = METHOD_PROFILE.get(m2)
        style = ex.get("signingStyle", "")
        mapping = ex.get("provisioningProfiles") or {}
        for b, pname in mapping.items():
            p = profile_for(profiles, pname)
            if p and want_type and p["type"] != want_type:
                rep.add(("export_type", b), "error",
                        "Export method %s needs an %s profile for %s" % (m2, TYPE_LABEL[want_type], b),
                        "ExportOptions maps %s to \"%s\", which is a %s profile." % (b, pname, TYPE_LABEL[p["type"]]),
                        "Map %s to a %s profile in ExportOptions.plist." % (b, TYPE_LABEL[want_type]))
            if p and not appid_matches(p["bundle"], b):
                rep.add(("export_wrong_profile", b), "error", "ExportOptions maps %s to a profile for %s" % (
                    b, p["bundle"]), "\"%s\" is for %s." % (pname, p["bundle"]),
                        "Map each bundle ID to its own profile.")
        if style == "manual" or mapping:
            for b, tname in bundles.items():
                if b not in mapping:
                    rep.add(("export_missing", b), "error", "ExportOptions has no profile for %s" % b,
                            "With manual export signing every bundle in the archive needs an entry in "
                            "provisioningProfiles, extensions included (%s is target %s)." % (b, tname),
                            "Add <key>%s</key><string>profile name</string> under provisioningProfiles." % b)
        cert = ex.get("signingCertificate", "")
        if cert and want_type:
            kind = "development" if re.search(r"Develop", cert) else ("distribution" if "Distribution" in cert
                                                                      else None)
            needed = "development" if want_type == "development" else "distribution"
            if kind and kind != needed:
                rep.add(("export_cert", cert), "error", "signingCertificate \"%s\" doesn't fit method %s" % (
                    cert, m2), "Method %s signs with a %s certificate." % (m2, needed),
                        "Set signingCertificate to \"Apple %s\"." % ("Development" if needed == "development"
                                                                    else "Distribution"))
        team = ex.get("teamID")
        for b, pname in mapping.items():
            p = profile_for(profiles, pname)
            if p and team and p["teams"] and team not in p["teams"]:
                rep.add(("export_team", b), "error", "ExportOptions teamID %s doesn't match the profile" % team,
                        "\"%s\" belongs to team %s." % (pname, ", ".join(p["teams"])),
                        "Use the team that owns the App ID and profiles.")

    # ---- project settings
    for proj in projects:
        teams = set()
        for tname, cfgs in proj.items():
            if tname.endswith("Tests"):
                continue
            for cname, s in cfgs.items():
                if "PRODUCT_BUNDLE_IDENTIFIER" not in s:
                    continue
                where = "%s (%s)" % (tname, cname)
                style = s.get("CODE_SIGN_STYLE", "Automatic")
                spec = (s.get("PROVISIONING_PROFILE_SPECIFIER") or s.get("PROVISIONING_PROFILE") or "").strip()
                ident = setting(s, "CODE_SIGN_IDENTITY") or ""
                team = s.get("DEVELOPMENT_TEAM", "").strip()
                if team:
                    teams.add(team)
                else:
                    rep.add(("needs_team", tname), "error", "Target %s has no development team" % tname,
                            "DEVELOPMENT_TEAM is empty in %s." % where,
                            "Select the team under Signing & Capabilities for this target, or pass "
                            "DEVELOPMENT_TEAM=<team ID> to xcodebuild.")
                if style == "Automatic" and spec:
                    rep.add(("conflict", tname), "error", "Conflicting signing settings in %s" % tname,
                            "%s uses automatic signing but names the profile \"%s\"." % (where, spec),
                            "Set Provisioning Profile to Automatic (empty PROVISIONING_PROFILE_SPECIFIER), or "
                            "switch the target to manual signing.", ["%s: PROVISIONING_PROFILE_SPECIFIER = %s" % (
                                where, spec)])
                if style == "Automatic" and "Distribution" in ident:
                    rep.add(("conflict", tname), "error", "Conflicting signing settings in %s" % tname,
                            "%s uses automatic signing but forces the identity \"%s\"." % (where, ident),
                            "Set Code Signing Identity to Apple Development; Xcode switches to the distribution "
                            "identity when it exports.", ["%s: CODE_SIGN_IDENTITY = %s" % (where, ident)])
                if style == "Manual" and not spec:
                    rep.add(("needs_profile", tname), "error", "%s has no provisioning profile selected" % tname,
                            "%s uses manual signing without PROVISIONING_PROFILE_SPECIFIER." % where,
                            "Choose the profile for this configuration in Signing & Capabilities.")
                if style == "Manual" and spec and profiles:
                    p = profile_for(profiles, spec)
                    b = s.get("PRODUCT_BUNDLE_IDENTIFIER")
                    if p and b and "$(" not in b and not appid_matches(p["bundle"], b):
                        rep.add(("app_id_mismatch", spec), "error", "Profile \"%s\" is for %s, not %s" % (
                            spec, p["bundle"], b), "%s selects it." % where,
                                "Select the profile made for %s." % b)
                    if p and team and p["teams"] and team not in p["teams"]:
                        rep.add(("team_mismatch", tname), "error",
                                "%s: team %s doesn't own profile \"%s\"" % (tname, team, spec),
                                "The profile belongs to team %s." % ", ".join(p["teams"]),
                                "Use the same team for the target and its profile.")
        if len(teams) > 1:
            rep.add(("teams_differ",), "warning", "Targets use different teams: %s" % ", ".join(sorted(teams)),
                    "An app and its extensions must be signed by the same team.",
                    "Set the same DEVELOPMENT_TEAM on every target.")

    findings = rep.items()
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warning"]
    if errors:
        verdict = errors[0]["title"]
        rest = len(errors) + len(warnings) - 1
        if rest:
            verdict += " (and %d more problem%s)" % (rest, "s" if rest > 1 else "")
    elif warnings:
        verdict = warnings[0]["title"]
    else:
        verdict = "No signing problem found in the files given"
    return {
        "verdict": verdict,
        "inputs": [{"kind": k, "file": f} for k, f in INPUT_LOG],
        "profiles": [{
            "name": p["name"], "file": p["file"], "type": TYPE_LABEL[p["type"]], "app_id": p["bundle"],
            "team": ", ".join(p["teams"]), "expires": d(p["expires"]), "devices": len(p["devices"]),
            "xcode_managed": p["xcode_managed"],
            "certificates": [{"name": c["cn"], "sha1": c["sha1"], "expires": d(c["not_after"])} for c in p["certs"]],
        } for p in profiles],
        "identities": identities,
        "bundles": list(bundles),
        "device": device,
        "findings": findings,
    }


INPUT_LOG = []

KIND_LABEL = {"profile": "provisioning profile", "identities": "keychain identities", "log": "build log",
              "entitlements": "entitlements", "export_options": "ExportOptions.plist", "pbxproj": "project.pbxproj",
              "info_plist": "Info.plist"}


def to_markdown(res):
    out = ["# iOS code signing report", "", "**Verdict:** %s" % res["verdict"], ""]
    out.append("Read: " + "; ".join("%s (%s)" % (i["file"], KIND_LABEL.get(i["kind"], i["kind"]))
                                    for i in res["inputs"]) + ".")
    out.append("")
    if res["findings"]:
        out.append("## Findings")
        out.append("")
        for n, f in enumerate(res["findings"], 1):
            out.append("### %d. %s (%s)" % (n, f["title"], f["severity"]))
            out.append("")
            out.append(f["detail"])
            out.append("")
            for e in f["evidence"]:
                out.append("- %s" % e)
            if f["evidence"]:
                out.append("")
            out.append("**Fix:** %s" % f["fix"])
            out.append("")
    if res["profiles"]:
        out.append("## Profiles")
        out.append("")
        out.append("| Profile | Type | App ID | Team | Expires | Devices | Certificates |")
        out.append("|---|---|---|---|---|---:|---|")
        for p in res["profiles"]:
            certs = "<br>".join("%s (%s, exp. %s)" % (c["name"] or "?", c["sha1"][:8], c["expires"])
                                for c in p["certificates"])
            out.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                p["name"], p["type"] + (", Xcode managed" if p["xcode_managed"] else ""), p["app_id"],
                p["team"], p["expires"], p["devices"] if p["devices"] else "-", certs))
        out.append("")
    if res["identities"]:
        out.append("## Keychain identities")
        out.append("")
        out.append("| Identity | SHA-1 | Status |")
        out.append("|---|---|---|")
        for i in res["identities"]:
            out.append("| %s | %s | %s |" % (i["name"], i["sha1"][:8], i["status"] or "valid"))
        out.append("")
    return "\n".join(out)


def main(argv=None):
    global TODAY
    ap = argparse.ArgumentParser(description="Diagnose iOS code signing failures offline.")
    ap.add_argument("files", nargs="+", help="logs, profiles, identities, entitlements, ExportOptions, pbxproj")
    ap.add_argument("--bundle-id", help="the app's bundle ID, when no project file is given")
    ap.add_argument("--device", help="UDID of the device that fails to install or run")
    ap.add_argument("--today", help="date to check expiry against, YYYY-MM-DD (default: today)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    if args.today:
        try:
            TODAY = dt.datetime.strptime(args.today, "%Y-%m-%d")
        except ValueError:
            print("--today must be YYYY-MM-DD")
            return 2
    del INPUT_LOG[:]
    inputs = []
    unread = []
    for path in args.files:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except (IOError, OSError) as e:
            print("Cannot read %s: %s" % (path, e))
            return 2
        kind, parsed = classify_file(path, data)
        if kind == "log":
            if not scan_log(parsed)[0]:
                unread.append(os.path.basename(path))
                continue
        if kind in ("unknown_plist", "unreadable"):
            unread.append(os.path.basename(path))
            continue
        inputs.append((kind, parsed))
        INPUT_LOG.append((kind, os.path.basename(path)))
    if not inputs:
        print("Nothing to check: %s %s no signing error, provisioning profile, identity list, entitlements, "
              "ExportOptions.plist or project.pbxproj." % (", ".join(unread), "has" if len(unread) == 1 else "have"))
        return 2
    res = analyze(inputs, args.bundle_id, args.device)
    if unread:
        res["ignored"] = unread
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        text = to_markdown(res)
        if unread:
            text += "\nIgnored (nothing recognised): %s\n" % ", ".join(unread)
        print(text)
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
