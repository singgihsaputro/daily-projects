#!/usr/bin/env python3
"""Find why Android App Links or iOS Universal Links open the browser instead of the app.

Reads what you can collect without special tools, in any order, and works out the rest from the content:
  - the hosted files saved with `curl -sS -i` (assetlinks.json, apple-app-site-association, Apple's CDN copy,
    or the Google Digital Asset Links API answer), or the bare JSON files
  - AndroidManifest.xml (the merged one is best)
  - `./gradlew signingReport`, `keytool -list -v` or `apksigner verify --print-certs` output
  - `adb shell pm get-app-links <package>` output
  - the iOS .entitlements file or `codesign -d --entitlements - App.app` output
and checks them against each other. With --url it says, per URL, whether Android and iOS will open the app.

Usage:
  deeplink_doctor.py AndroidManifest.xml shop.example.com=assetlinks.txt signing.txt --url https://shop.example.com/p/1
  deeplink_doctor.py App.entitlements shop.example.com=aasa.txt apple-cdn:shop.example.com=cdn.txt --json
Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
import argparse
import json
import os
import plistlib
import re
import sys
import xml.etree.ElementTree as ET
from collections import OrderedDict

try:
    from urllib.parse import urlsplit, parse_qsl
except ImportError:  # pragma: no cover
    from urlparse import urlsplit, parse_qsl

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"
HANDLE_ALL_URLS = "delegate_permission/common.handle_all_urls"
TEAM_RE = re.compile(r"^[A-Z0-9]{10}$")
HOST_RE = re.compile(r"^(?:\*\.)?(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$")
FILE_HOST_RE = re.compile(r"^((?:[a-z0-9-]+\.)+[a-z]{2,})[._-](?:assetlinks|aasa|apple-app-site-association|"
                          r"apple|cdn|dal|well-known)")
AASA_LIMIT = 128 * 1024


class InputError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def norm_fp(text):
    """Return an upper-case colon-separated hex fingerprint, or None."""
    t = re.sub(r"[\s:]", "", text or "").upper()
    if not re.match(r"^[0-9A-F]+$", t) or len(t) % 2:
        return None
    return ":".join(t[i:i + 2] for i in range(0, len(t), 2))


def fp_bytes(fp):
    return len(fp.split(":")) if fp else 0


def short_fp(fp):
    return fp[:23] + "..." + fp[-8:] if fp and len(fp) > 40 else fp


def host_ok(h):
    return bool(HOST_RE.match(h or ""))


def glob_re(pattern, case_sensitive=True):
    """Apple pattern: * any run of characters, ? exactly one."""
    out = []
    for ch in pattern:
        out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
    return re.compile("^" + "".join(out) + "$", 0 if case_sensitive else re.I)


def android_simple_glob(pattern):
    """Android PatternMatcher simple glob: '.' any char, '*' zero or more of the previous char, '\\' escapes."""
    out, prev, i = [], None, 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            prev = re.escape(pattern[i + 1])
            out.append(prev)
            i += 2
            continue
        if ch == "*" and prev is not None:
            out[-1] = "(?:%s)*" % prev
            prev = None
        elif ch == ".":
            prev = "."
            out.append(prev)
        else:
            prev = re.escape(ch)
            out.append(prev)
        i += 1
    return re.compile("^" + "".join(out) + "$")


# ---------------------------------------------------------------- reading inputs

class Hosted(object):
    """A hosted association file: assetlinks.json, apple-app-site-association, Apple CDN copy or DAL API reply."""

    def __init__(self, src, host, role):
        self.src, self.host, self.role = src, host, role
        self.status = None
        self.headers = OrderedDict()
        self.chain = []          # (status, location) for every response in the file
        self.body = ""
        self.raw_only = True     # no HTTP headers given
        self.data = None
        self.json_error = None
        self.kind = None         # assetlinks, aasa, dal, html, empty, other


def split_http(text):
    """Split `curl -i` output into responses. Returns (chain, headers, body) of the last response."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    chain, headers, i = [], OrderedDict(), 0
    while i < len(lines) and re.match(r"^HTTP/[\d.]+ \d{3}", lines[i]):
        status = int(lines[i].split()[1])
        headers = OrderedDict()
        i += 1
        while i < len(lines) and lines[i].strip():
            if ":" in lines[i]:
                k, v = lines[i].split(":", 1)
                headers[k.strip().lower()] = v.strip()
            i += 1
        i += 1
        chain.append((status, headers.get("location", "")))
        if status == 100:
            continue
    return chain, headers, "\n".join(lines[i:])


def classify_json(data):
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data) and \
            any("relation" in x or "target" in x for x in data):
        return "assetlinks"
    if isinstance(data, list) and not data:
        return "assetlinks"
    if isinstance(data, dict) and ("applinks" in data or "webcredentials" in data or "appclips" in data):
        return "aasa"
    if isinstance(data, dict) and ("statements" in data or "debugString" in data):
        return "dal"
    return "other"


def read_hosted(src, text, host, role):
    h = Hosted(src, host, role)
    if re.match(r"^HTTP/[\d.]+ \d{3}", text.lstrip()):
        h.chain, h.headers, h.body = split_http(text.lstrip())
        h.status = h.chain[-1][0] if h.chain else None
        h.raw_only = False
    else:
        h.body = text
    body = h.body.lstrip("\ufeff").strip()
    if h.body.startswith("\ufeff"):
        h.json_error = "starts with a byte order mark (BOM)"
    if not body:
        h.kind = "empty"
        return h
    if re.match(r"(?is)^(<!doctype html|<html|<head|<body|<\?xml)", body):
        h.kind = "html"
        return h
    try:
        h.data = json.loads(body)
        h.kind = classify_json(h.data)
    except ValueError as e:
        h.kind = "other"
        h.json_error = h.json_error or str(e)
    return h


def read_manifest(src, text):
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as e:
        raise InputError("%s: AndroidManifest.xml is not valid XML (%s)" % (src, e))
    app = {"src": src, "package": root.get("package") or "", "filters": []}
    for comp in root.iter():
        tag = comp.tag.split("}")[-1]
        if tag not in ("activity", "activity-alias"):
            continue
        name = comp.get(ANDROID_NS + "name") or "(unnamed activity)"
        exported = comp.get(ANDROID_NS + "exported")
        for n, f in enumerate(comp.findall("intent-filter"), 1):
            flt = {"activity": name, "index": n, "exported": exported,
                   "auto_verify": (f.get(ANDROID_NS + "autoVerify") or "").lower() == "true",
                   "actions": [a.get(ANDROID_NS + "name") or "" for a in f.findall("action")],
                   "categories": [c.get(ANDROID_NS + "name") or "" for c in f.findall("category")],
                   "schemes": [], "hosts": [], "paths": []}
            for d in f.findall("data"):
                g = lambda k: d.get(ANDROID_NS + k)  # noqa: E731
                if g("scheme") is not None:
                    flt["schemes"].append(g("scheme"))
                if g("host") is not None:
                    flt["hosts"].append(g("host") + (":" + g("port") if g("port") else ""))
                for k in ("path", "pathPrefix", "pathPattern", "pathAdvancedPattern", "pathSuffix"):
                    if g(k) is not None:
                        flt["paths"].append((k, g(k)))
            if "android.intent.action.VIEW" in flt["actions"] and flt["schemes"]:
                app["filters"].append(flt)
    return app


def label(f):
    return "%s intent-filter #%d" % (f["activity"].split(".")[-1] or f["activity"], f["index"])


def read_entitlements(src, text):
    ent = None
    start = text.find("<?xml")
    if start < 0:
        start = text.find("<plist")
    if start >= 0:
        try:
            ent = plistlib.loads(text[start:].encode("utf-8"))
        except Exception as e:  # plistlib raises several types
            raise InputError("%s: entitlements plist could not be read (%s)" % (src, e))
    elif "[Dict]" in text:
        ent, key, cur = {}, None, None
        for line in text.splitlines():
            s = line.strip()
            m = re.match(r"^\[Key\] (.+)$", s)
            if m:
                key, cur = m.group(1), None
                continue
            m = re.match(r"^\[(String|Bool)\] (.*)$", s)
            if m and key:
                val = m.group(2) if m.group(1) == "String" else m.group(2).lower() == "true"
                if cur is not None:
                    cur.append(val)
                else:
                    ent[key] = val
                continue
            if s == "[Array]" and key:
                cur = ent.setdefault(key, [])
    if not isinstance(ent, dict):
        raise InputError("%s: not an entitlements plist" % src)
    domains = ent.get("com.apple.developer.associated-domains") or []
    if isinstance(domains, str):
        domains = [domains]
    appid = ent.get("application-identifier") or ent.get("com.apple.application-identifier") or ""
    team = ent.get("com.apple.developer.team-identifier") or (appid.split(".", 1)[0] if "." in appid else "")
    return {"src": src, "domains": list(domains), "app_id": appid, "team": team,
            "bundle": appid.split(".", 1)[1] if "." in appid else ""}


def read_fingerprints(src, text):
    """keytool -list -v, gradlew signingReport, apksigner verify --print-certs. Returns [(label, fp)]."""
    out, ctx = [], []
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^(Variant|Config|Alias name|Alias|Store):\s*(.+)$", s)
        if m:
            key = m.group(1).split()[0].lower()
            ctx = [c for c in ctx if c[0] != key] + [(key, m.group(2).strip())]
            if key == "variant":
                ctx = [c for c in ctx if c[0] == "variant"]
            continue
        m = re.match(r"^(?:SHA-?256|Signer #\d+ certificate SHA-256 digest|SHA-256 digest)\s*:\s*([0-9A-Fa-f:]+)$", s)
        if m:
            fp = norm_fp(m.group(1))
            if fp and fp_bytes(fp) == 32:
                d = dict(ctx)
                parts = []
                if d.get("variant"):
                    parts.append("variant %s" % d["variant"])
                if d.get("alias"):
                    parts.append("alias %s" % d["alias"])
                m2 = re.match(r"^Signer #(\d+)", s)
                if m2:
                    parts.append("APK signer %s" % m2.group(1))
                out.append((", ".join(parts) or "certificate", fp, src))
    return out


def read_app_links(src, text):
    pkgs = OrderedDict()
    cur, mode = None, None
    for line in text.splitlines():
        if not line.strip():
            continue
        ind = len(line) - len(line.lstrip())
        s = line.strip()
        m = re.match(r"^([A-Za-z][\w]*(?:\.[\w]+)+):$", s)
        if m and ind <= 2:
            cur = pkgs.setdefault(m.group(1), {"signatures": [], "states": OrderedDict(), "allowed": None,
                                                 "enabled": [], "disabled": []})
            mode = None
            continue
        if cur is None:
            continue
        m = re.match(r"^Signatures:\s*\[(.*)\]$", s)
        if m:
            cur["signatures"] = [norm_fp(x) for x in m.group(1).split(",") if norm_fp(x)]
            continue
        if s.startswith("Domain verification state"):
            mode = "state"
            continue
        m = re.match(r"^Verification link handling allowed:\s*(\w+)", s)
        if m:
            cur["allowed"] = m.group(1).lower() == "true"
            continue
        if s in ("Enabled:", "Disabled:"):
            mode = s[:-1].lower()
            continue
        if s.startswith("User ") or s.startswith("Selection state"):
            mode = None if s.startswith("User ") else mode
            continue
        m = re.match(r"^([\w*.-]+):\s*(\S+)$", s)
        if m and mode == "state":
            cur["states"][m.group(1)] = m.group(2)
            continue
        if mode in ("enabled", "disabled") and re.match(r"^[\w*.-]+$", s):
            cur[mode].append(s)
    return pkgs


def load(paths, opts):
    st = {"manifests": [], "entitlements": [], "fps": [], "app_links": OrderedDict(), "hosted": [],
          "files": []}
    for arg in paths:
        role, host, path = None, None, arg
        m = re.match(r"^(apple-cdn|cdn|aasa|assetlinks|dal):(.+)$", arg)
        if m:
            role, path = m.group(1), m.group(2)
            role = "apple-cdn" if role == "cdn" else role
        if "=" in path and not os.path.exists(path):
            h, p = path.split("=", 1)
            if host_ok(h.lower()):
                host, path = h.lower(), p
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except (IOError, OSError) as e:
            raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
        text = raw.decode("utf-8", "replace")
        base = os.path.basename(path)
        low = text.lstrip("\ufeff").lstrip()
        kind = None
        if (re.match(r"^HTTP/[\d.]+ \d{3}", low) or role or host or low[:1] in ("[", "{") or
                re.search(r"assetlinks|apple-app-site-association|aasa", base, re.I)) and \
                "<manifest" not in low[:2000]:
            kind = "hosted"
        if kind is None and "<manifest" in text[:5000]:
            kind = "manifest"
        elif kind is None and ("<plist" in text or "[Dict]" in text):
            kind = "entitlements"
        elif kind is None and re.search(r"Domain verification state|^\s*Signatures:\s*\[", text, re.M):
            kind = "app_links"
        elif kind is None and re.search(r"SHA-?256(?: digest)?\s*:|certificate SHA-256 digest", text):
            kind = "fingerprints"
        if kind == "hosted":
            if host is None:
                m = FILE_HOST_RE.match(base.lower())
                host = m.group(1) if m else None
            if role is None and re.search(r"(?:^|[._-])cdn(?:[._-]|$)", base.lower()):
                role = "apple-cdn"
            h = read_hosted(base, text, host, role)
            if h.kind == "other" and h.data is not None:
                raise InputError("%s: JSON, but not assetlinks.json, an apple-app-site-association file or a Digital "
                                 "Asset Links API answer" % base)
            st["hosted"].append(h)
        elif kind == "manifest":
            st["manifests"].append(read_manifest(base, text))
        elif kind == "entitlements":
            st["entitlements"].append(read_entitlements(base, text))
        elif kind == "app_links":
            st["app_links"].update(read_app_links(base, text))
        elif kind == "fingerprints":
            st["fps"] += read_fingerprints(base, text)
        else:
            raise InputError("%s: not recognised. Expected AndroidManifest.xml, assetlinks.json or "
                             "apple-app-site-association (bare or saved with curl -sS -i), an .entitlements plist, "
                             "signingReport/keytool/apksigner output or `adb shell pm get-app-links` output." % base)
        st["files"].append(OrderedDict([("file", base), ("type", kind), ("host", host or "")]))
    for lab, val in opts.fingerprint:
        fp = norm_fp(val)
        if not fp or fp_bytes(fp) != 32:
            raise InputError("--fingerprint %s: not a SHA-256 fingerprint (32 bytes in hex)" % lab)
        st["fps"].append((lab, fp, "--fingerprint"))
    return st


# ---------------------------------------------------------------- findings

class Report(object):
    def __init__(self):
        self.findings = []

    def add(self, platform, sev, fid, title, explanation, evidence, fixes, host=""):
        self.findings.append(OrderedDict([("platform", platform), ("severity", sev), ("id", fid), ("host", host),
                                          ("title", title), ("explanation", explanation),
                                          ("evidence", [e for e in evidence if e]), ("fixes", fixes)]))


def http_checks(rep, h, platform, name, url_path):
    """Problems with how the file is served. Returns True when the content can be checked."""
    host = h.host or "(unknown host)"
    url = "https://%s%s" % (host, url_path)
    if h.raw_only:
        return h.kind not in ("empty",)
    redirects = [(s, loc) for s, loc in h.chain if 300 <= s < 400]
    if redirects:
        s, loc = redirects[0]
        rep.add(platform, "error", "redirect", "%s on %s redirects (HTTP %d)" % (name, host, s),
                "The %s verifier does not follow redirects: the file must answer 200 at exactly %s. Redirects from "
                "the bare domain to www (or the other way), from http to https at the CDN, or to a login page are "
                "the usual cause." % ("Android" if platform == "android" else "Apple", url),
                ["%s: HTTP %d -> %s" % (h.src, s, loc or "(no Location header)")],
                ["Serve the file at %s itself: exclude /.well-known/ from the redirect rule on the web server or "
                 "CDN." % url, "Then check again with: curl -sS -i %s" % url], host)
        if h.status and 300 <= h.status < 400:
            return False
    if h.status is not None and h.status != 200 and not (300 <= h.status < 400):
        rep.add(platform, "error", "http_status", "%s on %s answers HTTP %d" % (name, host, h.status),
                "The file must be reachable without login, cookies or a VPN and answer 200.",
                ["%s: HTTP %d" % (h.src, h.status)],
                ["Publish the file at %s (check the path, the web root and any firewall, WAF or bot "
                 "protection that blocks non-browser clients)." % url], host)
        return False
    ctype = h.headers.get("content-type", "")
    if h.kind in ("assetlinks", "aasa") and ctype and "application/json" not in ctype.lower():
        rep.add(platform, "warning" if platform == "ios" else "error", "content_type",
                "%s on %s is served as %s" % (name, host, ctype.split(";")[0]),
                "Serve it with Content-Type: application/json. Some servers send text/plain or "
                "application/octet-stream for a file without an extension.",
                ["%s: content-type: %s" % (h.src, ctype)],
                ["nginx: location = /.well-known/%s { default_type application/json; }" % url_path.split("/")[-1],
                 "Apache: <Files \"%s\"> ForceType application/json </Files>" % url_path.split("/")[-1]], host)
    return True


def check_android(st, opts, rep):
    apps = st["manifests"]
    pkg = opts.package or (apps[0]["package"] if apps else "")
    links = st["app_links"]
    if not pkg and len(links) == 1:
        pkg = list(links)[0]
    filters = [f for a in apps for f in a["filters"]]
    web = [f for f in filters if any(s in ("http", "https") for s in f["schemes"])]
    verify = [f for f in web if f["auto_verify"]]
    verify_hosts = OrderedDict()
    for f in verify:
        for hst in f["hosts"]:
            verify_hosts.setdefault(hst.split(":")[0], []).append(f)
    # manifest checks
    for f in web:
        cats, issues = f["categories"], []
        if "android.intent.category.BROWSABLE" not in cats:
            issues.append("BROWSABLE category is missing, so browsers and other apps cannot open it")
        if "android.intent.category.DEFAULT" not in cats:
            issues.append("DEFAULT category is missing, so implicit VIEW intents do not match it")
        if not f["hosts"]:
            issues.append("no android:host, so it matches every website and cannot be verified")
        if f["exported"] == "false":
            issues.append("the activity has android:exported=\"false\", so no other app can start it")
        bad_case = [x for x in f["schemes"] + f["hosts"] if x != x.lower()]
        if bad_case:
            issues.append("upper-case letters in %s; intent matching is case-sensitive and URLs arrive in "
                          "lower case" % ", ".join(bad_case))
        unresolved = [x for x in f["hosts"] if "${" in x or x.startswith("@")]
        if unresolved:
            issues.append("host %s is a placeholder or resource; pass the merged manifest so the real host is "
                          "checked" % ", ".join(unresolved))
        if issues:
            rep.add("android", "error", "intent_filter", "%s cannot work as an App Link" % label(f),
                    "Hosts: %s." % ", ".join(f["hosts"] or ["(none)"]), issues,
                    ["An App Link intent filter needs: <action android:name=\"android.intent.action.VIEW\" />, "
                     "<category android:name=\"android.intent.category.DEFAULT\" />, <category "
                     "android:name=\"android.intent.category.BROWSABLE\" /> and <data android:scheme=\"https\" "
                     "android:host=\"...\" />, on an exported activity."])
    no_verify = [f for f in web if not f["auto_verify"] and f["hosts"]]
    if no_verify:
        rep.add("android", "error", "no_auto_verify", "%d web intent filter%s without android:autoVerify=\"true\"" % (
            len(no_verify), "" if len(no_verify) == 1 else "s"),
            "Without autoVerify Android never checks assetlinks.json for these hosts. On Android 12 and later the "
            "links open in the browser; on older versions the user gets an app chooser.",
            ["%s: %s" % (label(f), ", ".join(f["hosts"])) for f in no_verify],
            ["Add android:autoVerify=\"true\" to the <intent-filter> element (one https host set per filter is "
             "clearest), reinstall the app and re-run verification."])
    mixed = [f for f in web if [s for s in f["schemes"] if s not in ("http", "https")]]
    if mixed:
        rep.add("android", "warning", "mixed_schemes", "Custom schemes share an intent filter with web links",
                "All <data> elements in one filter combine, so the filter also accepts every custom-scheme and host "
                "combination, and the custom scheme can never be verified. Keep App Links in their own filter.",
                ["%s: schemes %s, hosts %s" % (label(f), ", ".join(f["schemes"]), ", ".join(f["hosts"]))
                 for f in mixed],
                ["Move <data android:scheme=\"yourapp\" /> to a separate <intent-filter> without autoVerify."])
    # hosted files per host
    hosted = [h for h in st["hosted"] if h.kind in ("assetlinks", "dal") or h.role in ("assetlinks", "dal") or
              (h.kind in ("html", "empty", "other") and "assetlinks" in h.src.lower())]
    if not hosted and not apps and not links and not st["fps"]:
        return None
    by_host = OrderedDict()
    for h in hosted:
        hh = h.host
        if hh is None and len(verify_hosts) == 1:
            hh = h.host = list(verify_hosts)[0].lstrip("*.")
        by_host.setdefault(hh, []).append(h)
    known_fps = OrderedDict((fp, lab) for lab, fp, _ in st["fps"])
    installed = []
    if pkg and pkg in links:
        installed = links[pkg]["signatures"]
        for fp in installed:
            known_fps.setdefault(fp, "certificate of the app installed on the device (pm get-app-links)")
    host_ok_map = OrderedDict()
    for host, files in by_host.items():
        ok = True
        for h in files:
            name = "assetlinks.json" if h.kind != "dal" else "The Digital Asset Links API answer"
            if h.kind == "dal":
                ok &= dal_checks(rep, h, pkg, known_fps)
                continue
            if not http_checks(rep, h, "android", name, "/.well-known/assetlinks.json"):
                ok = False
                continue
            if h.kind == "html":
                rep.add("android", "error", "html_instead_of_json", "assetlinks.json on %s returns a web page" % host,
                        "The server answered with HTML (usually the single-page app's index.html from a catch-all "
                        "rewrite) instead of the JSON file, so verification fails.", ["%s: body starts with %s" % (
                            h.src, h.body.strip()[:40])],
                        ["Put the real file at /.well-known/assetlinks.json and exclude /.well-known/ from the SPA "
                         "fallback rule (for example a Firebase Hosting, Netlify or Vercel rewrite)."], host)
                ok = False
                continue
            if h.kind != "assetlinks":
                rep.add("android", "error", "bad_json", "assetlinks.json on %s is not valid JSON" % host,
                        "Android cannot read the file.", ["%s: %s" % (h.src, h.json_error or "empty body")],
                        ["Generate it again (Android Studio > Tools > App Links Assistant, or the format in "
                         "references/deep-links.md) and validate it with python3 -m json.tool."], host)
                ok = False
                continue
            if h.json_error:
                rep.add("android", "warning", "bom", "assetlinks.json on %s %s" % (host, h.json_error),
                        "Some JSON parsers reject a leading byte order mark.", [h.src],
                        ["Save the file as UTF-8 without BOM."], host)
            ok &= assetlinks_checks(rep, h, pkg, known_fps, st["fps"], installed)
        host_ok_map[host] = ok
    # hosts declared but no file given
    for host in verify_hosts:
        base = host[2:] if host.startswith("*.") else host
        if base not in by_host and host not in by_host:
            rep.add("android", "info", "not_checked", "No assetlinks.json given for %s" % base,
                    "The host is in an autoVerify intent filter; its hosted file was not checked." + (
                        " For the wildcard %s Android reads the file on the root host %s." % (host, base)
                        if host.startswith("*.") else ""), [],
                    ["curl -sS -i https://%s/.well-known/assetlinks.json > %s.assetlinks.txt" % (base, base)], base)
    for host in by_host:
        if host and verify_hosts and host not in verify_hosts and ("*." + host) not in verify_hosts:
            rep.add("android", "warning", "host_not_in_manifest", "%s is not in any autoVerify intent filter" % host,
                    "A valid assetlinks.json does nothing unless the app declares the host.", [],
                    ["Add <data android:scheme=\"https\" android:host=\"%s\" /> to an intent filter with "
                     "android:autoVerify=\"true\"." % host], host)
    # device state
    if links:
        for p, info in links.items():
            if pkg and p != pkg:
                continue
            bad = OrderedDict((d, s) for d, s in info["states"].items() if s not in ("verified", "approved",
                                                                                    "system_configured"))
            if bad:
                rep.add("android", "error", "device_not_verified", "%s: %d domain%s not verified on the device" % (
                    p, len(bad), "" if len(bad) == 1 else "s"),
                    "pm get-app-links shows the device's own verdict. " + "; ".join(
                        "%s means %s" % (s, state_meaning(s)) for s in sorted(set(bad.values()))) + ".",
                    ["%s: %s" % (d, s) for d, s in bad.items()],
                    ["Fix the hosted files above, then: adb shell pm verify-app-links --re-verify %s" % p,
                     "Wait about a minute and check: adb shell pm get-app-links %s" % p,
                     "Test: adb shell am start -a android.intent.action.VIEW -c android.intent.category.BROWSABLE "
                     "-d \"%s\"" % sample_url(list(bad)[0], filters)])
            if info["allowed"] is False:
                rep.add("android", "warning", "user_disabled", "%s: opening supported links is turned off" % p,
                        "The user (or a test) switched off \"Open supported links\" for the app, so even verified "
                        "links open in the browser.", ["Verification link handling allowed: false"],
                        ["Settings > Apps > the app > Open by default > Open supported links, or: adb shell pm "
                         "set-app-links-allowed --user cur --package %s true" % p])
            if info["disabled"]:
                rep.add("android", "info", "user_disabled_domains", "%s: domains not selected by the user" % p,
                        "These domains are in the user's Disabled list; unverified links open only when the user "
                        "selects them.", info["disabled"], [])
    if len(verify_hosts) > 1 and any(not v for v in host_ok_map.values()):
        rep.add("android", "warning", "android11_all_hosts", "One failing host breaks every App Link on Android 11 "
                "and lower", "Up to Android 11 the app is verified only if every host in every autoVerify intent "
                "filter verifies. Android 12 and later check each host on its own.",
                ["failing: %s" % ", ".join(h or "(unknown host)" for h, v in host_ok_map.items() if not v)],
                ["Fix the failing host, or move it to a filter without autoVerify if it does not need App Links."])
    return {"package": pkg, "filters": filters, "verify_hosts": list(verify_hosts), "host_ok": host_ok_map,
            "installed": installed}


def state_meaning(s):
    return {"none": "no verdict yet (verification never ran or is still pending)",
            "legacy_failure": "the verifier could not read the file or it did not match",
            "denied": "verification was denied",
            "migrated": "the state was copied from an older Android version",
            "restored": "the state was restored from a backup",
            "verified": "verified"}.get(s, "a failure code set by the device's verifier (values from 1024 up; "
                                           "usually the file could not be fetched or did not match)"
                                           if s.isdigit() else "an unusual state")


def dal_checks(rep, h, pkg, known_fps):
    d = h.data or {}
    host = h.host or "(unknown host)"
    dbg = d.get("debugString", "")
    stmts = d.get("statements") or []
    found = []
    for s in stmts:
        app = (s.get("target") or {}).get("androidApp") or {}
        if s.get("relation") == HANDLE_ALL_URLS and app.get("packageName") == pkg:
            found.append(norm_fp((app.get("certificate") or {}).get("sha256Fingerprint", "")))
    errs = [ln.strip() for ln in dbg.splitlines() if re.search(r"error|fail|could not|not found|redirect", ln, re.I)]
    if errs:
        rep.add("android", "error", "dal_errors", "Google's Digital Asset Links API reports errors for %s" % host,
                "This is Google's own reading of the hosted file.", errs[:6], ["Fix what it names and query again."],
                host)
    if pkg and not found:
        rep.add("android", "error", "dal_no_statement", "Google sees no App Links statement for %s on %s" % (
            pkg, host), "The API answer has no handle_all_urls statement for this package.",
            ["%s: %d statements" % (h.src, len(stmts))], ["Check package_name and the relation in assetlinks.json."],
            host)
        return False
    return not errs


def assetlinks_checks(rep, h, pkg, known_fps, fps, installed):
    host = h.host or "(unknown host)"
    ok = True
    stmts = h.data
    targets = []
    for i, s in enumerate(stmts):
        rel = s.get("relation") or []
        if isinstance(rel, str):
            rel = [rel]
        t = s.get("target") or {}
        if t.get("namespace") != "android_app":
            continue
        if HANDLE_ALL_URLS not in rel:
            if t.get("package_name") == pkg:
                rep.add("android", "error", "missing_relation", "assetlinks.json on %s lacks the App Links "
                        "relation for %s" % (host, pkg), "The statement only grants %s; App Links need %s." % (
                            ", ".join(rel) or "nothing", HANDLE_ALL_URLS), ["%s statement %d" % (h.src, i + 1)],
                        ["Add \"%s\" to its relation list." % HANDLE_ALL_URLS], host)
                ok = False
            continue
        targets.append((i, t))
    pkgs = [t.get("package_name") for _, t in targets]
    if not targets:
        rep.add("android", "error", "no_statement", "assetlinks.json on %s has no App Links statement" % host,
                "It needs an entry with relation %s and target namespace android_app." % HANDLE_ALL_URLS,
                ["%s: %d entries" % (h.src, len(stmts))], ["See the template in references/deep-links.md."], host)
        return False
    if pkg and pkg not in pkgs:
        rep.add("android", "error", "package_mismatch", "assetlinks.json on %s does not list %s" % (host, pkg),
                "The file names %s, not the app's applicationId. A debug or flavor suffix (.debug, .staging) is a "
                "different package." % ", ".join(sorted(set(p for p in pkgs if p))),
                ["%s: package_name %s" % (h.src, ", ".join(p for p in pkgs if p))],
                ["Add a statement for %s (keep the others)." % pkg], host)
        return False
    listed = []
    for i, t in targets:
        if pkg and t.get("package_name") != pkg:
            continue
        raw = t.get("sha256_cert_fingerprints") or []
        if isinstance(raw, str):
            raw = [raw]
        for r in raw:
            fp = norm_fp(r)
            if not fp or fp_bytes(fp) != 32:
                n = fp_bytes(fp) if fp else 0
                rep.add("android", "error", "bad_fingerprint", "assetlinks.json on %s has an invalid fingerprint" % host,
                        "Each entry must be the certificate's SHA-256: 32 bytes as colon-separated hex." + (
                            " This one has 20 bytes, so it is a SHA-1 fingerprint." if n == 20 else ""),
                        ["%s: \"%s\"" % (h.src, r)],
                        ["Use the SHA-256 line from signingReport, keytool -list -v or Play Console > App integrity."],
                        host)
                ok = False
            else:
                listed.append(fp)
    if not listed:
        return False
    signer = installed or [fp for _, fp, _ in fps]
    if signer and not installed and not set(signer) & set(listed):
        rep.add("android", "warning", "fingerprint_unknown", "None of the certificates given is in assetlinks.json on "
                "%s" % host, "Builds signed with these keys will not verify. If the file lists your Play App Signing "
                "key, installs from Google Play are fine; check that key in Play Console > Test and release > App "
                "integrity > App signing, or give `adb shell pm get-app-links` output from a device.",
                ["listed in assetlinks.json: %s" % ", ".join(short_fp(x) for x in listed)] +
                ["%s: %s" % (known_fps.get(fp, "certificate"), short_fp(fp)) for fp in signer],
                ["Add the SHA-256 of each key that signs builds people install (Play App Signing key, and the "
                 "upload or debug key for builds you install yourself)."], host)
    elif signer and not set(signer) & set(listed):
        fixes = ["Add the SHA-256 of every certificate that signs a build users install: the Play App Signing key "
                 "from Play Console > Test and release > App integrity > App signing for Play builds, and the "
                 "debug or upload key for builds you install yourself."]
        ev = ["listed in assetlinks.json: %s" % ", ".join(short_fp(x) for x in listed)]
        for fp in signer:
            ev.append("%s: %s" % (known_fps.get(fp, "signing certificate"), short_fp(fp)))
        rep.add("android", "error", "fingerprint_mismatch", "The app's signing certificate is not in assetlinks.json "
                "on %s" % host, "Android verifies the certificate that signed the installed app. Apps from Google "
                "Play are re-signed with the Play App Signing key, so the upload key's fingerprint (the one in your "
                "keystore) does not match Play installs.", ev, fixes, host)
        ok = False
    elif signer:
        missing = [fp for fp in signer if fp not in listed]
        if missing and not installed:
            rep.add("android", "info", "fingerprint_partial", "Some of your certificates are not in assetlinks.json on "
                    "%s" % host, "Builds signed with these keys (often debug) will not verify.",
                    ["%s: %s" % (known_fps.get(fp, "certificate"), short_fp(fp)) for fp in missing],
                    ["Add them if testers install those builds."], host)
    return ok


def check_ios(st, opts, rep):
    ents = st["entitlements"]
    files = [h for h in st["hosted"] if h.kind == "aasa" or h.role in ("aasa", "apple-cdn") or
             (h.kind in ("html", "empty", "other") and re.search(r"aasa|apple", h.src.lower()))]
    if not ents and not files and not (opts.team_id or opts.bundle_id):
        return None
    team = (opts.team_id or (ents[0]["team"] if ents else "")).upper()
    bundle = opts.bundle_id or (ents[0]["bundle"] if ents else "")
    app_id = "%s.%s" % (team, bundle) if team and bundle else ""
    domains = OrderedDict()
    malformed = set()
    for e in ents:
        bad = []
        for d in e["domains"]:
            m = re.match(r"^(applinks|webcredentials|appclips|activitycontinuation):(.*)$", d)
            if not m:
                bad.append((d, "does not start with applinks:"))
                continue
            if m.group(1) != "applinks":
                continue
            host, mode = m.group(2), ""
            if "?mode=" in host:
                host, mode = host.split("?mode=", 1)
            if re.match(r"^https?://", host) or "/" in host or not host_ok(host.lower()) or host != host.lower():
                bad.append((d, "must be applinks:host with no scheme, path, port or capitals"))
                continue
            domains[host] = mode
        for d, why in bad:
            malformed.add(re.sub(r"^(?:applinks:)?(?:https?://)?([^/?:]+).*$", r"\1", d).lower())
            rep.add("ios", "error", "bad_entitlement", "Associated Domains entry %s is malformed" % d,
                    "iOS ignores the entry, so no link on that domain opens the app.", ["%s: %s (%s)" % (
                        e["src"], d, why)],
                    ["Write it as applinks:%s (Xcode > Signing & Capabilities > Associated Domains)." % re.sub(
                        r"^(?:applinks:)?(?:https?://)?([^/?]+).*$", r"\1", d)])
        if e["team"] and opts.team_id and e["team"].upper() != opts.team_id.upper():
            rep.add("ios", "warning", "team_mismatch", "Entitlements team %s differs from --team-id %s" % (
                e["team"], opts.team_id), "", [e["src"]], [])
        if not e["domains"]:
            rep.add("ios", "error", "no_associated_domains", "The entitlements have no Associated Domains",
                    "Without com.apple.developer.associated-domains iOS never checks any website.", [e["src"]],
                    ["Add the Associated Domains capability with applinks:<host> for each domain, and enable it on "
                     "the App ID in the developer account so the provisioning profile includes it."])
    if ents and not app_id:
        rep.add("ios", "warning", "no_app_id", "The entitlements do not show the team and bundle ID",
                "The appIDs in apple-app-site-association cannot be compared.", [ents[0]["src"]],
                ["Pass --team-id and --bundle-id, or use the entitlements of the signed app: codesign -d "
                 "--entitlements - YourApp.app"])
    for host, mode in domains.items():
        if mode == "developer":
            rep.add("ios", "info", "developer_mode", "applinks:%s uses ?mode=developer" % host,
                    "Developer mode fetches the file straight from your server, but only on devices with Associated "
                    "Domains Development turned on (Settings > Developer) and only for development-signed builds. "
                    "Release builds still use Apple's CDN.", [], [], host)
    by_host = OrderedDict()
    for h in files:
        if h.host is None and len(domains) == 1:
            h.host = list(domains)[0].lstrip("*.")
        by_host.setdefault(h.host, {"origin": None, "cdn": None})["cdn" if h.role == "apple-cdn" else "origin"] = h
    results = OrderedDict()
    for host, pair in by_host.items():
        good = None
        for which in ("origin", "cdn"):
            h = pair[which]
            if h is None:
                continue
            name = "apple-app-site-association" + (" on Apple's CDN" if which == "cdn" else "")
            if which == "origin":
                if not http_checks(rep, h, "ios", name, "/.well-known/apple-app-site-association"):
                    continue
            elif not h.raw_only and h.status not in (200, None):
                rep.add("ios", "error", "cdn_missing", "Apple's CDN has no apple-app-site-association for %s (HTTP "
                        "%s)" % (host, h.status), "The CDN could not fetch the file from your server, so release "
                        "builds never see it.", [h.src], ["Fix the origin file first; the CDN fetches it again "
                                                          "later."], host)
                continue
            if h.kind == "html":
                rep.add("ios", "error", "html_instead_of_json", "%s for %s returns a web page" % (name, host),
                        "The server answered with HTML (usually a catch-all rewrite to index.html).",
                        ["%s: body starts with %s" % (h.src, h.body.strip()[:40])],
                        ["Serve the JSON file at /.well-known/apple-app-site-association and exclude /.well-known/ "
                         "from the rewrite."], host)
                continue
            if h.kind != "aasa":
                rep.add("ios", "error", "bad_json", "%s for %s is not valid JSON" % (name, host), "",
                        ["%s: %s" % (h.src, h.json_error or "no applinks key")],
                        ["Validate it with python3 -m json.tool."], host)
                continue
            if which == "cdn" and pair["origin"] is not None:
                good = good or h
                continue
            if which == "origin":
                size = len(h.body.encode("utf-8"))
                if size > AASA_LIMIT:
                    rep.add("ios", "error", "too_big", "apple-app-site-association on %s is %d KB" % (
                        host, size // 1024), "Apple ignores files over 128 KB.", [h.src],
                            ["Use components with wildcards instead of listing every path."], host)
            aasa_checks(rep, h, host, app_id, which)
            if which == "origin" or good is None:
                good = h
        if pair["origin"] and pair["cdn"] and pair["origin"].data is not None and pair["cdn"].data is not None and \
                pair["origin"].kind == "aasa" and pair["cdn"].kind == "aasa" and \
                json.dumps(pair["origin"].data, sort_keys=True) != json.dumps(pair["cdn"].data, sort_keys=True):
            diff = aasa_diff(pair["origin"].data, pair["cdn"].data)
            rep.add("ios", "warning", "cdn_stale", "Apple's CDN still serves an older apple-app-site-association "
                    "for %s" % host, "Installed apps read the CDN copy, not your server. The CDN refreshes on its "
                    "own schedule; reinstalling the app does not force it. Until it updates, links behave as in the "
                    "CDN copy (the URL table below uses it).", diff,
                    ["Wait for the CDN to pick up the change and check: curl -sS -i "
                     "https://app-site-association.cdn-apple.com/a/v1/%s" % host,
                     "For testing now, use applinks:%s?mode=developer on a device with Associated Domains "
                     "Development turned on." % host], host)
        results[host] = pair
    for host in domains:
        base = host[2:] if host.startswith("*.") else host
        if base not in by_host:
            rep.add("ios", "info", "not_checked", "No apple-app-site-association given for %s" % base,
                    "The domain is in the entitlements; its hosted file was not checked.", [],
                    ["curl -sS -i https://%s/.well-known/apple-app-site-association > %s.aasa.txt" % (base, base),
                     "curl -sS -i https://app-site-association.cdn-apple.com/a/v1/%s > %s.cdn.txt" % (base, base)],
                    base)
    for host in by_host:
        if host and domains and host not in domains and host not in malformed and not any(
                d.startswith("*.") and host.endswith(d[1:]) for d in domains):
            rep.add("ios", "warning", "host_not_entitled", "%s is not in the app's Associated Domains" % host,
                    "iOS only checks domains listed in the entitlements.", [],
                    ["Add applinks:%s, or check that the link uses the same host (www vs the bare domain)." % host],
                    host)
    return {"app_id": app_id, "domains": domains, "files": results}


def aasa_details(data):
    out = []
    for d in ((data.get("applinks") or {}).get("details") or []) if isinstance(data, dict) else []:
        if not isinstance(d, dict):
            continue
        ids = d.get("appIDs") if "appIDs" in d else ([d["appID"]] if "appID" in d else [])
        out.append((ids if isinstance(ids, list) else [ids], d))
    return out


def aasa_diff(new, old):
    def rules(data):
        r = set()
        for ids, d in aasa_details(data):
            for c in d.get("components") or []:
                r.add(("exclude " if c.get("exclude") else "") + json.dumps(OrderedDict(
                    (k, v) for k, v in sorted(c.items()) if k != "comment"), sort_keys=True))
            for p in d.get("paths") or []:
                r.add("path " + p)
            for i in ids:
                r.add("app " + str(i))
        return r
    a, b = rules(new), rules(old)
    ev = ["on your server only: %s" % x for x in sorted(a - b)][:4] + \
         ["on the CDN only: %s" % x for x in sorted(b - a)][:4]
    return ev or ["the files differ in formatting or other keys"]


def aasa_checks(rep, h, host, app_id, which):
    data = h.data
    applinks = data.get("applinks")
    where = "%s (%s)" % (h.src, "Apple CDN" if which == "cdn" else "your server")
    if applinks is None:
        rep.add("ios", "error", "no_applinks", "apple-app-site-association for %s has no applinks section" % host,
                "Only webcredentials or appclips are declared, so Universal Links are off.", [where],
                ["Add an applinks section (see references/deep-links.md)."], host)
        return
    details = aasa_details(data)
    if not details:
        rep.add("ios", "error", "no_details", "applinks.details is empty for %s" % host, "", [where],
                ["Add an entry with appIDs and components."], host)
        return
    old = any("paths" in d for _, d in details)
    if old and "apps" not in applinks and which == "origin":
        rep.add("ios", "info", "old_format", "apple-app-site-association for %s uses the old paths format" % host,
                "The old format needs \"apps\": [] for iOS 12 and older; iOS 13+ reads components.", [where],
                ["Prefer appIDs and components; keep \"apps\": [] if you still support iOS 12."], host)
    bad_ids = [i for ids, _ in details for i in ids if not re.match(r"^[A-Z0-9]{10}\.[\w.-]+$", str(i))]
    if bad_ids:
        rep.add("ios", "error", "bad_app_id", "Malformed app ID in apple-app-site-association for %s" % host,
                "Each app ID is TEAMID.bundle.id, where the team ID is 10 capital letters and digits "
                "(Membership details in the developer account).", ["%s: %s" % (where, ", ".join(map(str, bad_ids)))],
                ["Write it as ABCDE12345.%s" % (str(bad_ids[0]).split(".", 1)[-1] if "." in str(bad_ids[0])
                                                else "com.example.app")], host)
    ids = [x for lst, _ in details for x in lst]
    if app_id and app_id not in ids:
        near = [i for i in ids if str(i).split(".", 1)[-1] == app_id.split(".", 1)[1]]
        rep.add("ios", "error", "app_id_missing", "apple-app-site-association for %s does not list %s" % (
            host, app_id), ("It lists %s with another team ID; the prefix must be the team that signs the app." %
                            near[0]) if near else "It lists %s." % (", ".join(map(str, ids)) or "no apps"),
                [where], ["Add \"%s\" to appIDs." % app_id], host)


# ---------------------------------------------------------------- URL tests

def android_match(f, url):
    p = urlsplit(url)
    if p.scheme not in f["schemes"]:
        return False
    hosts = f["hosts"]
    if hosts:
        hostport = p.hostname or ""
        okh = False
        for hst in hosts:
            hh = hst.split(":")[0]
            if hh.startswith("*."):
                okh = okh or hostport.endswith(hh[1:]) or hostport == hh[2:]
            else:
                okh = okh or hostport == hh
        if not okh:
            return False
    if not f["paths"]:
        return True
    path = p.path or "/"
    for kind, val in f["paths"]:
        if kind == "path" and path == val:
            return True
        if kind == "pathPrefix" and path.startswith(val):
            return True
        if kind == "pathSuffix" and path.endswith(val):
            return True
        if kind == "pathPattern" and android_simple_glob(val).match(path):
            return True
        if kind == "pathAdvancedPattern":
            try:
                if re.match("^" + val + "$", path):
                    return True
            except re.error:
                pass
    return False


def component_match(c, p):
    cs = c.get("caseSensitive", True)
    if "/" in c and not glob_re(c["/"], cs).match(p.path or "/"):
        return False
    if "#" in c and not glob_re(c["#"], cs).match(p.fragment or ""):
        return False
    if "?" in c:
        q = c["?"]
        if isinstance(q, dict):
            items = dict(parse_qsl(p.query, keep_blank_values=True))
            for k, pat in q.items():
                if k not in items or not glob_re(pat, cs).match(items[k]):
                    return False
        elif not glob_re(str(q), cs).match(p.query or ""):
            return False
    return True


def ios_url(data, app_id, url):
    p = urlsplit(url)
    for ids, d in aasa_details(data):
        if app_id and app_id not in ids:
            continue
        if "components" in d:
            for c in d["components"]:
                if component_match(c, p):
                    if c.get("exclude"):
                        return False, "excluded by component %s" % json.dumps(c)
                    return True, "matches component %s" % json.dumps(c)
            return False, "no component matches the path"
        for pat in d.get("paths") or []:
            neg = pat.startswith("NOT ")
            if glob_re(pat[4:] if neg else pat).match(p.path or "/"):
                return (not neg), ("excluded by \"%s\"" % pat if neg else "matches \"%s\"" % pat)
        return False, "no path pattern matches"
    return False, "no entry for %s" % (app_id or "the app")


def no_match_reason(filters, p):
    same = [f for f in filters if p.scheme in f["schemes"]]
    if not same:
        return "no intent filter has the %s scheme" % p.scheme
    probe = "%s://%s/" % (p.scheme, p.netloc)
    hosted = [f for f in same if android_match(dict(f, paths=[]), probe)]
    if hosted:
        f = hosted[0]
        return "%s does not accept the path %s (%s)" % (label(f), p.path or "/", ", ".join(
            "%s %s" % kv for kv in f["paths"]))
    if p.scheme in ("http", "https"):
        return "no intent filter declares the host %s" % (p.hostname or "")
    f = same[0]
    return "%s accepts the %s scheme only with host %s (all <data> in a filter combine)" % (
        label(f), p.scheme, ", ".join(f["hosts"]))


def sample_url(host, filters):
    for f in filters:
        if host in [x.split(":")[0] for x in f["hosts"]]:
            for k, v in f["paths"]:
                if k in ("path", "pathPrefix"):
                    return "https://%s%s" % (host, v)
                if k == "pathPattern":
                    return "https://%s%s" % (host, re.sub(r"\.\*|\*", "", v).replace(".", "1") or "/")
    return "https://%s/" % host.lstrip("*.")


def aasa_sample(data, app_id, host):
    for ids, d in aasa_details(data):
        if app_id and app_id not in ids:
            continue
        for c in d.get("components") or []:
            if c.get("exclude") or "/" not in c:
                continue
            path = c["/"].replace("*", "contoh").replace("?", "x")
            q = c.get("?")
            query = "&".join("%s=x" % k for k in q) if isinstance(q, dict) else ""
            return "https://%s%s%s" % (host, path, "?" + query if query else "")
        for pat in d.get("paths") or []:
            if not pat.startswith("NOT "):
                return "https://%s%s" % (host, pat.replace("*", "contoh").replace("?", "x"))
    return None


def test_urls(urls, andr, ios, st):
    rows = []
    for url in urls:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        row = OrderedDict([("url", url)])
        if andr is not None:
            fl = [f for f in andr["filters"] if android_match(f, url)
                  and "android.intent.category.BROWSABLE" in f["categories"]]
            ver = [f for f in fl if f["auto_verify"]]
            file_host = host
            if ver and host not in [x.split(":")[0] for f in ver for x in f["hosts"]]:
                file_host = next((x.split(":")[0][2:] for f in ver for x in f["hosts"]
                                  if x.startswith("*.") and (host.endswith(x.split(":")[0][1:]) or
                                                             host == x.split(":")[0][2:])), host)
            base_ok = andr["host_ok"].get(file_host)
            if p.scheme not in ("http", "https"):
                row["android"] = "app (custom scheme, never verified)" if fl else \
                    "nothing opens: " + no_match_reason(andr["filters"], p)
            elif not fl:
                row["android"] = "browser: " + no_match_reason(andr["filters"], p)
            elif not ver:
                row["android"] = "browser on Android 12+ (chooser on older): the matching filter has no autoVerify"
            elif base_ok is False:
                row["android"] = "browser: the filter matches but verification fails for %s" % file_host
            elif base_ok is None:
                row["android"] = "app, if %s verifies (its assetlinks.json was not checked)" % file_host
            else:
                row["android"] = "app (%s)" % label(ver[0])
        if ios is not None:
            doms = ios["domains"]
            entitled = host in doms or any(d.startswith("*.") and host.endswith(d[1:]) for d in doms)
            pair = ios["files"].get(host)
            src = pair and (pair["cdn"] if pair["cdn"] is not None and pair["cdn"].kind == "aasa" else pair["origin"])
            if p.scheme != "https":
                row["ios"] = "not a Universal Link (needs https)"
            elif doms and not entitled:
                row["ios"] = "Safari: %s is not in the app's Associated Domains" % host
            elif not src or src.kind != "aasa":
                row["ios"] = "unknown: no readable apple-app-site-association for %s" % host
            else:
                ok, why = ios_url(src.data, ios["app_id"], url)
                cdn = " (Apple CDN copy)" if src.role == "apple-cdn" else ""
                row["ios"] = ("app: %s%s" % (why, cdn)) if ok else ("Safari: %s%s" % (why, cdn))
                org = pair["origin"]
                if src.role == "apple-cdn" and org is not None and org.kind == "aasa":
                    ok2, why2 = ios_url(org.data, ios["app_id"], url)
                    if ok2 != ok:
                        row["ios"] += "; %s once the CDN updates (your server: %s)" % ("app" if ok2 else "Safari",
                                                                                       why2)
        rows.append(row)
    return rows


# ---------------------------------------------------------------- driver

def analyse(paths, opts):
    st = load(paths, opts)
    rep = Report()
    andr = check_android(st, opts, rep)
    ios = check_ios(st, opts, rep)
    if andr is None and ios is None:
        raise InputError("Nothing to check: give AndroidManifest.xml, assetlinks.json, an .entitlements file or "
                         "apple-app-site-association.")
    rank = {"error": 0, "warning": 1, "info": 2}
    rep.findings.sort(key=lambda f: (rank[f["severity"]], f["platform"]))
    urls = list(opts.url)
    if not urls:
        seen = set()
        for f in (andr or {}).get("filters", []):
            if f["auto_verify"] or "https" in f["schemes"]:
                for hst in f["hosts"]:
                    hh = hst.split(":")[0].lstrip("*.")
                    pref = next((v for k, v in f["paths"] if k in ("path", "pathPrefix")), "/")
                    u = "https://%s%s" % (hh, pref if pref.startswith("/") else "/" + pref)
                    if u not in seen:
                        seen.add(u)
                        urls.append(u)
        for hh in (ios or {}).get("domains", {}):
            if hh.startswith("*."):
                continue
            u = "https://%s/" % hh
            pair = ios["files"].get(hh) or {}
            src = pair.get("origin") if pair.get("origin") is not None else pair.get("cdn")
            if src is not None and src.kind == "aasa":
                u = aasa_sample(src.data, ios["app_id"], hh) or u
            if u not in seen:
                seen.add(u)
                urls.append(u)
    rows = test_urls(urls, andr, ios, st)
    verdict = []
    for plat, name, data in (("android", "Android App Links", andr), ("ios", "iOS Universal Links", ios)):
        if data is None:
            continue
        e = [f for f in rep.findings if f["platform"] == plat and f["severity"] == "error"]
        w = [f for f in rep.findings if f["platform"] == plat and f["severity"] == "warning"]
        if e:
            verdict.append("%s: %d problem%s stop links opening the app; first: %s." % (
                name, len(e), "" if len(e) == 1 else "s", e[0]["title"]))
        elif w:
            verdict.append("%s: no blocking problem found, %d warning%s; first: %s." % (
                name, len(w), "" if len(w) == 1 else "s", w[0]["title"]))
        else:
            verdict.append("%s: no problems found in the files given." % name)
    out = OrderedDict()
    out["verdict"] = " ".join(verdict)
    out["files"] = st["files"]
    if andr is not None:
        out["android"] = OrderedDict([("package", andr["package"]), ("verified_hosts_declared", andr["verify_hosts"])])
    if ios is not None:
        out["ios"] = OrderedDict([("app_id", ios["app_id"]), ("associated_domains", list(ios["domains"]))])
    out["findings"] = rep.findings
    out["urls"] = rows
    return out


def to_markdown(r):
    out = ["# Deep link verification report", "", "**Verdict:** " + r["verdict"], ""]
    if "android" in r:
        out.append("Android package: %s; autoVerify hosts: %s." % (r["android"]["package"] or "(unknown)",
                                                                   ", ".join(r["android"]["verified_hosts_declared"])
                                                                   or "none"))
    if "ios" in r:
        out.append("iOS app ID: %s; associated domains: %s." % (r["ios"]["app_id"] or "(unknown)",
                                                               ", ".join(r["ios"]["associated_domains"]) or "none"))
    out += ["", "Files: " + ", ".join("%s (%s%s)" % (f["file"], f["type"], ", " + f["host"] if f["host"] else "")
                                       for f in r["files"]), ""]
    if r["urls"]:
        cols = [c for c in ("android", "ios") if any(c in row for row in r["urls"])]
        out += ["## What each URL opens", "", "| URL | " + " | ".join(
            {"android": "Android", "ios": "iOS"}[c] for c in cols) + " |", "|---|" + "---|" * len(cols)]
        for row in r["urls"]:
            out.append("| %s | %s |" % (row["url"], " | ".join(row.get(c, "") for c in cols)))
        out.append("")
    if r["findings"]:
        out += ["## Findings", ""]
        for i, f in enumerate(r["findings"], 1):
            out += ["### %d. [%s, %s] %s" % (i, f["severity"], "Android" if f["platform"] == "android" else "iOS",
                                              f["title"]), ""]
            if f["explanation"]:
                out += [f["explanation"], ""]
            out += ["- " + e for e in f["evidence"]]
            if f["fixes"]:
                out += ["", "Fix:", ""] + ["- " + x for x in f["fixes"]]
            out.append("")
    else:
        out += ["No problems found.", ""]
    return "\n".join(out).rstrip() + "\n"


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Find why Android App Links or iOS Universal Links open the browser.")
    ap.add_argument("files", nargs="+", help="files to check; prefix a hosted file with its host: host=file, and "
                                             "Apple's CDN copy with apple-cdn:host=file")
    ap.add_argument("--url", action="append", default=[], help="URL to test (repeatable)")
    ap.add_argument("--package", help="Android applicationId, if the manifest does not show it")
    ap.add_argument("--team-id", help="Apple team ID (10 characters)")
    ap.add_argument("--bundle-id", help="iOS bundle identifier")
    ap.add_argument("--fingerprint", action="append", default=[], metavar="LABEL=SHA256",
                    help="a signing certificate's SHA-256, e.g. \"Play app signing=AB:CD:...\" (repeatable)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    a = ap.parse_args(argv)
    fps = []
    for f in a.fingerprint:
        lab, _, val = f.rpartition("=") if "=" in f else ("--fingerprint", "", f)
        fps.append((lab or "--fingerprint", val))
    a.fingerprint = fps
    if a.team_id and not TEAM_RE.match(a.team_id.upper()):
        raise InputError("--team-id must be 10 letters and digits, got %s" % a.team_id)
    return a


def main(argv=None):
    try:
        opts = parse_args(argv)
        res = analyse(opts.files, opts)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if opts.json else to_markdown(res), end="\n" if opts.json else "")
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
